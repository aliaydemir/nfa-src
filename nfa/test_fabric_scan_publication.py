#!/usr/bin/env python3
"""How fabric-scan.sh and monitor.sh activate a complete tree.

Both swap the candidate with the active directory in one rename where the
filesystem can do that, and use two guarded renames where it cannot. In a
container without a volume on monitor-results the active directory comes from
an image layer: overlayfs then refuses the rename with EXDEV. That has to
select the guarded renames, like a kernel without the exchange does; any other
error still stops the publication and leaves the active tree as it was.
"""

import errno
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
FABRIC_SCAN = (SCRIPT_DIR / "fabric-scan.sh").read_text(encoding="utf-8")
MONITOR = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")

# Stands in for python3: the program on stdin runs unchanged, but the rename
# it asks libc for fails with the errno of FAKE_EXCHANGE_ERRNO.
PYTHON_STUB = r"""#!/bin/sh
exec "$REAL_PYTHON" -c '
import ctypes, os, sys
code = int(os.environ["FAKE_EXCHANGE_ERRNO"])
class Rename:
    def __call__(self, *args):
        return -1
class Libc:
    renameat2 = Rename()
    renamex_np = Rename()
ctypes.CDLL = lambda *args, **kwargs: Libc()
ctypes.get_errno = lambda: code
sys.argv = sys.argv[1:]
exec(compile(sys.stdin.read(), "<stdin>", "exec"))
' "$@"
"""


def shell_functions(script, first, following):
    start = script.index("\n%s() {\n" % first) + 1
    return script[start:script.index("\n%s() {\n" % following, start)]


PUBLISH = shell_functions(FABRIC_SCAN, "prepare_publish_tree", "prepare_last_known_snapshot")
EXCHANGE = shell_functions(MONITOR, "atomic_exchange_paths", "activate_monitor_results_stage")


class PublicationCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="nfa-fabric-publish."))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.stub = self.root / "stub"
        self.stub.mkdir()
        (self.stub / "python3").write_text(PYTHON_STUB, encoding="utf-8")
        (self.stub / "python3").chmod(0o755)

    def environment(self, failing_with=None, **values):
        env = dict(os.environ, **values)
        if failing_with is not None:
            env.update(PATH="%s%s%s" % (self.stub, os.pathsep, env["PATH"]),
                       REAL_PYTHON=sys.executable, FAKE_EXCHANGE_ERRNO=str(failing_with))
        return env

    def bash(self, program, env):
        return subprocess.run(["bash", "-c", program], env=env, capture_output=True,
                              text=True, timeout=60)


class FabricCachePublicationTests(PublicationCase):
    def setUp(self):
        super().setUp()
        self.parent = self.root / "monitor-results"
        self.active = self.parent / "fabric-tables"
        self.active.mkdir(parents=True)
        for name, value in (("summary.json", {"scan": "old"}), ("leaf1.json", {"arp": ["old"]}),
                            ("retired.json", {"arp": ["gone"]})):
            (self.active / name).write_text(json.dumps(value), encoding="utf-8")
        (self.active / "notes.txt").write_text("kept\n", encoding="utf-8")
        self.staging = self.root / "staging"
        (self.staging / "data").mkdir(parents=True)
        (self.staging / "data" / "leaf1.json").write_text(json.dumps({"arp": ["new"]}),
                                                         encoding="utf-8")
        (self.staging / "summary.json").write_text(json.dumps({"scan": "new"}), encoding="utf-8")

    def publish(self, failing_with=None):
        return self.bash(PUBLISH + "\nprepare_publish_tree && publish_complete_tree\n",
                         self.environment(failing_with, OUTPUT_DIR=str(self.active),
                                          STAGING_DIR=str(self.staging)))

    def tree(self):
        return {path.name: path.read_text(encoding="utf-8") for path in sorted(self.active.iterdir())}

    def assert_published(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.tree(), {"leaf1.json": '{"arp": ["new"]}', "notes.txt": "kept\n",
                                       "summary.json": '{"scan": "new"}'})
        # Neither the candidate nor the previous tree is left beside the cache.
        self.assertEqual([path.name for path in self.parent.iterdir()], ["fabric-tables"])

    def test_trees_are_exchanged_where_the_filesystem_can(self):
        self.assert_published(self.publish())

    def test_a_cross_device_refusal_selects_the_guarded_renames(self):
        result = self.publish(failing_with=errno.EXDEV)
        self.assert_published(result)
        self.assertNotIn("Traceback", result.stderr)

    def test_a_kernel_without_the_exchange_still_selects_them(self):
        for code in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP):
            with self.subTest(errno=code):
                self.setUp()
                self.assert_published(self.publish(failing_with=code))

    def test_any_other_error_stops_and_keeps_the_active_tree(self):
        before = self.tree()
        result = self.publish(failing_with=errno.EACCES)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Permission denied", result.stderr)
        self.assertEqual(self.tree(), before)


class MonitorTreeExchangeTests(PublicationCase):
    def exchange(self, failing_with):
        first, second = self.root / "stage", self.root / "active"
        first.mkdir(exist_ok=True)
        second.mkdir(exist_ok=True)
        return self.bash(EXCHANGE + '\nNFA_PRIV=()\natomic_exchange_paths "$1" "$2"\n'
                         .replace("$1", str(first)).replace("$2", str(second)),
                         self.environment(failing_with))

    def test_a_cross_device_refusal_asks_for_the_compatibility_path(self):
        # Status 2 is what activate_monitor_results_stage answers with mv -T.
        self.assertIn('if [[ "$exchange_status" -ne 2 ]]; then', MONITOR)
        # monitor.sh runs on Linux and names its errors by their Linux numbers:
        # EXDEV, EINVAL, ENOSYS, EOPNOTSUPP.
        for code in (18, 22, 38, 95):
            with self.subTest(errno=code):
                self.assertEqual(self.exchange(code).returncode, 2)

    def test_any_other_error_is_reported_as_a_failure(self):
        result = self.exchange(13)  # EACCES
        self.assertEqual(result.returncode, 1)
        self.assertIn("Permission denied", result.stderr)


if __name__ == "__main__":
    unittest.main()
