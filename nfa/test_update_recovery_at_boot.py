#!/usr/bin/env python3
"""After a power loss during an update the previous installation works again.

nfa-update-recovery.service puts it back at the next boot. It copied the files
without their owner: /etc/nfa.conf (0660) belonged to root, and nothing of NFA
could read its settings. And it began with "systemctl stop nginx". nginx waits
for this service at boot, so the stop took its start out of the queue, and the
web UI stayed down.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
HELPER = INSTALL.split("""cat > "$helper_tmp" <<'PYTHON'\n""", 1)[1].split("\nPYTHON\n", 1)[0]


class RecoveryAtBootTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="nfa-boot-recovery-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.helper = {"__name__": "helper"}
        exec(compile(HELPER, "nfa-update-recovery.py", "exec"), self.helper)

    def recover(self, *active):
        """The calls of systemctl while the named units are active."""
        tools, calls = self.root / "bin", self.root / "calls"
        for folder in (tools, self.root / "nfa", self.root / ".nfa-data-preserve.x"):
            folder.mkdir(exist_ok=True)
        calls.write_text("")
        (tools / "systemctl").write_text(
            f'#!/bin/bash\necho "$*" >> {calls}\n[[ "$1" != is-active ]] || [[ " {" ".join(active)} " == *" $3 "* ]]\n')
        (tools / "nginx").write_text("#!/bin/bash\n")
        for tool in tools.iterdir():
            tool.chmod(0o755)
        (self.root / "active.json").touch()
        self.helper.update(MARKER=self.root / "active.json", STATE_DIR=self.root, read_marker=lambda: {
            "install_dir": str(self.root / "nfa"), "web_root": str(self.root / "web"),
            "preserve_dir": str(self.root / ".nfa-data-preserve.x")})
        with mock.patch.dict(os.environ, PATH=f"{tools}:{os.environ['PATH']}"):
            self.helper["recover"]()
        self.assertFalse((self.root / "active.json").exists())
        return [line for line in calls.read_text().splitlines() if not line.startswith("is-active")]

    def test_the_queued_start_of_nginx_is_left_alone_at_boot(self):
        self.assertEqual(self.recover("nfa-recovery.path"), [
            "stop nfa-recovery.path", "daemon-reload", "--no-block start nfa-recovery.path"])

    def test_a_running_nginx_is_stopped(self):
        self.assertEqual(self.recover("nginx"), ["stop nginx", "stop nfa-recovery.path", "daemon-reload"])

    def test_a_file_comes_back_as_it_was(self):
        copy = self.helper["copy_node"]
        source = self.root / "snapshot"
        (source / "folder").mkdir(parents=True)
        settings = source / "folder/nfa.conf"
        settings.write_text("NFA_USER=nfa\n")
        settings.chmod(0o660)
        groups = [group for group in os.getgroups() if group != os.getgid()]
        if groups:
            os.chown(settings, -1, groups[0])
        os.utime(settings, (1_700_000_000, 1_700_000_000))
        (source / "folder/link").symlink_to("nfa.conf")
        copy(settings, self.root / "etc/nfa.conf")
        copy(source / "folder", self.root / "tree")
        copy(source / "folder/link", self.root / "etc/link")
        before = os.lstat(settings)
        for target in ("etc/nfa.conf", "tree/nfa.conf"):
            after = os.lstat(self.root / target)
            for field in ("st_mode", "st_uid", "st_gid", "st_mtime"):
                self.assertEqual(getattr(after, field), getattr(before, field), (target, field))
        self.assertEqual(os.readlink(self.root / "etc/link"), "nfa.conf")
        self.assertEqual(os.readlink(self.root / "tree/link"), "nfa.conf")
        with self.assertRaises(subprocess.CalledProcessError):
            copy(source / "missing", self.root / "etc/missing")


if __name__ == "__main__":
    unittest.main()
