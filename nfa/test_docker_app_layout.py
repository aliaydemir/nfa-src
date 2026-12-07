"""The files of NFA are laid out by two recipes that have to say the same.

docker/Dockerfile builds the image. docker/app-layout.sh builds the same
files under another root, for an update made from inside a container (Setup
→ Update NFA). An instruction changed in one and not in the other would give
a container that was updated in place other files than a container of the
new image: the tests below hold every COPY and every RUN of the Dockerfile
that writes NFA's files against its line of the script, in order.

What is left of the Dockerfile is the base of the image: packages, users,
defaults. An update from inside cannot change it. Its fingerprint is
recorded here beside docker/IMAGE_LEVEL, so that a change to the base is a
decision about that number and not an accident.
"""

import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = (ROOT / 'docker' / 'Dockerfile').read_text(encoding='utf-8')
SCRIPT_PATH = ROOT / 'docker' / 'app-layout.sh'
SCRIPT = SCRIPT_PATH.read_text(encoding='utf-8')
IMAGE_LEVEL = (ROOT / 'docker' / 'IMAGE_LEVEL').read_text(encoding='utf-8')

# The base of the image as it was when docker/IMAGE_LEVEL got its number.
#
# If this fails after a change to the Dockerfile: the base of the image has
# changed. A container that is updated from inside keeps the base it was
# created with. If NFA from this release on does not run on the old base (a
# new package, another Python module, a changed user or sudo rule), raise
# docker/IMAGE_LEVEL: every older image then refuses the release and names
# the update on the host. Record the new fingerprint here either way.
#
# If it fails after a change to the first lines of docker-entrypoint.sh, down
# to "update hook ends": older images refuse the release whatever the level,
# because their start script begins differently. Avoid it; where it cannot be
# avoided, raise docker/IMAGE_LEVEL as well, so that the refusal names the
# image.
BASE_LEVEL = '1\n'
BASE_FINGERPRINT = '872ba97813fff2bdf9b2189a42bb7636682cb57c2b471745b7f9196b0d24c9b3'

# What the Dockerfile copies that is no part of a release's files.
BASE_COPIES = {
    ('docker/dotf/exa-${TARGETARCH}', '/usr/bin/exa'),
    ('docker/dotf/nanorc', '/etc/nanorc'),
    ('docker/dotf/bashrc', '/etc/bash.bashrc'),
    ('docker/dotf/UTC', '/etc/localtime'),
    ('etc/tmux.conf', '/etc/tmux.conf'),
    ('docker/IMAGE_LEVEL', '/usr/local/share/nfa/image-level'),
    ('VERSION', '/usr/local/share/nfa/image-version'),
}


def squeeze(text):
    return re.sub(r'\s+', ' ', text.replace('\\\n', ' ')).strip()


def dockerfile_instructions(text=DOCKERFILE):
    """(keyword, arguments) of every instruction, comments and continuations folded."""
    lines = [line for line in text.splitlines() if not line.lstrip().startswith('#')]
    folded, current = [], ''
    for line in lines:
        if line.rstrip().endswith('\\'):
            current += line.rstrip()[:-1] + ' '
            continue
        current += line
        if current.strip():
            folded.append(squeeze(current))
        current = ''
    assert not current.strip(), 'the Dockerfile ends inside a continued line'
    return [tuple(item.split(' ', 1)) for item in folded]


def recipe_lines():
    body = re.search(r'(?m)^recipe\(\) \{\n(.*?)^\}\n', SCRIPT, re.S).group(1)
    return [tuple(line.split()) for line in body.splitlines() if line.strip()]


def step_text(name):
    body = re.search(r'(?m)^app_step_%s\(\) \{\n(.*?)^\}\n' % re.escape(name), SCRIPT, re.S)
    assert body, f'app_step_{name} is missing from docker/app-layout.sh'
    return squeeze(body.group(1).replace('$R', ''))


