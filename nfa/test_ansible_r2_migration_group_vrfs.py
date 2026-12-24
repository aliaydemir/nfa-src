"""A host whose vrfs come from group_vars/<group>/vrfs.yaml has the same
fabric ports for get-device, migrate-port-profiles and the port bounce."""
import json
from pathlib import Path
import unittest

from nfa.migration_bounce import inventory_group, prepare, with_group_vrfs
from nfa.test_ansible_migration_fabric_ports import HOST, Inventory, PEERLINK, TENANT, UNDERLAY

VRFS, REST = HOST.split('mlag:\n', 1)
REST = 'mlag:\n' + REST
SUFFIX = ': fabric ports cannot carry a sw_port_profile'


class GroupVrfs(Inventory):
    def setUp(self):
        super().setUp()
        self.assertTrue(VRFS.startswith('vrfs:\n'))
        self.host.write_text(REST)
        self.group = self.root / 'inventory/group_vars/leaf/vrfs.yaml'
        self.group.parent.mkdir()
        self.group.write_text(VRFS)

    def test_get_device_migrate_and_bounce_name_the_same_fabric_ports(self):
        shown = self.run_heredoc('get_device', DEVICE_HOSTNAME='leaf1')['fabric_ports']
        self.assertEqual(shown, {'swp49': UNDERLAY, 'swp51': UNDERLAY, 'swp7': TENANT, 'swp31': PEERLINK})
        first = {'old': '', 'new': 'new'}
        result = self.migrate({'swp1': first, 'swp7': first, 'swp31': first, 'swp49': first,
                               'swp51': {'old': 'other', 'new': 'new'}})
        self.assertTrue(result['success'], result)
        self.assertEqual((result['total_applied'], result['total_skipped']), (1, 4))
        self.assertEqual({s['name']: s['reason'] for s in result['results']['leaf1']['skipped']},
                         {port: reason + SUFFIX for port, reason in shown.items()})
        text = self.host.read_text()
        self.assertEqual(text.count('sw_port_profile: new'), 1)
        # The group value is used for the check only; it is not written into host_vars
        self.assertNotIn('vrfs:', text)
        self.assertEqual(prepare(self.root, result['plan_id'], 'leaf1')[0]['vars']['nfa_bounce_ports'],
                         {'leaf1': ['swp1']})

    def test_removal_stays_possible_and_is_not_bounced(self):
        result = self.migrate({'swp51': {'old': 'other', 'new': ''}})
        self.assertEqual((result['total_applied'], result['total_skipped']), (1, 0))
        with self.assertRaisesRegex(ValueError, r'^leaf1/swp51 is a fabric port \(BGP unnumbered peer in vrf default\)'
                                                r' and must not be bounced; deploy without the port bounce$'):
            prepare(self.root, result['plan_id'], 'leaf1')

    def test_host_level_vrfs_replace_the_group_file(self):
        # In Ansible the host value wins as a whole, an empty one included
        self.host.write_text('vrfs: {}\n' + REST)
        result = self.migrate({'swp49': {'old': '', 'new': 'new'}, 'swp31': {'old': '', 'new': 'new'}}, dry_run=True)
        self.assertEqual({s['name'] for s in result['results']['leaf1']['skipped']}, {'swp31'})
        self.assertEqual(result['total_applied'], 1)

    def test_an_unparsable_group_file_writes_nothing_and_stops_the_bounce(self):
        self.group.write_text('vrfs: [\n')
        before = self.host.read_bytes()
        result = self.migrate({'swp1': {'old': '', 'new': 'new'}, 'swp49': {'old': '', 'new': 'new'}})
        self.assertTrue(result['success'], result)
        self.assertEqual((result['total_applied'], result['total_skipped'], result['plan_id']), (0, 2, None))
        self.assertEqual({s['reason'] for s in result['results']['leaf1']['skipped']},
                         {'group_vars vrfs could not be parsed'})
        self.assertIn('Cannot parse the group_vars vrfs of leaf1', result['results']['leaf1']['error'])
        self.assertEqual(self.host.read_bytes(), before)
        (self.root / '.migrations').mkdir()
        (self.root / '.migrations/plan-1.json').write_text(json.dumps({'id': 'plan-1', 'changes': {'leaf1': {
            'applied': [{'section': 'interfaces', 'name': 'swp51', 'old': None, 'new': 'other'}]}}}))
        with self.assertRaises(Exception):
            prepare(self.root, 'plan-1', 'leaf1')


    def test_groups_that_disagree_open_the_device_but_stop_the_migration(self):
        # The group and the parent it belongs to define different VRFs
        shared = self.root / 'inventory/group_vars/all/vrfs.yaml'
        shared.write_text('vrfs: {default: {bgp: {peers: [swp9]}}}\n')
        shown = self.run_heredoc('get_device', DEVICE_HOSTNAME='leaf1')
        self.assertTrue(shown['success'], shown)
        self.assertEqual(sorted(shown['fabric_ports']), ['swp31', 'swp49', 'swp51', 'swp7'])
        self.assertTrue(shown['inherited_warning'].startswith('Conflicting inherited vrfs for leaf1. '), shown)
        before = self.host.read_bytes()
        result = self.migrate({'swp1': {'old': '', 'new': 'new'}})
        self.assertEqual((result['total_applied'], result['plan_id']), (0, None))
        self.assertIn('Conflicting inherited vrfs for leaf1', result['results']['leaf1']['error'])
        self.assertEqual(self.host.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, 'Conflicting inherited vrfs for leaf1'):
            with_group_vrfs(self.root, 'leaf1', {})

    def test_an_empty_key_in_a_group_file_defines_nothing(self):
        (self.root / 'inventory/group_vars/all/vrfs.yaml').write_text('vrfs:\n')
        (self.root / 'inventory/group_vars/all/mlag.yaml').write_text('mlag:\n')
        shown = self.run_heredoc('get_device', DEVICE_HOSTNAME='leaf1')
        self.assertTrue(shown['success'], shown)
        self.assertNotIn('inherited_warning', shown)
        result = self.migrate({'swp1': {'old': '', 'new': 'new'}, 'swp49': {'old': '', 'new': 'new'}})
        self.assertEqual((result['total_applied'], result['total_skipped']), (1, 1))


