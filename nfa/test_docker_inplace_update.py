"""Setup → Update NFA in a container: docker/inplace-update.py.

A container cannot replace its image. The update puts the files of a newer
release into the container instead: "stage" lays them out beside the running
ones, the next start of the container puts them in place ("boot") before any
service runs, and the end of that start keeps them ("started"). A release
whose first start does not get that far is taken out again by the start
after it.

The tests run the program against a directory that stands for the
container's /: with a web root and a service tree of an older NFA, data in
the directories the guide puts on volumes, something mounted, and programs
of others beside NFA's commands.
"""

import fcntl
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / 'docker' / 'inplace-update.py'
sys.path.insert(0, str(ROOT / 'nfa'))
from test_docker_app_layout import STUBS  # noqa: E402  (the stand-ins for chown, install, stat)

JOB = 'a' * 32
# How the start script of the image begins: down to the end of its update
# hook it belongs to the image, and a release has to begin the same way.
HEAD = '#!/bin/bash\nset -e\n# the update hook of the image\n# ─── update hook ends ───\n'


def load_tool():
    spec = importlib.util.spec_from_file_location('nfa_inplace_update', TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def listing(root):
    """Every path below root with what it is, for comparing two moments."""
    found = {}
    for directory, names, files in os.walk(root):
        for name in names + files:
            path = Path(directory) / name
            relative = str(path.relative_to(root))
            if path.is_symlink():
                found[relative] = ('link', os.readlink(path))
            elif path.is_dir():
                found[relative] = ('dir', stat.S_IMODE(path.stat().st_mode))
            else:
                found[relative] = ('file', path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
    return found


class Container(unittest.TestCase):
    """A directory that stands for the container, and a release to put into it."""

    RUNNING = '0.1.9'
    RELEASE = '9.9.9'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.stubs = self.base / 'stubs'
        self.stubs.mkdir()
        for name, text in STUBS.items():
            (self.stubs / name).write_text(text)
            (self.stubs / name).chmod(0o755)
        self.root = self.base / 'container'
        self.state = self.base / 'state'
        self.log = self.base / 'update.log'
        self.log.write_text(f'__NFA_JOB__:{JOB}\n=== NFA Offline Update ===\n')
        self.mounted = []
        self.build_container()
        self.release = self.build_release(self.base / 'release', self.RELEASE)

    # ── the container ──
    def put(self, relative, text='', mode=None):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if mode is not None:
            path.chmod(mode)
        return path

    def mount(self, relative):
        self.mounted.append(self.root / relative)

    def build_container(self):
        self.put('usr/local/share/nfa/image-level', '1\n')
        self.put('usr/local/share/nfa/image-version', f'{self.RUNNING}\n')
        # The web root of the running NFA.
        self.put('var/www/html/VERSION', f'{self.RUNNING}\n')
        self.put('var/www/html/index.html', 'old page\n')
        self.put('var/www/html/gone-in-the-release.html', 'old only\n')
        self.put('var/www/html/css/js-yaml.min.js', '// js-yaml of the image\n')
        self.put('var/www/html/monaco/vs/loader.js', '// monaco of the image\n')
        self.put('var/www/html/device-cache.json', '{"leaf-01": {}}\n')
        self.put('var/www/html/configs/leaf-01.txt', 'a saved config\n')
        self.put('var/www/html/hstr/history.json', '[1]\n')
        self.put('var/www/html/generated_config_folder/leaf-01.yaml', 'generated\n')
        self.put('var/www/html/provision-uploads/onie.bin', 'image\n')
        # The service tree: programs, data, settings on a volume.
        self.put('home/nfa/nfa/monitor.sh', '#!/bin/bash\n# old\n', 0o755)
        self.put('home/nfa/nfa/retired.py', '# old only\n')
        self.put('home/nfa/nfa/monitor-results/fabric-tables/leaf-01.json', '{"data": 1}\n')
        self.put('home/nfa/nfa/lldp-results/lldp.ini', 'lldp\n')
        self.put('home/nfa/nfa/alert-states/leaf-01.state', 'ok\n')
        self.put('home/nfa/nfa/system-config/nfa.conf', 'NFA_DIR=/home/nfa/nfa\n')
        self.put('home/nfa/nfa/config/devices.yaml', 'devices:\n  192.0.2.1: leaf-01\n')
        self.mount('home/nfa/nfa/config')
        (self.root / 'home/nfa/nfa/devices.yaml').symlink_to('/home/nfa/nfa/config/devices.yaml')
        # One file mounted on its own, deep in the tree.
        self.put('home/nfa/nfa/sw-base/site/motd', 'the site banner\n')
        self.mount('home/nfa/nfa/sw-base/site/motd')
        self.put('home/nfa/nfa/sw-base/old-base.sh', '# old only\n')
        # Commands: NFA's and those of others.
        self.put('usr/local/bin/nfa', '#!/bin/bash\n# old nfa\n', 0o755)
        self.put('usr/local/bin/curl', '#!/bin/sh\n# old curl wrapper\n', 0o755)
        self.put('usr/local/bin/ansible', '#!/usr/bin/python3\n# not ours\n', 0o755)
        self.put('usr/local/libexec/nfa-backup-import.py', '# old helper\n', 0o755)
        self.put('etc/nginx/sites-available/nfa', 'server { listen 8080; }\n')
        self.put('docker-entrypoint.sh', HEAD + 'echo old start\n', 0o755)
        # Somewhere a link of the web root points to; nothing of it may go.
        self.put('srv/shared/keep.txt', 'outside the trees\n')
        (self.root / 'var/www/html/shared').symlink_to(self.root / 'srv/shared')

    def build_release(self, source, version, *, level='1\n'):
        for name in ('html/css', 'nfa/sw-base', 'bin', 'docker', 'etc/nginx/sites-available'):
            (source / name).mkdir(parents=True)
        (source / 'VERSION').write_text(f'{version}\n')
        (source / 'README.md').write_text('# new readme\n')
        (source / 'DOCKER.md').write_text('# new docker guide\n')
        (source / 'CHANGELOG.md').write_text('# new changelog\n')
        (source / 'install.sh').write_text('#!/bin/bash\n# new installer\n')
        (source / 'html/index.html').write_text('new page\n')
        (source / 'html/new-in-the-release.html').write_text('new only\n')
        (source / 'html/setup_safety.py').write_text('# new safety\n')
        (source / 'bin/nfa').write_text('#!/bin/bash\n# new nfa\n')
        (source / 'bin/nfa-new-command').write_text('#!/bin/bash\n# new only\n')
        (source / 'etc/nginx/sites-available/nfa').write_text('server { listen 80; }\n')
        (source / 'nfa/monitor.sh').write_text('#!/bin/bash\n# new\n')
        (source / 'nfa/sw-base/new-base.sh').write_text('# new only\n')
        for name in ('backup_import.py', 'auth_users.py', 'config_provenance.py',
                     'notifications.yaml', 'topology.dot', 'topology_config.yaml'):
            (source / 'nfa' / name).write_text(f'# new {name}\n')
        (source / 'nfa/devices.yaml').write_text(
            'defaults:\n  username: cumulus\ndevices:\n  192.0.2.9: sample-01\n')
        (source / 'docker/docker-entrypoint.sh').write_text(HEAD + 'echo new start\n')
        for name in ('nfa-vrf', 'curl-vrf', 'nfa-netagent-service'):
            (source / 'docker' / name).write_text(f'#!/bin/sh\n# new {name}\n')
        (source / 'docker/IMAGE_LEVEL').write_text(level)
        (source / 'docker/app-layout.sh').write_bytes((ROOT / 'docker/app-layout.sh').read_bytes())
        (source / 'docker/inplace-update.py').write_bytes(TOOL.read_bytes())
        return source

    # ── the program ──
    def tool(self, command, *arguments, tool=TOOL):
        mountinfo = self.base / 'mountinfo'
        mountinfo.write_text(''.join(
            f'36 35 98:0 / {str(path).replace(" ", chr(92) + "040")} rw,noatime - ext4 /dev/x rw\n'
            for path in [Path('/')] + self.mounted))
        env = dict(os.environ, PATH=f'{self.stubs}{os.pathsep}{os.environ["PATH"]}',
                   NFA_INPLACE_MOUNTINFO=str(mountinfo))
        return subprocess.run(
            [sys.executable, str(tool), command, '--root', str(self.root),
             '--state-dir', str(self.state), *arguments],
            capture_output=True, text=True, env=env, timeout=300)

    def stage(self, release=None):
        return self.tool('stage', '--source', str(release or self.release),
                         '--log', str(self.log), '--job', JOB)

    def boot(self):
        """As the start script does it: with the program the release brought."""
        return self.tool('boot', tool=self.state / 'tool.py')

    def read_state(self):
        return json.loads((self.state / 'state.json').read_text())

    def status(self):
        return json.loads((self.state / 'status.json').read_text())

    def version(self):
        return (self.root / 'var/www/html/VERSION').read_text().strip()


class StageTest(Container):
    def test_a_late_start_check_cannot_remove_a_release_being_prepared(self):
        # nginx is already answering. Its first successful background check
        # arrives just as stage has copied tool.py but has not marked it ready.
        program = load_tool()
        common = ['--root', str(self.root), '--state-dir', str(self.state)]
        args = [str(TOOL), 'stage', *common, '--source', str(self.release)]
        started = [str(TOOL), 'started', *common]
        flock = fcntl.flock

        def finish_start():
            self.assertEqual(self.read_state()['state'], 'preparing')
            self.assertTrue((self.state / 'tool.py').exists())
            # Try once instead of waiting for the very call we interrupted.
            with mock.patch.object(sys, 'argv', started), mock.patch.object(
                    fcntl, 'flock', lambda fd, op: flock(fd, op | fcntl.LOCK_NB)):
                with self.assertRaises(BlockingIOError):
                    program.main()

        with mock.patch.object(sys, 'argv', args), mock.patch.object(
                program, 'mount_points', return_value=set(map(str, self.mounted))), \
                mock.patch.dict(os.environ, PATH=f'{self.stubs}{os.pathsep}{os.environ["PATH"]}'), \
                mock.patch.object(os, 'sync', side_effect=finish_start) as sync:
            self.assertEqual(program.main(), 0)
            sync.assert_called_once()
        self.assertEqual(self.tool('started').returncode, 0)
        self.assertEqual(self.status()['last']['state'], 'pending')
        self.assertEqual(self.boot().returncode, 10)
        self.assertEqual(self.version(), self.RELEASE)

    def test_a_release_is_prepared_beside_the_running_nfa(self):
        before = listing(self.root)
        result = self.stage()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # Nothing of the running NFA is touched before the container starts again.
        self.assertEqual(listing(self.root), before)
        self.assertEqual(self.read_state(), {
            'state': 'pending', 'from': '0.1.9', 'to': '9.9.9', 'log': str(self.log),
            'job': JOB, 'at': self.read_state()['at']})
        staged = self.state / 'pending/root'
        self.assertEqual((staged / 'var/www/html/VERSION').read_text(), '9.9.9\n')
        self.assertEqual((staged / 'var/www/html/monaco/vs/loader.js').read_text(),
                         '// monaco of the image\n')
        self.assertEqual((self.state / 'tool.py').read_bytes(), TOOL.read_bytes())
        self.assertIn('NFA 9.9.9 is prepared; it is put in place when the container starts again',
                      result.stdout)

    def test_only_the_summary_of_the_state_can_be_read_by_the_web_server(self):
        self.stage()
        mode = lambda name: stat.S_IMODE((self.state / name).stat().st_mode)  # noqa: E731
        self.assertEqual(mode('status.json'), 0o644)
        self.assertEqual(mode('state.json'), 0o600)
        self.assertEqual(mode('pending'), 0o700)
        self.assertEqual(mode('tool.py'), 0o700)
        self.assertEqual(self.status(), {
            'image_version': '0.1.9', 'image_level': 1, 'version': '0.1.9', 'data_version': '',
            'behind_data': False,
            'last': {'state': 'pending', 'from': '0.1.9', 'to': '9.9.9',
                     'at': self.read_state()['at']}})

    def refused(self, result, *words):
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        for word in words:
            self.assertIn(word, result.stdout)
        self.assertFalse((self.state / 'pending').exists())
        self.assertFalse((self.state / 'tool.py').exists())

    def test_a_release_that_needs_a_newer_image_is_refused(self):
        before = listing(self.root)
        release = self.build_release(self.base / 'needs-image', '9.9.9', level='2\n')
        self.refused(self.stage(release),
                     'ERROR: NFA 9.9.9 needs a newer image than the one this container was created '
                     'from (image level 2, this image has 1).',
                     'Update on the host that runs the container, with the steps under Updating '
                     'in DOCKER.md.')
        self.assertEqual(listing(self.root), before)
        self.assertFalse((self.state / 'state.json').exists())

    def test_an_older_release_is_refused(self):
        release = self.build_release(self.base / 'older', '0.1.8')
        self.refused(self.stage(release), 'NFA 0.1.8 is older than NFA 0.1.9, which is running.',
                     'create the container again on the host')

    def test_the_running_version_can_be_put_in_again(self):
        release = self.build_release(self.base / 'same', '0.1.9')
        self.assertEqual(self.stage(release).returncode, 0)
        self.assertEqual(self.read_state()['to'], '0.1.9')

    def test_a_release_from_before_this_update_is_refused(self):
        for missing in ('docker/app-layout.sh', 'docker/inplace-update.py', 'docker/IMAGE_LEVEL'):
            release = self.build_release(self.base / missing.replace('/', '-'), '9.9.9')
            (release / missing).unlink()
            self.refused(self.stage(release),
                         f'NFA 9.9.9 is from before updates from inside a container: the archive '
                         f'has no {missing}.')

    def test_what_is_not_a_release_is_refused(self):
        release = self.build_release(self.base / 'no-version', '9.9.9')
        (release / 'VERSION').write_text('latest\n')
        self.refused(self.stage(release), 'The archive is not an NFA release')

    def test_a_container_that_keeps_its_settings_inside_is_refused(self):
        self.mounted = [path for path in self.mounted if path.name != 'config']
        before = listing(self.root)
        self.refused(self.stage(),
                     'This container keeps its settings inside itself: nothing is mounted on '
                     '/home/nfa/nfa/config.',
                     'steps for a container without volumes under Updating in DOCKER.md')
        self.assertEqual(listing(self.root), before)

    def test_a_tree_that_is_on_a_volume_of_its_own_is_refused(self):
        # The guide mounts directories inside the two trees. A tree that is a
        # volume as a whole belongs to that volume: replacing it would remove
        # what else the volume holds, on a bind mount files of the host.
        for mounted, tree in (('var/www/html', 'var/www/html'), ('home/nfa/nfa', 'home/nfa/nfa'),
                              ('home/nfa', 'home/nfa/nfa'), ('var', 'var/www/html')):
            with self.subTest(mounted=mounted):
                kept = list(self.mounted)
                self.mount(mounted)
                self.put('var/www/html/site-local.txt', 'not part of any release\n')
                before = listing(self.root)
                self.refused(self.stage(),
                             f'/{tree} of this container is on a volume of its own (mounted on '
                             f'/{mounted}). A release put in from inside would replace what that '
                             'volume holds.',
                             'Update on the host that runs the container')
                self.assertEqual(listing(self.root), before)
                self.assertFalse((self.state / 'pending').exists())
                self.mounted = kept

    def test_parent_volumes_of_individual_files_block_preparation(self):
        for path in ('usr/local', 'usr/local/bin', 'usr/local/libexec', 'etc/nginx'):
            with self.subTest(path=path):
                self.mount(path)
                self.refused(self.stage(), 'mounted on /' + path)
                self.mounted.pop()

    def test_a_tree_on_a_volume_is_named_before_the_settings_are(self):
        # Its settings are on that volume; "keeps its settings inside itself" would be wrong.
        self.mounted = [self.root / 'home/nfa/nfa']
        self.refused(self.stage(), '/home/nfa/nfa of this container is on a volume of its own')
        self.assertNotIn('keeps its settings inside itself', self.stage().stdout)

    def test_an_image_that_does_not_say_its_level_is_refused(self):
        (self.root / 'usr/local/share/nfa/image-level').unlink()
        self.refused(self.stage(), 'The image of this container does not say what it holds')

    def test_a_release_that_begins_its_start_differently_is_refused(self):
        # Taking a release out again is done by the first lines of the start
        # script; a release has to run the ones this image has.
        before = listing(self.root)
        for name, text in (('other-hook', HEAD.replace('# the update hook', '# another hook')),
                           ('no-hook', '#!/bin/bash\nset -e\n'),
                           ('lines-before', HEAD.replace('set -e\n', 'set -e\nexit 1\n'))):
            release = self.build_release(self.base / name, '9.9.9')
            (release / 'docker/docker-entrypoint.sh').write_text(text + 'echo new start\n')
            self.refused(self.stage(release),
                         'ERROR: NFA 9.9.9 begins its start differently from the image of this '
                         'container',
                         'Update on the host that runs the container')
        self.assertEqual(listing(self.root), before)

    def test_an_image_without_the_hook_takes_no_release(self):
        self.put('docker-entrypoint.sh', '#!/bin/bash\necho old start\n', 0o755)
        (self.release / 'docker/docker-entrypoint.sh').write_text('#!/bin/bash\necho new start\n')
        self.refused(self.stage(), 'begins its start differently from the image of this container')

    def test_what_follows_the_hook_is_the_releases_to_change(self):
        (self.release / 'docker/docker-entrypoint.sh').write_text(
            HEAD + '# a start that is all different\nexec nginx\n')
        self.assertEqual(self.stage().returncode, 0)

    def test_a_release_whose_start_script_does_not_parse_is_not_prepared(self):
        (self.release / 'docker/docker-entrypoint.sh').write_text(HEAD + 'if true; then\n')
        before = listing(self.root)
        self.refused(self.stage(), 'NFA 9.9.9 was not prepared: its start script does not parse',
                     'Nothing was changed.')
        self.assertEqual(listing(self.root), before)
        # The Update step shows why, until the next update.
        state = self.read_state()
        self.assertEqual(state['state'], 'failed')
        self.assertTrue(state['reason'].startswith(
            'NFA 9.9.9 was not prepared: its start script does not parse'))
        self.assertEqual(self.status()['last']['reason'], state['reason'])
        # The next start has nothing to put in place.
        self.assertEqual(self.tool('started').returncode, 0)
        self.assertEqual(listing(self.root), {
            **before, 'home/nfa/nfa/system-config/.nfa-version': ('file', b'0.1.9\n', 0o644)})

    def test_a_release_whose_files_cannot_be_laid_out_is_not_prepared(self):
        (self.release / 'nfa/topology.dot').unlink()
        self.refused(self.stage(), 'NFA 9.9.9 was not prepared: laying out its files failed')

    def test_a_second_release_takes_the_place_of_one_that_is_waiting(self):
        self.assertEqual(self.stage().returncode, 0)
        newer = self.build_release(self.base / 'newer', '10.0.0')
        self.assertEqual(self.stage(newer).returncode, 0)
        self.assertEqual(self.read_state()['to'], '10.0.0')
        self.assertEqual((self.state / 'pending/root/var/www/html/VERSION').read_text(), '10.0.0\n')

    def test_no_release_is_prepared_while_one_is_being_started(self):
        self.stage()
        self.assertEqual(self.boot().returncode, 10)
        self.assertEqual(self.read_state()['state'], 'started')
        newer = self.build_release(self.base / 'newer', '10.0.0')
        result = self.stage(newer)
        self.assertEqual(result.returncode, 3)
        self.assertIn('NFA 9.9.9 is being put in place.', result.stdout)
        self.assertEqual(self.read_state()['to'], '9.9.9')


class BootTest(Container):
    def setUp(self):
        super().setUp()
        self.before = listing(self.root)
        self.assertEqual(self.stage().returncode, 0)

    def test_the_release_is_put_in_place_before_the_container_starts(self):
        result = self.boot()
        self.assertEqual(result.returncode, 10, result.stdout + result.stderr)
        self.assertEqual(self.version(), '9.9.9')
        web = self.root / 'var/www/html'
        self.assertEqual((web / 'index.html').read_text(), 'new page\n')
        self.assertTrue((web / 'new-in-the-release.html').exists())
        # What the release no longer has is gone, as in a container of its image.
        self.assertFalse((web / 'gone-in-the-release.html').exists())
        self.assertFalse((self.root / 'home/nfa/nfa/retired.py').exists())
        self.assertFalse((self.root / 'home/nfa/nfa/sw-base/old-base.sh').exists())
        self.assertTrue((self.root / 'home/nfa/nfa/sw-base/new-base.sh').exists())
        # The caches start empty, the editor of the image is still there.
        self.assertEqual((web / 'device-cache.json').read_text(), '{}\n')
        self.assertEqual((web / 'monaco/vs/loader.js').read_text(), '// monaco of the image\n')
        self.assertEqual((self.root / 'docker-entrypoint.sh').read_text(), HEAD + 'echo new start\n')
        self.assertTrue(os.access(self.root / 'docker-entrypoint.sh', os.X_OK))
        self.assertEqual((self.root / 'etc/nginx/sites-available/nfa').read_text(),
                         'server { listen 80; }\n')
        self.assertEqual(self.read_state()['state'], 'started')
        self.assertIn('--- NFA 9.9.9 is in place; starting it ---', self.log.read_text())
        self.assertNotIn('__NFA_DONE__', self.log.read_text())

    def test_data_and_what_is_mounted_stay_as_they_are(self):
        self.boot()
        for relative in ('var/www/html/configs/leaf-01.txt', 'var/www/html/hstr/history.json',
                         'var/www/html/generated_config_folder/leaf-01.yaml',
                         'var/www/html/provision-uploads/onie.bin',
                         'home/nfa/nfa/monitor-results/fabric-tables/leaf-01.json',
                         'home/nfa/nfa/lldp-results/lldp.ini',
                         'home/nfa/nfa/alert-states/leaf-01.state',
                         'home/nfa/nfa/system-config/nfa.conf',
                         'home/nfa/nfa/config/devices.yaml',
                         'home/nfa/nfa/sw-base/site/motd'):
            self.assertEqual(self.before[relative], listing(self.root)[relative], relative)
        # The inventory is the empty one of the image again: the start script
        # links it to the volume, as it does in a container of the new image.
        inventory = self.root / 'home/nfa/nfa/devices.yaml'
        self.assertFalse(inventory.is_symlink())
        self.assertTrue(inventory.read_text().endswith('devices: {}\n'))

    def test_what_a_link_points_to_is_not_followed(self):
        self.boot()
        self.assertEqual((self.root / 'srv/shared/keep.txt').read_text(), 'outside the trees\n')
        self.assertFalse((self.root / 'var/www/html/shared').exists())

    def test_standalone_assets_refresh_survives_update_and_rollback(self):
        previous = self.put('home/nfa/nfa/monitor-results/.pipeline-inputs/assets.ini', 'old\n')
        identities = self.put('var/www/html/device-cache.json', '{"leaf-01":{"mac":"02:00:00:00:00:11"}}\n')
        reports = [self.put(path, 'new\n')
                   for path in ('home/nfa/nfa/assets.ini', 'var/www/html/assets.ini')]
        for operation in ('update', 'rollback'):
            with self.subTest(operation=operation):
                self.assertEqual(self.boot().returncode, 10)
                self.assertEqual(previous.read_text(), 'old\n')
                self.assertEqual(json.loads(identities.read_text())['leaf-01']['mac'], '02:00:00:00:00:11')
                for path in reports:
                    self.assertEqual(path.read_text(), 'new\n')

    def test_completed_run_log_stays_with_its_job_id(self):
        record = self.put('home/nfa/.nfa-state/run.last-job', JOB + '\n')
        done = '__NFA_JOB__:' + JOB + '\nDone.\n__NFA_DONE__:0\n'
        log = self.put('home/nfa/nfa/.run.log', done)
        self.assertEqual(self.boot().returncode, 10)
        self.assertEqual(self.tool('started').returncode, 0)
        self.assertEqual(log.read_text(), done)
        self.assertEqual(record.read_text().strip(), JOB)

    def test_fabric_scan_pending_marks_survive_update_and_rollback(self):
        previous = {'timestamp': 1700000000000, 'pendingDevices': ['tor1']}
        cache = self.put('var/www/html/fabric-scan-cache.json', json.dumps(previous))
        for operation in ('update', 'rollback'):
            with self.subTest(operation=operation):
                self.assertEqual(self.boot().returncode, 10)
                self.assertEqual(json.loads(cache.read_text()), previous)

    def test_completed_requests_of_an_older_daemon_survive_update_and_rollback(self):
        marks = [self.put(f'home/nfa/nfa/.last_{name}_trigger_check', '1796540000.555\n')
                 for name in ('monitor', 'configs', 'transceiver')]
        retries = [self.put(f'home/nfa/nfa/.last_{name}_trigger_check.retry', '1796540000.556 2\n')
                   for name in ('monitor', 'configs')]
        for operation in ('update', 'rollback'):
            with self.subTest(operation=operation):
                self.assertEqual(self.boot().returncode, 10)
                for mark in marks:
                    self.assertEqual(mark.read_text(), '1796540000.555\n')
                for retry in retries:
                    self.assertEqual(retry.read_text(), '1796540000.556 2\n')

    def test_a_pipe_left_by_a_process_does_not_stop_the_update(self):
        os.mkfifo(self.root / 'home/nfa/nfa/console.pipe')
        result = self.boot()
        self.assertEqual(result.returncode, 10, result.stdout + result.stderr)
        self.assertEqual(self.version(), '9.9.9')
        self.assertFalse((self.root / 'home/nfa/nfa/console.pipe').exists())
        # Taken out again, the release leaves everything but the pipe as it was.
        self.assertEqual(self.boot().returncode, 10)
        self.assertEqual(listing(self.root), self.before)

    def test_the_commands_of_others_stay_and_nfas_are_replaced(self):
        self.boot()
        commands = self.root / 'usr/local/bin'
        self.assertEqual((commands / 'ansible').read_text(), '#!/usr/bin/python3\n# not ours\n')
        self.assertEqual((commands / 'nfa').read_text(), '#!/bin/bash\n# new nfa\n')
        self.assertEqual((commands / 'curl').read_text(), '#!/bin/sh\n# new curl-vrf\n')
        self.assertTrue((commands / 'nfa-new-command').exists())
        self.assertEqual((self.root / 'usr/local/libexec/nfa-backup-import.py').read_text(),
                         '# new backup_import.py\n')
        # What says which image this is, is not the release's to change.
        self.assertEqual((self.root / 'usr/local/share/nfa/image-version').read_text(), '0.1.9\n')

    def test_the_start_that_reaches_the_web_server_keeps_the_release(self):
        self.boot()
        result = self.tool('started')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.read_state()['state'], 'active')
        log = self.log.read_text()
        self.assertTrue(log.endswith('--- NFA 9.9.9 is running ---\n__NFA_DONE__:0\n'), log)
        self.assertEqual(log.count('__NFA_JOB__'), 1)
        for name in ('pending', 'previous', 'tool.py'):
            self.assertFalse((self.state / name).exists(), name)
        self.assertEqual((self.root / 'home/nfa/nfa/system-config/.nfa-version').read_text(),
                         '9.9.9\n')
        status = self.status()
        self.assertEqual((status['version'], status['data_version'], status['behind_data'],
                          status['image_version']), ('9.9.9', '9.9.9', False, '0.1.9'))
        self.assertEqual(status['last']['state'], 'active')
        # A later start has nothing to do and changes nothing.
        after = listing(self.root)
        self.assertEqual(self.tool('started').returncode, 0)
        self.assertEqual(listing(self.root), after)
        self.assertEqual(self.log.read_text(), log)

    def test_setup_waits_for_the_end_of_a_job_that_took_long(self):
        """Setup calls a job without a process interrupted when its place is
        two minutes old. The web server is back for two seconds before the
        end is written: a page that asked then showed a failed update."""
        place = self.base / 'update.active'
        waiting = (self.state / 'state.json').read_text()
        for job, link, renewed in ((JOB, False, True), ('b' * 32, False, False), (JOB, True, False)):
            # Not the place of another job, nor through a link of the service account.
            with self.subTest(job=job[0], link=link):
                folder = self.base / 'elsewhere' if link else place
                folder.mkdir()
                (folder / 'job_id').write_text(job + '\n')
                (folder / 'created').write_text('1700000000\n')
                if link:
                    place.symlink_to(folder)
                (self.state / 'state.json').write_text(waiting)
                self.assertEqual(self.boot().returncode, 10)
                self.assertEqual(self.tool('renew').returncode, 0)
                age = time.time() - int((folder / 'created').read_text())
                self.assertEqual(age < 60, renewed)
                if not link:
                    shutil.rmtree(place)

    def test_a_release_that_does_not_start_is_taken_out_by_the_next_start(self):
        self.assertEqual(self.boot().returncode, 10)
        self.assertEqual(self.version(), '9.9.9')
        # The container went down before "started": its next start.
        result = self.boot()
        self.assertEqual(result.returncode, 10, result.stdout + result.stderr)
        self.assertEqual(listing(self.root), self.before)
        state = self.read_state()
        self.assertEqual(state['state'], 'failed')
        self.assertEqual(state['reason'],
                         'NFA 9.9.9 did not get as far as its web server when it was started; '
                         'NFA 0.1.9 was put back.')
        self.assertTrue(self.log.read_text().endswith(f"--- {state['reason']} ---\n__NFA_DONE__:1\n"))
        for name in ('pending', 'previous', 'tool.py'):
            self.assertFalse((self.state / name).exists(), name)
        # The start of the old release then finds nothing waiting.
        self.assertEqual(self.tool('started').returncode, 0)
        self.assertEqual(self.read_state()['state'], 'failed')
        self.assertEqual(self.status()['last']['reason'], state['reason'])
        self.assertEqual(listing(self.root), {
            **self.before,
            'home/nfa/nfa/system-config/.nfa-version': ('file', b'0.1.9\n', 0o644)})

    def test_a_release_that_cannot_be_put_in_place_leaves_the_old_one(self):
        # A directory that holds something mounted where the release has a file.
        self.put('var/www/html/new-in-the-release.html/held', 'mounted\n')
        self.mount('var/www/html/new-in-the-release.html/held')
        before = listing(self.root)
        result = self.boot()
        self.assertEqual(result.returncode, 10, result.stdout + result.stderr)
        self.assertEqual(listing(self.root), before)
        state = self.read_state()
        self.assertEqual(state['state'], 'failed')
        self.assertIn('NFA 9.9.9 could not be put in place (a directory is in the way:', state['reason'])
        self.assertTrue(state['reason'].endswith('NFA 0.1.9 stays.'))
        self.assertIn('__NFA_DONE__:1', self.log.read_text())

    def test_a_release_prepared_by_a_program_that_did_not_ask_is_not_put_onto_a_volume(self):
        # Prepared by the program of an earlier image, which accepted a web
        # root that is a volume. The start asks again before it changes a file.
        self.put('var/www/html/site-local.txt', 'not part of any release\n')
        self.mount('var/www/html')
        before = listing(self.root)
        result = self.boot()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(listing(self.root), before)
        state = self.read_state()
        self.assertEqual(state['state'], 'failed')
        self.assertEqual(state['reason'],
                         'NFA 9.9.9 could not be put in place (/var/www/html is on a volume of its '
                         'own, mounted on /var/www/html); NFA 0.1.9 stays.')
        self.assertFalse((self.state / 'pending').exists())

    def test_one_missing_backup_marker_blocks_start_until_repaired(self):
        self.assertEqual(self.boot().returncode, 10)
        marker = self.state / 'previous/complete'
        marker.unlink()
        self.assertEqual(self.boot().returncode, 1)
        self.assertTrue(self.read_state()['restoring'])
        self.assertTrue((self.state / 'previous/root/usr/local/bin/nfa').exists())
        marker.write_text('complete\n')
        self.assertEqual(self.boot().returncode, 10)
        self.assertEqual(listing(self.root), self.before)

    def test_a_release_whose_prepared_files_are_gone_changes_nothing(self):
        import shutil
        shutil.rmtree(self.state / 'pending')
        result = self.boot()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(listing(self.root), self.before)
        self.assertEqual(self.read_state()['state'], 'failed')
        self.assertIn('its prepared files are gone', self.read_state()['reason'])

    def test_incomplete_or_altered_stage_is_rejected_before_application(self):
        stage = self.state / 'pending/root'
        for action in ('missing', 'changed', 'added', 'link', 'lost_manifest'):
            with self.subTest(action=action):
                if action != 'missing':
                    self.assertEqual(self.stage().returncode, 0)
                if action == 'missing':
                    (stage / 'usr/local/bin/nfa').unlink()
                elif action == 'changed':
                    (stage / 'var/www/html/index.html').write_text('changed\n')
                elif action == 'added':
                    (stage / 'usr/local/libexec/another-tool').touch()
                elif action == 'link':
                    link = stage / 'home/nfa/nfa/topology.dot'
                    link.unlink()
                    link.symlink_to('/other')
                else:
                    (stage.parent / 'manifest.json').unlink()
                self.assertEqual(self.boot().returncode, 0)
                self.assertEqual(listing(self.root), self.before)
                self.assertEqual(self.read_state()['state'], 'failed')

    def test_missing_rollback_file_keeps_tree_and_backup_until_repaired(self):
        self.assertEqual(self.boot().returncode, 10)
        active = listing(self.root)
        backup = self.state / 'previous/root/usr/local/bin/nfa'
        parked = self.state / 'detached'
        backup.rename(parked)
        self.assertEqual(self.boot().returncode, 1)
        self.assertTrue(self.read_state()['restoring'])
        self.assertTrue((self.state / 'previous/complete').exists())
        self.assertEqual(listing(self.root), active)
        parked.rename(backup)
        self.assertEqual(self.boot().returncode, 10)
        self.assertEqual(listing(self.root), self.before)

    def test_putting_in_place_that_was_cut_short_is_done_again(self):
        tool = load_tool()
        deployment = tool.Deployment(str(self.root), str(self.state),
                                     mounts={str(path) for path in self.mounted})
        tool.keep_previous(deployment)
        deployment.write_state(dict(deployment.state(), state='applying'))
        # As if the power went after the first tree and half of the second.
        tool.clear_tree(deployment, deployment.live('var/www/html'), 'var/www/html')
        (self.root / 'home/nfa/nfa/monitor.sh').unlink()
        result = self.boot()
        self.assertEqual(result.returncode, 10, result.stdout + result.stderr)
        self.assertEqual(self.read_state()['state'], 'started')
        self.assertEqual(self.version(), '9.9.9')
        self.assertEqual((self.root / 'home/nfa/nfa/monitor.sh').read_text(), '#!/bin/bash\n# new\n')
        # ... and it can still be taken out again as a whole.
        self.assertEqual(self.boot().returncode, 10)
        self.assertEqual(listing(self.root), self.before)

    def test_callbacks_do_not_complete_a_later_rejected_job(self):
        newer = self.build_release(self.base / 'rejected', '10.0.0', level='2\n')
        job = 'b' * 32
        self.log.write_text(f'__NFA_JOB__:{job}\n')
        result = self.tool('stage', '--source', str(newer), '--log', str(self.log), '--job', job)
        self.assertEqual(result.returncode, 3)
        with self.log.open('a') as stream:
            stream.write(result.stdout + '__NFA_DONE__:3\n')
        rejected = self.log.read_bytes()
        self.assertEqual(self.boot().returncode, 10)
        self.assertEqual(self.tool('started').returncode, 0)
        self.assertEqual(self.read_state()['state'], 'active')
        self.assertEqual(self.log.read_bytes(), rejected)

    def test_without_an_update_the_start_changes_nothing(self):
        (self.state / 'state.json').unlink()
        result = self.boot()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(listing(self.root), self.before)


class CutShortTest(Container):
    """The power goes, or the container is stopped, while the program works.
    What the next start finds must never be half of something that a state of
    'pending' or 'started' tells it to use."""

    def setUp(self):
        super().setUp()
        self.before = listing(self.root)
        self.program = load_tool()
        self.deployment = self.program.Deployment(
            str(self.root), str(self.state), mounts={str(path) for path in self.mounted})

    def cut(self, name):
        """Stop the program where it starts to remove the files of an update."""
        class PowerLoss(BaseException):
            pass

        def gone(_deployment):
            raise PowerLoss()
        original = getattr(self.program, name)
        setattr(self.program, name, gone)
        self.addCleanup(setattr, self.program, name, original)
        return PowerLoss

    def half(self, relative):
        """Leave only part of a directory of the state, as a removal cut short would."""
        import shutil
        directory = self.state / relative
        for entry in sorted(directory.iterdir())[1:]:
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()

    def test_health_confirmation_preserves_rollback_on_io_error_or_invalid_state(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        path = self.state / 'state.json'
        original = path.read_bytes()
        with mock.patch('builtins.open', side_effect=OSError('transient failure')):
            with self.assertRaises(self.program.Refused):
                self.program.started(self.deployment)
        self.assertEqual(path.read_bytes(), original)
        for data in (None, b'', b'{}', b'[]', b'{"state":', b'{"state":"unknown"}'):
            with self.subTest(data=data):
                if data is None:
                    path.unlink()
                else:
                    path.write_bytes(data)
                self.assertEqual(self.tool('started').returncode, 3)
                for name in ('previous/complete', 'pending/complete', 'tool.py'):
                    self.assertTrue((self.state / name).is_file())
                self.assertNotIn('__NFA_DONE__:', self.log.read_text())
        path.write_bytes(original)
        self.assertEqual(self.tool('started').returncode, 0)
        self.assertEqual(self.read_state()['state'], 'active')
        self.assertEqual(self.log.read_text().count('__NFA_DONE__:0'), 1)

    def test_io_error_never_looks_like_an_absent_version(self):
        note = self.put(self.program.DATA_VERSION, '9.9.9\n')
        with mock.patch('builtins.open', side_effect=OSError('read failed')):
            with self.assertRaises(self.program.Refused):
                self.program.read_version(str(note))
        self.assertEqual(note.read_text(), '9.9.9\n')
        self.put(self.program.RUNNING_VERSION, '')
        self.assertEqual(self.stage().returncode, 3)
        self.assertFalse((self.state / 'pending').exists())

    def test_rollback_retains_everything_until_removal_list_can_be_read(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        path = self.state / 'previous/added.json'
        raw = path.read_bytes()
        command = self.root / 'usr/local/bin/nfa-new-command'
        for malformed in (None, b'', b'{}', b'[null]', b'["usr/local/bin/../invalid"]', b'[]'):
            if malformed is None:
                path.unlink()
            else:
                path.write_bytes(malformed)
            self.assertEqual(self.boot().returncode, 1)
            self.assertEqual(self.deployment.state()['state'], 'restoring')
            self.assertTrue((self.state / 'previous/complete').exists())
            self.assertTrue(command.exists())
        path.write_bytes(raw)
        self.assertEqual(self.boot().returncode, 10)
        self.assertFalse(command.exists())
        self.assertEqual(self.version(), self.RUNNING)

    def fail_lookup(self, name, target, occurrence=1):
        lookup = getattr(os, name)
        def fail(path, *args, **kwargs):
            nonlocal occurrence
            if str(path) == str(target):
                occurrence -= 1
                if occurrence == 0:
                    raise OSError('metadata unavailable')
            return lookup(path, *args, **kwargs)
        return mock.patch.object(os, name, fail)

    def test_unreadable_command_is_not_marked_new(self):
        path = self.root / 'usr/local/bin/nfa'
        old = path.read_bytes()
        self.assertEqual(self.stage().returncode, 0)
        with self.fail_lookup('lstat', path):
            self.assertEqual(self.program.boot(self.deployment), 0)
        self.assertEqual(self.read_state()['state'], 'failed')
        self.assertEqual(self.version(), self.RUNNING)
        self.assertEqual(path.read_bytes(), old)

    def test_failed_install_listing_restores_commands_and_web_together(self):
        cmd = self.root / 'usr/local/bin/nfa'
        old = cmd.read_bytes()
        self.assertEqual(self.stage().returncode, 0)
        with self.fail_lookup('stat', self.state / 'pending/root/usr/local/bin', 2):
            self.assertEqual(self.program.boot(self.deployment), self.program.REEXEC)
        self.assertEqual(self.read_state()['state'], 'failed')
        self.assertEqual((self.version(), cmd.read_bytes()), (self.RUNNING, old))

    def test_failed_restore_listing_keeps_the_only_copy_until_retry(self):
        cmd = self.root / 'usr/local/bin/nfa'
        old = cmd.read_bytes()
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        with self.fail_lookup('stat', self.state / 'previous/root/usr/local/bin'):
            self.program.boot(self.deployment)
        self.assertEqual(self.deployment.state()['state'], 'restoring')
        self.assertTrue((self.state / 'previous/complete').exists())
        self.assertEqual(self.boot().returncode, 10)
        self.assertEqual((self.version(), cmd.read_bytes()), (self.RUNNING, old))

    def test_confirmation_retries_failed_data_directory_lookup(self):
        note = self.put(self.program.DATA_VERSION, self.RUNNING + '\n')
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        with self.fail_lookup('stat', note.parent), self.assertRaises(self.program.Refused):
            self.program.started(self.deployment)
        self.assertTrue((self.state / 'previous/complete').exists())
        self.assertNotIn('__NFA_DONE__', self.log.read_text())
        self.assertEqual(self.program.started(self.deployment), 0)
        self.assertEqual(note.read_text().strip(), self.RELEASE)

    def test_rollback_status_failure_cannot_lose_terminal_log(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        publish = self.deployment.write_status
        def fail_once(state):
            if state.get('failure_log_pending'):
                raise OSError('temporary status failure')
            return publish(state)
        with mock.patch.object(self.deployment, 'write_status', fail_once):
            self.assertEqual(self.program.boot(self.deployment), self.program.REEXEC)
        self.assertEqual(self.program.started(self.deployment), 0)
        self.assertEqual(self.status()['last']['state'], 'failed')
        self.assertEqual(self.log.read_text().count('__NFA_DONE__:1'), 1)

    def test_unreadable_backup_marker_prevents_start_and_preserves_backup(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        original = os.stat
        def unreadable(path, *args, **kwargs):
            if str(path) == self.deployment.previous_complete:
                raise OSError('temporary metadata failure')
            return original(path, *args, **kwargs)
        with mock.patch.object(os, 'stat', unreadable):
            self.program.boot(self.deployment)
        self.assertEqual(self.deployment.state()['state'], 'restoring')
        self.assertTrue((self.state / 'previous/complete').exists())
        self.assertEqual(self.boot().returncode, 10)
        self.assertEqual(self.version(), self.RUNNING)

    def test_pending_directory_error_disarms_future_boot(self):
        real = self.program.sync_directory
        def fail_pending(path):
            if (Path(path) == self.state and (self.state / "state.json").exists()
                    and self.read_state()["state"] == "pending"):
                raise OSError("directory sync failed")
            real(path)
        with mock.patch.dict(os.environ, PATH=str(self.stubs) + os.pathsep + os.environ["PATH"]), \
                mock.patch.object(self.program, "sync_directory", fail_pending), \
                self.assertRaisesRegex(self.program.Refused, "Could not commit preparation"):
            self.program.stage(self.deployment, str(self.release), str(self.log), JOB)
        self.assertEqual(self.read_state()["state"], "failed")
        self.assertFalse((self.state / "pending/complete").exists())
        self.assertEqual(self.boot().returncode, 0)
        self.assertEqual(self.version(), self.RUNNING)

    def test_cleanup_retries_transient_directory_error(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        real = self.program.shutil.rmtree
        attempts = []
        def remove(path, **kwargs):
            attempts.append(path)
            if len(attempts) == 1:
                raise OSError("single unlink failure")
            return real(path, **kwargs)
        with mock.patch.object(self.program.shutil, "rmtree", remove):
            self.assertEqual(self.program.started(self.deployment), 0)
        self.assertFalse(self.program.stages_left(self.deployment))

    def test_committed_pending_does_not_report_failure_on_status_read_error(self):
        write = self.deployment.write_status
        seen = []
        def publish(state):
            seen.append(state['state'])
            if seen.count('pending') == 1 and state['state'] == 'pending':
                raise self.program.Refused('version temporarily unreadable')
            return write(state)
        with mock.patch.object(self.deployment, 'write_status', publish):
            self.deployment.write_state({'state': 'pending'})
        self.assertEqual(seen, ['pending', 'pending'])
        self.assertEqual(self.status()['last']['state'], 'pending')

    def test_rollback_retries_transient_log_error_before_legacy_callback(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        original = os.open
        failed = []
        def fail_once(path, *args, **kwargs):
            if str(path) == str(self.log) and not failed:
                failed.append(path)
                raise OSError('one log failure')
            return original(path, *args, **kwargs)
        with mock.patch.object(os, 'open', fail_once):
            self.assertEqual(self.program.boot(self.deployment), self.program.REEXEC)
        self.assertEqual(len(failed), 1)
        self.assertEqual(self.log.read_text().count('__NFA_DONE__:1'), 1)
        self.assertNotIn('failure_log_pending', self.read_state())

    def test_failed_job_retries_log_once_after_rollback(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        original = os.open
        def fail_log(path, *args, **kwargs):
            if str(path) == str(self.log):
                raise OSError('temporary log failure')
            return original(path, *args, **kwargs)
        with mock.patch.object(os, 'open', fail_log):
            self.assertEqual(self.program.boot(self.deployment), self.program.REEXEC)
        self.assertEqual(self.version(), self.RUNNING)
        self.assertNotIn('__NFA_DONE__', self.log.read_text())
        self.assertEqual(self.stage().returncode, 3)
        self.assertTrue(self.read_state()['failure_log_pending'])
        for _ in range(2):
            self.assertEqual(self.program.started(self.deployment), 0)
            self.assertEqual(self.log.read_text().count('__NFA_DONE__:1'), 1)

    def test_data_directory_sync_retries_after_visible_rename(self):
        note = self.put(self.program.DATA_VERSION, self.RUNNING + '\n')
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        sync = os.fsync
        def fail(fd):
            if os.path.samestat(os.fstat(fd), note.parent.stat()):
                raise OSError('data volume sync failed')
            sync(fd)
        with mock.patch.object(os, 'fsync', fail):
            for _ in range(2):
                with self.assertRaises(self.program.Refused):
                    self.program.started(self.deployment)
                self.assertEqual(note.read_text().strip(), self.RELEASE)
                self.assertNotIn('__NFA_DONE__', self.log.read_text())
                self.assertTrue((self.state / 'previous/complete').exists())
        self.assertEqual(self.program.started(self.deployment), 0)
        self.assertEqual(self.log.read_text().count('__NFA_DONE__:0'), 1)

    def test_data_version_write_failure_holds_completion_for_retry(self):
        note = self.put(self.program.DATA_VERSION, self.RUNNING + '\n')
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        original = self.program.write_atomic
        def fail_note(path, *args):
            if str(path) == str(note):
                raise OSError('temporary failure')
            return original(path, *args)
        with mock.patch.object(self.program, 'write_atomic', fail_note):
            with self.assertRaises(self.program.Refused):
                self.program.started(self.deployment)
        self.assertNotIn('__NFA_DONE__', self.log.read_text())
        self.assertEqual(self.status()['last']['state'], 'unconfirmed')
        self.assertIn('Could not record', self.status()['last']['reason'])
        self.assertTrue((self.state / 'previous/complete').exists())
        self.assertEqual(self.stage().returncode, 3)
        self.assertTrue((self.state / 'previous/complete').exists())
        self.assertEqual(note.read_text().strip(), self.RUNNING)
        self.assertEqual(self.program.started(self.deployment), 0)
        self.assertEqual(self.status()['last']['state'], 'active')
        self.assertNotIn('reason', self.status()['last'])
        self.assertEqual(note.read_text().strip(), self.RELEASE)
        self.assertEqual(self.log.read_text().count('__NFA_DONE__:0'), 1)
        self.assertEqual(self.stage().returncode, 0)

    def test_log_sync_retry_confirms_existing_marker_before_cleanup(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        log_stat = self.log.stat()
        original = os.fsync
        failures = []

        def fail_sync(fd):
            if os.path.samestat(log_stat, os.fstat(fd)):
                failures.append(fd)
                raise OSError('log sync failed')
            original(fd)

        with mock.patch.object(os, 'fsync', fail_sync):
            for _ in range(2):
                with self.assertRaises(self.program.Refused):
                    self.program.started(self.deployment)
                self.assertTrue((self.state / 'previous/complete').exists())
        self.assertEqual(len(failures), 2)
        self.assertEqual(self.program.started(self.deployment), 0)
        self.assertEqual(self.log.read_text().count('__NFA_DONE__:0'), 1)
        self.assertFalse((self.state / 'previous').exists())

    def test_log_io_failure_retries_terminal_marker_without_reapplying(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        original = os.open
        def fail_log(path, *args, **kwargs):
            if str(path) == str(self.log):
                raise OSError('temporary log failure')
            return original(path, *args, **kwargs)
        with mock.patch.object(os, 'open', fail_log):
            with self.assertRaises(self.program.Refused):
                self.program.started(self.deployment)
        self.assertEqual(self.read_state()['state'], 'active')
        self.assertTrue((self.state / 'previous/complete').exists())
        for _ in range(2):
            self.assertEqual(self.tool('started').returncode, 0)
            self.assertEqual(self.log.read_text().count('__NFA_DONE__:0'), 1)
        self.assertFalse((self.state / 'previous').exists())

    def test_confirmation_retries_after_active_state_but_before_public_status(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        with mock.patch.object(self.deployment, 'write_status', side_effect=OSError('status unavailable')):
            with self.assertRaises(OSError):
                self.program.started(self.deployment)
        self.assertEqual(self.read_state()['state'], 'active')
        self.assertTrue((self.state / 'previous/complete').exists())
        self.assertNotIn('__NFA_DONE__:', self.log.read_text())
        for _ in range(2):
            self.assertEqual(self.tool('started').returncode, 0)
            self.assertEqual(self.log.read_text().count('__NFA_DONE__:0'), 1)
        self.assertEqual(self.status()['last']['state'], 'active')
        self.assertFalse((self.state / 'previous').exists())

    def test_the_end_of_an_update_is_written_down_before_its_files_are_removed(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        power_loss = self.cut('forget_stages')
        with self.assertRaises(power_loss):
            self.program.started(self.deployment)
        self.assertEqual(self.read_state()['state'], 'active')
        # Half of the kept files is left, with the program that could use them.
        self.half('previous/root/var/www/html')
        self.assertTrue((self.state / 'tool.py').exists())
        running = listing(self.root)
        result = self.boot()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(listing(self.root), running)
        self.assertEqual(self.version(), '9.9.9')
        # The start then removes what was left.
        self.assertEqual(self.tool('started').returncode, 0)
        for name in ('pending', 'previous', 'tool.py'):
            self.assertFalse((self.state / name).exists(), name)
        self.assertEqual(self.read_state()['state'], 'active')
        self.assertEqual(self.log.read_text().count('__NFA_DONE__:0'), 1)

    def test_a_release_that_was_taken_out_is_not_taken_out_twice(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, 10)
        power_loss = self.cut('forget_stages')
        with self.assertRaises(power_loss):
            self.program.boot(self.deployment)       # the start after: puts NFA 0.1.9 back
        self.assertEqual(self.read_state()['state'], 'failed')
        self.assertEqual(listing(self.root), self.before)
        self.half('previous/root/var/www/html')
        result = self.boot()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(listing(self.root), self.before)

    def test_a_waiting_release_is_given_up_before_its_files_are_removed(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.read_state()['state'], 'pending')
        newer = self.build_release(self.base / 'newer', '10.0.0')
        power_loss = self.cut('forget_stages')
        with self.assertRaises(power_loss):
            self.program.stage(self.deployment, str(newer), str(self.log), JOB)
        self.assertEqual(self.read_state()['state'], 'preparing')
        self.half('pending/root/var/www/html')
        result = self.boot()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(listing(self.root), self.before)
        # The start clears it away, and a release can be prepared again.
        self.assertEqual(self.tool('started').returncode, 0)
        self.assertFalse((self.state / 'pending').exists())
        self.assertEqual(self.stage(newer).returncode, 0)
        self.assertEqual(self.read_state()['to'], '10.0.0')

    def test_files_that_were_not_laid_out_to_the_end_are_not_put_in_place(self):
        self.assertEqual(self.stage().returncode, 0)
        (self.state / 'pending/complete').unlink()
        result = self.boot()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(listing(self.root), self.before)
        state = self.read_state()
        self.assertEqual(state['state'], 'failed')
        self.assertIn('its prepared files are gone', state['reason'])

    def test_the_mark_of_completeness_is_the_last_thing_written_and_the_first_removed(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual((self.state / 'pending/complete').read_text(), 'complete\n')
        power_loss = self.cut('sync_directory')
        with self.assertRaises(power_loss):
            self.program.forget_stages(self.deployment)
        self.assertFalse((self.state / 'pending/complete').exists())
        self.assertTrue((self.state / 'pending/root').exists())

    def test_files_already_half_replaced_are_never_kept_as_the_ones_from_before(self):
        # Neither take a fresh backup of the mixed tree, nor overwrite
        # further live files when there is no way back.
        import shutil
        self.assertEqual(self.stage().returncode, 0)
        self.program.keep_previous(self.deployment)
        self.deployment.write_state(dict(self.deployment.state(), state='applying'))
        self.program.clear_tree(self.deployment, self.deployment.live('var/www/html'), 'var/www/html')
        shutil.rmtree(self.state / 'previous')
        before = listing(self.root)
        self.assertEqual(self.boot().returncode, 1)
        self.assertEqual(self.deployment.state()['state'], 'restoring')
        self.assertEqual(listing(self.root), before)
        self.assertFalse((self.state / 'previous').exists())
        self.assertEqual(self.boot().returncode, 1)
        reason = self.read_state()['reason']
        self.assertIn('Putting NFA 0.1.9 back failed as well (the files it replaced were not kept)', reason)
        self.assertIn('creating the container again on the host', reason)

    def test_resume_rechecks_backup_before_first_write(self):
        self.assertEqual(self.stage().returncode, 0)
        self.program.keep_previous(self.deployment)
        self.deployment.write_state(dict(self.deployment.state(), state='applying'))
        (self.state / 'previous/root/usr/local/bin/nfa').unlink()
        self.assertEqual(self.boot().returncode, 1)
        self.assertTrue(self.read_state()['restoring'])
        self.assertEqual(listing(self.root), self.before)

    def failing_writes(self, relative):
        """Writing one file of the container fails, as on a full or failing disk."""
        target, original = self.deployment.live(relative), self.program.copy_entry

        def copy_entry(source, destination):
            if destination == target:
                raise OSError(28, 'No space left on device')
            return original(source, destination)
        self.program.copy_entry = copy_entry
        self.addCleanup(setattr, self.program, 'copy_entry', original)
        return lambda: setattr(self.program, 'copy_entry', original)

    def test_old_files_that_could_not_be_put_back_are_kept_for_the_starts_after(self):
        # The release cannot be put in place, and putting the old files back
        # fails as well. Their copy was the only one left; a later "started"
        # removed it, and no start tried again.
        self.assertEqual(self.stage().returncode, 0)
        repaired = self.failing_writes('var/www/html/index.html')
        self.assertEqual(self.program.boot(self.deployment), self.program.REEXEC)
        # A partial restore may leave the pre-0.1.13 entrypoint and its
        # installed helper in service. Its cleanup only spares these states.
        saved = self.read_state()
        self.assertEqual(saved['state'], 'applying')
        self.assertIs(saved['restoring'], True)
        state = self.deployment.state()
        self.assertEqual(state['state'], 'restoring')
        self.assertIn('NFA 9.9.9 could not be put in place (', state['reason'])
        self.assertIn('Putting NFA 0.1.9 back failed as well ([Errno 28] No space left on device). '
                      'It is tried again when the container is started again; creating the '
                      'container again on the host returns it to the NFA of its image.', state['reason'])
        self.assertEqual(self.status()['last']['state'], 'restoring')
        self.assertFalse((self.root / 'var/www/html/index.html').exists())
        kept = self.state / 'previous/root/var/www/html/index.html'
        self.assertEqual(kept.read_text(), 'old page\n')
        self.assertEqual(self.log.read_text().count('__NFA_DONE__:1'), 1)

        # The start goes on, and what it does at its end leaves the copy alone.
        self.assertEqual(self.program.started(self.deployment), 0)
        self.assertEqual(self.deployment.state()['state'], 'restoring')
        self.assertEqual(kept.read_text(), 'old page\n')
        self.assertTrue((self.state / 'tool.py').exists(), 'the next start runs the program')
        # No other release is prepared meanwhile: that would remove the copy.
        refused = self.stage()
        self.assertEqual(refused.returncode, 3)
        self.assertIn('NFA 0.1.9 could not be put back after an update that failed', refused.stdout)
        self.assertEqual(kept.read_text(), 'old page\n')

        # A start while the disk is still full changes nothing and does not loop.
        self.assertEqual(self.program.boot(self.deployment), 0)
        self.assertEqual(self.deployment.state()['state'], 'restoring')
        self.assertEqual(kept.read_text(), 'old page\n')

        # The start after the disk has room again puts the old release back.
        repaired()
        self.assertEqual(self.program.boot(self.deployment), self.program.REEXEC)
        state = self.read_state()
        self.assertEqual(state['state'], 'failed')
        self.assertRegex(state['reason'], r'^NFA 9\.9\.9 could not be put in place \(.*\); NFA 0\.1\.9 stays\.$')
        self.assertNotIn('why', state)
        # (The note beside the data is from the start that went on above.)
        self.assertEqual(listing(self.root), {
            **self.before,
            'home/nfa/nfa/system-config/.nfa-version': ('file', b'0.1.9\n', 0o644)})
        for name in ('pending', 'previous', 'tool.py'):
            self.assertFalse((self.state / name).exists(), name)
        self.assertEqual(self.log.read_text().count('__NFA_DONE__'), 1)
        self.assertIn('--- NFA 0.1.9 was put back when the container was started again ---',
                      self.log.read_text())
        # From here on a release can be prepared again.
        self.assertEqual(self.stage().returncode, 0)

    def test_an_interrupted_rollback_cannot_be_acknowledged_as_a_working_release(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, self.program.REEXEC)
        copy = self.program.copy_entry

        def interrupted(source, dest):
            if dest == self.deployment.live('usr/local/bin/nfa'):
                raise SystemExit(137)
            copy(source, dest)

        with mock.patch.object(self.program, 'copy_entry', interrupted), self.assertRaises(SystemExit):
            self.program.boot(self.deployment)
        self.assertEqual(self.version(), self.RUNNING)
        self.assertIn('# new nfa', (self.root / 'usr/local/bin/nfa').read_text())
        self.assertIn('"state": "applying"', (self.state / 'state.json').read_text())
        self.assertEqual(self.deployment.state()['state'], 'restoring')
        self.assertEqual(self.tool('started').returncode, 0)
        self.assertTrue((self.state / 'tool.py').exists())
        self.assertTrue((self.state / 'previous/complete').exists())
        self.assertNotIn('__NFA_DONE__:0', self.log.read_text())
        self.assertEqual(self.boot().returncode, self.program.REEXEC)
        self.assertEqual(self.version(), self.RUNNING)
        self.assertIn('# old nfa', (self.root / 'usr/local/bin/nfa').read_text())
        self.assertEqual(self.read_state()['state'], 'failed')
        self.assertEqual(self.log.read_text().count('__NFA_DONE__:1'), 1)

    def test_web_acknowledgement_checks_the_version_and_prepared_marker(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, self.program.REEXEC)
        self.put('var/www/html/VERSION', self.RUNNING)
        self.assertNotEqual(self.tool('started').returncode, 0)
        self.put('var/www/html/VERSION', self.RELEASE)
        (self.state / 'pending/complete').unlink()
        self.assertNotEqual(self.tool('started').returncode, 0)
        self.assertTrue((self.state / 'previous/complete').exists())
        self.assertEqual(self.boot().returncode, self.program.REEXEC)
        self.assertEqual(listing(self.root), self.before)

    def test_a_restore_error_stops_the_entrypoint_until_the_files_are_back(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.boot().returncode, self.program.REEXEC)
        blocked = self.root / 'usr/local/bin/nfa'
        blocked.unlink()
        blocked.mkdir()
        for _ in range(2):
            self.assertEqual(self.boot().returncode, 1)
            self.assertEqual(self.read_state()['state'], 'applying')
            self.assertEqual(self.deployment.state()['state'], 'restoring')
            self.assertTrue((self.state / 'previous/complete').exists())
        blocked.rmdir()
        self.assertEqual(self.boot().returncode, self.program.REEXEC)
        self.assertEqual(listing(self.root), self.before)
        self.assertEqual(self.log.read_text().count('__NFA_DONE__:1'), 1)

    def test_a_release_that_did_not_start_and_cannot_be_taken_out_is_tried_again(self):
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.program.boot(self.deployment), self.program.REEXEC)
        self.assertEqual(self.version(), '9.9.9')
        # The container went down before its web server answered; its next start.
        repaired = self.failing_writes('home/nfa/nfa/monitor.sh')
        self.assertEqual(self.program.boot(self.deployment), self.program.REEXEC)
        self.assertEqual(self.deployment.state()['state'], 'restoring')
        # The original 'restoring' spelling also survives an upgrade.
        (self.state / 'state.json').write_text(json.dumps(self.deployment.state()))
        repaired()
        self.assertEqual(self.program.boot(self.deployment), self.program.REEXEC)
        state = self.read_state()
        self.assertEqual((state['state'], state['reason']),
                         ('failed', 'NFA 9.9.9 did not get as far as its web server when it was '
                                    'started; NFA 0.1.9 was put back.'))
        self.assertEqual(listing(self.root), self.before)

    def test_a_waiting_release_survives_a_start_that_could_not_run_its_program(self):
        # A start whose program ended in an error leaves the release waiting.
        self.assertEqual(self.stage().returncode, 0)
        self.assertEqual(self.tool('started').returncode, 0)
        self.assertEqual(self.read_state()['state'], 'pending')
        self.assertTrue((self.state / 'pending/complete').exists())
        self.assertEqual(self.boot().returncode, 10)
        self.assertEqual(self.version(), '9.9.9')


class RoomTest(Container):
    def test_what_is_copied_aside_is_counted(self):
        tool = load_tool()
        deployment = tool.Deployment(str(self.root), str(self.state),
                                     mounts={str(path) for path in self.mounted})
        counted = tool.live_bytes(deployment)
        # A published report in the web root is replaced, so it is copied aside.
        self.put('var/www/html/monitor-results/report.html', 'r' * 5000)
        self.assertEqual(tool.live_bytes(deployment), counted + 5000)
        # Data and what is mounted are not.
        self.put('home/nfa/nfa/monitor-results/big.json', 'd' * 7000)
        self.put('home/nfa/nfa/config/big.yaml', 'c' * 7000)
        self.put('var/www/html/configs/big.txt', 'c' * 7000)
        self.assertEqual(tool.live_bytes(deployment), counted + 5000)

    def test_a_container_without_room_is_told_before_anything_starts(self):
        import collections
        tool = load_tool()
        deployment = tool.Deployment(str(self.root), str(self.state),
                                     mounts={str(path) for path in self.mounted})
        usage = collections.namedtuple('usage', 'total used free')
        tool.shutil.disk_usage = lambda _path: usage(10 ** 9, 10 ** 9 - 5 * 1024 * 1024, 5 * 1024 * 1024)
        self.addCleanup(setattr, tool.shutil, 'disk_usage', __import__('shutil').disk_usage)
        before = listing(self.root)
        with self.assertRaisesRegex(tool.Refused, r'Not enough room in the container .* '
                                                  r'6[0-9] MB are needed, 5 MB are free\.'):
            tool.stage(deployment, str(self.release), str(self.log), JOB)
        self.assertEqual(listing(self.root), before)
        self.assertFalse((self.state / 'state.json').exists())


class RetiredFilesTest(Container):
    def test_a_command_the_release_no_longer_has_goes_and_comes_back_with_the_old_release(self):
        tool = load_tool()
        tool.RETIRED = ('usr/local/bin/nfa-old-command',)
        self.put('usr/local/bin/nfa-old-command', '#!/bin/bash\n# retired\n', 0o755)
        before = listing(self.root)
        self.assertEqual(self.stage().returncode, 0)
        deployment = tool.Deployment(str(self.root), str(self.state),
                                     mounts={str(path) for path in self.mounted})
        self.assertEqual(tool.boot(deployment), tool.REEXEC)
        self.assertFalse((self.root / 'usr/local/bin/nfa-old-command').exists())
        self.assertTrue((self.root / 'usr/local/bin/ansible').exists())
        self.assertEqual(tool.boot(deployment), tool.REEXEC)
        self.assertEqual(listing(self.root), before)


class DataVersionTest(Container):
    def test_a_container_created_again_from_an_older_image_is_noticed(self):
        self.put('home/nfa/nfa/system-config/.nfa-version', '9.9.9\n')
        result = self.tool('started')
        self.assertEqual(result.returncode, 0)
        self.assertIn('⚠ This container runs NFA 0.1.9, but its data was last used by NFA 9.9.9',
                      result.stdout)
        self.assertIn('Update it again under Setup → Update NFA', result.stdout)
        status = self.status()
        self.assertEqual((status['version'], status['data_version'], status['behind_data']),
                         ('0.1.9', '9.9.9', True))
        # The note stays what it was: the data has still seen the newer NFA.
        self.assertEqual((self.root / 'home/nfa/nfa/system-config/.nfa-version').read_text(),
                         '9.9.9\n')

    def test_every_start_notes_the_version_that_runs(self):
        result = self.tool('started')
        self.assertEqual(result.stdout, '')
        self.assertEqual((self.root / 'home/nfa/nfa/system-config/.nfa-version').read_text(),
                         '0.1.9\n')
        self.assertEqual(self.status(), {
            'image_version': '0.1.9', 'image_level': 1, 'version': '0.1.9',
            'data_version': '0.1.9', 'behind_data': False, 'last': {}})

    def test_an_unreadable_note_is_replaced(self):
        self.put('home/nfa/nfa/system-config/.nfa-version', 'not a version\n')
        self.tool('started')
        self.assertEqual((self.root / 'home/nfa/nfa/system-config/.nfa-version').read_text(),
                         '0.1.9\n')

    def test_versions_are_compared_as_numbers(self):
        tool = load_tool()
        self.assertLess(tool.version_key('0.1.9'), tool.version_key('0.1.10'))
        self.assertLess(tool.version_key('0.9.9'), tool.version_key('1.0.0'))


class MountsTest(unittest.TestCase):
    def test_unavailable_mount_table_is_not_an_empty_set(self):
        tool = load_tool()
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'mountinfo'
            with mock.patch.dict(os.environ, NFA_INPLACE_MOUNTINFO=str(source)):
                for content in (None, '', 'not a mount entry'):
                    if content is not None:
                        source.write_text(content)
                    with self.assertRaises(tool.Refused):
                        tool.mount_points()

    def test_mount_points_are_read_with_their_escapes(self):
        tool = load_tool()
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'mountinfo'
            source.write_text(
                '36 35 98:0 / / rw - overlay overlay rw\n'
                '40 36 8:1 /vol/_data /home/nfa/nfa/config rw - ext4 /dev/sda1 rw\n'
                '41 36 8:1 /x /var/www/html/with\\040space rw - ext4 /dev/sda1 rw\n')
            os.environ['NFA_INPLACE_MOUNTINFO'] = str(source)
            try:
                self.assertEqual(tool.mount_points(), {'/', '/home/nfa/nfa/config',
                                                       '/var/www/html/with space'})
            finally:
                del os.environ['NFA_INPLACE_MOUNTINFO']

    def test_a_link_to_something_mounted_is_not_itself_mounted(self):
        tool = load_tool()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            (base / 'volume').mkdir()
            (base / 'link').symlink_to(base / 'volume')
            mounts = {str(base / 'volume')}
            self.assertTrue(tool.is_mounted(str(base / 'volume'), mounts))
            self.assertFalse(tool.is_mounted(str(base / 'link'), mounts))


ENTRYPOINT = (ROOT / 'docker' / 'docker-entrypoint.sh').read_text(encoding='utf-8')
HOOK_BEGIN = '# ─── A release put in from inside the container ───\n'
HOOK_END = '# ─── update hook ends ───\n'
KEEP_BEGIN = '# A release that was put in from inside the container is kept once the web'
KEEP_END = "exec nginx -g 'daemon off;'\n"


class StartScriptTest(unittest.TestCase):
    """The two places of docker-entrypoint.sh that call the program."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        self.calls = self.base / 'calls'
        self.state = self.base / 'state'
        self.state.mkdir()

    def stub(self, name, text):
        (self.bin / name).write_text(text)
        (self.bin / name).chmod(0o755)

    def run_script(self, body, *arguments, **env):
        script = self.base / 'entrypoint.sh'
        script.write_text('#!/bin/bash\nset -e\n' + body)
        return subprocess.run(
            ['bash', str(script), *arguments], capture_output=True, text=True, timeout=60,
            env=dict(os.environ, PATH=f'{self.bin}{os.pathsep}{os.environ["PATH"]}',
                     CALLS=str(self.calls), NFA_INPLACE_DIR=str(self.state), **env))

    def hook(self, *arguments, **env):
        body = ENTRYPOINT[ENTRYPOINT.index(HOOK_BEGIN):ENTRYPOINT.index(HOOK_END)]
        return self.run_script(
            body + 'echo "CONTINUED args=$* booted=${NFA_INPLACE_BOOTED:-no}"\n', *arguments, **env)

    def waiting(self, exit_code):
        (self.state / 'tool.py').write_text('# the program the release brought\n')
        (self.state / 'state.json').write_text('{"state": "pending"}\n')
        self.stub('python3', f'#!/bin/sh\necho "$*" >> "$CALLS"\nexit {exit_code}\n')

    def test_the_program_knows_where_the_hook_ends(self):
        tool = load_tool()
        self.assertEqual(tool.HOOK_ENDS, HOOK_END)
        self.assertEqual(ENTRYPOINT.count(HOOK_END), 1)
        head = tool.start_script_head(str(ROOT / 'docker/docker-entrypoint.sh'))
        self.assertTrue(head.startswith('#!/bin/bash\n'))
        self.assertTrue(head.endswith('    fi\nfi\n' + HOOK_END))
        self.assertIn(HOOK_BEGIN, head)
        # Nothing but comments, set -e and names of files comes before the hook.
        before = head[:head.index(HOOK_BEGIN)]
        for line in before.splitlines():
            self.assertRegex(line, r'^(#.*|set -e|[A-Z_]+=/usr/local/libexec/[a-z.-]+|)$')

    def test_the_hook_comes_before_anything_else_of_the_start(self):
        self.assertLess(ENTRYPOINT.index(HOOK_BEGIN), ENTRYPOINT.index('NFA Network Monitoring'))
        self.assertLess(ENTRYPOINT.index(HOOK_BEGIN), ENTRYPOINT.index('_enter_mgmt_vrf "$@"'))
        self.assertLess(ENTRYPOINT.index('set -e\n'), ENTRYPOINT.index(HOOK_BEGIN))

    def test_without_an_update_the_program_is_not_run(self):
        self.stub('python3', '#!/bin/sh\necho "$*" >> "$CALLS"\nexit 0\n')
        result = self.hook('one')
        self.assertEqual(result.stdout, 'CONTINUED args=one booted=no\n', result.stderr)
        self.assertFalse(self.calls.exists())
        # Half of what an update leaves is not an update either.
        (self.state / 'state.json').write_text('{}\n')
        self.assertEqual(self.hook().stdout, 'CONTINUED args= booted=no\n')
        self.assertFalse(self.calls.exists())

    def test_rollback_copy_blocks_start_with_lost_recovery_metadata(self):
        (self.state / "previous").mkdir()
        (self.state / "previous/complete").touch()
        for missing in ("tool.py", "state.json", None):
            self.waiting(3)
            if missing:
                (self.state / missing).unlink()
            else:
                (self.state / "state.json").write_text('{"state": ')
            result = self.hook()
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("CONTINUED", result.stdout)

    def test_files_that_were_put_in_place_are_started_as_the_new_script(self):
        self.waiting(10)
        result = self.hook('first', 'second')
        self.assertEqual(result.returncode, 0, result.stderr)
        # Run again from the top, once, with what it was started with.
        self.assertEqual(result.stdout, 'CONTINUED args=first second booted=1\n')
        self.assertEqual(self.calls.read_text(),
                         f'{self.state}/tool.py boot --state-dir {self.state}\n')

    def test_nothing_to_put_in_place_goes_straight_on(self):
        self.waiting(0)
        result = self.hook()
        self.assertEqual(result.stdout, 'CONTINUED args= booted=1\n', result.stderr)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)

    def test_a_program_that_fails_does_not_stop_the_container_from_starting(self):
        self.waiting(1)
        result = self.hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'CONTINUED args= booted=1\n')

    def test_a_program_that_was_ended_while_it_replaced_files_ends_the_start(self):
        # Killed in the middle: the files are half those of the release.
        self.waiting(137)
        (self.state / 'state.json').write_text(json.dumps({'state': 'applying', 'to': '9.9.9'},
                                                          indent=1, sort_keys=True) + '\n')
        result = self.hook()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, '')
        self.assertIn('putting the release in place was cut short', result.stderr)
        # The state file is written the way the hook reads it.
        tool = load_tool()
        deployment = tool.Deployment(str(self.base), str(self.base / 'other-state'), mounts=set())
        deployment.write_state({'state': 'applying'})
        self.assertIn('"state": "applying"', (self.base / 'other-state/state.json').read_text())

    def test_a_program_that_failed_before_it_replaced_anything_lets_the_old_release_start(self):
        self.waiting(137)
        for state in ('pending', 'failed', 'started'):
            (self.state / 'state.json').write_text(json.dumps({'state': state}, indent=1) + '\n')
            result = self.hook()
            self.assertEqual((result.returncode, result.stdout), (0, 'CONTINUED args= booted=1\n'),
                             state)

    def test_the_run_inside_the_management_vrf_does_not_ask_again(self):
        self.waiting(10)
        result = self.hook(NFA_VRF_REEXEC='1')
        self.assertEqual(result.stdout, 'CONTINUED args= booted=no\n', result.stderr)
        self.assertFalse(self.calls.exists())

    def keep(self, **env):
        """The end of the start script, with stand-ins for what it asks and starts."""
        body = ENTRYPOINT[ENTRYPOINT.index(KEEP_BEGIN):ENTRYPOINT.index(KEEP_END)]
        body = body.replace('/usr/local/libexec/nfa-inplace-update.py', str(self.base / 'installed.py'))
        pidfile = self.base / 'nginx.pid'
        body = body.replace('/run/nginx.pid', str(pidfile))
        self.stub('nfa-vrf', '#!/bin/sh\nexec "$@"\n')
        # Answers from the ANSWER_AT-th request on; before that, as with nothing listening.
        self.stub('curl', '#!/bin/sh\necho "$*" >> "$CALLS.curl"\n'
                          '[ $(($(wc -l < "$CALLS.curl"))) -ge "${ANSWER_AT:-1}" ] || exit 7\n'
                          'printf "%s%s:%s" "$ANSWER" "${STATUS:-200}" "${CURL_EXIT:-0}"\n')
        # No waiting in a test; after SLEEPS rounds the stand-in ends the loop.
        self.stub('sleep', '#!/bin/sh\necho x >> "$CALLS.sleep"\n'
                           'if [ "$MASTER" = this ]; then echo "$SERVER_PID" > "$PIDFILE"; fi\n'
                           'if [ "$MASTER" = other ]; then echo 99999999 > "$PIDFILE"; fi\n'
                           '[ $(($(wc -l < "$CALLS.sleep"))) -le "${SLEEPS:-40}" ]\n')
        env.setdefault('ANSWER', '{"authenticated": false}')
        env.setdefault('MASTER', 'this')
        # The run ends when the question asked from the background has ended as well.
        return self.run_script('export SERVER_PID=$$\necho "$$" > "$PIDFILE"\n' + body
                               + 'echo "NGINX STARTS"\n', PIDFILE=str(pidfile), **env)

    def asked(self):
        path = Path(str(self.calls) + '.curl')
        return path.read_text().splitlines() if path.exists() else []

    def test_the_release_is_kept_once_the_web_server_answers(self):
        self.assertTrue(ENTRYPOINT.endswith(KEEP_END))
        last = ENTRYPOINT[ENTRYPOINT.index(KEEP_BEGIN):]
        self.assertEqual(last.count('\nif '), 1)
        self.assertLess(ENTRYPOINT.index('\n_setup_https\n'), ENTRYPOINT.index(KEEP_BEGIN))
        self.assertLess(ENTRYPOINT.index('NFA is ready!'), ENTRYPOINT.index(KEEP_BEGIN))
        # "nginx -t" passes a port that is taken; it no longer decides.
        self.assertNotIn('nginx -t', last.replace('"nginx -t" passes', ''))
        (self.base / 'installed.py').write_text('# installed\n')
        self.stub('python3', '#!/bin/sh\necho "$*" >> "$CALLS"\nexit 0\n')
        result = self.keep(ANSWER_AT='3')
        self.assertEqual(result.stdout, 'NGINX STARTS\n', result.stderr)
        self.assertEqual(self.calls.read_text(),
                         f"{self.base / 'installed.py'} started --state-dir {self.state}\n")
        # Asked until it answered, and not again after that.
        self.assertEqual(len(self.asked()), 3)

    def test_the_page_that_follows_an_update_is_told_to_wait_before_the_web_server_starts(self):
        (self.base / 'installed.py').write_text('# installed\n')
        (self.state / 'pending').mkdir()
        (self.state / 'pending/complete').touch()
        # A program that fails there stops nothing.
        self.stub('python3', '#!/bin/sh\necho "$2" >> "$CALLS"\n[ "$2" = started ]\n')
        result = self.keep()
        self.assertEqual((result.returncode, result.stdout), (0, 'NGINX STARTS\n'), result.stderr)
        self.assertEqual(self.calls.read_text(), 'renew\nstarted\n')

    def test_the_question_is_the_one_of_the_health_check_of_the_image(self):
        dockerfile = (ROOT / 'docker/Dockerfile').read_text()
        command = next(line.strip()[4:] for line in dockerfile.splitlines()
                       if line.strip().startswith('CMD nfa-vrf curl '))
        self.assertIn('http://127.0.0.1:${NFA_HTTP_PORT:-80}/auth-api?action=check', command)
        last = ENTRYPOINT[ENTRYPOINT.index(KEEP_BEGIN):]
        self.assertIn('http://127.0.0.1:${NFA_HTTP_LISTEN_PORT:-80}/auth-api?action=check', last)
        self.assertIn(command.split('| ', 1)[1].split(' || exit 1')[0], last)
        self.assertIn('\nNFA_HTTP_LISTEN_PORT=80\n', ENTRYPOINT)
        self.assertIn('    NFA_HTTP_LISTEN_PORT=$port\n', ENTRYPOINT)
        (self.base / 'installed.py').write_text('# installed\n')
        self.stub('python3', '#!/bin/sh\nexit 0\n')
        self.keep(NFA_HTTP_LISTEN_PORT='8081')
        self.assertEqual(self.asked(), ['-fsS --max-time 10 http://127.0.0.1:8081/auth-api?action=check -w %{http_code}:%{exitcode}'])

    def test_health_requires_complete_auth_json_and_a_successful_http_200(self):
        dockerfile = (ROOT / 'docker/Dockerfile').read_text()
        command = next(line.strip()[4:] for line in dockerfile.splitlines()
                       if line.strip().startswith('CMD nfa-vrf curl '))
        (self.base / 'installed.py').touch()
        self.stub('python3', '#!/bin/sh\necho started >> "$CALLS"\n')
        valid = '{"authenticated":false}'
        for body, status, rc, want in [
                (valid, '200', '0', True), ('{"authenticated": true}', '200', '0', True),
                (valid, '302', '0', False), (valid, '200', '18', False),
                (valid[:-1], '200', '0', False), ('{"authenticated":"false"}', '200', '0', False),
                ('[]', '200', '0', False), ('', '200', '0', False), ('{}', '200', '0', False)]:
            with self.subTest(body=body, http=status, curl=rc):
                self.calls.unlink(missing_ok=True)
                Path(str(self.calls) + '.sleep').unlink(missing_ok=True)
                env = dict(ANSWER=body, STATUS=status, CURL_EXIT=rc, SLEEPS='1')
                self.assertEqual(self.keep(**env).returncode, 0)
                self.assertEqual(self.calls.exists(), want)
                self.assertEqual(self.run_script(command, **env).returncode, 0 if want else 1)

    def test_a_web_server_that_does_not_answer_keeps_nothing(self):
        # nginx could not take its port and ended, or what answers is broken:
        # the release stays as it is, for the next start to take out.
        (self.base / 'installed.py').write_text('# installed\n')
        self.stub('python3', '#!/bin/sh\necho "$*" >> "$CALLS"\nexit 0\n')
        result = self.keep(ANSWER_AT='1000', SLEEPS='6')
        self.assertEqual(result.stdout, 'NGINX STARTS\n', result.stderr)
        self.assertFalse(self.calls.exists())
        # It keeps asking for as long as the container runs (here: as the stand-in lets it).
        self.assertEqual(len(self.asked()), 6)

    def test_an_answer_that_is_not_nfas_keeps_nothing(self):
        # Another web server holds the port and answers in nginx's place.
        (self.base / 'installed.py').write_text('# installed\n')
        self.stub('python3', '#!/bin/sh\necho "$*" >> "$CALLS"\nexit 0\n')
        result = self.keep(ANSWER='<html>welcome</html>', SLEEPS='4')
        self.assertEqual(result.stdout, 'NGINX STARTS\n', result.stderr)
        self.assertFalse(self.calls.exists())
        self.assertEqual(len(self.asked()), 4)

    def test_another_nfa_answering_while_this_nginx_cannot_bind_keeps_nothing(self):
        (self.base / 'installed.py').write_text('# installed\n')
        self.stub('python3', '#!/bin/sh\necho "$*" >> "$CALLS"\nexit 0\n')
        for master in ('stale', 'other'):
            with self.subTest(master=master):
                result = self.keep(MASTER=master, SLEEPS='4', ANSWER='{"authenticated":false}')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.asked(), [])
                self.assertFalse(self.calls.exists())

    def test_the_web_server_is_started_without_waiting_for_the_answer(self):
        last = ENTRYPOINT[ENTRYPOINT.index(KEEP_BEGIN):]
        self.assertIn('    ) </dev/null &\nfi\n\n' + KEEP_END, last)
        self.assertIn('    (\n        while sleep 2; do\n', last)

    def test_a_program_that_fails_there_does_not_stop_the_web_server(self):
        (self.base / 'installed.py').write_text('# installed\n')
        self.stub('python3', '#!/bin/sh\nexit 1\n')
        result = self.keep()
        self.assertEqual((result.returncode, result.stdout), (0, 'NGINX STARTS\n'), result.stderr)
        self.assertEqual(len(self.asked()), 3)
        self.assertIn('could not confirm startup after three attempts', result.stderr)

    def test_retry_a_transient_start_confirmation_error_after_another_health_check(self):
        (self.base / 'installed.py').touch()
        self.stub('python3', '#!/bin/sh\necho attempt >> "$CALLS"\n[ "$(wc -l < "$CALLS")" -gt 1 ]\n')
        result = self.keep(SLEEPS='5')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(self.asked()), 2)
        self.assertEqual(self.calls.read_text().splitlines(), ['attempt', 'attempt'])
        self.assertIn('retrying', result.stderr)
        self.assertNotIn('ERROR:', result.stderr)

    def test_an_image_without_the_program_starts_as_before(self):
        result = self.keep()
        self.assertEqual(result.stdout, 'NGINX STARTS\n', result.stderr)
        self.assertEqual(self.asked(), [])


class RunnerTest(unittest.TestCase):
    """The job Setup starts: in a container it prepares the release and has
    the container started again, instead of running install.sh."""

    def setUp(self):
        import io
        import tarfile
        from test_setup_offline_update import offline_script_literal
        self.literal = offline_script_literal()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / 'home'
        (self.home / '.nfa-state').mkdir(parents=True)
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        self.calls = self.base / 'calls'
        self.log = self.base / 'update.log'
        self.site = self.base / 'site'
        self.site.mkdir()
        self.archive = self.base / 'nfa-src.tar.gz'
        with tarfile.open(self.archive, 'w:gz') as archive:
            for name, payload in (('nfa-src/install.sh', b'#!/bin/sh\ntouch "$HOME/installer-ran"\n'),
                                  ('nfa-src/VERSION', b'9.9.9\n')):
                member = tarfile.TarInfo(name)
                member.size = len(payload)
                member.mode = 0o755
                archive.addfile(member, io.BytesIO(payload))
        stubs = {
            # sudo -n /usr/bin/python3 <program> ...: the program is a shell stand-in here.
            'sudo': '#!/bin/sh\n[ "$1" = -n ] && shift\n[ "$1" = /usr/bin/python3 ] && shift\nexec sh "$@"\n',
            'curl': textwrap.dedent("""\
                #!/usr/bin/env python3
                # curl ... -o FILE URL, from a directory that stands for the site
                import os, shutil, sys
                arguments = sys.argv[1:]
                target = arguments[arguments.index('-o') + 1]
                source = os.path.join(os.environ['SITE'], arguments[-1].rsplit('/', 1)[1])
                with open(os.environ['CALLS'], 'a') as calls:
                    calls.write('curl ' + arguments[-1] + '\\n')
                if not os.path.exists(source):
                    sys.exit(22)
                shutil.copyfile(source, target)
                """),
            'sha256sum': textwrap.dedent("""\
                #!/usr/bin/env python3
                import hashlib, sys
                print(hashlib.sha256(open(sys.argv[1], 'rb').read()).hexdigest() + '  ' + sys.argv[1])
                """),
        }
        for name, text in stubs.items():
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.program = self.base / 'nfa-inplace-update.py'
        self.program.write_text(textwrap.dedent("""\
            echo "program $*" >> "$CALLS"
            case "$1" in
                stage) echo "staged by the program"; exit "${STAGE_RC:-0}" ;;
            esac
            exit 0
            """))

    def run_job(self, *, container='yes', download='', tarball=None, **env):
        runner = self.literal
        for key, value in {
            '__TARBALL__': tarball or self.archive, '__DOWNLOAD__': download,
            '__CONTAINER__': container, '__INPLACE_TOOL__': self.program,
            '__FABRIC_LOCK__': self.base / 'fabric-api.lock',
            '__LOG__': self.log, '__PID__': self.base / 'pid',
            '__ACTIVE__': self.base / 'update.active', '__BACKUP__': '', '__JOB__': JOB,
        }.items():
            runner = runner.replace(key, str(value))
        self.assertNotRegex(runner, r'__[A-Z_]+__(?!:)')
        result = subprocess.run(
            ['bash', '-c', runner], capture_output=True, text=True, timeout=120,
            env=dict(os.environ, HOME=str(self.home), CALLS=str(self.calls), SITE=str(self.site),
                     PATH=f'{self.bin}{os.pathsep}{os.environ["PATH"]}',
                     NFA_INPLACE_RESTART_PAUSE='0', NFA_INPLACE_RESTART_WAIT='0', **env))
        return result, self.log.read_text()

    def program_calls(self):
        if not self.calls.exists():
            return []
        return [line for line in self.calls.read_text().splitlines() if line.startswith('program ')]

    def test_in_a_container_the_release_is_prepared_and_the_container_started_again(self):
        result, log = self.run_job()
        calls = self.program_calls()
        self.assertEqual(len(calls), 2, log)
        self.assertRegex(calls[0], r'^program stage --source %s/\.nfa-offline-src\.\w+/nfa-src '
                                   r'--log %s --job %s$' % (self.home, self.log, JOB))
        self.assertEqual(calls[1], 'program restart')
        self.assertIn('--- preparing NFA 9.9.9 for this container ---\nstaged by the program\n'
                      '--- preparation finished (exit 0) ---\n'
                      '--- starting the container again to put the release in place ---\n', log)
        # The installer of a native host has no part in it.
        self.assertFalse((self.home / 'installer-ran').exists())
        self.assertNotIn('./install.sh', log)
        # The extracted release is not left behind.
        self.assertEqual(list(self.home.glob('.nfa-offline-src.*')), [])

    def test_the_result_is_left_to_the_start_of_the_container(self):
        # Here the container does not go down: only then does the job write a result.
        result, log = self.run_job()
        self.assertEqual(result.returncode, 1)
        self.assertTrue(log.endswith(
            'ERROR: the container did not go down. Start it again on the host (docker restart): '
            'the release is put in place when it starts.\n__NFA_DONE__:1\n'), log)
        before = log[:log.index('ERROR: the container did not go down')]
        self.assertNotIn('__NFA_DONE__', before)

    def hold_fabric_lock(self, seconds):
        # As a detached playbook does: a process that inherited the lock.
        lock = self.base / 'fabric-api.lock'
        lock.touch()
        job = subprocess.Popen(
            ['bash', '-c', 'exec 9>>"$1"; flock 9; echo held; sleep "$2"; echo "playbook ended" >> "$3"',
             '_', str(lock), str(seconds), str(self.calls)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(job.stdout.close)
        self.addCleanup(job.wait)
        self.addCleanup(job.kill)
        self.assertEqual(job.stdout.readline(), 'held\n')

    def test_the_container_goes_down_only_after_a_running_playbook(self):
        # The restart ends every process of the container, a deploy with them.
        self.program.write_text(self.program.read_text().replace('exit 0\n', textwrap.dedent('''\
            flock -n "%s" true || echo "new jobs are kept out" >> "$CALLS"
            exit 0
            ''' % (self.base / 'fabric-api.lock'))))
        self.hold_fabric_lock(2)
        result, log = self.run_job()
        self.assertEqual(
            [line.split(' --source')[0] for line in self.calls.read_text().splitlines()],
            ['program stage', 'playbook ended', 'program restart', 'new jobs are kept out'], log)
        self.assertIn('--- preparation finished (exit 0) ---\n'
                      '--- waiting for a running deploy, diff, generate or device upgrade to finish ---\n'
                      '--- starting the container again to put the release in place ---\n', log)

    def test_a_playbook_that_does_not_end_keeps_the_container_up(self):
        self.hold_fabric_lock(60)
        result, log = self.run_job(NFA_UPDATE_LOCK_TIMEOUT='1')
        self.assertEqual(result.returncode, 1)
        self.assertEqual([call.split()[1] for call in self.program_calls()], ['stage'])
        self.assertTrue(log.endswith(
            'ERROR: it is still running, so the container was not started again. The release is '
            'prepared: restart the container on the host (docker restart) when the job has '
            'finished.\n__NFA_DONE__:1\n'), log)

    def test_a_release_that_is_refused_ends_the_job_and_starts_nothing_again(self):
        result, log = self.run_job(STAGE_RC='3')
        self.assertEqual(result.returncode, 3)
        self.assertEqual([call.split()[1] for call in self.program_calls()], ['stage'])
        self.assertTrue(log.endswith('--- preparation finished (exit 3) ---\n__NFA_DONE__:3\n'), log)

    def test_on_a_native_host_the_installer_runs_as_before(self):
        result, log = self.run_job(container='')
        self.assertEqual(result.returncode, 0, log)
        self.assertTrue((self.home / 'installer-ran').exists())
        self.assertEqual(self.program_calls(), [])
        self.assertTrue(log.endswith('__NFA_DONE__:0\n'))

    def download(self, **env):
        return self.run_job(download='https://updates.example/nfa-src.tar.gz',
                            tarball=self.home / '.nfa-state/update-download.tar.gz', **env)

    def test_the_online_update_downloads_the_archive_first(self):
        import shutil
        shutil.copyfile(self.archive, self.site / 'nfa-src.tar.gz')
        result, log = self.download()
        self.assertIn('=== NFA Update ', log)
        self.assertNotIn('Offline', log)
        self.assertIn('--- downloading https://updates.example/nfa-src.tar.gz ---\n', log)
        self.assertEqual([call.split()[1] for call in self.program_calls()], ['stage', 'restart'])
        self.assertEqual(self.calls.read_text().splitlines()[:2], [
            'curl https://updates.example/nfa-src.tar.gz',
            'curl https://updates.example/nfa-src.tar.gz.sha256'])
        # No checksum is published beside it: the download is used as it is.
        self.assertNotIn('SHA-256', log)
        # What was downloaded does not stay in the container.
        self.assertEqual(sorted(path.name for path in (self.home / '.nfa-state').iterdir()), [])

    def test_a_published_checksum_is_checked(self):
        import hashlib
        import shutil
        shutil.copyfile(self.archive, self.site / 'nfa-src.tar.gz')
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        (self.site / 'nfa-src.tar.gz.sha256').write_text(f'{digest}  nfa-src.tar.gz\n')
        result, log = self.download()
        self.assertIn('--- SHA-256 matches the one published beside the archive ---\n', log)
        self.assertEqual([call.split()[1] for call in self.program_calls()], ['stage', 'restart'])

    def test_a_checksum_in_capitals_is_the_same_checksum(self):
        import hashlib
        import shutil
        shutil.copyfile(self.archive, self.site / 'nfa-src.tar.gz')
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest().upper()
        (self.site / 'nfa-src.tar.gz.sha256').write_text(f'{digest}  nfa-src.tar.gz\n')
        result, log = self.download()
        self.assertIn('--- SHA-256 matches the one published beside the archive ---\n', log)

    def test_a_page_in_place_of_a_checksum_is_no_checksum(self):
        # A site that answers every path it does not have with a page.
        import shutil
        shutil.copyfile(self.archive, self.site / 'nfa-src.tar.gz')
        (self.site / 'nfa-src.tar.gz.sha256').write_text('<html><body>Not found</body></html>\n')
        result, log = self.download()
        self.assertNotIn('SHA-256', log)
        self.assertEqual([call.split()[1] for call in self.program_calls()], ['stage', 'restart'])

    def test_the_download_is_gone_before_the_container_goes_down(self):
        # The job is ended with the container and never reaches its own end.
        import shutil
        shutil.copyfile(self.archive, self.site / 'nfa-src.tar.gz')
        self.program.write_text(textwrap.dedent("""\
            echo "program $*" >> "$CALLS"
            ls -A "$HOME/.nfa-state" >> "$CALLS"
            exit 0
            """))
        self.download()
        self.assertEqual([line for line in self.calls.read_text().splitlines()
                          if 'update-download' in line], [])

    def test_the_log_says_which_restart_policies_bring_the_container_back(self):
        result, log = self.run_job()
        self.assertIn('    It comes back by a restart policy of unless-stopped (as in the guide) '
                      'or always.\n    With on-failure or without a policy it stays down: start it '
                      'on the host with docker start.\n', log)

    def test_an_archive_that_does_not_match_its_checksum_is_not_used(self):
        import shutil
        shutil.copyfile(self.archive, self.site / 'nfa-src.tar.gz')
        (self.site / 'nfa-src.tar.gz.sha256').write_text('0' * 64 + '  nfa-src.tar.gz\n')
        result, log = self.download()
        self.assertEqual(result.returncode, 1)
        self.assertTrue(log.endswith('ERROR: the archive does not match the SHA-256 published beside '
                                     'it; nothing was changed.\n__NFA_DONE__:1\n'), log)
        self.assertEqual(self.program_calls(), [])
        self.assertEqual(sorted(path.name for path in (self.home / '.nfa-state').iterdir()), [])

    def test_a_site_that_cannot_be_reached_points_at_the_upload(self):
        result, log = self.download()
        self.assertEqual(result.returncode, 1)
        self.assertTrue(log.endswith(
            'ERROR: the download failed. Where this container does not reach the site, download '
            'the archive on another machine and upload it under Offline update.\n__NFA_DONE__:1\n'),
            log)
        self.assertEqual(self.program_calls(), [])

    def test_the_download_allows_https_only_and_bounds_time_and_size(self):
        downloads = [line for line in self.literal.splitlines()
                     if 'curl ' in line and '"$DOWNLOAD' in line]
        # The archive and the checksum beside it.
        self.assertEqual(len(downloads), 2)
        for line in downloads:
            self.assertIn("--proto '=https' --proto-redir '=https'", line)
            self.assertIn('--max-time', line)
            self.assertIn('--max-filesize', line)


class SameAsTheImageTest(unittest.TestCase):
    """With the files of this repository: a container that was updated from
    inside has the files a container of the new image has."""

    def release(self, base, name, version):
        """This checkout as a release with another version, without copying it."""
        source = base / name
        source.mkdir()
        for entry in ('html', 'nfa', 'bin', 'etc', 'docker', 'install.sh', 'README.md', 'DOCKER.md', 'CHANGELOG.md'):
            (source / entry).symlink_to(ROOT / entry)
        (source / 'VERSION').write_text(f'{version}\n')
        return source

    def test_an_updated_container_has_the_files_of_the_new_image(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        stubs = base / 'stubs'
        stubs.mkdir()
        for name, text in STUBS.items():
            (stubs / name).write_text(text)
            (stubs / name).chmod(0o755)
        env = dict(os.environ, PATH=f'{stubs}{os.pathsep}{os.environ["PATH"]}')
        built = base / 'built-with-the-image'
        (built / 'var/www/html/monaco/vs').mkdir(parents=True)
        (built / 'var/www/html/monaco/vs/loader.js').write_text('// monaco\n')
        (built / 'var/www/html/css').mkdir()
        (built / 'var/www/html/css/js-yaml.min.js').write_text('// js-yaml\n')

        def layout(source, root):
            result = subprocess.run(
                ['bash', str(ROOT / 'docker/app-layout.sh'), str(source), str(root), str(built)],
                capture_output=True, text=True, env=env, timeout=300)
            self.assertEqual(result.returncode, 0, result.stderr[-2000:])

        # The container: created from the image of the older release, then
        # started, which links the inventory to the settings volume and
        # leaves data and a report behind.
        container = base / 'container'
        layout(self.release(base, 'older', '0.0.1'), container)
        for name, text in (('image-level', (ROOT / 'docker/IMAGE_LEVEL').read_text()),
                           ('image-version', '0.0.1\n')):
            path = container / 'usr/local/share/nfa' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        (container / 'home/nfa/nfa/config').mkdir()
        (container / 'home/nfa/nfa/config/devices.yaml').write_text('devices:\n  192.0.2.1: leaf-01\n')
        (container / 'home/nfa/nfa/devices.yaml').unlink()
        (container / 'home/nfa/nfa/devices.yaml').symlink_to('/home/nfa/nfa/config/devices.yaml')
        (container / 'home/nfa/nfa/system-config').mkdir()
        (container / 'home/nfa/nfa/monitor-results/report.json').write_text('{"kept": true}\n')
        (container / 'var/www/html/monitor-results/index.html').write_text('a published report\n')
        (container / 'var/www/html/.locks').mkdir()
        (container / 'usr/local/bin/ansible').write_text('#!/usr/bin/python3\n')
        mountinfo = base / 'mountinfo'
        mountinfo.write_text(f"36 35 98:0 / {container / 'home/nfa/nfa/config'} rw - ext4 /dev/x rw\n")
        env['NFA_INPLACE_MOUNTINFO'] = str(mountinfo)
        state = base / 'state'

        def tool(program, command, *arguments):
            result = subprocess.run(
                [sys.executable, str(program), command, '--root', str(container),
                 '--state-dir', str(state), *arguments],
                capture_output=True, text=True, env=env, timeout=600)
            return result

        staged = tool(TOOL, 'stage', '--source', str(self.release(base, 'newer', '9.9.9')))
        self.assertEqual(staged.returncode, 0, staged.stdout[-3000:] + staged.stderr[-2000:])
        booted = tool(state / 'tool.py', 'boot')
        self.assertEqual(booted.returncode, 10, booted.stdout + booted.stderr)
        self.assertEqual(tool(TOOL, 'started').returncode, 0)

        # A container of the image of the newer release.
        fresh = base / 'fresh'
        layout(base / 'newer', fresh)
        updated, image = listing(container), listing(fresh)
        kept = load_tool().KEEP
        inside_kept = lambda path: any(path == keep or path.startswith(keep + '/') for keep in kept)  # noqa: E731
        differing = sorted(path for path, entry in image.items()
                           if not inside_kept(path) and updated.get(path) != entry)
        self.assertEqual(differing, [])
        # Nothing of the older release is left in the two trees.
        left = sorted(path for path in updated
                      if path.startswith(('var/www/html/', 'home/nfa/nfa/'))
                      and not inside_kept(path) and path not in image)
        self.assertEqual(left, [])
        # What the container had beyond NFA's files is still there.
        self.assertEqual((container / 'home/nfa/nfa/monitor-results/report.json').read_text(),
                         '{"kept": true}\n')
        self.assertEqual((container / 'home/nfa/nfa/config/devices.yaml').read_text(),
                         'devices:\n  192.0.2.1: leaf-01\n')
        self.assertTrue((container / 'usr/local/bin/ansible').exists())
        self.assertEqual((container / 'var/www/html/VERSION').read_text(), '9.9.9\n')
        self.assertEqual((container / 'usr/local/share/nfa/image-version').read_text(), '0.0.1\n')


class AgreementTest(unittest.TestCase):
    """The program, the image, the Compose files, Setup and the guide say the same."""

    @classmethod
    def setUpClass(cls):
        cls.tool = load_tool()
        cls.guide = (ROOT / 'DOCKER.md').read_text(encoding='utf-8')
        cls.dockerfile = (ROOT / 'docker/Dockerfile').read_text(encoding='utf-8')
        cls.setup_api = (ROOT / 'html/setup-api.sh').read_text(encoding='utf-8')

    def test_what_the_guide_puts_on_volumes_inside_the_two_trees_is_never_replaced(self):
        import re
        sources = [(ROOT / 'docker' / name).read_text(encoding='utf-8')
                   for name in ('docker-compose.yml', 'docker-compose.provisioning.yml')]
        sources.append(self.guide)
        found = set()
        for text in sources:
            for path in re.findall(r':(/(?:var/www/html|home/nfa/nfa)/[A-Za-z0-9_./-]+)', text):
                found.add(path.strip('/'))
        # Single files that a deployment may mount are left alone as mounts.
        directories = {path for path in found if '.' not in path.rsplit('/', 1)[1]}
        self.assertGreaterEqual(len(directories), 9)
        uncovered = {path for path in directories
                     if not any(path == kept or path.startswith(kept + '/') for kept in self.tool.KEEP)}
        self.assertEqual(uncovered, set())
        self.assertEqual(set(self.tool.KEEP) - directories, set())
        for tree in self.tool.TREES:
            self.assertTrue(any(path.startswith(tree + '/') for path in self.tool.KEEP))
        for path in self.tool.KEEP:
            self.assertTrue(path.startswith(self.tool.TREES), path)

    def test_the_guide_names_every_directory_that_is_kept(self):
        step = self.guide[self.guide.index('3. Before any service runs'):
                          self.guide.index('4. The start script of the release runs')]
        for path in self.tool.KEEP:
            self.assertIn(f"`{path.rsplit('/', 1)[1]}`", step, path)

    def test_the_image_has_the_program_where_setup_and_the_start_script_look_for_it(self):
        path = '/usr/local/libexec/nfa-inplace-update.py'
        self.assertIn(f'COPY --chown=root:root docker/inplace-update.py {path}\n', self.dockerfile)
        self.assertIn(f"INPLACE_TOOL = '{path}'\n", self.setup_api)
        self.assertIn(f'python3 {path} started --state-dir "$NFA_INPLACE_DIR"', ENTRYPOINT)
        self.assertIn(f'`sudo docker exec nfa test -f {path}`', self.guide.replace('\n', ' '))
        self.assertIn(f"INPLACE_STATUS = '{self.tool.STATE_DIR}/status.json'\n", self.setup_api)
        self.assertIn(f'NFA_INPLACE_DIR="${{NFA_INPLACE_DIR:-{self.tool.STATE_DIR}}}"\n', ENTRYPOINT)

    def test_the_image_says_which_one_it_is_where_the_program_reads_it(self):
        for name, source in ((self.tool.IMAGE_LEVEL, 'docker/IMAGE_LEVEL'),
                             (self.tool.IMAGE_VERSION, 'VERSION')):
            self.assertIn(f'COPY --chown=root:root {source} /{name}\n', self.dockerfile)
        self.assertIn('`sudo docker exec nfa cat /usr/local/share/nfa/image-version`',
                      self.guide.replace('\n', ' '))

    def test_setup_and_the_program_ask_for_the_same_volume(self):
        self.assertEqual(self.tool.CONFIG_DIR, 'home/nfa/nfa/config')
        self.assertIn("inplace_update_is_mounted(os.path.join(nfa_dir, 'config'))", self.setup_api)
        # ... which reads the mount table the program reads.
        self.assertIn("INPLACE_MOUNTINFO = '/proc/self/mountinfo'\n", self.setup_api)
        self.assertIn("os.environ.get('NFA_INPLACE_MOUNTINFO', '/proc/self/mountinfo')",
                      TOOL.read_text())
        # Both send a container without it to the same part of the guide.
        words = 'Use the steps for a container without volumes under Updating in DOCKER.md'
        self.assertIn(words, TOOL.read_text().replace("'\n                      '", ''))
        self.assertIn(words, self.setup_api.replace("'\n                'to those of the image. ", '')
                      .replace("'\n                '", ''))
        self.assertIn('[Legacy or direct `docker run` migration](#legacy-or-direct-docker-run-migration)',
                      self.guide)

    def setup_refusal(self, *mounted):
        """What Setup itself says about a container with these mount points."""
        import types
        source = self.setup_api[self.setup_api.index('def inplace_update_is_mounted(path):'):
                                self.setup_api.index('def inplace_update_info():')]
        with tempfile.TemporaryDirectory() as tmp:
            table = Path(tmp) / 'mountinfo'
            table.write_text(''.join(f'36 35 98:0 / {point} rw,noatime - ext4 /dev/x rw\n'
                                     for point in ('/',) + mounted))
            program = Path(tmp) / 'nfa-inplace-update.py'
            program.write_text('')
            # The mount table decides here, not the machine the test runs on.
            path = types.SimpleNamespace(ismount=lambda _path: False, join=os.path.join,
                                         dirname=os.path.dirname, isfile=os.path.isfile)
            scope = {'os': types.SimpleNamespace(path=path), 're': re,
                     'web_root': '/var/www/html', 'nfa_dir': '/home/nfa/nfa',
                     'INPLACE_TOOL': str(program), 'INPLACE_MOUNTINFO': str(table),
                     'INPLACE_ROOT': '/', 'INPLACE_HOST_UPDATE': self.tool.HOST_UPDATE}
            exec(source, scope)  # noqa: S102 - the two functions of setup-api.sh
            return scope['inplace_update_blocked']()

    def test_setup_and_the_program_refuse_a_tree_on_a_volume_in_the_same_words(self):
        self.assertEqual(self.tool.TREES, ('var/www/html', 'home/nfa/nfa'))
        self.assertIn("\nINPLACE_ROOT = '/'\n", self.setup_api)
        self.assertIn("INPLACE_HOST_UPDATE = ('Update on the host that runs the container, with the steps under '\n"
                      "                       'Updating in DOCKER.md.')\n", self.setup_api)
        # As the guide has it: volumes inside the trees.
        self.assertEqual(self.setup_refusal('/home/nfa/nfa/config', '/home/nfa/nfa/monitor-results',
                                            '/var/www/html/configs', '/home/nfa/.ssh'), '')
        for mounted, tree in (('/var/www/html', '/var/www/html'), ('/home/nfa/nfa', '/home/nfa/nfa'),
                              ('/home/nfa', '/home/nfa/nfa'), ('/var', '/var/www/html')):
            with self.subTest(mounted=mounted):
                words = (f'{tree} of this container is on a volume of its own (mounted on {mounted}). '
                         'A release put in from inside would replace what that volume holds. '
                         + self.tool.HOST_UPDATE)
                self.assertEqual(self.setup_refusal('/home/nfa/nfa/config', mounted), words)
                # The program, asked about the same container.
                with tempfile.TemporaryDirectory() as tmp:
                    root = os.path.realpath(tmp)
                    deployment = self.tool.Deployment(root, os.path.join(root, 'state'),
                                                      mounts={root + mounted})
                    self.assertEqual(self.tool.volume_under(deployment, tree.lstrip('/')), mounted)
                self.assertIn("raise Refused(f'/{tree} of this container is on a volume of its own (mounted on '\n"
                              "                          f'{volume}). A release put in from inside would replace what that '\n"
                              "                          'volume holds. ' + HOST_UPDATE)", TOOL.read_text())
        # Without settings on a volume, Setup still says that.
        self.assertIn('keeps its settings inside itself', self.setup_refusal())

    def test_the_guide_says_when_a_release_is_kept_and_what_is_refused(self):
        inside = ' '.join(self.guide[self.guide.index('\n### From inside the container\n'):
                                     self.guide.index('\n### On the host\n')].split())
        self.assertIn('It also refuses a container in which the web root (`/var/www/html`) or '
                      '`/home/nfa/nfa` is a volume or a bind mount as a whole', inside)
        self.assertIn("Once its web server answers (the request of the image's health check, asked "
                      'every two seconds) the update is kept', inside)
        self.assertIn('        while sleep 2; do\n', ENTRYPOINT)
        self.assertIn('That includes a release whose nginx cannot take its port.', inside)
        self.assertIn('Should putting the files back fail as well (a full disk, for one), their copy '
                      'is kept and every later start tries again. Until one succeeds nothing of NFA '
                      'starts and no page answers: `sudo docker logs nfa` has the reason.', inside)
        self.assertIn("last.state === 'restoring'", (ROOT / 'html/setup.html').read_text(encoding='utf-8'))

    def test_the_download_is_the_archive_the_guide_names(self):
        self.assertIn("INPLACE_SOURCE_URL = 'https://aliaydemir.com/nfa-src.tar.gz'\n", self.setup_api)
        self.assertIn('**Update NFA** downloads <https://aliaydemir.com/nfa-src.tar.gz>', self.guide)

    def test_the_check_on_a_docker_host_is_named_where_images_are_checked(self):
        script = ROOT / 'docker/test-inplace-update.sh'
        self.assertTrue(os.access(script, os.X_OK))
        building = self.guide[self.guide.index('\n## Building and checking an image\n'):
                              self.guide.index('\n## Streaming telemetry\n')]
        self.assertIn('\nsudo bash docker/test-inplace-update.sh nfa:latest\n', building)
        text = script.read_text(encoding='utf-8')
        self.assertIn('TOOL=/usr/local/libexec/nfa-inplace-update.py\n', text)
        self.assertIn('/var/lib/nfa-inplace/status.json', text)
        # It breaks a release after the hook, where a release may differ.
        self.assertIn(self.tool.HOOK_ENDS.strip(), text)
        # A port that is taken: the last line of the start script is what it moves.
        self.assertIn('make_release port-taken 90.0.4 hold_the_port\n', text)
        self.assertIn("""    [ "$(tail -n 1 "$script")" = "exec nginx -g 'daemon off;'" ] || return 1\n""", text)
        self.assertTrue(ENTRYPOINT.endswith("\nexec nginx -g 'daemon off;'\n"))
        self.assertIn('gives it a release that does not start and one whose nginx cannot take its port',
                      ' '.join(building.split()))


class RootOnlyTest(unittest.TestCase):
    @unittest.skipIf(os.geteuid() == 0, 'runs as root')
    def test_the_program_does_not_touch_a_real_container_as_another_user(self):
        result = subprocess.run([sys.executable, str(TOOL), 'started'], capture_output=True,
                                text=True, timeout=60)
        self.assertEqual(result.returncode, 77)
        self.assertIn('has to run as root', result.stderr)


if __name__ == '__main__':
    unittest.main()