def compare(dockerfile=DOCKERFILE):
    """Walk both recipes. Returns the base instructions of the Dockerfile."""
    recipe = [line for line in recipe_lines() if line[0] != 'carry']
    position, base = 0, []
    for keyword, arguments in dockerfile_instructions(dockerfile):
        if keyword == 'COPY':
            source, target = arguments.replace('--chown=root:root ', '').split()
            if position < len(recipe) and recipe[position] == ('copy', source, target):
                position += 1
            elif (source, target) in BASE_COPIES:
                base.append(f'COPY {arguments}')
            else:
                raise AssertionError(
                    f'COPY {arguments} is neither the next line of recipe() in docker/app-layout.sh '
                    f'(that is {recipe[position] if position < len(recipe) else "nothing"}) nor a base file')
        elif keyword == 'RUN':
            rest = arguments
            while position < len(recipe) and recipe[position][0] == 'step':
                text = step_text(recipe[position][1])
                if text not in rest:
                    break
                rest = rest.replace(text, '', 1).strip()
                rest = re.sub(r'^&& ', '', rest)
                position += 1
            if rest:
                base.append(f'RUN {rest}')
        else:
            base.append(f'{keyword} {arguments}')
    if position != len(recipe):
        raise AssertionError(f'{recipe[position]} of recipe() in docker/app-layout.sh has no '
                             'instruction in the Dockerfile at that place')
    return base


class RecipeMirrorsDockerfileTest(unittest.TestCase):
    def test_every_file_instruction_of_the_dockerfile_has_its_line_in_the_script(self):
        base = compare()
        # What is left to the base, by how each RUN begins. A RUN that is new
        # here either writes NFA's files and belongs in docker/app-layout.sh
        # as well, or is part of the base: then it is named here, and
        # BASE_FINGERPRINT asks about docker/IMAGE_LEVEL.
        runs = [item[4:] for item in base if item.startswith('RUN ')]
        begins = [
            'apt-get update && apt-get install -y --no-install-recommends nginx fcgiwrap ',
            'chmod 755 /usr/bin/exa ',
            'mkdir -p /run/sshd ',
            'useradd -m -s /bin/bash -G www-data nfa ',
            'echo "www-data ALL=(nfa) NOPASSWD: ',
            'mkdir -p /home/nfa/.ssh ',
            'install -d -o nfa -g nfa -m 0755 /home/nfa/netagent',
            'MONACO_VERSION="0.45.0" ',
            'mkdir -p /etc/dhcp /var/lib/dhcp /var/run ',
            "printf '%s\\n' '# NFA Configuration (Docker)' ",
            'ADMIN_HASH=$(echo -n "admin" ',
            "printf '{}\\n' > /var/lib/nfa/ai/analysis.json ",
        ]
        self.assertEqual(len(runs), len(begins), [run[:60] for run in runs])
        for run, begin in zip(runs, begins):
            self.assertTrue(run.startswith(begin), (run[:80], begin))

    def test_a_changed_run_step_is_noticed(self):
        changed = DOCKERFILE.replace('find /var/www/html -type f -exec chmod 664',
                                     'find /var/www/html -type f -exec chmod 644')
        self.assertNotEqual(changed, DOCKERFILE)
        with self.assertRaisesRegex(AssertionError, 'web_permissions'):
            compare(changed)

    def test_a_new_copy_is_noticed(self):
        changed = DOCKERFILE.replace('COPY bin/ /usr/local/bin/\n',
                                     'COPY bin/ /usr/local/bin/\nCOPY tools/ /usr/local/tools/\n')
        self.assertNotEqual(changed, DOCKERFILE)
        with self.assertRaisesRegex(AssertionError, 'COPY tools/ /usr/local/tools/'):
            compare(changed)

    def test_a_new_run_step_is_left_to_the_base_where_it_is_counted(self):
        changed = DOCKERFILE.replace('EXPOSE 80 2033\n',
                                     'RUN rm -f /var/www/html/old.html\nEXPOSE 80 2033\n')
        self.assertNotEqual(changed, DOCKERFILE)
        base = compare(changed)
        self.assertIn('RUN rm -f /var/www/html/old.html', base)
        # ... one RUN more than the first test of this class knows, and
        # another fingerprint than ImageBaseTest holds.
        self.assertEqual(len(base), len(compare()) + 1)

    def test_the_steps_keep_the_order_of_the_dockerfile(self):
        steps = [line[1] for line in recipe_lines() if line[0] == 'step']
        self.assertEqual(steps, ['directories', 'nginx_site', 'web_permissions', 'bin_permissions',
                                 'home_permissions', 'libexec_directory', 'libexec_permissions',
                                 'topology_files', 'empty_inventory', 'web_caches',
                                 'entrypoint_permissions', 'vrf_permissions',
                                 'netagent_permissions', 'inplace_permissions'])
        defined = re.findall(r'(?m)^app_step_(\w+)\(\) \{$', SCRIPT)
        self.assertEqual(sorted(defined), sorted(steps))

    def test_what_the_image_downloads_at_build_time_is_carried_from_the_container(self):
        carried = [line[1] for line in recipe_lines() if line[0] == 'carry']
        self.assertEqual(carried, ['/var/www/html/monaco', '/var/www/html/css/js-yaml.min.js'])
        monaco = next(arguments for keyword, arguments in dockerfile_instructions()
                      if keyword == 'RUN' and 'monaco-editor' in arguments)
        for path in ('/var/www/html/monaco', '/var/www/html/css/js-yaml.min.js'):
            self.assertIn(path, monaco)
        # They are carried before the step that sets the modes of the web root.
        lines = recipe_lines()
        self.assertLess(lines.index(('carry', '/var/www/html/css/js-yaml.min.js')),
                        lines.index(('step', 'web_permissions')))


