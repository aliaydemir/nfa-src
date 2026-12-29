#!/usr/bin/env python3
"""A whole question to Ask-AI and a whole analysis, with a stand-in for the provider and for the checks.

Stop ended the pause for a busy provider, and with it the answer from what had been
collected until then. After a round with its three checks the model read that no more
live queries were available, although it had asked for one of four.
"""

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from test_ai_api_contract import PYTHON_TEXT, ROOT

PROGRAM = PYTHON_TEXT[:PYTHON_TEXT.index("# ======================== ROUTER ")]
CHECK = "Let me look.\n[PROMQL: up]"
ANSWER = "From what was collected: leaf-01 swp1 is up."


class Clock:
    """The time module, but only a pause takes time, and Stop can be pressed in it."""

    def __init__(self, stop):
        self.paused, self.stop_after, self.stop = 0, None, stop

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self):
        return 1000 + self.paused

    def sleep(self, seconds):
        self.paused += seconds
        if self.stop_after is not None and self.paused >= self.stop_after:
            self.stop()


def busy(code, pause=None):
    headers = Message()
    if pause:
        headers["Retry-After"] = pause
    return urllib.error.HTTPError("http://192.0.2.1/", code, "busy", headers, io.BytesIO(b'{"error": {"message": "Come back later"}}'))


class WholeConversationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "nfa" / "monitor-results").mkdir(parents=True)
        (self.root / "ai").mkdir()
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(("AI_", "NFA_", "POST_", "OLLAMA", "HTTP_"))}
        environment.update(WEB_ROOT=str(ROOT / "html"), NFA_DIR=str(self.root / "nfa"), NFA_USER="nobody", ACTION="chat",
                           AI_STATE_DIR=str(self.root / "ai"), AI_PROVIDER="openai", AI_MODEL="stand-in", AI_API_KEY="invented",
                           AI_API_URL="http://192.0.2.1/v1")
        patched = mock.patch.dict(os.environ, environment, clear=True)
        patched.start()
        self.addCleanup(patched.stop)
        self.ns = {"__name__": "ai_api"}
        exec(compile(PROGRAM.replace("/etc/nfa.conf", str(self.root / "nfa.conf")), "ai-api.sh", "exec"), self.ns)
        self.stop = (self.root / "cancel").touch
        self.clock = Clock(self.stop)
        self.ns.update(time=self.clock, _JOB_CONTEXT={"events": str(self.root / "events"), "cancel": str(self.root / "cancel")},
                       run_promql=lambda query, cookie, max_rows=60: (True, "  leaf-01 swp1 = 1"))
        self.asked = []

    def run_action(self, action, answers, question=None):
        """What the page gets; self.asked holds every request to the provider."""
        answers = list(answers)

        def provider(request, timeout=None):
            self.asked.append(request.data.decode())
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(json.dumps({"choices": [{"message": {"content": answer}, "finish_reason": "stop"}]}).encode())

        self.ns["POST_DATA"] = json.dumps({"message": question, "history": []})
        with mock.patch.object(urllib.request, "urlopen", provider), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                self.ns[action]()
        events = [json.loads(line) for line in (self.root / "events").read_text(encoding="utf-8").splitlines()]
        return [event for event in events if event["event"] == "result"][-1]["result"]

    def chat(self, *answers):
        return self.run_action("action_chat", answers, "Why is the fabric slow?")

    def test_stop_in_a_pause_asks_the_busy_provider_nothing_more(self):
        self.clock.stop_after = 2
        result = self.chat(CHECK, busy(429, "12"), ANSWER)
        self.assertTrue(result.get("cancelled"), result)
        self.assertIn("Stopped by operator", result["response"])
        self.assertEqual((len(self.asked), self.clock.paused), (2, 2))

    def test_stop_during_a_check_still_gives_the_answer_from_it(self):
        def check(query, cookie, max_rows=60):
            self.stop()
            return True, "  leaf-01 swp1 = 1"

        self.ns["run_promql"] = check
        for refusal, paused in ((busy(503), 0.5), (busy(429, "3"), 3)):
            with self.subTest(code=refusal.code):
                self.clock.paused, self.asked = 0, []
                (self.root / "cancel").unlink(missing_ok=True)
                result = self.chat(CHECK, refusal, ANSWER)
                self.assertEqual((result["response"], result.get("cancelled")), (ANSWER, True))
                self.assertEqual((len(self.asked), self.clock.paused), (3, paused))

    def test_stop_in_the_pause_of_an_analysis(self):
        self.clock.stop_after = 2
        result = self.run_action("action_analyze", [busy(429, "12"), "```json\n[]\n```\nEverything is well."])
        self.assertTrue(result.get("cancelled"), result)
        self.assertEqual((len(self.asked), self.clock.paused), (1, 2))

    def limits_told(self, *answers):
        ran = []
        self.ns["run_promql"] = lambda query, cookie, max_rows=60: (ran.append(query), (True, "  leaf-01 swp1 = 1"))[1]
        self.ns["run_dispatch"] = lambda *_args, **_kwargs: (["leaf-01"], {"leaf-01": (True, "ok")})
        self.asked = []
        self.chat(*answers, ANSWER)
        return ran, re.findall(r"\[TOOL LIMIT\][^\\\"]*", self.asked[-1])[-1:]

    def test_the_limit_of_one_round_is_not_the_limit_of_the_question(self):
        everywhere = "[RUNALL: %s nv show vrf default router bgp]"
        used = "[TOOL LIMIT] No more tool calls of this kind are available for this request."
        ran, told = self.limits_told(everywhere % "leaf", everywhere % "spine" + "\n[PROMQL: q1]\n[PROMQL: q2]\n[PROMQL: q3]")
        self.assertEqual(len(ran), 2)
        self.assertNotIn(used, told)
        ran, told = self.limits_told("[PROMQL: q1]\n[PROMQL: q2]\n[PROMQL: q3]", "[PROMQL: q4]\n[PROMQL: q5]")
        self.assertEqual((ran, told), (["q1", "q2", "q3", "q4"], [used]))


if __name__ == "__main__":
    unittest.main()
