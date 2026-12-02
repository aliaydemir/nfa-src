"""NFA_HTTP_PORT: the plain HTTP listener of the container on another port.

A container on the host's network cannot share port 80 with another web
server. NFA_HTTP_PORT moves nginx's plain listener; the TLS twin of
NFA_HTTPS_PORT, the health probe and the ready line follow it. Unset, the
site file is byte for byte what the image ships, and a start without the
variable undoes an earlier start with it.
"""

import os
import shutil
import subprocess
import unittest

from test_docker_image_https import (
    DOCKERFILE, HTTPS_BLOCK, HttpsCase, NGINX_OK, PACKAGED_SITE, READY_BLOCK, ROOT, between)

HTTP_BLOCK = between('# ─── HTTP port (optional) ───', '# ─── HTTPS (optional) ───')
HTTP_SITE_LINE = 'HTTP_SITE_FILE=/etc/nginx/sites-available/nfa\n'
MARK = '# nfa-http'
TLS_MARK = '# nfa-https'


class HttpPortCase(HttpsCase):
    def run_start(self, **env):
        """The HTTP block, the HTTPS block and the ready lines, as the entrypoint runs them."""
        self.assertEqual(HTTP_BLOCK.count(HTTP_SITE_LINE), 1)
        source = '\n'.join((
            'set -e', f'SYSTEM_CONFIG_DIR="{self.system_config}"', 'SSHD_ENABLED=true',
            HTTP_BLOCK.replace(HTTP_SITE_LINE, f'HTTP_SITE_FILE="{self.site}"\n'),
            self.block(), READY_BLOCK, 'echo CONTINUED', ''))
        environment = {'PATH': f'{self.bin}{os.pathsep}{self.tools}', 'HOME': str(self.root),
                       'TMPDIR': str(self.root), 'CALLS': str(self.calls),
                       'SITE': str(self.site), 'NGINX_OK': NGINX_OK}
        environment.update(env)
        for log in self.calls.iterdir():
            if log.name != 'serial':
                log.unlink()
        return subprocess.run([shutil.which('bash'), '-c', source], capture_output=True,
                              text=True, timeout=30, env=environment)

    def started(self, **env):
        result = self.run_start(**env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.endswith('CONTINUED\n'), result.stdout)
        return result

    def refused(self, message, **env):
        """The start stops with one line, before the ready message, and the site is untouched."""
        before = self.site_text()
        result = self.run_start(**env)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, f'ERROR: {message}\n')
        self.assertEqual(result.stdout, '')
        self.assertEqual(self.site_text(), before)
        self.assertEqual(self.scratch_files(), [])

    def listen_lines(self):
        return [line.strip() for line in self.site_text().splitlines()
                if line.strip().startswith('listen ')]

    def moved_to(self, port):
        return PACKAGED_SITE.replace(
            '        listen 80 default_server;\n', f'        listen {port} default_server; {MARK}\n'
        ).replace(
            '        listen [::]:80 default_server;\n',
            f'        listen [::]:{port} default_server; {MARK}\n')


class HttpPortTests(HttpPortCase):
    def test_unset_empty_or_80_leaves_the_site_as_shipped(self):
        for env in ({}, {'NFA_HTTP_PORT': ''}, {'NFA_HTTP_PORT': '80'}):
            with self.subTest(env=env):
                result = self.started(**env)
                self.assertEqual(self.site_text(), PACKAGED_SITE)
                self.assertIn('Web UI on container port 80 (use the host port published to it)',
                              result.stdout)
                # Nothing was asked of ss: port 80 is nginx's own as before.
                self.assertEqual(self.called('ss'), [])

    def test_listener_is_moved_and_nothing_else_changes(self):
        result = self.started(NFA_HTTP_PORT='8080')
        self.assertEqual(self.site_text(), self.moved_to('8080'))
        self.assertEqual(self.listen_lines(), [f'listen 8080 default_server; {MARK}',
                                               f'listen [::]:8080 default_server; {MARK}'])
        self.assertIn('Web UI on container port 8080 (use the host port published to it)',
                      result.stdout)
        self.assertEqual(self.called('ss'), ['-H|-ltn|sport = :8080'])
        self.assertEqual(result.stderr, '')
        self.assertEqual(self.scratch_files(), [])

    def test_restart_keeps_moves_and_undoes(self):
        self.started(NFA_HTTP_PORT='8080')
        self.started(NFA_HTTP_PORT='8080')
        self.assertEqual(self.site_text(), self.moved_to('8080'))
        self.started(NFA_HTTP_PORT='9090')
        self.assertEqual(self.site_text(), self.moved_to('9090'))
        self.started()
        self.assertEqual(self.site_text(), PACKAGED_SITE)

    def test_ipv4_only_site_moves_its_one_line(self):
        ipv4_only = PACKAGED_SITE.replace('        listen [::]:80 default_server;\n', '')
        self.site.write_text(ipv4_only)
        self.started(NFA_HTTP_PORT='8080')
        self.assertEqual(self.listen_lines(), [f'listen 8080 default_server; {MARK}'])
        self.started()
        self.assertEqual(self.site_text(), ipv4_only)

    def test_tls_listener_follows_the_moved_one(self):
        result = self.started(NFA_HTTP_PORT='8080', NFA_HTTPS_PORT='8443')
        self.assertEqual(self.listen_lines(), [
            f'listen 8080 default_server; {MARK}', f'listen 8443 ssl default_server; {TLS_MARK}',
            f'listen [::]:8080 default_server; {MARK}',
            f'listen [::]:8443 ssl default_server; {TLS_MARK}'])
        self.assertIn('HTTPS: container port 8443, self-signed certificate', result.stdout)
        # Both go again, in either order of leaving.
        self.started(NFA_HTTPS_PORT='8443')
        self.assertEqual(self.listen_lines(), [
            'listen 80 default_server;', f'listen 8443 ssl default_server; {TLS_MARK}',
            'listen [::]:80 default_server;', f'listen [::]:8443 ssl default_server; {TLS_MARK}'])
        self.started()
        self.assertEqual(self.site_text(), PACKAGED_SITE)

    def test_tls_on_the_http_port_is_not_enabled(self):
        result = self.started(NFA_HTTP_PORT='8443', NFA_HTTPS_PORT='8443')
        self.assertEqual(self.site_text(), self.moved_to('8443'))
        self.assertEqual(
            result.stderr,
            '  ⚠ HTTPS not enabled (NFA_HTTPS_PORT=8443): TCP port 8443 is the plain HTTP port '
            '(NFA_HTTP_PORT); the web UI is served over HTTP only\n')

    def test_site_is_rewritten_the_same_by_every_awk(self):
        for name in ('mawk', 'gawk', 'awk', '/usr/bin/awk', 'busybox'):
            path = shutil.which(name)
            if not path:
                continue
            with self.subTest(awk=path):
                (self.tools / 'awk').unlink()
                if name == 'busybox':
                    (self.tools / 'awk').write_text(f'#!/bin/sh\nexec "{path}" awk "$@"\n')
                    (self.tools / 'awk').chmod(0o755)
                else:
                    (self.tools / 'awk').symlink_to(path)
                self.site.write_text(PACKAGED_SITE)
                self.started(NFA_HTTP_PORT='8080', NFA_HTTPS_PORT='8443')
                self.assertEqual(len(self.listen_lines()), 4)
                self.started(NFA_HTTP_PORT='8080')
                self.assertEqual(self.site_text(), self.moved_to('8080'))
                self.started()
                self.assertEqual(self.site_text(), PACKAGED_SITE)


