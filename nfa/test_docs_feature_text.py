"""What DOCKER.md, README.md and the web UI's update hint tell the operator.

The guides quote log lines, error messages, variable names and limits that an
operator compares with what a switch or a container prints.  Each quoted text
is checked here against the code that prints it, so the two cannot drift
apart, and against the place in the guide where the operator looks for it.

Also covered: which published images add the management-VRF routing rule to a
switch (stated once in each guide, with the check that does not depend on the
version), and the update hint of the web UI, which used to offer one command
that leaves a container created with `docker run` on its old image.
"""

from hashlib import sha256
from html import unescape
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


def read(relative):
    return (ROOT / relative).read_text(encoding='utf-8')


DOCKER_DOC = read('DOCKER.md')
README = read('README.md')
CHANGELOG = read('CHANGELOG.md')
INDEX = read('html/index.html')
SETUP = read('html/setup.html')
ENTRYPOINT = read('docker/docker-entrypoint.sh')
SITE = read('etc/nginx/sites-available/nfa')
GUIDE_URL = 'https://github.com/aliaydemir/nfa-src/blob/main/DOCKER.md#updating'


def section(text, start, end):
    begin = text.index(start)
    return text[begin:text.index(end, begin + len(start))]


def flat(text):
    """Prose as one line: wrapped sentences compare regardless of the wrap."""
    return re.sub(r'\s*\n[> ]*\s*', ' ', text)


MGMT_VRF = section(DOCKER_DOC, '#### Management VRF',
                   'Direct access then needs the control-plane ACL')
README_DOCKER = section(README, '\n## Docker\n', '\n## Requirements (non-Docker install)\n')


class AffectedVersionsTests(unittest.TestCase):
    def test_docker_guide_names_the_affected_images_in_the_management_vrf_note(self):
        note = flat(MGMT_VRF)
        self.assertIn('LLDPq images from 2.2.3 (built on or after 2026-02-11) through '
                      '4.2.4 add the rule. LLDPq 4.2.5 fixed this issue.', note)
        self.assertIn('NFA 0.1.0 includes that fix.', note)
        # The two checks that are: the rule on the host, the line in the log.
        self.assertIn("ip -4 rule show | grep '^100:'", MGMT_VRF)
        self.assertIn("sudo docker logs lldpq 2>&1 | grep -m1 'outbound via mgmt'", note)
        self.assertEqual(DOCKER_DOC.count('2026-02-11'), 1)

    def test_readme_names_them_once_in_its_docker_part(self):
        part = flat(README_DOCKER)
        self.assertIn('LLDPq images from 2.2.3 (built on or after 2026-02-11) through '
                      '4.2.4 add a routing rule to a Cumulus switch', part)
        self.assertIn('LLDPq 4.2.5 fixed this issue. NFA 0.1.0 includes that fix.', part)
        self.assertIn("`ip -4 rule show | grep '^100:'`", part)
        self.assertIn('`outbound via mgmt`', part)
        self.assertIn('[Management VRF](DOCKER.md#management-vrf)', part)
        self.assertEqual(README.count('2026-02-11'), 1)

    def test_fixed_version_matches_the_entrypoint_that_no_longer_adds_the_rule(self):
        # The image described as fixed removes the rule and never adds one.
        self.assertIn('ip -4 rule del pref 100 table', ENTRYPOINT)
        self.assertNotRegex(ENTRYPOINT, r'(?m)^[^#\n]*\bip (-4 )?rule add\b')


