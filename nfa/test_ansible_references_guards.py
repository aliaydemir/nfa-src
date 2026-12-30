#!/usr/bin/env python3
"""Removing a VRF, a VLAN profile or a subinterface refuses while it is in use.

- unassign-vrf / delete-vrf-global: the role preflight "check VRF references
  against the host's vrfs" fails a host whose interfaces, SVIs, DHCP entries
  or dns/ntp/syslog/snmp name a VRF the host does not define, so removing a
  VRF that is still named leaves an inventory that no longer generates, diffs
  or deploys for that host. tacacs, the telemetry export, the MLAG keepalive
  and ssh_vrf count as well: the role renders their VRF name with no preflight
  at all. Both actions share one reference scan.
- unassign-vlan: access ports and DHCP entries would keep naming a VLAN the
  device no longer defines; nothing downstream reports that.
- delete-subinterface: a Fabric Exit BGP peer would stay in the device's
  vrfs.<vrf>.bgp.peers or in the shared BGP profile with no interface in its
  subnet.

A refusal names what still uses the object and writes nothing.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from ruamel.yaml import YAML


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "html" / "fabric-api.sh"
SCRIPT_TEXT = SCRIPT_PATH.read_text(encoding="utf-8")


def _bash_single_quoted_var(name):
    """Extract the value of a NAME='...' bash assignment (no inner quotes)."""
    marker = name + "='"
    start = SCRIPT_TEXT.index(marker) + len(marker)
    return SCRIPT_TEXT[start:SCRIPT_TEXT.index("'", start)]


def _heredoc_body(marker, opener="python3 << PYTHON\n"):
    """Extract the python heredoc body of a case branch/function by marker."""
    start = SCRIPT_TEXT.index(opener, SCRIPT_TEXT.index(marker)) + len(opener)
    body = SCRIPT_TEXT[start:SCRIPT_TEXT.index("\nPYTHON\n", start)]
    # Expand the shared defs exactly as the unquoted heredoc would
    for var in ("NFA_JSON_EXCEPTHOOK_DEF", "NFA_MODE_FLOOR_DEF", "NFA_ATOMIC_WRITE_DEF",
                "NFA_VALIDATORS_DEF", "NFA_REF_SCAN_DEF"):
        body = body.replace("$" + var, _bash_single_quoted_var(var))
    if "$NFA" in body:
        raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


UNASSIGN_VRF_BODY = _heredoc_body("unassign_vrf() {")
DELETE_VRF_GLOBAL_BODY = _heredoc_body("delete_vrf_global() {")
UNASSIGN_VLAN_BODY = _heredoc_body("unassign_vlan() {")
DELETE_SUBINTERFACE_BODY = _heredoc_body("\n    delete-subinterface)\n")


def run_action(body, post_data, ansible_dir):
    """Exec a heredoc body with POST_DATA/ANSIBLE_DIR set; return its JSON."""
    saved = {k: os.environ.get(k) for k in ("POST_DATA", "ANSIBLE_DIR")}
    os.environ["POST_DATA"] = json.dumps(post_data)
    os.environ["ANSIBLE_DIR"] = str(ansible_dir)
    stdout = io.StringIO()
    hook = sys.excepthook
    try:
        with contextlib.redirect_stdout(stdout):
            try:
                exec(compile(body, str(SCRIPT_PATH), "exec"), {"__name__": "__main__"})
            except SystemExit:
                pass
    finally:
        sys.excepthook = hook
        for key, val in saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
    return json.loads(stdout.getvalue().strip().splitlines()[-1])


VLAN_PROFILES = """\
vlan_profiles:
  VLAN_10:
    vlans:
      10:
        vrf: RED
  VLAN_20:
    vlans:
      20:
        vrf: RED
  VLAN_20_B:
    vlans:
      20:
        vrf: RED
  VLAN_30:
    vlans:
      30:
        vrf: BLUE
