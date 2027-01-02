#!/usr/bin/env python3
"""
generate_topology_full.py - LLDP Topology Generator for NFA (Full Version)
===========================================================================

PURPOSE:
    Generates a JSON topology file from LLDP data.
    Full version - shows ALL devices found via LLDP, not just those in endpoint_hosts

Copyright (c) 2024 LLDPq Project
Licensed under MIT License - see LICENSE file for details
"""
import argparse
import os
import re
import json
import stat
import sys
import tempfile
import yaml
from datetime import datetime

try:
    import topology_changes
    from topology_edges import (
        add_neighbors_seen,
        add_shut_ports,
        collection_resolver,
        data_neighbors,
        parse_endpoint_hosts,
        is_eth0,
        disputed_ports,
        endpoint_inventory,
        expected_link_state,
        inventory_details,
        iter_lldp_neighbors,
        managed_addresses,
        read_cards,
        not_on_map,
        normalize_advertised_port,
        parse_topology_file,
        port_key,
    )
except ImportError:  # Source-tree imports used by unit tests.
    from nfa import topology_changes
    from nfa.topology_edges import (
        add_neighbors_seen,
        add_shut_ports,
        collection_resolver,
        data_neighbors,
        parse_endpoint_hosts,
        is_eth0,
        disputed_ports,
        endpoint_inventory,
        expected_link_state,
        inventory_details,
        iter_lldp_neighbors,
        managed_addresses,
        read_cards,
        not_on_map,
        normalize_advertised_port,
        parse_topology_file,
        port_key,
    )

def get_web_root():
    """Read WEB_ROOT from /etc/nfa.conf with fallback to default"""
    web_root = "/var/www/html"  # default fallback
    try:
        with open("/etc/nfa.conf", "r") as f:
            for line in f:
                if line.startswith("WEB_ROOT="):
                    web_root = re.split(r"\s#", line.split("=", 1)[1])[0].strip().strip('"').strip("'")
                    break
    except (FileNotFoundError, IOError):
        pass
    return web_root

def load_topology_config(config_path="topology_config.yaml"):
    """Load device categorization configuration from YAML file"""
    try:
        with open(config_path, "r") as f:
            config = yaml.safe_load(f)
            return config
    except FileNotFoundError:
        print(f"Warning: {config_path} not found, using default device categorization")
        # Return default config if file not found
        return {
            "device_categories": [
                {"pattern": "inband-fw", "layer": 1, "icon": "firewall"},
                {"pattern": "border", "layer": 2, "icon": "switch"},
                {"pattern": "spine", "layer": 3, "icon": "switch"},
                {"pattern": "leaf", "layer": 4, "icon": "switch"},
                {"pattern": "oob-fw", "layer": 5, "icon": "firewall"},
                {"pattern": "core", "layer": 6, "icon": "switch"},
                {"pattern": "switch", "layer": 7, "icon": "switch"}
            ],
            "default": {"layer": 9, "icon": "server"},
            # No file: Topology v2 takes switches from the inventory and
            # rows from the cabling instead of from these name patterns.
            "builtin": True,
        }
    except Exception as e:
        print(f"Error loading {config_path}: {e}")
        return {"device_categories": [], "default": {"layer": 9, "icon": "server"}, "builtin": True}

def endpoint_config(config):
    """The configuration without the rules that are for devices of the inventory."""
    return dict(config, device_categories=[
        category for category in config.get("device_categories") or [] if not category.get("inventory_only")])


def category_matched(device_name, config):
    """True when a rule of the configuration, not its default, classified the device."""
    unmatched = object()
    probe = dict(config, default={"layer": unmatched, "icon": unmatched})
    return categorize_device(device_name, probe) != (unmatched, unmatched)


def device_group(device_name, config):
    """Optional "group" of the first device category a name matches.

    Topology v2 draws the devices of one group together: "Fabric" names the
    block and "Fabric/Pod" also names the pod inside it. A device without a
    group is placed by its links.
    """
    lower = device_name.lower()
    for category in config.get("device_categories", []):
        try:
            matched = re.search(category["pattern"], device_name, re.IGNORECASE)
        except re.error:
            matched = category["pattern"].lower() in lower
        if matched:
            group = category.get("group")
            if isinstance(group, (str, int)) and not isinstance(group, bool):
                return str(group).strip()
            return ""
    return ""


