"""list-migration-plans names the devices the page deploys for a plan: those
with at least one applied port, not every device the request mentioned."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

SOURCE = (Path(__file__).resolve().parents[1] / 'html/fabric-api.sh').read_text()
BODY = SOURCE.split('list_migration_plans() {', 1)[1].split(
    "python3 << 'PYTHON'\n", 1)[1].split('\nPYTHON\n', 1)[0]
SKIP = {'section': 'interfaces', 'name': 'swp3', 'reason': 'current profile is C, expected A'}
MOVE = {'section': 'interfaces', 'name': 'swp3', 'old': 'A', 'new': 'B'}


class PlanListTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.plans = self.root / '.migrations'
        self.plans.mkdir()
        (self.plans / 'selection-patterns.json').write_text('{"patterns": ["^x"]}')

    def listed(self):
        output = io.StringIO()
        with mock.patch.dict(os.environ, ANSIBLE_DIR=str(self.root)), contextlib.redirect_stdout(output):
            exec(compile(BODY, 'list_migration_plans', 'exec'), {})
        result = json.loads(output.getvalue())
        self.assertTrue(result['success'], result)
        return result['plans']

    def save(self, plan_id, changes, **fields):
        (self.plans / (plan_id + '.json')).write_text(json.dumps(dict({'id': plan_id, 'changes': changes}, **fields)))

    def test_a_device_whose_ports_were_all_skipped_is_not_listed(self):
        self.save('p1', {'leaf2': {'applied': [], 'skipped': [SKIP]},
                         'leaf1': {'applied': [MOVE], 'skipped': []},
                         'leaf0': {'applied': [MOVE, dict(MOVE, name='swp4')], 'skipped': [SKIP]}},
                  name='move', created='now', total_applied=3, total_skipped=2)
        self.assertEqual(self.listed(), [{'id': 'p1', 'name': 'move', 'created': 'now',
                                          'devices': ['leaf0', 'leaf1'], 'total_applied': 3}])

    def test_a_record_without_usable_entries_is_listed_with_no_device(self):
        self.save('p1', {'leaf1': {}, 'leaf2': None, 'leaf3': ['swp1'], 'leaf4': {'applied': None}})
        self.assertEqual([(p['id'], p['devices'], p['total_applied']) for p in self.listed()], [('p1', [], 0)])

    def test_two_administrators_each_add_a_selection_pattern(self):
        """Both saves succeeded, and the line of the first one was gone without a word."""
        function = lambda name: SOURCE.split(f'\n{name}() {{\n', 1)[1].split('\n}\n', 1)[0]
        script = 'acquire_lock() { :; }; read_post_body() { :; }\n' + ''.join(
            f'{name}() {{\n{function(name)}\n}}\n' for name in ('get_selection_patterns', 'save_selection_patterns')) + 'save_selection_patterns\n'

        def save(patterns, **expected):
            return json.loads(subprocess.run(['bash', '-c', script], capture_output=True, text=True, check=True, env={
                **os.environ, 'ANSIBLE_DIR': str(self.root), 'POST_DATA': json.dumps({'patterns': patterns, **expected})}).stdout)

        self.assertEqual(save(['^x', '^first'], expected=['^x']), {'success': True, 'patterns': ['^x', '^first']})
        second = save(['^x', '^second'], expected=['^x'])
        self.assertEqual((second['success'], second['conflict'], second['patterns']), (False, True, ['^x', '^first']))
        self.assertTrue(save(['^x', '^first', '^second'], expected=second['patterns'])['success'])
        # Back to the defaults, and from there; a page that says nothing of what it had, as before
        self.assertEqual(save([]), {'success': True, 'patterns': None})
        self.assertTrue(save(['^third'], expected=['^x'])['conflict'])
        self.assertEqual(save(['^third'], expected=None), {'success': True, 'patterns': ['^third']})

    def test_records_that_are_not_plans_stay_out_of_the_list(self):
        self.save('p2', {'leaf1': {'applied': [MOVE]}})
        (self.plans / 'p3.json').write_text('{"id": "p3", "changes": ["leaf1"]}')
        (self.plans / 'p4.json').write_text('{not json')
        (self.plans / 'p5.json').write_text('{"id": "p5"}')
        self.assertEqual([(p['id'], p['devices']) for p in self.listed()], [('p2', ['leaf1'])])


if __name__ == '__main__':
    unittest.main()
