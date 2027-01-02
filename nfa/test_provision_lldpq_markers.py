"""A switch provisioned by LLDPq stays provisioned after the move to NFA.

Runs the real discovery probe from provision-api.sh. The marker checks of that
probe are executed in a local shell against temporary files that stand in for
the switch's /etc; no SSH, ping or live device is used.
"""
import contextlib
import os
import shlex
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from unittest import mock

from nfa.test_dhcp_multi_pool import ApiFixture, answers, extract_source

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
            'forget_host_key': mock.Mock(),
        })
        for name in ('discovery_settings_revision', 'read_nfa_conf_values', 'normalize_identity_mac', 'disable_ztp_shell',
                     'same_switch_name', 'set_hostname_shell', 'run_subnet_scan'):
            exec(extract_source(name), self.api)

    def marker_output(self, probe):
        """Evaluate the probe's marker checks the way the switch would."""
        start = probe.index('; ', probe.index('NFA_BASE_HASH')) + 2
        checks = probe[start:probe.index("printf 'NFA_HOSTNAME")]
        checks = checks.replace('/etc/lldpq-', f'{self.switch_etc}/lldpq-')
        checks = checks.replace('/var/run/', f'{self.switch_etc}/').replace('/tmp/nfa-ztp.', f'{self.switch_etc}/nfa-ztp.').replace('/var/lib/cumulus/ztp/', f'{self.switch_etc}/')
        self.assertNotIn('sudo ', checks)
        return self.real_run(['bash', '-c', self.systemctl() + checks], capture_output=True,
                             text=True, check=True).stdout

    def systemctl(self):
        """As on a switch: the word, and success only for "enabled"."""
        state = getattr(self, 'live_ztp', 'disabled')
        return (f'systemctl() {{ [ "$*" = "is-enabled ztp.service" ] || exit 9; echo {state}; '
                f'[ {state} = enabled ]; }}; ')

    def scan(self, *, arp='', ssh=True):
        self.real_run = subprocess.run

        def fake_run(command, **kwargs):
            self.commands.append(command)
            if command[:2] == ['ip', 'neigh'] and arp:
                return subprocess.CompletedProcess(command, 0, arp, '')
            if command[0] == 'ping' or command[:2] == ['ip', 'neigh'] \
                    or command[:3] == ['ip', '-6', 'neigh']:
                return subprocess.CompletedProcess(command, 1, '', '')
            if 'ssh' in command:
                # Without -n each call of sudo is a failed login where sudo wants a password
                self.assertNotRegex(command[-1], r'sudo (?!-n )')
                if not ssh:
                    return subprocess.CompletedProcess(command, 255, '', 'connection timed out')
                reply = (f'NFA_OK\nNFA_SERIAL={getattr(self, "serial", "SERIAL1")}\n'
                         'NFA_MGMT_MAC=aa:bb:cc:dd:ee:10\nNFA_HOSTNAME=leaf-01\n')
                if 'NFA_OK' in command[-1]:
                    reply += self.marker_output(command[-1])
                elif 'sudo -n ztp -d' in command[-1]:
                    check = command[-1].replace('sudo -n ztp -d', 'true').replace(
                        'sudo -n tee ', 'tee ').replace('sudo -n cat ', 'cat ')
                    self.assertNotIn('sudo ', check)
                    return self.real_run(['bash', '-c', self.systemctl() + check], capture_output=True, text=True)
                elif 'ztp-home-' in command[-1]:
                    sweep = command[-1].replace('/var/run/', f'{self.switch_etc}/').replace(
                        'sudo -n find /tmp ', f'find {self.switch_etc}/tmp ')
                    self.assertNotIn('sudo ', sweep)
                    return self.real_run(['bash', '-c', sweep], capture_output=True, text=True)
                return subprocess.CompletedProcess(command, 0, reply, '')
            raise AssertionError(command)

        self.api['ssh_sweep'] = answers(fake_run)
        with mock.patch('subprocess.run', side_effect=fake_run), \
                mock.patch('socket.create_connection', side_effect=OSError('blocked')):
            result = self.api['run_subnet_scan'](apply_post_provision=True)
        return result['entries'][0]

    def ztp_disable_commands(self):
        return [command for command in self.commands
                if 'ssh' in command and 'sudo -n ztp -d' in command[-1]]

    def test_numeric_role_keeps_the_next_device_ssh_user(self):
        (self.nfa_dir / 'devices.yaml').write_text(
            'devices:\n  192.0.2.9: {hostname: leaf-00, role: 42}\n'
            '  192.0.2.10: {hostname: leaf-01, username: ops, role: leaf}\n')
        self.scan()
        self.assertEqual([cmd[-2] for cmd in self.commands if 'ssh' in cmd][0], 'ops@' + SWITCH)

    def test_discovery_keeps_collector_accounts_and_never_substitutes_an_invalid_account(self):
        path = self.nfa_dir / 'devices.yaml'
        for user in ('ops+tag', 'ops@lab', r'DOMAIN\user'):
            self.commands.clear()
            path.write_text('devices:\n  192.0.2.10: {hostname: leaf-01, username: "' +
                            user.replace('\\', '\\\\') + '"}\n')
            self.scan()
            self.assertEqual([cmd[-2] for cmd in self.commands if 'ssh' in cmd][0], user + '@' + SWITCH)
        self.commands.clear()
        path.write_text('devices:\n  192.0.2.10: {hostname: leaf-01, username: "invalid user"}\n')
        with self.assertRaisesRegex(ValueError, 'devices.yaml'):
            self.scan()
        self.assertFalse(self.commands)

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

    def test_ipv4_ssh_mac_wins_over_cached_arp_for_identity_and_display(self):
        stored = 'aa:bb:cc:dd:ee:10'
        stale = 'aa:bb:cc:dd:ee:11'
        binding = self.api['load_canonical_inventory_bindings']()[0]
        self.api['load_canonical_inventory_bindings'] = lambda: [binding]
        for name in ('normalize_identity_serial', 'evaluate_device_identity'):
            exec(extract_source(name), self.api)
        for expected, neighbor, status in ((stored, stale, 'match'), (stale, stale, 'mismatch')):
            binding['mac'] = expected
            entry = self.scan(arp=f'{SWITCH} dev eth0 lladdr {neighbor} REACHABLE\n')
            self.assertEqual(entry['neighbor_mac'], neighbor)
            self.assertEqual(entry['discovered_mac'], stored)
            self.assertEqual(entry['mac_status'], status)
            self.assertEqual(entry['identity_verified'], status == 'match')
        self.api['_deploy_to_device'].assert_called_once()

    def test_cached_ipv4_neighbors_do_not_imply_reachability(self):
        for state in ('STALE', 'PERMANENT', 'NOARP', 'DELAY', 'PROBE', 'REACHABLE'):
            entry = self.scan(arp=f'{SWITCH} dev eth0 lladdr aa:bb:cc:dd:ee:10 {state}\n', ssh=False)
            self.assertEqual(entry['signals']['arp'], state == 'REACHABLE')
            self.assertEqual(entry['identity_verified'], state == 'REACHABLE')
            self.assertEqual(entry['device_type'] == 'unreachable', state != 'REACHABLE')
        self.api['_deploy_to_device'].assert_not_called()

    def test_automation_revoked_in_device_queue_blocks_remaining_actions(self):
        @contextlib.contextmanager
        def lock(device):
            self.settings.write_text(f'DISCOVERY_RANGE={SWITCH}\nAUTO_BASE_CONFIG=false\n')
            yield device
        self.api['canonical_device_mutation'] = lock
        entry = self.scan()
        self.assertTrue(entry['settings_changed'])
        self.assertEqual(entry['post_provision_actions']['base_config'], 'blocked')
        self.api['_deploy_to_device'].assert_not_called()
        self.assertFalse(self.ztp_disable_commands())

    def test_policy_change_while_deploying_blocks_ztp_disable(self):
        def install(*args):
            self.settings.write_text(f'DISCOVERY_RANGE={SWITCH}\nAUTO_ZTP_DISABLE=false\n')
            return {'success': True}
        self.api['_deploy_to_device'].side_effect = install
        entry = self.scan()
        self.assertEqual(entry['post_provision_actions']['base_config'], 'success')
        self.assertEqual(entry['post_provision_actions']['ztp_disable'], 'blocked')
        self.assertFalse(self.ztp_disable_commands())

    def test_unprovisioned_switch_still_gets_base_config_and_ztp_disable(self):
        entry = self.scan()
        self.assertFalse(entry['legacy_base'])
        self.assertFalse(entry['ztp_disabled'])
        self.api['_deploy_to_device'].assert_called_once()
        self.assertEqual(len(self.ztp_disable_commands()), 1)
        # A new system has a new host key, which the Console would refuse.
        self.api['forget_host_key'].assert_called_once_with(SWITCH)

    def test_lldpq_markers_count_as_completed(self):
        for base_marker in ('lldpq-base-config.sha256', 'lldpq-base-deployed'):
            with self.subTest(base_marker=base_marker):
                (self.switch_etc / base_marker).write_text('')
                (self.switch_etc / 'lldpq-ztp-disabled').write_text('disabled\n')
                self.commands.clear()
                entry = self.scan()
                self.assertTrue(entry['legacy_base'])
                self.api['forget_host_key'].assert_not_called()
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

    def test_the_state_is_asked_of_systemd_and_not_of_ztp(self):
        # Every "ztp -s" leaves an empty folder in the /tmp of the switch
        self.assertEqual(self.scan()['post_provision_actions']['ztp_disable'], 'success')
        entry = self.scan()
        self.assertEqual((entry['ztp_disabled'], entry['ztp_unverified']), (True, False))
        asked = [command[-1] for command in self.commands if 'ssh' in command]
        self.assertTrue(any('systemctl is-enabled ztp.service' in text for text in asked))
        self.assertFalse(any('ztp -s' in text for text in asked))

    @contextlib.contextmanager
    def ztp_at_work(self):
        ztp = self.root / 'ztp'
        ztp.write_text('#!/bin/sh\nread wait\n')
        ztp.chmod(0o755)
        with subprocess.Popen([ztp], stdin=subprocess.PIPE) as running:
            # The note can outlive the process
            (self.switch_etc / 'ztp.run').write_text(f'{running.pid}\n')
            yield
            running.stdin.close()

    def test_the_empty_folders_of_former_looks_at_ztp_go_once(self):
        """Up to 0.1.82 every look left one. A run of ztp works in such a folder."""
        (self.switch_etc / 'nfa-ztp-disabled').write_text('disabled\n')
        tmp = self.switch_etc / 'tmp'
        tmp.mkdir()

        def lay(name, minutes, content=None):
            if name.endswith('file'):
                (tmp / name).write_text('')
            else:
                (tmp / name).mkdir()
                if content:
                    (tmp / name / content).write_text('')
            os.utime(tmp / name, (time.time() - 60 * minutes,) * 2)

        def left():
            return sorted(path.name for path in tmp.iterdir())

        def sweeps():
            return sum('ssh' in command and 'ztp-home-' in command[-1] for command in self.commands)

        lay('ztp-home-aaaa', 62)
        lay('ztp-home-bbbb', 20000)
        kept = [('nfa-ztp.x', 20000), ('other', 20000), ('ztp-home-file', 20000), ('ztp-home-new', 58),
                ('ztp-home-used', 20000, 'script')]
        for folder in kept:
            lay(*folder)
        kept = [name for name, *_rest in kept]
        with self.ztp_at_work():
            self.assertEqual(self.scan()['ztp_folders_swept'], '')
            self.assertEqual(left(), sorted([*kept, 'ztp-home-aaaa', 'ztp-home-bbbb']))
        self.assertEqual(self.scan()['ztp_folders_swept'], 'SERIAL1')
        self.assertEqual((left(), sweeps()), (kept, 2))
        # What comes later is not ours. A silent switch is not forgotten.
        lay('ztp-home-cccc', 20000)
        for ssh in (True, False, True):
            self.assertEqual(self.scan(ssh=ssh)['ztp_folders_swept'], 'SERIAL1')
        self.assertEqual((left(), sweeps()), (sorted([*kept, 'ztp-home-cccc']), 2))
        # Another switch at the same address
        self.serial = 'SERIAL2'
        self.assertEqual(self.scan()['ztp_folders_swept'], 'SERIAL2')
        self.assertEqual((left(), sweeps()), (kept, 3))

    def test_no_folder_is_removed_where_ztp_was_not_disabled(self):
        (self.switch_etc / 'nfa-base-deployed').write_text('')
        self.settings.write_text(f'DISCOVERY_RANGE={SWITCH}\nAUTO_ZTP_DISABLE=false\n')
        self.assertEqual(self.scan()['ztp_folders_swept'], '')
        self.assertFalse(any('ztp-home-' in command[-1] for command in self.commands if 'ssh' in command))

    def test_a_run_of_ztp_that_was_started_again_is_not_stopped(self):
        (self.switch_etc / 'nfa-ztp-disabled').write_text('disabled\n')
        self.live_ztp = 'enabled'
        with self.ztp_at_work():
            entry = self.scan()
            self.assertEqual((entry['ztp_unverified'], entry['post_provision_actions']['ztp_disable']), (True, 'blocked'))
            self.assertFalse(self.ztp_disable_commands())
        self.scan()
        self.assertEqual(len(self.ztp_disable_commands()), 1)

    def test_a_new_switch_is_left_alone_until_its_ztp_script_has_ended(self):
        # The script installs the key first and applies the configuration after it
        folder = self.switch_etc / 'nfa-ztp.Ab12Cd'
        folder.mkdir()
        self.live_ztp = 'enabled'
        with self.ztp_at_work():
            entry = self.scan()
            self.assertEqual(entry['post_provision_actions'], {'base_config': 'blocked', 'ztp_disable': 'blocked', 'hostname': 'already'})
            self.assertIn('still at work', entry['post_provision_error'])
            self.assertEqual(entry['post_provision_overall'], 'waiting')
            self.api['_deploy_to_device'].assert_not_called()
            self.assertFalse(self.ztp_disable_commands())
            # ztp that only looks for a script is what "Disable ZTP" is for
            folder.rmdir()
            self.scan()
            self.assertEqual(len(self.ztp_disable_commands()), 1)
            # Between two tries of a script that fails, as with a configuration that NVUE refuses: ZTP was switched
            # off there, and the switch stayed without its configuration. So ztp writes the state (5.0 to 5.19)
            self.commands.clear()
            state = '[STATUS]\nztp = enabled\n\n[Most Recent]\nversion = 1.0\nresult = {}\nmethod = ZTP DHCP\nurl = http://192.0.2.1/cumulus-ztp.sh\n\n'
            (self.switch_etc / 'ztp_state.log').write_text(state.format('Script Failure'))
            entry = self.scan()
            self.assertEqual((entry['post_provision_overall'], entry['ztp_failed'], self.ztp_disable_commands()), ('waiting', True, []))
            self.assertIn('The ZTP script has failed', entry['post_provision_error'])
            (self.switch_etc / 'ztp_state.log').write_text(state.format('failure') + '[Older]\nresult = Script Failure\n')    # no script was found
            self.assertFalse(self.scan()['ztp_failed'])
            self.assertEqual(len(self.ztp_disable_commands()), 1)
            (self.switch_etc / 'ztp_state.log').write_text(state.format('Script Failure'))
        folder.mkdir()      # left behind by a script that was killed
        self.commands.clear()
        self.live_ztp = 'disabled'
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