def categorize_device(device_name, config):
    """Categorize device based on configuration.
    Patterns support regex - use anchors like ^ and $ for exact matching.
    Capital and small letters are the same, in the name and in the pattern.
    Examples:
      - "spine" matches any device containing "spine"
      - "^spine-" matches devices starting with "spine-"
      - "leaf-[0-9]+$" matches devices ending with "leaf-" followed by numbers
    """
    lower = device_name.lower()

    # Check special rules first
    for rule in config.get("special_rules", []):
        try:
            if re.search(rule["pattern"], device_name, re.IGNORECASE):
                if rule.get("type") == "stagger":
                    # Single band; the brick/zigzag (even -> lower sub-row) is drawn
                    # client-side by cyto-app.js using the staggerRow tag (see
                    # stagger_row_for). Honor the rule's layer/icon here.
                    default_layer = config.get("default", {}).get("layer", 9)
                    return rule.get("layer", default_layer), rule.get("icon", "server")
                if rule.get("type") == "even_odd_suffix":
                    try:
                        number_regex = rule.get("number_regex")
                        if number_regex:
                            # Pull the even/odd number from a capture group anywhere in the
                            # name (e.g. the rack field) — not just the trailing "-" segment.
                            m = re.search(number_regex, device_name, re.IGNORECASE)
                            if not m:
                                continue  # no match -> try later rules, then regular patterns
                            device_number = int(m.group(1))
                        else:
                            device_number = int(device_name.split("-")[-1])
                        if device_number % 2 == 0:
                            return rule["even_layer"], rule["icon"]
                        else:
                            return rule["odd_layer"], rule["icon"]
                    except (ValueError, IndexError, re.error):
                        # If parsing fails, try later rules, then regular patterns
                        continue
        except re.error:
            # Invalid regex, fall back to substring match
            if rule["pattern"] in device_name:
                pass

    # Check each regular pattern in order (supports regex)
    for category in config.get("device_categories", []):
        try:
            if re.search(category["pattern"], device_name, re.IGNORECASE):
                return category["layer"], category["icon"]
        except re.error:
            # Invalid regex, fall back to substring match
            if category["pattern"].lower() in lower:
                return category["layer"], category["icon"]

    # Return default if no pattern matches
    default = config.get("default", {"layer": 9, "icon": "server"})
    return default["layer"], default["icon"]

def stagger_row_for(device_name, config):
    """Return the brick sub-row for a 'stagger' special rule:
      0 -> odd number  (upper sub-row)
      1 -> even number (lower sub-row)
      None -> device is not part of any stagger rule.
    The number comes from number_regex group 1 (e.g. the rack field); if absent,
    falls back to the trailing "-" segment. Generic: works for any naming scheme.
    """
    for rule in config.get("special_rules", []):
        if rule.get("type") != "stagger":
            continue
        try:
            if not re.search(rule["pattern"], device_name, re.IGNORECASE):
                continue
            number_regex = rule.get("number_regex")
            if number_regex:
                m = re.search(number_regex, device_name, re.IGNORECASE)
                if not m:
                    continue
                num = int(m.group(1))
            else:
                num = int(device_name.split("-")[-1])
            return 1 if num % 2 == 0 else 0
        except (ValueError, IndexError, re.error):
            continue
    return None

def parse_assets_file(assets_file_path):
    device_info = {}
    try:
        with open(assets_file_path, 'r') as file:
            lines = file.readlines()
            for line in lines[1:]:  # Skip timestamp
                line = line.strip()
                if not line:  # Skip empty lines
                    continue
                parts = line.split()
                if len(parts) >= 6:
                    device_name = parts[0]
                    # Skip header line
                    if device_name == "DEVICE-NAME":
                        continue
                    device_info[device_name] = {
                        "primaryIP": parts[1],
                        "mac": parts[2],
                        "serial_number": parts[3],
                        "model": parts[4],
                        "version": parts[5]
                    }
    except FileNotFoundError:
        pass
    return device_info