class WebUiUpdateHintTests(unittest.TestCase):
    def test_popup_points_at_the_guide_instead_of_a_compose_one_liner(self):
        docker_branch = re.search(r"const upCmd = docker\s*\?\s*'([^']*)'", INDEX)
        self.assertIsNotNone(docker_branch)
        self.assertEqual(docker_branch.group(1), GUIDE_URL)
        self.assertNotIn('docker load', INDEX)
        self.assertNotIn('docker compose up', INDEX)
        intro = re.search(r'const upIntro = docker\s*\?\s*"((?:[^"\\]|\\.)*)"', INDEX).group(1)
        self.assertIn('Update on the <b style=\\"color:#d4d4d4;\\">host</b> with the steps '
                      'under <b style=\\"color:#d4d4d4;\\">Updating</b> in DOCKER.md', intro)
        self.assertIn('<code>docker run</code>', intro)
        self.assertIn('loading the new image alone leaves the old container running', intro)

    def test_setup_page_points_at_the_guide_instead_of_a_compose_one_liner(self):
        # The image is replaced on the host; the page says so below the update
        # that puts a release into the container. Keep the general guide
        # separate from the conditional host updater.
        self.assertLess(SETUP.index('<div id="update-bare">'), SETUP.index('<div id="update-docker"'))
        hint = section(SETUP, '<div id="update-docker"', '<!-- Add-on: NetAgent')
        self.assertEqual(hint.count('<div class="note">'), 1)
        self.assertIn(f'<a href="{GUIDE_URL}"', hint)
        self.assertIn('That is the way for a release that needs a new image, and for a '
                      'container that is to be created again.', hint)
        self.assertIn('Loading a new image alone leaves the running container as it is; '
                      'those steps create it again.', hint)
        self.assertNotIn('<pre', hint)
        self.assertNotIn('<button', hint)
        for gone in ('docker load', 'docker compose up', 'docker-build.sh', 'docker-cmd',
                     'copyDockerCmd', 'dkFallbackCopy'):
            self.assertNotIn(gone, SETUP, gone)

    def test_setup_host_commands_require_both_downloads_and_the_exact_sha256_record(self):
        panel = section(SETUP, 'id="update-host-required"', '<div id="update-bare">')
        self.assertIn('display:none', panel)
        self.assertIn('Docker Host Update Required', panel)
        self.assertIn('onclick="copyDockerHostCommands()">Copy Commands', panel)
        self.assertIn('--container NAME', panel)
        commands = unescape(re.search(r'<textarea [^>]+readonly[^>]*>(.*?)</textarea>', panel, re.S)[1])
        self.assertEqual(commands.count("--proto '=https' --proto-redir '=https'"), 2)
        self.assertIn('sha256sum nfa-docker-update.sh', commands)
        # Exercise the actual copied Bash with local download and sudo stubs.
        harness = r"""
if ! command -v sha256sum >/dev/null; then sha256sum() { shasum -a 256 "$@"; }; fi
curl() {
    case "${!#}" in
        https://aliaydemir.com/nfa-docker-update.sh)
            [ "$FAIL" != script ] && printf script > nfa-docker-update.sh ;;
        https://aliaydemir.com/nfa-docker-update.sh.sha256)
            [ "$FAIL" != checksum ] && printf '%s\n' "$RECORD" > nfa-docker-update.sh.sha256 ;;
        *) return 2 ;;
    esac
}
sudo() { printf 'would run %s' "$*"; }
"""
        digest = sha256(b'script').hexdigest()
        record = digest + '  nfa-docker-update.sh'
        with tempfile.TemporaryDirectory() as tmp:
            for fail, line in (('', record), ('script', record), ('checksum', record),
                               ('', digest + '  other.sh'), ('', '0' * 64 + record[64:]),
                               ('', record + '\n' + record)):
                with self.subTest(fail=fail, line=line):
                    result = subprocess.run(['bash', '-c', harness + commands], cwd=tmp, timeout=10,
                                            env=dict(os.environ, TMPDIR=tmp, FAIL=fail, RECORD=line),
                                            text=True, capture_output=True)
                    if not fail and line == record:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(result.stdout, 'would run bash nfa-docker-update.sh')
                    else:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertNotIn('would run', result.stdout)

    def test_offline_archive_instructions_name_the_published_source_and_a_committed_revision(self):
        command = 'git archive --format=tar.gz --prefix=nfa-src/ -o nfa-src.tar.gz HEAD'
        for text in (SETUP, README):
            self.assertIn(command, text)
        # The build publishes the source it was made from beside the images.
        self.assertIn('<a href="https://aliaydemir.com/nfa-src.tar.gz" target="_blank" rel="noopener"',
                      SETUP)
        self.assertIn('<https://aliaydemir.com/nfa-src.tar.gz>', README)
        # The host updater script and its checksum are separate downloads.
        # The offline upload continues to accept the source archive only.
        for text in (SETUP, README):
            without_script = text.replace('aliaydemir.com/nfa-docker-update.sh', '')
            self.assertEqual(without_script.count('aliaydemir.com/nfa-'),
                             text.count('aliaydemir.com/nfa-src.tar.gz'))
        # The upload is in view without a click.
        self.assertIn('<details open style="margin-top:16px;', SETUP)
        # The guide names the source archive where a release is put into a
        # container, and nowhere else: what is loaded on a host is an image.
        inside = section(DOCKER_DOC, '\n### From inside the container\n', '\n### On the host\n')
        self.assertIn('**Update NFA** downloads <https://aliaydemir.com/nfa-src.tar.gz>', inside)
        self.assertEqual(DOCKER_DOC.count('aliaydemir.com/nfa-src'), inside.count('aliaydemir.com/nfa-src'))

    def test_guide_names_the_download_paths_of_the_image_and_its_checksum(self):
        quick_start = section(DOCKER_DOC, '\n## Quick start\n', '\n### On a Linux server\n')
        download = section(quick_start, '\n### Download the image\n', '\n### Or build the image\n')
        for arch in ('amd64', 'arm64'):
            for name in (f'nfa-{arch}.tar.gz', f'nfa-{arch}.tar.gz.sha256'):
                self.assertIn(f'<https://aliaydemir.com/{name}>', download)
        self.assertIn('\ncurl -fLO https://aliaydemir.com/nfa-amd64.tar.gz\n'
                      'curl -fLO https://aliaydemir.com/nfa-amd64.tar.gz.sha256\n', download)
        # The names are the ones the build writes and the load line reads.
        self.assertIn('OUTPUT_FILE="$HOME/nfa-${ARCH_LABEL}.tar.gz"', read('docker/docker-build.sh'))
        self.assertIn('not who built the image', flat(download))
        # Whichever way the archive came, it is verified before it is loaded.
        self.assertLess(quick_start.index('\n### Or build the image\n'),
                        quick_start.index('\n### Verify and load the image\n'))
        load = quick_start[quick_start.index('\n### Verify and load the image\n'):]
        self.assertIn('\nsha256sum -c nfa-amd64.tar.gz.sha256 && sudo docker load -i nfa-amd64.tar.gz\n',
                      load)
        self.assertIn('"${IMAGE_NAME}:${IMAGE_TAG}" "${IMAGE_NAME}:${VERSION}"',
                      read('docker/docker-build.sh'))
        self.assertIn('`sudo docker image ls nfa`', load)

    def test_guide_says_that_loading_alone_does_not_update(self):
        updating = flat(section(DOCKER_DOC, '\n## Updating\n', '\n### Compose deployments\n'))
        self.assertIn('Loading a new archive does not update a running container: `docker load` '
                      'only moves the `nfa:latest` tag, and `sudo docker restart nfa` starts '
                      'the image the container was created from.', updating)
        self.assertIn('`sudo docker exec nfa cat /var/www/html/VERSION` prints the new version',
                      updating)
        self.assertIn('COPY VERSION /var/www/html/', read('docker/Dockerfile'))