class GroupLookup(Inventory):
    def test_the_group_is_the_one_get_device_shows(self):
        inventory = self.root / 'inventory/inventory.ini'
        inventory.write_text('# fabric\n[spine]\nspine1 ansible_host=10.0.0.9\n\n[leaf]\nleaf1 ansible_host=10.0.0.1\n'
                             '[fabric:children]\nleaf\n[leaf:vars]\nleaf1=x\n[other]\nleaf1\n')
        self.assertEqual(inventory_group(self.root, 'leaf1'), 'leaf')
        self.assertEqual(inventory_group(self.root, 'leaf1'),
                         self.run_heredoc('get_device', DEVICE_HOSTNAME='leaf1')['device_info']['group'])
        self.assertEqual(inventory_group(self.root, 'spine1'), 'spine')
        self.assertIsNone(inventory_group(self.root, 'leaf9'))
        # inventory/hosts is read only when there is no inventory.ini
        (self.root / 'inventory/hosts').write_text('[border]\nleaf1\n')
        self.assertEqual(inventory_group(self.root, 'leaf1'), 'leaf')
        inventory.unlink()
        self.assertEqual(inventory_group(self.root, 'leaf1'), 'border')
        (self.root / 'inventory/hosts').unlink()
        self.assertIsNone(inventory_group(self.root, 'leaf1'))

    def test_the_host_config_is_returned_unchanged_unless_the_group_supplies_vrfs(self):
        group = self.root / 'inventory/group_vars/leaf/vrfs.yaml'
        group.parent.mkdir()
        config = {'interfaces': {'swp49': {}}}
        self.assertIs(with_group_vrfs(self.root, 'leaf1', config), config)      # no group file
        group.write_text('other: 1\n')
        self.assertIs(with_group_vrfs(self.root, 'leaf1', config), config)      # file without vrfs
        group.write_text('vrfs:\n  default:\n    bgp:\n      password: !vault |\n        00\n      peers: [swp49]\n')
        merged = with_group_vrfs(self.root, 'leaf1', config)
        self.assertEqual(merged['vrfs']['default']['bgp']['peers'], ['swp49'])
        self.assertEqual(config, {'interfaces': {'swp49': {}}})                 # the host mapping is not edited
        self.assertIs(with_group_vrfs(self.root, 'leaf9', config), config)      # host in no group
        own = {'vrfs': None}
        self.assertIs(with_group_vrfs(self.root, 'leaf1', own), own)
        self.assertIsNone(with_group_vrfs(self.root, 'leaf1', None))


class ReadmeTests(unittest.TestCase):
    def test_the_group_file_and_its_limit_are_documented(self):
        readme = (Path(__file__).resolve().parents[1] / 'README.md').read_text()
        start = readme.index('\n### Fabric Migration\n')
        text = ' '.join(readme[start:readme.index('\n### ', start + 1)].split())
        self.assertIn('`inventory/group_vars/<group>/vrfs.yaml` and `mlag.yaml`', text)
        self.assertIn('Definitions in other files can leave uplinks unprotected.', text)


if __name__ == '__main__':
    unittest.main()