def apply_host_patterns(patterns, all_hostnames):
    """
    Apply patterns to a list of hostnames and return matches.
    """
    matched = set()
    for hostname in all_hostnames:
        for pattern in patterns:
            if pattern.match(hostname):
                matched.add(hostname)
                break
    return matched

def get_lldp_field(section, field_name, regex_pattern=None):
    if regex_pattern:
        match = re.search(regex_pattern, section, re.DOTALL | re.IGNORECASE)
    else:
        match = re.search(rf'{field_name}:\s*(.+?)(?:\n\s*\S+\s*:|\Z)', section, re.DOTALL | re.IGNORECASE)

    return match.group(1).strip() if match else None

def normalize_interface_name(iface_name, known_device_names):
    """
    Normalize interface names by removing device prefixes.
    This function handles device names with dashes (e.g., GB200-1-01).
    Only removes device prefix if interface actually contains it.
    """
    return normalize_advertised_port(iface_name, None, known_device_names) or ""


def parse_port_status(filepath):
    """Parse port status from LLDP result file"""
    port_status = {}
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as file:
            data = file.read()
        
        # Find PORT_STATUS section
        match = re.search(r'===PORT_STATUS_START===\s*(.*?)\s*===PORT_STATUS_END===', data, re.DOTALL)
        if match:
            status_lines = match.group(1).strip().split('\n')
            for line in status_lines:
                parts = line.strip().split()
                if len(parts) == 2:
                    port_name, status = parts
                    port_status[port_name] = status  # UP, DOWN, or UNKNOWN
    except Exception as e:
        # Returning empty renders every port of this device as unknown, so the
        # cause has to reach the collection log.
        print(f"[WARN] Could not parse port status from {filepath}: {e}")
    return port_status

def parse_port_speed(filepath):
    """Parse port speed from LLDP result file (in Mbps)"""
    port_speed = {}
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as file:
            data = file.read()
        
        # Find PORT_SPEED section
        match = re.search(r'===PORT_SPEED_START===\s*(.*?)\s*===PORT_SPEED_END===', data, re.DOTALL)
        if match:
            speed_lines = match.group(1).strip().split('\n')
            for line in speed_lines:
                parts = line.strip().split()
                if len(parts) == 2:
                    port_name, speed = parts
                    try:
                        port_speed[port_name] = int(speed)  # Speed in Mbps
                    except ValueError:
                        pass
    except Exception as e:
        print(f"[WARN] Could not parse port speed from {filepath}: {e}")
    return port_speed

def lldp_collection_is_available(filepath):
    """Placeholder files keep expected links but must not mark a node reachable."""
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as file:
            data = file.read()
            return ("__NFA_LLDP_UNAVAILABLE__" not in data
                    and "__NFA_LLDP_COLLECTION_ERROR__" not in data)
    except OSError:
        return False

def format_speed(speed_mbps):
    """Format speed in Mbps to human readable (e.g., 400Gbps)"""
    if not speed_mbps or speed_mbps == 0:
        return "N/A"
    if speed_mbps >= 1000 and speed_mbps % 1000 == 0:
        return f"{speed_mbps // 1000}Gbps"
    return f"{speed_mbps}Mbps"

