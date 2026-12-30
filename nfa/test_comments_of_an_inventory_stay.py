#!/usr/bin/env python3
"""Every page that writes into the Ansible inventory leaves the comments of the file alone.

ruamel keeps the lines above an entry with the entry before it. A key added to the end of
that one, or the whole of it deleted, took them along: "uplinks, do not change" ended up
inside swp3, and the note over bond6 was gone with bond4. Each action below has to leave
every comment in front of what it introduced, as long as that is there.
"""

from pathlib import Path
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fabric_api_integrity as functions  # noqa: E402
import test_ansible_config_interface_edit as cases  # noqa: E402

HOST = """\
# leaf01, rack 4
vlan_templates:
  - BLUE
  # moved here from leaf07
  - RED
  # spare
  - SPARE
# tenants
vrfs:
  BLUE:
    l3vni: 104001
  # audited every quarter
  RED:
    l3vni: 104002
# ports
interfaces:
  # free
  swp3:
    description: free
  # uplinks, do not change
  swp49:
    description: spine01
bonds:
  # hypervisors
  bond4:
    bond_members: [swp4]
  # storage, keep
  bond6:
    bond_members: [swp6]
# multihoming
evpn_mh:
  sysmac: 44:38:39:BE:EF:01
  df_preference: 40000
# relays
dhcp_relay:
  # servers of BLUE
  - vrf: BLUE
    interfaces: [vlan101]
    servers: [10.0.0.1]
    upstream: [vlan4001_l3]
  # servers of RED
  - vrf: RED
    interfaces: [vlan201]
    servers: [10.0.0.1]
    upstream: [vlan4002_l3]
# asked for by the NOC
snmp:
  location: rack 4
"""
VLANS = """\
vlan_profiles:
  # tenant BLUE
  BLUE:
    vlans:
      101: {l2vni: 100101}
  # tenant RED: PCI, needs a ticket
  RED:
    vlans:
      201: {l2vni: 100201}
  SPARE: {vlans: {302: {}}}
  GREEN: {vlans: {301: {}}}
# numbers of the L3VNI VLANs
vxlan_int:
  BLUE: 4001
"""
PORTS = """\
sw_port_profiles:
  # access ports
  SERVER_BLUE:
    sw_port_mode: access
    access_vlan: 101
  # storage: jumbo frames
  STORAGE:
    sw_port_mode: trunk
    trunk_allowed_vlan_list: [101, 201]   # keep in step with the array
# end of the profiles
other: 1
"""

# Lists as NFA writes them, two neighbors of a firewall, and ports that share one mapping
EDGE = """\
vrfs:
  BLUE:
    l3vni: 104001
    bgp:
      bgp_profile: BLUE
      peers:
        # firewall A
        10.70.0.2: {peer_group: External}
        # firewall B, change only with the NOC
        10.71.0.2: {peer_group: External}
dhcp_relay:
  # servers of BLUE
  - vrf: BLUE
    interfaces:
      - vlan101
    servers:
      - 10.0.0.1
  # servers of RED
  - vrf: RED
    interfaces:
      - vlan201
    servers:
      - 10.0.0.1

# --- ports: swp49 is an uplink ---
interfaces:
  # one kind of server
  swp1: &server
    description: server
    sw_port_profile: SERVER_BLUE
  # the second one
  swp2: *server
  # the third one
  swp3: *server
  # firewall links
  swp50:
    description: fw
    subinterfaces:
      # to firewall A
      700: {ip: 10.70.0.1/30, vlan: 700, vrf: BLUE}
      # to firewall B
      701: {ip: 10.71.0.1/30, vlan: 701, vrf: BLUE}
  # spare
  swp51:
    description: spare
# the end of the file
"""
EXTERNAL = "bgp_profiles:\n  BLUE:\n    peer_groups:\n      External: {description: firewalls}\n"

_body, _case = functions._heredoc_body, cases._heredoc_body


def introduced(text):
    """[(comment, the line that it stands over)]; a comment at the end of a line stands over nothing."""
    lines, found = text.splitlines(), []
    for number, line in enumerate(lines):
        if line.lstrip().startswith("#"):
            found.append((line.strip(), next((rest.strip().split(":")[0] for rest in lines[number + 1:] if rest.strip() and not rest.lstrip().startswith("#")), "")))
        elif " #" in line:
            found.append((line.partition(" #")[2].strip(), None))
    return found


class CommentsStayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        inventory = self.root / "inventory"
        (inventory / "host_vars").mkdir(parents=True)
        (inventory / "group_vars/all").mkdir(parents=True)
        (inventory / "inventory.ini").write_text("[leaf]\nleaf01\n")
        self.files = {inventory / "host_vars/leaf01.yaml": HOST, inventory / "group_vars/all/vlan_profiles.yaml": VLANS,
                      inventory / "group_vars/all/sw_port_profiles.yaml": PORTS}

    def use(self, host, **more):
        inventory = self.root / "inventory"
        self.files[inventory / "host_vars/leaf01.yaml"] = host
        self.files.update((inventory / "group_vars/all" / (name + ".yaml"), text) for name, text in more.items())

    def host(self):
        return yaml.safe_load((self.root / "inventory/host_vars/leaf01.yaml").read_text())

    def after(self, body, post, *gone):
        """Run one action on fresh files. `gone`: the comments that stood over what it deleted."""
        for path, text in self.files.items():
            path.write_text(text)
        answer = functions.run_action(body, post, self.root)
        self.assertTrue(answer.get("success"), answer)
        changed = 0
        for path, text in self.files.items():
            now = path.read_text()
            yaml.safe_load(now)
            changed += now != text
            self.assertEqual([pair for pair in introduced(text) if pair[0] not in gone], [pair for pair in introduced(now) if pair[0] not in gone], now)
        self.assertGreater(changed, 0, "the action wrote nothing")

    def test_ports_and_bonds(self):
        update = cases.UPDATE_INTERFACE_BODY
        port = {"device": "leaf01", "previous_bond": ""}
        self.after(update, dict(port, interface_name="swp3", interface_type="l2", profile="SERVER_BLUE", description="web"))
        self.after(update, dict(port, interface_name="swp3", interface_type="l3", ip="192.0.2.1/31", vrf="BLUE", description=""))
        self.after(update, dict(port, interface_name="swp3", interface_type="breakout", breakout="4x25G", description="free"))
        self.after(update, dict(port, interface_name="swp3.700", interface_type="subif", vlan_id=700, ip="192.0.2.1/31", vrf="BLUE"))
        self.after(update, dict(port, interface_name="swp3", interface_type="bond-member", target_bond="bond4", description=""))
        self.after(update, dict(port, interface_name="swp60", interface_type="l2", profile="SERVER_BLUE", description="new"))
        self.after(update, dict(port, interface_name="bond4", interface_type="bond", profile="SERVER_BLUE", description="esx", bond_members=["swp4", "swp5"], evpn_mh_id=7, lacp_bypass=True))
        self.after(_case("    create-bond)"), {"device": "leaf01", "bond_name": "bond7", "profile": "SERVER_BLUE"})
        self.after(_case("    delete-bond)"), {"device": "leaf01", "name": "bond4"}, "# hypervisors")
        self.after(_case("    delete-bond)"), {"device": "leaf01", "name": "bond6"}, "# storage, keep")

    def test_multihoming_and_relays(self):
        self.after(_case('    "delete-evpn-mh")'), {"device": "leaf01"}, "# multihoming")
        new = {"device": "leaf01", "vrf": "GREEN", "interfaces": ["vlan301"], "servers": ["10.0.0.1"], "upstream": ["vlan4003_l3"], "giaddr": ""}
        self.after(_case('    "save-dhcp-relay")'), new)
        self.after(_case('    "delete-dhcp-relay")'), {"device": "leaf01", "index": 0}, "# servers of BLUE")
        self.after(_case('    "delete-dhcp-relay")'), {"device": "leaf01", "index": 1}, "# servers of RED")

    def test_the_first_of_two_goes(self):
        """The heading of the second one was deleted with the first one."""
        self.use(EDGE, bgp_profiles=EXTERNAL)
        self.after(_case('    "delete-dhcp-relay")'), {"device": "leaf01", "index": 0}, "# servers of BLUE")
        self.assertEqual([relay["vrf"] for relay in self.host()["dhcp_relay"]], ["RED"])
        new = {"device": "leaf01", "vrf": "GREEN", "interfaces": ["vlan301"], "servers": ["10.0.0.1"], "upstream": ["vlan4003_l3"], "giaddr": ""}
        self.after(_case('    "save-dhcp-relay")'), new)
        peer = {"device": "leaf01", "vrf": "BLUE", "remote_peer": "10.70.0.2", "interface": "swp50.700"}
        self.after(_case("    delete-external-peer)"), peer, "# firewall A", "# to firewall A")
        self.assertEqual(list(self.host()["interfaces"]["swp50"]["subinterfaces"]), [701])
        moved = {"device": "leaf01", "vrf": "BLUE", "original_peer": "10.71.0.2", "remote_peer": "10.71.0.2", "original_interface": "swp50.701", "interface": "swp51.701",
                 "local_ip": "10.71.0.1/30", "weight": None, "soft_reconfiguration": False, "bfd_enabled": False}
        self.after(_case("    update-external-peer)"), moved, "# to firewall B")
        self.assertEqual(self.host()["interfaces"]["swp51"]["subinterfaces"][701]["ip"], "10.71.0.1/30")

    def test_the_first_entry_of_a_new_section(self):
        """The section was made empty, and the lines that follow it stood between its name and the entry."""
        self.use("# leaf01\nlo_ip: 10.0.0.1/32\n# the end of the file\n")
        self.after(_case("    create-bond)"), {"device": "leaf01", "bond_name": "bond7", "profile": "SERVER_BLUE"})
        self.after(_body("create_vrf() {"), {"device": "leaf01", "vrf_name": "GREEN", "l3vni": 104003, "vxlan_int": 4003})
        self.after(_body("create_vrf_bulk() {"), {"devices": ["leaf01"], "vrf_name": "GREEN", "l3vni": 104003, "vxlan_int": 4003, "bgp_profile": ""})
        port = {"device": "leaf01", "previous_bond": "", "description": "x"}
        self.after(cases.UPDATE_INTERFACE_BODY, dict(port, interface_name="swp3", interface_type="bond-member", target_bond="bond9"))
        self.after(cases.UPDATE_INTERFACE_BODY, dict(port, interface_name="swp3", interface_type="l2", profile="SERVER_BLUE"))

    def test_profiles(self):
        self.after(_body("create_vlan() {"), {"vlan_id": 303, "profile_name": "NEW", "description": "new"})
        self.after(_body("bulk_create_vlans() {"), {"start_id": 401, "end_id": 402, "profile_name": "MANY", "description": "many"})
        self.after(_body("create_port_profile() {"), {"profile_name": "NEW", "sw_port_mode": "access", "access_vlan": 101, "description": "x"})
        blue = {"original_name": "SERVER_BLUE", "profile_name": "SERVER_BLUE", "sw_port_mode": "access", "access_vlan": 101}
        self.after(_body("update_port_profile() {"), dict(blue, description="web servers", stp_bpduguard=True))
        self.after(_body("update_port_profile() {"), dict(blue, sw_port_mode="trunk", trunk_allowed_vlans=[101], native_vlan=101))
        self.after(_body("update_port_profile() {"), {"original_name": "STORAGE", "profile_name": "STORAGE", "sw_port_mode": "trunk", "trunk_allowed_vlans": [101], "native_vlan": 201})
        self.after(_body("delete_port_profile() {"), {"profile_name": "SERVER_BLUE"}, "# access ports")

    def test_tenants(self):
        self.after(_body("create_vrf_bulk() {"), {"devices": ["leaf01"], "vrf_name": "GREEN", "l3vni": 104003, "bgp_profile": ""})
        self.after(_body("create_vrf() {"), {"device": "leaf01", "vrf_name": "GREEN", "l3vni": 104003})
        self.after(_body("assign_vlans() {"), {"device": "leaf01", "vlans": ["GREEN"]})
        self.after(_body("unassign_vlan() {"), {"device": "leaf01", "vlan": "SPARE"}, "# spare")


if __name__ == "__main__":
    unittest.main()
