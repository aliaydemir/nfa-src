"""The list of switches on the Telemetry page: also one that has stopped sending, and one of a release without if_out_octets."""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SOURCE = (Path(__file__).resolve().parent.parent / "html/fabric-api.sh").read_text()


class SilentSwitchTests(unittest.TestCase):
    def ask(self, active, known):
        asked = []

        class Prometheus(BaseHTTPRequestHandler):
            def do_GET(self):
                url = urlparse(self.path)
                asked.append((url.path, parse_qs(url.query)))
                body = json.dumps({"status": "success", "data": known if "label" in url.path else {"result": [{"metric": {"net_host_name": name}, "value": [1, "4"]} for name in active]}}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_words):
                pass

        server = HTTPServer(("127.0.0.1", 0), Prometheus)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        program = re.search(r"python3 << 'PYTHON_ACTIVE_DEVICES'\n(.*?)\nPYTHON_ACTIVE_DEVICES", SOURCE, re.S)[1]
        with tempfile.TemporaryDirectory() as home:
            conf = Path(home, "nfa.conf")
            conf.write_text(f"PROMETHEUS_URL=http://127.0.0.1:{server.server_port}  # of this test\n")
            answer = subprocess.run([sys.executable, "-c", program.replace("'/etc/nfa.conf'", repr(str(conf)))], capture_output=True, text=True, timeout=30, env={**os.environ, "HOME": home})
        return json.loads(answer.stdout), asked

    def test_one_that_has_gone_silent_can_still_be_opened(self):
        answer, asked = self.ask(["leaf-02", "leaf-01"], ["leaf-01", "leaf-02", "leaf-03"])
        self.assertEqual(answer, {"success": True, "devices": ["leaf-01", "leaf-02"], "silent": ["leaf-03"]})
        self.assertEqual([path for path, _query in asked], ["/api/v1/query", "/api/v1/label/net_host_name/values"])
        # Cumulus 5.10 to 5.12 have no if_out_octets: such a switch was "Disabled" for ever
        self.assertIn("oper_state", asked[0][1]["query"][0])

    def test_all_are_silent(self):
        self.assertEqual(self.ask([], ["leaf-01"])[0], {"success": True, "devices": [], "silent": ["leaf-01"]})


if __name__ == "__main__":
    unittest.main()
