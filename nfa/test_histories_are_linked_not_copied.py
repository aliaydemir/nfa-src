#!/usr/bin/env python3
"""A run keeps and publishes the histories of the ports by hard links.

They are 4 of the 5 GB of results of a fabric of 570 switches, and every run
copied them twice: to have them back if it fails, and into the web folder. A
link keeps what a copy keeps only as long as nobody writes in place.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
MONITOR = (HERE / "monitor.sh").read_text(encoding="utf-8")
HISTORIES = ("optical-history", "ber-history", "pfc-ecn-history")


def shell(*names):
    found = [re.search(r"(?ms)^HISTORY_FOLDERS=\(.*?\)$", MONITOR)[0]]
    for name in names:
        found.append(re.search(r"(?ms)^%s\(\) \{.*?^\}$" % name, MONITOR)[0])
    return "\n".join(found) + "\n"


class LinkedHistories(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.results = self.root / "nfa/monitor-results"
        self.web = self.root / "html"
        self.web.mkdir()
        for name in HISTORIES:
            self.write(f"{name}/leaf-01.json", f"{name} before")
            self.write(f"{name}/leaf-01.json.sha256", "digest")
        self.write("bgp-data/leaf-01.txt", "raw before")
        self.write("summary/bgp-summary.json", "{}")
        self.write(".nfa-current.json", "{}")

    def write(self, name, text):
        path = self.results / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def replace(self, name, text):
        """As the analyzers write a history."""
        path = self.results / name
        temporary = path.with_name(".new")
        temporary.write_text(text)
        os.replace(temporary, path)

    def run_shell(self, body, *functions, path=None):
        script = "set -u\n" + shell("is_history_folder", "link_or_copy_folder", *functions) + f"""
SCRIPT_DIR="{self.root}/nfa"; WEB_ROOT="{self.web}"; CP_REFLINK_ARGS=(--reflink=auto); NFA_PRIV=()
bundle_root="{self.root}/bundle"; mkdir -p "$bundle_root"
analysis_artifacts=(.nfa-current.json {" ".join(name + "/" for name in HISTORIES)} bgp-data/ routes-history/)
""" + body
        done = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                              env=dict(os.environ, PATH=f"{path}:{os.environ['PATH']}") if path else None)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def publish(self, path=None, user=""):
        body = f"NFA_USER={user or '$(id -un)'}" + """
for flag in $(compgen -v SKIP_); do unset "$flag"; done
SKIP_OPTICAL=false SKIP_DUPLICATE=false SKIP_EVPN_MH=false SKIP_PFC_ECN=false
SKIP_CONFIG_DRIFT=false SKIP_ROUTES=false SKIP_FABRIC_CHECK=false SKIP_PREDICTIVE=false
normalize_web_stage_permissions() { find "$1" -type f -exec chmod 664 {} +; }
publish_monitor_results_stage() { rm -rf "$2" && mv "$1" "$2"; }
publish_full_monitor_results || exit 1
"""
        self.run_shell(body, "publish_full_monitor_results", path=path)

    def contents(self, root):
        return {str(path.relative_to(root)): path.read_text() for path in root.rglob("*") if path.is_file()}

    def linked(self, one, other):
        return {str(path.relative_to(one)) for path in one.rglob("*")
                if path.is_file() and path.samefile(other / path.relative_to(one))}

    def test_what_a_failed_run_did_is_taken_back(self):
        before = self.contents(self.results)
        self.run_shell("snapshot_analysis_state || exit 1\n", "snapshot_analysis_state")
        backup = self.root / "bundle/analysis-backup/files"
        self.assertEqual(self.linked(backup, self.results),
                         {f"{name}/leaf-01.json{end}" for name in HISTORIES for end in ("", ".sha256")})
        for name in HISTORIES:
            self.replace(f"{name}/leaf-01.json", "of the failed run")
            self.write(f"{name}/leaf-02.json", "new switch")
        self.write("bgp-data/leaf-01.txt", "written in place")
        self.assertEqual((backup / "ber-history/leaf-01.json").read_text(), "ber-history before")
        self.run_shell("""
analysis_backup_dir="$bundle_root/analysis-backup"; analysis_transaction_active=true
validate_analysis_backup_manifest() { :; }
rollback_analysis_state || exit 1
""", "validate_analysis_recovery_authority", "rollback_analysis_state")
        self.assertEqual(self.contents(self.results), before)

    def test_the_published_results_do_not_change_with_the_next_run(self):
        self.publish()
        served = self.web / "monitor-results"
        before = self.contents(served)
        self.assertEqual(before, self.contents(self.results))
        self.assertEqual(self.linked(served, self.results),
                         {f"{name}/leaf-01.json{end}" for name in HISTORIES for end in ("", ".sha256")})
        for name in HISTORIES:
            self.replace(f"{name}/leaf-01.json", "of the next run")
        self.write("bgp-data/leaf-01.txt", "collected in place")
        self.write("summary/bgp-summary.json", '{"next": 1}')
        self.assertEqual(self.contents(served), before)
        self.publish()
        self.assertEqual(self.contents(served), self.contents(self.results))

    def test_where_files_cannot_be_linked_they_are_copied(self):
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "cp").write_text("""#!/bin/bash
if [ "$1" = -al ]; then
    # As cp does between two filesystems: the folders are there, no file is
    mkdir -p "$4"; echo "cp: cannot create hard link: Invalid cross-device link" >&2; exit 1
fi
exec /bin/cp "$@"
""")
        (tools / "cp").chmod(0o755)
        self.publish(path=tools)
        served = self.web / "monitor-results"
        self.assertEqual(self.contents(served), self.contents(self.results))
        self.assertEqual(self.linked(served, self.results), set())

    def test_results_on_another_disk_are_published_whole(self):
        disk = self.root / "disk"
        self.results.rename(disk)
        self.results.symlink_to(disk)
        self.publish()
        self.assertEqual(self.contents(self.web / "monitor-results"), self.contents(disk))
        self.assertIn(".nfa-current.json", self.contents(self.web / "monitor-results"))

    def test_files_of_another_account_are_copied(self):
        """A run as root leaves them. Linked, they could not be given to the account that publishes."""
        self.publish(user="nobody")
        served = self.web / "monitor-results"
        self.assertEqual(self.contents(served), self.contents(self.results))
        self.assertEqual(self.linked(served, self.results), set())

    def test_nobody_writes_a_history_in_place(self):
        """What makes a link as good as a copy."""
        for name in ("process_pfc_ecn_data.py", "ber_analyzer.py", "optical_analyzer.py", "analysis_sidecar.py"):
            source = (HERE / name).read_text(encoding="utf-8")
            for mode in re.findall(r"""(?<![.\w])open\([^)]*?,\s*["']([^"']+)["']""", source):
                self.assertNotRegex(mode, "[wa+x]", name)
            self.assertNotIn(".write_text(", source, name)
            self.assertIn("os.replace(", source, name)


if __name__ == "__main__":
    unittest.main()
