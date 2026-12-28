"""In a Docker deployment the update actions put a release into the container.

A container cannot replace its own image. html/setup-api.sh used to refuse
"update" and "update-offline" there, in the words of the page: the image is
replaced on the host, with the steps under Updating in DOCKER.md, and never
with one command pair ("docker load + docker compose up"), which leaves a
container created with `docker run` running on the old image.

The files of NFA in a container can be replaced, though. The two actions now
start that (docker/inplace-update.py): "update" downloads the source archive
the image build publishes and goes the way of "update-offline" from there.
What stands in the way is said before anything is started, and the image is
still sent to the host and the guide.

The pieces are cut out of setup-api.sh and run as inside a container.
"""

import ast
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'html/setup-api.sh').read_text().split(
    "python3 << 'PYTHON'\n", 1)[1].rsplit('\nPYTHON', 1)[0]
TREE = ast.parse(SOURCE)
HOST = 'Update on the host that runs the container, with the steps under Updating in DOCKER.md.'
GUIDE = 'https://github.com/aliaydemir/nfa-src/blob/main/DOCKER.md#updating'
ARCHIVE = 'https://aliaydemir.com/nfa-src.tar.gz'


def handler(action):
    for node in TREE.body:
        if (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
                and isinstance(node.test.left, ast.Name) and node.test.left.id == 'action'
                and ast.literal_eval(node.test.comparators[0]) == action):
            return compile(ast.Module(body=[node], type_ignores=[]), f'setup-{action}', 'exec')
    raise AssertionError(f'no handler for {action}')


def inplace_definitions():
    """The constants and functions of the update from inside a container."""
    wanted = []
    for node in TREE.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id.startswith('INPLACE_')
                for target in node.targets):
            wanted.append(node)
        elif isinstance(node, ast.FunctionDef) and (node.name.startswith('inplace_update_')
                or node.name in ('parse_completion_log', 'follow_job', 'update_web_unhealthy')):
            wanted.append(node)
    return compile(ast.Module(body=wanted, type_ignores=[]), 'setup-inplace', 'exec')


def redirect():
    """The statement that turns a container's online update into a download."""
    for index, node in enumerate(TREE.body):
        if isinstance(node, ast.If) and ast.unparse(node.test) == (
                "action == 'update' and os.path.exists('/.dockerenv')"):
            before = TREE.body[index - 1]
            return compile(ast.Module(body=[before, node], type_ignores=[]), 'setup-redirect', 'exec')
    raise AssertionError('the online update of a container is not turned into a download')