class ImageBaseTest(unittest.TestCase):
    def test_the_base_of_the_image_is_the_one_the_level_was_given_for(self):
        # The start script down to the end of its update hook counts as base:
        # a release is only put into a container whose image begins the same.
        entrypoint = (ROOT / 'docker' / 'docker-entrypoint.sh').read_text(encoding='utf-8')
        marker = '# ─── update hook ends ───\n'
        head = entrypoint[:entrypoint.index(marker) + len(marker)]
        fingerprint = hashlib.sha256(('\n'.join(compare()) + '\n' + head).encode('utf-8')).hexdigest()
        self.assertEqual(
            (IMAGE_LEVEL, fingerprint), (BASE_LEVEL, BASE_FINGERPRINT),
            'The base of the image changed (docker/Dockerfile outside the steps that '
            'docker/app-layout.sh repeats), or docker/IMAGE_LEVEL did. Read the comment at '
            'BASE_FINGERPRINT in this file.')

    def test_the_level_is_one_whole_number(self):
        self.assertRegex(IMAGE_LEVEL, r'\A[1-9][0-9]{0,5}\n\Z')

    def test_the_image_keeps_its_own_level_and_version_outside_what_an_update_replaces(self):
        self.assertIn('COPY --chown=root:root docker/IMAGE_LEVEL /usr/local/share/nfa/image-level\n',
                      DOCKERFILE)
        self.assertIn('COPY --chown=root:root VERSION /usr/local/share/nfa/image-version\n', DOCKERFILE)
        self.assertNotIn('/usr/local/share/nfa', SCRIPT)


STUBS = {
    # Ownership cannot be set by the user who runs the tests.
    'chown': '#!/bin/sh\nexit 0\n',
    'install': textwrap.dedent('''\
        #!/bin/sh
        # install -d -o root -g root -m MODE DIR
        mode=755; dir=
        while [ "$#" -gt 0 ]; do
            case "$1" in
                -d) ;;
                -o|-g) shift ;;
                -m) shift; mode=$1 ;;
                *) dir=$1 ;;
            esac
            shift
        done
        mkdir -p "$dir" && chmod "$mode" "$dir"
        '''),
    'stat': textwrap.dedent('''\
        #!/usr/bin/env python3
        # stat -c '%u:%g:%a' FILE, as root would see a file of root.
        import os, sys
        assert sys.argv[1:3] == ['-c', '%u:%g:%a'], sys.argv
        print('0:0:%o' % (os.stat(sys.argv[3]).st_mode & 0o7777))
        '''),
}


