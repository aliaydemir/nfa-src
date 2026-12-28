"""The port bounce only touches switches the deploy of the same run applied."""
import contextlib
import grp
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from nfa.migration_bounce import deployed_hosts, prepare, restrict
from nfa.test_dhcp_multi_pool import shell_function


ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = (ROOT / 'html/ansible-api.sh').read_text()
ANSIBLE_LOCK = ANSIBLE[ANSIBLE.index('FABRIC_LOCK_DIR='):ANSIBLE.index('# Fix git directory permissions')]
ANSIBLE_LOCK += shell_function(ANSIBLE, 'json_response')
ANSIBLE_LOCK += shell_function(ANSIBLE, 'acquire_deploy_lock')
SINCE = '2026-11-30T10:00:00Z'
NO_RESULT = 'no deploy result recorded for this run (unreachable or skipped)'
UNKNOWN = ('Cannot tell which switches were deployed; no port was bounced: this run recorded no deploy result '
           'for leaf1, leaf2 (backups/<run>/<host>-result.json). Either every switch was unreachable or skipped, '
           'or the deploy playbook of this project does not write these result files.')


def write_plan(root):
    """A saved plan for leaf1/swp1 and leaf2/bond7, both applied in host_vars."""
    (root / '.migrations').mkdir()
    hosts = root / 'inventory/host_vars'
    hosts.mkdir(parents=True)
    (hosts / 'leaf1.yaml').write_text('interfaces:\n  swp1:\n    sw_port_profile: new\n')
    (hosts / 'leaf2.yaml').write_text('bonds:\n  bond7:\n    sw_port_profile: new\n')
    (root / '.migrations/plan-1.json').write_text(json.dumps({'id': 'plan-1', 'changes': {
        'leaf1': {'applied': [{'section': 'interfaces', 'name': 'swp1', 'old': 'old', 'new': 'new'}]},
        'leaf2': {'applied': [{'section': 'bonds', 'name': 'bond7', 'old': 'old', 'new': 'new'}]}}}))


class DeployedHostsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        write_plan(self.root)

    def snapshot(self):
        path = self.root / 'job.bounce.json'
        path.write_text(json.dumps(prepare(self.root, 'plan-1', 'leaf1,leaf2,localhost')))
        return path

    def result(self, run, name, **fields):
        folder = self.root / 'backups' / run
        folder.mkdir(parents=True, exist_ok=True)
        record = {'host': name, 'playbook': 'deploy', 'status': 'applied',
                  'finished_utc': '2026-11-30T10:00:05Z'}
        record.update(fields)
        (folder / (name + '-result.json')).write_text(json.dumps(record))

    def narrowed(self, path, since=SINCE):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = restrict(path, self.root, since)
        return status, output.getvalue().splitlines()

    def test_every_host_applied_in_this_run_leaves_the_snapshot_alone(self):
        path = self.snapshot()
        before = path.read_bytes()
        self.result('run-2', 'leaf1')
        self.result('run-2', 'leaf2', changed=False, finished_utc=SINCE)
        self.assertEqual(self.narrowed(path), (0, []))
        self.assertEqual(path.read_bytes(), before)

    def test_host_without_a_result_from_this_run_is_dropped_and_named(self):
        path = self.snapshot()
        self.result('run-2', 'leaf1')
        # leaf2 was applied by an earlier run only; that does not count
        self.result('run-1', 'leaf2', finished_utc='2026-11-30T09:59:59Z')
        status, lines = self.narrowed(path)
        self.assertEqual(status, 10)
        self.assertEqual(lines, ['NOT DEPLOYED: leaf2 - ' + NO_RESULT + '; ports not bounced: bond7'])
        playbook = json.loads(path.read_text())
        self.assertEqual(playbook[0]['hosts'], ['leaf1'])
        self.assertEqual(playbook[0]['vars']['nfa_bounce_ports'], {'leaf1': ['swp1']})
        self.assertEqual(playbook[1]['tasks'][0]['loop'], ['leaf1'])
        self.assertEqual(playbook[0]['tasks'][0]['async'], 240)

    def test_old_run_cannot_authorize_bounce_after_clock_change_or_same_second(self):
        self.result('old', 'leaf2', finished_utc=SINCE)
        self.result('old-clock', 'leaf2', finished_utc='2026-11-30T10:00:08Z')
        path = self.snapshot()
        self.result('new', 'leaf1', finished_utc=SINCE)
        self.result('future', 'leaf2', finished_utc='9999-01-01T00:00:00Z')
        self.result('invalid', 'leaf2', finished_utc='2026-11-31T10:00:00Z')
        self.assertEqual(self.narrowed(path)[0], 10)
        self.assertEqual(json.loads(path.read_text())[0]['hosts'], ['leaf1'])
        self.assertEqual(deployed_hosts(self.root, ['leaf1'], SINCE)[0], [])

    def test_the_latest_result_of_this_run_decides(self):
        self.result('run-2', 'leaf1')
        self.result('run-3', 'leaf1', status='failed', finished_utc='2026-11-30T10:00:09Z')
        self.result('run-2', 'leaf2', status='failed')
        self.result('run-3', 'leaf2', finished_utc='2026-11-30T10:00:09Z')
        self.assertEqual(deployed_hosts(self.root, ['leaf1', 'leaf2'], SINCE),
                         (['leaf2'], {'leaf1': 'deploy result is "failed"'}))

    def test_results_that_do_not_prove_a_deploy_are_ignored(self):
        cases = {
            'failed': ({'status': 'failed'}, 'deploy result is "failed"'),
            'no status': ({'status': None}, 'deploy result is null'),
            'restore': ({'playbook': 'restore'}, NO_RESULT),
            'other host': ({'host': 'leaf9'}, NO_RESULT),
            'no time': ({'finished_utc': None}, NO_RESULT),
            'local time': ({'finished_utc': '2026-11-30 10:00:05'}, NO_RESULT),
        }
        for name, (fields, reason) in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.root / 'backups', ignore_errors=True)
                path = self.snapshot()
                self.result('run-2', 'leaf1')
                self.result('run-2', 'leaf2', **fields)
                self.assertEqual(self.narrowed(path), (10, [
                    'NOT DEPLOYED: leaf2 - ' + reason + '; ports not bounced: bond7']))
        for content in ('{not json', '["leaf2"]'):
            with self.subTest(content):
                shutil.rmtree(self.root / 'backups')
                path = self.snapshot()
                self.result('run-2', 'leaf1')
                (self.root / 'backups/run-2/leaf2-result.json').write_text(content)
                self.assertEqual(self.narrowed(path), (10, [
                    'NOT DEPLOYED: leaf2 - ' + NO_RESULT + '; ports not bounced: bond7']))

    def test_no_host_applied_keeps_the_snapshot_and_bounces_nothing(self):
        path = self.snapshot()
        before = path.read_bytes()
        # One result of this run shows that the playbook records them, so the
        # switch without one was skipped
        self.result('run-2', 'leaf1', status='failed')
        self.assertEqual(self.narrowed(path), (11, [
            'NOT DEPLOYED: leaf1 - deploy result is "failed"; ports not bounced: swp1',
            'NOT DEPLOYED: leaf2 - ' + NO_RESULT + '; ports not bounced: bond7']))
        self.assertEqual(path.read_bytes(), before)

    def test_a_run_without_any_deploy_result_does_not_call_the_switches_undeployed(self):
        # A project playbook that writes no result files deploys every switch
        # and leaves this same state
        path = self.snapshot()
        before = path.read_bytes()
        self.assertEqual(self.narrowed(path), (12, [UNKNOWN]))
        # Results of an earlier run or of another playbook are not results of this run
        self.result('run-1', 'leaf1', finished_utc='2026-11-30T09:59:59Z')
        self.result('run-2', 'leaf2', playbook='restore')
        self.assertEqual(self.narrowed(path), (12, [UNKNOWN]))
        self.assertEqual(path.read_bytes(), before)

    def test_ports_come_from_the_snapshot_not_from_the_plan(self):
        path = self.snapshot()
        (self.root / '.migrations/plan-1.json').write_text('{}')
        shutil.rmtree(self.root / 'inventory')
        self.result('run-2', 'leaf2')
        self.assertEqual(self.narrowed(path)[0], 10)
        self.assertEqual(json.loads(path.read_text())[0]['vars']['nfa_bounce_ports'], {'leaf2': ['bond7']})

    def test_an_unusable_start_time_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'Invalid deploy start time'):
            restrict(self.snapshot(), self.root, '2026-11-30 10:00:00')

    def run_cli(self, *arguments):
        return subprocess.run([sys.executable, str(ROOT / 'nfa/migration_bounce.py'), *arguments],
                              text=True, capture_output=True, timeout=30)

    def test_command_line_reports_the_selection_through_its_exit_status(self):
        path = self.snapshot()
        self.result('run-2', 'leaf1')
        done = self.run_cli('--applied-only', str(path), str(self.root), SINCE)
        self.assertEqual((done.returncode, done.stderr), (10, ''))
        self.assertEqual(done.stdout, 'NOT DEPLOYED: leaf2 - ' + NO_RESULT + '; ports not bounced: bond7\n')
        shutil.rmtree(self.root / 'backups')
        done = self.run_cli('--applied-only', str(self.snapshot()), str(self.root), SINCE)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (12, UNKNOWN + '\n', ''))
        done = self.run_cli('--applied-only', str(self.root / 'missing.json'), str(self.root), SINCE)
        self.assertEqual(done.returncode, 1)
        self.assertTrue(done.stdout.startswith(
            'Cannot tell which switches were deployed; no port was bounced: '), done.stdout)

    def test_command_line_still_prepares_the_bounce(self):
        done = self.run_cli(str(self.root), 'plan-1', 'leaf1,localhost')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)[0]['vars']['nfa_bounce_ports'], {'leaf1': ['swp1']})
        done = self.run_cli(str(self.root), 'plan-1', 'leaf9')
        self.assertEqual((done.returncode, done.stdout), (1, ''))
        self.assertEqual(done.stderr, 'Cannot prepare port bounce: No applied migration ports for leaf9\n')