class HttpPortRefusalTests(HttpPortCase):
    def test_value_that_is_not_a_port_stops_the_start(self):
        for value in ('abc', '0', '080', '65536', '123456', '80 81', '-1'):
            with self.subTest(value=value):
                self.refused(f"NFA_HTTP_PORT must be a TCP port (1-65535): '{value}'",
                             NFA_HTTP_PORT=value)

    def test_highest_port_is_accepted(self):
        self.started(NFA_HTTP_PORT='65535')
        self.assertEqual(self.site_text(), self.moved_to('65535'))

    def test_provisioning_needs_port_80(self):
        self.refused('NFA_HTTP_PORT=8080 cannot be used with NFA_DHCP_MODE=host: '
                     'ONIE and ZTP clients fetch from port 80',
                     NFA_HTTP_PORT='8080', NFA_DHCP_MODE='host')
        # Port 80 with provisioning is the ordinary case.
        self.started(NFA_HTTP_PORT='80', NFA_DHCP_MODE='host')

    def test_port_in_use_or_unknown_stops_the_start(self):
        self.refused('NFA_HTTP_PORT=8080 is already in use',
                     NFA_HTTP_PORT='8080', FAKE_LISTENING='8080')
        self.refused("NFA_HTTP_PORT=8080 could not be checked for another listener ('ss' failed)",
                     NFA_HTTP_PORT='8080', FAKE_SS_RC='1')
        self.started(NFA_HTTP_PORT='8080', FAKE_LISTENING='80 8765')

    def test_site_without_a_listen_line_stops_the_start(self):
        self.site.write_text(PACKAGED_SITE.replace('listen ', 'port '))
        self.refused(f'the HTTP listener could not be moved to port 8080 in {self.site} '
                     '(no listen line, or the file cannot be written)', NFA_HTTP_PORT='8080')


class HealthProbeTests(unittest.TestCase):
    def test_probe_asks_the_port_the_listener_is_on(self):
        self.assertIn('    CMD nfa-vrf curl -fsS "http://127.0.0.1:${NFA_HTTP_PORT:-80}/auth-api'
                      '?action=check" | grep -q \'"authenticated"\' || exit 1\n', DOCKERFILE)

    def test_guide_shows_the_variable_with_host_networking(self):
        guide = (ROOT / 'DOCKER.md').read_text()
        section = guide[guide.index('\n#### Next to another web server\n'):
                        guide.index('\n### On a Cumulus switch\n')]
        for line in ('  --network host \\\n', '  -e NFA_HTTP_PORT=8080 \\\n',
                     '  -e CONSOLE_PTY_PORT=18765 \\\n'):
            self.assertIn(line, section)
        self.assertIn('cannot be combined with\n`NFA_DHCP_MODE=host`', section)

    def test_http_block_runs_before_the_tls_one(self):
        self.assertIn('HTTP_PORT="${NFA_HTTP_LISTEN_PORT:-80}"', HTTPS_BLOCK)
        self.assertTrue(HTTP_BLOCK.rstrip().endswith('_setup_http_port'))


if __name__ == '__main__':
    unittest.main()
