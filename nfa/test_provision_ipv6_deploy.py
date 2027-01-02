"""Exercise IPv6 deployment and persisted upgrade jobs without real devices.

The CGI functions, inventory locks, artifact hashes, alias publication, and job
save/load/resume logic run against a temporary filesystem. Only subprocesses
that would touch a host/device are mocked; bash syntax checks run locally.
"""
from __future__ import annotations

import base64
import contextlib
import copy
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'nfa'))


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.collector = self.root / 'collector'
        self.web = self.root / 'web'
        self.base = self.collector / 'sw-base'
        self.uploads = self.web / 'provision-uploads'
        self.generated = self.web / 'generated_config_folder'
        for directory in (self.base, self.uploads, self.generated):
            directory.mkdir(parents=True)
        self.devices = [
            {'ip': '2001:db8::10', 'hostname': 'leaf-v6', 'username': 'cumulus',
             'mac': 'aa:bb:cc:dd:ee:10', 'dhcp': False},
            {'ip': '192.0.2.10', 'hostname': 'leaf-v4', 'username': 'cumulus',
             'mac': 'aa:bb:cc:dd:ee:11', 'dhcp': False},
            {'ip': 'fe80::12%eth0', 'hostname': 'leaf-link', 'username': 'cumulus',
             'mac': 'aa:bb:cc:dd:ee:12', 'dhcp': False},
        ]
        self.inventory = self.web / 'inventory.json'
        self.inventory.write_text(json.dumps({'bindings': self.devices}))
        (self.collector / 'devices.yaml').write_text('devices: {}\n')
        (self.base / 'tmux.conf').write_text('set -g history-limit 5000\n')
        for device in self.devices:
            (self.generated / (device['hostname'] + '.yaml')).write_text('set: []\n')
        self.image_name = 'cumulus-linux-5.16.0-mlx-amd64.bin'
        (self.uploads / self.image_name).write_bytes(b'fake image contents\n')
        self.script = self.web / 'cumulus-ztp.sh'
        script = (ROOT / 'html' / 'cumulus-ztp.sh').read_text()
        script = script.replace('__IMAGE_SERVER_IP__', '192.0.2.250')
        script = script.replace('__TARGET_OS_VERSION__', '5.16.0')
        script = script.replace('KEY=""', 'KEY="ssh-ed25519 AAAA test"')
        self.script.write_text(script)
        self.original_script = script
        source = (ROOT / 'html' / 'provision-api.sh').read_text()
        body = source.split("python3 << 'PYTHON_SCRIPT'\n", 1)[1].split(
            '# ======================== ROUTER ========================', 1)[0]
        environment = {'NFA_DIR': str(self.collector), 'WEB_ROOT': str(self.web),
                       'BASE_CONFIG_DIR': str(self.base), 'PROVISION_UPLOAD_DIR': str(self.uploads),
                       'ZTP_SCRIPT_FILE': str(self.script), 'PROVISION_SERVER_IP': '192.0.2.250',
                       'DHCP_HOSTS_FILE': str(self.root / 'no-dhcpd.hosts'),
                       'DHCP_CONF_FILE': str(self.root / 'no-dhcpd.conf')}
        patch = mock.patch.dict(os.environ, environment)
        patch.start()
        self.addCleanup(patch.stop)
        self.api = {}
        exec(compile(body, 'provision-api.sh', 'exec'), self.api)
        self.api.update(UPGRADE_JOBS_DIR=str(self.root / 'upgrade-jobs'),
                        DISCOVERY_JOBS_DIR=str(self.root / 'discovery-jobs'))
        self.api['launch_upgrade_worker'] = mock.Mock(return_value=123)
        self.calls = []
        self.real_run = subprocess.run
        self.remote_version = '5.15.0'
        self.remote_operation = ''
        self.remote_identity_ok = True
        self.scp_ok = True
        self.http_ok = True
        startup = (b'- set:\n    interface:\n      eth0:\n        ip:\n'
                   b'          address:\n            2001:db8::10/64: {}\n'
                   b'          vrf: mgmt\n')
        self.management_snapshot = {
            'family': 6, 'server': '2001:db8::10', 'client': '2001:db8::250',
            'interface': 'eth0', 'prefix': 64, 'vrf': 'mgmt', 'gateway': '',
            'startup_b64': base64.b64encode(startup).decode(),
            'startup_sha256': hashlib.sha256(startup).hexdigest(),
        }
        patch = mock.patch('subprocess.run', side_effect=self.run_command)
        patch.start()
        self.addCleanup(patch.stop)

    def run_command(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        if argv[:4] == ['/bin/bash', '--noprofile', '--norc', '-n']:
            return self.real_run(argv, **kwargs)
        if argv[:2] in (['sudo', 'chown'], ['sudo', 'chmod']):
            return subprocess.CompletedProcess(argv, 0, '', '')
        if argv[2:5] == ['nfa', 'ssh-keygen', '-R']:
            return subprocess.CompletedProcess(argv, 0, '', '')
        if 'scp' in argv:
            return subprocess.CompletedProcess(argv, 0 if self.scp_ok else 1, '', 'copy failed')
        if 'ssh' in argv:
            script = (kwargs.get('input') or '')
            if 'EXPECTED_MAC=' in (script + argv[-1]) and not self.remote_identity_ok:
                return subprocess.CompletedProcess(argv, 42, '', 'management MAC identity mismatch')
            if 'curl --globoff' in script and not self.http_ok:
                return subprocess.CompletedProcess(argv, 22, '', 'HTTP resource unreachable')
            if 'NFA_HTTP_OK' in script:
                output = 'NFA_HTTP_OK\n'
            elif 'NFA_UPGRADE_PREPARED' in script:
                self.remote_operation = argv[-1]
                output = 'NFA_UPGRADE_PREPARED\n'
            elif 'NFA_UPGRADE_DISPATCHING' in script:
                output = 'NFA_UPGRADE_DISPATCHING\nNFA_UPGRADE_STARTED\n'
            elif 'NFA_MGMT_SNAPSHOT=' in script:
                output = 'NFA_MGMT_SNAPSHOT=' + json.dumps(self.management_snapshot) + '\n'
            elif 'NFA_CONFIG_OK' in script:
                output = 'NFA_CONFIG_OK\n'
            elif 'NFA_FILES_BY_HAND' in script:
                output = 'BY_HAND=\nBESIDE=\n'
            elif 'NFA_BASE_OK' in script:
                output = 'NFA_BASE_OK\nNFA_ZTP_OK\n'
            elif 'echo OK;' in argv[-1]:
                output = ('OK\nNFA_VERSION=' + self.remote_version + '\nSTARTUP_OK\nBASE_PENDING\n'
                          'UPGRADE_OPERATION=' + self.remote_operation + '\n')
            else:
                output = 'ok\n'
            return subprocess.CompletedProcess(argv, 0, output, '')
        raise AssertionError(f'Unexpected external command: {argv}')

    def action(self, name, payload):
        self.api['POST_DATA'] = json.dumps(payload)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit):
            self.api[name]()
        return json.loads(output.getvalue().splitlines()[-1])

    def upgrade_payload(self, **overrides):
        value = {'devices': [self.devices[0]], 'target_version': '5.16.0',
                 'image_name': self.image_name, 'server_ip': '2001:db8::250',
                 'base_config_after': False}
        value.update(overrides)
        return value

    def checked_payload(self, **overrides):
        payload = self.upgrade_payload(**overrides)
        reply = self.action('action_upgrade_precheck', payload)
        by_ip = {d['ip']: d for d in reply['results']}
        payload['devices'] = [dict(d, precheck_revision=by_ip[d['ip']]['precheck_revision'])
                              for d in payload['devices']]
        return payload

    def start_job(self, **overrides):
        payload = self.checked_payload(**overrides)
        self.calls.clear()  # Inspect Start separately from the read-only SSH checks.
        result = self.action('action_upgrade_start', payload)
        self.assertTrue(result['success'], result)
        return result['job']

    def test_before_queue_swap_is_rejected_by_all_deploy_paths(self):
        (self.collector / 'devices.yaml').write_text('devices:\n  192.0.2.10: leaf-v4 @leaf\n')
        base = self.action('action_list_devices', {})['devices'][0]
        upgrade = self.action('action_upgrade_candidates', {})['devices'][0]
        for target in (base, upgrade):
            self.assertEqual(target['expected_mac'], self.devices[1]['mac'])
        self.devices[1]['mac'] = '02:00:00:00:00:99'
        self.inventory.write_text(json.dumps({'bindings': self.devices}))
        self.calls.clear()
        for name, payload in (
            ('action_upgrade_start', self.upgrade_payload(devices=[upgrade])),
            ('action_config_deploy_start', base),
            ('action_config_deploy_start', {'devices': [base]}),
            ('action_base_deploy_start', {'devices': [base], 'files': ['tmux.conf']}),
        ):
            with self.subTest(name=name):
                result = self.action(name, payload)
                self.assertFalse(result['success'])
                self.assertIn('MAC changed', result['error'])
        self.assertFalse(any('scp' in args or 'ssh' in args for args, _ in self.calls))

    def test_old_browser_must_refresh_before_creating_jobs(self):
        target = {key: self.devices[1][key] for key in ('ip', 'hostname', 'username')}
        for name, request in (
            ('action_upgrade_start', self.upgrade_payload(devices=[target])),
            ('action_config_deploy_start', target),
            ('action_base_deploy_start', {'devices': [target], 'files': ['tmux.conf']}),
        ):
            result = self.action(name, request)
            self.assertFalse(result['success'])
            self.assertIn('Refresh and reselect', result['error'])

    def test_failed_unbind_keeps_selected_image(self):
        self.api['refresh_ztp_image_binding']()
        before = self.script.read_bytes()
        self.assertIn(self.image_name.encode(), before)
        with mock.patch.dict(self.api, write_managed_text=mock.Mock(side_effect=OSError('EIO'))):
            result = self.action('action_delete_os_image', {'name': self.image_name})
        self.assertFalse(result['success'])
        self.assertTrue((self.uploads / self.image_name).exists())
        self.assertEqual(self.script.read_bytes(), before)

    def test_conflicting_image_is_not_replaced_or_deleted_on_upgrade(self):
        legacy = self.web / self.image_name
        legacy.write_text('legacy content')
        stage = self.uploads / '.stage'
        stage.write_bytes(b'new')
        with self.assertRaisesRegex(RuntimeError, 'conflicts'):
            self.api['publish_uploaded_image'](
                str(stage), str(self.uploads / self.image_name), self.image_name, 3)
        self.assertEqual(legacy.read_text(), 'legacy content')
        self.assertEqual((self.uploads / self.image_name).read_bytes(), b'fake image contents\n')
        for action, request in [('action_upgrade_start', self.upgrade_payload()),
                                ('action_delete_os_image', {'name': self.image_name})]:
            self.assertFalse(self.action(action, request)['success'])
            self.assertEqual(legacy.read_text(), 'legacy content')
            self.assertTrue((self.uploads / self.image_name).exists())
        legacy.unlink()
        job = self.start_job()
        legacy.unlink()
        legacy.write_text('different copy')
        with self.assertRaisesRegex(RuntimeError, 'conflicts'):
            self.api['verify_upgrade_job_image'](job)

    def test_image_delete_checks_both_onie_alias_targets(self):
        self.api['ensure_onie_symlinks'](self.image_name)
        alias = self.web / 'onie-installer'
        target = os.readlink(alias)
        for other in (None, 'other.bin', 'other/' + self.image_name):
            alias.unlink()
            if other is None:
                alias.write_text('standalone')
            else:
                alias.symlink_to(other)
            reply = self.action('action_delete_os_image', {'name': self.image_name})
            self.assertFalse(reply['success'], reply)
            self.assertTrue((self.uploads / self.image_name).exists())
            self.assertEqual(os.readlink(alias) if other else alias.read_text(), other or 'standalone')
        alias.unlink()
        alias.symlink_to(target)
        self.assertTrue(self.action('action_delete_os_image', {'name': self.image_name})['success'])
        self.assertFalse(os.path.lexists(alias))

    def test_auto_target_disabled_after_scan_cannot_be_mutated(self):
        self.devices[1]['commented'] = True
        self.inventory.write_text(json.dumps({'bindings': self.devices}))
        target = dict(self.devices[1], automatic_provision=True)
        with self.assertRaisesRegex(ValueError, 'disabled'):
            with self.api['canonical_device_mutation'](target):
                self.fail('disabled target authorized')

    def test_ztp_save_checks_revision_and_preserves_the_explicit_selection(self):
        other = self.image_name.replace('-mlx-', '-mlnx-')
        (self.uploads / other).write_bytes(b'other image')
        self.api['hash_ztp_password_lines'] = lambda text: text
        original = self.action('action_get_ztp_script', {})
        request = {'content': original['content'], 'revision': original['revision']}
        ambiguous = self.action('action_save_ztp_script', request)
        self.assertFalse(ambiguous['success'])
        self.assertIn('Multiple images', ambiguous['error'])
        saved = self.action('action_save_ztp_script', dict(request, image_name=other))
        self.assertTrue(saved['success'], saved)
        self.assertIn(other, saved['content'])
        self.assertEqual(saved['revision'], hashlib.sha256(self.script.read_bytes()).hexdigest())
        for data in [request, {'content': original['content']}, dict(request, image_name=self.image_name)]:
            reply = self.action('action_save_ztp_script', data)
            self.assertEqual(reply['error_code'], 'revision_conflict')
            self.assertEqual(self.script.read_text(), saved['content'])

    def test_target_change_cannot_keep_a_stale_image(self):
        self.api['hash_ztp_password_lines'] = lambda text: text
        rev = self.api['ztp_script_snapshot']()['revision']
        script = self.api['rewrite_ztp_image_name'](
            self.original_script.replace('5.16.0', '5.16.1'), self.image_name)
        for count in (0, 2):
            for i in range(count):
                (self.uploads / f'cumulus-linux-5.16.1-site-{i}.bin').write_bytes(b'image')
            for text in (script, script.replace('5.16.1', '5.16.1 # site')):
                result = self.action('action_save_ztp_script', {'content': text, 'revision': rev})
                self.assertFalse(result['success'])
                self.assertIn('target release', result['error'])
                self.assertEqual(self.script.read_text(), self.original_script)

    def test_target_lists_canonicalize_expanded_ipv6_before_ui_status_keying(self):
        (self.collector / 'devices.yaml').write_text(
            'devices:\n  "2001:0DB8:0:0:0:0:0:10": leaf-v6 @leaf\n'
            '  switch.example.test: leaf-dns @leaf\n')
        listed = self.action('action_list_devices', {})
        candidates = self.action('action_upgrade_candidates', {})
        for response in (listed, candidates):
            by_name = {row['hostname']: row['ip'] for row in response['devices']}
            self.assertEqual(by_name['leaf-v6'], '2001:db8::10')
            self.assertEqual(by_name['leaf-dns'], 'switch.example.test')

    def test_numeric_yaml_fields_are_normalized_for_every_target_list(self):
        (self.collector / 'devices.yaml').write_text(
            'devices:\n  192.0.2.9: {hostname: 123, role: 42}\n'
            '  192.0.2.10: {hostname: leaf-01, username: ops, role: leaf}\n')
        for action in ('action_list_bindings', 'action_list_devices', 'action_upgrade_candidates'):
            result = self.action(action, {})
            self.assertTrue(result['success'], result)
            rows = result['monitored'] if action == 'action_list_bindings' else result['devices']
            self.assertEqual([row['hostname'] for row in rows], ['123', 'leaf-01'])
            if action != 'action_list_bindings':
                self.assertEqual(rows[0]['role'], '42')
                self.assertEqual(rows[1]['username'], 'ops')

    def test_invalid_monitored_yaml_does_not_return_a_partial_list(self):
        (self.collector / 'devices.yaml').write_text(
            'devices:\n  192.0.2.9: leaf-00\n  192.0.2.10: {role: leaf}\n')
        result = self.action('action_list_bindings', {})
        self.assertFalse(result['success'])
        self.assertIn('devices.yaml', result['error'])
        self.assertNotIn('monitored', result)

    def test_empty_inventory_upgrade_candidates_remains_valid(self):
        (self.collector / 'devices.yaml').write_text('devices:\n')
        result = self.action('action_upgrade_candidates', {})
        self.assertTrue(result['success'], result)
        self.assertEqual(result['devices'], [])

    def test_base_action_supports_ipv4_ipv6_and_scoped_scp(self):
        result = self.action('action_deploy_base_config', {'devices': self.devices,
                              'files': ['tmux.conf'], 'disable_ztp': False})
        self.assertEqual(result['summary'], {'ok': 3, 'fail': 0, 'total': 3}, result)
        destinations = [argv[-1] for argv, _ in self.calls if 'scp' in argv]
        self.assertTrue(any(value.startswith('cumulus@[2001:db8::10]:/tmp/') for value in destinations))
        self.assertTrue(any(value.startswith('cumulus@[fe80::12%eth0]:/tmp/') for value in destinations))
        self.assertTrue(any(value.startswith('cumulus@192.0.2.10:/tmp/') for value in destinations))
        ssh = [argv for argv, _ in self.calls if 'ssh' in argv]
        self.assertTrue(any('cumulus@2001:db8::10' in argv for argv in ssh))
        self.assertTrue(any('cumulus@fe80::12%eth0' in argv for argv in ssh))
        self.assertFalse(any('sudo -n ztp -d' in (kwargs.get('input') or '') for _, kwargs in self.calls))

    def test_invalid_generated_config_preserves_existing_file_and_cannot_be_queued(self):
        path = self.generated / 'leaf-v4.yaml'
        original = path.read_bytes()
        for content in ('  \n', '# pending\n', '- set: [\n', 'foo: bar', '[null]',
                        'set: []\nset: {}\n', 'set: {system: {hostname: a, hostname: b}}'):
            with self.subTest(content=content):
                reply = self.action('action_upload_generated_config',
                                    {'filename': path.name, 'content': content})
                self.assertFalse(reply['success'])
                self.assertEqual(path.read_bytes(), original)
                path.write_text(content)
                self.assertFalse(self.action('action_config_deploy_start', self.devices[1])['success'])
                path.write_bytes(original)

    def test_one_configuration_can_be_deleted(self):
        # A file of a switch that is gone went to the next switch with its name, and only a shell could remove it.
        delete = lambda name: self.action('action_delete_generated_config', {'filename': name})
        names = lambda: sorted(path.name for path in self.generated.iterdir())
        self.assertEqual(delete('leaf-v4.yaml'), {'success': True, 'message': 'Deleted leaf-v4.yaml'})
        self.assertEqual(names(), ['leaf-link.yaml', 'leaf-v6.yaml'])
        self.assertFalse(self.action('action_config_deploy_start', self.devices[1])['success'])
        for name in ('leaf-v4.yaml', '../inventory.json', 'leaf-v6', '', None, ['leaf-v6.yaml']):
            reply = delete(name)
            self.assertFalse(reply['success'], name)
        self.assertTrue(self.inventory.exists())
        self.assertEqual(names(), ['leaf-link.yaml', 'leaf-v6.yaml'])
        # Not while an upgrade reads these files.
        refuse = mock.Mock(side_effect=lambda changed: self.api['error_json']('An upgrade runs'))
        with mock.patch.dict(self.api, reject_provision_source_change_during_upgrade=refuse):
            self.assertEqual(delete('leaf-v6.yaml')['error'], 'An upgrade runs')
        refuse.assert_called_once_with(['leaf-v6'])
        self.assertEqual(names(), ['leaf-link.yaml', 'leaf-v6.yaml'])

    def test_config_crlf_is_byte_exact_and_failed_stage_leaves_previous_file(self):
        path = self.generated / 'leaf-v4.yaml'
        raw = 'set: [new]\r\n'
        def upload():
            return self.action('action_upload_generated_config', {'filename': path.name, 'content': raw})
        old = path.read_bytes()
        run = self.api['run_checked']
        def fail_stage(argv, **kwargs):
            if argv[1] == 'chown' and Path(argv[-1]) != self.generated:
                raise OSError('ownership change failed')
            return run(argv, **kwargs)
        with mock.patch.dict(self.api, run_checked=fail_stage):
            self.assertEqual(upload()['error_code'], 'write_failed')
        self.assertEqual(path.read_bytes(), old)
        self.assertFalse(list(self.generated.glob('.nvue-*')))
        self.assertTrue(upload()['success'])
        self.assertEqual(path.read_bytes(), raw.encode())
        result = self.action('action_deploy_generated_config', self.devices[1])
        self.assertEqual(result['results'][0]['config_sha256'], hashlib.sha256(raw.encode()).hexdigest())

    def test_base_job_rejects_reassigned_inventory_before_contact(self):
        self.api['launch_deploy_worker'] = mock.Mock(return_value=1)
        device = self.devices[1]
        for field in ('mac', 'serial'):
            with self.subTest(field=field):
                device['serial'] = 'S1'
                self.inventory.write_text(json.dumps({'bindings': self.devices}))
                payload = {'devices': [{'ip': device['ip'], 'hostname': device['hostname'],
                                        'expected_mac': device['mac'], 'expected_serial': device['serial']}],
                           'files': ['tmux.conf']}
                job = self.action('action_base_deploy_start', payload)['job']
                device[field] = '02:00:00:00:00:55' if field == 'mac' else 'S2'
                self.inventory.write_text(json.dumps({'bindings': self.devices}))
                self.api['run_deploy_worker'](job['id'])
                self.assertEqual(self.api['load_deploy_job'](job['id'])['fail'], 1)
        self.assertFalse(any('scp' in args or 'ssh' in args for args, _ in self.calls))

    def test_base_selection_matches_terminal_dns_dot_but_not_another_name(self):
        for name in ('LEAF-V4.', 'leaf-v4.east'):
            (self.collector / 'devices.yaml').write_text(f'devices:\n  192.0.2.10: {name}\n')
            item = self.action('action_list_devices', {})['devices'][0]
            if name.endswith('.'):
                self.api['require_selected_identity'](item)
                target = self.api['canonicalize_inventory_target'](item)
                self.assertEqual(target['expected_mac'], self.devices[1]['mac'])
                self.assertEqual(target['hostname'], 'leaf-v4')
            else:
                with self.assertRaises(ValueError):
                    self.api['require_selected_identity'](item)

    def test_serial_mapping_rejects_stale_auto_fill_and_live_conflicts(self):
        current = self.action('action_get_serial_mapping', {})
        body = dict(revision=current['revision'], inventory_revision=self.api['inventory_revision'](),
                    mappings=[dict(serial='SN11', hostname='leaf-v4')])
        self.inventory.write_text(json.dumps({'bindings': [dict(self.devices[1], serial='SN99')]}))
        self.assertEqual(self.action('action_save_serial_mapping', body)['error_code'], 'revision_conflict')
        self.assertEqual(self.action('action_get_serial_mapping', {})['mappings'], [])
        del body['inventory_revision']
        self.assertEqual(self.action('action_save_serial_mapping', body)['error_code'], 'identity_conflict')
        body['mappings'][0]['serial'] = 'SN99'
        self.assertTrue(self.action('action_save_serial_mapping', body)['success'])

    def test_serial_mapping_rejects_swapped_assignments_even_with_both_configs(self):
        devices = [dict(row, serial=f'LAB1000{i}') for i, row in enumerate(self.devices[:2], 1)]
        self.inventory.write_text(json.dumps({'bindings': devices}))
        current = self.action('action_get_serial_mapping', {})
        rows = [dict(serial=d['serial'], hostname=d['hostname']) for d in devices]
        body = dict(revision=current['revision'], inventory_revision=self.api['inventory_revision']())
        for mappings in ([dict(row, hostname=rows[1-i]['hostname']) for i, row in enumerate(rows)],
                         [dict(serial='lab10001', hostname='new-switch')]):
            result = self.action('action_save_serial_mapping', dict(body, mappings=mappings))
            self.assertEqual(result['error_code'], 'identity_conflict')
            self.assertIn('leaf-v6', result['error'])
            self.assertEqual(self.action('action_get_serial_mapping', {})['revision'], current['revision'])
        rows.append(dict(serial='LAB10003', hostname='not-yet-in-inventory'))
        self.assertEqual(self.action('action_save_serial_mapping', dict(body, mappings=rows))['mappings'], rows)

    def test_serial_mapping_requires_current_read_and_atomic_publication(self):
        def read():
            return self.action('action_get_serial_mapping', {})
        def write(rev, rows):
            return self.action('action_save_serial_mapping', {'revision': rev, 'mappings': rows})
        rows = [{'hostname': 'leaf-v4', 'serial': 'S1'}]
        original = read()['revision']
        saved = write(original, rows)
        self.assertEqual(saved['revision'], read()['revision'])
        self.assertEqual(write(original, [])['error_code'], 'revision_conflict')
        with mock.patch.dict(self.api, run_checked=mock.Mock(side_effect=OSError('chown'))):
            self.assertEqual(write(saved['revision'], [])['error_code'], 'write_failed')
            with self.assertRaises(OSError):
                self.api['write_managed_text'](str(self.script), 'new', 0o775)
        self.assertEqual(read()['mappings'], rows)
        self.assertEqual(self.script.read_text(), self.original_script)
        self.assertFalse(list(self.web.glob('.ztp-*')))

    def test_serial_mapping_matches_config_in_both_creation_orders(self):
        def save(hostname):
            rev = self.action('action_get_serial_mapping', {})['revision']
            return self.action('action_save_serial_mapping', {
                'revision': rev, 'mappings': [{'serial': 'S1', 'hostname': hostname}]})
        for alias in ('LEAF-V4', 'leaf-v4.'):
            self.assertEqual(save(alias)['mappings'][0]['hostname'], 'leaf-v4')
        self.assertTrue(save('Leaf-99')['success'])
        payload = {'filename': 'leaf-99.yml', 'content': 'set: []'}
        self.assertEqual(self.action('action_upload_generated_config', payload)['error_code'],
                         'config_conflict')
        payload['filename'] = 'Leaf-99.yml'
        self.assertTrue(self.action('action_upload_generated_config', payload)['success'])

    def test_existing_ztp_config_pins_inventory_spelling_before_save(self):
        for name in ('Leaf-New', 'leaf-new.'):
            self.inventory.write_text(json.dumps({'bindings': []}))
            revision = self.action('action_get_serial_mapping', {})['revision']
            self.assertTrue(self.action('action_save_serial_mapping', {
                'revision': revision, 'mappings': [dict(serial='SERIAL999', hostname=name)]})['success'])
            config = dict(filename=name + '.yaml', content='set: []')
            self.assertTrue(self.action('action_upload_generated_config', config)['success'])
            before = self.inventory.read_bytes()
            row = dict(self.devices[1], hostname='leaf-new', serial='SERIAL999')
            result = self.action('action_save_bindings', dict(bindings=[row], restart_dhcp=False))
            self.assertEqual(result['error_code'], 'config_conflict')
            self.assertEqual(before, self.inventory.read_bytes())
            self.assertTrue(self.action('action_upload_generated_config', config)['success'])
            (self.generated / config['filename']).unlink()

    def save_inventory(self, rows):
        journal = str(self.root / 'transaction.json')
        with mock.patch.dict(self.api, PROVISION_TRANSACTION_FILE=journal):
            return self.action('action_save_bindings', dict(bindings=rows, restart_dhcp=False))

    def ztp_lookup(self, serial):
        """What a switch makes of the published mapping."""
        source = self.original_script
        functions = [source[source.index(f'function {name}(){{'):].split('\n}\n', 1)[0] + '\n}\n'
                     for name in ('is_valid_serial', 'select_hostname_from_mapping')]
        run = self.real_run(
            ['bash', '--noprofile', '--norc', '-s', serial, Path(self.api['SERIAL_MAPPING_FILE']).read_text()],
            input=''.join(functions) + 'select_hostname_from_mapping "$1" "$2"\n',
            capture_output=True, text=True)
        return run.returncode, run.stdout.strip()

    def test_a_comment_after_a_hostname_loads_and_the_next_save_removes_it(self):
        mapping = Path(self.api['SERIAL_MAPPING_FILE'])
        mapping.write_text('# lab\nSN1  leaf-v4  # rack 4\nSN2 leaf-v6 #spare\nSN3 leaf-link\n')
        self.assertEqual(self.ztp_lookup('SN3'), (2, ''))
        loaded = self.action('action_get_serial_mapping', {})
        self.assertTrue(loaded['success'], loaded)
        rows = [dict(serial='SN1', hostname='leaf-v4'), dict(serial='SN2', hostname='leaf-v6'),
                dict(serial='SN3', hostname='leaf-link')]
        self.assertEqual(loaded['mappings'], rows)
        self.assertEqual(loaded['commented_lines'], [2, 3])
        upload = {'filename': 'leaf-v4.yaml', 'content': 'set: []'}
        self.assertTrue(self.action('action_upload_generated_config', upload)['success'])
        saved = self.action('action_save_serial_mapping', {'revision': loaded['revision'], 'mappings': rows})
        self.assertTrue(saved['success'], saved)
        self.assertEqual(self.action('action_get_serial_mapping', {})['commented_lines'], [])
        self.assertEqual(self.ztp_lookup('SN1'), (0, 'leaf-v4'))

    def test_an_unreadable_mapping_line_blocks_only_a_new_name_or_serial(self):
        mapping = Path(self.api['SERIAL_MAPPING_FILE'])
        for line in ('SN1', 'SN1 leaf-v4 rack-4'):
            mapping.write_text('SN9 other\n' + line + '\n')
            self.assertIn('line 2', self.action('action_get_serial_mapping', {})['error'])
            self.inventory.write_text(json.dumps({'bindings': self.devices}))
            rows = [dict(row, role='leaf') for row in self.devices]
            self.assertTrue(self.save_inventory(rows)['success'])
            self.assertTrue(self.save_inventory(rows[:2])['success'])
            before = self.inventory.read_bytes()
            for changed in (dict(rows[0], serial='SN5'), dict(rows[0], hostname='leaf-new')):
                reply = self.save_inventory([changed, rows[1]])
                self.assertFalse(reply['success'])
                self.assertIn('line 2', reply['error'])
                self.assertEqual(self.inventory.read_bytes(), before)

    def test_older_config_files_and_mappings_do_not_block_other_inventory_rows(self):
        rows = [dict(row, serial=f'SN{i}') for i, row in enumerate(self.devices, 1)]
        mapping = Path(self.api['SERIAL_MAPPING_FILE'])
        config = self.generated / 'leaf-v4.yaml'

        def capital():
            config.rename(self.generated / 'renamed')
            (self.generated / 'renamed').rename(self.generated / 'LEAF-V4.yaml')

        def both():
            (self.generated / 'leaf-v4.yml').write_text('set: [other]\n')

        def reassigned():
            mapping.write_text('SN77 leaf-v4\n')

        for prepare, code in ((capital, 'config_conflict'), (both, 'config_conflict'),
                              (reassigned, 'identity_conflict')):
            with self.subTest(prepare=prepare.__name__):
                for leftover in self.generated.glob('*eaf-v4*'):
                    leftover.unlink()
                for leftover in self.generated.glob('LEAF-V4*'):
                    leftover.unlink()
                config.write_text('set: []\n')
                mapping.write_text('')
                self.inventory.write_text(json.dumps({'bindings': rows}))
                prepare()
                # Another device gets its serial number after a replacement,
                # and the affected one a role.
                edited = [dict(rows[0], serial='SN9'), dict(rows[1], role='leaf'), rows[2]]
                self.assertTrue(self.save_inventory(edited)['success'])
                saved = json.loads(self.inventory.read_text())['bindings']
                self.assertEqual([saved[0]['serial'], saved[1]['role']], ['SN9', 'leaf'])
                # A device that takes the name now has to agree with the files.
                self.inventory.write_text(json.dumps({'bindings': [rows[0], rows[2]]}))
                reply = self.save_inventory(rows)
                self.assertEqual(reply['error_code'], code, reply)
                self.inventory.write_text(json.dumps({'bindings': [dict(rows[1], commented=True)]}))
                self.assertEqual(self.save_inventory([rows[1]])['error_code'], code)

    def test_older_mapping_rows_do_not_block_a_new_one(self):
        rows = [dict(row, serial=f'SN{i}') for i, row in enumerate(self.devices, 1)]
        self.inventory.write_text(json.dumps({'bindings': rows}))
        mapping = Path(self.api['SERIAL_MAPPING_FILE'])
        mapping.write_text('SN77 leaf-v6\nSN2 leaf-v4\nSN3 leaf-link\n')
        (self.generated / 'leaf-v4.yml').write_text('set: [other]\n')
        (self.generated / 'leaf-link.yaml').rename(self.generated / 'renamed')
        (self.generated / 'renamed').rename(self.generated / 'LEAF-LINK.yaml')
        current = self.action('action_get_serial_mapping', {})
        old = current['mappings']

        def save(mappings):
            return self.action('action_save_serial_mapping', {
                'revision': self.action('action_get_serial_mapping', {})['revision'], 'mappings': mappings})
        added = dict(serial='SN8', hostname='new-switch')
        saved = save(old + [added])
        self.assertTrue(saved['success'], saved)
        self.assertEqual(saved['mappings'], old + [added])
        # The same rows are refused when they are what the save adds.
        self.assertTrue(save([added])['success'])
        for row, code in zip(old, ('identity_conflict', 'config_conflict', 'config_conflict')):
            with self.subTest(row=row):
                reply = save([added, row])
                self.assertEqual(reply['error_code'], code, reply)
                self.assertEqual(self.action('action_get_serial_mapping', {})['mappings'], [added])

    def test_inventory_alone_pins_ztp_config_spelling(self):
        (self.generated / 'leaf-v4.yaml').unlink()
        for filename in ('LEAF-V4.yaml', 'leaf-v4..yaml'):
            reply = self.action('action_upload_generated_config', {'filename': filename, 'content': 'set: []'})
            self.assertEqual(reply['error_code'], 'config_conflict')
            self.assertFalse((self.generated / filename).exists())
        revision = self.action('action_get_serial_mapping', {})['revision']
        mapped = self.action('action_save_serial_mapping', {
            'revision': revision, 'mappings': [{'serial': 'S1', 'hostname': 'LEAF-V4'}]})
        self.assertEqual(mapped['mappings'][0]['hostname'], 'leaf-v4')

    def test_ztp_refuses_invalid_server_address_or_port(self):
        saved = self.action('action_get_ztp_script', {})
        for server in ('192.0.2.250:99999', '999.999.999.999'):
            updated = saved['content'].replace('192.0.2.250', server)
            reply = self.action('action_save_ztp_script', {'content': updated, 'revision': saved['revision']})
            self.assertEqual(reply['error_code'], 'invalid_ztp_script')
            self.assertEqual(self.script.read_text(), saved['content'])

    def test_missing_default_base_files_stop_before_queue(self):
        self.api['launch_deploy_worker'] = mock.Mock(return_value=1)
        for extra in ({}, {'files': []}, {'files': list(self.api['FILE_DEPLOY_MAP'])}):
            result = self.action('action_base_deploy_start', {
                'devices': self.devices[:1], 'disable_ztp': True, **extra})
            self.assertFalse(result['success'])
            self.assertIn('nvc', result['error'])
        self.api['launch_deploy_worker'].assert_not_called()

    def test_selected_base_files_must_all_match_before_copy(self):
        self.api['launch_deploy_worker'] = mock.Mock(return_value=1)
        payload = {'devices': self.devices[:1], 'files': ['tmux.conf', 'bash.bashrc']}
        path = self.base / 'bash.bashrc'
        self.assertFalse(self.action('action_base_deploy_start', payload)['success'])
        for missing in (False, True):
            path.write_text('original\n')
            job = self.action('action_base_deploy_start', payload)['job']['id']
            if missing:
                path.unlink()
            else:
                path.write_text('changed\n')
            self.api['run_deploy_worker'](job)
            self.assertEqual(self.api['load_deploy_job'](job)['fail'], 1)
        self.assertFalse(any('scp' in cmd for cmd, _ in self.calls))

    def test_incomplete_base_queue_rejected_before_first_device(self):
        self.api['launch_deploy_worker'] = mock.Mock()
        for field in ('deploy_order', 'expected_mac', 'expected_serial', 'base_manifest'):
            job_id = self.action('action_base_deploy_start', {
                'devices': self.devices[:2], 'files': ['tmux.conf']})['job']['id']
            job = self.api['load_deploy_job'](job_id)
            job['devices'][1].pop(field)
            self.api['save_deploy_job'](job)
            self.api['run_deploy_worker'](job_id)
            saved = self.api['load_deploy_job'](job_id)
            self.assertEqual(saved['status'], 'failed')
            self.assertIn('Incomplete Base Config', saved['error'])
        self.assertFalse(any('scp' in cmd or 'ssh' in cmd for cmd, _ in self.calls))

    def test_base_scp_reads_only_staged_bytes_and_verifies_before_install(self):
        source = self.base / 'tmux.conf'
        expected = source.read_bytes()
        actual = []
        def copy(cmd, **kwargs):
            if 'scp' in cmd:
                source.write_bytes(b'new content\n')
                actual.append(Path(cmd[-2]).read_bytes())
            return self.run_command(cmd, **kwargs)
        with mock.patch('subprocess.run', side_effect=copy):
            result = self.action('action_deploy_base_config', {'devices': self.devices[:1], 'files': ['tmux.conf']})
        self.assertEqual(result['summary']['ok'], 1, result)
        self.assertEqual(actual, [expected])
        script = next(kw['input'] for _, kw in self.calls if 'NFA_BASE_OK' in (kw.get('input') or ''))
        self.assertIn(hashlib.sha256(expected).hexdigest(), script)
        self.assertLess(script.index('sha256sum -c'), script.index('sudo -n install'))
        self.assertLess(script.index('sha256sum -c'), script.index('installing | sudo -n tee'))
        self.assertLess(script.index('installing | sudo -n tee'), script.index('sudo -n install'))
        self.assertLess(script.rindex('sudo -n install'), script.rindex('sudo -n tee'))
        self.assertFalse(list(Path(self.api['deploy_jobs_dir']()).glob('.base-*')))

    def test_base_config_writes_the_home_of_cumulus_also_with_another_login(self):
        # "username: admin": .profile was written without sudo, behind the last file of eight.
        (self.base / 'bash.bashrc').write_text('# prompt\n')
        result = self.action('action_deploy_base_config', {'devices': [dict(self.devices[0], username='admin')], 'files': ['bash.bashrc']})
        self.assertEqual(result['summary']['ok'], 1, result)
        script = next(kw['input'] for _, kw in self.calls if 'NFA_BASE_OK' in (kw.get('input') or ''))
        home = [line for line in script.splitlines() if '/home/cumulus/' in line]
        # The first one keeps what stood there
        self.assertRegex(home.pop(0), r'^\[ -e \S+ \] \|\| sudo -n sh -c .*before-nfa.* sh .*/home/cumulus/\.profile$')
        self.assertEqual(len(home), 3, home)
        for line in home:
            self.assertRegex(line, r'(^|\| )sudo -n (install|rm|tee) [^>]*/home/cumulus/\.\w+', line)

    def test_base_device_identity_failure_never_copies_or_installs(self):
        self.remote_identity_ok = False
        result = self.action('action_deploy_base_config', {'devices': [self.devices[0]], 'files': ['tmux.conf']})
        self.assertEqual(result['summary']['fail'], 1)
        self.assertIn('Identity verification failed', result['results'][0]['error'])
        self.assertFalse(any('scp' in argv for argv, _ in self.calls))

    def test_base_copy_failure_cleans_stage_and_never_installs(self):
        self.scp_ok = False
        result = self.action('action_deploy_base_config', {'devices': [self.devices[0]], 'files': ['tmux.conf']})
        self.assertEqual(result['summary']['fail'], 1)
        self.assertTrue(any('rm -rf -- /tmp/nfa-base-' in argv[-1] for argv, _ in self.calls))
        self.assertFalse(any('NFA_BASE_OK' in (kwargs.get('input') or '') for _, kwargs in self.calls))

    def test_identity_authorization_normalizes_ipv6_and_rejects_stale_identity(self):
        target = dict(self.devices[0], ip='2001:0db8:0:0:0:0:0:10')
        actual = self.api['canonicalize_inventory_target'](target)
        self.assertEqual(actual['ip'], '2001:db8::10')
        with self.assertRaisesRegex(ValueError, 'MAC changed'):
            self.api['canonicalize_inventory_target'](dict(target, expected_mac='aa:bb:cc:dd:ee:ff'))
        with self.assertRaisesRegex(ValueError, 'no longer matches'):
            self.api['canonicalize_inventory_target'](dict(target, ip='2001:db8::99'))
        with self.assertRaisesRegex(ValueError, 'Invalid device IP'):
            self.api['canonicalize_inventory_target'](dict(self.devices[2], ip='fe80::12'))

    def test_direct_deploy_honors_raw_selection_mac(self):
        stale = dict(self.devices[1], mac='02:00:00:00:00:77')
        for action in ('action_deploy_base_config', 'action_deploy_generated_config'):
            reply = self.action(action, {'devices': [stale], 'files': ['tmux.conf']})
            self.assertFalse(reply['success'])
            self.assertIn('MAC changed', reply['error'])
        self.assertFalse(any('scp' in args or 'ssh' in args for args, _ in self.calls))

    def test_non_boolean_mutation_options_are_refused(self):
        for value in ('false', 0, None):
            for action, request in (
                ('action_discovery_start', {'apply_post_provision': value}),
                ('action_save_post_provision', {'auto_ztp_disable': value}),
                ('action_save_bindings', {'bindings': [], 'rebuild_devices': value}),
                ('action_save_bindings', {'bindings': [], 'sync_devices': value}),
                ('action_save_bindings', {'bindings': [dict(self.devices[1], commented=value)]}),
                ('action_base_deploy_start', {'devices': self.devices, 'disable_ztp': value}),
            ):
                with self.subTest(action=action, request=request):
                    self.assertFalse(self.action(action, request)['success'])
        self.assertFalse(any('scp' in args or 'ssh' in args for args, _ in self.calls))

    def test_changed_valid_base64_snapshot_fails_before_deploy(self):
        self.api['launch_deploy_worker'] = mock.Mock(return_value=1)
        job_id = self.action('action_config_deploy_start', self.devices[1])['job']['id']
        job = self.api['load_deploy_job'](job_id)
        job['config_snapshots_b64']['leaf-v4.yaml'] = base64.b64encode(b'set: [new]\n').decode()
        self.api['save_deploy_job'](job)
        self.api['run_deploy_worker'](job_id)
        self.assertEqual(self.api['load_deploy_job'](job_id)['status'], 'failed')
        self.assertFalse(any('ssh' in args for args, _ in self.calls))

    def test_equivalent_ipv6_mutations_share_lock_file(self):
        with self.api['device_mutation_lock']('2001:db8::10'):
            pass
        with self.api['device_mutation_lock']('2001:0db8:0:0:0:0:0:10'):
            pass
        self.assertEqual(len(list((self.root / 'discovery-jobs').glob('.device-deploy-*.lock'))), 1)

    def test_generated_config_ipv6_uses_exact_ssh_stdin_without_http_server(self):
        self.api['get_server_ip'] = mock.Mock(side_effect=AssertionError('IPv6 config must not require HTTP'))
        content = b'set: []\n# literal $(touch /tmp/not-executed)\n'
        (self.generated / 'leaf-v6.yaml').write_bytes(content)
        result = self.action('action_deploy_generated_config', {'devices': [self.devices[0]]})
        self.assertEqual(result['summary']['ok'], 1, result)
        script = next(kwargs['input'] for _, kwargs in self.calls if 'NFA_CONFIG_OK' in (kwargs.get('input') or ''))
        self.assertNotIn('curl ', script)
        self.assertIn(base64.b64encode(content).decode(), script)
        self.assertNotIn('touch /tmp/not-executed', script)
        self.assertLess(script.index('EXPECTED_MAC='), script.index('sudo nv config replace'))

    def test_generated_config_selects_only_one_payload_for_both_extensions(self):
        device = self.devices[1]
        path = self.generated / 'leaf-v4.yaml'
        alternate = path.with_suffix('.yml')
        upload = lambda name: self.action('action_upload_generated_config',
                                         {'filename': name, 'content': 'set: [new]\n'})
        for alias in ('LEAF-v4.yml', 'leaf-v4..yml', 'LEAF-V4.yaml'):
            self.assertEqual(upload(alias)['error_code'], 'config_conflict')
        for first, second in ((path, alternate), (alternate, path)):
            if not first.exists():
                second.rename(first)
            before = first.read_bytes()
            self.assertEqual(upload(second.name)['error_code'], 'config_conflict')
            self.assertFalse(second.exists())
            self.assertEqual(first.read_bytes(), before)
            second.write_bytes(b'different\n')
            self.assertFalse(self.action('action_config_deploy_start', device)['success'])
            self.assertFalse(self.action('action_list_generated_configs', device)['success'])
            second.write_bytes(before)
            preview = self.action('action_list_generated_configs', device)
            self.assertEqual(preview['config_sha256'], hashlib.sha256(before).hexdigest())
            second.unlink()
            self.assertTrue(upload(first.name)['success'])
            first.write_bytes(b'changed after preview\n')
            changed = dict(device, config_sha256=preview['config_sha256'])
            self.assertFalse(self.action('action_config_deploy_start', changed)['success'])
            first.write_bytes(before)
        self.assertFalse(any('ssh' in cmd for cmd, _ in self.calls))

    def test_sync_rejects_duplicate_source_and_destination_extensions(self):
        folder = self.root / 'files/generated_config_folder'
        folder.mkdir(parents=True)
        for name in ('leaf-v4.yml', 'new.yml', 'new.yaml', 'unique.yaml'):
            (folder / name).write_text('set: [new]\n')
        with mock.patch.dict(os.environ, ANSIBLE_DIR=str(self.root)):
            reply = self.action('action_sync_generated_configs', {})
        self.assertFalse(reply['success'])
        self.assertEqual(reply['copied'], 1)
        self.assertEqual(len(reply['errors']), 3)
        self.assertEqual((self.generated / 'leaf-v4.yaml').read_text(), 'set: []\n')
        self.assertFalse((self.generated / 'leaf-v4.yml').exists())
        self.assertFalse(list(self.generated.glob('new.*')))

    def test_ztp_checks_both_names_before_accepting_a_config(self):
        lookup = self.original_script.split('function find_config_url(){', 1)[1].split('\n}', 1)[0]
        script = """
curl() {
    while [ "$1" != --output ]; do shift; done
    dest=$2
    while [ "$1" != -- ]; do shift; done
    file=$(basename "$2")
    if [ -f "$file" ]; then cp "$file" "$dest"; printf 200; else printf 404; fi
}
function find_config_url(){""" + lookup + '\n}\nfind_config_url leaf-v4 startup.test\n'
        def run():
            return self.real_run(['bash', '--noprofile', '--norc', '-s'], input=script,
                                 cwd=self.generated, capture_output=True, text=True)
        other = self.generated / 'leaf-v4.yml'
        other.write_text('different\n')
        self.assertEqual(run().returncode, 2)
        self.assertFalse((self.generated / 'startup.test').exists())
        other.write_text('set: []\n')
        self.assertEqual(run().returncode, 0)
        (self.generated / 'leaf-v4.yaml').unlink()
        self.assertTrue(run().stdout.strip().endswith('leaf-v4.yml'))
        other.unlink()
        self.assertEqual(run().returncode, 1)

    def test_lost_start_response_reuses_approval_and_identity_across_completion(self):
        import uuid
        for action in ('action_base_deploy_start', 'action_config_deploy_start'):
            launcher = self.api['launch_deploy_worker'] = mock.Mock(return_value=1)
            request = dict(devices=[self.devices[1]], files=['tmux.conf'], request_id=str(uuid.uuid4()))
            first = self.action(action, request)['job']
            self.assertEqual(first['id'], request['request_id'])
            for again in (request, dict(request, request_id=None), dict(request, request_id=str(uuid.uuid4()))):
                self.assertEqual(self.action(action, again)['job']['id'], first['id'])
            wrong = dict(request, devices=[self.devices[0]])
            self.assertFalse(self.action(action, wrong)['success'])
            self.assertFalse(self.action(action, dict(request, request_id='bad-id'))['success'])
            self.api['run_deploy_worker'](first['id'])
            result = self.action(action, request)['job']
            self.assertEqual(result['id'], first['id'])
            self.assertTrue(result['complete'])
            self.assertNotIn('config_snapshots_b64', result)
            launcher.assert_called_once_with(first['id'])
            fresh = self.action(action, dict(request, request_id=str(uuid.uuid4())))['job']
            self.assertNotEqual(fresh['id'], first['id'])
            self.assertEqual(launcher.call_count, 2)

    def test_intervening_target_approval_prevents_reusing_first_batch(self):
        self.api['launch_deploy_worker'] = mock.Mock(return_value=1)
        for kind, path in [('base', self.base / 'tmux.conf'),
                           ('config', self.generated / 'leaf-v4.yaml')]:
            start = f'action_{kind}_deploy_start'
            payload = dict(devices=self.devices[:2], files=['tmux.conf'])
            original = path.read_bytes()
            first = self.action(start, payload)['job']['id']
            # A is still open on the other device. The overlapping B has
            # completed and even its job record may already have been pruned.
            path.write_bytes(original + b'\n# interim\n')
            second = self.action(start, dict(payload, devices=[self.devices[1]]))['job']['id']
            self.api['run_deploy_worker'](second)
            self.assertEqual(self.api['load_deploy_job'](second)['ok'], 1)
            self.api['prune_deploy_jobs'](0)
            path.write_bytes(original)
            third = self.action(start, payload)['job']['id']
            self.assertNotEqual(first, third)
            self.assertEqual(self.action(start, payload)['job']['id'], third)
            self.api['run_deploy_worker'](third)
            self.assertEqual(self.api['load_deploy_job'](third)['ok'], 2)

    def test_coalesced_reverse_selection_honours_both_request_ids(self):
        import uuid
        for kind in ('base', 'config'):
            launch = self.api['launch_deploy_worker'] = mock.Mock(return_value=1)
            start = f'action_{kind}_deploy_start'
            status = f'action_{kind}_deploy_status'
            first = dict(devices=self.devices[:2], files=['tmux.conf'], request_id=str(uuid.uuid4()))
            other = dict(first, devices=first['devices'][::-1], request_id=str(uuid.uuid4()))
            job = self.action(start, first)['job']
            self.assertEqual(self.action(start, other)['job']['id'], job['id'])
            self.api['run_deploy_worker'](job['id'])
            reply = self.action(status, dict(job_id=other['request_id'], observe_only=True))
            self.assertEqual(reply['merged_request_id'], other['request_id'])
            direct = self.action(status, dict(job_id=job['id'], observe_only=True))
            self.assertNotIn('merged_request_id', direct)
            read = reply['job']
            self.assertNotIn('request_aliases', read)
            self.assertEqual(read['id'], job['id'])
            self.assertEqual(read['ok'], 2)
            self.assertTrue(self.action(start, other)['job']['complete'])
            self.assertFalse(self.action(start, dict(other, devices=[self.devices[0]]))['success'])
            launch.assert_called_once_with(job['id'])

    def test_pruning_preserves_long_running_results_and_recent_bursts(self):
        import uuid
        jobs = []
        now = int(time.time())
        for created, finished in [(now-9000, now-4000), (now-8000, now-5000), (now-10, now)]:
            job = dict(id=str(uuid.uuid4()), complete=True, created_at=created, completed_at=finished)
            self.api['save_deploy_job'](job)
            jobs.append(job)
        self.api['prune_deploy_jobs'](2)
        self.assertEqual(self.api['list_deploy_jobs'](), [jobs[2], jobs[0]])
        recent = dict(jobs[2], id=str(uuid.uuid4()), completed_at=now-1)
        self.api['save_deploy_job'](recent)
        self.api['prune_deploy_jobs'](1)
        self.assertEqual({j['id'] for j in self.api['list_deploy_jobs']()}, {jobs[2]['id'], recent['id']})

    def test_concurrent_deployment_submissions_share_one_job_and_one_worker(self):
        import threading
        import uuid
        from concurrent.futures import ThreadPoolExecutor

        launcher = self.api['launch_deploy_worker'] = mock.Mock(return_value=1)
        devices, snapshots, error = self.api['prepare_generated_config_deploy'](self.devices[1], queued=True)
        self.assertIsNone(error)
        ready = threading.Barrier(4, timeout=10)
        request_id = str(uuid.uuid4())

        def submit(order):
            ready.wait()
            return self.api['start_deploy_job'](
                'generated_config', [dict(devices[0], deploy_order=order)],
                request_id=request_id if order % 2 else str(uuid.uuid4()),
                config_snapshots=snapshots)['id']

        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = set(pool.map(submit, range(1, 5)))
        self.assertEqual(len(ids), 1)
        launcher.assert_called_once_with(next(iter(ids)))
        self.assertEqual(len(self.api['list_deploy_jobs']()), 1)

    def test_active_deployments_reconnect_without_relaunching_workers(self):
        launcher = self.api['launch_deploy_worker'] = mock.Mock(return_value=1)
        ids = []
        for device in self.devices[:2]:
            job = self.action('action_config_deploy_start', device)['job']
            ids.append(job['id'])
            job = self.api['load_deploy_job'](job['id'])
            job['worker_started_at'] = job['worker_heartbeat'] = int(time.time()) - 240
            self.api['save_deploy_job'](job)
        launcher.reset_mock()
        active = self.action('action_config_deploy_active', {})
        self.assertEqual({job['id'] for job in active['jobs']}, set(ids))
        for job in active['jobs']:
            self.assertNotIn('config_snapshots_b64', job)
            result = self.action('action_config_deploy_status', {'job_id': job['id'], 'observe_only': True})
            self.assertFalse(result['job']['complete'])
        launcher.assert_not_called()

    def test_corrupt_snapshot_and_unlaunchable_worker_reach_terminal_state(self):
        for malformed in (False, True):
            self.api['launch_deploy_worker'] = mock.Mock(return_value=1)
            job_id = self.action('action_config_deploy_start', self.devices[1])['job']['id']
            job = self.api['load_deploy_job'](job_id)
            if malformed:
                job['config_snapshots_b64']['leaf-v4.yaml'] = 'Y'
            job['worker_started_at'] = job['worker_heartbeat'] = int(time.time()) - 240
            self.api['save_deploy_job'](job)
            launcher = mock.Mock(side_effect=self.api['run_deploy_worker'] if malformed else OSError('EIO'))
            with mock.patch.dict(self.api, launch_deploy_worker=launcher):
                for _ in range(4):
                    state = self.action('action_config_deploy_status', {'job_id': job_id})['job']
            self.assertTrue(state['complete'])
            self.assertEqual(state['status'], 'failed')
            self.assertTrue(state['error'])
            self.assertLessEqual(launcher.call_count, 3)

    def test_missing_local_result_cannot_repeat_remote_nvue_replace(self):
        self.api['launch_deploy_worker'] = mock.Mock(return_value=1)
        job_id = self.action('action_config_deploy_start', self.devices[1])['job']['id']
        pending = self.api['load_deploy_job'](job_id)
        self.api['run_deploy_worker'](job_id)
        self.assertEqual(self.api['load_deploy_job'](job_id)['ok'], 1)
        self.api['save_deploy_job'](pending)
        self.calls.clear()
        self.api['run_deploy_worker'](job_id)
        result = self.api['load_deploy_job'](job_id)
        self.assertIn('outcome unknown', result['results'][0]['error'])
        self.assertFalse(any('ssh' in cmd for cmd, _ in self.calls))

    def test_stale_worker_cannot_undo_a_later_deployment_after_pruning(self):
        self.api['launch_deploy_worker'] = mock.Mock(return_value=1)
        first = self.action('action_config_deploy_start', {'devices': self.devices[:2]})['job']
        stale = self.api['load_deploy_job'](first['id'])
        stale['worker_started_at'] = stale['worker_heartbeat'] = int(time.time()) - 190
        self.api['save_deploy_job'](stale)
        (self.generated / 'leaf-v4.yaml').write_bytes(b'- set:\n    system: {}\n')
        second = self.action('action_config_deploy_start', self.devices[1])['job']
        self.api['run_deploy_worker'](second['id'])
        self.assertEqual(self.api['load_deploy_job'](second['id'])['ok'], 1)
        self.api['prune_deploy_jobs'](0)
        self.calls.clear()
        self.action('action_config_deploy_status', {'job_id': first['id']})
        self.api['launch_deploy_worker'].assert_called_with(first['id'])
        self.api['run_deploy_worker'](first['id'])
        result = self.api['load_deploy_job'](first['id'])
        self.assertEqual((result['ok'], result['fail']), (1, 1))
        self.assertIn('superseded', next(r['error'] for r in result['results'] if not r['success']))
        self.assertFalse(any('192.0.2.10' in str(cmd) for cmd, _ in self.calls if 'ssh' in cmd))

    def test_generated_config_ipv4_uses_verified_snapshot(self):
        self.api['get_server_ip'] = mock.Mock(side_effect=AssertionError('Config must not require HTTP'))
        result = self.action('action_deploy_generated_config', {'devices': [self.devices[1]]})
        self.assertEqual(result['summary']['ok'], 1, result)
        script = next(kwargs['input'] for _, kwargs in self.calls if 'NFA_CONFIG_OK' in (kwargs.get('input') or ''))
        self.assertNotIn('curl ', script)
        self.assertIn(base64.b64encode(b'set: []\n').decode(), script)
        digest = hashlib.sha256(b'set: []\n').hexdigest()
        self.assertIn(digest, script)
        self.assertEqual(result['results'][0]['config_sha256'], digest)
        self.assertLess(script.index('sha256sum -c'), script.index('sudo nv config replace'))

    def test_generated_config_batch_pins_all_content_before_workers_start(self):
        original = self.api['deploy_config_to_device']
        snapshots = []
        def deploy(device, server, content):
            snapshots.append(content)
            # Upload after job submission, before this worker can send data.
            for path in self.generated.glob('*.yaml'):
                path.write_bytes(b'set: [changed]\n')
            return original(device, server, content)
        self.api['deploy_config_to_device'] = deploy
        result = self.action('action_deploy_generated_config', {'devices': self.devices[:2]})
        self.assertEqual(result['summary']['ok'], 2, result)
        self.assertEqual(snapshots, [b'set: []\n', b'set: []\n'])
        scripts = [kwargs['input'] for _, kwargs in self.calls
                   if 'NFA_CONFIG_OK' in (kwargs.get('input') or '')]
        self.assertEqual(len(scripts), 2)
        for script in scripts:
            self.assertIn(base64.b64encode(b'set: []\n').decode(), script)
            self.assertNotIn(base64.b64encode(b'set: [changed]\n').decode(), script)

    def test_fabric_job_blocks_provision_before_ssh(self):
        import fcntl
        lock = self.web / '.locks/fabric-api.lock'
        lock.parent.mkdir()
        with lock.open('a+') as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.action('action_deploy_generated_config', {'devices': [self.devices[0]]})
        self.assertEqual(result['summary']['fail'], 1, result)
        self.assertIn('operation is running', result['results'][0]['error'])
        self.assertFalse(any('ssh' in args for args, _ in self.calls))

    def test_upgrade_worker_holds_global_lock_between_polls_and_releases_it(self):
        import fcntl
        job_id = '12345678-1234-1234-1234-123456789abc'
        complete = False
        self.api['load_upgrade_job'] = lambda _: {'complete': complete, 'devices': []}
        self.api['save_upgrade_job'] = mock.Mock()
        lock = self.web / '.locks/fabric-api.lock'
        def assert_blocked():
            with lock.open('a+') as handle:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        def update(job):
            assert_blocked()
            with self.api['canonical_device_mutation'](self.devices[0]):
                assert_blocked()
            return job
        def sleep(_):
            nonlocal complete
            assert_blocked()
            complete = True
        self.api['update_upgrade_job'] = update
        with mock.patch('time.sleep', side_effect=sleep):
            self.api['run_upgrade_worker'](job_id)
        with lock.open('a+') as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_generated_config_duplicate_equivalent_targets_are_rejected(self):
        result = self.action('action_deploy_generated_config', {'devices': [
            self.devices[0], dict(self.devices[0], ip='2001:0db8:0:0:0:0:0:10')],
            'server_ip': '192.0.2.250'})
        self.assertFalse(result['success'])
        self.assertIn('Duplicate deploy target', result['error'])
        self.assertFalse(any('ssh' in argv for argv, _ in self.calls))

    def test_upgrade_precheck_accepts_ipv6_and_remains_read_only(self):
        result = self.action('action_upgrade_precheck', self.upgrade_payload())
        self.assertTrue(result['success'], result)
        self.assertTrue(result['results'][0]['precheck_ok'], result)
        self.assertEqual(result['results'][0]['ip'], '2001:db8::10')
        self.assertFalse(any('onie-install -fa' in (kwargs.get('input') or '') for _, kwargs in self.calls))
        self.assertFalse(any('nv config save' in (kwargs.get('input') or '') for _, kwargs in self.calls))

    def test_upgrade_precheck_reports_http_failure_before_launch(self):
        self.http_ok = False
        result = self.action('action_upgrade_precheck', self.upgrade_payload())
        self.assertFalse(result['results'][0]['precheck_ok'])
        self.assertIn('Image download is not reachable', result['results'][0]['checks'][0])
        self.api['launch_upgrade_worker'].assert_not_called()

    def test_precheck_observes_identity_and_ignores_login_banner(self):
        self.remote_identity_ok = False
        denied = self.action('action_upgrade_precheck', self.upgrade_payload())['results'][0]
        self.assertFalse(denied['precheck_ok'])
        self.assertIn('MAC identity mismatch', denied['checks'][0])
        self.remote_identity_ok = True
        def banner(args, **kw):
            output = self.run_command(args, **kw)
            if 'ssh' in args and 'echo OK;' in args[-1]:
                output.stdout = 'Welcome to the lab\n' + output.stdout
            return output
        with mock.patch('subprocess.run', side_effect=banner):
            checked = self.action('action_upgrade_precheck', self.upgrade_payload())['results'][0]
        self.assertTrue(checked['precheck_ok'])
        self.assertEqual(checked['current_version'], self.remote_version)
        self.api['launch_upgrade_worker'].assert_not_called()

    def test_upgrade_keeps_tagged_and_domain_ssh_names_through_job_reload(self):
        for name in ('ops+lab', 'ops@domain'):
            (self.collector / 'devices.yaml').write_text(
                'devices:\n  2001:db8::10: {hostname: leaf-v6, username: ' + name + '}\n')
            target = self.action('action_upgrade_candidates', {})['devices'][0]
            self.assertTrue(target['reachable'], target)
            self.assertEqual(target['username'], name)
            self.checked_payload(devices=[target])
        job = self.start_job(devices=[target])
        persisted = self.api['load_upgrade_job'](job['id'])
        self.assertEqual(persisted['devices'][0]['username'], 'ops@domain')
        persisted['devices'][0]['username'] = '-option'
        with self.assertRaisesRegex(ValueError, 'invalid upgrade device identity'):
            self.api['validate_upgrade_job_state'](persisted, job['id'])

    def test_upgrade_precheck_rejects_ipv6_not_saved_in_nvue(self):
        raw = b'- set:\n    interface:\n      eth0:\n        ip:\n          vrf: mgmt\n'
        self.management_snapshot.update(startup_b64=base64.b64encode(raw).decode(),
                                        startup_sha256=hashlib.sha256(raw).hexdigest())
        result = self.action('action_upgrade_precheck', self.upgrade_payload())
        self.assertFalse(result['results'][0]['precheck_ok'])
        self.assertIn('Management IPv6 and prefix are not saved', result['results'][0]['checks'][0])
        self.assertFalse(any('nv config save' in (kw.get('input') or '') for _, kw in self.calls))

    def test_upgrade_worker_blocks_ipv6_launch_when_saved_return_route_is_missing(self):
        job = self.start_job()
        job = self.api['update_upgrade_job'](job)
        self.api['save_upgrade_job'](job)
        self.management_snapshot.update(client='2001:db8:1::250', gateway='fe80::1')
        job = self.api['update_upgrade_job'](job)
        self.assertEqual(job['devices'][0]['status'], 'failed')
        self.assertIn('return gateway/route is not saved', job['devices'][0]['error'])
        self.assertFalse(any('NFA_UPGRADE_DISPATCHING' in (kw.get('input') or '')
                             for _, kw in self.calls))

    def test_upgrade_launch_checks_both_resources_before_config_save_or_dispatch(self):
        job = self.start_job()
        job = self.api['update_upgrade_job'](job)
        self.api['save_upgrade_job'](job)
        self.http_ok = False
        job = self.api['update_upgrade_job'](self.api['load_upgrade_job'](job['id']))
        self.assertEqual(job['devices'][0]['status'], 'failed')
        script = next(kwargs['input'] for argv, kwargs in self.calls
                      if 'ssh' in argv and 'nv config save' in (kwargs.get('input') or ''))
        self.assertIn('http://[2001:db8::250]/' + self.image_name, script)
        self.assertIn('http://[2001:db8::250]/' + job['ztp_artifact'], script)
        self.assertLess(script.index('curl --globoff'), script.index('sudo nv config save'))
        self.assertFalse(any('NFA_UPGRADE_DISPATCHING' in (kwargs.get('input') or '')
                             for _, kwargs in self.calls))

    def test_upgrade_pins_ipv6_override_without_changing_saved_script(self):
        job = self.start_job(server_ip='[2001:0db8:0:0:0:0:0:250]:8080')
        self.assertEqual(job['server_ip'], '[2001:db8::250]:8080')
        self.assertEqual(self.script.read_text(), self.original_script)
        pinned = Path(self.api['upgrade_ztp_artifact_path'](job)).read_text()
        self.assertEqual(self.api['ztp_script_static_setting'](pinned, 'IMAGE_SERVER_HOSTNAME'),
                         '[2001:db8::250]:8080')
        self.api['validate_upgrade_preserve_hook_content'](pinned)
        self.assertNotIn('apply_generated_config', pinned)
        self.api['verify_upgrade_job_ztp'](job)
        self.assertEqual(self.api['load_upgrade_job'](job['id'])['devices'][0]['ip'], '2001:db8::10')
        self.assertTrue(job['ready'])
        self.assertTrue(job['aliases_published'])
        self.api['launch_upgrade_worker'].assert_called_once_with(job['id'])
        self.assertFalse(any('ssh' in argv for argv, _ in self.calls))

    def with_ping(self, command):
        """The script as the releases up to 0.1.88 saved it, with a ping of the image server."""
        text = self.original_script
        for before, line in (('function set_password(){', 'function ping_until_reachable(){\n    %s "$1" -c2 --no-vrf-switch >/dev/null\n}\n\n' % command),
                             ('    WORK_DIR=$(mktemp', '    IMAGE_SERVER_PING_TARGET=${IMAGE_SERVER_HOSTNAME%%:*}\n'),
                             ('        if [ -n "$CONFIG_FILE" ] && ! grep', '        ping_until_reachable "$IMAGE_SERVER_PING_TARGET" || return 1\n')):
            self.assertEqual(text.count(before), 1, before)
            text = text.replace(before, line + before)
        return text

    def test_legacy_saved_template_provides_settings_for_separate_upgrade_hook(self):
        legacy = self.with_ping('ping')
        self.script.write_text(legacy)
        job = self.start_job(server_ip='[2001:db8::250]:8080')
        self.assertEqual(self.script.read_text(), legacy)
        pinned = Path(self.api['upgrade_ztp_artifact_path'](job)).read_text()
        self.api['validate_upgrade_preserve_hook_content'](pinned)
        self.assertNotIn('IMAGE_SERVER_PING_TARGET', pinned)
        self.assertNotIn('resolve_hostname', pinned)
        self.assertNotIn('nv config replace', pinned)

    def test_custom_provisioning_ping_is_not_used_by_upgrade_hook(self):
        custom = self.with_ping('custom_ping')
        self.script.write_text(custom)
        job = self.start_job()
        self.assertEqual(self.script.read_text(), custom)
        pinned = Path(self.api['upgrade_ztp_artifact_path'](job)).read_text()
        self.api['validate_upgrade_preserve_hook_content'](pinned)
        self.assertNotIn('custom_ping', pinned)

    def legacy_hook(self, job):
        """Model an already-persisted pre-fix job, including its real hash."""
        path = Path(self.api['upgrade_ztp_artifact_path'](job))
        path.write_text(self.original_script)
        job['ztp_size'] = path.stat().st_size
        job['ztp_sha256'] = self.api['sha256_file'](str(path))
        self.api['save_upgrade_job'](job)
        return path

    def test_old_queued_hook_is_blocked_without_contacting_the_device(self):
        job = self.start_job()
        path = self.legacy_hook(job)
        job = self.api['update_upgrade_job'](job)
        self.api['save_upgrade_job'](job)
        self.calls.clear()
        job = self.api['update_upgrade_job'](job)
        self.assertEqual(job['devices'][0]['status'], 'failed')
        self.assertIn('older provisioning hook', job['devices'][0]['error'])
        self.assertFalse(any('ssh' in argv for argv, _ in self.calls))
        self.assertEqual(path.read_text(), self.original_script)

    def test_old_attempted_hook_is_monitored_without_automatic_relaunch(self):
        job = self.start_job()
        job = self.api['update_upgrade_job'](job)
        device = job['devices'][0]
        device.update(remote_prepared_at=int(time.time()), launch_attempted_at=int(time.time()),
                      started_at=int(time.time()))
        self.remote_operation = device['operation_id']
        path = self.legacy_hook(job)
        self.calls.clear()
        job = self.api['update_upgrade_job'](job)
        self.assertFalse(job['complete'])
        self.assertTrue(job['devices'][0]['launch_uncertain'])
        self.assertFalse(any('NFA_UPGRADE_DISPATCHING' in (kw.get('input') or '')
                             for _, kw in self.calls))
        self.assertEqual(path.read_text(), self.original_script)

    def test_old_dispatched_hook_can_complete_after_target_version_returns(self):
        job = self.start_job()
        job = self.api['update_upgrade_job'](job)
        device = job['devices'][0]
        device.update(status='waiting_reboot', remote_prepared_at=int(time.time()),
                      launch_attempted_at=int(time.time()), started_at=int(time.time()))
        path = self.legacy_hook(job)
        self.remote_version = job['target_version']
        self.calls.clear()
        job = self.api['update_upgrade_job'](job)
        self.assertTrue(job['complete'])
        self.assertEqual(job['devices'][0]['status'], 'done')
        self.assertFalse(any('NFA_UPGRADE_DISPATCHING' in (kw.get('input') or '')
                             for _, kw in self.calls))
        self.assertEqual(path.read_text(), self.original_script)

    def test_upgrade_ipv4_job_and_same_server_preserve_existing_behavior(self):
        job = self.start_job(devices=[self.devices[1]], server_ip='192.0.2.250')
        self.assertEqual(job['server_ip'], '192.0.2.250')
        self.assertEqual(job['devices'][0]['ip'], '192.0.2.10')
        self.api['validate_upgrade_job_state'](job, job['id'])

    def test_upgrade_rejects_duplicate_equivalent_addresses_before_job_creation(self):
        result = self.action('action_upgrade_start', self.upgrade_payload(devices=[
            self.devices[0], dict(self.devices[0], ip='2001:0db8:0:0:0:0:0:10')]))
        self.assertFalse(result['success'])
        self.assertIn('Duplicate upgrade device IP', result['error'])
        self.api['launch_upgrade_worker'].assert_not_called()

    def test_upgrade_rejects_invalid_image_server_before_any_remote_operation(self):
        for server in ('fe80::1%eth0', '[fe80::1%eth0]:8080', '::', '[2001:db8::1]:70000'):
            with self.subTest(server=server):
                result = self.action('action_upgrade_start', self.upgrade_payload(server_ip=server))
                self.assertFalse(result['success'])
                self.assertIn('Invalid image server', result['error'])
        self.api['launch_upgrade_worker'].assert_not_called()
        self.assertFalse(any('ssh' in argv for argv, _ in self.calls))

    def test_upgrade_resume_reloads_ipv6_job_and_retains_pinned_artifacts(self):
        job = self.start_job()
        self.api['launch_upgrade_worker'].reset_mock()
        job['worker_heartbeat'] -= 60
        job['worker_started_at'] -= 60
        self.api['save_upgrade_job'](job)
        self.api['resume_upgrade_workers']()
        self.api['launch_upgrade_worker'].assert_called_once_with(job['id'])
        restored = self.api['list_upgrade_jobs'](unfinished_only=True, strict=True)
        self.assertEqual(len(restored), 1)
        self.assertEqual(restored[0]['devices'][0]['ip'], '2001:db8::10')
        self.api['verify_upgrade_job_ztp'](restored[0])

    def test_incomplete_automatic_base_after_upgrade_cannot_finish_or_disable_ztp(self):
        payload = self.checked_payload(base_config_after=True)
        self.assertFalse(payload['devices'][0]['precheck_revision'])
        self.assertIn('Missing Base Config', self.action('action_upgrade_start', payload)['error'])
        self.api['launch_upgrade_worker'].assert_not_called()
        for name in self.api['FILE_DEPLOY_MAP']:
            (self.base / name).write_bytes((ROOT / 'nfa/sw-base' / name).read_bytes())
        job = self.start_job(base_config_after=True)
        for i in range(3):
            if i == 2:
                (self.base / 'nvc').write_text('changed')
                self.remote_version = '5.16.0'
            job = self.api['update_upgrade_job'](job)
            self.api['save_upgrade_job'](job)
        self.assertEqual(job['devices'][0]['status'], 'failed')
        self.assertIn('base config failed', job['devices'][0]['error'])
        self.assertFalse(any('scp' in args for args, _ in self.calls))

    def test_at_target_before_dispatch_is_not_reinstalled(self):
        job = self.start_job()
        job = self.api['update_upgrade_job'](job)
        self.api['save_upgrade_job'](job)
        self.remote_version = job['target_version']
        job = self.api['update_upgrade_job'](job)
        self.assertIn('skipped', job['devices'][0]['message'])
        self.assertFalse(any('NFA_UPGRADE_DISPATCHING' in (kw.get('input') or '')
                             for _, kw in self.calls))

    def test_reboot_on_different_hardware_stops_the_batch(self):
        job = self.start_job(devices=self.devices[:2])
        for _ in range(2):
            job = self.api['update_upgrade_job'](job)
            self.api['save_upgrade_job'](job)
        self.remote_version = job['target_version']
        self.remote_identity_ok = False
        job = self.api['update_upgrade_job'](job)
        self.assertEqual([d['status'] for d in job['devices']], ['failed', 'blocked'])
        self.assertTrue(self.api['upgrade_job_holds_provision_resources'](job))

    def _claim(self):
        job = self.api['update_upgrade_job'](self.start_job())
        self.api['save_upgrade_job'](job)
        return job

    def test_expired_recovered_upgrade_does_not_dispatch(self):
        job = self._claim()
        with mock.patch.dict(self.api, start_upgrade_for_device=mock.Mock(side_effect=SystemExit)):
            with self.assertRaises(SystemExit):
                self.api['update_upgrade_job'](job)
        job = self.api['load_upgrade_job'](job['id'])
        self.assertTrue(job['devices'][0]['launch_attempted_at'])
        with mock.patch('time.time', return_value=job['devices'][0]['claimed_at'] + 86400):
            job = self.api['update_upgrade_job'](job)
        self.assertEqual(job['devices'][0]['status'], 'failed')
        self.assertIn('timeout', job['devices'][0]['error'])
        self.assertTrue(job['devices'][0]['launch_uncertain'])
        self.assertFalse(any('NFA_UPGRADE_DISPATCHING' in (kw.get('input') or '')
                             for _, kw in self.calls))

    def test_empty_ssh_reply_after_dispatch_keeps_ownership(self):
        job = self._claim()
        def drop(argv, **kwargs):
            if 'NFA_UPGRADE_DISPATCHING' in (kwargs.get('input') or ''):
                return subprocess.CompletedProcess(argv, 255, '', 'connection lost')
            return self.run_command(argv, **kwargs)
        with mock.patch('subprocess.run', side_effect=drop):
            job = self.api['update_upgrade_job'](job)
        self.assertTrue(job['devices'][0]['launch_uncertain'])
        self.assertFalse(job['complete'])
        self.assertTrue(self.api['upgrade_job_holds_provision_resources'](job))

    def test_disconnected_worker_reserves_target_until_timeout_grace_ends(self):
        job = self.api['update_upgrade_job'](self._claim())
        self.assertEqual(job['devices'][0]['status'], 'waiting_reboot')
        for timed_out in (False, True):
            if timed_out:
                job['devices'][0]['started_at'] -= 3601
                job = self.api['update_upgrade_job'](job)
                self.assertTrue(job['complete'])
            self.api['save_upgrade_job'](job)
            self.calls.clear()
            for result in (
                self.api['deploy_to_device'](self.devices[0], ['tmux.conf'], False),
                self.api['deploy_config_to_device'](self.devices[0], '', b'set: []\n'),
            ):
                self.assertIn('Upgrade still reserves', result['error'])
            self.assertFalse(any('scp' in cmd or 'ssh' in cmd for cmd, _ in self.calls))
            with self.api['canonical_device_mutation'](self.devices[1]):
                pass
        job['completed_at'] -= self.api['ZTP_ARTIFACT_GRACE_SECONDS'] + 1
        self.api['save_upgrade_job'](job)
        with self.api['canonical_device_mutation'](self.devices[0]):
            pass

    def timed_out_job(self, **overrides):
        """One launched upgrade whose switch never came back."""
        job = self.start_job(**overrides)
        for _ in range(2):
            job = self.api['update_upgrade_job'](job)
            self.api['save_upgrade_job'](job)
        self.assertEqual(job['devices'][0]['status'], 'waiting_reboot')
        job['devices'][0]['started_at'] -= 3601
        job = self.api['update_upgrade_job'](job)
        self.api['save_upgrade_job'](job)
        self.assertEqual(job['devices'][0]['error'], 'Upgrade timeout')
        return job

    def upgrade_of(self, index):
        return self.checked_payload(devices=[self.devices[index]],
                                    server_ip=('2001:db8::250', '192.0.2.250')[index])

    def test_a_timeout_reserves_only_its_own_switch(self):
        old = self.timed_out_job()
        listed = self.action('action_upgrade_active', {})
        self.assertIsNone(listed['job'])
        self.assertEqual(listed['reserved'], [{
            'job_id': old['id'], 'hostname': 'leaf-v6', 'ip': '2001:db8::10', 'target_version': '5.16.0',
            'error': 'Upgrade timeout', 'until': old['completed_at'] + 86400}])
        self.assertEqual(self.action('action_upgrade_status', {'job_id': old['id']})['reserved'],
                         listed['reserved'])

        refused = self.action('action_upgrade_start', self.upgrade_of(0))
        self.assertEqual(refused['error_code'], 'upgrade_reserved')
        self.assertIn('leaf-v6: the last upgrade ended without a confirmed result', refused['error'])
        self.assertEqual(refused['reserved'], listed['reserved'])

        other = self.action('action_upgrade_start', self.upgrade_of(1))
        self.assertTrue(other['success'], other)
        self.assertEqual(self.action('action_upgrade_active', {})['job']['id'], other['job']['id'])
        self.assertTrue(self.action('action_upgrade_cancel', {'job_id': other['job']['id']})['success'])

        released = self.action('action_upgrade_release', {'job_id': old['id'], 'ip': '2001:db8::10'})
        self.assertEqual((released['success'], released['reserved']), (True, []))
        with self.api['canonical_device_mutation'](self.devices[0]):
            pass
        self.assertTrue(self.action('action_upgrade_start', self.upgrade_of(0))['success'])

    def test_a_release_applies_only_to_a_reserved_switch(self):
        running = self._claim()
        request = {'job_id': running['id'], 'ip': '2001:db8::10'}
        self.assertTrue(self.action('action_upgrade_release', request)['success'])
        self.assertNotIn('released_at', self.api['load_upgrade_job'](running['id'])['devices'][0])
        self.assertEqual(self.action('action_upgrade_start', self.upgrade_of(1))['error_code'],
                         'upgrade_active')
        running['devices'][0].update(status='failed', error='Upgrade timeout',
                                     launch_attempted_at=int(time.time()))
        self.api['finalize_upgrade_job'](running)
        self.api['save_upgrade_job'](running)
        for wrong in ({'ip': '192.0.2.10'}, {'ip': ''}):
            reply = self.action('action_upgrade_release', dict(request, **wrong))
            self.assertEqual([row['hostname'] for row in reply['reserved']], ['leaf-v6'])
        for bad in ({}, {'job_id': running['id']}, {'ip': '192.0.2.10'}, []):
            self.assertFalse(self.action('action_upgrade_release', bad)['success'])
        for _ in range(2):  # A repeated click finds nothing left to release.
            self.assertEqual(self.action('action_upgrade_release', request)['reserved'], [])

    def test_a_reservation_locks_only_the_sources_of_its_switch(self):
        self.devices[0]['serial'] = 'SN-V6'
        self.inventory.write_text(json.dumps({'bindings': self.devices}))
        job = self.timed_out_job()
        other_image = 'cumulus-linux-5.16.1-mlx-amd64.bin'
        (self.uploads / other_image).write_bytes(b'another image\n')

        def save(*rows):
            revision = self.action('action_get_serial_mapping', {})['revision']
            return self.action('action_save_serial_mapping', {
                'revision': revision, 'mappings': [dict(serial=s, hostname=h) for s, h in rows]})
        self.assertTrue(save(('SN-V4', 'leaf-v4'))['success'])
        for rows in ([('SN-V6', 'leaf-v6')], [('SN-V4', 'leaf-v4'), ('SN-NEW', 'leaf-v6')]):
            self.assertEqual(save(*rows)['error_code'], 'upgrade_reserved')

        def upload(name):
            return self.action('action_upload_generated_config', {'filename': name, 'content': 'set: [1]\n'})
        self.assertTrue(upload('leaf-v4.yaml')['success'])
        self.assertEqual(upload('leaf-v6.yaml')['error_code'], 'upgrade_reserved')

        folder = self.root / 'files/generated_config_folder'
        folder.mkdir(parents=True)
        for name in ('leaf-v4', 'leaf-v6', 'leaf-link'):
            (folder / f'{name}.yaml').write_text('set: []\n')
        with mock.patch.dict(os.environ, ANSIBLE_DIR=str(self.root)):
            same = self.action('action_sync_generated_configs', {})
            self.assertEqual((same['success'], same['copied']), (True, 2), same)
            (folder / 'leaf-v6.yaml').write_text('set: [2]\n')
            changed = self.action('action_sync_generated_configs', {})
        self.assertEqual((changed['success'], changed['copied'], len(changed['errors'])), (False, 2, 1))
        self.assertIn('leaf-v6', changed['errors'][0])
        self.assertEqual((self.generated / 'leaf-v6.yaml').read_text(), 'set: []\n')

        self.assertTrue(self.action('action_delete_os_image', {'name': other_image})['success'])
        kept = self.action('action_delete_os_image', {'name': self.image_name})
        self.assertIn('leaf-v6: the last upgrade ended', kept['error'])
        self.action('action_upgrade_release', {'job_id': job['id'], 'ip': '2001:db8::10'})
        self.assertTrue(save(('SN-V4', 'leaf-v4'), ('SN-V6', 'leaf-v6'))['success'])
        self.assertTrue(upload('leaf-v6.yaml')['success'])
        self.assertTrue(self.action('action_delete_os_image', {'name': self.image_name})['success'])

    def test_a_verified_version_is_not_reserved_for_a_later_timeout(self):
        for name in self.api['FILE_DEPLOY_MAP']:
            (self.base / name).write_bytes((ROOT / 'nfa/sw-base' / name).read_bytes())
        job = self.start_job(base_config_after=True)
        failure = {'success': False, 'error': 'ssh: connect timeout'}
        with mock.patch.dict(self.api, deploy_to_device=mock.Mock(return_value=failure)):
            for i in range(3):
                self.remote_version = '5.16.0' if i == 2 else '5.15.0'
                job = self.api['update_upgrade_job'](job)
                self.api['save_upgrade_job'](job)
        self.assertIn('timeout', job['devices'][0]['error'])
        self.assertTrue(job['complete'])
        self.assertEqual(self.action('action_upgrade_active', {})['reserved'], [])
        with self.api['canonical_device_mutation'](self.devices[0]):
            pass

    def test_identity_learned_during_an_upgrade_does_not_stop_it(self):
        def result(**inventory):
            self.remote_version = '5.15.0'
            self.inventory.write_text(json.dumps({'bindings': self.devices}))
            job = self.start_job()
            for _ in range(2):
                job = self.api['update_upgrade_job'](job)
                self.api['save_upgrade_job'](job)
            self.inventory.write_text(json.dumps({'bindings': [dict(self.devices[0], **inventory)]}))
            self.remote_version = '5.16.0'
            job = self.api['update_upgrade_job'](job)
            self.api['save_upgrade_job'](job)
            self.assertTrue(job['complete'])
            self.action('action_upgrade_release', {'job_id': job['id'], 'ip': '2001:db8::10'})
            return job['devices'][0]
        self.assertEqual(result(serial='SN-LEARNED')['status'], 'done')
        for changed in ({'mac': 'aa:bb:cc:dd:ee:99'}, {'mac': '', 'serial': 'SN-LEARNED'}):
            device = result(**changed)
            self.assertEqual(device['status'], 'failed')
            self.assertIn('MAC changed', device['error'])

    def test_probing_a_silent_switch_leaves_the_inventory_free(self):
        job = self.api['update_upgrade_job'](self._claim())
        def probe(device, *, replaced=False):
            with open(self.api['INVENTORY_LOCK_FILE'], 'a+') as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                if replaced:
                    self.inventory.write_text(json.dumps({'bindings': [
                        dict(self.devices[0], mac='aa:bb:cc:dd:ee:99')]}))
            return {'reachable': replaced, 'current_version': '5.16.0' if replaced else ''}
        with mock.patch.dict(self.api, get_device_version=probe):
            job = self.api['update_upgrade_job'](job)
        self.assertEqual(job['devices'][0]['status'], 'waiting_reboot')
        # The answer of a switch that was reassigned meanwhile does not count.
        with mock.patch.dict(self.api, get_device_version=lambda device: probe(device, replaced=True)):
            job = self.api['update_upgrade_job'](job)
        self.assertEqual(job['devices'][0]['status'], 'failed')
        self.assertIn('MAC changed', job['devices'][0]['error'])

    def test_confirmed_retry_drops_uncertain_flag(self):
        job = self._claim()
        launch = mock.Mock(side_effect=[(False, 'lost', True), (True, 'NFA_UPGRADE_ALREADY_STARTED', False)])
        with mock.patch.dict(self.api, start_upgrade_for_device=launch):
            for _ in range(5):
                job = self.api['update_upgrade_job'](job)
                self.api['save_upgrade_job'](job)
        self.assertEqual(launch.call_count, 2)
        self.assertEqual(job['devices'][0]['status'], 'waiting_reboot')
        self.assertFalse(job['devices'][0].get('launch_uncertain'))

    def test_scan_approval_matches_the_reviewed_settings_and_effective_range(self):
        settings = self.root / 'nfa.conf'
        launch = mock.Mock()
        self.api.update(NFA_CONF_FILE=str(settings), launch_discovery_worker=launch)
        settings.write_text('DISCOVERY_RANGE=192.0.2.11\nAUTO_BASE_CONFIG=false\n')
        def view():
            values, revision = self.api['read_nfa_conf_values'](with_revision=True)
            return dict(apply_post_provision=True, settings_revision=revision,
                        discovery_range=values.get('DISCOVERY_RANGE') or '192.0.2.11')
        old = view()
        settings.write_text('DISCOVERY_RANGE=192.0.2.77\nAUTO_BASE_CONFIG=true\n')
        for approval in (old, {}, dict(old, discovery_range='192.0.2.77'),
                         dict(view(), discovery_range='192.0.2.11')):
            reply = self.action('action_discovery_start', approval)
            self.assertEqual(reply['error_code'], 'revision_conflict')
        settings.write_text('AUTO_BASE_CONFIG=true\n')
        self.api.update(DISCOVERY_RANGE='', default_discovery_range=lambda: '192.0.2.77')
        self.assertEqual(self.action('action_discovery_start', view())['error_code'], 'revision_conflict')
        launch.assert_not_called()
        current = dict(view(), discovery_range='192.0.2.77')
        self.assertFalse(self.action('action_discovery_start', current)['reused'])
        self.assertTrue(self.action('action_discovery_start', current)['reused'])
        self.assertEqual(self.action('action_discovery_start', old)['error_code'], 'revision_conflict')
        # One that may change other switches is another scan
        self.assertEqual(self.action('action_discovery_start', dict(current, approved=['leaf-01']))['error_code'], 'discovery_busy')
        settings.write_text('AUTO_BASE_CONFIG=false\n')
        new = dict(view(), discovery_range='192.0.2.77')
        self.assertEqual(self.action('action_discovery_start', new)['error_code'], 'discovery_busy')
        launch.assert_called_once()

    def test_a_scan_knows_which_switches_somebody_agreed_to(self):
        settings = self.root / 'nfa.conf'
        settings.write_text('DISCOVERY_RANGE=192.0.2.11\n')
        self.api.update(NFA_CONF_FILE=str(settings), launch_discovery_worker=mock.Mock())
        _values, revision = self.api['read_nfa_conf_values'](with_revision=True)
        start = dict(apply_post_provision=True, settings_revision=revision, discovery_range='192.0.2.11')
        for wrong in ('leaf-01', [1], ['x' * 300], ['leaf-01'] * 1501, {'leaf-01': True}):
            self.assertIn('approved must be', self.action('action_discovery_start', dict(start, approved=wrong))['error'])
        for approved in ([], ['leaf-01']):
            scan = self.api['run_subnet_scan'] = mock.Mock(return_value={'entries': []})
            job = self.action('action_discovery_start', dict(start, approved=approved))['job']
            self.api['run_discovery_worker'](job['id'])
            self.assertEqual(scan.call_args.kwargs['approved'], approved)
        # A page that was open over an update knows nothing of it: it changed every switch without a question
        scan = self.api['run_subnet_scan'] = mock.Mock(return_value={'entries': []})
        self.api['run_discovery_worker'](self.action('action_discovery_start', start)['job']['id'])
        self.assertEqual(scan.call_args.kwargs['approved'], [])
        # Nor does the way in from before there were jobs, which no page uses
        scan.reset_mock()
        self.action('action_subnet_scan', {})
        self.assertEqual(scan.call_args.kwargs['approved'], [])

    def test_manual_scan_recovery_and_policy_change_do_not_grant_writes(self):
        settings = self.root / 'nfa.conf'
        self.api.update(NFA_CONF_FILE=str(settings), launch_discovery_worker=mock.Mock())
        for mode in ('queue-change', 'queue-expired', 'status', 'schedule'):
            settings.write_text('DISCOVERY_RANGE=192.0.2.9\nAUTO_BASE_CONFIG=false\n')
            job, _ = self.api['start_discovery_job']()
            self.assertEqual(job['discovery_range'], '192.0.2.9')
            if mode != 'queue-expired':
                settings.write_text('DISCOVERY_RANGE=192.0.2.10\nAUTO_BASE_CONFIG=true\n')
            if mode != 'queue-change':
                old = int(time.time()) - 86400
                job.update(created_at=old, worker_started_at=old, worker_heartbeat=old)
                self.api['save_discovery_job'](job)
            self.api['launch_discovery_worker'].reset_mock()
            if mode == 'status':
                self.action('action_discovery_status', {'job_id': job['id']})
            elif mode == 'schedule':
                self.api['run_discovery_schedule']()
            else:
                self.api['run_discovery_worker'](job['id'])
            self.api['launch_discovery_worker'].assert_not_called()
            self.assertEqual(self.api['load_discovery_job'](job['id'])['status'], 'failed')
            self.assertFalse(any('scp' in cmd or 'ssh' in cmd or 'ping' in cmd
                                 for cmd, _ in self.calls))

    @unittest.skipIf(os.geteuid() == 0, "root may write everywhere")
    def test_a_scan_of_a_page_does_not_stop_the_scheduler_of_a_container(self):
        # The pages of the container run as root, the scheduler as www-data. The
        # lock of the page's worker was root's alone: once that job was old, the
        # scheduler ended every minute with "Permission denied" while it cleared.
        self.api.update(launch_discovery_worker=mock.Mock(), run_subnet_scan=mock.Mock(return_value={'entries': []}))
        jobs = self.root / 'discovery-jobs'
        umask = os.umask(0o022)
        self.addCleanup(os.umask, umask)
        ids = []
        for _ in range(2):
            job, _ = self.api['start_discovery_job']('manual', False)
            self.api['run_discovery_worker'](job['id'])
            ids.append(job['id'])
        for job_id in ids:
            job = self.api['load_discovery_job'](job_id)
            self.assertEqual(job['status'], 'success')
            job.update(completed_at=int(time.time()) - 30 * 86400)
            self.api['save_discovery_job'](job)
        locks = [jobs / f'{job_id}.json.worker.lock' for job_id in ids]
        for lock in locks:
            self.assertTrue(lock.stat().st_mode & 0o020, oct(lock.stat().st_mode))
        # One that an earlier version left behind
        locks[0].chmod(0o444)
        self.assertEqual(self.api['prune_discovery_jobs'](), 1)
        self.assertEqual([(jobs / f'{job_id}.json').exists() for job_id in ids], [True, False])
        locks[0].chmod(0o664)
        self.assertEqual(self.api['prune_discovery_jobs'](), 1)

    def test_schedule_conflict_and_worker_retries_are_visible_and_bounded(self):
        self.api['launch_discovery_worker'] = mock.Mock(return_value=1)
        scan, _ = self.api['start_discovery_job']('schedule', False)
        reply = self.action('action_discovery_start', {'apply_post_provision': True})
        self.assertEqual(reply['error_code'], 'discovery_busy')
        same = self.action('action_discovery_start', {'apply_post_provision': False})
        self.assertTrue(same['reused'])
        upgrade = self.start_job()
        for kind, job in (('discovery', scan), ('upgrade', upgrade)):
            job['worker_started_at'] = job['worker_heartbeat'] = int(time.time()) - 1000
            self.api['save_' + kind + '_job'](job)
            launcher = mock.Mock(side_effect=OSError('unavailable'))
            self.api['launch_' + kind + '_worker'] = launcher
            for attempt in range(4):
                with mock.patch('time.time', return_value=job['created_at'] + 200 * attempt):
                    for _ in range(6):
                        status = self.action('action_' + kind + '_status', {'job_id': job['id']})['job']
                        self.assertIn('unavailable', status['worker_error'])
                self.assertEqual(launcher.call_count, min(3, attempt + 1))
            self.assertTrue(status['complete'])

    def test_stalled_approval_expires_without_remote_work_or_worker_relaunch(self):
        launcher = mock.Mock(return_value=1)
        self.api['launch_deploy_worker'] = launcher
        for kind in ('config', 'base'):
            reply = self.action('action_' + kind + '_deploy_start', {
                'devices': [self.devices[1]], 'files': ['tmux.conf']})
            ident = reply['job']['id']
            job = self.api['load_deploy_job'](ident)
            job['created_at'] = job['worker_started_at'] = job['worker_heartbeat'] = int(time.time()) - 86400
            self.api['save_deploy_job'](job)
            launcher.reset_mock()
            active = self.action('action_' + kind + '_deploy_active', {})
            self.assertEqual(active['expired'][0]['id'], ident)
            self.assertIsNone(active['job'])
            final = self.action('action_' + kind + '_deploy_status', {'job_id': ident})['job']
            self.assertEqual(final['status'], 'failed')
            launcher.assert_not_called()
        self.assertFalse(any('scp' in args or 'ssh' in args for args, _ in self.calls))

    def test_reserved_legacy_image_remains_deletable_without_publication(self):
        for name in ('.hidden.bin', 'onie-installer-x86_64.bin'):
            (self.uploads / name).write_bytes(b'old')
            listed = self.action('action_list_os_images', {})['images']
            self.assertTrue(next(x for x in listed if x['name'] == name)['cleanup_only'])
            self.assertFalse((self.web / name).exists())
            self.assertTrue(self.action('action_delete_os_image', {'name': name})['success'])
            self.assertFalse((self.uploads / name).exists())

    def test_interrupted_launch_holds_resources_when_image_cannot_be_read(self):
        job = self._claim()
        with mock.patch.dict(self.api, start_upgrade_for_device=mock.Mock(side_effect=SystemExit)):
            with self.assertRaises(SystemExit):
                self.api['update_upgrade_job'](job)
        job = self.api['load_upgrade_job'](job['id'])
        self.assertTrue(job['devices'][0]['launch_attempted_at'])
        with mock.patch.dict(self.api, sha256_file=mock.Mock(side_effect=OSError('read failed'))):
            job = self.api['update_upgrade_job'](job)
        self.assertTrue(self.api['upgrade_job_holds_provision_resources'](job))
        self.assertFalse(job['complete'])
        self.assertTrue(job['devices'][0].get('last_check'))

    def test_late_cancel_does_not_restore_aliases_over_new_job(self):
        with mock.patch.dict(self.api, ensure_onie_symlinks=mock.Mock(return_value=[])):
            self.assertFalse(self.action('action_upgrade_start', self.checked_payload())['success'])
        old, = self.api['list_upgrade_jobs']()
        self.assertTrue(old['complete'])
        self.start_job()
        reply = self.action('action_upgrade_cancel', {'job_id': old['id']})
        self.assertTrue(reply['success'])
        for alias in self.api['ONIE_ALIAS_NAMES']:
            self.assertTrue((self.web / alias).samefile(self.uploads / self.image_name))

    def test_worker_preserves_regular_file_in_alias_slot(self):
        job = self._claim()
        alias = self.web / 'onie-installer'
        alias.unlink()
        alias.write_text('standalone')
        job = self.api['update_upgrade_job'](job)
        self.assertEqual(job['devices'][0]['status'], 'failed')
        self.assertEqual(alias.read_text(), 'standalone')
        self.assertFalse(any('NFA_UPGRADE_DISPATCHING' in (kw.get('input') or '')
                             for _, kw in self.calls))

    def test_empty_or_failed_publish_keeps_last_image(self):
        image = self.uploads / self.image_name
        old = image.read_bytes()
        stage = self.uploads / '.stage'
        stage.write_bytes(b'')
        publish = self.api['publish_uploaded_image']
        with self.assertRaises(ValueError):
            publish(str(stage), str(image), self.image_name, 0)
        self.assertEqual(image.read_bytes(), old)
        self.api['ensure_provision_root_link'](self.image_name)
        stage.write_bytes(b'new')
        replace = os.replace
        def faulty(source, target):
            if '.rollback-' in str(source):
                raise OSError('rollback rename unavailable')
            replace(source, target)
        with mock.patch.dict(self.api, publish_provision_root_link=lambda _: False), \
                mock.patch('os.replace', side_effect=faulty), self.assertRaises(RuntimeError):
            publish(str(stage), str(image), self.image_name, 3)
        self.assertEqual((self.web / self.image_name).read_bytes(), old)

    def test_upgrade_worker_claim_launch_and_completion_over_ipv6(self):
        for name in self.api['FILE_DEPLOY_MAP']:
            (self.base / name).write_bytes((ROOT / 'nfa/sw-base' / name).read_bytes())
        job = self.start_job(base_config_after=True)
        job = self.api['update_upgrade_job'](job)
        self.assertEqual(job['devices'][0]['status'], 'starting')
        self.api['save_upgrade_job'](job)
        job = self.api['update_upgrade_job'](self.api['load_upgrade_job'](job['id']))
        self.assertEqual(job['devices'][0]['status'], 'waiting_reboot')
        self.api['save_upgrade_job'](job)
        launches = [(argv, kw) for argv, kw in self.calls if 'NFA_UPGRADE_DISPATCHING' in (kw.get('input') or '')]
        self.assertEqual(len(launches), 1)
        argv, kwargs = launches[0]
        self.assertIn('cumulus@2001:db8::10', argv)
        self.assertIn(shlex.quote('http://[2001:db8::250]/' + self.image_name), argv)
        self.assertIn(shlex.quote('http://[2001:db8::250]/' + job['ztp_artifact']), argv)
        self.assertLess(kwargs['input'].index('EXPECTED_MAC='), kwargs['input'].index('NFA_MGMT_GUARD_OK'))
        preparation = next(kw['input'] for argv, kw in self.calls
                           if 'ssh' in argv and 'nv config save' in (kw.get('input') or ''))
        self.assertLess(preparation.index('EXPECTED_MAC='), preparation.index('sudo nv config save'))
        # The new system has a new host key, which the Console would refuse.
        forgotten = ['sudo', '-u', 'nfa', 'ssh-keygen', '-R', self.devices[0]['ip']]
        self.assertNotIn(forgotten, [argv for argv, _ in self.calls])
        self.remote_version = '5.16.0'
        job = self.api['update_upgrade_job'](self.api['load_upgrade_job'](job['id']))
        self.api['save_upgrade_job'](job)
        self.assertTrue(job['complete'])
        self.assertEqual(job['devices'][0]['status'], 'done')
        self.assertTrue(any('scp' in argv for argv, _ in self.calls))
        self.assertEqual([argv for argv, _ in self.calls].count(forgotten), 1)

    def test_upgrade_worker_does_not_launch_after_inventory_address_changes(self):
        job = self.start_job()
        job = self.api['update_upgrade_job'](job)
        self.api['save_upgrade_job'](job)
        self.inventory.write_text(json.dumps({'bindings': [dict(self.devices[0], ip='2001:db8::99')]}))
        self.calls.clear()
        job = self.api['update_upgrade_job'](self.api['load_upgrade_job'](job['id']))
        self.assertEqual(job['devices'][0]['status'], 'starting')
        self.assertIn('no longer matches', job['devices'][0]['message'])
        self.assertFalse(any('ssh' in argv for argv, _ in self.calls))

    def test_failed_onie_rollback_can_be_retried_after_reopening(self):
        self.api['launch_upgrade_worker'].side_effect = RuntimeError('worker unavailable')
        with mock.patch.dict(self.api, restore_onie_aliases=mock.Mock(return_value=False)):
            start = self.action('action_upgrade_start', self.checked_payload())
        self.assertEqual(start['error_code'], 'upgrade_rollback_required')
        job = self.action('action_upgrade_active', {})['job']
        self.assertEqual(job['id'], start['job']['id'])
        self.assertTrue(job['complete'] and job['alias_rollback_failed'])
        retry = self.action('action_upgrade_cancel', {'job_id': job['id']})
        self.assertTrue(retry['success'])
        self.assertFalse(self.api['upgrade_job_holds_provision_resources'](retry['job']))
        self.assertIsNone(self.action('action_upgrade_active', {})['job'])

    def test_failed_worker_launch_rolls_back_aliases_and_persists_blocked_job(self):
        self.api['launch_upgrade_worker'].side_effect = RuntimeError('worker unavailable')
        result = self.action('action_upgrade_start', self.checked_payload())
        self.assertFalse(result['success'])
        self.assertIn('no device upgrade was started', result['error'])
        jobs = self.api['list_upgrade_jobs'](strict=True)
        self.assertEqual(len(jobs), 1)
        self.assertTrue(jobs[0]['complete'])
        self.assertEqual(jobs[0]['devices'][0]['status'], 'blocked')
        for name in self.api['ONIE_ALIAS_NAMES']:
            self.assertFalse(os.path.lexists(self.web / name))
            self.assertFalse(os.path.lexists(self.uploads / name))
        self.assertEqual(self.script.read_text(), self.original_script)

    def test_precheck_pins_server_and_same_size_image_bytes(self):
        p = self.checked_payload()
        for request in (self.upgrade_payload(), dict(p, server_ip='192.0.2.250')):
            self.assertIn('Precheck', self.action('action_upgrade_start', request)['error'])
        image = self.uploads / self.image_name
        image.write_bytes(b'X' * image.stat().st_size)
        self.assertIn('Precheck', self.action('action_upgrade_start', p)['error'])
        self.api['launch_upgrade_worker'].assert_not_called()

    def test_persisted_job_rejects_equivalent_ipv6_duplicate_and_missing_scope(self):
        job = self.start_job()
        invalid = copy.deepcopy(job)
        invalid['devices'].append(dict(invalid['devices'][0], ip='2001:0db8:0:0:0:0:0:10'))
        with self.assertRaisesRegex(ValueError, 'duplicate upgrade device IP'):
            self.api['validate_upgrade_job_state'](invalid, invalid['id'])
        invalid = copy.deepcopy(job)
        invalid['devices'][0]['ip'] = 'fe80::10'
        with self.assertRaisesRegex(ValueError, 'invalid upgrade device IP'):
            self.api['validate_upgrade_job_state'](invalid, invalid['id'])


if __name__ == '__main__':
    unittest.main()
