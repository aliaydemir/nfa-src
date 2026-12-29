#!/usr/bin/env python3
"""Ask-AI reads live telemetry with [PROMQL: ...] and [PROMQLRANGE: ... | range | step].

Tried with a real Prometheus for the first time: a query with "leaf-01|leaf-02" in it
was cut at the "|", what Prometheus said about a mistake arrived as "Connection error:
HTTP Error 400", eight lanes of one port had one name, and a long answer ended after
60 series without a word.
"""

import http.server
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from test_ai_api_contract import load_symbols

FABRIC_API = (SCRIPT_DIR.parent / "html" / "fabric-api.sh").read_text(encoding="utf-8")
CONSTANT = {"exported_job": "cumulus-telemetry", "job": "otel-collector", "instance": "otel-collector:8889",
            "source": "otel-collector", "service_name": "cumulus-telemetry", "deployment_environment": "production",
            "otel_scope_name": "nv", "otel_scope_version": ""}


def series(value, host="leaf-01", port="swp1", **labels):
    return {"metric": {**CONSTANT, "net_host_name": host, "interface": port, **labels},
            "value": [1000, str(value)], "values": [[1000, "1"], [1060, str(value)]]}


class AnswerTests(unittest.TestCase):
    def answer(self, result, function="run_promql", *arguments, kind="vector"):
        ns = load_symbols("run_promql", "run_promql_range", "_series_names")
        ns.update({"os": os, "WEB_ROOT": "/nowhere"})
        reply = SimpleNamespace(stdout="Content-Type: application/json\n\n" + json.dumps(
            {"success": True, "data": {"resultType": kind, "result": result}}))
        with mock.patch.object(subprocess, "run", return_value=reply):
            ok, text = ns[function]("query", *arguments, "")
        self.assertTrue(ok, text)
        return text.splitlines()

    def test_a_series_has_the_name_of_its_switch_and_port(self):
        self.assertEqual(self.answer([series(5), series(7, "leaf-02", "swp3s0")]), ["  leaf-01 swp1 = 5", "  leaf-02 swp3s0 = 7"])

    def test_what_tells_two_series_apart_is_named(self):
        self.assertEqual(self.answer([series(5, lane="0", state="corrected"), series(7, lane="1", state="corrected")]),
                         ['  leaf-01 swp1 {lane="0", state="corrected"} = 5', '  leaf-01 swp1 {lane="1", state="corrected"} = 7'])
        self.assertEqual(self.answer([series(5, __name__="in_errors"), series(7, __name__="out_errors")]),
                         ['  leaf-01 swp1 {__name__="in_errors"} = 5', '  leaf-01 swp1 {__name__="out_errors"} = 7'])
        self.assertEqual(self.answer([series(5, __name__="in_errors")]), ["  leaf-01 swp1 = 5"])
        self.assertEqual(self.answer([series(5, tc="3")], "run_promql_range", "1h", "60s"),
                         ['  leaf-01 swp1 {tc="3"}: first=1 min=1 max=5 last=5 ^'])

    def test_one_value_without_a_series(self):  # scalar(...): "'int' object has no attribute 'get'"
        self.assertEqual(self.answer([1798531200, "55"], kind="scalar"), ["  = 55"])

    def test_a_long_answer_says_what_is_left_out(self):
        many = [series(1, port=f"swp{number}") for number in range(1, 71)]
        self.assertEqual(self.answer(many)[-1], "  (10 more of 70 series are not shown: use topk() or a label filter)")
        self.assertEqual(self.answer(many, "run_promql_range", "1h", "60s")[-1],
                         "  (40 more of 70 series are not shown: use topk() or a label filter)")
        self.assertEqual(len(self.answer(many[:60])), 60)


class RangeQueryTests(unittest.TestCase):
    def test_the_query_may_hold_the_sign_between_the_parts(self):
        parts = load_symbols("_promql_range_parts")["_promql_range_parts"]
        query = 'rate(cumulus_nvswitch_interface_if_out_octets{net_host_name=~"leaf-01|leaf-02"}[5m])'
        for spec, expected in ((f"{query} | 1h | 30s", (query, "1h", "30s")), (f"{query} | 1h", (query, "1h", "60s")),
                               (query, (query, "15m", "60s")), ("up", ("up", "15m", "60s")), ("up|24h|5m", ("up", "24h", "5m"))):
            with self.subTest(spec=spec):
                self.assertEqual(parts(spec), expected)


class PrometheusErrorTests(unittest.TestCase):
    """fabric-api.sh asks Prometheus for the page, the map and Ask-AI."""

    def ask(self, script, url):
        code = re.search(rf"<< '{script}'\n(.*?)\n{script}\n", FABRIC_API, re.S).group(1)
        with tempfile.NamedTemporaryFile("w", suffix=".conf") as conf:
            conf.write(f"PROMETHEUS_URL={url}\n")
            conf.flush()
            result = subprocess.run([sys.executable, "-c", code.replace("/etc/nfa.conf", conf.name)], capture_output=True,
                                    text=True, timeout=30, env={**os.environ, "POST_DATA": json.dumps({"query": "rate("}), "no_proxy": "*"})
        return json.loads(result.stdout)

    def test_the_reason_reaches_the_one_who_asked(self):
        answers = {"status": 400, "body": ""}

        class Prometheus(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = answers["body"].encode()
                self.send_response(answers["status"])
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Prometheus)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
        reason = 'invalid parameter "query": 1:6: parse error: unclosed left parenthesis'
        for script in ("PYTHON_PROM", "PYTHON_PROM_RANGE"):
            with self.subTest(script=script):
                answers.update(status=400, body=json.dumps({"status": "error", "errorType": "bad_data", "error": reason}))
                self.assertEqual(self.ask(script, url), {"success": False, "error": reason})
                answers.update(status=502, body="<html>Bad Gateway</html>")
                self.assertEqual(self.ask(script, url), {"success": False, "error": "Prometheus answered HTTP 502"})
        server.shutdown()
        server.server_close()
        for script in ("PYTHON_PROM", "PYTHON_PROM_RANGE"):
            with self.subTest(script=script, server="gone"):
                self.assertIn("Connection error", self.ask(script, url)["error"])


if __name__ == "__main__":
    unittest.main()