class DockerGuideMatchesTheImageTests(unittest.TestCase):
    """DOCKER.md against docker-entrypoint.sh, the Dockerfile and the Compose files."""

    def quoted(self, template, **values):
        """The line the entrypoint prints, once it is in the code as `template`."""
        self.assertIn(template, ENTRYPOINT)
        for name, value in values.items():
            template = template.replace('$' + name, value)
        self.assertNotIn('$', template)
        return template

    def test_ssh_switch(self):
        cumulus_run = re.search(r'### On a Cumulus switch.*?```bash\n(.*?)```', DOCKER_DOC, re.S)
        # Nothing to add for a container without the service: it is off.
        self.assertNotIn('NFA_SSHD', cumulus_run.group(1))
        self.assertNotIn('NFA_SSHD=no', DOCKER_DOC)
        boundary = flat(section(DOCKER_DOC, '> **Critical security boundary:**',
                                'The commands above run NFA in'))
        self.assertIn('An SSH service of its own (TCP/2033) is off since NFA 0.1.88 and starts only '
                      'with `NFA_SSHD=yes`', boundary)
        self.assertIn('Use `docker exec` for a shell in it.', boundary)
        # The values the entrypoint accepts, and the two forms for Compose.
        self.assertIn('    yes|true|on|1) SSHD_ENABLED=true ;;\n    no|false|off|0) ;;\n',
                      ENTRYPOINT)
        self.assertIn('`yes`, `true`, `on` or `1` (in any case) start the SSH service; without the '
                      'variable, with it empty or with `no`, `false`, `off` or `0` it is off', boundary)
        self.assertIn('passwd -l nfa', ENTRYPOINT)
        self.assertIn('      # NFA_SSHD: "yes"\n', read('docker/docker-compose.provisioning.yml'))
        self.assertIn('      # - NFA_SSHD=yes\n', read('docker/docker-compose.yml'))
        self.assertIn('uncomment the `NFA_SSHD` line under `environment:`', boundary)
        for line in (
                self.quoted('  sshd: not started (only with NFA_SSHD=yes)'),
                self.quoted("  SSH: off (only with NFA_SSHD=yes); use 'docker exec' for a shell")):
            self.assertIn(line + '\n', DOCKER_DOC)

    def test_empty_inventory(self):
        setup = section(DOCKER_DOC, '\n## First-time setup\n', '\n## HTTPS\n')
        hint = self.quoted('  No devices defined yet — add them under Assets → Edit Devices '
                           '(sample: /home/nfa/nfa/devices.yaml.example)')
        self.assertIn('✓ devices.yaml loaded (0 devices)\n' + hint + '\n', setup)
        self.assertIn('`devices: {}`', setup)
        dockerfile = read('docker/Dockerfile')
        self.assertIn('mv devices.yaml devices.yaml.example', dockerfile)
        self.assertIn("print \"devices: {}\"", dockerfile)
        self.assertIn('`sudo docker exec nfa cat /home/nfa/nfa/devices.yaml.example`', setup)
        # Until the first device is added: the pipeline ends with one line,
        # before it marks the reports, logs a failure or starts a stage.
        prose = flat(setup)
        pipeline = read('bin/nfa')
        printed = ('No devices in $NFA_DIR/devices.yaml yet, so nothing was collected. '
                   'Add them under Assets → Edit Devices or in that file.')
        early_exit = pipeline.index(f'    echo "{printed}"\n    exit 0\n')
        for later in ('write_pipeline_report_marker collecting pipeline_collection_in_progress',
                      'mark_pipeline_reports_stale "asset discovery failed before monitoring"',
                      'run_command ./assets.sh'):
            self.assertLess(early_exit, pipeline.index(later))
        self.assertIn('>> "$NFA_DIR/monitor-failures.log"', pipeline)
        self.assertIn("'NFA_DIR=/home/nfa/nfa'", dockerfile)
        self.assertIn('\n' + printed.replace('$NFA_DIR', '/home/nfa/nfa') + '\n', setup)
        self.assertIn('A scheduled run (every 10 minutes by default) ends at once: it does not '
                      'mark the reports stale and writes nothing to '
                      '`/home/nfa/nfa/monitor-failures.log`.', prose)
        self.assertIn('NFA_CRON="${NFA_CRON:-*/10 * * * *}"', ENTRYPOINT)
        self.assertIn('/usr/local/bin/nfa - >> ', read('html/setup-api.sh'))
        self.assertIn('Run by hand or from **Setup → Run NFA**, `nfa` prints one line and '
                      'exits with status 0:', prose)
        # Only an empty mapping is that case, and only for the pipeline: the
        # stages a page starts load the inventory themselves and fail on it.
        self.assertIn('isinstance(config.get("devices"), dict) and not devices', pipeline)
        self.assertIn('This applies only while `devices:` is a mapping without devices', prose)
        self.assertIn('echo "ERROR: No devices found" >&2\n        return 1\n',
                      read('nfa/load_devices.sh'))
        for label, page, stage in (('Run Analysis', 'html/transceiver.html', 'nfa/monitor.sh'),
                                   ('Refresh Assets', 'html/assets.html', 'nfa/assets.sh'),
                                   ('Run LLDP Check', 'html/lldp.html', 'nfa/check-lldp.sh')):
            self.assertIn(label, read(page))
            self.assertRegex(read(stage),
                             r'(?m)^load_devices "\$SCRIPT_DIR/parse_devices\.py".* \|\| exit 1$')
            self.assertIn(f'**{label}**', prose)
        self.assertIn('without devices it still ends as failed', prose)
        # Backup & Restore: the export leaves the empty inventory out; saving
        # one, or restoring a bundle that carries one, is refused.
        api = read('html/setup-api.sh')
        left_out = 'devices.yaml was left out of the bundle: it has no devices.'
        self.assertIn(f"left_out.append('{left_out}')\n                    continue\n", api)
        self.assertIn("'warnings': left_out,", api)
        self.assertIn(f'leaves `devices.yaml` out of the bundle while it has no devices (its '
                      f'reply lists `{left_out}` under `warnings`)', prose)
        refused = "devices.yaml must contain a non-empty 'devices' mapping"
        self.assertIn(refused, read('nfa/backup_import.py'))
        self.assertIn(refused, read('html/setup_safety.py'))
        self.assertIn('Saving an inventory without devices, and restoring a bundle that carries '
                      f'one, are refused with `{refused}`.', prose)

    def test_https_listener(self):
        https = section(DOCKER_DOC, '\n## HTTPS\n', '\n## DHCP/ONIE provisioning\n')
        prose = flat(https)
        self.assertIn('- [HTTPS](#https)\n', DOCKER_DOC)
        # How to turn it on, in the three documented deployment forms.
        self.assertIn('Set `NFA_HTTPS_PORT` to a TCP port (1-65535, not 80)', prose)
        self.assertIn('"the value is not a usable TCP port (1-65535, and not 80)"', ENTRYPOINT)
        compose = read('docker/docker-compose.yml')
        for commented in ('      # - NFA_HTTPS_PORT=8443\n', '      # - "8443:8443"\n',
                          '      # - ./tls:/etc/nfa-tls:ro\n'):
            self.assertIn(commented, compose)
            self.assertIn('`' + commented.strip()[2:] + '`', prose)
        self.assertIn('      # NFA_HTTPS_PORT: "8443"\n',
                      read('docker/docker-compose.provisioning.yml'))
        self.assertIn('`NFA_HTTPS_PORT: "8443"`', prose)
        self.assertIn('`-e NFA_HTTPS_PORT=8443`', prose)
        self.assertIn('`-p 8443:8443`', prose)
        # Port 80 stays.
        self.assertIn('Port 80 stays plain HTTP and is not redirected', prose)
        self.assertIn('echo "  ✓ nginx (port ${NFA_HTTP_LISTEN_PORT:-80})"', ENTRYPOINT)
        # Certificate paths.
        self.assertIn('HTTPS_SUPPLIED_DIR=/etc/nfa-tls\n', ENTRYPOINT)
        self.assertIn('cert="$HTTPS_SUPPLIED_DIR/tls.crt"', ENTRYPOINT)
        self.assertIn('key="$HTTPS_SUPPLIED_DIR/tls.key"', ENTRYPOINT)
        self.assertIn('Mount a directory that holds `tls.crt` (PEM; the chain may follow the '
                      'certificate) and `tls.key` (PEM, no passphrase) at `/etc/nfa-tls`', prose)
        self.assertIn('SYSTEM_CONFIG_DIR="${NFA_SYSTEM_CONFIG_DIR:-/home/nfa/nfa/'
                      'system-config}"', ENTRYPOINT)
        self.assertIn('HTTPS_GENERATED_DIR="$SYSTEM_CONFIG_DIR/tls"', ENTRYPOINT)
        self.assertIn('cert="$HTTPS_GENERATED_DIR/nfa.crt"', ENTRYPOINT)
        self.assertIn('`/home/nfa/nfa/system-config/tls/nfa.crt` and `nfa.key` '
                      '(RSA 2048, valid 825 days', prose)
        self.assertIn('-newkey rsa:2048 -nodes -sha256 -days 825', ENTRYPOINT)
        # The two lines under the ready message.
        self.assertIn('kind="self-signed certificate $cert"', ENTRYPOINT)
        self.assertIn(self.quoted('HTTPS: container port $port, $kind', port='8443',
                                  kind='self-signed certificate /home/nfa/nfa/'
                                       'system-config/tls/nfa.crt') + '\n', https)
        reason = self.quoted('TCP port $port is already in use', port='8443')
        self.assertIn(self.quoted('⚠ HTTPS not enabled (NFA_HTTPS_PORT=$NFA_HTTPS_PORT): $1; '
                                  'the web UI is served over HTTP only',
                                  NFA_HTTPS_PORT='8443', **{'1': reason}) + '\n', https)
        # The control-plane ACL has to permit that port, said where the rule is set.
        acl = flat(section(DOCKER_DOC, 'Direct access then needs the control-plane ACL',
                           'Where HTTP is blocked, tunnel to that port'))
        self.assertIn('the rule has to permit that port instead of, or besides, 80', acl)
        self.assertIn('the control-plane ACL has to permit it', prose)

    def test_recreated_management_vrf(self):
        note = flat(MGMT_VRF)
        for template in ('CRITICAL: the $NFA_MGMT_VRF VRF was re-created',
                         'CRITICAL: the $NFA_MGMT_VRF VRF device the services were started in'):
            self.assertIn('`' + self.quoted(template, NFA_MGMT_VRF='mgmt') + '`', note)
        self.assertIn('Restart the container: docker restart nfa" >&2', ENTRYPOINT)
        self.assertIn('`sudo docker logs nfa 2>&1 | grep CRITICAL`', note)
        self.assertIn('The container does not restart by itself', note)

    def test_release_check_and_checksum(self):
        building = section(DOCKER_DOC, '\n## Building and checking an image\n',
                           '\n## Streaming telemetry\n')
        self.assertIn('- [Building and checking an image](#building-and-checking-an-image)\n',
                      DOCKER_DOC)
        self.assertTrue((ROOT / 'docker/test-mgmt-vrf-switch.sh').is_file())
        check = read('docker/test-mgmt-vrf-switch.sh')
        self.assertIn('\nsudo bash docker/test-mgmt-vrf-switch.sh\n', building)
        self.assertIn('IMAGE="${1:-${IMAGE:-nfa:latest}}"', check)
        self.assertIn('`IMAGE=<tag>` chooses another image than `nfa:latest`', building)
        self.assertIn('--privileged --restart no --network host', check)
        self.assertIn("printf '\\n%d checks, %d failed\\n'", check)
        self.assertIn('`<n> checks, <m> failed`', flat(building))
        self.assertIn('# Exit status: 0 every check passed, 1 a check failed, 2 cannot run here.',
                      check)
        build = read('docker/docker-build.sh')
        self.assertIn('\n./docker/docker-build.sh\n', building)
        self.assertIn('OUTPUT_FILE="$HOME/nfa-${ARCH_LABEL}.tar.gz"', build)
        self.assertIn('CHECKSUM_FILE="${OUTPUT_FILE}.sha256"', build)
        self.assertIn('`~/nfa-<arch>.tar.gz` and\n`~/nfa-<arch>.tar.gz.sha256`', building)
        self.assertIn('SHA-256 not written', build)
        self.assertIn('`SHA-256 not written`', building)
        quick_start = section(DOCKER_DOC, '\n## Quick start\n', '\n### On a Linux server\n')
        self.assertIn('\nsha256sum -c nfa-amd64.tar.gz.sha256 ', quick_start)
        self.assertIn('`shasum -a 256 -c nfa-amd64.tar.gz.sha256`', quick_start)