"""
PORT_PROFILES = """\
sw_port_profiles:
  SERVERS:
    sw_port_mode: access
    access_vlan: 20
  TRUNK_10_20:
    sw_port_mode: trunk
    trunk_allowed_vlan_list: [10, 20]
"""
BGP_PROFILES = """\
bgp_profiles:
  SHARED:
    ipv4_unicast_af:
      route_import:
        from_vrf: [RED, BLUE]
  TENANT:
    peer_groups:
      External:
        peer_type: external
        peers:
          10.250.0.1:
          swp9:
  OTHER:
    peer_groups:
      WAN:
        fabric_exit: true
        peers:
          - 10.251.0.1
"""
# One host that names RED in every place the scan covers
EVERY_KIND = """\
vrfs:
  default: {}
  RED:
    l3vni: 1000
interfaces:
  swp1:
    vrf: RED
  swp2:
    subinterfaces:
      100:
        vrf: RED
      101:
        vrf: BLUE
  swp3:
bonds:
  bond1:
    vrf: RED
    subinterfaces:
      200:
        vrf: RED
vlan_unique:
  grp:
    vlans:
      20:
        vrf: RED
      21:
        vrf: BLUE
  empty:
vlan_templates:
  - VLAN_10
  - VLAN_30
  - MISSING
dhcp_relay:
  - vrf: RED
  - vrf: BLUE
dhcp_relay6:
  - vrf: BLUE
  - vrf: RED
dhcp_server:
  - vrf: RED
    pool: 10.0.0.0/24
dns:
  vrf: RED
ntp:
  vrf: RED
snmp:
  vrf: RED
syslog:
  vrf: RED
  servers:
    10.0.0.1:
      vrf: RED
    10.0.0.2:
      vrf: mgmt
tacacs:
  vrf: RED
telemetry:
  export:
    vrf: RED
    ipfix:
      vrf: RED
mlag:
  keepalive_vrf: RED
