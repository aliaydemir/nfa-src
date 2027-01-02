"""IPv6 discovery stays read-only while explicit deployment verifies device identity.

Exercises actual extracted CGI functions with temporary files and mocked network
I/O; no SSH, ping, daemon or live device is used by these tests.
"""
import contextlib
import io
import ipaddress
import json
import os
import tempfile
from pathlib import Path
import re
import shlex
import socket
import subprocess
import types
import unittest
from unittest import mock
from concurrent.futures import ThreadPoolExecutor, as_completed

import yaml
from nfa.test_dhcp_multi_pool import ApiFixture, Emitted, ROOT, answers, extract_source


def binding(ip='2001:db8::10', hostname='leaf-v6', **extra):
    return dict({'hostname': hostname, 'ip': ip, 'mac': '-', 'role': 'leaf',
                 'dhcp': False, 'inv_status': 'active'}, **extra)


class ManagementInventoryTests(ApiFixture):
    def setUp(self):
        super().setUp()
        self.devices = self.nfa_dir / 'devices.yaml'
        self.devices.write_text('defaults:\n  username: cumulus\ndevices: {}\n')
        self.api.update(io=io)
        for name in ('render_inventory_devices_yaml', 'sync_bindings_to_devices_yaml',
                     'canonicalize_inventory_target', 'normalize_identity_mac', 'evaluate_device_identity',
                     'normalize_identity_serial', 'action_update_role', 'action_list_bindings'):
            exec(extract_source(name), self.api)

    def test_ipv6_defaults_to_monitor_only_and_ipv4_defaults_to_dhcp(self):
        ipv6 = binding('2001:0DB8:0:0:0:0:0:10')
        ipv6.pop('dhcp')
        ipv4 = binding('192.0.2.10', 'leaf-v4')
        ipv4.pop('dhcp')
        rows = self.api['normalize_inventory_bindings']([ipv6, ipv4])
        self.assertEqual(rows[0]['ip'], '2001:db8::10')
        self.assertFalse(rows[0]['dhcp'])
        self.assertTrue(rows[1]['dhcp'])
        self.assertFalse(self.api['normalize_inventory_bindings'](
            [binding(dhcp=True)])[0]['dhcp'])
        self.assertEqual(self.api['normalize_inventory_bindings'](
            [binding(inv_status='planned')])[0]['inv_status'], 'active')

    def test_rebuild_revision_cannot_acknowledge_a_later_addition(self):
        rows = [binding()]
        self.write_inventory(rows)
        revision = self.api['inventory_revision']()

        @contextlib.contextmanager
        def unlock_then_add(_):
            yield
            self.write_inventory(rows + [binding('2001:db8::11', 'another')])

        self.api.update(exclusive_file_lock=unlock_then_add)
        exec(extract_source('action_rebuild_devices_yaml'), self.api)
        self.api['POST_DATA'] = json.dumps({'bindings': rows, 'revision': revision})
        with self.assertRaises(Emitted) as event:
            self.api['action_rebuild_devices_yaml']()
        token = event.exception.payload['revision']
        self.assertNotEqual(token, self.api['inventory_revision']())
        for first in (False, True):
            result = self.save_bindings(rows, first_run=first, revision=token)
            self.assertEqual(result['error_code'], 'inventory_conflict')
            self.assertEqual(len(json.loads(self.inventory.read_text())['bindings']), 2)

    def test_placeholder_serial_is_missing_and_case_makes_no_other_device(self):
        for token in ('NA', 'N/A', 'none', ' Not Specified ', '-'):
            row = self.api['normalize_inventory_bindings']([binding(serial=token, mac='aa:bb:cc:dd:ee:11')])[0]
            self.assertEqual(row['serial'], '')
            self.assertTrue(self.api['evaluate_device_identity'](row, row['mac'], 'SN11')[0])
        # ZTP finds a switch by its serial number without looking at the case. Base Config
        # and Upgrade called the same switch another device.
        typed = dict(row, serial='sn11')
        self.assertEqual(self.api['evaluate_device_identity'](typed, row['mac'], 'SN11'), (True, 'Verified by MAC and serial'))
        self.assertEqual(self.api['evaluate_device_identity'](dict(typed, mac='-'), '', 'SN11'), (True, 'Verified by serial'))
        self.assertFalse(self.api['evaluate_device_identity'](typed, row['mac'], 'SN12')[0])

    def test_inventory_reassignment_checks_both_ztp_mapping_endpoints_before_commit(self):
        rows = [binding(f'192.168.100.{i}', f'leaf-{i}', serial=f'LAB1000{i}') for i in (1, 2)]
        mapping = Path(self.api['SERIAL_MAPPING_FILE'])
        mapping.write_text('lab10001 LEAF-1\nLAB10002 leaf-2\n')
        self.assertTrue(self.save_bindings(rows, sync_devices=True)['success'])
        revision = self.api['inventory_revision']()
        for changed in ([dict(r, serial=rows[1-i]['serial']) for i, r in enumerate(rows)],
                        [dict(rows[0], serial='NEW')], [dict(rows[0], hostname='other')]):
            result = self.save_bindings(changed, sync_devices=True, revision=revision)
            self.assertEqual(result['error_code'], 'identity_conflict')
            self.assertIn('ZTP mapping', result['error'])
            self.assertEqual(self.api['inventory_revision'](), revision)
        mapping.write_text('')
        self.assertTrue(self.save_bindings(changed, revision=revision)['success'])

    def test_missing_bindings_is_not_an_empty_inventory(self):
        self.write_inventory([binding()])
        before = self.inventory.read_bytes()
        exec(extract_source('action_rebuild_devices_yaml'), self.api)
        for action in ('_action_save_bindings_locked', 'action_rebuild_devices_yaml'):
            self.api['POST_DATA'] = '{"restart_dhcp":false}'
            with self.assertRaises(Emitted) as response:
                self.api[action]()
            self.assertFalse(response.exception.payload['success'])
            self.assertEqual(self.inventory.read_bytes(), before)
            self.assertFalse(self.calls['transactions'])

    def test_role_change_cannot_restore_a_device_removed_by_ipam(self):
        row = binding('192.168.100.11', 'leaf-1')
        self.write_inventory([row])
        self.devices.write_text('devices:\n  192.168.100.2: core-1 @spine\n')
        revision = self.api['inventory_revision']()
        changed = dict(row, role='spine')
        result = self.save_bindings([changed], sync_devices=True, revision=revision)
        self.assertFalse(result['success'])
        self.assertIn('IPAM', result['error'])
        self.api['POST_DATA'] = json.dumps(changed)
        with self.assertRaises(Emitted) as response:
            self.api['action_update_role']()
        self.assertIn('IPAM', response.exception.payload['error'])
        self.assertEqual(self.api['inventory_revision'](), revision)
        self.assertFalse(self.calls['transactions'])

    def test_unrelated_save_cannot_reverse_an_ipam_change(self):
        rows = [binding(), binding('2001:db8::11', 'other')]
        self.write_inventory(rows)
        for projected in ([], [binding('2001:db8::12')], [binding(role='border')]):
            self.devices.write_text(self.api['render_inventory_devices_yaml'](projected + rows[1:])[0])
            before = self.devices.read_bytes()
            result = self.save_bindings(
                [rows[0], dict(rows[1], role='spine')], sync_devices=True,
                revision=self.api['inventory_revision']())
            self.assertFalse(result['success'])
            self.assertIn('IPAM', result['error'])
            self.assertEqual(before, self.devices.read_bytes())
            self.assertFalse(self.calls['transactions'])

    def test_equivalent_ipv6_addresses_cannot_make_duplicate_inventory_rows(self):
        with self.assertRaisesRegex(ValueError, 'Duplicate ip'):
            self.api['normalize_inventory_bindings']([
                binding(), binding('2001:0db8:0:0:0:0:0:10', 'duplicate')])
        rows = self.api['normalize_inventory_bindings']([
            binding('fe80::1%eth0'), binding('fe80::1%eth1', 'other-link')])
        self.assertEqual(len(rows), 2)
        with self.assertRaisesRegex(ValueError, 'invalid IP'):
            self.api['normalize_inventory_bindings']([binding('fe80::1')])

    def test_save_checks_candidate_identity_against_current_cables_before_writing(self):
        names = ['leaf-a', 'leaf-b', 'leaf-c', 'leaf-b.east.example']
        rows = [binding('2001:db8::' + str(i), name)
                for i, name in enumerate(names, 1)]
        self.write_inventory(rows)
        self.devices.write_text(self.api['render_inventory_devices_yaml'](rows)[0])
        self.hosts.write_text('# original\n')
        original = {path: path.read_bytes() for path in
                    (self.inventory, self.devices, self.hosts)}
        plan = self.nfa_dir / 'topology.dot'
        keep = '"leaf-c":"swp1" -- "leaf-b.east.example":"swp1";'
        plan.write_text('graph {\n"leaf-a":"swp1" -- "leaf-b":"swp1";\n' + keep + '\n}\n')
        remaining = [b for b in rows if b['hostname'] != 'leaf-b']
        for options in (dict(sync_devices=True, remove_devices=['leaf-b']),
                        dict(rebuild_devices=True)):
            response = self.save_bindings(remaining, **options)
            self.assertFalse(response['success'])
            self.assertIn('reused', response['error'])
            self.assertEqual(self.calls['transactions'], [])
            self.assertEqual(original, {path: path.read_bytes() for path in original})
        plan.write_text('graph {\n' + keep + '\n}\n')
        self.assertTrue(self.save_bindings(remaining, rebuild_devices=True)['success'])

    def test_canonical_names_and_yaml_scalar_types_in_both_writers(self):
        for options in (dict(sync_devices=True), dict(rebuild_devices=True)):
            for invalid in ('CREATED.', 'device-name', 'summary', 'SUMMARY.', 'leaf..lab', 'LEAF.lab.'):
                result = self.save_bindings([binding(hostname='leaf.lab'),
                                             binding('2001:db8::11', invalid)], **options)
                self.assertFalse(result['success'], result)
            rows = [binding('2001:db8::11', '0037', role=''),
                    binding('2001:db8::12', 'on', role='')]
            result = self.save_bindings(rows, **options)
            self.assertTrue(result['success'], result)
            self.assertEqual(yaml.safe_load(self.devices.read_text())['devices'],
                             {row['ip']: row['hostname'] for row in rows})

    def test_inventory_rebuild_and_discover_export_keep_access_overrides_by_name(self):
        for explicit in (True, False):
            with self.subTest(explicit=explicit):
                self.devices.write_text(yaml.safe_dump({
                    'defaults': {'username': 'cumulus'},
                    'devices': {'2001:db8::11': {'hostname': 'Leaf-A', 'username': 'special',
                                                 'role': 'leaf', 'options': {'port': 2222}}}}))
                rows = [binding('2001:db8::12', 'leaf-a', role='spine'),
                        binding('2001:db8::11', 'leaf-b')]
                if explicit:
                    self.api.update(exclusive_file_lock=lambda _: contextlib.nullcontext())
                    exec(extract_source('action_rebuild_devices_yaml'), self.api)
                    self.api['POST_DATA'] = json.dumps({'bindings': rows})
                    with self.assertRaises(Emitted) as caught:
                        self.api['action_rebuild_devices_yaml']()
                    result = caught.exception.payload
                else:
                    result = self.save_bindings(rows, rebuild_devices=True)
                self.assertTrue(result['success'], result)
                devices = yaml.safe_load(self.devices.read_text())['devices']
                self.assertEqual(devices['2001:db8::12'], dict(
                    hostname='leaf-a', username='special', role='spine', options={'port': 2222}))
                self.assertEqual(devices['2001:db8::11'], 'leaf-b @leaf')

    def test_ipv6_never_leaks_into_dhcp_even_when_raw_flag_is_true(self):
        content, skipped = self.api['generate_dhcp_hosts']([
            binding(dhcp=True, mac='aa:bb:cc:dd:ee:10')])
        self.assertNotIn('fixed-address', content)
        self.assertEqual(skipped, 1)

    def test_monitor_only_save_works_without_dhcp_installation(self):
        result = self.save_bindings([binding()], restart_dhcp=True,
                                    sync_devices=True)
        self.assertTrue(result['success'], result)
        self.assertFalse(result['dhcp_changed'])
        self.assertIsNone(result['dhcp_restart'])
        self.assertEqual(self.calls['validated'], [])
        self.assertEqual(self.calls['restarts'], [])
        self.assertFalse(self.hosts.exists())
        self.assertEqual(yaml.safe_load(self.devices.read_text())['devices'],
                         {'2001:db8::10': 'leaf-v6 @leaf'})
        self.assertFalse(json.loads(self.inventory.read_text())['bindings'][0]['dhcp'])
        self.assertEqual(self.calls['transactions'], [('inventory-save', None, None)])

    def test_mixed_monitor_edit_preserves_dhcp_bytes_without_daemon_or_pools(self):
        v4 = binding('192.0.2.11', 'leaf-v4', dhcp=True, mac='aa:bb:cc:dd:ee:11')
        self.write_inventory([v4])
        self.devices.write_text(self.api['render_inventory_devices_yaml']([v4])[0])
        original = '# hand-maintained\nhost leaf-v4 { fixed-address 192.0.2.11; }\n'
        self.hosts.write_text(original)
        result = self.save_bindings([binding(), v4], restart_dhcp=True,
                                    sync_devices=True)
        self.assertTrue(result['success'], result)
        self.assertFalse(result['dhcp_changed'])
        self.assertEqual(self.hosts.read_text(), original)
        self.assertEqual(self.calls['validated'], [])
        self.assertEqual(self.calls['restarts'], [])
        # Removing the last IPv6 entry is also a monitoring-only change.
        result = self.save_bindings([v4], restart_dhcp=True)
        self.assertTrue(result['success'], result)
        self.assertFalse(result['dhcp_changed'])
        self.assertEqual(self.hosts.read_text(), original)

    def test_inventory_role_edit_repairs_missing_stale_and_grouped_dhcp(self):
        self.conf.write_text(self.render(self.primary()))
        row = binding('192.168.100.11', 'leaf-1', dhcp=True, mac='02:00:00:00:00:11')
        current = self.api['generate_dhcp_hosts']([row])[0]
        for live in (None, '', current.replace('.11;', '.12;'),
                     'group {\n option www-server 192.168.100.99;\n' + current + '}\n',
                     '# custom comment\n' + current):
            with self.subTest(live=live):
                self.write_inventory([row])
                self.hosts.unlink(missing_ok=True)
                if live is not None:
                    self.hosts.write_text(live)
                    if live.startswith('group'):
                        self.inventory.unlink()
                result = self.save_bindings([dict(row, role='spine')], restart_dhcp=False)
                self.assertTrue(result['success'], result)
                preserve = bool(live and live.startswith('# custom'))
                self.assertEqual(result['dhcp_changed'], not preserve)
                self.assertEqual(self.hosts.read_text(), live if preserve else current)

    def test_flat_dhcp_hosts_clear_legacy_provisioning_but_keep_local_options(self):
        self.conf.write_text(self.render(self.primary()))
        row = binding('192.168.100.11', 'leaf-1', dhcp=True, mac='02:00:00:00:00:11')
        self.write_inventory([row])
        current = self.api['generate_dhcp_hosts']([row])[0]
        local = '# option www-server 192.0.2.88;\noption domain-name "example.org";'
        overrides = ('option www-server 192.0.2.99;option default-url "http://192.0.2.99/";'
                     ' option cumulus-provision-url "http://192.0.2.99/ztp";')
        self.hosts.write_text(current.replace('}', '\n' + local + overrides + '}'))
        result = self.save_bindings([dict(row, role='spine')], restart_dhcp=False)
        self.assertTrue(result['success'], result)
        self.assertTrue(result['dhcp_changed'])
        self.assertIn(local, self.hosts.read_text())
        self.assertNotIn('192.0.2.99', self.hosts.read_text())
        self.assertFalse(self.save_bindings([row], restart_dhcp=False)['dhcp_changed'])

    def test_ipv4_reservation_change_still_validates_and_restarts(self):
        self.conf.write_text('subnet 192.0.2.0 netmask 255.255.255.0 {\n'
                             ' option routers 192.0.2.1; range 192.0.2.200 192.0.2.220; }\n')
        v4 = binding('192.0.2.11', 'leaf-v4', dhcp=True, mac='aa:bb:cc:dd:ee:11')
        self.write_inventory([binding(), v4])
        self.hosts.write_text(self.api['generate_dhcp_hosts']([v4])[0])
        result = self.save_bindings([binding(), dict(v4, ip='192.0.2.12')],
                                    restart_dhcp=True)
        self.assertTrue(result['success'], result)
        self.assertTrue(result['dhcp_changed'])
        self.assertTrue(self.calls['validated'])
        self.assertEqual(self.calls['restarts'], [True])
        self.assertIn('fixed-address 192.0.2.12', self.hosts.read_text())
        self.assertNotIn('2001:', self.hosts.read_text())

    def test_ipv6_save_still_rejects_stale_revision(self):
        result = self.save_bindings([binding()], revision='stale', sync_devices=True)
        self.assertFalse(result['success'], result)
        self.assertEqual(result['error_code'], 'inventory_conflict')
        self.assertFalse(self.inventory.exists())
        self.assertEqual(self.calls['transactions'], [])

    def test_equivalent_yaml_key_preserves_per_device_credentials(self):
        self.devices.write_text(yaml.safe_dump({'devices': {
            '2001:0db8:0:0:0:0:0:10': {'hostname': 'leaf-v6', 'username': 'admin',
                                      'options': {'port': 2222}}}}))
        result = self.save_bindings([binding()], sync_devices=True)
        self.assertTrue(result['success'], result)
        devices = yaml.safe_load(self.devices.read_text())['devices']
        self.assertEqual(list(devices), ['2001:db8::10'])
        self.assertEqual(devices['2001:db8::10']['username'], 'admin')
        self.assertEqual(devices['2001:db8::10']['options'], {'port': 2222})

    def test_export_sorts_numeric_ipv6_and_quotes_ambiguous_yaml_keys(self):
        rows = [binding('2001:db8::10', 'ten'), binding('2001:db8::2', 'two'),
                binding('192.0.2.1', 'v4'), binding('1:2:3:4:5:6:7:8', 'digits')]
        rendered, active, planned = self.api['render_inventory_devices_yaml'](rows)
        devices = yaml.safe_load(rendered)['devices']
        self.assertEqual(active, 4)
        self.assertEqual(planned, 0)
        self.assertEqual(list(devices), ['192.0.2.1', '1:2:3:4:5:6:7:8',
                                        '2001:db8::2', '2001:db8::10'])

    def test_bindings_read_failure_never_offers_a_partial_list_or_loses_a_move(self):
        rows = [binding('192.168.100.11', 'v4', mac='02:00:00:00:00:11', dhcp=True),
                binding()]
        self.write_inventory(rows)
        self.hosts.write_text(self.api['generate_dhcp_hosts'](rows)[0])
        self.devices.write_text('devices:\n  "2001:db8::10": {hostname: leaf-v6, username: special}\n')
        files = (self.inventory, self.hosts, self.devices)
        before = [f.read_bytes() for f in files]
        for action in ('list', 'save'):
            failures = []

            def transient(path, mode='r', *args, **kwargs):
                if Path(path) == self.inventory and mode == 'r' and not failures:
                    failures.append(action)
                    raise OSError(5, 'read interrupted')
                return open(path, mode, *args, **kwargs)

            with self.subTest(action=action), mock.patch.dict(self.api, open=transient):
                if action == 'list':
                    with self.assertRaises(Emitted) as response:
                        self.api['action_list_bindings']()
                    result = response.exception.payload
                    self.assertNotIn('bindings', result)
                else:
                    moved = binding('2001:db8::11', 'renamed', renamed_from='leaf-v6')
                    result = self.save_bindings([rows[0], moved], sync_devices=True)
                self.assertEqual(failures, [action])
                self.assertFalse(result['success'])
                self.assertIn('read interrupted', result['error'])
                self.assertEqual(before, [f.read_bytes() for f in files])

    def test_only_new_inventory_can_inherit_legacy_reservations(self):
        self.hosts.write_text('host leaf {hardware ethernet 02:00:00:00:00:11; fixed-address 192.0.2.1;}\n')
        read = self.api['dhcp_hosts_bindings_unlocked']
        self.assertEqual(len(read()), 1)
        self.inventory.write_text('{}')
        self.assertEqual(len(read()), 1)
        self.write_inventory([])
        self.assertEqual(read(), [])
        for invalid in ('{', 'null', '{"bindings": null}', '{"timestamp": 1}', '{"bindings": [null]}'):
            self.inventory.write_text(invalid)
            with self.assertRaises(ValueError):
                read()

    def test_inventory_serial_requires_a_verified_observation_for_the_current_mac(self):
        cache = self.web_root / 'discovery.json'
        self.api['DISCOVERY_CACHE_FILE'] = str(cache)
        mac = '02:00:00:00:00:11'
        current = binding(mac=mac)
        self.write_inventory([current])
        for verified, observed, expected in ((True, mac, 'SN11'), (False, mac, ''),
                                             (False, mac[:-2] + '77', ''), (True, mac[:-2] + '77', '')):
            with self.subTest(verified=verified, observed=observed):
                cache.write_text(json.dumps({'entries': [
                    dict(ip=current['ip'], serial='SN' + observed[-2:], identity_verified=verified,
                         discovered_mac=observed, post_provision='deployed',
                         mac_status='match' if verified else 'mismatch')]}))
                with self.assertRaises(Emitted) as response:
                    self.api['action_list_bindings']()
                self.assertEqual(response.exception.payload['bindings'][0]['serial'], expected)
                self.assertEqual(response.exception.payload['bindings'][0]['base_config'], bool(expected))

    def test_dhcp_mac_changes_override_stale_status_for_immediate_rebuild(self):
        for mac, status, active in (('-', 'active', 0), ('02:00:00:00:00:11', 'planned', 1)):
            row = binding('192.0.2.1', mac=mac, dhcp=True, inv_status=status)
            rows = self.api['normalize_inventory_bindings']([row])
            self.assertEqual(rows[0]['inv_status'], 'active' if active else 'planned')
            self.assertEqual(self.api['render_inventory_devices_yaml'](rows)[1], active)

    def test_export_preview_receives_management_targets_at_the_inventory_revision(self):
        self.write_inventory([])
        self.devices.write_text('devices:\n  192.0.2.11: leaf-01 @leaf\n'
                                '  "2001:db8::2": {hostname: leaf-02, username: custom}\n')
        with self.assertRaises(Emitted) as response:
            self.api['action_list_bindings']()
        self.assertEqual(response.exception.payload['monitored'], [
            {'ip': '192.0.2.11', 'hostname': 'leaf-01'},
            {'ip': '2001:db8::2', 'hostname': 'leaf-02'},
        ])
        self.assertEqual(response.exception.payload['revision'], self.api['inventory_revision']())

    def test_static_ipv4_counts_as_active_but_not_a_reservation(self):
        self.conf.write_text(self.render(self.primary()))
        self.hosts.write_text('')
        self.write_inventory([])
        saved = self.save_bindings([binding('192.168.100.22', 'leaf-static')], sync_devices=True)
        self.assertTrue(saved['success'], saved)
        self.assertEqual((saved['active'], saved['planned'], saved['written']), (1, 0, 0))
        self.assertIn('1 active, 0 planned', saved['message'])
        self.assertIn('0 DHCP reservations', saved['message'])
        self.assertIn('192.168.100.22', yaml.safe_load(self.devices.read_text())['devices'])

    def test_static_ipv4_without_a_mac_stays_monitored_before_first_scan(self):
        self.write_inventory([binding('192.0.2.1', 'leaf-v4', inv_status='planned')])
        self.api['DISCOVERY_CACHE_FILE'] = str(self.web_root / 'no-discovery.json')
        with self.assertRaises(Emitted) as response:
            self.api['action_list_bindings']()
        rows = response.exception.payload['bindings']
        self.assertEqual(rows[0]['inv_status'], 'active')
        rendered, active, planned = self.api['render_inventory_devices_yaml'](rows)
        self.assertEqual((active, planned), (1, 0))
        self.assertIn('192.0.2.1', yaml.safe_load(rendered)['devices'])

    def test_list_without_mac_stays_monitorable_after_reload_and_export(self):
        self.write_inventory([binding(inv_status='planned')])
        self.api['DISCOVERY_CACHE_FILE'] = str(self.web_root / 'no-discovery.json')
        with self.assertRaises(Emitted) as emitted:
            self.api['action_list_bindings']()
        rows = emitted.exception.payload['bindings']
        self.assertEqual(rows[0]['inv_status'], 'active')
        self.assertFalse(rows[0]['dhcp'])
        rendered, active, planned = self.api['render_inventory_devices_yaml'](rows)
        self.assertEqual((active, planned), (1, 0))
        self.assertIn('2001:db8::10', yaml.safe_load(rendered)['devices'])

    def test_reactivation_restores_only_the_same_device_account(self):
        for planned, changed, user in ((False, False, 'special'), (True, False, 'special'),
                                       (True, True, 'special'), (False, False, 'on')):
            with self.subTest(planned=planned, changed=changed, user=user):
                original = binding('192.168.100.11', 'leaf1', dhcp=True,
                                   serial='SN11', mac='02:00:00:00:00:11')
                self.conf.write_text(self.render(self.primary()))
                self.write_inventory([original])
                self.devices.write_text('devices:\n  192.168.100.11: {hostname: leaf1, username: "' + user + '", role: leaf}\n')
                pause = dict(original, mac='-') if planned else dict(original, commented=True)
                self.assertTrue(self.save_bindings([pause], sync_devices=True)['success'])
                self.assertEqual(yaml.safe_load(self.devices.read_text())['devices'], {})
                self.assertTrue(self.save_bindings([pause], rebuild_devices=True)['success'])
                active = dict(original, mac='02:00:00:00:00:12') if changed else original
                self.assertTrue(self.save_bindings([active], sync_devices=True)['success'])
                doc = yaml.safe_load(self.devices.read_text())
                self.assertNotIn('inactive_ssh_users', doc)
                row = doc['devices']['192.168.100.11']
                if changed:
                    self.assertEqual(row, 'leaf1 @leaf')
                else:
                    self.assertEqual(row['username'], user)

    def test_ungrouped_is_a_valid_role_independent_of_an_absent_role(self):
        rows = [binding(role='ungrouped'), binding('2001:db8::11', 'leaf2', role='')]
        self.assertTrue(self.save_bindings(rows, rebuild_devices=True)['success'])
        devices = yaml.safe_load(self.devices.read_text())['devices']
        self.assertEqual(devices['2001:db8::10'], 'leaf-v6 @ungrouped')
        self.assertEqual(devices['2001:db8::11'], 'leaf2')
        self.assertTrue(self.save_bindings(rows, sync_devices=True)['success'])

    def test_explicitly_commented_ipv6_stays_planned_after_reload_and_export(self):
        self.write_inventory([binding(commented=True)])
        self.api['DISCOVERY_CACHE_FILE'] = str(self.web_root / 'no-discovery.json')
        with self.assertRaises(Emitted) as emitted:
            self.api['action_list_bindings']()
        rows = emitted.exception.payload['bindings']
        self.assertEqual(rows[0]['inv_status'], 'planned')
        normalized = self.api['normalize_inventory_bindings'](rows)
        self.assertEqual(normalized[0]['inv_status'], 'planned')
        self.assertTrue(normalized[0]['commented'])
        rendered, active, planned = self.api['render_inventory_devices_yaml'](normalized)
        self.assertEqual((active, planned), (0, 1))
        self.assertEqual(yaml.safe_load(rendered)['devices'], {})
        self.assertIn('#  "2001:db8::10":', rendered)

    def test_commented_ipv4_stays_disabled_when_another_role_changes(self):
        active = binding('2001:db8::11', 'leaf-a')
        disabled = binding('192.0.2.11', 'leaf-b', commented=True)
        self.write_inventory([active, disabled])
        self.devices.write_text(self.api["render_inventory_devices_yaml"]([active])[0])
        self.api['DISCOVERY_CACHE_FILE'] = str(self.web_root / 'no-discovery.json')
        with self.assertRaises(Emitted) as emitted:
            self.api['action_list_bindings']()
        rows = emitted.exception.payload['bindings']
        next(row for row in rows if row['hostname'] == 'leaf-a')['role'] = 'spine'
        response = self.save_bindings(rows, sync_devices=True)
        self.assertTrue(response['success'], response)
        saved = json.loads(self.inventory.read_text())['bindings']
        planned = next(row for row in saved if row['hostname'] == 'leaf-b')
        self.assertTrue(planned['commented'])
        self.assertEqual(planned['inv_status'], 'planned')
        self.assertEqual(yaml.safe_load(self.devices.read_text())['devices'],
                         {active['ip']: 'leaf-a @spine'})
        text, skipped = self.api['generate_dhcp_hosts'](
            [dict(disabled, dhcp=True, mac='aa:bb:cc:dd:ee:11')])
        self.assertEqual(skipped, 1)
        self.assertNotIn('host leaf-b', text)

    def test_sync_preserves_explicitly_commented_ipv6_until_user_reactivates_it(self):
        active = binding('2001:db8::11', 'leaf-a')
        planned = binding('2001:db8::12', 'leaf-b', commented=True)
        self.write_inventory([active, planned])
        self.devices.write_text(self.api['render_inventory_devices_yaml'](
            self.api['normalize_inventory_bindings']([active, planned]))[0])
        for comment in (True, False, True):
            response = self.save_bindings(
                [dict(active, role='spine'), dict(planned, commented=comment)],
                sync_devices=True)
            self.assertTrue(response['success'], response)
            devices = yaml.safe_load(self.devices.read_text())['devices']
            self.assertEqual(devices[active['ip']], 'leaf-a @spine')
            self.assertEqual(planned['ip'] in devices, not comment)

    def test_role_add_rejects_equivalent_address_occupied_by_another_hostname(self):
        for address in ('2001:db8::10', '2001:0db8:0:0:0:0:0:10'):
            for fallback in (False, True):
                with self.subTest(address=address, pyyaml_fallback=fallback):
                    self.devices.write_text(yaml.safe_dump({'devices': {address: 'existing-leaf'}}))
                    before = self.devices.read_bytes()
                    self.api['POST_DATA'] = json.dumps(binding(hostname='other-leaf'))
                    with contextlib.ExitStack() as stack:
                        if fallback:
                            stack.enter_context(mock.patch.dict('sys.modules', {'ruamel': None, 'ruamel.yaml': None}))
                        with self.assertRaises(Emitted) as emitted:
                            self.api['action_update_role']()
                    result = emitted.exception.payload
                    self.assertFalse(result['success'], result)
                    self.assertIn('already used', result['error'])
                    self.assertEqual(self.devices.read_bytes(), before)

    def test_role_api_requires_active_identity_and_persists_to_both_documents(self):
        row = binding()
        self.devices.write_text(self.api['render_inventory_devices_yaml']([row])[0])
        first = self.devices.read_bytes()
        for disabled, address in [(True, row['ip']), (False, '2001:db8::11'), (False, row['ip'])]:
            self.write_inventory([dict(row, commented=disabled)])
            self.api['POST_DATA'] = json.dumps(dict(row, ip=address, role='spine'))
            with self.assertRaises(Emitted) as response:
                self.api['action_update_role']()
            accepted = not disabled and address == row['ip']
            self.assertEqual(response.exception.payload['success'], accepted, response.exception.payload)
            saved = json.loads(self.inventory.read_text())['bindings']
            self.assertEqual(saved[0]['role'], 'spine' if accepted else 'leaf')
            if not accepted:
                self.assertEqual(self.devices.read_bytes(), first)
        self.assertTrue(self.save_bindings(saved, sync_devices=True)['success'])
        self.assertEqual(yaml.safe_load(self.devices.read_text())['devices'][row['ip']], 'leaf-v6 @spine')
        self.assertEqual(self.calls['restarts'], [])

    def test_ipv6_remote_mutation_requires_inventory_identity(self):
        with self.assertRaisesRegex(ValueError, 'no inventory MAC or serial'):
            self.api['canonicalize_inventory_target'](binding(), [binding()])
        known = binding(mac='aa:bb:cc:dd:ee:10')
        canonical = self.api['canonicalize_inventory_target'](
            binding('2001:0db8:0:0:0:0:0:10'), [known])
        self.assertEqual(canonical['ip'], '2001:db8::10')
        self.assertEqual(canonical['expected_mac'], known['mac'])