class QuickStartExamplesTests(unittest.TestCase):
    """The three commands the guide starts with: no volumes, settings, everything.

    The first was the only command of Quick start, and the one with every
    volume stood 500 lines further down. A container of the first cannot be
    updated from inside, and nothing in between was written down.
    """

    HEAD = ('sudo docker run -d --name nfa \\\n'
            '  --privileged \\\n'
            '  --restart unless-stopped \\\n'
            '  -p 0.0.0.0:8080:80 \\\n'
            '  -e NFA_DHCP_MODE=disabled \\\n'
            '  -e DHCP_AUTOSTART=false \\\n')

    @classmethod
    def setUpClass(cls):
        cls.examples = section(DOCKER_DOC, '\n### Three examples\n', '\n### Download the image\n')
        cls.commands = re.findall(r'```bash\n(.*?)```', cls.examples, re.S)

    def volumes(self, command):
        self.assertTrue(command.startswith(self.HEAD), command)
        self.assertTrue(command.endswith('  nfa:latest\n'), command)
        lines = command[len(self.HEAD):-len('  nfa:latest\n')].splitlines()
        mounts = [re.fullmatch(r'  -v ([a-z-]+):(/\S+) \\', line) for line in lines]
        self.assertTrue(all(mounts), command)
        return {mount.group(2): mount.group(1) for mount in mounts}

    def test_they_come_first_in_quick_start(self):
        quick_start = section(DOCKER_DOC, '\n## Quick start\n', '\n### On a Linux server\n')
        headings = re.findall(r'(?m)^### (.+)$', quick_start)
        self.assertEqual(headings[0], 'Three examples')
        # The three, and the second again with what NetAgent needs.
        self.assertEqual(len(self.commands), 4)
        # The image has to be there first, and the text says so before any command.
        before = self.examples[:self.examples.index('```bash')]
        self.assertIn('[Download the image](#download-the-image)', before)
        self.assertIn('[Verify and load the image](#verify-and-load-the-image)', before)
        self.assertIn('| 1. Minimum | Nothing | No, the step refuses |', before)
        self.assertIn('| 2. Settings on volumes | Settings, system settings, SSH keys | Yes |', before)
        self.assertIn('| 3. Everything on volumes | Those, and results, backups and job state | Yes |', before)

    def test_the_first_has_no_volume(self):
        self.assertEqual(self.volumes(self.commands[0]), {})

    def test_the_second_has_what_the_update_from_inside_and_setup_ask_for(self):
        volumes = self.volumes(self.commands[1])
        self.assertEqual(volumes, {'/home/nfa/nfa/config': 'nfa-app-config',
                                   '/home/nfa/nfa/system-config': 'nfa-system-config',
                                   '/home/nfa/.ssh': 'nfa-ssh'})
        api = read('html/setup-api.sh')
        # The update from inside refuses a container without this mount.
        self.assertIn("if not inplace_update_is_mounted(os.path.join(nfa_dir, 'config')):", api)
        # Setup's warning looks at these four; the example leaves the results to it.
        warning = section(api, '# What a container holds without a volume', "'volatile': volatile}")
        looked_at = re.findall(r"\('([a-zA-Z ]+)', os\.path\.join\((nfa_dir|home), '([a-z.-]+)'\)\)", warning)
        self.assertEqual([(label, name) for label, _, name in looked_at],
                         [('settings', 'config'), ('system settings', 'system-config'),
                          ('SSH keys', '.ssh'), ('results', 'monitor-results')])
        self.assertNotIn('/home/nfa/nfa/monitor-results', volumes)
        self.assertIn('Setup\nnames the results in the warning at its top.', self.examples)
        # It comes back by itself after the update, which ends the container.
        self.assertIn('  --restart unless-stopped \\\n', self.commands[1])

    def test_the_third_is_the_command_of_persistent_deployment(self):
        persistent = section(DOCKER_DOC, '\n### Direct `docker run`\n', '\n### Docker Compose\n')
        commands = re.findall(r'```bash\n(.*?)```', persistent, re.S)
        self.assertEqual(len(commands), 1)
        self.assertEqual(self.commands[2], commands[0])
        volumes = self.volumes(self.commands[2])
        self.assertEqual(len(volumes), 19)
        # Every volume of the second is one of the third, under the same name.
        for path, name in self.volumes(self.commands[1]).items():
            self.assertEqual(volumes[path], name)

    def test_the_one_with_netagent_is_the_second_with_its_port_and_its_volume(self):
        second = self.commands[1]
        port = '  -p 0.0.0.0:8080:80 \\\n'
        image = '  nfa:latest\n'
        self.assertEqual(second.count(port), 1)
        expected = second.replace(port, port + '  -p 0.0.0.0:8787:8787 \\\n')
        expected = expected[:-len(image)] + '  -v nfa-netagent:/home/nfa/netagent \\\n' + image
        self.assertEqual(self.commands[3], expected)
        # It follows the three, under the name the reader looks for.
        self.assertLess(self.examples.index('**3. Everything on volumes**'),
                        self.examples.index('**With NetAgent.** [NetAgent](#netagent)'))
        # The volume is the one of the third example and of the NetAgent
        # chapter, the port the one that chapter and the service give.
        self.assertIn('  -v nfa-netagent:/home/nfa/netagent \\\n', self.commands[2])
        chapter = section(DOCKER_DOC, '\n## NetAgent\n', '\n## Updating\n')
        self.assertIn('`/home/nfa/netagent`', chapter)
        self.assertIn('**Its web UI answers on port 8787.** Publish it with `-p 8787:8787`', chapter)
        self.assertIn('the\n[three examples](#three-examples) end with the command', chapter)
        # 8787 is what Setup links to while NetAgent's own settings name no port.
        self.assertIn('netagent.conf it loads, 8787 when that sets none.', read('html/setup-api.sh'))
        self.assertIn('const naPort = d.port || 8787;', SETUP)
        # The README chapter on NetAgent sends the reader to it.
        readme_chapter = section(README, '\n## [02l] NetAgent (AI agent add-on)\n', '\n## [02m] ')
        self.assertIn('[three examples](DOCKER.md#three-examples)', readme_chapter)
        self.assertIn('[NetAgent add-on](#netagent-add-on-step-12)', readme_chapter)

    def test_the_rest_of_the_guide_points_at_them(self):
        linux = section(DOCKER_DOC, '\n### On a Linux server\n', '\n#### IPv6 management network\n')
        self.assertIn('The [three examples](#three-examples) use bridge networking', linux)
        self.assertNotIn('sudo docker run -d', linux)
        inside = section(DOCKER_DOC, '\n### From inside the container\n', '\n### On the host\n')
        self.assertIn('as in the second\nand third of the [three examples](#three-examples)', inside)
        self.assertIn('like the first example in Quick start', DOCKER_DOC)
        self.assertIn('[three example commands](DOCKER.md#three-examples)', README_DOCKER)


