#!/usr/bin/env python3
"""Locks of Provision that a page and the scheduler both open.

In the container the pages run as root and the scheduler as www-data. A page
that was opened in the first minute created the DHCP lock for root alone, and
the scheduled discovery and the resuming of upgrades never ran again.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ContainerProvisionLockTests(unittest.TestCase):
    def test_the_entrypoint_prepares_every_lock_beside_the_pages(self):
        api = (ROOT / "html/provision-api.sh").read_text(encoding="utf-8")
        locks = set(re.findall(r"f'\{WEB_ROOT\}/(\.[a-z-]+\.lock)'", api))
        self.assertIn(".dhcp-operation.lock", locks)
        entrypoint = (ROOT / "docker/docker-entrypoint.sh").read_text(encoding="utf-8").replace("\\\n", " ")
        prepared = " ".join(re.findall(r"^_prepare_shared_lock_files (.+)$", entrypoint, re.M)).split()
        self.assertEqual({f"/var/www/html/{name}" for name in locks} - set(prepared), set())
        # Before cron starts the scheduler and nginx the pages.
        self.assertLess(entrypoint.index("/var/www/html/.dhcp-operation.lock"), entrypoint.index("cat > /etc/cron.d/nfa"))


if __name__ == "__main__":
    unittest.main()
