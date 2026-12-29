#!/usr/bin/env python3
"""A provider that is asked too often answers 429 and says when to come back.

Ask-AI came back after half a second, was refused again and gave up. The hourly
analysis sends two large prompts in a row: with an account that counts tokens a
minute the second one was refused every time.
"""

import io
import json
import sys
import time
import unittest
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from test_ai_api_contract import load_symbols


class RetryAfterTests(unittest.TestCase):
    def ask(self, retry_after, fallback="", seconds=300, refusals=1, stop_at=None, **options):
        """(answer or None, seconds waited, models asked) of one request to a provider that refuses at first."""
        clock, pauses, asked = [1000.0], [], []

        def sleep(length):
            pauses.append(length)
            clock[0] += length

        def request(_messages, model, _timeout, _max_output_tokens):
            asked.append(model)
            if model == "primary" and asked.count("primary") <= refusals:
                headers = Message()
                if retry_after is not None:
                    headers["Retry-After"] = retry_after
                raise urllib.error.HTTPError("http://192.0.2.1/", 429, "Too Many Requests", headers, None)
            return "answer of " + model

        ns = load_symbols("DEFAULT_LLM_MAX_OUTPUT_TOKENS", "call_llm_sync", "_provider_error_is_transient")
        ns.update({
            "AI_MODEL": "primary", "AI_FALLBACK_MODEL": fallback, "AI_PROVIDER": "openai",
            "LLM_REQUEST_TIMEOUT": 75, "socket": __import__("socket"), "redact_secrets": str,
            "redact_messages_before_context_ops": lambda messages, provider=None: messages,
            "_fit_messages_for_model": lambda messages, *_: (messages, None),
            "_ProviderContextWindowError": type("ContextError", (RuntimeError,), {}),
            "_provider_request_once": request,
            "_job_cancelled": lambda: stop_at is not None and clock[0] >= 1000 + stop_at,
            "time": SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep, time=time.time),
        })
        result = ns["call_llm_sync"]([{"role": "user", "content": "question"}], deadline=clock[0] + seconds, **options)
        self.error = result["error"]
        return (result["text"] if result["ok"] else None), sum(pauses), asked

    def test_the_pause_is_the_one_the_provider_asks_for(self):
        self.assertEqual(self.ask("7"), ("answer of primary", 7, ["primary"] * 2))
        self.assertEqual(self.ask("60"), ("answer of primary", 60, ["primary"] * 2))
        for unsaid in (None, "", "Wed, 21 Oct 2026 07:28:00 GMT", "-3"):
            with self.subTest(unsaid=unsaid):
                self.assertEqual(self.ask(unsaid), ("answer of primary", 0.5, ["primary"] * 2))

    def test_a_pause_that_cannot_help_is_not_made(self):
        # An hour (a daily quota), or more than is left for the answer: the refusal is said at once.
        for retry_after, seconds in (("3600", 300), ("61", 300), ("30", 30), ("30", 10)):
            with self.subTest(retry_after=retry_after, seconds=seconds):
                self.assertEqual(self.ask(retry_after, seconds=seconds), (None, 0, ["primary"]))
                self.assertIn("429", self.error)

    def test_stop_ends_the_pause(self):
        self.assertEqual(self.ask("60", stop_at=5), (None, 5, ["primary"]))
        self.assertEqual(self.error, "Stopped by operator")
        self.assertEqual(self.ask("3", fallback="second", stop_at=1), (None, 1, ["primary"]))
        # The closing answer is asked for after Stop: from what had been collected.
        self.assertEqual(self.ask("20", stop_at=0, stoppable=False), ("answer of primary", 20, ["primary"] * 2))

    def test_a_second_model_is_asked_at_once(self):
        self.assertEqual(self.ask("30", fallback="second"), ("answer of second", 0, ["primary", "second"]))
        self.assertEqual(self.ask("2", fallback="second"), ("answer of primary", 2, ["primary"] * 2))

    def test_one_repetition_only(self):
        self.assertEqual(self.ask("1", refusals=5), (None, 1, ["primary"] * 2))


