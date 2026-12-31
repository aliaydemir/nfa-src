"""Fabric ports (BGP unnumbered peers, MLAG peerlink members) never take a
sw_port_profile and are never bounced."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import yaml

from nfa.migration_bounce import fabric_ports, load_bgp_profiles, prepare

SOURCE = (Path(__file__).resolve().parents[1] / 'html/fabric-api.sh').read_text()


def heredoc(function):
    body = SOURCE.split(function + '() {', 1)[1].split('python3 << ', 1)[1].split('\n', 1)[1].split('\nPYTHON\n', 1)[0]
    for name in ('NFA_MODE_FLOOR_DEF', 'NFA_VALIDATORS_DEF'):
        body = body.replace('$' + name + '\n', SOURCE.split(name + "='", 1)[1].split("'\n", 1)[0] + '\n')
    return body


BGP = 'bgp_profiles:\n  UL:\n    peer_groups:\n      G:\n        peers:\n          - swp49\n          - swp51\n'
# The same profile with values Ansible reads through its own YAML tags
TAGGED_BGP = '''bgp_profiles:
  UL:
    peer_groups:
      G:
        password: !vault |
          $ANSIBLE_VAULT;1.1;AES256
          30313233343536373839
        description: !unsafe 'underlay {{ not_a_template }}'
        peers:
          - swp49
          - swp51
'''
HOST = '''vrfs:
  default:
    bgp:
      bgp_profile: UL
  tenant:
    bgp:
      peers:
        swp7: {}
        10.0.0.2: {}
mlag:
  peerlink_members:
    - swp31
interfaces:
  swp1:
    description: host
  swp7:
    description: to_fw
  swp31: {}
  swp49:
    description: to_spine-01
  swp51:
    description: to_spine-02
    sw_port_profile: other
'''
UNDERLAY = 'BGP unnumbered peer in vrf default'
TENANT = 'BGP unnumbered peer in vrf tenant'
PEERLINK = 'MLAG peerlink member'


class FabricPortRuleTests(unittest.TestCase):
    def test_lists_unnumbered_peers_of_every_source_and_peerlink_members(self):
        config = {'vrfs': {'default': {'bgp': {'bgp_profile': 'UNDERLAY', 'peers': ['swp7', '10.0.0.1']}},
                           'tenant': {'bgp': {'bgp_profile': 'OVERLAY',
                                              'peers': {'swp9': {'weight': 1}, '10.9.9.9': {}, 'fd00::1': {}}}}},
                  'mlag': {'peerlink_members': ['swp31', 'swp32']}}
        profiles = {'UNDERLAY': {'peer_groups': {'UL': {'peers': ['swp1', 'swp2']}, 'AUTO': {'peer_type': 'external'},
                                                 'MAP': {'peers': {'swp3': {}, 'peerlink.4094': {}}},
                                                 'EMPTY': {'peers': None}}},
                    'OVERLAY': {}}
        self.assertEqual(fabric_ports(config, profiles), {
            'swp7': UNDERLAY, 'swp1': UNDERLAY, 'swp2': UNDERLAY, 'swp3': UNDERLAY, 'peerlink.4094': UNDERLAY,
            'swp9': TENANT, 'swp31': PEERLINK, 'swp32': PEERLINK})

    def test_follows_peer_group_overrides_like_the_role(self):
        profiles = {'UL': {'peer_groups': {'G': {'peers': ['swp1', 'swp2']}}}}
        bgp = {'bgp_profile': 'UL'}
        self.assertEqual(sorted(fabric_ports({'vrfs': {'default': {'bgp': bgp}}}, profiles)), ['swp1', 'swp2'])
        top = {'vrfs': {'default': {'bgp': bgp}}, 'bgp_peer_group_overrides': {'G': {'peers': ['swp6']}}}
        self.assertEqual(sorted(fabric_ports(top, profiles)), ['swp6'])
        both = {'vrfs': {'default': {'bgp': dict(bgp, peer_group_overrides={'G': {'peers': {'swp5': {}}}})}},
                'bgp_peer_group_overrides': {'G': {'peers': ['swp6']}}}
        self.assertEqual(sorted(fabric_ports(both, profiles)), ['swp5'])
        # An override without peers leaves the peers of the profile in place
        empty = {'vrfs': {'default': {'bgp': bgp}}, 'bgp_peer_group_overrides': {'G': {'peers': []}}}
        self.assertEqual(sorted(fabric_ports(empty, profiles)), ['swp1', 'swp2'])

    def test_the_first_reason_found_for_a_port_is_kept(self):
        config = {'vrfs': {'default': {'bgp': {'peers': ['swp31']}}}, 'mlag': {'peerlink_members': ['swp31']}}
        self.assertEqual(fabric_ports(config, {}), {'swp31': UNDERLAY})

    def test_malformed_input_names_no_port(self):
        self.assertEqual(fabric_ports(None, None), {})
        self.assertEqual(fabric_ports({'vrfs': [], 'mlag': 'x'}, {'P': None}), {})
        self.assertEqual(fabric_ports({'vrfs': {'default': {'bgp': {'bgp_profile': 'MISSING'}}}}, {}), {})
        self.assertEqual(fabric_ports({'vrfs': {'default': None, 'a': {'bgp': 'x'}, 'b': {'bgp': {'peers': 'swp1'}}},
                                       'mlag': {'peerlink_members': {'swp31': {}, 7: {}}}},
                                      {'P': {'peer_groups': ['G']}}), {'swp31': PEERLINK})


class Inventory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.all = self.root / 'inventory/group_vars/all'
        self.all.mkdir(parents=True)
        (self.all / 'sw_port_profiles.yaml').write_text('sw_port_profiles:\n  new: {}\n  other: {}\n')
        (self.all / 'bgp_profiles.yaml').write_text(BGP)
        (self.root / 'inventory/inventory.ini').write_text('[leaf]\nleaf1 ansible_host=10.0.0.1\n')
        self.host = self.root / 'inventory/host_vars/leaf1.yaml'
        self.host.parent.mkdir()
        self.host.write_text(HOST)

    def run_heredoc(self, function, **env):
        output = io.StringIO()
        with mock.patch.dict(os.environ, ANSIBLE_DIR=str(self.root), **env), contextlib.redirect_stdout(output):
            try:
                exec(compile(heredoc(function), function, 'exec'), {})
            except SystemExit:
                pass
        return json.loads(output.getvalue())

    def migrate(self, ports, **extra):
        request = self.root / 'request.json'
        request.write_text(json.dumps(dict(extra, changes={'leaf1': {'interfaces': ports}})))
        return self.run_heredoc('migrate_port_profiles', POST_DATA_FILE=str(request))


class BgpProfilesFileTests(Inventory):
    def test_profiles_are_read_from_group_vars_all(self):
        self.assertEqual(load_bgp_profiles(self.root), {'UL': {'peer_groups': {'G': {'peers': ['swp49', 'swp51']}}}})

    def test_a_missing_file_or_key_names_no_profile(self):
        (self.all / 'bgp_profiles.yaml').write_text('other: 1\n')
        self.assertEqual(load_bgp_profiles(self.root), {})
        (self.all / 'bgp_profiles.yaml').write_text('- a\n')
        self.assertEqual(load_bgp_profiles(self.root), {})
        (self.all / 'bgp_profiles.yaml').unlink()
        self.assertEqual(load_bgp_profiles(self.root), {})

    def test_an_unparsable_file_is_an_error(self):
        (self.all / 'bgp_profiles.yaml').write_text('bgp_profiles: [\n')
        with self.assertRaises(Exception):
            load_bgp_profiles(self.root)

    def test_values_with_ansible_tags_do_not_hide_the_peers(self):
        (self.all / 'bgp_profiles.yaml').write_text(TAGGED_BGP)
        group = load_bgp_profiles(self.root)['UL']['peer_groups']['G']
        self.assertEqual(group['peers'], ['swp49', 'swp51'])
        self.assertEqual(group['description'], 'underlay {{ not_a_template }}')
        # Tagged collections and nested tags are read as plain data too
        (self.all / 'bgp_profiles.yaml').write_text(
            'bgp_profiles:\n  UL:\n    peer_groups:\n      G:\n        peers: !custom [swp49, !unsafe swp51]\n'
            '        options: !custom {key: !unsafe value}\n')
        self.assertEqual(load_bgp_profiles(self.root)['UL']['peer_groups']['G'],
                         {'peers': ['swp49', 'swp51'], 'options': {'key': 'value'}})

    def test_a_tag_that_builds_a_python_object_is_still_refused(self):
        (self.all / 'bgp_profiles.yaml').write_text(BGP + '    built: !!python/name:os.system\n')
        with self.assertRaises(yaml.YAMLError):
            load_bgp_profiles(self.root)


class MigrateRefusesFabricPorts(Inventory):
    def test_first_assignment_and_reassignment_are_skipped_with_the_reason(self):
        first = {'old': '', 'new': 'new'}
        result = self.migrate({'swp1': first, 'swp7': first, 'swp31': first, 'swp49': first,
                               'swp51': {'old': 'other', 'new': 'new'}})
        self.assertTrue(result['success'], result)
        self.assertEqual((result['total_applied'], result['total_skipped']), (1, 4))
        suffix = ': fabric ports cannot carry a sw_port_profile'
        self.assertEqual({s['name']: s['reason'] for s in result['results']['leaf1']['skipped']}, {
            'swp7': TENANT + suffix, 'swp31': PEERLINK + suffix,
            'swp49': UNDERLAY + suffix, 'swp51': UNDERLAY + suffix})
        self.assertEqual({s['section'] for s in result['results']['leaf1']['skipped']}, {'interfaces'})
        record = json.loads((self.root / '.migrations' / (result['plan_id'] + '.json')).read_text())
        self.assertEqual([e['name'] for e in record['changes']['leaf1']['applied']], ['swp1'])
        text = self.host.read_text()
        self.assertEqual(text.count('sw_port_profile: new'), 1)
        self.assertIn('sw_port_profile: other', text)

    def test_a_plan_of_fabric_ports_only_writes_nothing(self):
        for dry_run in (True, False):
            result = self.migrate({'swp49': {'old': '', 'new': 'new'}}, dry_run=dry_run)
            self.assertTrue(result['success'], result)
            self.assertEqual((result['total_applied'], result['plan_id']), (0, None))
        self.assertEqual(self.host.read_text(), HOST)
        self.assertFalse((self.root / '.migrations').exists())

    def test_a_bond_named_as_a_peer_is_refused_too(self):
        self.host.write_text(HOST.replace('        swp7: {}\n', '        swp7: {}\n        bond9: {}\n')
                             + 'bonds:\n  bond9:\n    description: to_fw\n')
        request = self.root / 'request.json'
        request.write_text(json.dumps({'dry_run': True, 'changes': {'leaf1': {
            'bonds': {'bond9': {'old': '', 'new': 'new'}}}}}))
        result = self.run_heredoc('migrate_port_profiles', POST_DATA_FILE=str(request))
        self.assertEqual(result['results']['leaf1'], {'applied': 0, 'skipped': [{
            'section': 'bonds', 'name': 'bond9',
            'reason': TENANT + ': fabric ports cannot carry a sw_port_profile'}]})

    def test_a_port_missing_from_host_vars_keeps_its_own_reason(self):
        self.host.write_text(HOST.replace('  swp49:\n    description: to_spine-01\n', ''))
        result = self.migrate({'swp49': {'old': '', 'new': 'new'}}, dry_run=True)
        self.assertEqual(result['results']['leaf1']['skipped'],
                         [{'section': 'interfaces', 'name': 'swp49', 'reason': 'not found in host_vars'}])

    def test_removing_a_profile_from_a_fabric_port_stays_possible(self):
        result = self.migrate({'swp51': {'old': 'other', 'new': ''}})
        self.assertEqual((result['total_applied'], result['total_skipped']), (1, 0), result)
        self.assertNotIn('sw_port_profile', self.host.read_text())

    def test_ansible_tags_in_the_profiles_file_do_not_block_the_migration(self):
        (self.all / 'bgp_profiles.yaml').write_text(TAGGED_BGP)
        first = {'old': '', 'new': 'new'}
        result = self.migrate({'swp1': first, 'swp49': first})
        self.assertTrue(result['success'], result)
        self.assertEqual((result['total_applied'], result['total_skipped']), (1, 1))
        self.assertEqual(result['results']['leaf1']['skipped'], [{
            'section': 'interfaces', 'name': 'swp49',
            'reason': UNDERLAY + ': fabric ports cannot carry a sw_port_profile'}])
        # Rollback removes profiles and has to keep working as well
        result = self.migrate({'swp1': {'old': 'new', 'new': ''}, 'swp51': {'old': 'other', 'new': ''}})
        self.assertEqual((result.get('total_applied'), result.get('total_skipped')), (2, 0), result)
        self.assertNotIn('sw_port_profile', self.host.read_text())

    def test_missing_profiles_file_keeps_host_vars_rules_and_broken_file_refuses(self):
        (self.all / 'bgp_profiles.yaml').unlink()
        result = self.migrate({'swp49': {'old': '', 'new': 'new'}, 'swp7': {'old': '', 'new': 'new'}}, dry_run=True)
        self.assertEqual((result['total_applied'], result['total_skipped']), (1, 1))
        self.assertEqual([s['name'] for s in result['results']['leaf1']['skipped']], ['swp7'])
        (self.all / 'bgp_profiles.yaml').write_text('bgp_profiles: [\n')
        result = self.migrate({'swp1': {'old': '', 'new': 'new'}})
        self.assertFalse(result['success'])
        self.assertTrue(result['error'].startswith('Cannot read bgp_profiles.yaml:'), result)
        self.assertEqual(self.host.read_text(), HOST)
        self.assertFalse((self.root / '.migrations').exists())


class GetDeviceListsFabricPorts(Inventory):
    def test_fabric_ports_are_part_of_the_device_reply(self):
        result = self.run_heredoc('get_device', DEVICE_HOSTNAME='leaf1')
        self.assertTrue(result['success'], result)
        self.assertEqual(result['fabric_ports'],
                         {'swp49': UNDERLAY, 'swp51': UNDERLAY, 'swp7': TENANT, 'swp31': PEERLINK})
        # revision and vlan_profiles_revision are the file revisions Fabric
        # Config posts back with a save (test_ansible_staleness_*.py);
        # host_vars_file is the file its Git Reset resets; vxlan_int_unsure
        # lists the VRFs the group-level vxlan_int mappings differ on;
        # group_vrr_ip says whether a group file sets the side of a pair
        self.assertEqual(sorted(result), ['config', 'device_info', 'fabric_ports', 'group_vrr_ip', 'host_vars_file',
                                          'host_vars_warning', 'port_profiles', 'revision', 'success',
                                          'vlan_profiles', 'vlan_profiles_revision', 'vlan_to_vrf',
                                          'vxlan_int_mapping', 'vxlan_int_unsure'])

    def test_an_unreadable_profiles_file_does_not_fail_the_reply(self):
        (self.all / 'bgp_profiles.yaml').write_text('bgp_profiles: [\n')
        result = self.run_heredoc('get_device', DEVICE_HOSTNAME='leaf1')
        self.assertTrue(result['success'], result)
        self.assertEqual(sorted(result['fabric_ports']), ['swp31', 'swp7'])
        (self.all / 'bgp_profiles.yaml').unlink()
        result = self.run_heredoc('get_device', DEVICE_HOSTNAME='leaf1')
        self.assertTrue(result['success'], result)
        self.assertEqual(sorted(result['fabric_ports']), ['swp31', 'swp7'])

    def test_ansible_tags_in_the_profiles_file_keep_the_profile_peers(self):
        (self.all / 'bgp_profiles.yaml').write_text(TAGGED_BGP)
        result = self.run_heredoc('get_device', DEVICE_HOSTNAME='leaf1')
        self.assertTrue(result['success'], result)
        self.assertEqual(result['fabric_ports'],
                         {'swp49': UNDERLAY, 'swp51': UNDERLAY, 'swp7': TENANT, 'swp31': PEERLINK})

    def test_a_device_without_host_vars_has_no_fabric_ports(self):
        self.host.unlink()
        result = self.run_heredoc('get_device', DEVICE_HOSTNAME='leaf1')
        self.assertTrue(result['success'], result)
        self.assertEqual(result['fabric_ports'], {})


class BounceRefusesFabricPorts(Inventory):
    def plan(self, *entries):
        (self.root / '.migrations').mkdir(exist_ok=True)
        (self.root / '.migrations/plan-1.json').write_text(json.dumps(
            {'id': 'plan-1', 'changes': {'leaf1': {'applied': list(entries)}}}))

    def test_fabric_ports_are_never_bounced(self):
        self.host.write_text(HOST.replace('  swp1:\n    description: host\n',
                                          '  swp1:\n    description: host\n    sw_port_profile: new\n'))
        host_port = {'section': 'interfaces', 'name': 'swp1', 'old': None, 'new': 'new'}
        self.plan(host_port)
        self.assertEqual(prepare(self.root, 'plan-1', 'leaf1,localhost')[0]['vars']['nfa_bounce_ports'],
                         {'leaf1': ['swp1']})
        self.plan(host_port, {'section': 'interfaces', 'name': 'swp51', 'old': 'new', 'new': 'other'})
        with self.assertRaisesRegex(ValueError, r'^leaf1/swp51 is a fabric port \(BGP unnumbered peer in vrf default\)'
                                                r' and must not be bounced; deploy without the port bounce$'):
            prepare(self.root, 'plan-1', 'leaf1,localhost')
        # A plan that removed the profile from such a port is not bounced either
        self.plan({'section': 'interfaces', 'name': 'swp31', 'old': 'new', 'new': None})
        with self.assertRaisesRegex(ValueError, r'^leaf1/swp31 is a fabric port \(MLAG peerlink member\)'):
            prepare(self.root, 'plan-1', 'leaf1')

    def test_ansible_tags_in_the_profiles_file_do_not_stop_the_bounce(self):
        self.host.write_text(HOST.replace('  swp1:\n    description: host\n',
                                          '  swp1:\n    description: host\n    sw_port_profile: new\n'))
        (self.all / 'bgp_profiles.yaml').write_text(TAGGED_BGP)
        host_port = {'section': 'interfaces', 'name': 'swp1', 'old': None, 'new': 'new'}
        self.plan(host_port)
        self.assertEqual(prepare(self.root, 'plan-1', 'leaf1,localhost')[0]['vars']['nfa_bounce_ports'],
                         {'leaf1': ['swp1']})
        self.plan(host_port, {'section': 'interfaces', 'name': 'swp51', 'old': 'new', 'new': 'other'})
        with self.assertRaisesRegex(ValueError, r'^leaf1/swp51 is a fabric port \(BGP unnumbered peer in vrf default\)'):
            prepare(self.root, 'plan-1', 'leaf1,localhost')

    def test_an_unparsable_profiles_file_stops_the_bounce_before_the_deploy(self):
        self.host.write_text(HOST.replace('  swp1:\n    description: host\n',
                                          '  swp1:\n    description: host\n    sw_port_profile: new\n'))
        self.plan({'section': 'interfaces', 'name': 'swp1', 'old': None, 'new': 'new'})
        (self.all / 'bgp_profiles.yaml').write_text('bgp_profiles: [\n')
        with self.assertRaises(Exception):
            prepare(self.root, 'plan-1', 'leaf1')


class ReadmeTests(unittest.TestCase):
    def test_fabric_uplinks_are_named_among_the_excluded_ports(self):
        readme = (Path(__file__).resolve().parents[1] / 'README.md').read_text()
        start = readme.index('\n### Fabric Migration\n')
        text = ' '.join(readme[start:readme.index('\n### ', start + 1)].split())
        self.assertIn('L3 interfaces, ports with sub-interfaces, fabric uplinks, bond members, breakout parents and management interfaces '
                      'are excluded from profile migration.', text)
        self.assertIn('BGP unnumbered neighbor', text)
        self.assertIn('`mlag.peerlink_members`', text)
        self.assertIn('the server refuses to set a profile on them (removing one stays possible)', text)


if __name__ == '__main__':
    unittest.main()
