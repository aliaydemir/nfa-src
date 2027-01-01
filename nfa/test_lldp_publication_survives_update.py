#!/usr/bin/env python3
"""The LLDP report and the topology map are still there after a container update.

Seen on a container whose collection schedule is off: an update from inside
the container replaces the web root, and the start script put the monitoring
reports back but not what the LLDP check publishes there (lldp_results.ini,
problems-lldp_results.ini, topology/topology.js). The LLDP page and the
topology were empty until somebody ran a check. Earlier updates had hidden
it, because a collection nobody asked for started right after each of them.

The reports were kept in lldp-results all along; the map was only ever in
the web root, so the check now keeps a copy of it there too.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
ENTRYPOINT = (ROOT / "docker" / "docker-entrypoint.sh").read_text(encoding="utf-8")
CHECK_LLDP = (SCRIPT_DIR / "check-lldp.sh").read_text(encoding="utf-8")
INPLACE_UPDATE = (ROOT / "docker" / "inplace-update.py").read_text(encoding="utf-8")

RESTORE_STARTS = "_restore_lldp_publication() {\n"
RESTORE_ENDS = "unset _lldp_pair\n"
KEEP_STARTS = "# The map is served from the web root only"
KEEP_ENDS = "# Remove obsolete top-level raw inputs"

SERVED = {
    "lldp_results.ini": "lldp_results.ini",
    "problems-lldp_results.ini": "problems-lldp_results.ini",
    "topology.js": "topology/topology.js",
}


def between(text, start, end):
    first = text.index(start)
    return text[first:text.index(end, first)]


def mv_replaces_in_place():
    """mv -T, as the scripts use it: GNU coreutils."""
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "a").write_text("a", encoding="utf-8")
        return subprocess.run(
            ["mv", "-fT", "--", str(Path(tmp) / "a"), str(Path(tmp) / "b")], capture_output=True).returncode == 0


class Tree:
    """A kept-results folder, a web root and a chown that only writes down what it was asked."""

    def __init__(self, case):
        tmp = tempfile.TemporaryDirectory()
        case.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.kept = self.root / "nfa" / "lldp-results"
        self.web = self.root / "www"
        self.kept.mkdir(parents=True)
        (self.web / "topology").mkdir(parents=True)
        (self.root / "bin").mkdir()
        self.owners = self.root / "owners"
        chown = self.root / "bin" / "chown"
        chown.write_text(f'#!/bin/sh\necho "$1 $(basename "$2")" >> "{self.owners}"\n', encoding="utf-8")
        chown.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{self.root / 'bin'}:{os.environ['PATH']}")

    def keep(self, contents):
        for name, content in contents.items():
            (self.kept / name).write_text(content, encoding="utf-8")

    def keep_all(self):
        for name in SERVED:
            (self.kept / name).write_text(f"kept {name}\n", encoding="utf-8")
            os.utime(self.kept / name, (1_798_700_000, 1_798_700_000))

    def served(self, name):
        return self.web / SERVED[name]

    def leftovers(self):
        return sorted(str(path.relative_to(self.root)) for path in self.root.rglob(".nfa-*"))


@unittest.skipUnless(mv_replaces_in_place(), "the scripts replace files with GNU mv -T")
class RestoredAtStartTests(unittest.TestCase):
    def start(self, tree):
        block = between(ENTRYPOINT, RESTORE_STARTS, RESTORE_ENDS) + RESTORE_ENDS
        block = block.replace("/home/nfa/nfa/lldp-results", str(tree.kept)).replace("/var/www/html", str(tree.web))
        completed = subprocess.run(
            ["bash", "-c", "set -e\n" + block + "echo started\n"], env=tree.env,
            capture_output=True, text=True, timeout=30)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stderr, "")
        self.assertEqual(completed.stdout.splitlines()[-1], "started")
        return completed.stdout.splitlines()[:-1]

    def test_what_the_last_check_published_is_served_again(self):
        tree = Tree(self)
        tree.keep_all()
        said = self.start(tree)
        for name in SERVED:
            with self.subTest(name=name):
                served = tree.served(name)
                self.assertEqual(served.read_text(encoding="utf-8"), f"kept {name}\n")
                self.assertEqual(stat.S_IMODE(served.stat().st_mode), 0o664)
                # A report of last night had the time of the start of the container
                self.assertEqual(served.stat().st_mtime, 1_798_700_000)
                self.assertTrue((tree.kept / name).exists(), "the kept copy stays for the next update")
        self.assertEqual(said, [
            "✓ Restored the last LLDP publication into the web root: "
            "lldp_results.ini problems-lldp_results.ini topology.js"])
        self.assertEqual(len(tree.owners.read_text(encoding="utf-8").splitlines()), 3)
        self.assertEqual(
            {line.split()[0] for line in tree.owners.read_text(encoding="utf-8").splitlines()}, {"nfa:www-data"})
        self.assertEqual(tree.leftovers(), [])

    def test_a_file_that_is_being_served_is_never_replaced(self):
        tree = Tree(self)
        tree.keep_all()
        tree.served("lldp_results.ini").write_text("published after the kept copy\n", encoding="utf-8")
        said = self.start(tree)
        self.assertEqual(
            tree.served("lldp_results.ini").read_text(encoding="utf-8"), "published after the kept copy\n")
        self.assertEqual(said, [
            "✓ Restored the last LLDP publication into the web root: problems-lldp_results.ini topology.js"])

    def test_a_start_with_everything_in_place_says_nothing(self):
        tree = Tree(self)
        tree.keep_all()
        self.start(tree)
        self.assertEqual(self.start(tree), [])

    def test_a_deployment_that_never_ran_a_check_starts_as_before(self):
        tree = Tree(self)
        self.assertEqual(self.start(tree), [])
        tree.kept.rmdir()
        self.assertEqual(self.start(tree), [])
        self.assertEqual(sorted(path.name for path in tree.web.iterdir()), ["topology"])

    def test_a_map_kept_by_no_check_yet_leaves_the_reports_restored(self):
        # The first update after this release: the check that ran before it kept no map.
        tree = Tree(self)
        tree.keep({"lldp_results.ini": "report\n", "problems-lldp_results.ini": "problems\n"})
        said = self.start(tree)
        self.assertEqual(said, [
            "✓ Restored the last LLDP publication into the web root: lldp_results.ini problems-lldp_results.ini"])
        self.assertFalse(tree.served("topology.js").exists())

    def test_an_empty_or_linked_copy_is_not_served(self):
        tree = Tree(self)
        (tree.kept / "lldp_results.ini").write_text("", encoding="utf-8")
        elsewhere = tree.root / "elsewhere"
        elsewhere.write_text("not a result of the check\n", encoding="utf-8")
        (tree.kept / "topology.js").symlink_to(elsewhere)
        self.assertEqual(self.start(tree), [])
        self.assertFalse(tree.served("lldp_results.ini").exists())
        self.assertFalse(tree.served("topology.js").exists())

    def test_a_link_in_the_web_root_is_not_written_through(self):
        tree = Tree(self)
        tree.keep_all()
        target = tree.root / "target"
        tree.served("topology.js").symlink_to(target)
        self.start(tree)
        self.assertFalse(target.exists())
        self.assertTrue(tree.served("topology.js").is_symlink())


class RestoreContractTests(unittest.TestCase):
    def test_every_file_the_check_puts_in_the_web_root_is_restored(self):
        # The destinations of the check's own transaction that are in the web root.
        published = re.findall(
            r'os\.path\.join\(recorded_web_root, ((?:"[^"]+"(?:, )?)+)\)', CHECK_LLDP)
        served = sorted("/".join(re.findall(r'"([^"]+)"', group)) for group in published)
        self.assertEqual(served, sorted(SERVED.values()))
        block = between(ENTRYPOINT, RESTORE_STARTS, RESTORE_ENDS)
        for kept, path in SERVED.items():
            self.assertIn(f'"{kept}:/var/www/html/{path}"', block)

    def test_the_update_replaces_the_web_root_and_keeps_the_results_folder(self):
        keep = between(INPLACE_UPDATE, "KEEP = frozenset((", "))")
        self.assertIn("'home/nfa/nfa/lldp-results'", keep)
        self.assertNotIn("'var/www/html',", keep)
        self.assertIn("TREES = ('var/www/html', 'home/nfa/nfa')", INPLACE_UPDATE)

    def test_the_restore_is_in_the_part_of_the_start_script_an_update_brings(self):
        hook_ends = ENTRYPOINT.index("# ─── update hook ends ───")
        restore = ENTRYPOINT.index(RESTORE_STARTS)
        self.assertLess(hook_ends, restore)
        # The folder the map goes into exists by then.
        made = ENTRYPOINT.index("           /var/www/html/topology; do")
        self.assertLess(made, restore)


@unittest.skipUnless(mv_replaces_in_place(), "the scripts replace files with GNU mv -T")
class MapKeptByTheCheckTests(unittest.TestCase):
    def check_ends(self, tree):
        function = re.search(r"^publish_web_file\(\) \{\n.*?^\}\n", CHECK_LLDP, re.S | re.M).group(0)
        block = between(CHECK_LLDP, KEEP_STARTS, KEEP_ENDS)
        script = (
            f'declare -a NFA_PRIV=()\nNFA_USER=tester\nWEB_ROOT="{tree.web}"\nSCRIPT_DIR="{tree.kept.parent}"\n'
            + function + block + "echo finished\n"
        )
        completed = subprocess.run(
            ["bash", "-c", script], env=tree.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout, "finished\n")
        return completed.stderr

    def test_the_map_that_was_published_is_kept_beside_the_reports(self):
        tree = Tree(self)
        tree.served("topology.js").write_text("var topologyData = {1};", encoding="utf-8")
        self.assertEqual(self.check_ends(tree), "")
        kept = tree.kept / "topology.js"
        self.assertEqual(kept.read_text(encoding="utf-8"), "var topologyData = {1};")
        self.assertEqual(stat.S_IMODE(kept.stat().st_mode), 0o664)

        tree.served("topology.js").write_text("var topologyData = {2};", encoding="utf-8")
        self.assertEqual(self.check_ends(tree), "")
        self.assertEqual(kept.read_text(encoding="utf-8"), "var topologyData = {2};")
        self.assertEqual(tree.leftovers(), [])

    def test_no_map_no_copy(self):
        tree = Tree(self)
        self.assertEqual(self.check_ends(tree), "")
        self.assertEqual(list(tree.kept.iterdir()), [])

    def test_a_copy_that_cannot_be_written_is_a_warning_not_a_failed_check(self):
        tree = Tree(self)
        tree.served("topology.js").write_text("var topologyData = {};", encoding="utf-8")
        tree.kept.rmdir()
        said = self.check_ends(tree)
        self.assertIn("Warning: the kept copy of the topology map was not updated", said)

    def test_only_a_map_that_went_live_is_kept_and_under_the_restored_name(self):
        committed = CHECK_LLDP.index("if ! commit_lldp_outputs; then")
        kept = CHECK_LLDP.index(KEEP_STARTS)
        self.assertLess(committed, kept)
        block = between(CHECK_LLDP, KEEP_STARTS, KEEP_ENDS)
        self.assertIn('publish_web_file "$WEB_ROOT/topology/topology.js"', block)
        self.assertIn('"$SCRIPT_DIR/lldp-results/topology.js"', block)
        self.assertIn('"topology.js:/var/www/html/topology/topology.js"', ENTRYPOINT)


if __name__ == "__main__":
    unittest.main()
