"""A device with <host>.yaml and <host>.yml is refused by migrate-port-profiles
and by the port bounce: Ansible loads only <host>.yml, so a profile written to
<host>.yaml would be reported as applied without reaching the generated config.
The same holds for host_vars/<host> (a directory, or a file without an
extension) next to either file: Ansible stops there and loads neither."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from nfa.migration_bounce import prepare

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'html/fabric-api.sh').read_text()
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fabric_api_integrity import _heredoc_body  # noqa: E402

BODY = _heredoc_body('migrate_port_profiles() {')
GOOD = 'interfaces:\n  swp1:\n    sw_port_profile: old\nbonds:\n  bond1:\n    sw_port_profile: old\n'
MOVE = {'old': 'old', 'new': 'new'}
REFUSED = ('leaf2 has two host_vars files: leaf2.yaml and leaf2.yml. Ansible loads only leaf2.yml, so a change '
           'written to leaf2.yaml would not reach the generated config. Nothing was written for this device. '
           'Merge them into one file and delete the other.')
REASON = 'two host_vars files (.yaml and .yml)'


class TwoHostVarsFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        profiles = self.root / 'inventory/group_vars/all'
        profiles.mkdir(parents=True)
        (profiles / 'sw_port_profiles.yaml').write_text('sw_port_profiles:\n  new: {}\n  old: {}\n')
        self.hosts = self.root / 'inventory/host_vars'
        self.hosts.mkdir(parents=True)

    def run_action(self, changes, dry_run=False):
        request = self.root / 'request.json'
        request.write_text(json.dumps({'plan_name': 'move', 'dry_run': dry_run, 'changes': changes}))
        output = io.StringIO()
        with mock.patch.dict(os.environ, ANSIBLE_DIR=str(self.root), POST_DATA_FILE=str(request)), \
                contextlib.redirect_stdout(output):
            try:
                exec(compile(BODY, 'migration', 'exec'), {})
            except SystemExit:
                pass
        return json.loads(output.getvalue())

    def plans(self):
        return sorted((self.root / '.migrations').glob('*.json')) if (self.root / '.migrations').exists() else []


class MigrateRefusesTwoHostVarsFiles(TwoHostVarsFiles):
    def test_device_with_yaml_and_yml_is_refused_and_nothing_is_written(self):
        (self.hosts / 'leaf1.yaml').write_text(GOOD)
        (self.hosts / 'leaf2.yaml').write_text(GOOD)
        (self.hosts / 'leaf2.yml').write_text(GOOD)
        changes = {'leaf1': {'interfaces': {'swp1': MOVE}},
                   'leaf2': {'interfaces': {'swp1': MOVE}, 'bonds': {'bond1': MOVE}}}
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                result = self.run_action(changes, dry_run)
                self.assertTrue(result['success'], result)
                self.assertEqual((result['total_applied'], result['total_skipped']), (1, 2))
                self.assertEqual(result['results']['leaf2'], {'applied': 0, 'error': REFUSED, 'skipped': [
                    {'section': 'interfaces', 'name': 'swp1', 'reason': REASON},
                    {'section': 'bonds', 'name': 'bond1', 'reason': REASON}]})
                self.assertEqual((self.hosts / 'leaf2.yaml').read_text(), GOOD)
                self.assertEqual((self.hosts / 'leaf2.yml').read_text(), GOOD)
        self.assertIn('sw_port_profile: new', (self.hosts / 'leaf1.yaml').read_text())
        # The refused device is in neither the plan record nor its deploy scope
        self.assertEqual(len(self.plans()), 1)
        self.assertEqual(sorted(json.loads(self.plans()[0].read_text())['changes']), ['leaf1'])

    def test_a_request_for_such_a_device_alone_saves_no_plan(self):
        (self.hosts / 'leaf2.yaml').write_text(GOOD)
        (self.hosts / 'leaf2.yml').write_text(GOOD.replace('old', 'new'))
        # A rollback is the same action: removing the profile is refused too
        result = self.run_action({'leaf2': {'interfaces': {'swp1': {'old': 'old', 'new': ''}}}})
        self.assertTrue(result['success'], result)
        self.assertEqual((result['total_applied'], result['total_skipped'], result['plan_id']), (0, 1, None))
        self.assertEqual(result['results']['leaf2']['error'], REFUSED)
        self.assertEqual((self.hosts / 'leaf2.yaml').read_text(), GOOD)
        self.assertEqual(self.plans(), [])

    def test_yml_only_device_is_still_written(self):
        (self.hosts / 'leaf3.yml').write_text(GOOD)
        result = self.run_action({'leaf3': {'interfaces': {'swp1': MOVE}}})
        self.assertTrue(result['success'], result)
        self.assertEqual((result['total_applied'], result['total_skipped']), (1, 0))
        self.assertEqual(result['results']['leaf3'], {'applied': 1, 'skipped': []})
        self.assertIn('sw_port_profile: new', (self.hosts / 'leaf3.yml').read_text())
        self.assertFalse((self.hosts / 'leaf3.yaml').exists())


class MigrateRefusesShadowedHostVars(TwoHostVarsFiles):
    """host_vars/<host> comes first in Ansible's lookup and ends it."""

    def refused(self, shadow, edited):
        return {'applied': 0, 'error': (
            f'leaf2 has {shadow} next to {edited}. Ansible loads only {shadow}, so a change written to {edited} '
            'would not reach the generated config. Nothing was written for this device. '
            'Merge them into one and delete the other.'), 'skipped': [
            {'section': 'interfaces', 'name': 'swp1', 'reason': f'two host_vars sources ({shadow} and {edited})'},
            {'section': 'bonds', 'name': 'bond1', 'reason': f'two host_vars sources ({shadow} and {edited})'}]}

    def test_device_with_a_host_vars_directory_next_to_its_file_is_refused(self):
        (self.hosts / 'leaf1.yaml').write_text(GOOD)
        (self.hosts / 'leaf2.yaml').write_text(GOOD)
        (self.hosts / 'leaf2').mkdir()
        (self.hosts / 'leaf2/main.yaml').write_text(GOOD)
        changes = {'leaf1': {'interfaces': {'swp1': MOVE}},
                   'leaf2': {'interfaces': {'swp1': MOVE}, 'bonds': {'bond1': MOVE}}}
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                result = self.run_action(changes, dry_run)
                self.assertTrue(result['success'], result)
                self.assertEqual((result['total_applied'], result['total_skipped']), (1, 2))
                self.assertEqual(result['results']['leaf2'], self.refused('host_vars/leaf2/', 'leaf2.yaml'))
                self.assertEqual((self.hosts / 'leaf2.yaml').read_text(), GOOD)
                self.assertEqual((self.hosts / 'leaf2/main.yaml').read_text(), GOOD)
        self.assertIn('sw_port_profile: new', (self.hosts / 'leaf1.yaml').read_text())
        # The refused device is in neither the plan record nor its deploy scope
        self.assertEqual(len(self.plans()), 1)
        self.assertEqual(sorted(json.loads(self.plans()[0].read_text())['changes']), ['leaf1'])

    def test_an_empty_directory_and_a_file_without_extension_are_refused_too(self):
        # Ansible stops at an empty host_vars/<host>/ as well, and at a plain file of that name
        for make, shadow in ((lambda path: path.mkdir(), 'host_vars/leaf2/'),
                             (lambda path: path.write_text(GOOD), 'host_vars/leaf2')):
            for edited in ('leaf2.yaml', 'leaf2.yml'):
                with self.subTest(shadow=shadow, edited=edited):
                    make(self.hosts / 'leaf2')
                    (self.hosts / edited).write_text(GOOD)
                    result = self.run_action({'leaf2': {'interfaces': {'swp1': MOVE}, 'bonds': {'bond1': MOVE}}})
                    self.assertEqual((result['total_applied'], result['total_skipped'], result['plan_id']),
                                     (0, 2, None))
                    self.assertEqual(result['results']['leaf2'], self.refused(shadow, edited))
                    self.assertEqual((self.hosts / edited).read_text(), GOOD)
                    self.assertEqual(self.plans(), [])
                    (self.hosts / edited).unlink()
                    if (self.hosts / 'leaf2').is_dir():
                        (self.hosts / 'leaf2').rmdir()
                    else:
                        (self.hosts / 'leaf2').unlink()

    def test_a_directory_alone_and_a_directory_of_another_host_change_nothing(self):
        # Only host_vars/<host>/: NFA has no file to edit there, as before
        (self.hosts / 'leaf2').mkdir()
        (self.hosts / 'leaf2/main.yaml').write_text(GOOD)
        result = self.run_action({'leaf2': {'interfaces': {'swp1': MOVE}}})
        self.assertEqual(result['results']['leaf2'], {'applied': 0, 'error': 'host_vars file not found', 'skipped': [
            {'section': 'interfaces', 'name': 'swp1', 'reason': 'host_vars file not found'}]})
        self.assertEqual((self.hosts / 'leaf2/main.yaml').read_text(), GOOD)
        # leaf2/ does not shadow leaf20.yaml
        (self.hosts / 'leaf20.yaml').write_text(GOOD)
        result = self.run_action({'leaf20': {'interfaces': {'swp1': MOVE}}})
        self.assertEqual(result['results']['leaf20'], {'applied': 1, 'skipped': []})
        self.assertIn('sw_port_profile: new', (self.hosts / 'leaf20.yaml').read_text())


