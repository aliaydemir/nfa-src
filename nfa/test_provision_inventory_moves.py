"""Exercise Provision Save through both inventory files, including IP cycles."""

import io
import itertools
import json
from unittest import mock
import sys
import unittest

import yaml

from nfa.test_dhcp_multi_pool import ApiFixture, extract_source


class InventoryMoveTests(ApiFixture):
    def setUp(self):
        super().setUp()
        self.devices_file = self.nfa_dir / 'devices.yaml'
        self.conf.write_text(
            'subnet 10.0.0.0 netmask 255.255.255.0 { '
            'option routers 10.0.0.254; range 10.0.0.200 10.0.0.220; }\n'
            f'include "{self.hosts}";\n')
        self.hosts.write_text('')
        self.api['io'] = io
        exec(compile(extract_source('sync_bindings_to_devices_yaml'),
                     'provision-api.sh', 'exec'), self.api)

    def original(self, count=3, flat=False):
        # A new subtest starts from a new saved inventory too. Replacing
        # only devices.yaml simulates an independent IPAM edit.
        self.write_inventory([dict(self.binding(i, f'10.0.0.{i}'), role='old-role')
                              for i in range(1, count + 1)])
        self.hosts.write_text('')
        devices = {
            f'10.0.0.{index}': {
                'hostname': f'leaf{index}', 'username': f'admin{index}',
                'role': 'old-role', 'options': {'port': 2200 + index},
            } for index in range(1, count + 1)
        }
        document = dict(devices) if flat else {'devices': devices}
        document['defaults'] = {'username': 'cumulus'}
        document['endpoint_hosts'] = ['endpoint1']
        self.devices_file.write_text(yaml.safe_dump(document, sort_keys=False))
        return devices

    def binding(self, index, ip, hostname=None):
        return {'hostname': hostname or f'leaf{index}', 'ip': ip,
                'mac': f'aa:bb:cc:dd:ee:{index:02x}', 'role': 'leaf',
                'dhcp': True}

    def assert_saved(self, bindings, *, expect_dhcp_validation=True, **extra):
        validated_before = len(self.calls['validated'])
        response = self.save_bindings(bindings, sync_devices=True,
                                      revision=self.api['inventory_revision'](),
                                      **extra)
        self.assertTrue(response['success'], response)
        self.assertEqual(len(self.calls['validated']) > validated_before, expect_dhcp_validation)
        saved = json.loads(self.inventory.read_text())['bindings']
        self.assertEqual({b['hostname']: b['ip'] for b in saved},
                         {b['hostname']: b['ip'] for b in bindings})
        document = yaml.safe_load(self.devices_file.read_text())
        self.assertEqual(document['defaults'], {'username': 'cumulus'})
        self.assertEqual(document['endpoint_hosts'], ['endpoint1'])
        return document.get('devices', document)

    def test_swaps_and_three_host_cycles_preserve_metadata_in_every_order(self):
        for count in (2, 3):
            bindings = [self.binding(index, f'10.0.0.{index % count + 1}')
                        for index in range(1, count + 1)]
            for order in itertools.permutations(bindings):
                with self.subTest(count=count, order=[b['hostname'] for b in order]):
                    original = self.original(count)
                    devices = self.assert_saved(list(order))
                    self.assertEqual(len(devices), count)
                    for index, binding in enumerate(bindings, 1):
                        expected = dict(original[f'10.0.0.{index}'], role='leaf')
                        self.assertEqual(devices[binding['ip']], expected)

    def test_swap_survives_pyyaml_fallback_and_legacy_flat_layout(self):
        for flat in (False, True):
            with self.subTest(flat=flat), mock.patch.dict(
                    sys.modules, {'ruamel': None, 'ruamel.yaml': None}):
                self.original(2, flat=flat)
                devices = self.assert_saved([
                    self.binding(1, '10.0.0.2'), self.binding(2, '10.0.0.1')])
                self.assertEqual(devices['10.0.0.2']['username'], 'admin1')
                self.assertEqual(devices['10.0.0.1']['username'], 'admin2')
                from nfa import parse_devices
                parsed = parse_devices.get_all_devices(parse_devices.load_devices_yaml(self.devices_file))
                self.assertEqual({(ip, user) for ip, user, _, _ in parsed},
                                 {('10.0.0.2', 'admin1'), ('10.0.0.1', 'admin2')})

    def test_explicit_rename_and_address_change_move_one_record_with_its_overrides(self):
        original = self.original(2)
        self.write_inventory([dict(self.binding(i, f'10.0.0.{i}'), role='old-role') for i in (1, 2)])
        bindings = [dict(self.binding(1, '10.0.0.3', 'renamed'), renamed_from='leaf1'),
                    self.binding(2, '10.0.0.2')]
        devices = self.assert_saved(bindings)
        self.assertEqual(set(devices), {'10.0.0.2', '10.0.0.3'})
        self.assertEqual(devices['10.0.0.3'], dict(original['10.0.0.1'], hostname='renamed', role='leaf'))
        self.assertNotIn('renamed_from', self.inventory.read_text())

    def test_rename_rejects_disagreement_about_original_address(self):
        self.original(2)
        self.write_inventory([self.binding(1, '10.0.0.99')])
        before = self.devices_file.read_bytes()
        binding = dict(self.binding(1, '10.0.0.3', 'renamed'), renamed_from='leaf1')
        response = self.save_bindings([binding], sync_devices=True)
        self.assertFalse(response['success'])
        self.assertEqual(self.devices_file.read_bytes(), before)

    def test_moving_a_binding_to_planned_retires_only_its_original_device(self):
        self.original(2)
        self.write_inventory([dict(self.binding(i, f'10.0.0.{i}'), role='old-role') for i in (1, 2)])
        renamed = dict(self.binding(1, '10.0.0.3', 'renamed'), renamed_from='leaf1', mac='-')
        devices = self.assert_saved([renamed, self.binding(2, '10.0.0.2')])
        self.assertEqual(list(devices), ['10.0.0.2'])
        self.assertEqual(devices['10.0.0.2']['username'], 'admin2')
        self.assertNotIn('10.0.0.1', self.hosts.read_text())
        self.assertNotIn('10.0.0.3', self.hosts.read_text())

    def test_same_ip_hostname_change_keeps_overrides_and_removes_old_role(self):
        self.original(1)
        self.write_inventory([self.binding(1, '10.0.0.1')])
        binding = dict(self.binding(1, '10.0.0.1', 'leaf-renamed'), role='', renamed_from='leaf1')
        devices = self.assert_saved([binding])
        self.assertEqual(devices['10.0.0.1'], {
            'hostname': 'leaf-renamed', 'username': 'admin1',
            'options': {'port': 2201},
        })

    def test_new_host_at_vacated_ip_does_not_steal_moving_host_credentials(self):
        for reverse in (False, True):
            self.original(1)
            bindings = [self.binding(1, '10.0.0.2'),
                        self.binding(2, '10.0.0.1')]
            devices = self.assert_saved(bindings[::-1] if reverse else bindings)
            self.assertEqual(devices['10.0.0.2']['username'], 'admin1')
            self.assertEqual(devices['10.0.0.1'], 'leaf2 @leaf')

    def test_independent_ipam_changes_survive_new_planned_and_renamed_rows(self):
        for mode in ('planned', 'disabled', 'new', 'renamed', 'removed'):
            with self.subTest(mode=mode):
                self.original(1)
                old = dict(self.binding(1, '10.0.0.1' if mode == 'renamed' else '10.0.0.5'),
                           commented=mode == 'disabled')
                if mode == 'planned':
                    old['mac'] = '-'
                self.write_inventory([] if mode == 'new' else [old])
                proposed = dict(old, hostname='leaf3', renamed_from='leaf1') if mode == 'renamed' else old
                before = self.devices_file.read_bytes()
                reply = self.save_bindings([] if mode == 'removed' else [proposed], sync_devices=True,
                                           remove_devices=['leaf1'] if mode == 'removed' else [])
                self.assertFalse(reply['success'], reply)
                self.assertIn('IPAM', reply['error'])
                self.assertEqual(self.devices_file.read_bytes(), before)
                self.assertFalse(self.calls['transactions'])

    def test_every_difference_is_named_in_one_answer(self):
        self.original(6)
        rows = [dict(self.binding(i, f'10.0.0.{i}'), role='old-role') for i in range(1, 7)]
        rows[4]['mac'] = '-'
        self.write_inventory(rows)
        document = yaml.safe_load(self.devices_file.read_text())
        devices = document['devices']
        devices['10.0.0.1']['role'] = 'spine'
        del devices['10.0.0.2']['role']
        devices['10.0.0.33'] = devices.pop('10.0.0.3')
        del devices['10.0.0.4']
        self.devices_file.write_text(yaml.safe_dump(document))
        before = self.devices_file.read_bytes(), self.inventory.read_bytes()
        edited = rows[:5] + [dict(rows[5], serial='SN6')]
        reply = self.save_bindings(edited, sync_devices=True)
        self.assertFalse(reply['success'], reply)
        self.assertEqual([tuple(row.values()) for row in reply['differences']], [
            ('leaf5', 'not active', '10.0.0.5'),
            ('leaf1', 'role old-role', 'role spine'),
            ('leaf2', 'role old-role', 'no role'),
            ('leaf3', '10.0.0.3', '10.0.0.33'),
            ('leaf4', '10.0.0.4', '')])
        self.assertEqual(reply['error'], (
            '5 devices differ between Inventory and devices.yaml. '
            'leaf5: not active in Inventory, 10.0.0.5 in devices.yaml; '
            'leaf1: role old-role in Inventory, role spine in devices.yaml; '
            'leaf2: role old-role in Inventory, no role in devices.yaml; '
            'leaf3: 10.0.0.3 in Inventory, 10.0.0.33 in devices.yaml; '
            'leaf4: 10.0.0.4 in Inventory, not in devices.yaml. '
            'Review IPAM changes, reconcile these bindings or explicitly rebuild devices.yaml.'))
        self.assertEqual((self.devices_file.read_bytes(), self.inventory.read_bytes()), before)
        self.assertFalse(self.calls['transactions'])
        # Following the list is enough: one more save, not one per device.
        adopted = [dict(rows[0], role='spine'), dict(rows[1], role=''), dict(rows[2], ip='10.0.0.33'),
                   dict(rows[4], mac='aa:bb:cc:dd:ee:05'), edited[5]]
        saved = self.assert_saved(adopted, remove_devices=['leaf4'])
        self.assertEqual(set(saved), {f'10.0.0.{i}' for i in (1, 2, 33, 5, 6)})
        self.assertEqual(saved['10.0.0.1']['role'], 'spine')
        self.assertNotIn('role', saved['10.0.0.2'])

    def test_only_the_device_that_differs_is_named(self):
        self.original(2)
        self.write_inventory([dict(self.binding(i, f'10.0.0.{i}'), role='leaf') for i in (1, 2)])
        document = yaml.safe_load(self.devices_file.read_text())
        document['devices']['10.0.0.2']['role'] = 'leaf'
        self.devices_file.write_text(yaml.safe_dump(document))
        reply = self.save_bindings([self.binding(1, '10.0.0.1'), self.binding(2, '10.0.0.2')], sync_devices=True)
        self.assertIn('1 device differs between Inventory and devices.yaml. '
                      'leaf1: role leaf in Inventory, role old-role in devices.yaml. ', reply['error'])
        self.assertNotIn('leaf2', reply['error'])

    def test_a_list_without_roles_takes_those_of_the_address_plan(self):
        """devices.yaml came from the plan, with roles, and the list of the supplier has none: every switch "differs"."""
        self.original(3)
        self.inventory.write_text('{}')
        document = yaml.safe_load(self.devices_file.read_text())
        document['devices']['10.0.0.3'].pop('role')
        self.devices_file.write_text(yaml.safe_dump(document))
        rows = [dict(self.binding(1, '10.0.0.1'), role=''), dict(self.binding(2, '10.0.0.2'), role='', hostname='LEAF2'), dict(self.binding(3, '10.0.0.3'), role='')]
        saved = self.assert_saved(rows)
        self.assertEqual([saved[f'10.0.0.{i}'].get('role') for i in (1, 2, 3)], ['old-role', 'old-role', None])
        self.assertEqual([row['role'] for row in json.loads(self.inventory.read_text())['bindings']], ['old-role', 'old-role', ''])
        # A second save agrees with the first one, and a role that is taken away later is taken away
        rows = json.loads(self.inventory.read_text())['bindings']
        self.assert_saved(rows, expect_dhcp_validation=False)
        rows[0]['role'] = ''
        self.assertNotIn('role', self.assert_saved(rows, expect_dhcp_validation=False)['10.0.0.1'])

    def test_first_save_cannot_claim_a_different_ipam_address(self):
        for mode in ('empty', 'absent', 'planned', 'legacy'):
            with self.subTest(mode=mode):
                self.original(1)
                self.inventory.write_text('{}')
                if mode == 'absent':
                    self.inventory.unlink()
                proposed = self.binding(1, '10.0.0.5')
                if mode == 'planned':
                    proposed['mac'] = '-'
                if mode == 'legacy':
                    self.hosts.write_text(self.api['generate_dhcp_hosts']([proposed])[0])
                before = self.devices_file.read_bytes(), self.hosts.read_bytes()
                reply = self.save_bindings([proposed], sync_devices=True)
                self.assertFalse(reply['success'], reply)
                self.assertIn('IPAM', reply['error'])
                self.assertEqual(before, (self.devices_file.read_bytes(), self.hosts.read_bytes()))
                self.assertFalse(self.calls['transactions'])

    def test_move_to_unrelated_monitored_host_is_rejected_without_writes(self):
        self.original(2)
        inventory = self.inventory.read_bytes()
        before = self.devices_file.read_bytes()
        response = self.save_bindings([self.binding(1, '10.0.0.2')],
                                      sync_devices=True)
        self.assertFalse(response['success'], response)
        self.assertIn('already used', response['error'])
        self.assertEqual(self.devices_file.read_bytes(), before)
        self.assertEqual(self.hosts.read_text(), '')
        self.assertEqual(self.inventory.read_bytes(), inventory)

    def test_renaming_a_disabled_or_planned_binding_keeps_its_account(self):
        for disabled_first in (True, False):
            with self.subTest(disabled_first=disabled_first):
                self.original(1)
                row = dict(self.binding(1, '10.0.0.1'), serial='SN1', role='old-role')
                self.write_inventory([row])
                if disabled_first:
                    self.assert_saved([dict(row, commented=True)])
                pending = dict(row, hostname='leaf3', renamed_from='leaf1', mac='-')
                self.assert_saved([pending], expect_dhcp_validation=not disabled_first)
                self.assertEqual(yaml.safe_load(self.devices_file.read_text())[
                    'inactive_ssh_users']['leaf3']['username'], 'admin1')
                active = self.assert_saved([dict(row, hostname='leaf3')])
                self.assertEqual(active['10.0.0.1']['username'], 'admin1')

    def test_ipam_projection_restores_account_only_if_identity_matches_and_user_is_implicit(self):
        for mode in ('implicit', 'explicit', 'replaced'):
            with self.subTest(mode=mode):
                self.original(1)
                row = dict(self.binding(1, '10.0.0.1'), serial='SN1', role='old-role')
                self.write_inventory([row])
                self.assert_saved([dict(row, commented=True)])
                doc = yaml.safe_load(self.devices_file.read_text())
                current = {'hostname': 'leaf1', 'role': 'old-role', 'options': {'port': 2201}}
                if mode == 'explicit':
                    current['username'] = 'ipamuser'
                if mode == 'replaced':
                    row['serial'] = 'SN2'
                doc['devices'] = {'10.0.0.1': current}
                self.devices_file.write_text(yaml.safe_dump(doc))
                active = self.assert_saved([row])['10.0.0.1']
                self.assertEqual(active.get('username'), {
                    'implicit': 'admin1', 'explicit': 'ipamuser', 'replaced': None}[mode])
                self.assertEqual(active['options'], {'port': 2201})

    def test_inventory_accepts_collector_compatible_ansible_roles(self):
        for role in ('_east_leaf', 'e' * 65):
            with self.subTest(role=role):
                self.original(1)
                row = self.binding(1, '10.0.0.1')
                original = self.api['generate_dhcp_hosts']([row])[0]
                self.hosts.write_text(original)
                role_row = self.assert_saved([dict(row, role=role)], expect_dhcp_validation=False)['10.0.0.1']
                self.assertEqual(self.hosts.read_text(), original)
                self.assertEqual(role_row['role'], role)

    def test_new_binding_cannot_take_a_monitored_only_address(self):
        self.original(1)
        before = self.devices_file.read_bytes()
        response = self.save_bindings([self.binding(3, '10.0.0.1')], sync_devices=True)
        self.assertFalse(response['success'])
        self.assertIn('already used', response['error'])
        self.assertEqual(self.devices_file.read_bytes(), before)
        self.assertFalse(self.calls['transactions'])

    def test_a_renamed_switch_keeps_its_handover_state(self):
        """It was back in Commissioning, and nobody who had taken it over saw it any more."""
        tracking = self.nfa_dir / 'tracking.yaml'
        def states(**switches):
            tracking.write_text(yaml.safe_dump({'version': 1, 'default_state': 'commissioning', 'switches': {
                name: {'state': state, 'changed_by': 'ops'} for name, state in switches.items()}}))
        def saved():
            return {name: row['state'] for name, row in yaml.safe_load(tracking.read_text())['switches'].items()}
        row = lambda i, name=None: dict(self.binding(i, f'10.0.0.{i}', name), role='old-role',
                                        **({'renamed_from': f'leaf{i}'} if name else {}))
        for names, expected in ((('border1', None, None), {'leaf2': 'commissioning', 'gone': 'handed_over', 'border1': 'handed_over'}),
                                (('leaf2', 'leaf1', None), {'gone': 'handed_over', 'leaf2': 'handed_over', 'leaf1': 'commissioning'}),
                                (('Leaf1', None, None), {'leaf2': 'commissioning', 'gone': 'handed_over', 'Leaf1': 'handed_over'}),
                                ((None, None, 'gone'), {'leaf1': 'handed_over', 'leaf2': 'commissioning'})):
            with self.subTest(names=names):
                self.original(3)
                states(leaf1='handed_over', leaf2='commissioning', gone='handed_over')
                self.assert_saved([row(i, name) for i, name in enumerate(names, 1)])
                self.assertEqual(saved(), expected)
        # No rename, or a file that Handover itself refuses: it stays as it is, and the save goes on.
        self.original(3)
        for text in (tracking.read_text(), 'switches: [broken'):
            tracking.write_text(text)
            self.assert_saved([row(1, 'border1' if 'broken' in text else None), row(2), row(3)])
            self.assertEqual(tracking.read_text(), text)

    def test_a_renamed_switch_keeps_its_bmc_mappings(self):
        bmc = self.nfa_dir / 'bmc.yaml'
        def rows(*switches):
            return [{'switch': name, 'port': 'swp1', 'expected_mac': f'02:00:00:00:00:{number:02x}', 'hostname': f'server{number}', 'note': 'rack 5'}
                    for number, name in enumerate(switches, 1)]
        def saved():
            return {row['hostname']: row['switch'] for row in yaml.safe_load(bmc.read_text())['mappings'] if row['note'] == 'rack 5'}
        row = lambda i, name=None: dict(self.binding(i, f'10.0.0.{i}', name), role='old-role', **({'renamed_from': f'leaf{i}'} if name else {}))
        for names, before, expected in ((('border1', None), ('leaf1', 'leaf2'), ['border1', 'leaf2']), (('leaf2', 'leaf1'), ('leaf1', 'leaf2'), ['leaf2', 'leaf1']),
                                        # A spare that takes the name of a dead switch takes over its cables
                                        ((None, 'gone'), ('leaf1', 'gone'), ['leaf1', 'gone'])):
            with self.subTest(names=names):
                self.original(2)
                bmc.write_text(yaml.safe_dump({'version': 1, 'mappings': rows(*before)}))
                self.assert_saved([row(i, name) for i, name in enumerate(names, 1)])
                self.assertEqual(list(saved().values()), expected)
        # Only the names change in a file with comments, however a name is written
        text = """# rack 7 is wired crosswise since the move
version: 1
mappings:
  # --- rack 7 ---
  - switch: %s   # top
    port: swp1
    expected_mac: "02:00:00:00:00:01"   # label on the chassis
    hostname: server1
  - {switch: %s, port: swp1, expected_mac: "02:00:00:00:00:02", hostname: server2}
  # --- rack 8 ---
  - {hostname: leaf1, port: swp2, expected_mac: "02:00:00:00:00:03", switch: %s}
"""
        for names, before, after in ((('leaf2', 'leaf1'), ("'LEAF1'", 'leaf2', '"leaf1"'), ('leaf2', 'leaf1', 'leaf2')), (('0123', None), ('leaf1', 'leaf2', 'leaf2'), ("'0123'", 'leaf2', 'leaf2'))):
            with self.subTest(names=names):
                self.original(2)
                bmc.write_text(text % before)
                self.assert_saved([row(i, name) for i, name in enumerate(names, 1)])
                self.assertEqual(bmc.read_text(), text % after)
        self.original(2)
        bmc.write_text((text % ('&top leaf1', 'leaf2', '*top')))
        self.assert_saved([row(1, 'border1'), row(2)])
        self.assertEqual([entry['switch'] for entry in yaml.safe_load(bmc.read_text())['mappings']], ['border1', 'leaf2', 'border1'])
        # Both have a row for one port, or a file that its own page refuses: it stays, and the save goes on
        for text in (yaml.safe_dump({'version': 1, 'mappings': rows('leaf1', 'gone')}), 'mappings: {broken'):
            self.original(2)
            bmc.write_text(text)
            self.assert_saved([row(1, 'gone'), row(2)])
            self.assertEqual(bmc.read_text(), text)

    def test_a_spare_takes_the_name_of_a_deleted_switch_in_one_save(self):
        """The deletion was looked up by the new owner of the name: "Duplicate hostname"."""
        for address in ('10.0.0.2', '10.0.0.1'):
            with self.subTest(address=address):
                self.original(2)
                spare = dict(self.binding(2, address), hostname='leaf1', renamed_from='leaf2', role='old-role')
                devices = self.assert_saved([spare], remove_devices=['leaf1'])
                self.assertEqual({ip: (row['hostname'], row['username']) for ip, row in devices.items()}, {address: ('leaf1', 'admin2')})

    def test_explicit_remove_allows_reusing_an_occupied_ip(self):
        self.original(2)
        devices = self.assert_saved([self.binding(1, '10.0.0.2')],
                                    remove_devices=['leaf2'])
        self.assertEqual(list(devices), ['10.0.0.2'])
        self.assertEqual(devices['10.0.0.2']['username'], 'admin1')


if __name__ == '__main__':
    unittest.main()