# A deploy that records an applied result for the switches named in DEPLOYED
# and a failed one for those named in FAILED, and a bounce that records what
# it was asked to bounce.
FAKE_PLAYBOOK = '''
import json, os, pathlib, sys, time
if sys.argv[1].endswith('.bounce.json'):
    snapshot = json.loads(pathlib.Path(sys.argv[1]).read_text())
    pathlib.Path(os.environ['BOUNCE_SEEN']).write_text(json.dumps(
        [snapshot[0]['hosts'], snapshot[0]['vars']['nfa_bounce_ports'], snapshot[1]['tasks'][0]['loop']]))
    sys.exit(int(os.environ.get('BOUNCE_RC', '0')))
os.umask(0o077)  # the playbook keeps its run directory and files private
for status, names in (('applied', os.environ['DEPLOYED']), ('failed', os.environ.get('FAILED', ''))):
    for name in names.split():
        run = pathlib.Path('backups/run-1')
        run.mkdir(parents=True, exist_ok=True)
        (run / (name + '-result.json')).write_text(json.dumps({
            'host': name, 'playbook': 'deploy', 'status': status,
            'finished_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}))
        (run / (name + '.yaml')).write_text('- set: {}\\n')
sys.exit(int(os.environ.get('DEPLOY_RC', '0')))
'''


@unittest.skipUnless(shutil.which('flock') and shutil.which('setsid'),
                     'flock and setsid are required for detached jobs')
class BounceAfterDeployTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'ansible-home').mkdir()
        repo = self.root / 'repo'
        repo.mkdir()
        write_plan(repo)
        # leaf2 was applied by an earlier run only; that does not count
        (repo / 'backups/old').mkdir(parents=True)
        (repo / 'backups/old/leaf2-result.json').write_text(json.dumps({
            'host': 'leaf2', 'playbook': 'deploy', 'status': 'applied', 'finished_utc': '2020-01-01T00:00:00Z'}))
        tools = self.root / 'bin'
        tools.mkdir()
        (tools / 'ansible-playbook').write_text(f'#!{sys.executable}\n' + FAKE_PLAYBOOK)
        (tools / 'ansible-playbook').chmod(0o755)
        # No remote task exists in this fake, so skip the recovery wait.
        (tools / 'sleep').write_text('#!/bin/bash\nexit 0\n')
        (tools / 'sleep').chmod(0o755)
        self.seen = self.root / 'bounced.json'
        self.environment = dict(os.environ,
            FABRIC_LOCK_DIR=str(self.root / 'locks'),
            FABRIC_LOCK_GROUP=grp.getgrgid(os.getgid()).gr_name,
            ANSIBLE_HOME=str(self.root / 'ansible-home'),
            NFA_DIR=str(ROOT / 'nfa'),
            ANSIBLE_DIR=str(repo),
            BOUNCE_SEEN=str(self.seen),
            PATH=str(tools) + os.pathsep + os.environ['PATH'])
        self.environment.pop('FABRIC_LOCK_FILE', None)

    def deploy(self, deployed, plan='plan-1', **extra):
        """Runs one detached deploy job to its end; returns (exit code, log)."""
        source = ANSIBLE_LOCK + shell_function(ANSIBLE, 'start_ansible_job')
        source += ('\nacquire_deploy_lock || exit 1\n'
                   'start_ansible_job deploy fake-playbook leaf1,leaf2,localhost ' + plan + '\n')
        started = subprocess.run(['bash', '-c', source], env=dict(self.environment, DEPLOYED=deployed, **extra),
                                 text=True, capture_output=True, timeout=5)
        response = json.loads(started.stdout.strip().splitlines()[-1])
        self.assertTrue(response.get('started'), response)
        state = self.root / 'ansible-home/deploy-jobs'
        rc = state / (response['job_id'] + '.rc')
        deadline = time.monotonic() + 10
        while not rc.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        return rc.read_text().strip(), (state / (response['job_id'] + '.log')).read_text()

    def test_every_switch_deployed_bounces_every_switch(self):
        rc, log = self.deploy('leaf1 leaf2')
        self.assertEqual(rc, '0')
        self.assertEqual(json.loads(self.seen.read_text()),
                         [['leaf1', 'leaf2'], {'leaf1': ['swp1'], 'leaf2': ['bond7']}, ['leaf1', 'leaf2']])
        self.assertIn('=== PORT BOUNCE: remote recovery enabled ===', log)
        self.assertNotIn('NOT DEPLOYED', log)
        self.assertNotIn('Deploy incomplete', log)

    def test_a_switch_the_deploy_skipped_is_not_bounced_and_the_job_fails(self):
        rc, log = self.deploy('leaf1')
        self.assertEqual(rc, '3')
        self.assertEqual(json.loads(self.seen.read_text()), [['leaf1'], {'leaf1': ['swp1']}, ['leaf1']])
        self.assertIn('NOT DEPLOYED: leaf2 - ' + NO_RESULT + '; ports not bounced: bond7\n', log)
        self.assertIn('Deploy incomplete: the switches listed as NOT DEPLOYED above did not get the new config '
                      'and their ports were not bounced. Run Deploy again once they are reachable.\n', log)
        self.assertNotIn('waiting 240s', log)
        self.assertLess(log.index('NOT DEPLOYED'), log.index('=== PORT BOUNCE'))
        self.assertLess(log.index('=== PORT BOUNCE'), log.index('Deploy incomplete'))

    def test_a_playbook_that_records_no_result_is_not_reported_as_skipped_switches(self):
        # The deploy playbook belongs to the project. One that writes no
        # result files applies every switch and exits 0, so the log must not
        # say that the switches did not get the new config.
        rc, log = self.deploy('')
        self.assertEqual(rc, '3')
        self.assertFalse(self.seen.exists(), 'bounce ran without a deploy result')
        self.assertEqual(log, UNKNOWN + '\n')

    def test_no_switch_deployed_runs_no_bounce(self):
        rc, log = self.deploy('', FAILED='leaf1')
        self.assertEqual(rc, '3')
        self.assertFalse(self.seen.exists(), 'bounce ran although no switch was deployed')
        self.assertIn('NOT DEPLOYED: leaf1 - ', log)
        self.assertIn('NOT DEPLOYED: leaf2 - ', log)
        self.assertIn('Deploy incomplete:', log)
        self.assertNotIn('PORT BOUNCE', log)
        self.assertNotIn('waiting 240s', log)

    def test_a_failed_bounce_keeps_its_own_exit_code(self):
        rc, log = self.deploy('leaf1', BOUNCE_RC='2')
        self.assertEqual(rc, '2')
        self.assertIn('waiting 240s', log)
        self.assertIn('Deploy incomplete:', log)

    def test_a_failed_deploy_runs_no_bounce_and_reports_its_exit_code(self):
        rc, log = self.deploy('leaf1 leaf2', DEPLOY_RC='4')
        self.assertEqual(rc, '4')
        self.assertFalse(self.seen.exists())
        self.assertNotIn('NOT DEPLOYED', log)

    def test_the_collector_can_read_the_results_and_nothing_else(self):
        # The job runs as the web server, the Timeline is built by the NFA
        # account, which is in its group.
        for code in ('0', '4'):
            with self.subTest(deploy_rc=code):
                shutil.rmtree(self.root / 'repo/backups/run-1', ignore_errors=True)
                self.assertEqual(self.deploy('leaf1', plan='', FAILED='leaf2', DEPLOY_RC=code)[0], code)
                run = self.root / 'repo/backups/run-1'
                modes = {path.name: oct(path.stat().st_mode & 0o777) for path in (run, *run.iterdir())}
                self.assertEqual(modes, {'run-1': '0o750', 'leaf1-result.json': '0o640',
                                         'leaf2-result.json': '0o640', 'leaf1.yaml': '0o600',
                                         'leaf2.yaml': '0o600'})

    def test_a_folder_of_runs_made_by_the_job_is_open_to_the_nfa_account(self):
        # As private as the first run in it, the Timeline could not read the
        # results, and a deploy in the shell could not add its own.
        shutil.rmtree(self.root / 'repo/backups')
        self.assertEqual(self.deploy('leaf1', plan='')[0], '0')
        self.assertEqual(oct((self.root / 'repo/backups').stat().st_mode & 0o777), '0o770')

    def test_a_deploy_without_bounce_plan_does_not_look_at_deploy_results(self):
        rc, log = self.deploy('', plan='')
        self.assertEqual((rc, log), ('0', ''))
        self.assertFalse(self.seen.exists())