class BounceRefusesTwoHostVarsFiles(TwoHostVarsFiles):
    """A plan saved while the device had one file is not bounced once it has two."""

    def setUp(self):
        super().setUp()
        applied = 'interfaces:\n  swp1:\n    sw_port_profile: new\n'
        (self.hosts / 'leaf1.yaml').write_text(applied)
        (self.hosts / 'leaf2.yaml').write_text(applied)
        (self.root / '.migrations').mkdir()
        entry = {'section': 'interfaces', 'name': 'swp1', 'old': 'old', 'new': 'new'}
        (self.root / '.migrations/plan-1.json').write_text(json.dumps(
            {'id': 'plan-1', 'changes': {'leaf1': {'applied': [entry]}, 'leaf2': {'applied': [entry]}}}))

    def test_the_bounce_is_refused_for_the_whole_request(self):
        self.assertEqual(prepare(self.root, 'plan-1', 'leaf1,leaf2,localhost')[0]['vars']['nfa_bounce_ports'],
                         {'leaf1': ['swp1'], 'leaf2': ['swp1']})
        # Ansible deploys leaf2.yml, which never got the profile of the plan
        (self.hosts / 'leaf2.yml').write_text('interfaces:\n  swp1:\n    sw_port_profile: old\n')
        message = ('leaf2 has two host_vars files (leaf2.yaml and leaf2.yml); Ansible loads only leaf2.yml. '
                   'Merge them before bouncing ports')
        with self.assertRaises(ValueError) as refused:
            prepare(self.root, 'plan-1', 'leaf1,leaf2,localhost')
        self.assertEqual(str(refused.exception), message)
        done = subprocess.run([sys.executable, str(ROOT / 'nfa/migration_bounce.py'), str(self.root), 'plan-1',
                               'leaf1,leaf2,localhost'], text=True, capture_output=True, timeout=30)
        self.assertEqual((done.returncode, done.stdout, done.stderr),
                         (1, '', 'Cannot prepare port bounce: ' + message + '\n'))
        # The device with one file is still bounced on its own
        self.assertEqual(prepare(self.root, 'plan-1', 'leaf1,localhost')[0]['vars']['nfa_bounce_ports'],
                         {'leaf1': ['swp1']})

    def test_the_bounce_is_refused_when_host_vars_has_a_directory_or_bare_file_of_the_host(self):
        # Ansible deploys what host_vars/leaf2/ holds, which never got the profile of the plan
        (self.hosts / 'leaf2').mkdir()
        message = ('leaf2 has host_vars/leaf2/ next to leaf2.yaml; Ansible loads only host_vars/leaf2/. '
                   'Merge them before bouncing ports')
        with self.assertRaises(ValueError) as refused:
            prepare(self.root, 'plan-1', 'leaf1,leaf2,localhost')
        self.assertEqual(str(refused.exception), message)
        done = subprocess.run([sys.executable, str(ROOT / 'nfa/migration_bounce.py'), str(self.root), 'plan-1',
                               'leaf1,leaf2,localhost'], text=True, capture_output=True, timeout=30)
        self.assertEqual((done.returncode, done.stdout, done.stderr),
                         (1, '', 'Cannot prepare port bounce: ' + message + '\n'))
        self.assertEqual(prepare(self.root, 'plan-1', 'leaf1,localhost')[0]['vars']['nfa_bounce_ports'],
                         {'leaf1': ['swp1']})
        # A file without an extension, next to a .yml
        (self.hosts / 'leaf2').rmdir()
        (self.hosts / 'leaf2').write_text('interfaces: {}\n')
        (self.hosts / 'leaf2.yaml').rename(self.hosts / 'leaf2.yml')
        with self.assertRaises(ValueError) as refused:
            prepare(self.root, 'plan-1', 'leaf2')
        self.assertEqual(str(refused.exception), 'leaf2 has host_vars/leaf2 next to leaf2.yml; Ansible loads only '
                                                 'host_vars/leaf2. Merge them before bouncing ports')
        (self.hosts / 'leaf2').unlink()
        self.assertEqual(prepare(self.root, 'plan-1', 'leaf2')[0]['vars']['nfa_bounce_ports'], {'leaf2': ['swp1']})

    def test_a_yml_only_device_is_still_bounced(self):
        (self.hosts / 'leaf2.yaml').rename(self.hosts / 'leaf2.yml')
        self.assertEqual(prepare(self.root, 'plan-1', 'leaf2')[0]['vars']['nfa_bounce_ports'], {'leaf2': ['swp1']})


if __name__ == '__main__':
    unittest.main()
