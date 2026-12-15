"""A switch provisioned by LLDPq stays provisioned after the move to NFA.

Runs the real discovery probe from provision-api.sh. The marker checks of that
probe are executed in a local shell against temporary files that stand in for
the switch's /etc; no SSH, ping or live device is used.
"""
import contextlib
import shlex
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from unittest import mock

from nfa.test_dhcp_multi_pool import ApiFixture, extract_source

SWITCH = '192.0.2.10'


class LldpqMarkerTests(ApiFixture):
    def setUp(self):
        super().setUp()
        self.switch_etc = self.root / 'switch-etc'
        self.switch_etc.mkdir()
        self.commands = []
        self.settings = self.root / 'nfa.conf'
        self.settings.write_text(f'DISCOVERY_RANGE={SWITCH}\n')

        @contextlib.contextmanager
        def authorize(device):
            yield device

        self.api.update({
            'ThreadPoolExecutor': ThreadPoolExecutor, 'as_completed': as_completed,
            'shlex': shlex, 'DISCOVERY_RANGE': '', 'NFA_USER': 'collector',
            'BASE_STATE_FILE': str(self.switch_etc / 'nfa-base-config.sha256'),
            'LEGACY_BASE_MARKER': str(self.switch_etc / 'nfa-base-deployed'),
            'ZTP_STATE_FILE': str(self.switch_etc / 'nfa-ztp-disabled'),
            'HOSTNAME_STATE_FILE': str(self.switch_etc / 'nfa-hostname-target'),
            'FILE_DEPLOY_MAP': {'base': ('unused',)},
            'DISCOVERY_CACHE_FILE': str(self.web_root / 'discovery.json'),
            'NFA_CONF_FILE': str(self.settings),
            'load_canonical_inventory_bindings': lambda: [{
                'hostname': 'leaf-01', 'ip': SWITCH, 'mac': '-', 'role': 'leaf',
                'dhcp': True, 'inv_status': 'active'}],
            'base_config_manifest': lambda files: (['base'], 'manifest'),
            'evaluate_device_identity': lambda *args: (True, ''),
            'canonical_device_mutation': authorize,
            'remote_identity_guard_shell': lambda *args: 'true',
            '_deploy_to_device': mock.Mock(return_value={'success': True}),
        })
        for name in ('read_nfa_conf_values', 'normalize_identity_mac', 'disable_ztp_shell', 'run_subnet_scan'):
            exec(extract_source(name), self.api)

    def marker_output(self, probe):
        """Evaluate the probe's marker checks the way the switch would."""
        start = probe.index('; ', probe.index('NFA_BASE_HASH')) + 2
        checks = probe[start:probe.index("printf 'NFA_HOSTNAME")]
        checks = checks.replace('/etc/lldpq-', f'{self.switch_etc}/lldpq-')
        checks = checks.replace('sudo ztp -s', 'echo State ' + getattr(self, 'live_ztp', 'disabled'))
        return self.real_run(['bash', '-c', checks], capture_output=True,
                             text=True, check=True).stdout

    def scan(self):
        self.real_run = subprocess.run

        def fake_run(command, **kwargs):
            self.commands.append(command)
            if command[0] == 'ping' or command[:2] == ['ip', 'neigh'] \
                    or command[:3] == ['ip', '-6', 'neigh']:
                return subprocess.CompletedProcess(command, 1, '', '')
            if 'ssh' in command:
                reply = ('NFA_OK\nNFA_SERIAL=SERIAL1\nNFA_MGMT_MAC=aa:bb:cc:dd:ee:10\n'
                         'NFA_HOSTNAME=leaf-01\n')
                if 'NFA_OK' in command[-1]:
                    reply += self.marker_output(command[-1])
                elif 'sudo ztp -d' in command[-1]:
                    check = command[-1].replace('sudo ztp -d', 'true').replace(
                        'sudo ztp -s', 'echo State ' + getattr(self, 'live_ztp', 'disabled')
                    ).replace('sudo tee ', 'tee ').replace('sudo cat ', 'cat ')
                    self.assertNotIn('sudo ', check)
                    return self.real_run(['bash', '-c', check], capture_output=True, text=True)
                return subprocess.CompletedProcess(command, 0, reply, '')
            raise AssertionError(command)

        with mock.patch('subprocess.run', side_effect=fake_run), \
                mock.patch('socket.create_connection', side_effect=OSError('blocked')):
            result = self.api['run_subnet_scan'](apply_post_provision=True)
        return result['entries'][0]

    def ztp_disable_commands(self):
        return [command for command in self.commands
                if 'ssh' in command and 'sudo ztp -d' in command[-1]]

    def test_discovery_settings_read_error_preserves_read_only_scan(self):
        self.api['DISCOVERY_RANGE'] = SWITCH
        read = self.api['read_nfa_conf_values']
        with mock.patch.dict(self.api, read_nfa_conf_values=mock.Mock(
            side_effect=[read(), OSError('read failed')])):
            entry = self.scan()
        self.assertTrue(entry['identity_verified'])
        self.api['_deploy_to_device'].assert_not_called()
        self.assertFalse(self.ztp_disable_commands())
        self.assertFalse(any('nv set system hostname' in cmd[-1] for cmd in self.commands))

    def test_unprovisioned_switch_still_gets_base_config_and_ztp_disable(self):
        entry = self.scan()
        self.assertFalse(entry['legacy_base'])
        self.assertFalse(entry['ztp_disabled'])
        self.api['_deploy_to_device'].assert_called_once()
        self.assertEqual(len(self.ztp_disable_commands()), 1)

    def test_lldpq_markers_count_as_completed(self):
        for base_marker in ('lldpq-base-config.sha256', 'lldpq-base-deployed'):
            with self.subTest(base_marker=base_marker):
                (self.switch_etc / base_marker).write_text('')
                (self.switch_etc / 'lldpq-ztp-disabled').write_text('disabled\n')
                self.commands.clear()
                entry = self.scan()
                self.assertTrue(entry['legacy_base'])
                self.assertTrue(entry['ztp_disabled'])
                self.assertEqual(entry['post_provision'], 'already')
                self.api['_deploy_to_device'].assert_not_called()
                self.assertEqual(self.ztp_disable_commands(), [])
                (self.switch_etc / base_marker).unlink()

    def test_each_lldpq_marker_covers_only_its_own_action(self):
        (self.switch_etc / 'lldpq-ztp-disabled').write_text('disabled\n')
        entry = self.scan()
        self.assertFalse(entry['legacy_base'])
        self.assertTrue(entry['ztp_disabled'])
        self.api['_deploy_to_device'].assert_called_once()
        self.assertEqual(self.ztp_disable_commands(), [])

    def test_empty_ztp_note_or_unverified_live_state_is_not_success(self):
        note = self.switch_etc / 'nfa-ztp-disabled'
        for content, live in [('', 'disabled'), ('disabled\n', 'unknown')]:
            note.write_text(content)
            self.live_ztp = live
            result = self.scan()
            self.assertFalse(result['ztp_disabled'])
            self.assertEqual(result['post_provision_actions']['ztp_disable'], 'blocked')
        self.assertEqual(self.ztp_disable_commands(), [])
        self.live_ztp = 'enabled'
        self.assertEqual(self.scan()['post_provision_actions']['ztp_disable'], 'failed')
        self.assertEqual(len(self.ztp_disable_commands()), 1)
        self.live_ztp = 'disabled'
        note.unlink()
        self.assertEqual(self.scan()['post_provision_actions']['ztp_disable'], 'success')

    def test_current_marker_damage_beats_aggregate_marker(self):
        (self.switch_etc / 'nfa-base-deployed').touch()
        (self.switch_etc / 'nfa-base-config.sha256').write_text('truncated\n')
        entry = self.scan()
        self.assertTrue(entry['base_marker_invalid'])
        self.assertEqual(entry['post_provision_actions']['base_config'], 'blocked')
        self.assertEqual(entry['post_provision_actions']['ztp_disable'], 'blocked')
        self.api['_deploy_to_device'].assert_not_called()
        self.assertFalse(self.ztp_disable_commands())

    def test_bad_manifest_or_partial_source_prevents_automatic_rollout(self):
        note = self.switch_etc / 'nfa-base-config.sha256'
        note.touch()
        self.assertEqual(self.scan()['post_provision_actions']['base_config'], 'blocked')
        note.unlink()
        self.api['FILE_DEPLOY_MAP']['missing'] = ('unused',)
        self.assertEqual(self.scan()['post_provision_actions']['base_config'], 'blocked')
        self.api['_deploy_to_device'].assert_not_called()
        self.assertFalse(self.ztp_disable_commands())

    def test_nfa_markers_are_still_recognised(self):
        (self.switch_etc / 'nfa-base-deployed').write_text('')
        (self.switch_etc / 'nfa-ztp-disabled').write_text('disabled\n')
        entry = self.scan()
        self.assertTrue(entry['legacy_base'])
        self.assertTrue(entry['ztp_disabled'])
        self.api['_deploy_to_device'].assert_not_called()
        self.assertEqual(self.ztp_disable_commands(), [])
