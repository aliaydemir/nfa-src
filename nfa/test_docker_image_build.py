"""What docker/docker-build.sh leaves next to the image archive and prints.

The guide tells operators to verify a published SHA-256 before loading the
archive, so the build writes one next to it (sha256sum, or shasum where that is
missing).  The closing lines point at the guide's Quick start instead of a
`docker run` line that fits no documented deployment, and remind the releaser
of the one check that needs a Cumulus switch.  The copy hint among them names
the checksum file with the archive, so the pair travels together.

The export tests run the actual archive and checksum publication steps using
a stand-in for Docker. The version checks also cover the Dockerfile fallback.
"""

from pathlib import Path
import fcntl
import gzip
import hashlib
import io
import json
import os
import re
import select
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
BUILD_SCRIPT = (ROOT / 'docker/docker-build.sh').read_text()
DOCKERFILE = (ROOT / 'docker/Dockerfile').read_text()
DOCKER_DOC = (ROOT / 'DOCKER.md').read_text()

UPLOAD_HINT = re.search(r'(?ms)^if \[ -n "\$\{CHECKSUM_FILE\}" \]; then\n'
                        r'[^\n]*"Upload: .*?^fi\n', BUILD_SCRIPT)
COMMIT = 'a' * 40


def image(revision=COMMIT, arch='amd64', version='0.1.0'):
    output = io.BytesIO()
    config = {'architecture': arch, 'os': 'linux', 'config': {'Labels': {
        'version': version, 'org.opencontainers.image.revision': revision,
    }}}
    manifest = [{'RepoTags': ['nfa:latest', 'nfa:' + version], 'Config': 'config.json',
                 'Layers': ['layer.tar']}]
    with tarfile.open(fileobj=output, mode='w') as archive:
        for path, data in [('manifest.json', manifest), ('config.json', config), ('layer.tar', 'test')]:
            buf = json.dumps(data).encode()
            item = tarfile.TarInfo(path)
            item.size = len(buf)
            archive.addfile(item, io.BytesIO(buf))
    return output.getvalue()


ARCHIVE = image()
LOCK_STEP = BUILD_SCRIPT[BUILD_SCRIPT.index('archive_name='):BUILD_SCRIPT.index('echo -e "${YELLOW}[1/3]')]
EXPORT_STEP = LOCK_STEP + BUILD_SCRIPT[BUILD_SCRIPT.index('stage_dir=$(mktemp'):BUILD_SCRIPT.index('exec 9>&-') + len('exec 9>&-')]


class ArchivePublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='nfa-archive-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.archive = self.root / 'nfa-amd64.tar.gz'
        self.checksum = self.archive.with_name(self.archive.name + '.sha256')
        self.state = self.root / '.local/state/nfa-build-docker'
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.script_dir = self.root / 'src/docker'
        self.script_dir.mkdir(parents=True)
        self.script = self.script_dir / 'docker-build.sh'
        self.script.write_text(BUILD_SCRIPT)
        (self.script_dir.parent / 'VERSION').write_text('0.1.0')
        guard = (ROOT / 'docker/build-guard.py').read_text()
        (self.script_dir / 'build-guard.py').write_text(
            guard.replace('Path("/tmp")', 'Path(' + repr(str(self.root)) + ')'))
        self.tool('uname', '#!/bin/sh\necho x86_64\n')
        self.tool('git', '#!/bin/sh\necho "${COMMIT:-' + COMMIT + '}"\n')
        for name in ('mktemp', 'rm', 'chmod', 'du', 'awk', 'gzip', 'ln', 'mv', 'mkdir',
                     'python3', 'bash', 'tail'):
            (self.bin / name).symlink_to(shutil.which(name))
        lock_tool = 'flock' if shutil.which('flock') else 'perl'
        (self.bin / lock_tool).symlink_to(shutil.which(lock_tool))
        self.tool('sudo', '''#!/bin/sh
case "$2" in
    info) echo TEST ;;
    build|images) exit 0 ;;
    save) echo "$*" > "$SAVE_ARGS"; cat "$IMAGE_BYTES"; exit "$SAVE_RC" ;;
    *) exit 98 ;;
esac
''')
        (self.bin / 'cat').symlink_to(shutil.which('cat'))
        self.input = self.root / 'input'
        self.input.write_bytes(ARCHIVE)

    def tool(self, name, script):
        path = self.bin / name
        path.write_text(script)
        path.chmod(0o755)

    def checksum_tool(self):
        name = 'sha256sum' if shutil.which('sha256sum') else 'shasum'
        (self.bin / name).symlink_to(shutil.which(name))

    def run_export(self, save_rc=0, archive=None):
        return subprocess.run([shutil.which('bash'), '-c',
            'set -euo pipefail\nGREEN= YELLOW= NC= IMAGE_NAME=nfa IMAGE_TAG=latest VERSION=0.1.0\n' + EXPORT_STEP],
            env=dict(os.environ, PATH=str(self.bin), HOME=str(self.root),
                     XDG_STATE_HOME=str(self.root / 'custom-state'), OUTPUT_FILE=str(archive or self.archive),
                     ARCH_LABEL='amd64', GIT_COMMIT=COMMIT, SCRIPT_DIR=str(self.script_dir),
                     IMAGE_BYTES=str(self.input), SAVE_ARGS=str(self.root / 'args'), SAVE_RC=str(save_rc)),
            capture_output=True, text=True, timeout=20)

    def test_complete_pair_can_be_verified_after_transfer(self):
        self.checksum_tool()
        result = self.run_export()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(gzip.decompress(self.archive.read_bytes()), ARCHIVE)
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.assertEqual(self.checksum.read_text(), f'{digest}  {self.archive.name}\n')
        self.assertIn('nfa:latest nfa:0.1.0', (self.root / 'args').read_text())
        self.assertTrue((self.state / 'nfa-amd64.tar.gz.publish.flock').is_file())
        self.assertEqual(self.state.stat().st_uid, os.getuid())
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        self.assertEqual(list(self.root.glob('*.publish.flock')), [])

    def test_full_build_leaves_unrelated_containers_alone(self):
        # Run every step, including any cleanup that follows a successful export.
        self.tool('sudo', '#!/bin/sh\nexec "$@"\n')
        self.tool('docker', '''#!/bin/sh
echo "$1" >> "$HOME/docker-commands"
case "$1" in
    info) echo TEST ;;
    build|images) exit 0 ;;
    save) cat "$IMAGE_BYTES" ;;
    *) exit 99 ;;
esac
''')
        result = subprocess.run([shutil.which('bash'), str(self.script)],
            env=dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                     HOME=str(self.root), IMAGE_BYTES=str(self.input)),
            capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / 'docker-commands').read_text().splitlines(),
                         ['info', 'build', 'images', 'save'])

    def test_tag_mutation_and_save_are_both_locked(self):
        self.tool('sudo', '#!/bin/sh\nexec "$@"\n')
        self.tool('docker', '''#!/usr/bin/env python3
import fcntl, pathlib, sys
state = pathlib.Path.home() / ".local/state/nfa-build-docker"
lock, = state.glob("*.publish.flock")
with lock.open("a") as probe:
    try:
        fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        pass
    else:
        sys.exit("Unlocked docker " + sys.argv[1])
if sys.argv[1] == "info":
    print("TEST")
if sys.argv[1] == "save":
    sys.stdout.buffer.write((pathlib.Path.home() / "input").read_bytes())
''')
        result = subprocess.run([shutil.which('bash'), str(self.script)],
            env=dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                     HOME=str(self.root)), capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_shared_daemon_tags_stay_with_the_build_across_home_directories(self):
        self.tool('sudo', '#!/bin/sh\nexec "$@"\n')
        self.tool('docker', '''#!/bin/sh
set -eu
case "$1" in
    info) touch "$DAEMON/$USER_KEY-info"; echo TEST ;;
    build) cp "$IMAGE_BYTES" "$DAEMON/shared-tags"; touch "$DAEMON/$USER_KEY-built" ;;
    images)
        if [ "$USER_KEY" = a ]; then
            touch "$DAEMON/ready"
            for i in $(seq 1 120); do
                if [ -e "$DAEMON/release" ]; then exit 0; fi
                sleep 0.05
            done
            exit 90
        fi ;;
    save) cat "$DAEMON/shared-tags" ;;
    *) exit 99 ;;
esac
''')

        def launch(key):
            home = self.root / key
            home.mkdir()
            raw = home / 'image'
            raw.write_bytes(image(key * 40))
            return subprocess.Popen(
                [shutil.which('bash'), str(self.script)],
                env=dict(os.environ, HOME=str(home), USER_KEY=key, DAEMON=str(self.root),
                         IMAGE_BYTES=str(raw), COMMIT=key * 40,
                         PATH=str(self.bin) + os.pathsep + os.environ['PATH']),
                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )

        def wait_for(name):
            for _ in range(150):
                if (self.root / name).exists():
                    return
                time.sleep(0.02)
            self.fail('Missing ' + name)

        with launch('a') as first:
            wait_for('ready')
            with launch('b') as second:
                try:
                    wait_for('b-info')
                    time.sleep(0.12)
                    self.assertFalse((self.root / 'b-built').exists())
                finally:
                    (self.root / 'release').touch()
                for key, proc in [('a', first), ('b', second)]:
                    output, error = proc.communicate(timeout=15)
                    self.assertEqual(proc.returncode, 0, error)
                    self.assertIn(key * 40, output)
                    path = self.root / key / self.archive.name
                    self.assertEqual(gzip.decompress(path.read_bytes()), image(key * 40))
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                    self.assertEqual(path.with_name(path.name + '.sha256').read_text(),
                                     f'{digest}  {path.name}\n')
        lock, = self.root.glob('.nfa-docker-tags-*.lock')
        self.assertEqual(lock.stat().st_mode & 0o777, 0o444)

    def test_foreign_docker_export_cannot_replace_either_file(self):
        self.checksum_tool()
        self.archive.write_bytes(b'old')
        self.checksum.write_bytes(b'old digest')
        for raw, reason in [(image('b' * 40), 'does not match'),
                            (image(arch='arm64'), 'does not match'),
                            (image(version='0.0.9'), 'Unexpected NFA tags')]:
            self.input.write_bytes(raw)
            result = self.run_export()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(reason, result.stderr)
            self.assertEqual(self.archive.read_bytes(), b'old')
            self.assertEqual(self.checksum.read_bytes(), b'old digest')

    def test_daemon_lock_does_not_follow_a_symlink(self):
        self.checksum_tool()
        file = self.root / 'untouched'
        file.write_bytes(b'original')
        key = hashlib.sha256(b'TEST').hexdigest()
        (self.root / f'.nfa-docker-tags-{key}.lock').symlink_to(file)
        self.assertNotEqual(self.run_export().returncode, 0)
        self.assertEqual(file.read_bytes(), b'original')
        self.assertFalse(self.archive.exists())

    def test_unavailable_lock_directory_keeps_previous_pair(self):
        self.checksum_tool()
        self.archive.write_bytes(b'previous archive')
        self.checksum.write_text('previous checksum')
        (self.root / '.local').touch()
        self.assertNotEqual(self.run_export().returncode, 0)
        self.assertEqual(self.archive.read_bytes(), b'previous archive')
        self.assertEqual(self.checksum.read_text(), 'previous checksum')

    def test_failed_export_or_hash_keeps_previous_verified_pair(self):
        self.archive.write_bytes(b'previous archive')
        self.checksum.write_text('previous checksum')
        self.tool('sha256sum', '#!/bin/sh\necho partial\nexit 9\n')
        for save_rc in (13, 0):
            with self.subTest(save_rc=save_rc):
                result = self.run_export(save_rc)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.archive.read_bytes(), b'previous archive')
                self.assertEqual(self.checksum.read_text(), 'previous checksum')
                self.assertEqual(list(self.root.glob('*.stage.*')), [])

    def test_missing_checksum_tool_allows_an_unverified_first_archive(self):
        result = self.run_export()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('SHA-256 not written', result.stdout)
        self.assertFalse(self.checksum.exists())
        self.assertEqual(gzip.decompress(self.archive.read_bytes()), ARCHIVE)

    def test_missing_checksum_tool_preserves_previously_verified_pair(self):
        self.archive.write_bytes(b'previous archive')
        self.checksum.write_text('previous checksum')
        self.assertNotEqual(self.run_export().returncode, 0)
        self.assertEqual(self.archive.read_bytes(), b'previous archive')
        self.assertEqual(self.checksum.read_text(), 'previous checksum')

    def test_checksum_publication_failure_restores_previous_pair(self):
        self.checksum_tool()
        self.archive.write_bytes(b'previous archive')
        self.checksum.write_text('previous checksum')
        real_mv = shutil.which('mv')
        (self.bin / 'mv').unlink()
        self.tool('mv', '#!/bin/sh\ncase "$2" in *.stage.*/*.sha256) exit 12;; esac\n'
                       f'exec "{real_mv}" "$@"\n')
        self.assertNotEqual(self.run_export().returncode, 0)
        self.assertEqual(self.archive.read_bytes(), b'previous archive')
        self.assertEqual(self.checksum.read_text(), 'previous checksum')

    def test_next_build_can_publish_after_lock_holder_is_killed(self):
        self.checksum_tool()
        lock_step = LOCK_STEP[LOCK_STEP.index("publish_state_dir="):]
        lock_path = self.state / (self.archive.name + '.publish.flock')
        arm_archive = self.root / 'nfa-arm64.tar.gz'
        for lock_tool in ('flock', 'perl'):
            if not shutil.which(lock_tool):
                continue
            with self.subTest(lock_tool=lock_tool):
                for helper in ('flock', 'perl'):
                    (self.bin / helper).unlink(missing_ok=True)
                (self.bin / lock_tool).symlink_to(shutil.which(lock_tool))
                with subprocess.Popen(
                    [shutil.which('bash'), '-ec', lock_step + '\necho locked\nread -r line'],
                    env=dict(os.environ, PATH=str(self.bin), HOME=str(self.root), archive_name=self.archive.name),
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                ) as holder:
                    try:
                        self.assertTrue(select.select([holder.stdout], [], [], 5)[0])
                        self.assertEqual(holder.stdout.readline(), 'locked\n')
                        with lock_path.open('a') as probe, self.assertRaises(BlockingIOError):
                            fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        result = self.run_export(archive=arm_archive)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(gzip.decompress(arm_archive.read_bytes()), ARCHIVE)
                        self.assertTrue((self.state / 'nfa-arm64.tar.gz.publish.flock').is_file())
                    finally:
                        holder.kill()
                        holder.wait(timeout=5)
                result = self.run_export()
                self.assertEqual(result.returncode, 0, result.stderr)
                digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
                self.assertEqual(self.checksum.read_text(), f'{digest}  {self.archive.name}\n')


