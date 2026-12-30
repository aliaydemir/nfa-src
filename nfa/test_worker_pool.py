#!/usr/bin/env python3
"""An analysis ends also where the server refuses some of its processes."""
from pathlib import Path
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import predictive_analyzer  # noqa: E402
import process_optical_data  # noqa: E402
import process_pfc_ecn_data  # noqa: E402
import validate_analysis_json  # noqa: E402
import worker_pool  # noqa: E402

PROGRAM = """
import multiprocessing, threading, sys
sys.path.insert(0, sys.argv[1])
from worker_pool import ProcessPoolExecutor
multiprocessing.set_start_method("fork")
Process, started = multiprocessing.get_context("fork").Process, []
start, start_thread = Process.start, threading.Thread.start
def limited(self):
    if sys.argv[2] == "processes" and len(started) == 2:
        raise BlockingIOError(11, "Resource temporarily unavailable")
    started.append(1)
    start(self)
def refused(self):
    raise RuntimeError("can't start new thread")
Process.start = limited
if sys.argv[2] == "threads":
    threading.Thread.start = refused
try:
    with ProcessPoolExecutor(max_workers=4) as pool:
        print(pool.submit(abs, -7).result())
except (OSError, RuntimeError):
    print("one does it all after", len(started))
"""


class RefusedProcesses(unittest.TestCase):
    def test_the_program_ends(self):
        for limit, said in (("processes", "one does it all after 2"), ("threads", "one does it all after 4"), ("none", "7")):
            with self.subTest(limit=limit):
                done = subprocess.run([sys.executable, "-c", PROGRAM, str(HERE), limit], capture_output=True, text=True, timeout=60)
                self.assertEqual((done.stdout.strip(), done.returncode), (said, 0), done.stderr)

    def test_every_analysis_with_processes_uses_it(self):
        for module in (predictive_analyzer, process_optical_data, process_pfc_ecn_data, validate_analysis_json):
            self.assertIs(module.ProcessPoolExecutor, worker_pool.ProcessPoolExecutor, module.__name__)
        for path in HERE.glob("*.py"):
            if path.name != "worker_pool.py" and not path.name.startswith("test_"):
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"futures import .*ProcessPoolExecutor", path.name)


if __name__ == "__main__":
    unittest.main()
