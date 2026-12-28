"""A deploy that fails runs no port bounce; the job log names, per switch, the
ports that were left unbounced and the deploy result of that switch."""
import contextlib
import io
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from nfa.migration_bounce import not_bounced
# The module, not its classes: a TestCase imported by name would run here again
import nfa.test_ansible_migration_bounce_deployed as deployed

ROOT = Path(__file__).resolve().parents[1]
SINCE = deployed.SINCE
APPLIED = 'deploy result is "applied" (the switch runs the new config)'
# A run without a result for any switch: the sentence of the bounce after a
# deploy that ended with exit code 0 (restrict()), not "unreachable or skipped"
UNKNOWN = ('Cannot tell which switches were deployed; no port was bounced: this run recorded no deploy result '
           'for leaf1, leaf2 (backups/<run>/<host>-result.json). Either every switch was unreachable or skipped, '
           'or the deploy playbook of this project does not write these result files.')
NOT_RECORDED = 'no deploy result recorded for this run'


class NotBouncedTests(unittest.TestCase):
    setUp = deployed.DeployedHostsTests.setUp
    snapshot = deployed.DeployedHostsTests.snapshot
    result = deployed.DeployedHostsTests.result

    def lines(self, path, since=SINCE):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = not_bounced(path, self.root, since)
        return status, output.getvalue().splitlines()

    def test_every_switch_of_the_snapshot_is_named_with_its_deploy_result(self):
        path = self.snapshot()
        before = path.read_bytes()
        self.result('run-2', 'leaf1')
        # leaf2 was applied by an earlier run only; that does not count
        self.result('run-1', 'leaf2', finished_utc='2026-11-30T09:59:59Z')
        self.assertEqual(self.lines(path), (0, [
            'NOT BOUNCED: leaf1 - ' + APPLIED + '; ports not bounced: swp1',
            'NOT BOUNCED: leaf2 - ' + deployed.NO_RESULT + '; ports not bounced: bond7']))
        self.result('run-2', 'leaf2', status='failed')
        self.assertEqual(self.lines(path)[1][1], 'NOT BOUNCED: leaf2 - deploy result is "failed"; '
                                                 'ports not bounced: bond7')
        # Nothing is bounced afterwards, so the snapshot is only read
        self.assertEqual(path.read_bytes(), before)

    def test_ports_come_from_the_snapshot_not_from_the_plan(self):
        path = self.snapshot()
        (self.root / '.migrations/plan-1.json').write_text('{}')
        shutil.rmtree(self.root / 'inventory')
        self.assertEqual(self.lines(path), (0, [
            UNKNOWN,
            'NOT BOUNCED: leaf1 - ' + NOT_RECORDED + '; ports not bounced: swp1',
            'NOT BOUNCED: leaf2 - ' + NOT_RECORDED + '; ports not bounced: bond7']))

    def test_a_run_without_any_result_does_not_call_the_switches_unreachable(self):
        # A project whose deploy playbook writes no result files: the switches
        # may run the new config, so nothing is said about why there is no result
        path = self.snapshot()
        before = path.read_bytes()
        self.result('run-1', 'leaf1', finished_utc='2026-11-30T09:59:59Z')  # an earlier run does not count
        status, lines = self.lines(path)
        self.assertEqual((status, lines), (0, [
            UNKNOWN,
            'NOT BOUNCED: leaf1 - ' + NOT_RECORDED + '; ports not bounced: swp1',
            'NOT BOUNCED: leaf2 - ' + NOT_RECORDED + '; ports not bounced: bond7']))
        self.assertFalse([line for line in lines[1:] if 'unreachable' in line or 'skipped' in line])
        self.assertEqual(path.read_bytes(), before)
        # One result of this run is enough to tell the switches apart again
        self.result('run-2', 'leaf2', status='failed')
        self.assertEqual(self.lines(path), (0, [
            'NOT BOUNCED: leaf1 - ' + deployed.NO_RESULT + '; ports not bounced: swp1',
            'NOT BOUNCED: leaf2 - deploy result is "failed"; ports not bounced: bond7']))

    def test_command_line_reports_what_it_cannot_read(self):
        def run(*arguments):
            return subprocess.run([sys.executable, str(ROOT / 'nfa/migration_bounce.py'), '--not-bounced',
                                   *arguments], text=True, capture_output=True, timeout=30)
        path = self.snapshot()
        self.result('run-2', 'leaf1')
        done = run(str(path), str(self.root), SINCE)
        self.assertEqual((done.returncode, done.stderr), (0, ''))
        self.assertEqual(done.stdout.splitlines()[0], 'NOT BOUNCED: leaf1 - ' + APPLIED + '; ports not bounced: swp1')
        done = run(str(path), str(self.root), '2026-11-30 10:00:00')
        self.assertEqual((done.returncode, done.stdout, done.stderr), (1,
            'Cannot tell which switches were deployed; no port was bounced: Invalid deploy start time\n', ''))
        done = run(str(self.root / 'missing.json'), str(self.root), SINCE)
        self.assertEqual(done.returncode, 1)
        self.assertTrue(done.stdout.startswith(
            'Cannot tell which switches were deployed; no port was bounced: '), done.stdout)