class UploadHintTests(unittest.TestCase):
    def hint(self, checksum_file):
        self.assertIsNotNone(UPLOAD_HINT, 'the copy hint is missing from docker-build.sh')
        source = ('set -euo pipefail\nYELLOW= NC=\nARCH_LABEL=amd64\n'
                  f'CHECKSUM_FILE="$1"\n{UPLOAD_HINT.group(0)}')
        result = subprocess.run(
            [shutil.which('bash'), '-c', source, 'docker-build.sh', checksum_file],
            capture_output=True, text=True, timeout=20)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return result.stdout

    def test_checksum_file_is_copied_with_the_archive(self):
        self.assertEqual(
            self.hint('/home/builder/nfa-amd64.tar.gz.sha256'),
            'Upload: scp ~/nfa-amd64.tar.gz ~/nfa-amd64.tar.gz.sha256 user@host:~/\n')

    def test_hint_names_no_checksum_file_when_none_was_written(self):
        # The checksum step empties CHECKSUM_FILE then; scp would stop at a
        # file that does not exist.
        self.assertEqual(self.hint(''), 'Upload: scp ~/nfa-amd64.tar.gz user@host:~/\n')

    def test_hint_names_the_two_files_the_build_writes(self):
        # ~ in the hint is $HOME in the script, and the names are the same.
        self.assertIn('OUTPUT_FILE="$HOME/nfa-${ARCH_LABEL}.tar.gz"\n', BUILD_SCRIPT)
        self.assertIn('CHECKSUM_FILE="${OUTPUT_FILE}.sha256"\n', BUILD_SCRIPT)
        self.assertEqual(BUILD_SCRIPT.count('"Upload: '), 2)
        # Printed after the summary and before the load line, as it was.
        hint = BUILD_SCRIPT.index(UPLOAD_HINT.group(0))
        self.assertLess(BUILD_SCRIPT.index('|| echo -e "SHA256: '), hint)
        self.assertLess(hint, BUILD_SCRIPT.index('echo -e "Load:   '))