class Inside(unittest.TestCase):
    """A container: its settings directory, mounted or not, and the program."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.nfa_dir = self.base / 'nfa'
        (self.nfa_dir / 'config').mkdir(parents=True)
        self.tool = self.base / 'nfa-inplace-update.py'
        self.tool.write_text('#!/usr/bin/env python3\n')
        self.status = self.base / 'status.json'
        self.mounted = {str(self.nfa_dir / 'config')}

    def namespace(self, **extra):
        namespace = {'os': os, 'json': json, 'sys': sys, 're': re, 'stat': stat,
                     'nfa_dir': str(self.nfa_dir), 'web_root': str(self.base / 'www'),
                     'nfa_user': 'nfa'}
        exec(inplace_definitions(), namespace)
        # The container ends at the directory that stands for it: what is
        # mounted above that on the machine of the test is not the container's.
        namespace.update(INPLACE_TOOL=str(self.tool), INPLACE_STATUS=str(self.status),
                         INPLACE_MOUNTINFO=str(self.base / 'mountinfo'), INPLACE_ROOT=str(self.base))
        namespace.update(extra)
        return namespace

    def container(self):
        exists, ismount = os.path.exists, os.path.ismount
        return (mock.patch('os.path.exists',
                           side_effect=lambda path: path == '/.dockerenv' or exists(path)),
                mock.patch('os.path.ismount',
                           side_effect=lambda path: str(path) in self.mounted or ismount(path)))


class BlockedTests(Inside):
    def blocked(self):
        in_container, mounts = self.container()
        with in_container, mounts:
            return self.namespace()['inplace_update_blocked']()

    def test_a_container_with_its_settings_on_a_volume_can_take_a_release(self):
        self.assertEqual(self.blocked(), '')

    def test_a_container_that_keeps_its_settings_inside_cannot(self):
        self.mounted.clear()
        self.assertEqual(
            self.blocked(),
            'This container keeps its settings inside itself: nothing is mounted on '
            f"{self.nfa_dir / 'config'}. Putting a release in would set them back to those of "
            'the image. Use the steps for a container without volumes under Updating in '
            'DOCKER.md, which carry the settings over.')

    def test_a_volume_on_the_device_of_the_containers_root_counts_as_mounted(self):
        # There the device comparison of os.path.ismount says no; the mount
        # table, which the update program reads, says yes.
        self.mounted.clear()
        config = str(self.nfa_dir / 'config')
        (self.base / 'mountinfo').write_text(
            '36 35 98:0 / / rw - overlay overlay rw\n'
            f'40 36 98:0 /vol/_data {config} rw,relatime - ext4 /dev/sda1 rw\n')
        self.assertEqual(self.blocked(), '')
        # A path that only begins like it is another one.
        (self.base / 'mountinfo').write_text(
            f'40 36 98:0 /vol/_data {config}-old rw,relatime - ext4 /dev/sda1 rw\n')
        self.assertIn('keeps its settings inside itself', self.blocked())

    def test_a_mount_point_with_a_space_is_read_as_the_kernel_writes_it(self):
        self.mounted.clear()
        spaced = self.base / 'with space' / 'nfa'
        (spaced / 'config').mkdir(parents=True)
        self.nfa_dir = spaced
        (self.base / 'mountinfo').write_text(
            '40 36 98:0 /x ' + str(spaced / 'config').replace(' ', '\\040') + ' rw - ext4 /dev/sda1 rw\n')
        self.assertEqual(self.blocked(), '')

    def test_a_tree_that_is_a_volume_as_a_whole_cannot(self):
        # The update replaces the web root and the service tree; one that is a
        # volume itself would lose what else it holds. Named before the settings.
        (self.base / 'www').mkdir()
        for point, tree in ((self.nfa_dir, self.nfa_dir), (self.base / 'www', self.base / 'www')):
            self.mounted = {str(point)}
            self.assertEqual(
                self.blocked(),
                f'{tree} of this container is on a volume of its own (mounted on {point}). '
                'A release put in from inside would replace what that volume holds. ' + HOST)
        # What is mounted above the container is not looked at.
        self.mounted = {str(self.nfa_dir / 'config'), str(self.base), str(self.base.parent)}
        self.assertEqual(self.blocked(), '')

    def test_an_image_from_before_this_update_is_sent_to_the_host(self):
        self.tool.unlink()
        self.assertEqual(self.blocked(),
                         'The image of this container is from before updates from inside it. ' + HOST)

    def test_no_message_names_a_command_pair(self):
        self.mounted.clear()
        messages = [self.blocked()]
        self.tool.unlink()
        messages.append(self.blocked())
        for message in messages:
            for old in ('docker load', 'compose', 'this page'):
                self.assertNotIn(old, message)
        # The section they name is the one the page and the popup link to.
        for page in ('html/setup.html', 'html/index.html'):
            self.assertIn(GUIDE, (ROOT / page).read_text(), page)


class InfoTests(Inside):
    def info(self):
        in_container, mounts = self.container()
        with in_container, mounts:
            return self.namespace()['inplace_update_info']()

    def test_before_any_start_has_written_the_summary(self):
        self.assertEqual(self.info(), {'blocked': '', 'source': ARCHIVE})

    def test_only_an_image_that_lacks_the_tool_needs_host_commands_up_front(self):
        self.mounted.clear()
        self.assertFalse(self.info().get('host_update_required'))
        self.mounted.add(str(self.nfa_dir))
        self.assertFalse(self.info().get('host_update_required'))
        self.tool.unlink()
        self.assertTrue(self.info()['host_update_required'])

    def test_the_summary_of_the_program_is_passed_on(self):
        self.status.write_text(json.dumps({
            'image_version': '0.1.9', 'image_level': 1, 'version': '0.1.10',
            'data_version': '0.1.10', 'behind_data': False,
            'last': {'state': 'active', 'from': '0.1.9', 'to': '0.1.10', 'at': 1796300000}}))
        self.assertEqual(self.info(), {
            'blocked': '', 'source': ARCHIVE, 'image_version': '0.1.9', 'version': '0.1.10',
            'data_version': '0.1.10', 'behind_data': False,
            'last': {'state': 'active', 'from': '0.1.9', 'to': '0.1.10'}})

    def test_a_container_created_again_from_an_older_image_is_reported(self):
        self.status.write_text(json.dumps({
            'image_version': '0.1.9', 'version': '0.1.9', 'data_version': '0.1.10',
            'behind_data': True, 'last': {}}))
        info = self.info()
        self.assertIs(info['behind_data'], True)
        self.assertEqual((info['version'], info['data_version']), ('0.1.9', '0.1.10'))

    def test_a_summary_that_is_not_what_the_program_writes_says_nothing(self):
        for text in ('', '{not json', '[1, 2]', json.dumps({'version': 9, 'last': 'x',
                                                           'behind_data': 'yes'})):
            self.status.write_text(text)
            info = self.info()
            self.assertEqual({key: info[key] for key in ('blocked', 'source')},
                             {'blocked': '', 'source': ARCHIVE})
            self.assertNotIn('version', info)
            self.assertNotIn('last', info)
            self.assertIsNot(info.get('behind_data'), True)

    def test_the_environment_answer_carries_it_only_in_a_container(self):
        for docker in (True, False):
            in_container, mounts = self.container()
            output = io.StringIO()
            namespace = self.namespace(action='env', post_data={})
            exists = os.path.exists
            with mounts, mock.patch(
                    'os.path.exists',
                    side_effect=lambda path: (docker if path == '/.dockerenv' else exists(path))), \
                    redirect_stdout(output), self.assertRaises(SystemExit):
                exec(handler('env'), namespace)
            answer = json.loads(output.getvalue())
            self.assertEqual(answer['docker'], docker)
            if docker:
                self.assertEqual(answer['inplace'], {'blocked': '', 'source': ARCHIVE})
            else:
                self.assertNotIn('inplace', answer)


class UpdateLogTests(Inside):
    def answer(self, error, *, docker=True, done=True, code=3):
        job = 'a' * 32
        log = (f'__NFA_JOB__:{job}\n--- preparing NFA 0.1.70 for this container ---\n'
               f'{error}\n--- preparation finished (exit {code}) ---\n__NFA_DONE__:{code}\n')
        command = mock.Mock()
        command.run.return_value = subprocess.CompletedProcess([], 0, stdout=log)
        status = dict(done=done, running=not done, job_id=job, pid_recorded=False, stale_reservation=False)
        namespace = self.namespace(action='update-log', subprocess=command, cleanup_pending_upload=mock.Mock(),
                                   background_job_status=mock.Mock(return_value=status))
        output = io.StringIO()
        with mock.patch('os.path.exists', return_value=docker), redirect_stdout(output), self.assertRaises(SystemExit):
            exec(handler('update-log'), namespace)
        return json.loads(output.getvalue())['host_update_required']

    def test_real_image_level_and_start_refusals_offer_host_commands(self):
        # Use the actual stage program's messages, including its exit code.
        level = self.base / 'usr/local/share/nfa/image-level'
        level.parent.mkdir(parents=True)
        source = self.base / 'release'
        (source / 'docker').mkdir(parents=True)
        (source / 'VERSION').write_text('0.1.70\n')
        for name in ('app-layout.sh', 'inplace-update.py'):
            (source / 'docker' / name).touch()
        (source / 'docker/IMAGE_LEVEL').write_text('2\n')
        for current, reason in ((None, 'does not say what it holds'), ('1', 'needs a newer image'),
                                ('2', 'begins its start differently')):
            with self.subTest(current=current):
                if current is not None:
                    level.write_text(current)
                result = subprocess.run([sys.executable, ROOT / 'docker/inplace-update.py', 'stage',
                                         '--root', self.base, '--state-dir', self.base / 'state',
                                         '--source', source], text=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertIn(reason, result.stdout)
                self.assertTrue(self.answer(result.stdout.strip(), code=result.returncode))

    def test_unrelated_errors_and_a_saved_refusal_after_host_upgrade_do_not_offer_commands(self):
        error = 'ERROR: NFA 0.1.70 needs a newer image than the one this container was created from. ' + HOST
        self.assertFalse(self.answer(error, docker=False))
        self.assertFalse(self.answer(error, done=False))
        self.assertFalse(self.answer(error, code=1))
        self.assertFalse(self.answer('ERROR: /var/www/html is on a volume of its own. ' + HOST))
        self.assertFalse(self.answer(error + '\nERROR: Not enough room'))
        (self.base / 'www').mkdir()
        version = self.base / 'www/VERSION'
        version.write_text('0.1.69')
        self.assertTrue(self.answer(error))
        version.write_text('0.1.70')
        self.assertFalse(self.answer(error))


class ActionTests(Inside):
    def test_the_online_update_of_a_container_becomes_a_download(self):
        in_container, mounts = self.container()
        namespace = self.namespace(action='update')
        with in_container, mounts:
            exec(redirect(), namespace)
        self.assertEqual(namespace['action'], 'update-offline')
        self.assertEqual(namespace['inplace_download'], ARCHIVE)

    def test_on_a_native_host_the_online_update_stays_what_it_is(self):
        namespace = self.namespace(action='update')
        with mock.patch('os.path.exists', return_value=False):
            exec(redirect(), namespace)
        self.assertEqual(namespace['action'], 'update')
        self.assertEqual(namespace['inplace_download'], '')

    def answer(self, body, **extra):
        cleaned = []
        namespace = self.namespace(**{'action': 'update-offline', 'post_data': body,
                                      'inplace_download': '',
                                      'cleanup_uploaded_tarball': cleaned.append, **extra})
        in_container, mounts = self.container()
        output = io.StringIO()
        with in_container, mounts, redirect_stdout(output), self.assertRaises(SystemExit) as stopped:
            exec(handler('update-offline'), namespace)
        self.assertEqual(stopped.exception.code, 0)
        return json.loads(output.getvalue()), cleaned

    def test_what_stands_in_the_way_is_said_before_anything_starts(self):
        self.mounted.clear()
        answer, cleaned = self.answer({'path': '/tmp/nfa-upload-src.x.tar.gz'})
        self.assertEqual(answer['success'], False)
        self.assertIs(answer['docker'], True)
        self.assertFalse(answer['host_update_required'])
        self.assertIn('This container keeps its settings inside itself', answer['error'])
        # The upload is not left behind.
        self.assertEqual(cleaned, ['/tmp/nfa-upload-src.x.tar.gz'])

    def test_a_download_is_refused_the_same_way(self):
        self.tool.unlink()
        answer, _cleaned = self.answer({}, inplace_download=ARCHIVE)
        self.assertEqual(answer, {'success': False, 'docker': True, 'host_update_required': True,
                                  'error': 'The image of this container is from before updates '
                                           'from inside it. ' + HOST})

    def test_the_actions_no_longer_refuse_every_container(self):
        self.assertNotIn('Docker deployment: update on the host', SOURCE)
        # Past the check, the handler goes on to its other checks.
        answer, _cleaned = self.answer({'path': '/tmp/nfa-upload-src.x.tar.gz', 'backup': 'yes'})
        self.assertEqual(answer, {'success': False, 'error': 'backup must be true or false'})

    def test_the_download_goes_to_the_state_directory_of_the_service_user(self):
        assignment = ("tarball = os.path.join(os.path.expanduser('~' + nfa_user), '.nfa-state', "
                      "'update-download.tar.gz')")
        self.assertIn(assignment, SOURCE)
        # ... which is the one file besides an upload that the runner removes.
        self.assertIn('/tmp/nfa-upload-src.*.tar.gz|"$HOME"/.nfa-state/update-download.tar.gz) '
                      'rm -f -- "$TARBALL" "$TARBALL.sha256";;', SOURCE)


if __name__ == '__main__':
    unittest.main()
