#!/usr/bin/env python3
"""Every page that writes into the Ansible inventory leaves the comments of the file alone.

ruamel keeps the lines above an entry with the entry before it. A key added to the end of
that one, or the whole of it deleted, took them along: "uplinks, do not change" ended up
inside swp3, and the note over bond6 was gone with bond4. Each action below has to leave
every comment in front of what it introduced, as long as that is there.
"""

import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import unittest.mock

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
# The other ways to write one thing in two places: a merge key, and the names that ruamel and PyYAML give
SHARED = """\
vrfs:
  BLUE:
    l3vni: 104001
    bgp: &tenant
      bgp_profile: BLUE
      peers:
        10.70.0.2: &wall {peer_group: External, weight: 10}
        10.71.0.2: *wall
  # the same firewalls
  RED:
    l3vni: 104002
    bgp: *tenant
interfaces:
  # one kind of server
  swp1: &server
    description: server
    sw_port_profile: SERVER_BLUE
  # the second one
  swp2: *server
  # with a name of its own
  swp3:
    <<: *server
    description: third
  # firewall links
  swp50: &id001
    description: fw
    subinterfaces:
      700: {ip: 10.70.0.1/30, vlan: 700, vrf: BLUE}
      702: {ip: 10.72.0.1/30, vlan: 702, vrf: BLUE}
  # the spare one
  swp51: *id001
  # the third
  swp52:
    <<: *id001
    description: fw 3
bonds:
  # hypervisors
  bond4:
    bond_members:
      # left card
      - swp4
      # right card
      - swp5
      # spare card
      - swp6
  # storage
  bond6:
    bond_members: [swp7]
"""

_body, _case = functions._heredoc_body, cases._heredoc_body