def parse_lldp_results(
        directory, device_info, hosts_only_devices, resolver, defined_links):
    topology_data = {
        "links": [],
        "nodes": []
    }

    device_nodes = {}
    device_id = 0

    all_lldp_links_found = set()
    
    # Store port status and speed per device
    all_port_status = {}
    all_port_speed = {}

    # Load topology configuration
    topology_config = load_topology_config()
    print(f"Loaded topology config with {len(topology_config.get('device_categories', []))} device patterns")
    topology_data["layerSource"] = "builtin" if topology_config.get("builtin") else "config"

    for device_name, info in device_info.items():
        # Use configuration-based device categorization
        layer_sort_preference, dev_icon = categorize_device(device_name, topology_config)

        device_node = {
            "icon": dev_icon,
            "id": device_id,
            "layerSortPreference": layer_sort_preference,
            "name": device_name,
            "primaryIP": info.get("primaryIP", "N/A"),
            "model": info.get("model", "N/A"),
            "serial_number": info.get("serial_number", "N/A"),
            "version": info.get("version", "N/A"),
            "dcimDeviceLink": f"/monitor-results/{device_name}.html"
        }
        _srow = stagger_row_for(device_name, topology_config)
        if _srow is not None:
            device_node["staggerRow"] = _srow
        _group = device_group(device_name, topology_config)
        if _group:
            device_node["group"] = _group
        device_node["managed"] = True
        device_node["matched"] = category_matched(device_name, topology_config)
        topology_data["nodes"].append(device_node)
        device_nodes[device_name] = device_id
        device_id += 1

    lldp_filenames = [
        filename for filename in os.listdir(directory)
        if filename.endswith("_lldp_result.ini")
    ]
    device_node_names = {resolver.key(name): name for name in device_nodes}

    host_config = endpoint_config(topology_config)

    def ensure_discovered_node(raw_name, *, configured=False):
        nonlocal device_id
        key = resolver.key(raw_name)
        existing = device_node_names.get(key)
        if existing:
            return existing
        device_name = raw_name if configured else resolver.canonical(raw_name)
        layer_sort_preference, dev_icon = categorize_device(device_name, host_config)
        node_id = device_id
        device_nodes[device_name] = node_id
        device_node_names[key] = device_name
        node = {
            "icon": dev_icon,
            "id": node_id,
            "layerSortPreference": layer_sort_preference,
            "name": device_name,
            "primaryIP": "N/A",
            "model": "N/A",
            "serial_number": "N/A",
            "version": "N/A",
            "dcimDeviceLink": f"/monitor-results/{device_name}.html"
        }
        _srow = stagger_row_for(device_name, host_config)
        if _srow is not None:
            node["staggerRow"] = _srow
        _group = device_group(device_name, host_config)
        if _group:
            node["group"] = _group
        node["managed"] = False
        node["matched"] = category_matched(device_name, host_config)
        topology_data["nodes"].append(node)
        device_id += 1
        return device_name

    for host in sorted(hosts_only_devices, key=str.casefold):
        ensure_discovered_node(host, configured=True)

    link_id = 0
    reachable_devices = set()
    advertised_ports = {}
    heard = topology_data["notOnMap"] = {}     # every neighbor, also one that speaks from its eth0; see not_on_map

    # First pass: collect ALL port status and speed from all devices
    for filename in lldp_filenames:
        filepath = os.path.join(directory, filename)
        raw_device_name = filename.split("_lldp_result.ini")[0]
        device_name = ensure_discovered_node(raw_device_name)
        all_port_status[device_name] = parse_port_status(filepath)
        all_port_speed[device_name] = parse_port_speed(filepath)
        if lldp_collection_is_available(filepath):
            reachable_devices.add(device_name)

    # Loss of carrier removes the LLDP evidence for a planned endpoint.
    # Keep that endpoint in full mode while the managed end reports DOWN.
    for a, port_a, b, port_b in sorted(defined_links):
        if is_eth0(port_a) or is_eth0(port_b):
            continue
        for local, port, peer in ((a, port_a, b), (b, port_b, a)):
            owner = device_node_names.get(resolver.key(local))
            if owner in device_info and all_port_status.get(owner, {}).get(port) == "DOWN":
                ensure_discovered_node(peer)

    # Second pass: process LLDP data and create links
    cards = read_cards(os.path.join(directory, "lldp_neighbors.json"))
    for filename in lldp_filenames:
        filepath = os.path.join(directory, filename)

        raw_device_name = filename.split("_lldp_result.ini")[0]
        device_name_from_lldp = ensure_discovered_node(raw_device_name)

        try:
            with open(filepath, "r", encoding="utf-8", errors="replace") as file:
                data = file.read()
        except FileNotFoundError:
            continue

        local_advertisements = {}
        if device_name_from_lldp in reachable_devices:
            local_advertisements = advertised_ports.setdefault(device_name_from_lldp, {})
        neighbors = list(iter_lldp_neighbors(data, resolver=resolver, cards=cards, owner=raw_device_name))
        fabric = set(data_neighbors(
            neighbors, resolver.planned_ports.get(resolver.key(raw_device_name), {}), resolver.planned_ports, resolver))
        for neighbor in neighbors:
            interface_name = neighbor.local_port
            if device_name_from_lldp in reachable_devices and not is_eth0(interface_name):
                heard.setdefault((device_name_from_lldp, port_key(interface_name)), set()).add(
                    (neighbor.device or neighbor.said, port_key(neighbor.remote_port)))
            if neighbor not in fabric:
                continue
            # A partial record or a discovery outside the graph is still an advertisement.
            local_advertisements.setdefault(port_key(interface_name), set()).add(
                (neighbor.device, port_key(neighbor.remote_port)))
            neighbor_device = neighbor.device
            tgt_ifname = neighbor.remote_port
            if not interface_name or not neighbor_device or not tgt_ifname:
                continue
            neighbor_device = ensure_discovered_node(neighbor_device)

            # Get port status for both source and target interfaces
            src_port_status = all_port_status.get(device_name_from_lldp, {}).get(interface_name, "N/A")
            tgt_port_status = all_port_status.get(neighbor_device, {}).get(tgt_ifname, "N/A")
            # Get port speed (in Mbps)
            src_port_speed = all_port_speed.get(device_name_from_lldp, {}).get(interface_name, 0)
            tgt_port_speed = all_port_speed.get(neighbor_device, {}).get(tgt_ifname, 0)

            link = {
                "id": link_id,
                "source": device_nodes[device_name_from_lldp],
                "srcDevice": device_name_from_lldp,
                "srcIfName": interface_name,
                "srcPortStatus": src_port_status,
                "srcPortSpeed": format_speed(src_port_speed),
                "target": device_nodes[neighbor_device],
                "tgtDevice": neighbor_device,
                "tgtIfName": tgt_ifname,
                "tgtPortStatus": tgt_port_status,
                "tgtPortSpeed": format_speed(tgt_port_speed),
                "is_missing": "no"
            }
            topology_data["links"].append(link)
            link_id += 1

            all_lldp_links_found.add((device_name_from_lldp, interface_name, neighbor_device, tgt_ifname))
            all_lldp_links_found.add((neighbor_device, tgt_ifname, device_name_from_lldp, interface_name))


    # A default icon is not an explicit endpoint rule. Keep switch roles
    # intact so an unavailable collection cannot hide a plane or rail.
    for node in topology_data["nodes"]:
        # Built-in switch name hints (e.g. "core") cannot promote an
        # unmanaged endpoint into a transit device. Honor configured roles.
        if topology_config.get("builtin") and not node["managed"] and node["icon"] == "switch":
            node.update(icon="server", layerSortPreference=topology_config["default"]["layer"], matched=False)
        endpoint = node["matched"] and node["icon"] in ("server", "host", "firewall", "unknown")
        if node["managed"] and not endpoint and node["name"] not in reachable_devices:
            node["unreachable"] = True

    return (topology_data, device_nodes, link_id, all_lldp_links_found,
            all_port_status, all_port_speed, advertised_ports)