class ReadmeTests(unittest.TestCase):
    """The Fabric Migration section tells an administrator why a deploy with
    bounce ends with exit code 3 and what the deploy playbook has to record."""

    def setUp(self):
        readme = (ROOT / 'README.md').read_text()
        start = readme.index('\n### Fabric Migration\n')
        self.text = ' '.join(readme[start:readme.index('\n### ', start + 1)].split())

    def test_the_bounce_is_described_as_limited_to_switches_the_run_applied(self):
        self.assertIn('only on switches that the same Deploy run applied', self.text)
        self.assertIn('on a `NOT DEPLOYED` line of the job log, its ports are not bounced and the job ends with '
                      'exit code 3', self.text)
        self.assertIn('NOT DEPLOYED: {host} - ', (ROOT / 'nfa/migration_bounce.py').read_text())
        self.assertIn('[ "$rc" -ne 0 ] || rc=3', ANSIBLE)

    def test_the_result_file_the_bounce_depends_on_is_documented(self):
        self.assertIn('`backups/<run>/<host>-result.json` with `host`, `playbook: deploy`, `status: applied` '
                      'and a `finished_utc` (UTC, `YYYY-MM-DDTHH:MM:SSZ`)', self.text)
        # The path is the one the job log names when no result was recorded
        self.assertIn('(backups/<run>/<host>-result.json)', UNKNOWN)
        self.assertIn('Such a project gets no port bounce until its deploy playbook writes the result files.',
                      self.text)


if __name__ == '__main__':
    unittest.main()


class DetachedJobLaunchTests(unittest.TestCase):
    def test_orphan_log_is_not_an_ever_running_job(self):
        with tempfile.TemporaryDirectory() as root:
            log = Path(root) / 'deploy-100.log'
            log.touch()
            script = 'json_response() { echo "$1"; }\n' + shell_function(ANSIBLE, 'deploy_status')
            def status():
                return json.loads(subprocess.check_output(
                    ['bash', '-c', script + '\ndeploy_status deploy-100 0'],
                    env={**os.environ, 'DEPLOY_STATE_DIR':root, 'DEPLOY_LOCK':root+'/project.lock'}, text=True))
            self.assertTrue(status()['running'])
            old = time.time() - 36000
            os.utime(log, (old, old))
            self.assertTrue(status()['done'])
            log.with_suffix('.pid').touch()
            self.assertFalse(status()['success'])
            log.with_suffix('.pid').write_text(str(os.getpid()))
            self.assertTrue(status()['done'])
            self.assertFalse(status()['success'])
            log.with_suffix('.rc').write_text('0')
            self.assertTrue(status()['success'])