class DurableIpv6SaveTests(unittest.TestCase):
    """Exercise real atomic-write/journal/rollback code, not transaction stubs."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.collector = self.root / 'collector'
        self.web = self.root / 'web'
        self.collector.mkdir()
        self.web.mkdir()
        self.devices = self.collector / 'devices.yaml'
        self.devices.write_text('defaults:\n  username: cumulus\ndevices: {}\n')
        self.inventory = self.web / 'inventory.json'
        self.hosts = self.root / 'dhcpd.hosts'
        self.journal = self.root / 'state' / 'transaction.json'
        source = (ROOT / 'html' / 'provision-api.sh').read_text()
        body = source.split("python3 << 'PYTHON_SCRIPT'\n", 1)[1].split(
            '# ======================== ROUTER ========================', 1)[0]
        environment = {
            'NFA_DIR': str(self.collector), 'WEB_ROOT': str(self.web),
            'DHCP_HOSTS_FILE': str(self.hosts),
            'DHCP_CONF_FILE': str(self.root / 'missing-dhcpd.conf'),
            'NFA_PROVISION_TRANSACTION_FILE': str(self.journal),
            'NFA_DHCP_OPERATION_LOCK_FILE': str(self.web / '.dhcp-lock'),
        }
        patch = mock.patch.dict(os.environ, environment)
        patch.start()
        self.addCleanup(patch.stop)
        self.api = {}
        exec(compile(body, 'provision-api.sh', 'exec'), self.api)
        blocker = mock.patch('subprocess.run', side_effect=AssertionError('Unexpected external command'))
        self.command_mock = blocker.start()
        self.addCleanup(blocker.stop)

    def save(self):
        self.api['POST_DATA'] = json.dumps({
            'bindings': [binding()], 'sync_devices': True, 'restart_dhcp': True,
        })
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit):
            self.api['action_save_bindings']()
        return json.loads(output.getvalue())

    def test_complete_handler_writes_inventory_and_devices_without_dhcp(self):
        result = self.save()
        self.assertTrue(result['success'], result)
        self.assertFalse(result['dhcp_changed'])
        self.assertFalse(self.hosts.exists())
        self.assertFalse(self.journal.exists())
        self.assertEqual(json.loads(self.inventory.read_text())['bindings'][0]['ip'], '2001:db8::10')
        self.assertEqual(yaml.safe_load(self.devices.read_text())['devices']['2001:db8::10'], 'leaf-v6 @leaf')
        self.command_mock.assert_not_called()

    def test_devices_write_failure_rolls_back_inventory_without_service_actions(self):
        original_devices = self.devices.read_bytes()
        original_inventory = json.dumps({'bindings': [], 'timestamp': 1})
        self.inventory.write_text(original_inventory)
        atomic_write = self.api['atomic_write_text']
        failed = False

        def fail_devices_once(path, content, mode=0o664):
            nonlocal failed
            if str(path) == str(self.devices) and not failed:
                failed = True
                raise OSError('injected devices save failure')
            return atomic_write(path, content, mode)

        self.api['atomic_write_text'] = fail_devices_once
        result = self.save()
        self.assertFalse(result['success'], result)
        self.assertTrue(result['rollback_performed'], result)
        self.assertEqual(self.devices.read_bytes(), original_devices)
        self.assertEqual(self.inventory.read_text(), original_inventory)
        self.assertFalse(self.hosts.exists())
        self.assertFalse(self.journal.exists())
        self.command_mock.assert_not_called()


class TargetParsingTests(ApiFixture):
    def targets(self, text):
        return self.api['ip_range_to_list'](text)

    def test_mixed_targets_ranges_cidr_and_overlap(self):
        self.assertEqual(self.targets('192.0.2.10,2001:db8::1-2001:db8::3,'
                                      '2001:0db8:0:0:0:0:0:2,192.0.2.4/31'),
                         ['192.0.2.10', '2001:db8::1', '2001:db8::2',
                          '2001:db8::3', '192.0.2.4', '192.0.2.5'])
        self.assertEqual(self.targets('2001:db8::/126'),
                         ['2001:db8::1', '2001:db8::2', '2001:db8::3'])
        self.assertEqual(self.targets('2001:db8::/127'), ['2001:db8::', '2001:db8::1'])

    def test_limits_are_checked_before_any_enumeration(self):
        for text in ('2001:db8::/64', '192.0.0.0/16',
                     '2001:db8::1-2001:db8::ffff',
                     '192.0.2.1,2001:db8::1-2001:db8::5dc'):
            with self.subTest(text=text):
                self.api['range'] = mock.Mock(side_effect=AssertionError('enumerated oversized range'))
                self.assertEqual(self.targets(text), [])
                self.api['range'].assert_not_called()
        self.api.pop('range')
        self.assertEqual(len(self.targets('2001:db8::1-2001:db8::5dc')), 1500)

    def test_scoped_link_local_range_and_cidr(self):
        self.assertEqual(self.targets('fe80::1%eth-mgmt-fe80::2%eth-mgmt'),
                         ['fe80::1%eth-mgmt', 'fe80::2%eth-mgmt'])
        self.assertEqual(self.targets('fe80::%eth0/126'),
                         ['fe80::1%eth0', 'fe80::2%eth0', 'fe80::3%eth0'])
        for text in ('fe80::1', 'fe80::1%eth0-fe80::3%eth1',
                     '192.0.2.1-2001:db8::1', '2001:db8::2-2001:db8::1',
                     'ff02::1%eth0', '::', '0.0.0.0', '224.0.0.1'):
            with self.subTest(text=text):
                self.assertEqual(self.targets(text), [])


class DiscoveryTests(ApiFixture):
    def setUp(self):
        super().setUp()
        self.commands = []
        self.tcp_hosts = set()
        self.ssh_hosts = set()
        self.bindings = []
        self.neighbours = ''
        self.targets = '2001:db8::10'
        self.api.update({
            'ThreadPoolExecutor': ThreadPoolExecutor, 'as_completed': as_completed,
            'shlex': shlex, 'DISCOVERY_RANGE': '', 'NFA_USER': 'collector',
            'BASE_STATE_FILE': '/base-state', 'LEGACY_BASE_MARKER': '/legacy-base',
            'ZTP_STATE_FILE': '/ztp-state', 'FILE_DEPLOY_MAP': {'base': ('unused',)},
            'DISCOVERY_CACHE_FILE': str(self.web_root / 'discovery.json'),
            'read_nfa_conf_key': lambda key, default='': self.targets if key == 'DISCOVERY_RANGE' else 'true',
            'read_nfa_conf_values': lambda: {'DISCOVERY_RANGE': self.targets},
            'load_canonical_inventory_bindings': lambda: self.bindings,
            'base_config_manifest': lambda files: (['base'], 'manifest'),
            'evaluate_device_identity': lambda *args: (True, ''),
            'canonical_device_mutation': mock.Mock(side_effect=AssertionError('IPv6 mutation attempted')),
            '_deploy_to_device': mock.Mock(side_effect=AssertionError('IPv6 deployment attempted')),
            'forget_host_key': mock.Mock(),
        })
        for name in ('normalize_identity_mac', 'disable_ztp_shell', 'same_switch_name', 'set_hostname_shell', 'run_subnet_scan'):
            exec(extract_source(name), self.api)

    def run_scan(self):
        def fake_run(command, **kwargs):
            self.commands.append(command)
            if command[0] == 'ping':
                return subprocess.CompletedProcess(command, 1, '', '')
            if command[:3] == ['ip', '-6', 'neigh']:
                return subprocess.CompletedProcess(command, 0, self.neighbours, '')
            if command[:2] == ['ip', 'neigh']:
                return subprocess.CompletedProcess(command, 0, '', '')
            if 'ssh' in command:
                host = command[-2].split('@', 1)[1]
                if host in self.ssh_hosts:
                    return subprocess.CompletedProcess(command, 0,
                        'NFA_OK\nNFA_SERIAL=SERIAL1\n'
                        'NFA_MGMT_MAC=aa:bb:cc:dd:ee:10\n'
                        'NFA_HOSTNAME=actual-leaf\n', '')
                return subprocess.CompletedProcess(command, 255, '', 'connection timed out')
            raise AssertionError(command)

        @contextlib.contextmanager
        def fake_connection(address, **kwargs):
            if address[0] not in self.tcp_hosts:
                raise OSError('blocked')
            yield object()

        self.api['ssh_sweep'] = answers(fake_run)
        with mock.patch('subprocess.run', side_effect=fake_run), \
                mock.patch('socket.create_connection', side_effect=fake_connection), \
                mock.patch('socket.if_nametoindex', return_value=7):
            return self.api['run_subnet_scan'](apply_post_provision=True)

    def test_an_installation_that_never_scanned_has_no_results_and_no_error(self):
        # The installer leaves {} in the file, and the page said that the
        # discovery data could not be loaded.
        exec(extract_source('action_get_discovery_cache'), self.api)
        cache = Path(self.api['DISCOVERY_CACHE_FILE'])
        said = []

        def result_json(data):
            said.append(data)
            raise SystemExit

        self.api['result_json'] = result_json
        for content in (None, '{}', '{"timestamp": 1700000000, "entries": [{"ip": "192.0.2.10"}]}'):
            if content is not None:
                cache.write_text(content)
            with self.assertRaises(SystemExit):
                self.api['action_get_discovery_cache']()
        nothing = {'success': True, 'entries': [], 'stale': True, 'timestamp': 0}
        self.assertEqual(said[:2], [nothing, nothing])
        self.assertEqual(said[2]['entries'], [{'ip': '192.0.2.10'}])
        self.assertGreater(said[2]['age_seconds'], 0)

    def test_ipv6_ssh_success_without_ping_or_tcp_never_provisions(self):
        self.bindings = [binding()]
        self.ssh_hosts = {'2001:db8::10'}
        result = self.run_scan()
        entry = result['entries'][0]
        self.assertEqual(entry['device_type'], 'provisioned')
        self.assertEqual(entry['reachability'], 'ssh')
        self.assertTrue(entry['monitor_only'])
        self.assertEqual(entry['discovered_mac'], 'aa:bb:cc:dd:ee:10')
        self.assertEqual(result['reachable'], 1)
        self.assertEqual(result['post_provision_action_results'], {})
        self.api['canonical_device_mutation'].assert_not_called()
        self.api['_deploy_to_device'].assert_not_called()
        self.assertIn(['ping', '-6', '-c', '2', '-W', '1', '-i', '0.2', '2001:db8::10'], self.commands)
        self.assertEqual(json.loads(Path(self.api['DISCOVERY_CACHE_FILE']).read_text())['entries'][0]['ip'], '2001:db8::10')

    def test_mixed_ipv4_ipv6_scans_use_family_correct_ping_and_ndp(self):
        self.targets = '192.0.2.10,2001:db8::10,fe80::1%eth0'
        self.ssh_hosts = {'2001:db8::10'}
        self.tcp_hosts = {'192.0.2.10', '2001:db8::10'}
        self.neighbours = 'fe80::1 dev eth0 lladdr aa:bb:cc:dd:ee:01 REACHABLE\n'
        result = self.run_scan()
        entries = {entry['ip']: entry for entry in result['entries']}
        self.assertIn('NDP', entries['fe80::1%eth0']['source'])
        self.assertTrue(entries['fe80::1%eth0']['signals']['ndp'])
        self.assertFalse(entries['fe80::1%eth0']['signals']['arp'])
        self.assertEqual(entries['192.0.2.10']['reachability'], 'tcp22')
        self.assertFalse(entries['192.0.2.10']['monitor_only'])
        pings = [command for command in self.commands if command[0] == 'ping']
        self.assertNotIn('-6', next(command for command in pings if command[-1] == '192.0.2.10'))
        self.assertTrue(all('-6' in command for command in pings if ':' in command[-1]))

    def test_ndp_wrong_interface_failed_and_stale_are_not_live_evidence(self):
        self.targets = 'fe80::1%eth0,fe80::2%eth0,fe80::3%eth0,fe80::4%eth0,fe80::5%eth0'
        self.neighbours = ('fe80::1 dev eth1 lladdr aa:bb:cc:dd:ee:01 REACHABLE\n'
                           'fe80::2 dev eth0 lladdr aa:bb:cc:dd:ee:02 FAILED\n'
                           'fe80::3 dev eth0 lladdr aa:bb:cc:dd:ee:03 STALE\n'
                           'fe80::4 dev eth0 lladdr aa:bb:cc:dd:ee:04 PERMANENT\n'
                           'fe80::5 dev eth0 lladdr aa:bb:cc:dd:ee:05 NOARP\n')
        result = self.run_scan()
        self.assertEqual(result['reachable'], 0)
        self.assertTrue(all(entry['device_type'] == 'unreachable' for entry in result['entries']))
        ssh_ips = [command[-2] for command in self.commands if 'ssh' in command]
        self.assertEqual(sorted(ssh_ips), ['cumulus@fe80::3%eth0', 'cumulus@fe80::4%eth0', 'cumulus@fe80::5%eth0'])
        self.assertEqual(result['entries'][2]['neighbor_state'], 'STALE')

    def test_mixed_scan_keeps_ipv4_post_provision_actions_only(self):
        self.targets = '192.0.2.10,2001:db8::10'
        self.bindings = [binding('192.0.2.10', 'leaf-v4', dhcp=True), binding()]
        self.ssh_hosts = {'192.0.2.10', '2001:db8::10'}
        mutated = []

        @contextlib.contextmanager
        def authorize(device):
            mutated.append(device['ip'])
            yield device

        self.api['canonical_device_mutation'] = authorize
        self.api['remote_identity_guard_shell'] = lambda *args: 'true'
        self.api['HOSTNAME_STATE_FILE'] = '/hostname-state'
        self.api['_deploy_to_device'] = mock.Mock(return_value={'success': True})
        result = self.run_scan()
        self.assertEqual(mutated, ['192.0.2.10'])
        self.api['_deploy_to_device'].assert_called_once()
        self.assertEqual(set(result['post_provision_action_results']), {'192.0.2.10'})
        mutation_commands = [command for command in self.commands if 'ssh' in command
                             and ('sudo -n ztp -d' in command[-1] or 'sudo -n nv set system hostname' in command[-1])]
        self.assertEqual(len(mutation_commands), 2)
        self.assertTrue(all(command[-2] == 'cumulus@192.0.2.10' for command in mutation_commands))

    def test_devices_yaml_only_target_still_gets_ssh_without_icmp(self):
        (self.nfa_dir / 'devices.yaml').write_text(yaml.safe_dump({
            'devices': {'2001:0db8:0:0:0:0:0:10': {'hostname': 'configured-leaf', 'role': 'leaf'}}}))
        self.ssh_hosts = {'2001:db8::10'}
        result = self.run_scan()
        self.assertEqual(result['entries'][0]['hostname'], 'configured-leaf')
        self.assertEqual(result['entries'][0]['device_type'], 'provisioned')
        self.assertEqual(result['entries'][0]['role'], 'leaf')

    def test_unknown_ipv6_with_tcp_ssh_but_no_ndp_is_discovered(self):
        self.tcp_hosts = self.ssh_hosts = {'2001:db8::10'}
        result = self.run_scan()
        self.assertEqual(result['entries'][0]['device_type'], 'provisioned')
        self.assertFalse(result['entries'][0]['has_binding'])
        self.assertEqual(result['entries'][0]['hostname'], 'actual-leaf')
        self.assertEqual(result['post_provision_action_results'], {})


if __name__ == '__main__':
    unittest.main()