class VersionLabelTests(unittest.TestCase):
    def test_default_names_no_release(self):
        self.assertEqual(re.findall(r'(?m)^ARG NFA_VERSION\b.*$', DOCKERFILE),
                         ['ARG NFA_VERSION=unknown'])
        self.assertIn('\nLABEL version="${NFA_VERSION}"\n', DOCKERFILE)
        # The argument is declared before the label that uses it.
        self.assertLess(DOCKERFILE.index('\nARG NFA_VERSION='),
                        DOCKERFILE.index('\nLABEL version='))

    def test_build_script_passes_the_version_file(self):
        self.assertIn('VERSION=$(cat "$REPO_ROOT/VERSION" 2>/dev/null || echo "dev")\n',
                      BUILD_SCRIPT)
        self.assertIn('    --build-arg NFA_VERSION="${VERSION}" \\\n', BUILD_SCRIPT)


class BuildScriptTextTests(unittest.TestCase):
    def test_closing_lines_point_at_the_guide_not_at_a_bare_docker_run(self):
        self.assertNotIn('docker run', BUILD_SCRIPT)
        self.assertIn('echo -e "Run:    ${YELLOW}see \\"Quick start\\" in DOCKER.md${NC}"\n',
                      BUILD_SCRIPT)
        self.assertIn('\n## Quick start\n', DOCKER_DOC)

    def test_release_reminder_names_the_switch_check_on_one_line(self):
        reminder = [line for line in BUILD_SCRIPT.splitlines()
                    if 'test-mgmt-vrf-switch.sh' in line]
        self.assertEqual(len(reminder), 1)
        self.assertTrue(reminder[0].startswith('echo -e "Release: '), reminder[0])
        self.assertIn('on a Cumulus switch', reminder[0])
        self.assertIn('sudo bash docker/test-mgmt-vrf-switch.sh', reminder[0])
        # It is the last thing printed, where it is read.
        self.assertEqual(BUILD_SCRIPT.rstrip().splitlines()[-1], reminder[0])