class NoAliases(yaml.SafeDumper):
    def ignore_aliases(self, data):
        return True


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

    def test_a_port_that_is_written_as_another_one_is_edited_alone(self):
        """swp2 and swp3 were "*server": an edit of one of the three changed all of them, and named one."""
        self.use(EDGE, bgp_profiles=EXTERNAL)
        before = yaml.safe_load(EDGE)["interfaces"]
        for name in ("swp1", "swp2", "swp3"):
            for fields in ({"interface_type": "l2", "profile": "STORAGE", "description": "array"}, {"interface_type": "l3", "ip": "192.0.2.1/31", "vrf": "BLUE", "description": ""}):
                with self.subTest(name, **fields):
                    self.after(cases.UPDATE_INTERFACE_BODY, dict(fields, device="leaf01", previous_bond="", interface_name=name))
                    now = self.host()["interfaces"]
                    self.assertNotEqual(now.pop(name), before[name])
                    self.assertEqual(now, {key: value for key, value in before.items() if key != name})

    def test_what_is_written_once_for_several_is_changed_for_one(self):
        """By every writer: with swp2 in a bond, swp1 and swp3 lost their VLAN profile, and what came from a merge key could not be removed."""
        self.use(SHARED, bgp_profiles=EXTERNAL)
        before = yaml.safe_load(SHARED)
        port = {"device": "leaf01", "previous_bond": "", "description": "server"}
        link = {"device": "leaf01", "vrf": "BLUE", "weight": None, "soft_reconfiguration": False, "bfd_enabled": False}
        sub = before["interfaces"]["swp50"]["subinterfaces"]
        wall = {"peer_group": "External", "weight": 10}
        bond = {"interface_name": "bond4", "interface_type": "bond", "profile": "", "evpn_mh_id": "", "lacp_bypass": False}
        for body, post, changes in (
                (cases.UPDATE_INTERFACE_BODY, dict(port, **dict(bond, bond_members=["swp4", "swp5", "swp6", "swp1"])),
                 {("bonds", "bond4"): {"description": "server", "bond_members": ["swp4", "swp5", "swp6", "swp1"]}, ("interfaces", "swp1"): {"description": "server"}}),
                (cases.UPDATE_INTERFACE_BODY, dict(port, **dict(bond, bond_members=["swp4", "swp5", "swp6", "swp3"])),
                 {("bonds", "bond4"): {"description": "server", "bond_members": ["swp4", "swp5", "swp6", "swp3"]}, ("interfaces", "swp3"): {"description": "third"}}),
                (cases.UPDATE_INTERFACE_BODY, dict(port, interface_name="swp3", interface_type="l2", profile="", description="third"), {("interfaces", "swp3"): {"description": "third"}}),
                (cases.UPDATE_INTERFACE_BODY, dict(port, interface_name="swp52.702", interface_type="subif", vlan_id=702, ip="10.72.0.9/30", vrf="BLUE", description=""),
                 {("interfaces", "swp52", "subinterfaces", 702, "ip"): "10.72.0.9/30"}),
                (_case("    delete-subinterface)"), {"device": "leaf01", "name": "swp51.702"}, {("interfaces", "swp51", "subinterfaces"): {700: sub[700]}}),
                (_case("    delete-subinterface)"), {"device": "leaf01", "name": "swp50.702"}, {("interfaces", "swp50", "subinterfaces"): {700: sub[700]}}),
                (_case("    delete-external-peer)"), dict(link, remote_peer="10.70.0.2", interface="swp51.700"),
                 {("interfaces", "swp51", "subinterfaces"): {702: sub[702]}, ("vrfs", "BLUE", "bgp", "peers"): {"10.71.0.2": wall}}),
                (_case("    update-external-peer)"), dict(link, original_peer="10.70.0.2", remote_peer="10.70.0.2", original_interface="swp50.700", interface="swp50.700", local_ip="10.70.0.1/30", weight=99),
                 {("vrfs", "BLUE", "bgp", "peers", "10.70.0.2"): dict(wall, weight=99)}),
                (_case("    update-external-peer)"), dict(link, original_peer="10.70.0.2", remote_peer="10.70.0.2", original_interface="swp52.700", interface="swp53.700", local_ip="10.70.0.1/30", weight=10),
                 {("interfaces", "swp52", "subinterfaces"): {702: sub[702]}, ("interfaces", "swp53"): {"description": "External BGP", "subinterfaces": {700: sub[700]}}}),
                (_case("    add-external-peer)"), dict(link, remote_peer="10.73.0.2", interface="swp51.703", local_ip="10.73.0.1/30"),
                 {("interfaces", "swp51", "subinterfaces", 703): {"ip": "10.73.0.1/30", "vlan": 703, "vrf": "BLUE"}, ("vrfs", "BLUE", "bgp", "peers", "10.73.0.2"): {"peer_group": "External"}})):
            with self.subTest(**post):
                self.after(body, post)
                wanted = copy.deepcopy(before)  # YAML gives the same object twice, and so does deepcopy
                wanted = yaml.safe_load(yaml.dump(wanted, Dumper=NoAliases))
                for path, value in changes.items():
                    at = wanted
                    for key in path[:-1]:
                        at = at[key]
                    at[path[-1]] = value
                self.assertEqual(self.host(), wanted)

    def migrate(self, name, old, new, *gone):
        plan = self.root / "plan.json"
        plan.write_text(json.dumps({"plan_name": "t", "dry_run": False, "changes": {"leaf01": {"interfaces": {name: {"old": old, "new": new}}, "bonds": {}}}}))
        with unittest.mock.patch.dict(os.environ, POST_DATA_FILE=str(plan)):
            self.after(_body("migrate_port_profiles() {"), {}, *gone)

    def test_a_migration_changes_the_port_of_its_plan(self):
        self.use(SHARED)
        names = ("swp1", "swp2", "swp3")
        for name in names:
            self.migrate(name, "SERVER_BLUE", "STORAGE")
            self.assertEqual({port: self.host()["interfaces"][port]["sw_port_profile"] for port in names}, dict(dict.fromkeys(names, "SERVER_BLUE"), **{name: "STORAGE"}))

    def test_a_migration_takes_away_the_line_that_stood_for_the_profile(self):
        """Of its port alone, and what it writes stands in front of the note over the next one."""
        text = ("interfaces:\n  swp5:\n    description: five\n    #    sw_port_profile: DEFINE_IT\n  # uplinks\n  swp6: {}\n  #    sw_port_profile: DEFINE_IT\n"
                "  swp7: {}\n  #    sw_port_profile: DEFINE_IT\n  # spare\n  swp8:\n    description: eight\nntp: {}\n")
        profile = "    sw_port_profile: STORAGE\n"
        for name, old, new in (("swp5", "    description: five\n    #    sw_port_profile: DEFINE_IT\n", "    description: five\n" + profile),
                               ("swp6", "  swp6: {}\n  #    sw_port_profile: DEFINE_IT\n", "  swp6:\n" + profile),
                               ("swp7", "  swp7: {}\n  #    sw_port_profile: DEFINE_IT\n", "  swp7:\n" + profile),
                               ("swp8", "    description: eight\n", "    description: eight\n" + profile)):
            self.use(text)
            self.migrate(name, "", "STORAGE", "#    sw_port_profile: DEFINE_IT")
            self.assertEqual((self.root / "inventory/host_vars/leaf01.yaml").read_text(), text.replace(old, new))

    def test_one_of_a_list(self):
        """A bond member or a VLAN profile left, and the note over the next one was deleted, or stood over another."""
        self.use(SHARED)
        port = {"device": "leaf01", "previous_bond": "", "description": "", "profile": "", "evpn_mh_id": "", "lacp_bypass": False, "interface_type": "bond", "interface_name": "bond4"}
        for left, gone in ((["swp5", "swp6"], "# left card"), (["swp4", "swp6"], "# right card"), (["swp4", "swp5"], "# spare card"), (["swp6"], ""), (["swp4", "swp6", "swp9"], "")):
            notes = {"swp4": "# left card", "swp5": "# right card", "swp6": "# spare card"}
            self.after(cases.UPDATE_INTERFACE_BODY, dict(port, bond_members=left), *([gone] if gone else [notes[name] for name in notes if name not in left]))
            self.assertEqual(self.host()["bonds"]["bond4"]["bond_members"], left)
        # In another order each takes its note along; the lines over the first stay over the list
        self.after(cases.UPDATE_INTERFACE_BODY, dict(port, bond_members=["swp4", "swp6", "swp5"]), "# right card", "# spare card")
        text = (self.root / "inventory/host_vars/leaf01.yaml").read_text()
        self.assertIn("      - swp4\n      # spare card\n      - swp6\n      # right card\n      - swp5\n  # storage\n", text)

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
        self.use(HOST[:HOST.index("# relays")].replace("  BLUE:\n    l3vni", "  # audited every year\n  BLUE:\n    l3vni") + "vxlan_int:\n  # one\n  BLUE: 4001\n  # two\n  RED: 4002\n")
        self.after(_body("unassign_vlan() {"), {"device": "leaf01", "vlan": "BLUE"})
        self.after(_body("unassign_vlan() {"), {"device": "leaf01", "vlan": "RED"}, "# moved here from leaf07")
        for body, post in ((_body("unassign_vrf() {"), {"device": "leaf01", "vrf": "BLUE"}), (_body("delete_vrf_global() {"), {"vrf_name": "BLUE"})):
            self.after(body, post, "# audited every year", "# one")
            self.assertEqual((list(self.host()["vrfs"]), self.host()["vxlan_int"]), (["RED"], {"RED": 4002}))


if __name__ == "__main__":
    unittest.main()