def parse_topology_dot_file(dot_file_path, managed=()):
    return {edge.as_tuple() for edge in parse_topology_file(dot_file_path, managed=managed)}

def generate_topology_file(output_filename, directory, assets_file_path, devices_yaml_path, dot_file_path,
                           inventory=None):
    if inventory is None and os.path.isfile(devices_yaml_path):
        inventory = managed_addresses(devices_yaml_path)
    device_info = inventory_details(parse_assets_file(assets_file_path), inventory)
    host_names, host_patterns = parse_endpoint_hosts(devices_yaml_path)
    defined_links = parse_topology_dot_file(dot_file_path, managed=device_info)
    topology_device_names = {
        name for link in defined_links for name in (link[0], link[2])
    }

    resolver, raw_names = collection_resolver(
        directory, [*device_info, *sorted(host_names), *sorted(topology_device_names)],
        device_info, defined_links)
    # Explicit endpoints survive even when no cable is currently visible.
    # The aggregate intentionally omits unplanned external neighbors.
    # Include raw names and the plan so a planned endpoint survives LLDP loss.
    # What has a cable in the plan is on the map, whoever lists it as an endpoint.
    discovered = apply_host_patterns(host_patterns, raw_names | topology_device_names) | topology_device_names
    explicit_hosts, hosts_only_devices = endpoint_inventory(
        device_info, host_names, discovered, topology_device_names, resolver)

    # Parse LLDP to discover all devices (now includes pattern-matched hosts)
    (topology_data, device_nodes, current_link_id, all_lldp_links_found,
     all_port_status, all_port_speed, advertised_ports) = parse_lldp_results(
        directory, device_info, hosts_only_devices, resolver, defined_links
    )

    # Hostname matching is case-insensitive (DNS-style); interface names stay exact
    def _link_key(s_dev, s_if, t_dev, t_if):
        return (resolver.key(s_dev), port_key(s_if), resolver.key(t_dev), port_key(t_if))
    defined_links_lc = {_link_key(*dl) for dl in defined_links}
    all_lldp_links_found_lc = {_link_key(*ll) for ll in all_lldp_links_found}
    device_nodes_lc = {resolver.key(name): nid for name, nid in device_nodes.items()}
    device_names_lc = {resolver.key(name): name for name in device_nodes}

    for link in topology_data["links"]:
        src_device = link["srcDevice"]
        tgt_device = link["tgtDevice"]
        src_ifname = link["srcIfName"]
        tgt_ifname = link["tgtIfName"]

        forward_link_tuple = (src_device, src_ifname, tgt_device, tgt_ifname)
        reverse_link_tuple = (tgt_device, tgt_ifname, src_device, src_ifname)

        if _link_key(*forward_link_tuple) not in defined_links_lc and _link_key(*reverse_link_tuple) not in defined_links_lc:
            link["is_missing"] = "fail"

    final_links_to_add = []

    for defined_link in defined_links:
        src_device, src_ifname, tgt_device, tgt_ifname = defined_link
        # Management (eth0) edges are excluded from wiring validation and the
        # LLDP parse skips them, so they would always render as missing here.
        if is_eth0(src_ifname) or is_eth0(tgt_ifname):
            continue
        forward_link_tuple = (src_device, src_ifname, tgt_device, tgt_ifname)
        reverse_link_tuple = (tgt_device, tgt_ifname, src_device, src_ifname)

        if _link_key(*forward_link_tuple) not in all_lldp_links_found_lc and _link_key(*reverse_link_tuple) not in all_lldp_links_found_lc:

            src_key = resolver.key(src_device)
            tgt_key = resolver.key(tgt_device)
            if src_key in device_nodes_lc and tgt_key in device_nodes_lc:
                src_node_name = device_names_lc[src_key]
                tgt_node_name = device_names_lc[tgt_key]
                # Get port status for both source and target interfaces
                src_port_status = all_port_status.get(src_node_name, {}).get(src_ifname, "N/A")
                tgt_port_status = all_port_status.get(tgt_node_name, {}).get(tgt_ifname, "N/A")
                # Get port speed (in Mbps) - for missing links, likely N/A
                src_port_speed = all_port_speed.get(src_node_name, {}).get(src_ifname, 0)
                tgt_port_speed = all_port_speed.get(tgt_node_name, {}).get(tgt_ifname, 0)
                
                link = {
                    "id": current_link_id,
                    "source": device_nodes_lc[src_key],
                    "srcDevice": src_node_name,
                    "srcIfName": src_ifname,
                    "srcPortStatus": src_port_status,
                    "srcPortSpeed": format_speed(src_port_speed),
                    "target": device_nodes_lc[tgt_key],
                    "tgtDevice": tgt_node_name,
                    "tgtIfName": tgt_ifname,
                    "tgtPortStatus": tgt_port_status,
                    "tgtPortSpeed": format_speed(tgt_port_speed),
                    "is_missing": "yes"
                }
                final_links_to_add.append(link)
                current_link_id += 1

    topology_data["links"].extend(final_links_to_add)

    unique_links_filtered = []
    disputed = disputed_ports(advertised_ports, resolver)
    seen_links_for_dedup = set()

    for link in topology_data["links"]:
        src_device = link["srcDevice"]
        tgt_device = link["tgtDevice"]
        src_ifname = link["srcIfName"]
        tgt_ifname = link["tgtIfName"]

        current_link_tuple = _link_key(src_device, src_ifname, tgt_device, tgt_ifname)
        reverse_link_tuple = _link_key(tgt_device, tgt_ifname, src_device, src_ifname)

        if current_link_tuple not in seen_links_for_dedup and reverse_link_tuple not in seen_links_for_dedup:
            link["is_missing"] = expected_link_state(link, advertised_ports, resolver, disputed)
            unique_links_filtered.append(link)
            seen_links_for_dedup.add(current_link_tuple)

    topology_data["links"] = unique_links_filtered
    add_shut_ports(unique_links_filtered, directory, resolver)
    add_neighbors_seen(unique_links_filtered, advertised_ports, resolver)

    final_nodes_set = {resolver.key(name) for name in device_info}
    final_nodes_set.update(resolver.key(name) for name in explicit_hosts)

    for link in topology_data["links"]:
        final_nodes_set.add(resolver.key(link["srcDevice"]))
        final_nodes_set.add(resolver.key(link["tgtDevice"]))

    topology_data["nodes"] = [
        node for node in topology_data["nodes"]
        if resolver.key(node["name"]) in final_nodes_set
    ]
    topology_data["notOnMap"] = not_on_map(topology_data["notOnMap"], topology_data["nodes"], resolver)

    # Natural sort so "...-1-2" comes before "...-1-10" (numeric-aware ordering)
    topology_data["nodes"].sort(key=lambda x: [int(t) if t.isdecimal() else t.lower() for t in re.split(r'(\d+)', x["name"])])

    id_map = {node["id"]: new_id for new_id, node in enumerate(topology_data["nodes"])}

    for node in topology_data["nodes"]:
        node["id"] = id_map[node["id"]]

    for link in topology_data["links"]:
        link["source"] = id_map[link["source"]]
        link["target"] = id_map[link["target"]]

    # Add timestamp
    topology_data["timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    # Only the validator staging this graph can tie reachability to a Wiring scan.
    scan_id = os.environ.get("NFA_LLDP_SCAN_ID", "")
    staged = os.environ.get("NFA_LLDP_STAGE_ONLY") == "1"
    if staged and re.fullmatch(r"[0-9a-f]{32}", scan_id):
        topology_data["lldpScanId"] = scan_id
    # A staged graph replaces the published one, which is not where it is written.
    topology_changes.record(
        topology_data, f"{get_web_root()}/topology/topology.js" if staged else output_filename)

    output_dir = os.path.dirname(os.path.abspath(output_filename))
    temp_path = None
    try:
        existing_stat = os.stat(output_filename)
    except FileNotFoundError:
        existing_stat = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output_dir,
            prefix=".topology.js.",
            delete=False,
        ) as file:
            temp_path = file.name
            os.fchmod(
                file.fileno(),
                (stat.S_IMODE(existing_stat.st_mode) | 0o644) if existing_stat else 0o664,
            )
            if existing_stat and hasattr(os, "fchown"):
                try:
                    os.fchown(file.fileno(), existing_stat.st_uid, existing_stat.st_gid)
                except PermissionError:
                    pass
            file.write("var topologyData = ")
            json.dump(topology_data, file, indent=4)
            file.write(";")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp_path, output_filename)
        return True
    except Exception:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
        raise

def main(argv=None):
    parser = argparse.ArgumentParser(description='Generate NFA topology data')
    parser.add_argument('lldp_results_directory', nargs='?', default='lldp-results')
    parser.add_argument('output_file', nargs='?')
    parser.add_argument('--topology-file', default='topology.dot')
    parser.add_argument('--inventory-stdin', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    lldp_results_directory = args.lldp_results_directory
    assets_file_path = "assets.ini"
    devices_yaml_path = "devices.yaml"
    dot_file_path = args.topology_file
    
    # Get web root from config with fallback
    WEB_ROOT = get_web_root()
    explicit_output = args.output_file is not None
    output_file = (
        args.output_file if explicit_output else f"{WEB_ROOT}/topology/topology.js"
    )

    if not os.path.isdir(lldp_results_directory):
        print(f"Error: LLDP results directory not found: {lldp_results_directory}")
        return 1

    try:
        generate_topology_file(output_file, lldp_results_directory, assets_file_path, devices_yaml_path,
                               dot_file_path, json.load(sys.stdin) if args.inventory_stdin else None)
        return 0
    except Exception as exc:
        print(f"Error generating topology: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
