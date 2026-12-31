"""Run Analysis on the Transceivers page within the half hour after a scan: "started" was said, and the collector refused it in a log."""
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "html/trigger-transceiver.sh"


class RefusedScanTests(unittest.TestCase):
    def ask(self, last=None, **settings):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "auth-guard.sh").write_text("require_admin() { :; }\n")
            # The installed configuration and request folder of the machine that runs this test are left alone
            (root / SCRIPT.name).write_text(SCRIPT.read_text().replace("/usr/local/bin/nfa-config", "/nonexistent/nfa-config").replace("/var/lib/nfa/triggers", str(root / "triggers")))
            if last is not None:
                (root / ".collect-transceiver-fw-last-run").write_text(last)
            answer = subprocess.run(["bash", str(root / SCRIPT.name)], env={**os.environ, "REQUEST_METHOD": "POST", "NFA_DIR": tmp, **settings}, capture_output=True, text=True, timeout=30)
            return json.loads(answer.stdout.partition("\n\n")[2]), (root / "triggers/.transceiver_web_trigger").exists()

    def test_it_says_when_the_next_one_can_begin(self):
        now = int(time.time())
        answer, asked = self.ask(f"{now - 725}\n")
        self.assertEqual((answer["status"], asked), ("error", False))
        self.assertRegex(answer["message"], r"^the last scan began 12 min ago, the next one can begin in 1[78] min$")
        # Over, never, unreadable, a clock that was ahead, and no waiting time at all
        for last, settings in ((f"{now - 1801}\n", {}), (None, {}), ("x", {}), (f"{now + 5000}\n", {}), (f"{now - 5}\n", {"TRANSCEIVER_FW_MIN_INTERVAL": "0"}), (f"{now - 400}\n", {"TRANSCEIVER_FW_MIN_INTERVAL": "300"})):
            with self.subTest(last=last, settings=settings):
                self.assertEqual([self.ask(last, **settings)[0]["status"], self.ask(last, **settings)[1]], ["success", True])


if __name__ == "__main__":
    unittest.main()