class LayoutTest(unittest.TestCase):
    """Run the script on the repository, with a root of its own."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        base = Path(cls.tmp.name).resolve()
        cls.bin = base / 'stubs'
        cls.bin.mkdir()
        for name, text in STUBS.items():
            (cls.bin / name).write_text(text)
            (cls.bin / name).chmod(0o755)
        cls.live = base / 'live'
        (cls.live / 'var/www/html/monaco/vs').mkdir(parents=True)
        (cls.live / 'var/www/html/monaco/vs/loader.js').write_text('// monaco\n')
        (cls.live / 'var/www/html/css').mkdir()
        (cls.live / 'var/www/html/css/js-yaml.min.js').write_text('// js-yaml\n')
        cls.stage = base / 'stage'
        cls.result = cls.run_layout(ROOT, cls.stage, cls.live)

    @classmethod
    def run_layout(cls, source, stage, live):
        env = dict(os.environ, PATH=f'{cls.bin}{os.pathsep}{os.environ["PATH"]}')
        return subprocess.run(['bash', str(SCRIPT_PATH), str(source), str(stage), str(live)],
                              capture_output=True, text=True, env=env, timeout=300)

    def mode(self, relative):
        return stat.S_IMODE((self.stage / relative).lstat().st_mode)

    def test_the_script_lays_out_the_release(self):
        self.assertEqual(self.result.returncode, 0, self.result.stderr[-2000:])
        version = (ROOT / 'VERSION').read_text().strip()
        self.assertIn(f'NFA {version} is laid out under {self.stage}', self.result.stdout)
        self.assertEqual((self.stage / 'var/www/html/VERSION').read_text().strip(), version)

    def test_the_web_root_has_the_modes_of_the_image(self):
        web = self.stage / 'var/www/html'
        self.assertEqual(self.mode('var/www/html/index.html'), 0o664)
        self.assertEqual(self.mode('var/www/html/setup-api.sh'), 0o775)
        self.assertEqual(self.mode('var/www/html/topology'), 0o775)
        for name in ('device-cache.json', 'fabric-scan-cache.json', 'discovery-cache.json',
                     'inventory.json'):
            self.assertEqual((web / name).read_text(), '{}\n')
            self.assertEqual(self.mode(f'var/www/html/{name}'), 0o664)
        # What the image downloads when it is built comes from the container.
        self.assertEqual((web / 'monaco/vs/loader.js').read_text(), '// monaco\n')
        self.assertEqual((web / 'css/js-yaml.min.js').read_text(), '// js-yaml\n')
        self.assertEqual(self.mode('var/www/html/css/js-yaml.min.js'), 0o664)
        for name in ('hstr', 'configs', 'monitor-results', 'generated_config_folder',
                     'provision-uploads'):
            self.assertTrue((web / name).is_dir(), name)

    def test_the_topology_files_are_in_the_web_root_and_linked_from_the_container_path(self):
        for name in ('topology.dot', 'topology_config.yaml'):
            self.assertTrue((self.stage / 'var/www/html' / name).is_file())
            self.assertFalse((self.stage / 'var/www/html' / name).is_symlink())
            link = self.stage / 'home/nfa/nfa' / name
            self.assertTrue(link.is_symlink())
            # The link is for the container, where the stage is put in place.
            self.assertEqual(os.readlink(link), f'/var/www/html/{name}')
        self.assertEqual(os.readlink(self.stage / 'etc/nginx/sites-enabled/nfa'),
                         '/etc/nginx/sites-available/nfa')

    def test_the_inventory_is_empty_and_the_sample_is_beside_it(self):
        home = self.stage / 'home/nfa/nfa'
        self.assertEqual((home / 'devices.yaml.example').read_text(),
                         (ROOT / 'nfa/devices.yaml').read_text())
        live = (home / 'devices.yaml').read_text()
        self.assertTrue(live.endswith('devices: {}\n'))
        self.assertIn('# No devices yet.', live)
        self.assertEqual(self.mode('home/nfa/nfa/devices.yaml'), 0o664)

    def test_the_root_owned_programs_are_outside_the_service_tree(self):
        home = self.stage / 'home/nfa/nfa'
        for name in ('backup_import.py', 'auth_users.py', 'config_provenance.py'):
            self.assertFalse((home / name).exists(), name)
        libexec = self.stage / 'usr/local/libexec'
        self.assertEqual(sorted(path.name for path in libexec.iterdir()), [
            'nfa-auth-users.py', 'nfa-backup-import.py', 'nfa-config-provenance.py',
            'nfa-inplace-update.py', 'nfa-install-library.sh', 'nfa-netagent-service',
            'nfa-notifications-shipped.yaml', 'nfa-setup-safety.py'])
        for path in libexec.iterdir():
            expected = 0o644 if path.name.endswith('.yaml') else 0o755
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), expected, path.name)
        self.assertEqual((libexec / 'nfa-install-library.sh').read_bytes(),
                         (ROOT / 'install.sh').read_bytes())
        self.assertEqual((libexec / 'nfa-notifications-shipped.yaml').read_bytes(),
                         (ROOT / 'nfa/notifications.yaml').read_bytes())

    def test_the_commands_and_the_start_script_are_there(self):
        tracked = subprocess.run(['git', 'ls-files', 'bin'], cwd=ROOT, capture_output=True,
                                 text=True, check=True).stdout.split()
        names = sorted(Path(name).name for name in tracked) + ['curl', 'nfa-vrf']
        staged = sorted(path.name for path in (self.stage / 'usr/local/bin').iterdir())
        self.assertEqual(staged, sorted(names))
        for name in staged:
            self.assertEqual(self.mode(f'usr/local/bin/{name}'), 0o755, name)
        self.assertEqual((self.stage / 'usr/local/bin/curl').read_bytes(),
                         (ROOT / 'docker/curl-vrf').read_bytes())
        self.assertEqual((self.stage / 'docker-entrypoint.sh').read_bytes(),
                         (ROOT / 'docker/docker-entrypoint.sh').read_bytes())
        self.assertTrue(self.mode('docker-entrypoint.sh') & 0o111)
        self.assertEqual((self.stage / 'etc/nginx/sites-available/nfa').read_bytes(),
                         (ROOT / 'etc/nginx/sites-available/nfa').read_bytes())

    def test_scripts_of_the_service_tree_can_be_run(self):
        self.assertEqual(self.mode('home/nfa/nfa/monitor.sh') & 0o755, 0o755)
        self.assertEqual(self.mode('home/nfa/nfa/generate_topology.py') & 0o755, 0o755)
        for name in ('monitor-results/fabric-tables', 'lldp-results', 'alert-states'):
            self.assertTrue((self.stage / 'home/nfa/nfa' / name).is_dir(), name)

    def test_the_guide_has_the_two_documents_of_the_release(self):
        # html/guide.html shows them; they are the files of the release, not
        # copies kept under html/, and the web server reads them like a page.
        for name in ('README.md', 'DOCKER.md'):
            self.assertEqual((self.stage / 'var/www/html/guide' / name).read_bytes(),
                             (ROOT / name).read_bytes(), name)
            self.assertEqual(self.mode(f'var/www/html/guide/{name}'), 0o664, name)
        self.assertEqual((self.stage / 'var/www/html/guide/map.json').read_bytes(),
                         (ROOT / 'html/guide/map.json').read_bytes())
        self.assertEqual(self.mode('var/www/html/guide'), 0o775)

    def test_what_dockerignore_keeps_out_of_the_image_is_not_laid_out(self):
        for path in self.stage.rglob('*'):
            self.assertNotEqual(path.name, '__pycache__', path)
            self.assertFalse(path.name.endswith('.pyc'), path)

    def test_only_the_paths_of_the_image_are_written(self):
        self.assertEqual(sorted(path.name for path in self.stage.iterdir()),
                         ['docker-entrypoint.sh', 'etc', 'home', 'usr', 'var'])
        self.assertEqual(sorted(str(path.relative_to(self.stage))
                                for path in (self.stage / 'etc').rglob('*') if not path.is_dir()),
                         ['etc/nginx/sites-available/nfa', 'etc/nginx/sites-enabled/nfa'])
        self.assertEqual(sorted(path.name for path in (self.stage / 'usr/local').iterdir()),
                         ['bin', 'libexec'])
        self.assertEqual(sorted(path.name for path in (self.stage / 'home/nfa').iterdir()), ['nfa'])


class RefusalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.bin = self.base / 'stubs'
        self.bin.mkdir()
        for name, text in STUBS.items():
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)

    def run_layout(self, source, stage, live):
        env = dict(os.environ, PATH=f'{self.bin}{os.pathsep}{os.environ["PATH"]}')
        return subprocess.run(['bash', str(SCRIPT_PATH), str(source), str(stage), str(live)],
                              capture_output=True, text=True, env=env, timeout=300)

    def small_release(self):
        """As little of a release as the script takes, so that a run is quick."""
        source = self.base / 'release'
        for name in ('html', 'nfa', 'bin', 'docker', 'etc/nginx/sites-available'):
            (source / name).mkdir(parents=True)
        (source / 'VERSION').write_text('9.9.9\n')
        (source / 'README.md').write_text('# NFA\n')
        (source / 'DOCKER.md').write_text('# Docker deployment guide\n')
        (source / 'install.sh').write_text('#!/bin/bash\n')
        (source / 'html/index.html').write_text('<html></html>\n')
        (source / 'html/setup_safety.py').write_text('# safety\n')
        (source / 'html/css').mkdir()
        (source / 'bin/nfa').write_text('#!/bin/bash\n')
        (source / 'etc/nginx/sites-available/nfa').write_text('server {}\n')
        for name in ('backup_import.py', 'auth_users.py', 'config_provenance.py',
                     'notifications.yaml', 'topology.dot', 'topology_config.yaml'):
            (source / 'nfa' / name).write_text(f'# {name}\n')
        (source / 'nfa/devices.yaml').write_text('defaults:\n  username: cumulus\ndevices:\n  192.0.2.1: leaf-01\n')
        for name in ('docker-entrypoint.sh', 'nfa-vrf', 'curl-vrf', 'nfa-netagent-service',
                     'inplace-update.py'):
            (source / 'docker' / name).write_text('#!/bin/sh\n')
        return source

    def live_root(self, *, monaco=True, js_yaml=True):
        live = self.base / 'live'
        (live / 'var/www/html/css').mkdir(parents=True)
        if monaco:
            (live / 'var/www/html/monaco').mkdir()
        if js_yaml:
            (live / 'var/www/html/css/js-yaml.min.js').write_text('// js-yaml\n')
        return live

    def test_a_small_release_is_laid_out(self):
        result = self.run_layout(self.small_release(), self.base / 'stage', self.live_root())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.base / 'stage/var/www/html/VERSION').read_text(), '9.9.9\n')

    def test_a_stage_that_holds_something_is_left_alone(self):
        stage = self.base / 'stage'
        stage.mkdir()
        (stage / 'kept').write_text('mine\n')
        result = self.run_layout(self.small_release(), stage, self.live_root())
        self.assertEqual(result.returncode, 65)
        self.assertIn('the stage root is not empty', result.stderr)
        self.assertEqual(sorted(path.name for path in stage.iterdir()), ['kept'])

    def test_the_stage_has_to_be_a_plain_absolute_path(self):
        for stage in ('stage', str(self.base / 'with space'), str(self.base / 'a$b')):
            result = self.run_layout(self.small_release() if not (self.base / 'release').exists()
                                     else self.base / 'release', stage, self.live_root()
                                     if not (self.base / 'live').exists() else self.base / 'live')
            self.assertEqual(result.returncode, 64, stage)

    def test_what_is_not_a_release_is_refused(self):
        source = self.small_release()
        (source / 'VERSION').unlink()
        result = self.run_layout(source, self.base / 'stage', self.live_root())
        self.assertEqual(result.returncode, 65)
        self.assertIn('is not an NFA release', result.stderr)
        self.assertFalse((self.base / 'stage').exists())

    def test_a_container_without_the_editor_of_its_image_stops_the_layout(self):
        result = self.run_layout(self.small_release(), self.base / 'stage',
                                 self.live_root(js_yaml=False))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('missing in this container: /var/www/html/css/js-yaml.min.js', result.stderr)

    def test_a_failing_step_stops_the_layout(self):
        source = self.small_release()
        (source / 'nfa/topology.dot').unlink()
        result = self.run_layout(source, self.base / 'stage', self.live_root())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('app-layout: step topology_files failed', result.stderr)
        self.assertNotIn('is laid out under', result.stdout)

    def test_a_release_without_one_of_its_files_stops_the_layout(self):
        source = self.small_release()
        (source / 'docker/nfa-vrf').unlink()
        result = self.run_layout(source, self.base / 'stage', self.live_root())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('missing in the release: docker/nfa-vrf', result.stderr)

    def test_a_release_without_a_document_of_the_guide_stops_the_layout(self):
        # As a COPY of a missing file stops the build of the image.
        source = self.small_release()
        (source / 'DOCKER.md').unlink()
        result = self.run_layout(source, self.base / 'stage', self.live_root())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('missing in the release: DOCKER.md', result.stderr)


if __name__ == '__main__':
    unittest.main()
