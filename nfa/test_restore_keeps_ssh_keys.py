#!/usr/bin/env python3
"""A restore with an SSH key works beside a private ~/.ssh and never loses a key.

Setup restores a bundle as www-data and does everything below the collector's
home as the collector. It looked for the keys with its own eyes though, and
www-data may not search a ~/.ssh of mode 0700. The snapshot called the
collector's key missing, the check of the staged key failed for the same
reason, and the rollback removed what had been "missing" before: the restore
ended with "all targets were restored" and without the key of every switch.
"""

from __future__ import annotations

import base64
import errno
import grp
import io
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backup_import  # noqa: E402


USER = pwd.getpwuid(os.getuid()).pw_name


def make_key(folder, name, kind="ed25519"):
    size = ["-b", "2048"] if kind == "rsa" else []
    subprocess.run(["ssh-keygen", "-q", "-t", kind, *size, "-N", "", "-C", "test", "-f", str(folder / name)],
                   check=True, timeout=30)
    return (folder / name).read_bytes(), (folder / (name + ".pub")).read_bytes()


@unittest.skipIf(os.getuid() == 0, "root sees every folder")
class RestoreKeepsSshKeysTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="nfa-restore-keys-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(os.path.realpath(temporary.name))
        for name in ("home", "nfa", "web", "keys"):
            (self.root / name).mkdir()
        self.ssh = self.root / "home/.ssh"
        (self.root / "web/display-aliases.json").write_text('{"interfaces": {}, "devices": {"leaf-01": "Old"}}')
        self.new_key = make_key(self.root / "keys", "id_ed25519")

        expanduser, look, look_at_link = os.path.expanduser, os.stat, os.lstat

        def blind(real):
            # What www-data sees of a folder that it may not search.
            def seen(path, *args, **kwargs):
                if not isinstance(path, int) and Path(os.path.abspath(path)).parent == self.ssh:
                    raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
                return real(path, *args, **kwargs)
            return seen

        def as_collector(_user, arguments, **kwargs):
            return backup_import._run(arguments, **kwargs)

        own_group = types.SimpleNamespace(gr_gid=os.getgid())
        for patch in (
            mock.patch.object(os.path, "expanduser", side_effect=lambda path: (
                str(self.root / "home") + path[1 + len(USER):] if path.startswith("~" + USER) else expanduser(path))),
            mock.patch.object(os, "stat", side_effect=blind(look)),
            mock.patch.object(os, "lstat", side_effect=blind(look_at_link)),
            mock.patch.object(backup_import, "_as_collector", side_effect=as_collector),
            mock.patch.object(backup_import, "_docker_environment", return_value=False),
            mock.patch.object(grp, "getgrnam", return_value=own_group),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def files(self):
        listing = subprocess.run(
            ["bash", "-c", 'cd "$1" 2>/dev/null && stat -c "%a %n" . && for f in *; do stat -c "%a %n" "$f"; cksum < "$f"; done',
             "list", str(self.ssh)], capture_output=True, text=True, timeout=10).stdout
        return listing.splitlines()

    def restore(self):
        buffer = io.BytesIO()
        members = {"display-aliases.json": b'{"interfaces": {}, "devices": {"leaf-01": "New"}}',
                   "ssh/id_ed25519": self.new_key[0], "ssh/id_ed25519.pub": self.new_key[1]}
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for name, content in members.items():
                member = tarfile.TarInfo(name)
                member.size, member.mode = len(content), 0o600
                archive.addfile(member, io.BytesIO(content))
        return backup_import.restore_bundle(
            base64.b64encode(buffer.getvalue()).decode(), nfa_user=USER, nfa_dir=str(self.root / "nfa"),
            web_root=str(self.root / "web"), pref_keys=(), validate_cron=lambda value: True, acquire_lock=lambda: None)

    def assert_new_key_is_in(self, *aside):
        self.assertEqual((self.ssh / "id_ed25519").read_bytes(), self.new_key[0])
        self.assertEqual(sorted(line.split()[:2] for line in self.files() if len(line.split()[0]) == 3),
                         sorted([["700", "."], ["600", "id_ed25519"], ["644", "id_ed25519.pub"]]
                                + [["644" if name.endswith(".pub") else "600", name] for name in aside]))
        self.assertIn("New", (self.root / "web/display-aliases.json").read_text())

    def test_the_first_key_of_a_new_server(self):
        self.assertEqual(self.restore()["keys"], ["id_ed25519", "id_ed25519.pub"])
        self.assert_new_key_is_in()

    def test_a_key_in_a_private_folder_is_replaced(self):
        for name, kind in (("id_ed25519", "ed25519"), ("id_rsa", "rsa")):
            with self.subTest(key=name):
                self.ssh.mkdir(mode=0o700, exist_ok=True)
                for old in ("id_ed25519", "id_ed25519.pub"):
                    subprocess.run(["rm", "-f", str(self.ssh / old)], check=True, timeout=10)
                old = make_key(self.ssh, name, kind)
                answer = self.restore()
                self.assertTrue(answer["success"])
                # The account of NFA is often that of a person: the other key may open other doors.
                aside = [f"{name}.before-restore", f"{name}.before-restore.pub"]
                self.assertEqual(answer["set_aside"], aside)
                self.assert_new_key_is_in(*aside)
                self.assertEqual([(self.ssh / copy).read_bytes() for copy in aside], list(old))
                # The key of the backup is there now: nothing is lost when it is restored once more.
                self.assertEqual(self.restore()["set_aside"], [])
                for copy in aside:
                    (self.ssh / copy).unlink()

    def test_keys_of_both_types_are_kept(self):
        self.ssh.mkdir(mode=0o700)
        old = {name: make_key(self.ssh, name, kind) for name, kind in (("id_ed25519", "ed25519"), ("id_rsa", "rsa"))}
        aside = [f"{name}.before-restore{half}" for name in old for half in ("", ".pub")]
        self.assertEqual(self.restore()["set_aside"], aside)
        self.assert_new_key_is_in(*aside)
        self.assertEqual([(self.ssh / copy).read_bytes() for copy in aside], [half for pair in old.values() for half in pair])

    def test_a_pair_set_aside_is_never_replaced(self):
        self.ssh.mkdir(mode=0o700)
        first = make_key(self.ssh, "id_rsa", "rsa")
        names = ["id_rsa.before-restore", "id_rsa.before-restore.pub"]
        self.assertEqual(self.restore()["set_aside"], names)
        # The same pair again: its copy is there already, and is named. A restore that fails leaves it.
        for name, content in zip(("id_rsa", "id_rsa.pub"), first):
            (self.ssh / name).write_bytes(content)
        with mock.patch.object(backup_import, "_commit_recovery_authority", side_effect=backup_import.BackupImportError("disk full")):
            with self.assertRaises(backup_import.BackupImportError):
                self.restore()
        self.assertEqual([(self.ssh / name).read_bytes() for name in names], list(first))
        self.assertEqual(self.restore()["set_aside"], names)
        self.assert_new_key_is_in(*names)
        # Another pair gets a name of its own.
        second = make_key(self.ssh, "id_rsa", "rsa")
        more = ["id_rsa.before-restore-2", "id_rsa.before-restore-2.pub"]
        self.assertEqual(self.restore()["set_aside"], more)
        self.assert_new_key_is_in(*more, *names)
        self.assertEqual([(self.ssh / name).read_bytes() for name in names + more], [*first, *second])

    def test_a_private_key_without_its_public_half_is_kept_too(self):
        self.ssh.mkdir(mode=0o700)
        old = make_key(self.ssh, "id_rsa", "rsa")
        (self.ssh / "id_rsa.pub").unlink()
        self.assertEqual(self.restore()["set_aside"], ["id_rsa.before-restore"])
        self.assertEqual((self.ssh / "id_rsa.before-restore").read_bytes(), old[0])

    def test_a_restore_that_fails_gives_every_key_back(self):
        self.ssh.mkdir(mode=0o700)
        make_key(self.ssh, "id_rsa", "rsa")
        aliases = self.root / "web/display-aliases.json"
        before, old_aliases = self.files(), aliases.read_bytes()
        for step in ("_stage_collector_file", "_activate_collector_file", "_commit_recovery_authority"):
            done = getattr(backup_import, step)

            def fail(entry, *args, **kwargs):
                # The last entry of the step: whatever came before it has been done.
                if isinstance(entry, str) or entry["name"] == "id_ed25519.pub":
                    raise backup_import.BackupImportError("disk full")
                return done(entry, *args, **kwargs)

            with self.subTest(step=step), mock.patch.object(backup_import, step, side_effect=fail):
                with self.assertRaisesRegex(backup_import.BackupImportError, "all targets were .*: disk full"):
                    self.restore()
                self.assertEqual(self.files(), before)
                self.assertEqual(aliases.read_bytes(), old_aliases)

    def test_a_key_that_is_a_link_is_not_followed(self):
        self.ssh.mkdir(mode=0o700)
        elsewhere = self.root / "keys/shared"
        elsewhere.write_text("not ours")
        (self.ssh / "id_ed25519").symlink_to(elsewhere)
        with self.assertRaisesRegex(backup_import.BackupImportError, "symbolic-link"):
            self.restore()
        self.assertEqual(elsewhere.read_text(), "not ours")
        self.assertEqual(os.readlink(self.ssh / "id_ed25519"), str(elsewhere))


if __name__ == "__main__":
    unittest.main()