class ReadmeMatchesTheCodeTests(unittest.TestCase):
    def test_the_table_of_setup_steps_has_every_step_of_the_page(self):
        # The page numbers its steps in the order of this list.
        steps = section(SETUP, 'const STEPS = [', '];')
        labels = [' '.join(label.split()) for label in re.findall(r"label:'([^']+)'", steps)]
        self.assertGreaterEqual(len(labels), 12)
        guided = section(README, '\n## [03b] guided web setup (Setup page)\n', '\nStep 8 also exposes')
        rows = re.findall(r'(?m)^\| (\d+) \| ([^|]+?) \|', guided)
        self.assertEqual([(int(number), label) for number, label in rows],
                         list(enumerate(labels, start=1)))
        self.assertIn(f'a guided, {len(labels)}-step wizard', guided)
        # A heading that names a step by its number means that step of the page.
        headed = re.findall(r'(?m)^### (.+?) \(step (\d+)\)$', README)
        self.assertGreaterEqual(len(headed), 6)
        for title, number in headed:
            word = labels[int(number) - 1].split()[0].lower()
            self.assertIn(word, title.lower(), (title, number))

    def test_the_fabric_dashboard_chapter_has_every_row_and_card_of_the_page(self):
        page = read('html/start.html')
        chapter = section(README, '\n## [02p] Fabric dashboard\n', '\n## [02q] topology maps\n')

        def text_of(markup):
            markup = re.sub(r'(?s)<svg.*?</svg>', '', markup)
            return ' '.join(re.sub(r'<[^>]+>', ' ', markup).replace('&ne;', '≠').split())

        def labels_of(block):
            return [text_of(label) for label in
                    re.findall(r'<div class="card-label"[^>]*>(.*?)</div>', block)]

        blocks = page.split('<div class="analysis-section"')[1:]
        blocks[-1] = blocks[-1].split('<script>')[0]
        tools, rows = blocks[0], blocks[1:]
        self.assertIn('<span class="section-title">Quick Tools</span>', tools)

        on_page = []
        for block in rows:
            title = re.search(r'(?s)<h2 class="section-title"[^>]*>(.*?)</h2>', block)
            on_page.append((text_of(title.group(1)), ', '.join(labels_of(block))))
        self.assertGreaterEqual(len(on_page), 15)
        table = section(chapter, '\n### Analysis rows\n', '\nWhat each analysis collects')
        self.assertEqual(re.findall(r'(?m)^\| \*\*(.+?)\*\* \| (.+?) \|', table), on_page)

        figures = re.findall(r'<div class="stat-label">(.*?)</div>', page)
        self.assertEqual(len(figures), 4)
        overview = section(chapter, '\n### Network Health Overview\n', '\n**Overall Health** is')
        self.assertEqual(re.findall(r'(?m)^\| \*\*(.+?)\*\* \|', overview), figures)

        # An operator does not see the shortcuts to pages that only an admin may open.
        for_admins = [label for card, label in
                      zip(tools.split('<div class="summary-card')[1:], labels_of(tools))
                      if card.startswith(' admin-only-tool"')]
        site = (ROOT / 'etc/nginx/sites-available/nfa').read_text(encoding='utf-8')
        admin_pages = re.search(r'location ~ \^/\(\?:([a-z|-]+)\)\\\.html', site).group(1).split('|')
        leads_to = re.findall(r"onclick=\"window\.location\.href='([^']+)\.html'\"", tools)
        self.assertEqual(for_admins, [label for label, target in zip(labels_of(tools), leads_to) if target in admin_pages])
        said = flat(section(chapter, '\n### Quick Tools\n', '\n### Analysis rows\n'))
        self.assertEqual(re.findall(r'\*\*(.+?)\*\*', said),
                         [label for label in labels_of(tools) if label not in for_admins] + for_admins)

        # The limits and the notes the chapter quotes are those of the page.
        said = flat(chapter)
        self.assertIn('it stays at 99% or below while one hard failure is open', said)
        self.assertIn('overallHealth = Math.min(overallHealth, 99);', page)
        self.assertIn('green from 95%, light green from 85%, orange from 70% and red below', said)
        for limit in ('overallHealth >= 95', 'overallHealth >= 85', 'overallHealth >= 70'):
            self.assertIn(limit, page)
        self.assertIn('Every five seconds', said)
        self.assertIn('const DASHBOARD_STATUS_POLL_MILLISECONDS = 5000;', page)
        self.assertIn('it also reads them every two minutes', said)
        self.assertIn('}, 120000);', page)
        shown = "const shown = outdated || neverScanned(state) ? '' : '; showing previous report';"
        self.assertIn(shown, page)
        for note, code in (
                ('`collection in progress; showing previous report`', "' — collection in progress' + shown"),
                ('`latest collection failed; showing previous report`', "' — latest collection failed' + shown"),
                ('`publish blocked: server disk full (...)`', "' — publish blocked: server disk full ('"),
                ('`last completed collection, 47 min old; not current, so the cards show N/A`',
                 "+ '; not current, so the cards show N/A';")):
            self.assertIn(note, chapter)
            self.assertIn(code, page)
        self.assertIn("+ ' — last completed collection' + (age ? ', ' + age : '')", page)
        self.assertIn("ageMinutes + ' min old'", page)

    def test_the_maps_chapter_quotes_the_limits_and_the_links_of_the_maps(self):
        said = flat(section(README, '\n## [02q] topology maps\n', '\n## [03] configuration files\n'))
        record = read('nfa/topology_changes.py')
        self.assertIn('Seven days are kept (2,000 changes at most)', said)
        self.assertIn('KEEP_SECONDS = 7 * 86400', record)
        self.assertIn('MAX_EVENTS = 2000', record)
        tools = read('html/topology/map-tools.js')
        self.assertIn('It turns amber and says `Old data`', said)
        self.assertIn("(old ? 'Old data · '", tools)
        lists = read('html/topology/map-lists.js')
        for label in ('Last scan', 'Last 24 hours', 'Last 7 days'):
            self.assertIn(f"'{label}'", lists)
        self.assertIn('the last 24 hours or 7 days', said)
        # Every link the chapter shows is one the pages read.
        keys = re.findall(r"'(\w+)'", section(tools, 'const VIEW_KEYS = [', ']'))
        shown = re.findall(r'`\?([a-z]+)=[\w-]+(?:&([a-z]+)=[\w-]+)?`', section(said, '**Copy link**', 'signing in'))
        self.assertGreaterEqual(len(shown), 3)
        for first, second in shown:
            self.assertIn(first, keys)
            self.assertIn(second or first, keys)
        # Each of the three pages is named with the address the menu opens.
        for page in ('v3', 'v2', 'main'):
            self.assertIn(f'(`/topology/{page}.html`', said)
            self.assertIn(f'href="topology/{page}.html"', INDEX)

    def test_login_protected_directories(self):
        auth = section(README, '\n### login-protected paths:\n', '\n### login attempt limit:\n')
        self.assertIn('Every path under `/configs/`, `/hstr/`, `/downloads/` and `/monitor-results/`', auth)
        for directory in ('configs', 'hstr', 'downloads', 'monitor-results'):
            block = section(SITE, f'location ^~ /{directory}/ {{', '\n        }\n')
            self.assertIn('auth_request /nfa-session-gate;', block)
        self.assertIn('error_page 401', SITE)
        self.assertIn('HTTP 401 with the login page as its\nbody', auth)
        self.assertIn('SameSite=Strict', read('html/auth-api.sh'))
        self.assertIn('(`SameSite=Strict`)', auth)
        exports = section(README, '## [02j]', '### Discover available exports')
        self.assertIn('Everything under `/configs/`,\n`/hstr/`, `/downloads/` and `/monitor-results/` '
                      'needs a login', exports)

    def test_login_attempt_limit_values(self):
        limit = section(README, '\n### login attempt limit:\n',
                        '\n### user management (admin only):\n')
        for zone, scope in (('nfa_login_client', 'per client address (IPv4 or IPv6)'),
                            ('nfa_login_all', 'all addresses together')):
            rate = int(re.search(rf'zone={zone}:\S+ rate=(\d+)r/m;', SITE).group(1))
            burst = int(re.search(rf'limit_req zone={zone} burst=(\d+) nodelay;', SITE).group(1))
            self.assertIn(f'| {scope} | {burst + 1} attempts in a row | '
                          f'1 every {60 // rate} seconds |\n', limit)
            self.assertIn(f'"{zone}"', limit)
        body = '{"success": false, "error": "Too many login attempts. Wait a few seconds and try again."}'
        self.assertIn(f"return 429 '{body}';", SITE)
        self.assertIn(f'`{body}`', limit)
        self.assertIn('add_header Retry-After 10 always;', SITE)
        self.assertIn('HTTP 429 with\n`Retry-After: 10`', limit)

    def test_password_change_ends_the_other_sessions(self):
        change = section(README, '\n### change passwords:\n', '\n## [11] alerts & notifications\n')
        self.assertIn('Changing a password ends every other session of that user at once; only '
                      'the\nsession that made the change stays logged in.', change)
        first_time = section(DOCKER_DOC, '\n## First-time setup\n', '\n## HTTPS\n')
        self.assertIn("Changing a password ends that user's other sessions", first_time)

    def test_ztp_password_hash(self):
        ztp = section(README, '\n### ZTP Tab\n', '\n### Upgrade Tab\n')
        api = read('html/provision-api.sh')
        page = read('html/provision.html')
        self.assertIn("echo 'cumulus:$6$<salt>$<hash>' | chpasswd -e\n", ztp)
        self.assertIn('''return "%secho 'cumulus:%s' | chpasswd -e" % (''', api)
        self.assertIn("'openssl', 'passwd', '-6'", api)
        self.assertIn('`openssl passwd -6`', ztp)
        self.assertIn('max 128 characters', api)
        self.assertIn('at most 128 characters', ztp)
        self.assertIn("'error': f'ZTP script was not saved: {exc}'", api)
        self.assertIn('`ZTP script was not saved:`', ztp)
        self.assertIn('(stored as a hash, it cannot be shown)', page)
        self.assertIn('Password is set in clear text.', page)
        self.assertIn('`stored as a hash`, still `in clear text`', ztp)
        self.assertIn('one literal cumulus password is required', api)
        self.assertIn('`one literal cumulus password is required`', ztp)
        update = CHANGELOG[CHANGELOG.index('\n## LLDPq 4.2.x upgrade notes\n'):]
        self.assertIn('press **Save** once', update)

    def test_telemetry_pending_change_stop(self):
        enable = section(README, '\n### enable on switches\n', '\n### dashboard features\n')
        api = read('html/fabric-api.sh')
        message = ('Pending un-applied NVUE changes on this switch, nothing was changed. '
                   "Review them with 'nv config diff', then apply or 'nv config detach' them "
                   'and retry.')
        # The API builds the sentence from three adjacent string literals.
        pieces = re.search(r'"echo \\"(Pending un-applied[^"]*)"\s*"([^"]*)"\s*"(and retry\.)\\"',
                           api)
        self.assertIsNotNone(pieces)
        self.assertEqual(''.join(pieces.groups()), message)
        self.assertIn('\nFailed: ' + message + '\n', enable)
        self.assertIn("'{ rc=$?; nv config detach >/dev/null 2>&1; exit $rc; }'", api)
        self.assertIn('NFA runs `nv config detach` in the same session', enable)
        self.assertIn('timeout=120', api)
        self.assertIn('120-second timeout', enable)
        docker_telemetry = section(DOCKER_DOC, '\n## Streaming telemetry\n',
                                   '\n## Removing NFA completely\n')
        self.assertIn('`Failed: Pending un-applied NVUE changes`', docker_telemetry)
        self.assertIn('[enable on switches](README.md#enable-on-switches)', docker_telemetry)

    def test_pping_vrf(self):
        tools = section(README, '\n## [09] cli tools\n', '\n```bash\n# parallel ping\n')
        pping = read('bin/pping')
        printed = ("Error: cannot ping in VRF '$vrf_name': no 'vrf' command, and "
                   "'ip vrf exec $vrf_name' failed (unknown VRF, or root is needed)")
        self.assertIn(printed, pping)
        self.assertIn('`' + printed.replace('$vrf_name', '<vrf>') + '`', tools)
        self.assertIn('vrf_ping="sudo -n ip vrf exec $vrf_name timeout $timeout ping"', pping)
        self.assertIn('`sudo -n`', tools)
        self.assertIn('`-v mgmt` is not needed there', tools)
        self.assertIn('(`pping` needs no `-v mgmt` here)', MGMT_VRF)

    def test_docker_storage_driver_of_the_native_installer(self):
        telemetry = section(README, '\n### installation options\n', '\n### workflow\n')
        install = read('install.sh')
        # One place for a new installation and for --enable-telemetry
        self.assertIn('if [[ "$installed_now" == "true" && ! -f /etc/docker/daemon.json ]] && ! overlay_works; then\n', install)
        told = ' '.join(telemetry.split())
        self.assertIn('the file and the Docker service are left alone', told)
        example = '{"bip": "192.168.250.1/24", "default-address-pools": [{"base": "192.168.251.0/24", "size": 26}]}'
        self.assertIn(example, telemetry)
        self.assertIn(example, install)
        ports = re.findall(r'- "(?:127\.0\.0\.1:)?(\d+):\d+"', read('telemetry/docker-compose.yaml'))
        self.assertIn(f"ports ({', '.join(sorted(ports))}) is taken", told)
        self.assertIn('`{"storage-driver": "vfs"}`', telemetry)
        self.assertIn('`--disable-telemetry` does not touch the file.', telemetry)

    def test_ask_ai_masking_and_command_rules(self):
        self.assertIn('***REDACTED***', read('html/ai-api.sh'))
        handling = section(README, '> **Data handling:**', 'The autonomous analyzer is triggered')
        self.assertIn('are replaced\n> by `***REDACTED***`', handling)
        self.assertIn('masked\n> for every provider, Ollama included', handling)
        contract = section(README, '### AI JSON special contract', '### Ordered row columns')
        self.assertIn('`analysis.json` is written masked for every provider', contract)
        self.assertIn('x-goog-api-key', read('html/ai-api.sh'))
        self.assertIn('`x-goog-api-key` request header', README)
        security = flat(section(README, '\n### security\n', '> **Authorization:**'))
        policy = read('html/ai_command_policy.py')
        for word in ('mlxlink', 'onie-install', 'shutdown', 'ztp'):
            self.assertIn(rf'r"\b{word}\b"', policy)
            self.assertIn(f'`{word}`', security)
        # reboot: refused everywhere but in "nv show system reboot ...".
        self.assertIn(r'r"(?<!\bnv show system )\breboot\b"', policy)
        self.assertIn('`reboot`', security)
        self.assertIn('`nv show system reboot ...` (reason, history)', security)
        self.assertIn(r'r"\bnv\s+config\s+(apply|replace|save|delete|patch|edit|detach|history)\b"',
                      policy)
        self.assertIn('`nv config apply|replace|save|delete|patch|edit|detach|history`', security)
        self.assertIn('"--show-fec"', policy)
        self.assertIn('`ethtool --show-fec <port>`', security)
        self.assertIn("'Command is not allowed from Device Details'", read('html/fabric-api.sh'))
        self.assertIn('`Command is not allowed from Device Details`', security)

    def test_discovery_range_fallback(self):
        discover = section(README, '\n### Discover Tab\n', '\n### Post-Provision Automation\n')
        refused = 'No discovery range configured. Enter a range of up to 1500 targets in Discover.'
        self.assertIn(f'raise ValueError("{refused}")', read('html/provision-api.sh'))
        self.assertIn(f'`{refused}`', discover)
        self.assertIn('that is not commented out', discover)
        self.assertIn('`a.b.c.10-a.b.c.249`', discover)
        self.assertIn('`192.0.2.192/27` selects `192.0.2.193-192.0.2.222`', discover)


if __name__ == '__main__':
    unittest.main()
