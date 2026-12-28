#!/usr/bin/env python3
"""An update keeps what the user put into the folder of NFA.

The folder is made anew by every update. Scripts and notes in it were deleted
without a word, and the list of send-cmd, which the guide says to edit, was
replaced by the packaged one.
"""

import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
SHIPPED = (ROOT / "nfa/commands").read_text(encoding="utf-8")


def tree(folder):
    return {str(path.relative_to(folder)): (os.readlink(path) if path.is_symlink() else
                                            path.read_text() if path.is_file() else None)
            for path in sorted(folder.rglob("*"))}


class UpdateKeepsOwnFilesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.old, self.new, self.source = (self.root / name for name in ("old", "new", "source"))
        for folder in (self.old, self.new):
            self.write(folder, {"monitor.sh": folder.name, "commands": SHIPPED,
                                "sw-base/cmd": folder.name, "telemetry/docker-compose.yaml": folder.name})
        self.write(self.source / "nfa", {"monitor.sh": "new", "auth_users.py": "new", "commands": SHIPPED})

    def write(self, folder, files):
        for name, text in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text)

    def take_over(self, before="", admin=False):
        start = INSTALL.index("keep_own_files() {")
        function = INSTALL[start:INSTALL.index("\n}\n", start) + 3]
        script = f'''
            NFA_USER=noc ADMIN_UPDATE={str(admin).lower()}
            root_run() {{ "$@"; }}
            {before}
            {function}
            keep_own_files "{self.old}" "{self.new}" || exit 1'''
        tools = self.root / "tools"
        tools.mkdir(exist_ok=True)
        (tools / "sudo").write_text('#!/bin/bash\n[ "$1 $2 $3" = "-H -u noc" ] || exit 9\necho "as the account" >&2\nshift 3; exec "$@"\n')
        (tools / "sudo").chmod(0o755)
        return subprocess.run(["bash", "-ec", script], cwd=self.source, capture_output=True, text=True, timeout=20,
                              env={**os.environ, "PATH": f"{tools}:{os.environ['PATH']}"})

    def test_the_copy_finds_nothing_in_its_way(self):
        # Ubuntu 26.04: cp 9.7 --parents, told to replace a file, fails with
        # "File exists" when a file in a folder came before it. Every update
        # was taken back there once the list of send-cmd had been edited.
        self.write(self.old, {"commands": "uptime\n", "notes/mine.txt": "notes", "telemetry/override.yaml": "mine"})
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "cp").write_text('#!/bin/bash\nfor name in "${@:6}"; do\n'
                                  f'    [[ ! -e "{self.new}/$name" ]] || {{ echo "$name: File exists" >&2; exit 1; }}\n'
                                  'done\nPATH=${PATH#*:} exec cp "$@"\n')
        (tools / "cp").chmod(0o755)
        for admin in (False, True):
            with self.subTest(admin=admin):
                for name in ("commands", "notes/mine.txt", "telemetry/override.yaml"):
                    (self.new / name).unlink(missing_ok=True)  # a hard link into the old folder
                self.write(self.new, {"commands": SHIPPED})
                result = self.take_over(admin=admin)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((self.new / "commands").read_text(), "uptime\n")
                self.assertEqual((self.new / "notes/mine.txt").read_text(), "notes")
        self.assertEqual((self.old / "commands").read_text(), "uptime\n")

    def test_files_of_the_user_come_along(self):
        own = {"my notes.txt": "notes", "photos/2026/1.jpg": "picture", "photos/2026/2.jpg": "another", "photos/3.jpg": "third",
               "-x\nand a line": "odd name", "sw-base/cmd.mine": "in a folder of NFA", "telemetry/data/a": "data",
               "telemetry/docker-compose.override.yaml": "override", "ideas.tmp": "ideas", "test_ping.sh": "ping",
               "test_lab/poetry.lock": "lock", "tools/.git/HEAD": "ref", "topology_old.dot.bkp": "backup", "auth_users.py.mine": "mine",
               ".env": "hidden", "notes/.nfa-mine": "hidden in a folder"}
        self.write(self.old, own)
        self.write(self.old, {"tools/__pycache__/x.pyc": "made again by itself"})
        modes = {"my notes.txt": 0o604, "sw-base/cmd.mine": 0o755, "ideas.tmp": 0o666, "photos": 0o700, "photos/2026": 0o751, "tools": 0o755}
        for name, mode in modes.items():
            os.chmod(self.old / name, mode)
        (self.old / "empty/inside").mkdir(parents=True)
        (self.old / "link").symlink_to("/nowhere")
        before = tree(self.old)
        for admin in (False, True):
            with self.subTest(admin=admin):
                result = self.take_over(admin=admin)
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
                self.assertEqual({name: text for name, text in tree(self.new).items() if name in own}, own)
                self.assertEqual({name: (self.new / name).stat().st_mode & 0o777 for name in modes}, modes)
                self.assertTrue((self.new / "empty/inside").is_dir())
                self.assertEqual(sorted(path.name for path in (self.new / "tools").iterdir()), [".git"])
                self.assertEqual(os.readlink(self.new / "link"), "/nowhere")
                self.assertEqual((self.new / "sw-base/cmd").read_text(), "new")
                self.assertEqual(tree(self.old), before)        # the rollback needs it
                # A link takes no space. Root makes none where the account can put something in the way.
                self.assertEqual((self.new / "my notes.txt").samefile(self.old / "my notes.txt"), not admin)
                self.assertEqual("as the account" in result.stderr, admin)
                # What is said names a new folder once, not every file in it.
                said = [line[4:] for line in result.stderr.splitlines() if line.startswith("  • ")]
                self.assertEqual(sorted(said), sorted([
                    "my\\ notes.txt", "photos", "$'-x\\nand a line'", "sw-base/cmd.mine", "telemetry/data", "link", "empty",
                    "telemetry/docker-compose.override.yaml", "ideas.tmp", "test_ping.sh", "test_lab", "tools",
                    "topology_old.dot.bkp", "auth_users.py.mine", ".env", "notes"]))
                self.assertEqual(result.stderr.count(f"Kept from the previous {self.new}:\n"), 1)
            subprocess.run(["rm", "-r", str(self.new)], check=True)
            self.write(self.new, {"monitor.sh": "new", "commands": SHIPPED, "sw-base/cmd": "new", "telemetry/docker-compose.yaml": "new"})

    def test_a_folder_that_docker_made_in_the_place_of_a_file(self):
        # A container of the user's own mounts it and started during the update.
        self.write(self.old, {"telemetry/certs/ca.pem": "mine", "telemetry/certs/README": "mine"})
        for admin in (False, True):
            with self.subTest(admin=admin):
                (self.new / "telemetry/certs/ca.pem").mkdir(parents=True)
                result = self.take_over(admin=admin)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((self.new / "telemetry/certs/ca.pem").read_text(), "mine")
            subprocess.run(["rm", "-r", str(self.new / "telemetry/certs")], check=True)

    def test_the_list_of_send_cmd_is_the_user_s(self):
        (self.old / "commands").write_text("uptime\n")
        result = self.take_over()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.new / "commands").read_text(), "uptime\n")
        self.assertIn("  • commands\n", result.stderr)

    def test_a_list_nobody_changed_is_the_new_release_s(self):
        # When the list changes, the checksum of the old one stays in
        # keep_own_files and that of the new one joins it.
        self.assertIn(hashlib.md5(SHIPPED.encode()).hexdigest(), INSTALL)
        self.assertIn("4b8f2ff3f2eeef033378f4f1245285ff", INSTALL)      # until 0.1.81
        (self.new / "commands").write_text("a list with more in it\n")
        result = self.take_over()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual((self.new / "commands").read_text(), "a list with more in it\n")

    def test_what_belongs_to_nfa_is_the_new_release_s(self):
        expected = tree(self.new)
        # Shipped, and taken out of the folder by the installer on purpose.
        self.write(self.old, {"auth_users.py": "old"})
        self.write(self.old, {name: "old" for name in (
            "test_gone.py", "test_gone.mjs", "bmc.yaml.lock", "monitor.pid", "topology.dot.bkp",
            "topology_config.yaml.bkp", ".git/HEAD", "__pycache__/x.pyc", "sw-base/__pycache__/x.pyc",
            ".assets-run.uFyExy/rows/000000.row", ".assets.ini.publish.x", ".devices.yaml.tmp.x", ".bmc-x.tmp",
            ".last_monitor_trigger_check", ".nfa-write-x", ".collect-transceiver-fw-last-run")})
        # A link into the web folder, where that file is missing at the moment.
        (self.new / "topology.dot").symlink_to("/nowhere/new")
        (self.old / "topology.dot").symlink_to("/nowhere/old")
        (self.new / "sw-base/link").symlink_to("/nowhere/new")
        (self.old / "sw-base/link").symlink_to("/nowhere/old")
        expected.update({"topology.dot": "/nowhere/new", "sw-base/link": "/nowhere/new"})
        result = self.take_over()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertEqual(tree(self.new), expected)

    def test_a_link_in_the_new_folder_is_not_followed(self):
        (self.root / "elsewhere").write_text("not touched")
        (self.old / "commands").write_text("uptime\n")
        for admin in (False, True):
            (self.new / "commands").unlink()
            (self.new / "commands").symlink_to(self.root / "elsewhere")
            self.assertEqual(self.take_over(admin=admin).returncode, 0)
            self.assertEqual((self.root / "elsewhere").read_text(), "not touched")
            self.assertEqual((self.new / "commands").read_text(), "uptime\n")

    def test_a_name_cannot_write_to_the_terminal(self):
        (self.old / "\x1b]0;title\x07").write_text("odd")
        result = self.take_over()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("\x1b", result.stderr)

    def test_a_failure_stops_the_update(self):
        self.write(self.old, {"notes.txt": "notes"})
        for before in ("find() { return 1; }; export -f find",
                       "xargs() { cat > /dev/null; return 123; }; export -f xargs",
                       f"mv {self.old} {self.old}.gone"):
            with self.subTest(before=before):
                self.assertEqual(self.take_over(before).returncode, 1)

    def test_the_update_does_it_while_the_old_folder_can_still_come_back(self):
        update = INSTALL.index('step "Restoring monitoring data..."')
        call = INSTALL.index('keep_own_files "$UPDATE_ROLLBACK_DIR/install" "$NFA_INSTALL_DIR"', update)
        self.assertIn("exit 1", INSTALL[call:INSTALL.index("\n    fi\n", call)])
        self.assertLess(call, INSTALL.index("nfa_install_exit_handler 0 return", update))
        # Later than the last step that sets owners and modes in the folder:
        # a link shares them with the previous tree.
        self.assertGreater(call, INSTALL.rindex('chown -R "$NFA_USER:www-data" "$NFA_INSTALL_DIR"\n'))


if __name__ == "__main__":
    unittest.main()