class BannerTests(unittest.TestCase):
    """The boxed titles stay as wide as their box, whatever the version is."""

    def widths(self, program, **env):
        result = subprocess.run([shutil.which('bash'), '-c', program], env={**os.environ, **env},
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), len(program.strip().splitlines()) - 1, result.stdout)
        return {len(line) for line in lines}

    def test_build_title_fits_its_box(self):
        box = re.search(r'(?m)^echo -e "\$\{CYAN\}╔.*\n.*\n^echo -e "\$\{CYAN\}╚.*$', BUILD_SCRIPT).group(0)
        for version in ('0.1.2', '0.1.10', 'dev'):
            with self.subTest(version=version):
                self.assertEqual(self.widths("CYAN='' NC=''\n" + box, VERSION=version), {40})

    def test_container_title_fits_its_box(self):
        entrypoint = (ROOT / 'docker/docker-entrypoint.sh').read_text()
        box = re.search(r'(?m)^    echo "╔.*\n(?:.*\n)*?^    echo "╚.*$', entrypoint).group(0)
        with tempfile.TemporaryDirectory() as tmp:
            for version in ('0.1.2', '0.1.10', None):
                with self.subTest(version=version):
                    version_file = Path(tmp) / 'VERSION'
                    version_file.unlink(missing_ok=True)
                    if version is not None:
                        version_file.write_text(version + '\n')
                    program = box.replace('/var/www/html/VERSION', str(version_file))
                    self.assertEqual(self.widths(':\n' + program), {40})

if __name__ == '__main__':
    unittest.main()
