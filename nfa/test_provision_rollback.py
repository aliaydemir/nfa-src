#!/usr/bin/env python3
"""A save of Provision whose DHCP server does not start again.

The old files came back, but the marker of the unfinished save stayed because the server
did not. From then on every request of the page was answered "A previous Provision save
could not be recovered": Stop, Start, Inventory, ZTP and the DHCP log alike, until somebody
deleted a hidden file on the server.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))
SOURCE = (ROOT / "html/provision-api.sh").read_text(encoding="utf-8")
BODY = SOURCE.split("python3 << 'PYTHON_SCRIPT'\n", 1)[1].split("# ======================== ROUTER ========================", 1)[0]
# dhcpd takes a comment in any encoding.
OLD = "# Schaltschränke\nhost a {hardware ethernet 02:00:00:00:00:01; fixed-address 192.0.2.11;}\n".encode("latin-1")


class RollbackTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.hosts, self.inventory = self.root / "dhcpd.hosts", self.root / "inventory.json"
        environment = mock.patch.dict(os.environ, {"NFA_DIR": str(self.root), "WEB_ROOT": str(self.root), "DHCP_HOSTS_FILE": str(self.hosts),
                                                   "DHCP_CONF_FILE": str(self.root / "dhcpd.conf"), "PROVISION_UPLOAD_DIR": str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)
        self.api = {}
        exec(compile(BODY, "provision-api.sh", "exec"), self.api)
        self.marker = self.root / "marker.json"
        self.api.update(PROVISION_TRANSACTION_FILE=str(self.marker), DHCP_OPERATION_LOCK_FILE=str(self.root / "a.lock"),
                        INVENTORY_LOCK_FILE=str(self.root / "b.lock"), INVENTORY_FILE=str(self.inventory), restart_dhcp=lambda: (False, "port 67 is taken"),
                        stop_dhcp_best_effort=lambda: None, dhcp_is_running=lambda: False)
        self.hosts.write_bytes(OLD)
        self.inventory.write_text('{"bindings": []}')

    def begin(self, phase="activating"):
        """A save as far as `phase`, with DHCP running before and after it."""
        candidates = [(str(self.inventory), '{"bindings": [1]}', 0o664), (str(self.hosts), "# new\n", 0o664)]
        journal = self.api["begin_provision_transaction"]("inventory-save", candidates, "running", "running")
        for path, content, mode in candidates:
            self.api["atomic_write_text"](path, content, mode)
        if phase != "prepared":
            self.api["mark_provision_transaction"](journal, "activating")
        if phase == "committed":
            self.api["mark_provision_transaction"](journal, "committed")
        return journal

    def test_the_old_files_come_back_byte_for_byte_and_the_page_stays_open(self):
        problem = self.api["rollback_provision_transaction"](self.begin())
        self.assertEqual(problem, "The previous files are back, but DHCP is not as it was: port 67 is taken")
        self.assertEqual((self.hosts.read_bytes(), self.inventory.read_text()), (OLD, '{"bindings": []}'))
        self.assertFalse(self.marker.exists())
        # The next save can begin, and the next request finds nothing to recover.
        self.assertFalse(self.api["recover_pending_provision_transaction"]())
        self.api["restart_dhcp"] = lambda: (True, "restarted")
        self.assertEqual(self.api["rollback_provision_transaction"](self.begin()), "")

    def test_a_save_that_was_cut_off_is_finished_without_the_server_too(self):
        for phase, hosts in (("prepared", OLD), ("activating", OLD), ("committed", b"# new\n")):
            with self.subTest(phase=phase):
                self.hosts.write_bytes(OLD)
                self.begin(phase)
                self.assertTrue(self.marker.exists())
                with mock.patch.object(sys, "stderr") as log:
                    self.assertTrue(self.api["recover_pending_provision_transaction"]())
                self.assertIn("port 67 is taken", "".join(str(call.args[0]) for call in log.write.call_args_list))
                self.assertEqual(self.hosts.read_bytes(), hosts)
                self.assertFalse(self.marker.exists())

    def test_on_a_server_where_etc_dhcp_belongs_to_root(self):
        """There the web server writes with sudo. The answer compared bytes with text, so every rollback failed."""
        etc = self.root / "etc-dhcp"
        etc.mkdir()
        live = {name: etc / name for name in ("dhcpd.conf", "dhcpd.hosts")}
        for path in live.values():
            path.write_bytes(OLD)
        real, used = subprocess.run, []

        def run(command, **options):
            self.assertEqual(command[0], "sudo")
            used.append(command[1])
            return real([part.replace("/etc/dhcp", str(etc)) for part in command[1:]], **options)

        def mapped(call):
            return lambda path, *more, **options: call(str(path).replace("/etc/dhcp", str(etc)), *more, **options)

        def mkstemp(**where):
            if where.get("dir") == "/etc/dhcp":
                raise PermissionError("the folder is root's")
            return tempfile.mkstemp(**where)

        def like(module, **own):
            return SimpleNamespace(**{**vars(module), **own})

        self.api.update(subprocess=like(subprocess, run=run), tempfile=like(tempfile, mkstemp=mkstemp), open=mapped(open),
                        os=like(os, stat=mapped(os.stat), path=like(os.path, exists=mapped(os.path.exists))))
        for content, expected in (("# neu ü\n", "# neu ü\n".encode()), (OLD, OLD)):
            for name, path in live.items():
                self.api["atomic_write_text"](f"/etc/dhcp/{name}", content, 0o664)
                self.assertEqual(path.read_bytes(), expected)
        self.assertLessEqual({"cp", "chmod", "sync", "mv", "rm"}, set(used))
        self.assertEqual(sorted(path.name for path in etc.iterdir()), sorted(live))

    def test_files_that_cannot_be_put_back_still_keep_the_marker(self):
        journal = self.begin()
        with mock.patch.dict(self.api, restore_file_snapshot=mock.Mock(side_effect=OSError("disk is full"))):
            with self.assertRaisesRegex(OSError, "disk is full"):
                self.api["rollback_provision_transaction"](journal)
        self.assertEqual(json.loads(self.marker.read_text())["phase"], "activating")
        self.assertTrue(self.api["recover_pending_provision_transaction"]())
        self.assertEqual(self.hosts.read_bytes(), OLD)


if __name__ == "__main__":
    unittest.main()