@unittest.skipUnless(shutil.which('flock') and shutil.which('setsid'),
                     'flock and setsid are required for detached jobs')
class FailedDeployTests(unittest.TestCase):
    setUp = deployed.BounceAfterDeployTests.setUp
    deploy = deployed.BounceAfterDeployTests.deploy

    def test_a_failed_deploy_names_the_ports_it_left_unbounced(self):
        # The first batch applied leaf1, then leaf2 failed and ended the run
        rc, log = self.deploy('leaf1', FAILED='leaf2', DEPLOY_RC='2')
        self.assertEqual(rc, '2')
        self.assertFalse(self.seen.exists(), 'bounce ran after a failed deploy')
        self.assertEqual(log, (
            'Port bounce NOT run: the deploy ended with exit code 2.\n'
            'NOT BOUNCED: leaf1 - ' + APPLIED + '; ports not bounced: swp1\n'
            'NOT BOUNCED: leaf2 - deploy result is "failed"; ports not bounced: bond7\n'
            'Run Deploy again with the port bounce once the failure is fixed.\n'))

    def test_a_failed_deploy_that_applied_every_switch_keeps_its_exit_code(self):
        rc, log = self.deploy('leaf1 leaf2', DEPLOY_RC='4')
        self.assertEqual(rc, '4')
        self.assertFalse(self.seen.exists())
        self.assertEqual(log.splitlines()[1:3], [
            'NOT BOUNCED: leaf1 - ' + APPLIED + '; ports not bounced: swp1',
            'NOT BOUNCED: leaf2 - ' + APPLIED + '; ports not bounced: bond7'])
        for absent in ('NOT DEPLOYED', 'Deploy incomplete', 'PORT BOUNCE: remote recovery', 'waiting 240s'):
            self.assertNotIn(absent, log)

    def test_a_failed_deploy_without_any_result_names_the_ports_of_each_switch(self):
        rc, log = self.deploy('', DEPLOY_RC='2')
        self.assertEqual(rc, '2')
        self.assertFalse(self.seen.exists())
        self.assertEqual(log, (
            'Port bounce NOT run: the deploy ended with exit code 2.\n'
            + UNKNOWN + '\n'
            'NOT BOUNCED: leaf1 - ' + NOT_RECORDED + '; ports not bounced: swp1\n'
            'NOT BOUNCED: leaf2 - ' + NOT_RECORDED + '; ports not bounced: bond7\n'
            'Run Deploy again with the port bounce once the failure is fixed.\n'))

    def test_a_failed_deploy_without_bounce_plan_says_nothing_about_a_bounce(self):
        self.assertEqual(self.deploy('leaf1', plan='', DEPLOY_RC='2'), ('2', ''))
        self.assertFalse(self.seen.exists())

    def test_a_successful_deploy_is_not_reported_as_unbounced(self):
        rc, log = self.deploy('leaf1 leaf2')
        self.assertEqual(rc, '0')
        self.assertTrue(self.seen.exists())
        self.assertNotIn('NOT BOUNCED', log)
        self.assertNotIn('Port bounce NOT run', log)


class ReadmeTests(unittest.TestCase):
    def test_the_lines_of_a_failed_deploy_are_documented(self):
        readme = (ROOT / 'README.md').read_text()
        start = readme.index('\n### Fabric Migration\n')
        text = ' '.join(readme[start:readme.index('\n### ', start + 1)].split())
        self.assertIn('A Deploy that ends with a failure runs no bounce: the job log says so and names, on one '
                      '`NOT BOUNCED` line per switch, the ports that were not bounced and the deploy result of '
                      'that switch. If the run recorded no deploy result for any selected switch, the log says '
                      'that it cannot tell which switches were deployed and lists the ports without calling the '
                      'switches unreachable.', text)
        self.assertIn('NOT BOUNCED: {host} - ', (ROOT / 'nfa/migration_bounce.py').read_text())
        self.assertIn('--not-bounced "$plan" "$project" "$deploy_started"', (ROOT / 'nfa/run-playbook.sh').read_text())


if __name__ == '__main__':
    unittest.main()