ssh_vrf: RED
"""
EVERY_KIND_REFS = [
    "interface swp1", "interface swp2.100", "bond bond1", "bond bond1.200",
    "vlan_unique.grp VLAN 20", "vlan_profiles.VLAN_10 VLAN 10",
    "dhcp_relay[0]", "dhcp_relay6[1]", "dhcp_server[0]",
    "dns.vrf", "ntp.vrf", "syslog.vrf", "snmp.vrf", "syslog.servers.10.0.0.1.vrf",
    "tacacs.vrf", "telemetry.export.vrf", "telemetry.export.ipfix.vrf",
    "mlag.keepalive_vrf", "ssh_vrf",
]


class GuardTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        self.group_all.mkdir(parents=True)
        (self.group_all / "vlan_profiles.yaml").write_text(VLAN_PROFILES)
        (self.group_all / "sw_port_profiles.yaml").write_text(PORT_PROFILES)
        (self.group_all / "bgp_profiles.yaml").write_text(BGP_PROFILES)

    def host(self, name, text):
        path = self.host_vars / name
        path.write_text(textwrap.dedent(text))
        return path

    def inventory_bytes(self):
        return {p: p.read_bytes()
                for p in sorted((self.ansible_dir / "inventory").rglob("*")) if p.is_file()}

    @staticmethod
    def load(path):
        return YAML(typ="safe").load(path.read_text())


class UnassignVrfTest(GuardTestBase):
    def unassign(self, vrf, device="leaf1"):
        return run_action(UNASSIGN_VRF_BODY, {"device": device, "vrf": vrf}, self.ansible_dir)

    def test_refuses_and_names_every_kind_of_reference(self):
        self.host("leaf1.yaml", EVERY_KIND)
        before = self.inventory_bytes()
        result = self.unassign("RED")
        self.assertFalse(result["success"])
        self.assertEqual(result["in_use"], [{"device": "leaf1", "ref": r} for r in EVERY_KIND_REFS])
        self.assertEqual(
            result["error"],
            "Cannot remove VRF RED from leaf1: it is still referenced by "
            + "; ".join(EVERY_KIND_REFS)
            + ". Remove these references first, then remove the VRF.")
        self.assertEqual(self.inventory_bytes(), before)

    def test_each_site_is_reported_on_its_own(self):
        vrfs = "vrfs:\n  default: {}\n  BLUE:\n    l3vni: 4001\n"
        cases = [
            ("interfaces:\n  swp1:\n    vrf: BLUE\n", ["interface swp1"]),
            ("interfaces:\n  swp2:\n    subinterfaces:\n      100:\n        vrf: BLUE\n", ["interface swp2.100"]),
            ("bonds:\n  bond1:\n    vrf: BLUE\n    subinterfaces:\n      200:\n        vrf: BLUE\n",
             ["bond bond1", "bond bond1.200"]),
            ("vlan_unique:\n  g1:\n    vlans:\n      31:\n        vrf: BLUE\n", ["vlan_unique.g1 VLAN 31"]),
            ("vlan_templates:\n  - VLAN_30\n  - VLAN_20\n", ["vlan_profiles.VLAN_30 VLAN 30"]),
            ("dhcp_relay:\n  - vrf: RED\n  - vrf: BLUE\n", ["dhcp_relay[1]"]),
            ("dhcp_relay6:\n  - vrf: BLUE\n", ["dhcp_relay6[0]"]),
            ("dhcp_server:\n  - vrf: BLUE\n    pool: 10.0.0.0/24\n", ["dhcp_server[0]"]),
            ("dns:\n  vrf: BLUE\nntp:\n  vrf: BLUE\nsyslog:\n  vrf: BLUE\n  servers:\n"
             "    10.0.0.1:\n      vrf: BLUE\nsnmp:\n  vrf: BLUE\n",
             ["dns.vrf", "ntp.vrf", "syslog.vrf", "snmp.vrf", "syslog.servers.10.0.0.1.vrf"]),
            # Rendered as a VRF name by the role, checked by no preflight
            ("tacacs:\n  vrf: BLUE\n", ["tacacs.vrf"]),
            ("telemetry:\n  export:\n    vrf: BLUE\n", ["telemetry.export.vrf"]),
            ("telemetry:\n  export:\n    vrf: RED\n    ipfix:\n      vrf: BLUE\n",
             ["telemetry.export.ipfix.vrf"]),
            ("mlag:\n  keepalive_vrf: BLUE\n", ["mlag.keepalive_vrf"]),
            ("ssh_vrf: BLUE\n", ["ssh_vrf"]),
        ]
        for extra, refs in cases:
            with self.subTest(refs=refs):
                leaf = self.host("leaf1.yaml", vrfs + extra)
                before = leaf.read_bytes()
                result = self.unassign("BLUE")
                self.assertFalse(result["success"], result)
                self.assertTrue(result["error"].startswith(
                    "Cannot remove VRF BLUE from leaf1: it is still referenced by "), result)
                self.assertEqual([r["ref"] for r in result["in_use"]], refs)
                self.assertEqual(leaf.read_bytes(), before)

    def test_only_the_device_being_changed_is_scanned(self):
        self.host("leaf1.yaml", "vrfs:\n  default: {}\n  RED: {}\n")
        self.host("leaf2.yaml", "vrfs:\n  RED: {}\ninterfaces:\n  swp1:\n    vrf: RED\n")
        self.assertEqual(self.unassign("RED"),
                         {"success": True, "leaking_removed": False, "remaining_devices": 1})

    def test_unreferenced_vrf_is_removed_and_other_keys_stay(self):
        # VLAN_20 carries vrf RED but is not in this host's vlan_templates; a
        # bare-string vlan_templates and a null relay entry must not crash;
        # the hand-written vxlan_int entry is not a reference and is kept
        leaf = self.host("leaf1.yaml", """\
            vrfs:
              default: {}
              RED:
                l3vni: 1000
              BLUE: {}
            vxlan_int:
              RED: 4001
            interfaces:
              swp1:
                vrf: BLUE
            vlan_templates: VLAN_30
            dhcp_relay:
              -
            """)
        # leaf1 is the last device of RED, so its route-leak entry goes with it
        self.assertEqual(self.unassign("RED"),
                         {"success": True, "leaking_removed": True, "remaining_devices": 0})
        self.assertIn("from_vrf: [BLUE]", (self.group_all / "bgp_profiles.yaml").read_text())
        data = self.load(leaf)
        self.assertEqual(sorted(data["vrfs"]), ["BLUE", "default"])
        self.assertEqual(data["vxlan_int"], {"RED": 4001})
        self.assertEqual(data["interfaces"]["swp1"]["vrf"], "BLUE")

    def test_empty_or_other_service_sections_do_not_block(self):
        for extra in ("tacacs:\ntelemetry:\nmlag:\nssh_vrf:\n",
                      "telemetry:\n  export:\n",
                      "telemetry:\n  export:\n    ipfix:\n",
                      "tacacs:\n  vrf: mgmt\ntelemetry:\n  export:\n    vrf: BLUE\n    ipfix:\n"
                      "      vrf: BLUE\nmlag:\n  keepalive_vrf: mgmt\nssh_vrf: mgmt\n"):
            with self.subTest(extra=extra):
                self.host("leaf1.yaml", "vrfs:\n  default: {}\n  RED: {}\n  BLUE: {}\n" + extra)
                self.host("leaf2.yaml", "vrfs:\n  RED: {}\n")
                self.assertEqual(self.unassign("RED"),
                                 {"success": True, "leaking_removed": False, "remaining_devices": 1})

    def test_mgmt_never_dangles(self):
        self.host("leaf1.yaml", "vrfs:\n  default: {}\n  mgmt: {}\ndns:\n  vrf: mgmt\n"
                                "mlag:\n  keepalive_vrf: mgmt\nssh_vrf: mgmt\n")
        self.assertTrue(self.unassign("mgmt")["success"])

    def test_unknown_vrf_error_still_wins(self):
        self.host("leaf1.yaml", "vrfs:\n  default: {}\ninterfaces:\n  swp1:\n    vrf: RED\n")
        self.assertEqual(self.unassign("RED"),
                         {"success": False, "error": "VRF RED not found in device config"})


class DeleteVrfGlobalTest(GuardTestBase):
    def delete(self, vrf):
        return run_action(DELETE_VRF_GLOBAL_BODY, {"vrf_name": vrf}, self.ansible_dir)

    def test_refuses_before_touching_any_file(self):
        self.host("leaf1.yaml", "vrfs:\n  RED: {}\nvlan_templates:\n  - VLAN_10\n")
        self.host("leaf2.yaml", "vrfs:\n  RED: {}\n")
        before = self.inventory_bytes()
        self.assertEqual(self.delete("RED"), {
            "success": False,
            "error": "Cannot delete VRF RED: it is still referenced on 1 device(s). "
                     "Remove these references first, then delete the VRF.",
            "in_use": [{"device": "leaf1", "ref": "vlan_profiles.VLAN_10 VLAN 10"}],
        })
        # leaf2 keeps RED and the from_vrf leak entry stays: all or nothing
        self.assertEqual(self.inventory_bytes(), before)

    def test_references_are_listed_per_device_in_name_order(self):
        self.host("leaf2.yaml", "vrfs:\n  RED: {}\ndhcp_relay:\n  - vrf: RED\n")
        self.host("leaf1.yml", "vrfs:\n  RED: {}\ninterfaces:\n  swp1:\n    vrf: RED\n  swp2:\n    vrf: RED\n")
        result = self.delete("RED")
        self.assertEqual(result["error"],
                         "Cannot delete VRF RED: it is still referenced on 2 device(s). "
                         "Remove these references first, then delete the VRF.")
        self.assertEqual(result["in_use"], [
            {"device": "leaf1", "ref": "interface swp1"},
            {"device": "leaf1", "ref": "interface swp2"},
            {"device": "leaf2", "ref": "dhcp_relay[0]"},
        ])

    def test_service_reference_blocks_the_global_delete_too(self):
        # One scan serves both actions: a site no preflight checks counts here
        self.host("leaf1.yaml", "vrfs:\n  RED: {}\nmlag:\n  keepalive_vrf: RED\n")
        self.host("leaf2.yaml", "vrfs:\n  RED: {}\nssh_vrf: RED\n")
        before = self.inventory_bytes()
        result = self.delete("RED")
        self.assertFalse(result["success"], result)
        self.assertEqual(result["in_use"], [
            {"device": "leaf1", "ref": "mlag.keepalive_vrf"},
            {"device": "leaf2", "ref": "ssh_vrf"},
        ])
        self.assertEqual(self.inventory_bytes(), before)

    def test_host_that_never_defined_the_vrf_does_not_block(self):
        # leaf3 already names RED without defining it: the delete does not
        # make that worse and must not be blocked by it
        self.host("leaf2.yaml", "vrfs:\n  RED: {}\n")
        self.host("leaf3.yml", "vrfs:\n  default: {}\ninterfaces:\n  swp1:\n    vrf: RED\n")
        self.assertEqual(self.delete("RED"),
                         {"success": True, "devices_updated": ["leaf2"], "leaking_removed": True})
        self.assertIn("from_vrf: [BLUE]", (self.group_all / "bgp_profiles.yaml").read_text())

    def test_vrf_no_device_defines_is_still_a_success(self):
        self.host("leaf1.yaml", "vrfs:\n  default: {}\n")
        self.assertEqual(self.delete("GREEN"),
                         {"success": True, "devices_updated": [], "leaking_removed": False})

    def test_missing_vlan_profiles_file_does_not_block(self):
        (self.group_all / "vlan_profiles.yaml").unlink()
        self.host("leaf1.yaml", "vrfs:\n  RED: {}\nvlan_templates:\n  - VLAN_10\n")
        self.assertTrue(self.delete("RED")["success"])


class UnassignVlanTest(GuardTestBase):
    def unassign(self, text, vlan="VLAN_20"):
        leaf = self.host("leaf1.yaml", text)
        before = leaf.read_bytes()
        result = run_action(UNASSIGN_VLAN_BODY, {"device": "leaf1", "vlan": vlan}, self.ansible_dir)
        return leaf, before, result

    def test_access_ports_block_and_trunks_do_not_count(self):
        leaf, before, result = self.unassign("""\
            vlan_templates:
              - VLAN_20
            interfaces:
              swp1:
                sw_port_profile: SERVERS
              swp2:
                sw_port_profile: TRUNK_10_20
            bonds:
              bond1:
                sw_port_profile: SERVERS
            """)
        self.assertEqual(result, {
            "success": False,
            "error": "Cannot remove VLAN profile VLAN_20 from leaf1: VLAN 20 would no longer exist "
                     "on this device but is still used by 2 access port(s): swp1, bond1. "
                     "Move the ports to another port profile first.",
            "references": {
                "ports": [{"vlan": 20, "port": "swp1", "profile": "SERVERS"},
                          {"vlan": 20, "port": "bond1", "profile": "SERVERS"}],
                "services": [],
            },
        })
        self.assertEqual(leaf.read_bytes(), before)

    def test_the_untagged_vlan_of_a_trunk_blocks(self):
        """The native VLAN of the hypervisors was deleted; the dialog named one of the four leaves."""
        with (self.group_all / "sw_port_profiles.yaml").open("a") as profiles:
            profiles.write("  HYPERVISOR:\n    sw_port_mode: trunk\n    trunk_untagged: 20\n    trunk_allowed_vlan_list: [10, 20]\n")
        text = "vlan_templates:\n  - VLAN_20\nbonds:\n  bond4:\n    sw_port_profile: HYPERVISOR\n"
        leaf, before, result = self.unassign(text)
        self.assertEqual(result["error"], "Cannot remove VLAN profile VLAN_20 from leaf1: VLAN 20 would no longer exist on this device but is still used by "
                                          "1 port(s): bond4 (untagged VLAN of its trunk). Choose another native VLAN in port profile HYPERVISOR first.")
        self.assertEqual(result["references"]["ports"], [{"vlan": 20, "port": "bond4", "profile": "HYPERVISOR", "untagged": True}])
        self.assertEqual(leaf.read_bytes(), before)
        _, _, result = self.unassign(text + "interfaces:\n  swp1:\n    sw_port_profile: SERVERS\n")
        self.assertIn("2 port(s): swp1, bond4 (untagged VLAN of its trunk). Move the ports to another port profile and choose another native VLAN in port profile HYPERVISOR first.",
                      result["error"])

    def test_long_port_list_is_shortened_in_the_message(self):
        ports = "".join("  swp%d:\n    sw_port_profile: SERVERS\n" % n for n in range(1, 12))
        _, _, result = self.unassign("vlan_templates:\n  - VLAN_20\ninterfaces:\n" + ports)
        self.assertIn("11 access port(s): swp1, swp2, swp3, swp4, swp5, swp6, swp7, swp8 and 3 more.",
                      result["error"])
        self.assertEqual(len(result["references"]["ports"]), 11)

    def test_dhcp_entries_block(self):
        cases = [
            ("dhcp_relay:\n  - vrf: RED\n    interfaces: [vlan20]\n", ["dhcp_relay[0] (vlan20)"]),
            ("dhcp_relay:\n  - vrf: RED\n    server_groups:\n      g:\n        interfaces: [vlan10, vlan20]\n",
             ["dhcp_relay[0] (vlan20)"]),
            ("dhcp_relay6:\n  - vrf: RED\n    upstream:\n      - interface: vlan20\n", ["dhcp_relay6[0] (vlan20)"]),
            ("dhcp_relay:\n  - vrf: RED\n    giaddr:\n      vlan20:\n        address: 10.0.0.1\n",
             ["dhcp_relay[0] (vlan20)"]),
            ("dhcp_server:\n  - vrf: RED\n    interface: vlan20\n", ["dhcp_server[0] (vlan20)"]),
        ]
        for extra, services in cases:
            with self.subTest(services=services):
                leaf, before, result = self.unassign("vlan_templates:\n  - VLAN_20\n" + extra)
                self.assertFalse(result["success"], result)
                self.assertEqual(result["references"], {"ports": [], "services": services})
                self.assertEqual(
                    result["error"],
                    "Cannot remove VLAN profile VLAN_20 from leaf1: VLAN 20 would no longer exist "
                    "on this device but is still used by " + services[0]
                    + ". Take the SVI out of the DHCP entries first.")
                self.assertEqual(leaf.read_bytes(), before)

    def test_ports_and_dhcp_entries_are_both_named(self):
        _, _, result = self.unassign(
            "vlan_templates:\n  - VLAN_20\ninterfaces:\n  swp1:\n    sw_port_profile: SERVERS\n"
            "dhcp_relay:\n  - vrf: RED\n    interfaces: [vlan20]\n")
        self.assertEqual(
            result["error"],
            "Cannot remove VLAN profile VLAN_20 from leaf1: VLAN 20 would no longer exist "
            "on this device but is still used by 1 access port(s): swp1; dhcp_relay[0] (vlan20). "
            "Move the ports to another port profile and take the SVI out of the DHCP entries first.")

    def test_port_profile_missing_from_the_inventory_is_matched_by_name(self):
        _, _, result = self.unassign(
            "vlan_templates:\n  - VLAN_20\ninterfaces:\n  swp1:\n    sw_port_profile: ACCESS_VLAN_20\n")
        self.assertFalse(result["success"], result)
        self.assertEqual(result["references"]["ports"],
                         [{"vlan": 20, "port": "swp1", "profile": "ACCESS_VLAN_20"}])

    def test_removal_that_leaves_nothing_behind_is_allowed(self):
        cases = {
            "trunk port only":
                "vlan_templates:\n  - VLAN_20\ninterfaces:\n  swp2:\n    sw_port_profile: TRUNK_10_20\n",
            "vlan still defined by vlan_unique":
                "vlan_templates:\n  - VLAN_20\nvlan_unique:\n  g:\n    vlans:\n      20: {}\n"
                "interfaces:\n  swp1:\n    sw_port_profile: SERVERS\n",
            "vlan still defined by another assigned profile":
                "vlan_templates:\n  - VLAN_20\n  - VLAN_20_B\ninterfaces:\n  swp1:\n    sw_port_profile: SERVERS\n",
            "no users":
                "vlan_templates:\n  - VLAN_20\ninterfaces:\n  swp1:\n    description: x\n",
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                leaf, _, result = self.unassign(text)
                self.assertEqual(result, {"success": True, "device": "leaf1", "removed_vlan": "VLAN_20"})
                # A list the removal empties leaves the host file with its key
                self.assertNotIn("VLAN_20", self.load(leaf).get("vlan_templates") or [])

    def test_profile_name_that_no_longer_exists_can_be_removed(self):
        _, _, result = self.unassign(
            "vlan_templates:\n  - NO_SUCH\ninterfaces:\n  swp1:\n    sw_port_profile: SERVERS\n", vlan="NO_SUCH")
        self.assertEqual(result, {"success": True, "device": "leaf1", "removed_vlan": "NO_SUCH"})

    def test_profile_not_on_the_device_keeps_its_error(self):
        _, _, result = self.unassign("vlan_templates:\n  - VLAN_10\n")
        self.assertEqual(result, {
            "success": False,
            "error": "VLAN VLAN_20 not found in device config (may be inherited from group_vars)"})


class DeleteSubinterfaceTest(GuardTestBase):
    HOST = ("vrfs:\n  default: {}\n  BLUE:\n    bgp:\n      bgp_profile: %s\n"
            "interfaces:\n  swp1:\n    description: wan\n    subinterfaces:\n"
            "      %s:\n        ip: %s\n        vlan: 1001\n        vrf: BLUE\n")

    def delete(self, name="swp1.1001"):
        return run_action(DELETE_SUBINTERFACE_BODY, {"device": "leaf1", "name": name}, self.ansible_dir)

    def test_fabric_exit_peer_blocks(self):
        cases = [
            ("TENANT", "1001", "10.250.0.0/31", "10.250.0.1", "External"),
            ("TENANT", "'1001'", "10.250.0.0/31", "10.250.0.1", "External"),
            ("OTHER", "1001", "10.251.0.0/30", "10.251.0.1", "WAN"),
        ]
        for profile, key, ip, peer, group in cases:
            with self.subTest(profile=profile, key=key):
                self.host("leaf1.yaml", self.HOST % (profile, key, ip))
                before = self.inventory_bytes()
                self.assertEqual(self.delete(), {
                    "success": False,
                    "error": "Subinterface swp1.1001 carries the Fabric Exit BGP peer %s (VRF BLUE, "
                             "profile %s, peer group %s). Delete the peer on the Fabric Exit page "
                             "instead - that removes the peer and this subinterface together."
                             % (peer, profile, group),
                    "references": [{"peer": peer, "vrf": "BLUE", "bgp_profile": profile, "peer_group": group}],
                })
                self.assertEqual(self.inventory_bytes(), before)

    def test_peer_inside_the_ipv6_address_blocks(self):
        # The role renders a subinterface ipv6 key next to (or without) ip
        profiles = self.group_all / "bgp_profiles.yaml"
        profiles.write_text(BGP_PROFILES.replace(
            "          swp9:\n", "          swp9:\n          \"fd00:250::1\":\n"))
        host = ("vrfs:\n  default: {}\n  BLUE:\n    bgp:\n      bgp_profile: TENANT\n"
                "interfaces:\n  swp1:\n    subinterfaces:\n      1001:\n%s"
                "        vlan: 1001\n        vrf: BLUE\n")
        v6 = "        ipv6: fd00:250::/127\n"
        cases = [
            (v6, ["fd00:250::1"]),
            ("        ip: 10.99.0.0/31\n" + v6, ["fd00:250::1"]),
            ("        ip: 10.250.0.0/31\n" + v6, ["10.250.0.1", "fd00:250::1"]),
            ("        ip: not-an-address\n" + v6, ["fd00:250::1"]),
        ]
        for addresses, peers in cases:
            with self.subTest(addresses=addresses):
                self.host("leaf1.yaml", host % addresses)
                before = self.inventory_bytes()
                result = self.delete()
                self.assertFalse(result["success"], result)
                self.assertEqual([r["peer"] for r in result["references"]], peers)
                self.assertIn("carries the Fabric Exit BGP peer " + ", ".join(peers) + " (VRF BLUE, ",
                              result["error"])
                self.assertEqual(self.inventory_bytes(), before)

        # An IPv6 address outside the peer subnet leaves the delete alone
        self.host("leaf1.yaml", host % "        ipv6: fd00:999::/127\n")
        self.assertEqual(self.delete(), {"success": True, "message": "Subinterface swp1.1001 deleted"})

    def test_subinterface_without_a_peer_in_its_subnet_is_deleted(self):
        leaf = self.host("leaf1.yaml", self.HOST % ("TENANT", "1001", "10.99.0.0/31"))
        self.assertEqual(self.delete(), {"success": True, "message": "Subinterface swp1.1001 deleted"})
        self.assertEqual(self.load(leaf)["interfaces"]["swp1"], {"description": "wan"})

    def test_string_keyed_subinterface_is_deleted(self):
        leaf = self.host("leaf1.yaml", self.HOST % ("TENANT", "'1001'", "10.99.0.0/31"))
        self.assertEqual(self.delete(), {"success": True, "message": "Subinterface swp1.1001 deleted"})
        self.assertEqual(self.load(leaf)["interfaces"]["swp1"], {"description": "wan"})

    def test_peer_of_another_vrf_profile_does_not_block(self):
        # The subinterface is in BLUE, whose profile has no peer in 10.251.0.0/30
        self.host("leaf1.yaml", self.HOST % ("TENANT", "1001", "10.251.0.0/30"))
        self.assertTrue(self.delete()["success"])

    def test_missing_bgp_profiles_file_does_not_block(self):
        (self.group_all / "bgp_profiles.yaml").unlink()
        self.host("leaf1.yaml", self.HOST % ("TENANT", "1001", "10.250.0.0/31"))
        self.assertTrue(self.delete()["success"])

    def test_unknown_subinterface_keeps_its_error(self):
        self.host("leaf1.yaml", self.HOST % ("TENANT", "1001", "10.250.0.0/31"))
        self.assertEqual(self.delete("swp1.2002"),
                         {"success": False, "error": "Subinterface swp1.2002 not found"})


class SharedScanSourceTest(unittest.TestCase):
    """NFA_REF_SCAN_DEF is a single-quoted bash string expanded into unquoted
    heredocs: a quote ends it early, and bash rewrites $, backtick and
    backslash sequences."""

    def test_helpers_are_all_inside_the_string(self):
        scan = _bash_single_quoted_var("NFA_REF_SCAN_DEF")
        for name in ("_scan_vrf_refs", "_vlans_orphaned_by_unassign", "_host_vlan_users",
                     "_subif_external_peers", "_find_leak_profiles", "_subif_owned_by_vrf"):
            self.assertIn("def " + name + "(", scan)
        for char in ("$", "`", "\\"):
            self.assertNotIn(char, scan)
        compile(scan, "NFA_REF_SCAN_DEF", "exec")


if __name__ == "__main__":
    unittest.main()
