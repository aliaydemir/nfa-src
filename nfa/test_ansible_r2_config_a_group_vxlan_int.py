"""get-device reports of the group-level vxlan_int mappings only what is certain.

Any group_vars file can carry a top-level vxlan_int mapping (VRF -> L3VNI
VLAN) and Ansible lets one of them win as a whole for a host. NFA resolves
neither group membership nor group precedence, so get-device puts a VRF into
vxlan_int_mapping only when every mapping that may apply to the device names
the same VLAN, and lists the other VRFs in vxlan_int_unsure. Fabric Config
shows the L3VNI VLAN of a VRF and derives the DHCP relay upstream from this:
with the mapping of group_vars/all/vlan_profiles.yaml alone it hid a VLAN the
role renders from a group mapping, or showed the VLAN of the mapping that
loses.

The rule is the one the VRF writers use (_load_group_vxlan_int).
"""
import tempfile
import textwrap
import unittest
from pathlib import Path

from test_ansible_config_get_device import get_device
from test_fabric_api_integrity import _bash_single_quoted_var


def writers_rule(ansible_dir):
    """(mapping, unsure) of _load_group_vxlan_int, in the form get-device reports."""
    scope = {}
    exec(compile(_bash_single_quoted_var("NFA_REF_SCAN_DEF"), "NFA_REF_SCAN_DEF", "exec"), scope)
    agreed, unsure = scope["_load_group_vxlan_int"](str(Path(ansible_dir) / "inventory"))
    return {str(k): str(v) for k, v in agreed.items()}, sorted(unsure)


class GroupMappings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.inventory = self.ansible_dir / "inventory"
        (self.inventory / "host_vars").mkdir(parents=True)
        (self.inventory / "group_vars" / "all").mkdir(parents=True)
        (self.inventory / "inventory.ini").write_text("[rack_a]\ntor-a1\n", encoding="utf-8")
        self.host("vrfs:\n  RED:\n    l3vni: 40000\n    vxlan_int: 3000\n")

    def host(self, text):
        (self.inventory / "host_vars" / "tor-a1.yaml").write_text(text, encoding="utf-8")

    def group(self, relative, text):
        path = self.inventory / "group_vars" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")

    def reported(self, same_as_writers=True):
        data = get_device(self.ansible_dir, "tor-a1")
        self.assertTrue(data["success"], data)
        found = (data["vxlan_int_mapping"], data["vxlan_int_unsure"])
        if same_as_writers:
            self.assertEqual(found, writers_rule(self.ansible_dir))
        return found

    def test_one_mapping_for_all_hosts_is_reported_as_it_is(self):
        self.group("all/vlan_profiles.yaml", """\
            vxlan_int:
              RED: 4001
              BLUE: 4002
            vlan_profiles: {}
        """)
        self.assertEqual(self.reported(), ({"RED": "4001", "BLUE": "4002"}, []))

    def test_without_any_mapping_nothing_is_reported(self):
        self.group("all/vlan_profiles.yaml", "vlan_profiles: {}\n")
        self.assertEqual(self.reported(), ({}, []))

    def test_a_group_file_that_sets_the_side_of_a_pair_is_reported(self):
        for name, text, reported in (("all/notes.yaml", "# vrr_ip: even\nntp: []\n", False), ("rack_a/main.yml", "vrr_ip: odd\n", True)):
            self.group(name, text)
            self.assertIs(get_device(self.ansible_dir, "tor-a1")["group_vrr_ip"], reported)

    def test_a_group_mapping_makes_the_vrfs_it_differs_on_unsure(self):
        # the mapping of rack_a replaces the one of all for its hosts: RED is
        # 3000 there, BLUE has no VLAN there, GREEN has none elsewhere
        self.group("all/vlan_profiles.yaml", "vxlan_int:\n  BLUE: 4002\nvlan_profiles: {}\n")
        self.group("rack_a/l3vni.yaml", "vxlan_int:\n  RED: 3000\n  GREEN: 3001\n")
        self.assertEqual(self.reported(), ({}, ["BLUE", "GREEN", "RED"]))

    def test_two_mappings_with_different_vlans_for_a_vrf_report_neither(self):
        self.group("all/vlan_profiles.yaml", "vxlan_int:\n  RED: 3900\n  BLUE: 4002\nvlan_profiles: {}\n")
        self.group("rack_a/l3vni.yaml", "vxlan_int:\n  RED: 3000\n  BLUE: 4002\n")
        self.assertEqual(self.reported(), ({"BLUE": "4002"}, ["RED"]))

    def test_a_mapping_of_some_groups_only_is_unsure_as_a_whole(self):
        self.group("rack_a/l3vni.yml", "vxlan_int:\n  RED: 3000\n")
        self.assertEqual(self.reported(), ({}, ["RED"]))

    def test_a_group_file_named_all_reaches_every_host(self):
        self.group("all.yml", "vxlan_int:\n  RED: 3000\n")
        self.assertEqual(self.reported(), ({"RED": "3000"}, []))

    def test_the_mapping_of_the_host_replaces_them_all(self):
        self.group("all/vlan_profiles.yaml", "vxlan_int:\n  RED: 3900\nvlan_profiles: {}\n")
        self.group("rack_a/l3vni.yaml", "vxlan_int:\n  RED: 3000\n")
        self.host("vxlan_int:\n  RED: 3100\n")
        self.assertEqual(self.reported(same_as_writers=False), ({"RED": "3100"}, []))
        self.host("vxlan_int:\n")
        self.assertEqual(self.reported(same_as_writers=False), ({}, []))

    def test_a_file_with_values_ansible_tags_is_read(self):
        self.group("all/vlan_profiles.yaml", "vxlan_int:\n  RED: 3900\nvlan_profiles: {}\n")
        self.group("rack_a/secrets.yaml", """\
            snmp_community: !vault |
              $ANSIBLE_VAULT;1.1;AES256
              3661
            banner: !unsafe "{{ not a template }}"
            vxlan_int:
              RED: 3000
        """)
        self.assertEqual(self.reported(), ({}, ["RED"]))

    def test_a_group_file_that_does_not_parse_does_not_fail_the_reply(self):
        self.group("all/vlan_profiles.yaml", "vxlan_int:\n  RED: 3900\nvlan_profiles: {}\n")
        self.group("rack_a/l3vni.yaml", "vxlan_int: [unclosed\n")
        self.assertEqual(self.reported(same_as_writers=False), ({"RED": "3900"}, []))


if __name__ == "__main__":
    unittest.main()
