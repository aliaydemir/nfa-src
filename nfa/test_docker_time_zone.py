"""TZ of the container: what cron starts does not see the variable and reads /etc/localtime.

The image had no time zone data either, so `TZ=Europe/Istanbul`, which both Compose files
pass on, called the UTC time "Europe", and the summary of nine o'clock came at noon.
"""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENTRYPOINT = (ROOT / 'docker' / 'docker-entrypoint.sh').read_text(encoding='utf-8')
BLOCK = ENTRYPOINT[ENTRYPOINT.index('# ─── Time zone ───\n'):ENTRYPOINT.index('# ─── VRF Setup (Cumulus switch only) ───\n')]


class TimeZoneTests(unittest.TestCase):
    def start(self, zone, *, image=True, mounted=False, readonly=False):
        """(TZ of the services, target of /etc/localtime, /etc/timezone, what the log says)."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / 'etc').mkdir()
            (base / 'etc/localtime').write_text('the UTC of the image')
            (base / 'etc/timezone').write_text('UTC\n')
            if image:
                (base / 'zones/Europe').mkdir(parents=True)
                for name in ('UTC', 'Europe/Istanbul'):
                    (base / 'zones' / name).write_text(name)
            (base / 'mountinfo').write_text('36 35 98:0 / /etc/hosts rw - ext4 /dev/x rw\n'
                                            + ('37 35 98:0 / /etc/localtime ro - ext4 /dev/x rw\n' if mounted else ''))
            block = BLOCK
            for path, instead in (("' /etc/localtime ' /proc/self/mountinfo", f"' /etc/localtime ' {base}/mountinfo"),
                                  ('/usr/share/zoneinfo', f'{base}/zones'), ('" /etc/localtime', f'" {base}/etc/localtime'),
                                  ('> /etc/timezone', f'> {base}/etc/timezone')):
                self.assertIn(path, block)
                block = block.replace(path, instead)
            if readonly:
                block = 'ln() { return 1; }\n' + block
            env = {'PATH': os.environ['PATH'], **({} if zone is None else {'TZ': zone})}
            result = subprocess.run(['bash', '-c', 'set -e\n' + block + '\nenv | sed -n "s/^TZ=//p"'],
                                    env=env, capture_output=True, text=True, timeout=20, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            link = base / 'etc/localtime'
            return (result.stdout.strip(), os.path.relpath(os.readlink(link), base / 'zones') if link.is_symlink() else '',
                    (base / 'etc/timezone').read_text().strip(), result.stderr)

    def test_the_zone_reaches_what_cron_starts(self):
        self.assertEqual(self.start('Europe/Istanbul'), ('Europe/Istanbul', 'Europe/Istanbul', 'Europe/Istanbul', ''))
        self.assertEqual(self.start(':Europe/Istanbul')[:3], ('Europe/Istanbul',) * 3)
        for zone in ('UTC', None, ':/etc/localtime'):          # nothing is touched
            self.assertEqual(self.start(zone), (zone or '', '', 'UTC', ''))

    def test_a_zone_that_nobody_knows_is_utc_for_all_and_the_log_says_so(self):
        for zone in ('Istanbul', '../etc/passwd', '/etc/passwd', 'Europe', 'CET-1CEST,M3.5.0,M10.5.0/3', '$(id)', 'a b'):
            with self.subTest(zone=zone):
                services, link, name, said = self.start(zone)
                self.assertEqual((services, link, name), ('UTC', '', 'UTC'))
                self.assertIn(f'⚠ TZ={zone} is no time zone that this image knows', said)

    def test_an_image_from_before_the_time_zones_goes_on_in_utc(self):
        self.assertEqual(self.start('UTC', image=False), ('UTC', '', 'UTC', ''))
        services, link, name, said = self.start('Europe/Istanbul', image=False)
        self.assertEqual((services, link, name), ('UTC', '', 'UTC'))
        self.assertIn('all times are in UTC', said)

    def test_the_zone_of_the_host_mounted_into_the_container_counts_for_all(self):
        # The image sets TZ=UTC: only what cron started had the zone of the host
        for zone in ('UTC', 'Europe/Istanbul', ':/etc/localtime'):
            with self.subTest(zone=zone):
                self.assertEqual(self.start(zone, mounted=True), (':/etc/localtime', '', 'UTC', ''))

    def test_a_link_that_cannot_be_made_does_not_end_the_start(self):
        self.assertEqual(self.start('Europe/Istanbul', readonly=True)[:3], ('Europe/Istanbul', '', 'UTC'))

    def test_the_image_has_the_time_zones_and_both_compose_files_pass_tz_on(self):
        dockerfile = (ROOT / 'docker' / 'Dockerfile').read_text(encoding='utf-8')
        self.assertRegex(dockerfile[:dockerfile.index('rm -rf /var/lib/apt/lists')], r'(?m)^    [a-z0-9 -]*\btzdata\b')
        for name in ('docker-compose.yml', 'docker-compose.provisioning.yml'):
            self.assertRegex((ROOT / 'docker' / name).read_text(encoding='utf-8'), r'TZ[=:] ?"?\$\{TZ:-UTC\}')

    def test_it_is_set_before_the_first_service_starts(self):
        self.assertLess(ENTRYPOINT.index(BLOCK), re.search(r'(?m)^service cron start', ENTRYPOINT).start())


if __name__ == '__main__':
    unittest.main()
