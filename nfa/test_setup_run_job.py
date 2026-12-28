"""Run NFA on the Setup page starts its job from a script file.

The job was a script of twenty commands on the command line of a detached
shell, `nohup setsid bash -c '... trap ... EXIT ...'`. Microsoft Defender for
Endpoint takes that for a trojan and kills the shell: the collection went on,
the page said "NFA run was interrupted", and for two minutes every further
click was refused with "Another run job is already active".

The handler is cut out of setup-api.sh. It starts nothing here: what it would
start is recorded, and the script it stages is run in the foreground.
"""

import ast
from contextlib import nullcontext, redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'html'))
import setup_safety  # noqa: E402

SOURCE = (ROOT / 'html/setup-api.sh').read_text(encoding='utf-8').split(
    "python3 << 'PYTHON'\n", 1)[1].rsplit('\nPYTHON', 1)[0]
JOB = 'a' * 32


def run_handler():
    for node in ast.parse(SOURCE).body:
        if isinstance(node, ast.If) and ast.unparse(node.test) == "action == 'run'":
            return compile(ast.Module(body=[node], type_ignores=[]), 'setup-run', 'exec')
    raise AssertionError('no handler for run')


class RunJobTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix='nfa-run-job.'))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.nfa = self.home / 'nfa'
        self.nfa.mkdir()
        self.state = self.home / '.nfa-state'
        self.state.mkdir()
        self.log = self.nfa / '.run.log'
        self.commands = []
        self.released = []

    def start(self, stage=0):
        """The answer of the handler; `stage` is the exit code of staging the script."""
        def reserve(_state, _kind, log):
            (self.state / 'run.active').mkdir()
            (self.state / 'run.active/job_id').write_text(JOB + '\n')
            (self.state / 'run.active/created').write_text('1\n')
            Path(log).write_text('__NFA_JOB__:%s\n' % JOB)
            return JOB, None

        def run(command, **options):
            self.commands.append(command)
            if command[-2:-1] == ['tee'] and stage == 0:
                Path(command[-1]).write_text(options['input'])
            return subprocess.CompletedProcess(command, stage if 'tee' in command else 0, '', '')

        def popen(command, **_options):
            self.commands.append(command)
            return mock.Mock(wait=mock.Mock(return_value=0))

        names = dict(
            action='run', nfa_dir=str(self.nfa), nfa_user='nfa', json=json, os=mock.Mock(wraps=os), shlex=shlex,
            sys=sys, setup_job_start_guard=nullcontext, reserve_background_job=reserve,
            release_background_job=lambda *job: self.released.append(job),
            subprocess=mock.Mock(run=run, Popen=popen, DEVNULL=subprocess.DEVNULL,
                                 TimeoutExpired=subprocess.TimeoutExpired))
        names['os'].path = mock.Mock(wraps=os.path, expanduser=lambda _user: str(self.home))
        answer = io.StringIO()
        with redirect_stdout(answer), self.assertRaises(SystemExit):
            exec(run_handler(), names)
        return json.loads(answer.getvalue())

    def test_no_command_line_carries_the_script(self):
        self.assertEqual(self.start(), {'success': True, 'message': 'NFA run started', 'job_id': JOB})
        for command in self.commands:
            self.assertNotRegex(' '.join(command), r'\btrap\b|\bflock\b|__NFA_DONE__')
        self.assertIn('/bin/bash %s ' % (self.state / 'run-run.sh'), self.commands[-1][-1])

    def test_the_script_runs_nfa_records_its_end_and_frees_the_job(self):
        self.start()
        script = self.state / 'run-run.sh'
        text, calls = re.subn(r'/usr/local/bin/nfa - ', 'fake_nfa - ', script.read_text())
        self.assertEqual(calls, 1)
        script.write_text('fake_nfa() { cat %s; echo collected; return 3; }\n%s'
                          % (shlex.quote(str(self.state / 'run.pid')), text))
        result = subprocess.run(['bash', str(script)], capture_output=True, text=True, timeout=30)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (3, '', ''))
        lines = self.log.read_text().splitlines()
        self.assertRegex(lines[1], r'^%s [0-9]+( [0-9]+)?$' % JOB)
        self.assertEqual(lines[2:], ['collected', '__NFA_DONE__:3'])
        if shutil.which('flock'):
            self.assertFalse((self.state / 'run.active').exists())
            self.assertFalse((self.state / 'run.pid').exists())

    def test_a_script_that_cannot_be_written_starts_nothing(self):
        self.assertEqual(self.start(stage=1), {'success': False, 'error': 'Could not stage the NFA run script'})
        self.assertEqual(len(self.released), 1)
        self.assertFalse([c for c in self.commands if 'nohup' in ' '.join(c)])

    def test_a_job_that_ends_while_it_is_asked_about_is_not_interrupted(self):
        """The page asks every two seconds, in four steps. The end of a run or
        an update that fell between them was shown as "interrupted"."""
        names = {name: value for node in ast.parse(SOURCE).body for name, value in [(getattr(node, 'name', ''), node)]}
        gone, done = '__NFA_JOB__:%s\ncollected\n' % JOB, '__NFA_JOB__:%s\ncollected\n__NFA_DONE__:0\n' % JOB
        idle = dict(running=False, pid_recorded=False, job_id=JOB, stale_reservation=False)
        for logs, ended, reads in (([gone, done], True, 2), ([gone] * 3, False, 3), ([done], True, 1)):
            with self.subTest(logs=len(logs), ended=ended):
                read = mock.Mock(side_effect=[subprocess.CompletedProcess([], 0, log, '') for log in logs])
                scope = dict(re=re, nfa_user='nfa', subprocess=mock.Mock(run=read),
                             background_job_status=lambda _dir, _kind, raw_done, _id: dict(idle, done=raw_done))
                exec(compile(ast.Module(body=[names['parse_completion_log'], names['follow_job']], type_ignores=[]),
                             'setup-follow', 'exec'), scope)
                display, exit_code, _ok, job, status = scope['follow_job']('/state', 'run', '/log')
                self.assertEqual((display, status['done'], job, read.call_count), ('collected', ended, JOB, reads))
                self.assertEqual(exit_code, 0 if ended else None)

    def test_a_job_killed_before_its_first_line_is_told_from_one_that_starts(self):
        """The look that finds it clears its place and its PID away. The page
        then had neither a log nor a PID, said "Running" and asked for ever."""
        names = {name: value for node in ast.parse(SOURCE).body for name, value in [(getattr(node, 'name', ''), node)]}
        dead = subprocess.Popen(['true'])
        dead.wait()
        self.start()
        self.log.write_text('__NFA_JOB__:%s\n' % JOB)
        (self.state / 'run.last-job').write_text(JOB + '\n')
        (self.state / 'run.pid').write_text('%s %d 1\n' % (JOB, dead.pid))

        def release(*_job):
            shutil.rmtree(self.state / 'run.active', ignore_errors=True)
            (self.state / 'run.pid').unlink(missing_ok=True)
        scope = dict(
            os=os, re=re, time=time, nfa_user='nfa', release_background_job=release,
            subprocess=mock.Mock(run=lambda command, **options: subprocess.run(command[3:], **options)),
            _read_service_file=lambda path: Path(path).read_text() if Path(path).is_file() else None,
            load_setup_safety=lambda: setup_safety)
        exec(compile(ast.Module(body=[names[name] for name in (
            'parse_completion_log', 'background_job_status', 'follow_job')], type_ignores=[]),
            'setup-follow', 'exec'), scope)
        display, _exit_code, _ok, _job, status = scope['follow_job'](str(self.state), 'run', str(self.log))
        self.assertEqual((display, status['done'], status['running'], status['pid_recorded']),
                         ('', False, False, True))
        self.assertFalse((self.state / 'run.active').exists())


if __name__ == '__main__':
    unittest.main()
