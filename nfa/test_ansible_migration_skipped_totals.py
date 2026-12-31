"""migrate-port-profiles: a device that cannot be edited counts its ports as skipped."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SOURCE = (Path(__file__).resolve().parents[1] / 'html/fabric-api.sh').read_text()
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fabric_api_integrity import _heredoc_body  # noqa: E402

BODY = _heredoc_body('migrate_port_profiles() {')
GOOD = 'interfaces:\n  swp1:\n    sw_port_profile: old\n  swp2:\n    sw_port_profile: old\n'
BROKEN = 'interfaces: {swp1: [unclosed\n'
LIST = '- a\n- b\n'
MOVE = {'old': 'old', 'new': 'new'}


class MigrationSkippedTotalsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        profiles = self.root / 'inventory/group_vars/all'
        profiles.mkdir(parents=True)
        (profiles / 'sw_port_profiles.yaml').write_text('sw_port_profiles:\n  new: {}\n  other: {}\n')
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

    def test_a_port_that_has_become_something_else_gets_no_first_profile(self):
        """Free when the page was loaded; then a colleague made it a member of a bond. It was deployed as both."""
        ports = {'swp1': '{}', 'swp2': '{ip: 192.0.2.0/31}', 'swp3': '{vrf: BLUE}', 'swp4': '{subinterfaces: {710: {vrf: BLUE}}}', 'swp5': '{breakout: 4x100G}',
                 'swp6': '{breakout: 1x400G}', 'swp7': '{}', 'swp8': '{}', 'swp9': '{sw_port_profile: old, ip: 192.0.2.2/31}'}
        text = 'interfaces:\n' + ''.join(f'  {name}: {body}\n' for name, body in ports.items()) + \
            'bonds:\n  bond4: {bond_members: [swp7]}\n  bond5: {members: [swp8]}\n  bond6: {}\n  bond7: {vrf: BLUE}\n'
        (self.hosts / 'leaf1.yaml').write_text(text)
        first = {'old': None, 'new': 'new'}
        result = self.run_action({'leaf1': {'interfaces': {**dict.fromkeys(ports, first), 'swp9': MOVE}, 'bonds': {'bond6': first, 'bond7': first}}})
        self.assertEqual((result['total_applied'], result['total_skipped']), (4, 7), result)
        why = {row['name']: row['reason'].partition(' now, and takes no profile. Load the ports again')[0] for row in result['results']['leaf1']['skipped']}
        self.assertEqual(why, {'swp2': 'it is a routed port', 'swp3': 'it is a routed port', 'swp4': 'it carries sub-interfaces', 'swp5': 'it is broken out',
                               'swp7': 'it is a member of bond4', 'swp8': 'it is a member of bond5', 'bond7': 'it is a routed port'})
        written = (self.hosts / 'leaf1.yaml').read_text()
        self.assertEqual(written.count('sw_port_profile: new'), 4, written)      # swp1, swp6, swp9, bond6

    def test_unreadable_devices_count_every_requested_port_as_skipped(self):
        (self.hosts / 'leaf1.yaml').write_text(GOOD)
        (self.hosts / 'leaf2.yaml').write_text(BROKEN)
        (self.hosts / 'leaf3.yaml').write_text(LIST)
        result = self.run_action({
            'leaf1': {'interfaces': {'swp1': MOVE}},
            'leaf2': {'interfaces': {'swp1': MOVE}, 'bonds': {'bond1': MOVE}},
            'leaf3': {'interfaces': {'swp1': MOVE}},
            'leaf4': {'interfaces': {'swp1': MOVE}},
        })
        self.assertTrue(result['success'], result)
        self.assertEqual((result['total_applied'], result['total_skipped']), (1, 4))
        self.assertEqual(result['results']['leaf1'], {'applied': 1, 'skipped': []})
        leaf2 = result['results']['leaf2']
        self.assertEqual(leaf2['applied'], 0)
        self.assertTrue(leaf2['error'].startswith('Cannot parse host_vars: '), leaf2)
        self.assertEqual(leaf2['skipped'], [
            {'section': 'interfaces', 'name': 'swp1', 'reason': 'host_vars could not be parsed'},
            {'section': 'bonds', 'name': 'bond1', 'reason': 'host_vars could not be parsed'}])
        self.assertEqual(result['results']['leaf3'], {
            'applied': 0, 'error': 'host_vars top level is not a mapping',
            'skipped': [{'section': 'interfaces', 'name': 'swp1',
                         'reason': 'host_vars top level is not a mapping'}]})
        self.assertEqual(result['results']['leaf4'], {
            'applied': 0, 'error': 'host_vars file not found',
            'skipped': [{'section': 'interfaces', 'name': 'swp1', 'reason': 'host_vars file not found'}]})
        self.assertEqual((self.hosts / 'leaf2.yaml').read_text(), BROKEN)
        self.assertEqual((self.hosts / 'leaf3.yaml').read_text(), LIST)
        self.assertEqual(len(self.plans()), 1)
        plan = json.loads(self.plans()[0].read_text())
        self.assertEqual(sorted(plan['changes']), ['leaf1'])
        self.assertEqual((plan['total_applied'], plan['total_skipped']), (1, 4))

    def test_only_unreadable_devices_is_a_successful_reply_with_nothing_applied(self):
        (self.hosts / 'leaf2.yaml').write_text(BROKEN)
        for dry_run in (True, False):
            result = self.run_action({'leaf2': {'interfaces': {'swp1': MOVE, 'swp2': MOVE}}}, dry_run)
            self.assertTrue(result['success'], result)
            self.assertIsNone(result['plan_id'])
            self.assertEqual((result['total_applied'], result['total_skipped']), (0, 2))
        self.assertEqual(self.plans(), [])

    # The page keeps the plan of an earlier Apply on exactly this reply
    def test_drift_only_request_applies_nothing_and_saves_no_plan(self):
        (self.hosts / 'leaf1.yaml').write_text(GOOD)
        result = self.run_action({'leaf1': {'interfaces': {'swp1': {'old': 'other', 'new': 'new'}}}})
        self.assertTrue(result['success'], result)
        self.assertIsNone(result['plan_id'])
        self.assertEqual((result['total_applied'], result['total_skipped']), (0, 1))
        self.assertEqual(result['results']['leaf1']['skipped'][0]['reason'],
                         'current profile is old, expected other')
        self.assertEqual((self.hosts / 'leaf1.yaml').read_text(), GOOD)
        self.assertEqual(self.plans(), [])


if __name__ == '__main__':
    unittest.main()