class GeminiPauseTests(unittest.TestCase):
    """Google names the pause in the answer, the other providers in a header."""

    def refusal(self, body, headers=()):
        ns = load_symbols("_provider_request_once", "DEFAULT_LLM_MAX_OUTPUT_TOKENS", "_build_gemini_payload", "_provider_error_detail",
                          "_is_context_window_error", "_output_cap")
        ns.update({"AI_PROVIDER": "gemini", "AI_API_KEY": "key", "AI_MODEL": "stand-in", "redact_secrets": str,
                   "prepare_outbound_messages": lambda messages, provider=None: messages})
        message = Message()
        for name, value in headers:
            message[name] = value

        def refuse(request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", message, io.BytesIO(json.dumps(body).encode()))

        with mock.patch.object(urllib.request, "urlopen", side_effect=refuse):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                ns["_provider_request_once"]([{"role": "user", "content": "question"}], "stand-in", 30, 100)
        return caught.exception.headers.get("Retry-After")

    def test_the_pause_is_read_from_the_answer(self):
        quota = {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": []}
        for delay, expected in (("34s", "35"), ("34.074824224s", "35"), ("0.2s", "1")):
            with self.subTest(delay=delay):
                info = {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}
                body = {"error": {"code": 429, "message": "You exceeded your current quota", "details": [quota, info]}}
                self.assertEqual(self.refusal(body), expected)
                self.assertEqual(self.refusal(body, [("Retry-After", "7")]), "7")
        self.assertIsNone(self.refusal({"error": {"code": 429, "message": "You exceeded your current quota", "details": [quota]}}))


class ProviderAddressTests(unittest.TestCase):
    def test_the_whole_address_is_as_good_as_its_first_part(self):
        url = load_symbols("_openai_compatible_url")["_openai_compatible_url"]
        for given in ("http://192.0.2.5:8000/v1", "http://192.0.2.5:8000/v1/", "http://192.0.2.5:8000/v1/chat/completions",
                      "http://192.0.2.5:8000/v1/chat/completions/", "http://192.0.2.5:8000/v1/responses"):
            with self.subTest(given=given):
                self.assertEqual(url("custom", given, "chat/completions"), "http://192.0.2.5:8000/v1/chat/completions")
        self.assertEqual(url("nvidia", "https://inference-api.nvidia.com", "responses"), "https://inference-api.nvidia.com/v1/responses")


class SuppressCommandTests(unittest.TestCase):
    def test_the_category_may_wear_the_brackets_of_the_usage_line(self):
        ns = load_symbols("_parse_suppress_command", "FINDING_CATEGORIES",
                          "SUPPRESSION_DEFAULT_TTL_SECONDS", "SUPPRESSION_MAX_TTL_SECONDS")
        parse = ns["_parse_suppress_command"]
        for written in ("BGP", "bgp", "[BGP]", "[bgp]"):
            with self.subTest(written=written):
                fields, error = parse("leaf-01 %s swp1 flapped ttl=2d because planned work" % written)
                self.assertEqual((error, fields["scope"], fields["category"], fields["description_match"], fields["reason"]),
                                 ("", "leaf-01", "BGP", "swp1 flapped", "planned work"))
        for written in ("leaf-01 [BGP]", "* [bgp] ttl=2d because planned work"):  # nearly every finding holds a b, a g or a p
            with self.subTest(written=written):
                fields, error = parse(written)
                self.assertIsNone(fields)
                self.assertIn("a non-empty description regex is required", error)
        self.assertEqual(parse("leaf-01 BGP")[0]["description_match"], "BGP")
        fields, _error = parse("* [0-9]+ sessions down")  # a pattern stays one
        self.assertEqual((fields["category"], fields["description_match"]), ("*", "[0-9]+ sessions down"))

    def test_a_category_that_does_not_exist_is_no_pattern(self):
        ns = load_symbols("_parse_suppress_command", "FINDING_CATEGORIES",
                          "SUPPRESSION_DEFAULT_TTL_SECONDS", "SUPPRESSION_MAX_TTL_SECONDS")
        # As a pattern "[LOG]" is one letter: it hid nearly every finding of the switch.
        for word in ("[LOG]", "[OPTICS]", "[BGP,EVPN]", "[link state]"):
            for rest in ("", " swp1 flapped"):
                with self.subTest(word=word, rest=rest):
                    fields, error = ns["_parse_suppress_command"]("leaf-01 " + word + rest)
                    self.assertIsNone(fields)
                    self.assertIn("unknown category " + word + "; the categories are BGP, ", error)
        for pattern in ("[a-z]+ is down", "[Ss]wp1 flapped", "swp[12] flapped"):
            with self.subTest(pattern=pattern):
                self.assertEqual(ns["_parse_suppress_command"]("leaf-01 " + pattern)[0]["description_match"], pattern)


if __name__ == "__main__":
    unittest.main()
