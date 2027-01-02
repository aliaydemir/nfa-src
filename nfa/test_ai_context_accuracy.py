#!/usr/bin/env python3
"""What Ask-AI sends to the model and how it gets an answer back.

Each case was seen on a live fabric: sessions that flapped all day reached
the model as "0 not established", every switch was labelled a recent reboot,
BGP communities were masked as if they were SNMP community strings, the log
samples were the first five device names, the command reference named NVUE
commands that do not exist, and the hourly analysis never finished because a
model that reasons at its highest effort ran out of output budget and time.
"""

import json
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from test_ai_api_contract import PYTHON_TEXT, load_symbols

OPUS = "aws/anthropic/bedrock-claude-opus-5-5"
ASTRA = "openai/openai/gpt-6.2-astra"
TRUNCATED = "nvidia response reached the configured output-token limit"


def redaction():
    """redact_secrets as the CGI defines it, with the patterns it needs."""
    start = PYTHON_TEXT.index("_SECRET_VALUE_PATTERN = ")
    namespace = {"re": re}
    exec(PYTHON_TEXT[start:PYTHON_TEXT.index("def provider_is_cloud(provider):")], namespace)
    return namespace["redact_secrets"]


class MaskingTests(unittest.TestCase):
    def setUp(self):
        self.redact = redaction()

    def test_bgp_communities_are_routing_data(self):
        for line in (
            "Extended Community: RT:73:40009 ET:8 Rmac:44:38:39:22:01:7a",
            "      Community: 65000:100 65000:200",
            "  Large Community: 65000:1:1",
            "set community 65000:100 additive",
            "neighbor swp1 send-community extended",
            "match community CL1",
        ):
            with self.subTest(line=line):
                self.assertEqual(self.redact(line), line)

    def test_snmp_communities_and_tokens_stay_masked(self):
        for line in (
            "snmp-server community s3cret ro",
            "snmp community 65000:100",
            "community s3cret",
            "rocommunity s3cret default",
            "nv set system snmp-server readonly-community s3cret access any",
            "api token s3cret",
            "auth-token s3cret",
        ):
            with self.subTest(line=line):
                self.assertNotIn("s3cret", self.redact(line).replace("65000:100", "s3cret") if "65000" in line
                                 else self.redact(line))
                self.assertIn("***REDACTED***", self.redact(line))

    def test_the_wording_for_a_truncated_answer_is_not_a_secret(self):
        self.assertEqual(self.redact(TRUNCATED), TRUNCATED)


class RequestBudgetTests(unittest.TestCase):
    def body(self, provider, model, budget, base_url="https://inference-api.nvidia.com"):
        ns = load_symbols("_output_cap", "_openai_compatible_request", "_openai_compatible_url")
        _url, data = ns["_openai_compatible_request"](
            provider, model, [{"role": "user", "content": "hi"}], base_url, budget)
        return json.loads(data)

    def test_a_model_asked_to_reason_gets_room_to_reason(self):
        self.assertEqual(self.body("nvidia", OPUS, 1200)["max_tokens"], 1200 + 16000)
        self.assertEqual(self.body("nvidia", ASTRA, 4096)["max_tokens"], 4096 + 16000)
        self.assertEqual(self.body("nvidia", "openai/openai/gpt-6.2-sol", 4096)["max_output_tokens"], 4096 + 16000)

    def test_other_models_keep_the_budget_they_were_given(self):
        self.assertEqual(self.body("nvidia", "some/other-model", 1200)["max_tokens"], 1200)
        self.assertEqual(self.body("custom", OPUS, 1200)["max_tokens"], 1200)

    def test_the_models_of_openai_reason_without_being_asked(self):
        def limit(model, base_url="https://api.openai.com/v1"):
            body = self.body("openai", model, 1200, base_url)
            return body.get("max_completion_tokens", body.get("max_tokens"))
        for model in ("gpt-6.2-sol", "gpt-5.6-sol", "o3"):
            self.assertEqual(limit(model), 1200 + 16000, model)
        # These write 16,384 tokens at most and refuse a higher limit.
        for model in ("gpt-4o", "gpt-4.1-mini", "chatgpt-4o-latest"):
            self.assertEqual(limit(model), 1200, model)
        # Another server behind this provider: its models are not known here.
        self.assertEqual(limit("gpt-6.2-sol", "http://192.0.2.9:8000/v1"), 1200)


class CallLoopTests(unittest.TestCase):
    def call(self, request, deadline_seconds=30):
        ns = load_symbols("DEFAULT_LLM_MAX_OUTPUT_TOKENS", "call_llm_sync")
        ns.update({
            "AI_MODEL": OPUS, "AI_FALLBACK_MODEL": "", "AI_PROVIDER": "nvidia",
            "LLM_REQUEST_TIMEOUT": 75,
            "_fit_messages_for_model": lambda messages, model, tokens, **kw: (messages, {"changed": False}),
            "redact_messages_before_context_ops": lambda messages, provider=None: messages,
            "_provider_request_once": request,
            "_ProviderContextWindowError": type("ContextError", (RuntimeError,), {}),
            "_context_override_for_model": lambda _model: None,
            "_hard_bound_pinned_untrusted": lambda *args: args[0],
            "_apply_context_fit_state": lambda *args: None,
            "_provider_error_is_transient": lambda _error: False,
            "redact_secrets": redaction(),
        })
        return ns["call_llm_sync"](
            [{"role": "user", "content": "question"}],
            deadline=time.monotonic() + deadline_seconds, max_output_tokens=1200)

    def test_a_truncated_answer_is_retried_once_with_twice_the_budget(self):
        budgets = []

        def request(messages, model, timeout, max_output_tokens):
            budgets.append(max_output_tokens)
            if len(budgets) == 1:
                raise RuntimeError(TRUNCATED)
            return "the answer"

        result = self.call(request)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["text"], "the answer")
        self.assertEqual(budgets, [1200, 2400])

    def test_truncated_twice_is_reported_in_plain_words(self):
        result = self.call(lambda *args: (_ for _ in ()).throw(RuntimeError(TRUNCATED)))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], f"{OPUS}: {TRUNCATED}")       # tried twice, said once

    def test_one_request_may_use_the_whole_deadline(self):
        timeouts = []

        def request(messages, model, timeout, max_output_tokens):
            timeouts.append(timeout)
            return "ok"

        self.call(request, deadline_seconds=400)
        self.assertGreater(timeouts[0], 300)


class DeviceListTests(unittest.TestCase):
    def listing(self, uptime):
        ns = load_symbols("build_device_list")
        ns["os"] = __import__("os")
        devices = {"192.0.2.1": {"hostname": "leaf1", "role": "leaf", "ip": "192.0.2.1"}}
        health = {"leaf1": {"status": "ok", "uptime": uptime, "release": "5.18.0"}}
        return str(ns["build_device_list"](devices, health))

    def test_weeks_of_uptime_are_not_a_recent_reboot(self):
        for uptime in ("up-10-weeks-9-hours-45-min", "up-3-days-2-min", "up-5-hours-1-min"):
            with self.subTest(uptime=uptime):
                self.assertNotIn("RECENT_REBOOT", self.listing(uptime))

    def test_minutes_of_uptime_are(self):
        for uptime in ("up-12-min", "0:12:33"):
            with self.subTest(uptime=uptime):
                self.assertIn("RECENT_REBOOT", self.listing(uptime))


class FabricSummaryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.results = self.root / "nfa" / "monitor-results"
        (self.results / "summary").mkdir(parents=True)
        (self.root / "www").mkdir()
        (self.root / "nfa" / "devices.yaml").write_text(
            "defaults:\n  username: cumulus\ndevices:\n  192.0.2.1: alpha @leaf\n  192.0.2.2: zulu @leaf\n")

    def write(self, name, value):
        path = self.results / name
        path.write_text(json.dumps(value), encoding="utf-8")

    def summary(self):
        ns = load_symbols(
            "_load_ber_current_stats", "build_fabric_summary", "_cable_problem_lines", "_open_problem_lines", "_bgp_storms", "_bgp_storm_lines", "_fabric_check_line", "_analysis_file", "_names", "_mr_path", "_load_json_cached", "_load_json_file",
            "_current_bgp_stats", "_bgp_neighbor_rows", "_bgp_state_established", "_bgp_never_up", "_bgp_down_for", "_uptime_seconds", "_why_down", "_age_text",
            "_nonnegative_int", "_JSON_MEMO", "_log_sample_lines", "_ports_in_log_lines", "_log_message_key",
            "LOG_SAMPLE_MAX_LINES", "LOG_SAMPLE_NAMED_DEVICES", "LOG_SAMPLE_LINES_PER_DEVICE",
            "LOG_SAMPLE_LISTED_NAMES", "LOG_SAMPLE_KEY_CHARS", "_LOG_SAMPLE_LEVEL_RE",
            "_LOG_SAMPLE_CLOCK_RE", "_LOG_SAMPLE_VOLATILE_RE")
        ns.update({
            "os": __import__("os"), "NFA_DIR": str(self.root / "nfa"), "WEB_ROOT": str(self.root / "www"),
            "build_collection_metadata": lambda devices, health: {},
            "format_collection_metadata": lambda metadata: "",
        })
        text, devices, _health, _metadata = ns["build_fabric_summary"]()
        self.assertEqual([device["hostname"] for device in devices.values()], ["alpha", "zulu"])
        return text

    @staticmethod
    def neighbor(name, **extra):
        return dict({"neighbor_name": name, "state": "Established"}, **extra)

    def test_sessions_that_flapped_are_named_worst_first(self):
        self.write("bgp_history.json", {"current_bgp_stats": {
            "alpha": {"total_neighbors": 2, "neighbors": [
                self.neighbor("swp1", flaps_1h=1, flaps_24h=4), self.neighbor("swp2")]},
            "zulu": {"total_neighbors": 2, "neighbors": [
                self.neighbor("swp7", flaps_1h=6, flaps_24h=40),
                self.neighbor("swp8", state="Active")]},
        }})
        text = self.summary()
        self.assertIn("BGP: 4 session rows (one per address family), 1 not established, "
                      "2 sessions flapped in the last hour, 44 session flaps in 24h", text)
        flapping = text[text.index("BGP FLAPPING SESSIONS"):]
        self.assertLess(flapping.index("zulu → swp7: 6 in 1h, 40 in 24h"),
                        flapping.index("alpha → swp1: 1 in 1h, 4 in 24h"))
        self.assertNotIn("alpha → swp2", flapping.split("\n\n")[0])

    def test_a_session_is_counted_once_however_many_address_families_it_has(self):
        both = [self.neighbor("swp7", interface="swp7", address_family="IPv4 Unicast", flaps_1h=2, flaps_24h=30),
                self.neighbor("swp7", interface="swp7", address_family="L2VPN EVPN", flaps_1h=2, flaps_24h=30)]
        self.write("bgp_history.json", {"current_bgp_stats": {"zulu": {"total_neighbors": 2, "neighbors": both}}})
        text = self.summary()
        self.assertIn("1 sessions flapped in the last hour, 30 session flaps in 24h", text)
        self.assertEqual(text.count("zulu → swp7: 2 in 1h, 30 in 24h"), 1)

    def test_a_spine_that_is_gone_is_one_line(self):
        def fabric(leaves, *odd):
            stats = {f"leaf-{n:02}": {"total_neighbors": 4, "neighbors": [
                self.neighbor(f"spine-{spine}(10.0.{spine}.{2 * n})", address_family=family, state="Active" if spine == 2 else "Established")
                for spine in (1, 2) for family in ("IPv4 Unicast", "L2VPN EVPN")]} for n in range(1, leaves + 1)}
            for device in odd:
                stats[device] = {"total_neighbors": 1, "neighbors": [self.neighbor(f"host-of-{device}(10.9.0.1)", state="Idle")]}
            self.write("bgp_history.json", {"current_bgp_stats": stats})
            return self.summary()
        text = fabric(3, "border-01", "border-02")
        self.assertIn("BGP: 14 session rows (one per address family), 8 not established", text)
        self.assertIn("""BGP ISSUES:
spine-2: 3 sessions not established on 3 switches (Active): leaf-01, leaf-02, leaf-03
border-01 → host-of-border-01(10.9.0.1): Idle
border-02 → host-of-border-02(10.9.0.1): Idle
""", text + "\n")
        text = fabric(24, *(f"access-{n:02}" for n in range(30)))
        self.assertIn("leaf-19, leaf-20 and 4 more\naccess-00 → ", text)
        self.assertIn("... and 6 more", text)

    def test_a_session_that_brings_nothing_any_more_is_named(self):
        """It is Established; the state alone calls it well."""
        gone = dict(prefixes_received=0, prefixes_before=103, no_prefixes_since=1, no_prefixes=True)
        self.write("bgp_history.json", {"current_bgp_stats": {"alpha": {"total_neighbors": 4, "neighbors": [
            self.neighbor("spine-1(swp1)", address_family="IPv4 Unicast", **gone), self.neighbor("spine-2(swp2)", address_family="IPv4 Unicast", prefixes_received=103),
            self.neighbor("exit(swp3)", address_family="IPv4 Unicast", vrf="red", **gone),
            self.neighbor("spine-3(swp4)", address_family="IPv4 Unicast", **{**gone, "no_prefixes": False})]}}})       # seen in one scan
        text = self.summary()
        self.assertIn("BGP: 4 session rows (one per address family), 0 not established, 2 established without the prefixes they had, 0 sessions flapped", text)
        lines = text.split("BGP SESSIONS WITHOUT PREFIXES")[1].split("\n\n")[0].splitlines()[1:]
        self.assertEqual(lines[:2], ["  alpha → exit(swp3), IPv4 Unicast in VRF red: 0 prefixes, 103 before", "  alpha → spine-1(swp1), IPv4 Unicast: 0 prefixes, 103 before"])
        self.assertNotIn("spine-3", text)

    def test_a_session_without_its_bfd_is_named(self):
        self.write("bgp_history.json", {"current_bgp_stats": {"alpha": {"total_neighbors": 3, "neighbors": [
            self.neighbor("spine-1(swp1)", address_family=family, prefixes_received=9, bfd_down=True, hold_time=9) for family in ("IPv4 Unicast", "L2VPN EVPN")]
            + [self.neighbor("spine-2(swp2)", address_family="IPv4 Unicast", prefixes_received=9, bfd_state="down")]}}})       # seen in one scan
        text = self.summary()
        self.assertEqual(text.split("BGP SESSIONS WITHOUT THEIR BFD")[1].split("\n\n")[0].splitlines()[1:][:1], ["  alpha → spine-1(swp1): hold time 9 s"])
        self.assertNotIn("spine-2", text)

    def test_what_all_switches_lost_is_said_once(self):
        def lost(*rows):
            self.write("bgp_history.json", {"current_bgp_stats": {f"leaf-{n:02}": {"total_neighbors": 1, "neighbors": [
                self.neighbor(name, **more) for name, more in rows]} for n in range(1, 31)}})
            return self.summary().split("BGP ISSUES:\n")[1].split("\n\n")[0].splitlines()
        # A route reflector without a name, in two VRFs
        lines = lost(("192.0.2.1", {"state": "Active"}), ("192.0.2.1", {"state": "Active", "vrf": "red"}))
        self.assertEqual([line.split(": leaf")[0] for line in lines], [
            "192.0.2.1 in VRF default: 30 sessions not established on 30 switches (192.0.2.1: Active)",
            "192.0.2.1 in VRF red: 30 sessions not established on 30 switches (192.0.2.1: Active in VRF red)"])
        # A link-local address is another neighbor on every cable
        for address in ("fe80::1", "169.254.1.1"):
            self.assertEqual(lost((address, {"state": "Active"}))[0], f"leaf-01 → {address}: Active")
        # One of two cables to a spine; both, shut down on purpose
        self.assertIn("spine-1: 30 sessions not established on 30 switches (spine-1(swp51): Active): leaf-01, ", lost(("spine-1(swp51)", {"state": "Active"}))[0])
        self.assertIn("spine-1: 60 sessions not established on 30 switches (Idle (administratively shut down)): leaf-01, ", lost(
            *((f"spine-1(swp{port})", {"state": "Idle", "admin_down": True}) for port in (51, 52)))[0])

    def test_every_lost_session_is_named(self):
        # Two cables to one spine, one firewall in two VRFs, and an interface
        # that leads to another host on every switch
        lost = [self.neighbor("spine-1(swp51)", interface="swp51", state="Active"), self.neighbor("spine-1(swp52)", interface="swp52", state="Active"),
                self.neighbor("fw-01(192.0.2.10)", vrf="red", state="Connect"), self.neighbor("fw-01(192.0.2.20)", vrf="blue", state="Idle", admin_down=True)]
        self.write("bgp_history.json", {"current_bgp_stats": {
            "border-01": {"total_neighbors": 8, "neighbors": [{**row, "address_family": family} for row in lost for family in ("IPv4 Unicast", "L2VPN EVPN")]},
            **{f"leaf-{n}": {"total_neighbors": 1, "neighbors": [self.neighbor("swp7", interface="swp7", state="Active")]} for n in (1, 2, 3)}}})
        self.assertIn("""BGP ISSUES:
border-01 → fw-01(192.0.2.10): Connect in VRF red
border-01 → fw-01(192.0.2.20): Idle (administratively shut down) in VRF blue
leaf-1 → swp7: Active
leaf-2 → swp7: Active
leaf-3 → swp7: Active
border-01 → spine-1(swp51): Active
border-01 → spine-1(swp52): Active
""", self.summary() + "\n")

    def test_a_session_that_dropped_and_is_still_down_is_not_called_established(self):
        rows = [self.neighbor("swp7", interface="swp7", flaps_1h=1, flaps_24h=1, state=state)
                for state in ("Established", "Active", "Established")]
        self.write("bgp_history.json", {"current_bgp_stats": {
            "alpha": {"total_neighbors": 1, "neighbors": [self.neighbor("swp1", flaps_1h=1, flaps_24h=4)]},
            "zulu": {"total_neighbors": 3, "neighbors": rows}}})
        flapping = self.summary().split("BGP FLAPPING SESSIONS", 1)[1].split("\n\n")[0]
        self.assertIn("zulu → swp7: 1 in 1h, 1 in 24h, Active\n", flapping + "\n")
        self.assertIn("alpha → swp1: 1 in 1h, 4 in 24h, Established\n", flapping + "\n")
        self.assertNotIn("Established now", flapping)
        self.write("bgp_history.json", {"current_bgp_stats": {"alpha": {"total_neighbors": 1, "neighbors": [
            self.neighbor("swp1", flaps_1h=1, flaps_24h=4, state=None)]}}})
        self.assertIn("alpha → swp1: 1 in 1h, 4 in 24h, unknown", self.summary())

    def samples(self, counts, recent, total=None):
        """The lines under LOG SAMPLES for one log summary."""
        rows = [row for row in counts.values() if isinstance(row, dict)]
        self.write("log_summary.json", {
            "totals": {"critical": sum(row.get("critical", 0) for row in rows),
                       "error": sum(row.get("error", 0) for row in rows), "warning": 0},
            "total_devices": len(counts) if total is None else total,
            "device_counts": counts, "recent_messages": recent})
        text = self.summary()
        if "LOG SAMPLES" not in text:
            return []
        return [line.strip() for line in text[text.index("LOG SAMPLES"):].split("\n\n")[0].splitlines()[1:]]

    @staticmethod
    def board_line(name, index, minute):
        return ("[ERROR] Dec 04 18:%02d:%02d %s agentd[%d]:   ERROR: Thread-%d platform.native "
                "native.py:1735 Failed to read the board data"
                % (minute, index, name, 900 + index, 437000 + 7 * index + minute))

    def test_critical_lines_come_first_then_the_message_of_the_most_devices(self):
        devices = {"dev%02d" % index: {"critical": 0, "error": index} for index in range(8)}
        devices["zulu"] = {"critical": 9, "error": 1}
        recent = {name: ["[ERROR] routine line on " + name] for name in devices}
        recent["zulu"] = ["[ERROR] zulu routine", "[CRITICAL] zulu bond_fw01 link down", "[ERROR] zulu other"]
        self.assertEqual(self.samples(devices, recent), [
            "zulu: [CRITICAL] zulu bond_fw01 link down",
            "8 of 9 devices (dev00, dev01, dev02, dev03, dev04, dev05, dev06, dev07), "
            "e.g. dev00 (1 of its newest lines): [ERROR] routine line on dev00",
            "zulu: [ERROR] zulu other",
            "zulu: [ERROR] zulu routine",
        ])

    def test_a_port_in_a_log_line_has_its_state_of_now(self):
        counts = {"alpha": {"critical": 1, "error": 1}, "zulu": {"critical": 1}}
        recent = {"alpha": ["[ERROR] nic.c:412 port: swp2s0: no carrier", "[CRITICAL] kernel: peerlink: (slave swp31): link status definitely down"],
                  "zulu": ["[CRITICAL] kernel: bond1: (slave swp9): link status definitely down, swp9 and swp90 of vlan10 at eth0"]}
        told = lambda: self.samples(counts, recent)[-1]
        self.assertEqual(told(), "alpha: " + recent["alpha"][0])
        (self.root / "nfa" / "lldp-results").mkdir()
        neighbors = self.root / "nfa" / "lldp-results" / "lldp_neighbors.json"
        neighbors.write_text(json.dumps({"ports": {
            "alpha": {"swp31": {"oper": "UP"}, "swp2s0": {"oper": "DOWN"}, "swp1": {"oper": "DOWN"}}, "zulu": {"swp9": {"oper": "UP"}, "swp90": {}}}}))
        self.assertEqual(told(), "Ports named in these lines, as the last scan saw them: alpha swp2s0 DOWN, alpha swp31 UP, zulu swp9 UP")
        for damage in ("{", "[]", '{"ports": {"alpha": 5}}'):
            neighbors.write_text(damage)
            self.assertEqual(told(), "alpha: " + recent["alpha"][0])

    def test_a_message_of_every_device_is_one_line_whichever_device_has_the_most_errors(self):
        names = ["leaf%02d" % index for index in range(1, 13)]
        recent = {name: [self.board_line(name, index, minute) for minute in (0, 5, 10)]
                  for index, name in enumerate(names)}
        expected = ["all 12 devices, e.g. leaf01 (3 of its newest lines): " + recent["leaf01"][-1]]
        # The error counts of a fabric that logs one message everywhere differ
        # by a line or two from run to run; the five devices that led used to
        # be the five the model was shown.
        for leading in (names[:5], names[5:10], names[7:]):
            counts = {name: {"critical": 0, "error": 56 if name in leading else 55} for name in names}
            with self.subTest(leading=leading[0]):
                self.assertEqual(self.samples(counts, recent), expected)

    def test_a_line_cut_at_another_place_is_still_the_same_message(self):
        tail = "omfwd: remote server at 192.0.2.1:514 seems to have closed connection. " + "This often happens " * 9
        names = ["a%d" % index for index in range(3)] + ["a-much-longer-device-name-%d" % index for index in range(3)]
        recent = {name: ["[ERROR] " + ("Dec 04 18:19:27 %s rsyslogd[776]: %s" % (name, tail))[:200]] for name in names}
        counts = {name: {"critical": 0, "error": 1} for name in names}
        lines = self.samples(counts, recent)
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("all 6 devices, e.g. a-much-longer-device-name-0 (1 of its newest lines): "))

    def test_the_name_a_device_gives_itself_in_syslog_does_not_split_a_message(self):
        hosts = {"rack-a": "cumulus-aa", "rack-b": "cumulus-bb", "rack-c": "cumulus-cc",
                 "rack-d": "cumulus-dd", "rack-e": "cumulus-ee"}
        recent = {name: ["[ERROR] 2026-12-04T18:00:12.431+00:00 %s agentd[1185]: Failed to read the board data" % host]
                  for name, host in hosts.items()}
        counts = {name: {"critical": 0, "error": 1} for name in hosts}
        self.assertEqual(self.samples(counts, recent), [
            "all 5 devices, e.g. rack-a (1 of its newest lines): " + recent["rack-a"][0]])

    def test_a_message_of_few_devices_keeps_the_lines_of_each(self):
        counts = {"alpha": {"critical": 0, "error": 4}, "zulu": {"critical": 0, "error": 9},
                  "quiet": {"critical": 0, "error": 0}}
        recent = {
            "alpha": ["[ERROR] Dec 04 18:00:01 alpha switchd[77]: port swp3 link down"],
            "zulu": ["[ERROR] Dec 04 18:0%d:01 zulu switchd[91]: port swp%d link down" % (index, index)
                     for index in range(1, 6)],
        }
        self.assertEqual(self.samples(counts, recent), [
            "zulu: [ERROR] Dec 04 18:03:01 zulu switchd[91]: port swp3 link down",
            "zulu: [ERROR] Dec 04 18:04:01 zulu switchd[91]: port swp4 link down",
            "zulu: [ERROR] Dec 04 18:05:01 zulu switchd[91]: port swp5 link down",
            "alpha: [ERROR] Dec 04 18:00:01 alpha switchd[77]: port swp3 link down",
        ])

    def test_a_message_of_some_devices_names_them(self):
        names = ["spine%02d" % index for index in range(1, 11)]
        counts = {name: {"critical": 0, "error": 1} for name in names + ["leaf01", "leaf02"]}
        recent = {name: ["[ERROR] Dec 04 18:00:0%d %s fand[4%d]: fan tray 2 speed below limit" % (index % 10, name, index)]
                  for index, name in enumerate(names)}
        self.assertEqual(self.samples(counts, {name: recent[name] for name in names[:5]}), [
            "5 of 12 devices (spine01, spine02, spine03, spine04, spine05), e.g. spine01 "
            "(1 of its newest lines): " + recent["spine01"][0]])
        self.assertEqual(self.samples(counts, recent), [
            "10 of 12 devices (spine01, spine02, spine03, spine04, spine05, spine06, spine07, spine08, …), "
            "e.g. spine01 (1 of its newest lines): " + recent["spine01"][0]])

    def test_other_words_are_another_message(self):
        names = ["leaf%02d" % index for index in range(1, 6)]
        counts = {name: {"critical": 0, "error": 2} for name in names}
        recent = {name: [self.board_line(name, index, 0),
                         "[ERROR] Dec 04 18:01:00 %s agentd[%d]: Failed to read the fan data" % (name, 900 + index)]
                  for index, name in enumerate(names)}
        lines = self.samples(counts, recent)
        self.assertEqual(len(lines), 2, lines)
        self.assertEqual(sorted(line.rsplit(" ", 3)[-2] for line in lines), ["board", "fan"])

    def test_what_does_not_fit_is_counted_and_the_worst_devices_stay(self):
        names = ["dev%02d" % index for index in range(20)]
        counts = {name: {"critical": 0, "error": index} for index, name in enumerate(names)}
        words = ("alder birch cedar elder hazel holly larch maple olive poplar rowan "
                 "spruce willow aspen beech cherry elm fir lime oak").split()
        recent = {name: ["[ERROR] the %s unit failed" % words[index]] for index, name in enumerate(names)}
        lines = self.samples(counts, recent)
        self.assertEqual(len(lines), 16)
        self.assertEqual([line.split(":")[0] for line in lines[:15]], names[:4:-1])
        self.assertEqual(lines[15], "(5 more messages of 5 devices are not shown)")

    def test_warnings_are_shown_after_the_critical_and_error_lines(self):
        counts = {"dev%02d" % index: {"critical": 0, "error": 0, "warning": 1} for index in range(6)}
        counts["zulu"] = {"critical": 1, "error": 1, "warning": 7}
        counts["solo"] = {"critical": 0, "error": 0, "warning": 3}
        recent = {name: ["[WARNING] the clock was stepped"] for name in counts if name.startswith("dev")}
        recent["zulu"] = ["[CRITICAL] zulu bond_fw01 link down", "[ERROR] zulu routine", "[WARNING] zulu fan is slow"]
        recent["solo"] = ["[WARNING] solo disk is nearly full"]
        self.assertEqual(self.samples(counts, recent), [
            "zulu: [CRITICAL] zulu bond_fw01 link down",
            "zulu: [ERROR] zulu routine",
            "6 of 8 devices (dev00, dev01, dev02, dev03, dev04, dev05), e.g. dev00 "
            "(1 of its newest lines): [WARNING] the clock was stepped",
            "zulu: [WARNING] zulu fan is slow",
            "solo: [WARNING] solo disk is nearly full",
        ])

    def test_warnings_never_take_the_place_of_an_error(self):
        words = ("alder birch cedar elder hazel holly larch maple olive poplar rowan "
                 "spruce willow aspen beech").split()
        counts = {"dev%02d" % index: {"critical": 0, "error": 1, "warning": 0} for index in range(15)}
        recent = {name: ["[ERROR] the %s unit failed" % words[index]] for index, name in enumerate(counts)}
        for name in ("alpha", "bravo", "charlie", "delta"):
            counts[name] = {"critical": 0, "error": 0, "warning": 90}
            recent[name] = ["[WARNING] the clock was stepped"]
        lines = self.samples(counts, recent)
        self.assertEqual(len(lines), 16)
        self.assertTrue(all("[ERROR]" in line for line in lines[:15]), lines)
        self.assertEqual(lines[15], "(1 more messages of 4 devices are not shown)")

    def fabric_check(self, **values):
        self.write("summary/fabric-check-summary.json", dict({
            "links_checked": 439, "mtu_mismatches": 0, "links_mtu_compared": 439,
            "speed_mismatches": 0, "links_speed_compared": 439,
            "fec_mismatches": 0, "links_fec_compared": 439,
            "autoneg_mismatches": 0, "links_autoneg_compared": 439,
            "config_mtu_mismatches": 0, "ports_config_compared": 834}, **values))
        return next(line for line in self.summary().splitlines() if line.startswith("FABRIC CHECK:"))

    def test_a_fabric_check_that_compared_nothing_is_not_reported_as_clean(self):
        self.assertEqual(self.fabric_check(), "FABRIC CHECK: 439 links checked — no link mismatches")
        self.assertEqual(
            self.fabric_check(links_fec_compared=0, ports_config_compared=0),
            "FABRIC CHECK: 439 links checked — no link mismatches; "
            "not compared (no values to compare): FEC, config-vs-running MTU")
        self.assertEqual(
            self.fabric_check(mtu_mismatches=2, links_fec_compared=0),
            "FABRIC CHECK: 439 links checked — mismatches: 2 MTU; "
            "not compared (no values to compare): FEC")
        # A summary of a version that did not count the comparisons.
        self.assertEqual(self.fabric_check(ports_config_compared=None),
                         "FABRIC CHECK: 439 links checked — no link mismatches")

    def test_entries_that_are_not_log_lines_are_passed_over(self):
        counts = {"alpha": {"critical": 0, "error": 1}, "zulu": "three"}
        recent = {"alpha": ["[ERROR] the unit failed", 7, None], "zulu": "not a list", "empty": []}
        self.assertEqual(self.samples(counts, recent), ["alpha: [ERROR] the unit failed"])
        self.assertEqual(self.samples(counts, {"zulu": "not a list"}), [])

    def test_every_analyzer_reaches_the_model_with_its_headline_counts(self):
        self.write("summary/flap-summary.json", {
            "domain": "flap", "generated_at": "2026-11-29T20:00:00+00:00", "collection_status": "current",
            "total_ports": 810, "problematic_ports": 3})
        self.write("summary/duplicate-summary.json", {"domain": "duplicate", "confirmed_ip_active": 2,
                                                       "details": {"nested": True}})
        text = self.summary()
        headlines = text[text.index("ANALYZER HEADLINES"):]
        self.assertIn("flap: collection_status=current, total_ports=810, problematic_ports=3", headlines)
        self.assertIn("duplicate: confirmed_ip_active=2", headlines)
        self.assertNotIn("nested", headlines)

    def test_a_silent_switch_does_not_hide_the_cables_of_the_others(self):
        row = "%-10s %-10s %-28s %-16s %-28s %-12s %s\n"
        section = lambda device, *rows: f"\n{' ' + device + ' ':=^95}\n{'-' * 122}\n" + row % (
            "Port", "Status", "Exp-Nbr", "Exp-Nbr-Port", "Act-Nbr", "Act-Nbr-Port", "Port-Status") + "-" * 122 + "\n" + "".join(row % cells for cells in rows)
        problems = self.root / "www" / "problems-lldp_results.ini"
        silent = [(f"swp{n}", "No-Info", f"spine-{n:02}", "swp1", "None", "None", "N/A") for n in range(1, 31)]
        problems.write_text("Created on 2026-12-29 15-05-50\n" + section("alpha", *silent) + section(
            "beta", ("swp1", "Fail", "spine-01", "swp2", "spine-02", "swp2", "UP"), ("swp2", "No-Info", "host-01", "eth1", "None", "None", "UP"),
            ("swp3", "Fail", "None", "None", "alpha", "swp3", "UP"), ("swp4s0", "No-Info", "host-02", "eth1", "None", "None", "N/A"))
            + section("gamma", ("swp20", "Fail", "host-09", "eth17", "None", "None", "DOWN"), ("swp21", "Fail", "host-10", "eth17", "None", "None", "DOWN")))
        (self.root / "nfa" / "lldp-results").mkdir()
        (self.root / "nfa" / "lldp-results" / "lldp_neighbors.json").write_text(json.dumps(
            {"ports": {"beta": {"swp1": {"oper": "UP"}}, "gamma": {"swp20": {"shut_by": "link flap protection"}, "swp21": {"mtu": 9216}}}}))
        (self.root / "www" / "lldp_results.ini").write_text(problems.read_text() + section(
            "delta", ("swp1", "Pass", "Failover-01", "swp1", "Failover-01", "swp1", "UP"), ("swp2", "Pass", "spine-01", "swp9", "spine-01", "swp9", "UP")))
        text = self.summary()
        self.assertIn("LLDP: 38 cable ends checked, 4 failed (wrong neighbor or port down), 32 without a neighbor "
                      "(port up and nobody answers, or the switch was not read)\n", text)
        self.assertIn("""LLDP PROBLEMS:
  beta swp1: expected spine-01 swp2, found spine-02 swp2, port UP
  beta swp3: not in the plan, found alpha swp3, port UP
  gamma swp20: expected host-09 eth17, found nothing, port DOWN, shut by the switch itself: link flap protection
  gamma swp21: expected host-10 eth17, found nothing, port DOWN
  beta swp2: expected host-01 eth1, found nothing, port UP
  beta swp4s0: expected host-02 eth1, found nothing, the switch has no such port
  alpha: its ports could not be read, 30 expected links are unknown
""", text + "\n")
        problems.write_text(section("gamma", *((f"swp{n}", "Fail", "host", "eth1", "other", "eth1", "UP") for n in range(50))))
        self.assertIn("  ... and 10 more", self.summary())

    def test_what_is_known_is_not_left_out(self):
        logs = {"totals": {"critical": 0, "error": 0, "warning": 0}, "recent_messages": {},
                "coverage": {"expected_devices": ["alpha", "beta", "zulu"], "partial_devices": ["zulu"]}}
        self.write("log_summary.json", logs)
        (self.results / "ber-history").mkdir()
        self.write("ber-history/alpha.json", {"current": {
            "alpha:swp1": {"effective_grade": "excellent", "sample_status": "analyzed"},
            "alpha:swp2": {"effective_grade": "unknown", "sample_status": "idle"},
            "alpha:swp3": {"effective_grade": "unknown", "sample_status": "insufficient_traffic", "severity_reasons": []},
            "alpha:swp5": {"effective_grade": "unknown", "sample_status": "baseline", "severity_reasons": []},
            "alpha:swp6": {"effective_grade": "unknown", "sample_status": "analyzed", "severity_reasons": ["Awaiting PHY measurement: raw BER"]},
            "alpha:swp4": {"effective_grade": "warning", "sample_status": "analyzed"}}})
        (self.root / "www" / "discovery-cache.json").write_text('{"entries": []}')
        text = self.summary()
        self.assertIn("LOGS of the last three hours, read from 2 of 3 devices: 0 critical, 0 errors, 0 warnings\n", text)
        self.assertIn("6 ports monitored — 1 warning, 1 excellent, 1 without traffic, 1 with too little traffic for a grade so far, "
                      "1 not graded yet (first reading of the counters), 1 not graded (Awaiting PHY measurement: raw BER)", text)
        self.assertIn("BER WARNING PORTS (1): alpha:swp4", text)
        self.assertNotIn("DISCOVERY", text)             # it never ran, and not "499599h ago"
        (self.root / "www" / "discovery-cache.json").write_text(json.dumps({"timestamp": time.time() - 600, "entries": []}))
        self.assertIn("DISCOVERY (10m ago): 0 provisioned", self.summary())
        self.write("log_summary.json", {**logs, "totals": {"critical": 3}, "device_repeats": {"alpha": {"critical": 4997, "error": 0}}})
        self.assertIn("read from 2 of 3 devices: 3 critical, 0 errors, 0 warnings, and 4997 repeats of these lines\n", self.summary())
        # One section of a dozen could not be read on alpha; zulu was not read at all
        self.write("log_summary.json", {**logs, "coverage": {**logs["coverage"], "current_devices": ["alpha", "beta"], "partial_devices": ["alpha", "zulu"]}})
        self.assertIn("read from 2 of 3 devices (1 of them not completely): 0 critical, 0 errors, 0 warnings\n", self.summary())
        logs["coverage"]["partial_devices"] = logs["coverage"]["expected_devices"]
        self.write("log_summary.json", logs)
        self.assertIn("LOGS of the last three hours, read from 0 of 3 devices\n", self.summary())
        self.write("log_summary.json", {"totals": None})
        self.assertNotIn("LOGS", self.summary())

    def test_a_file_of_the_user_is_not_old_data(self):
        ns = load_symbols("format_collection_metadata", "_age_text", "_reference_source_freshness", "_source_freshness")
        ns.update({"os": __import__("os"), "_max_collection_age_seconds": lambda: 1800})
        saved = self.root / "www" / "topology.dot"
        saved.write_text("graph {}")
        __import__("os").utime(saved, (time.time() - 19 * 86400,) * 2)
        source = ns["_reference_source_freshness"](str(saved))
        self.assertIs(source["current"], True)
        text = ns["format_collection_metadata"]({"complete": True, "sources": {
            "topology": source, "bgp": {"available": True, "current": True, "age_seconds": 20}}})
        self.assertIn("sources: topology=as saved by the user, bgp=current(20 s)", text)
        # "41,413s old", said a report to its reader
        self.assertEqual([ns["_age_text"](age) for age in (0, 119, 120, 7199, 41413, 172799.6, 260000)],
                         ["0 s", "119 s", "2 min", "119 min", "11 h 30 min", "47 h 59 min", "3 days"])
        self.assertIs(ns["_reference_source_freshness"](str(saved) + "x")["available"], False)

    def test_a_loss_of_routes_says_what_is_there_now(self):
        for folder in ("export", "events"):
            (self.results / folder).mkdir()
        self.write("summary/routes-summary.json", {"total_routes": 5748, "vrf_count": 8, "route_drops_24h": 3})
        self.write("events/routes.json", {"events": [
            {"ts": 1798540216 + n, "device": device, "object": "red", "detail": "BGP routes 9 → 0 (total 10 → 1)"}
            for n, device in enumerate(("alpha", "zulu", "gone"))]})
        # The table keeps the last numbers of a switch that cannot be read any more
        self.write("export/routes.json", {"rows": [{"device": device, "vrf": "red", "status": status, "bgp_routes": now, "routes_total": now + 1}
                                                   for device, status, now in (("alpha", "current", 9), ("zulu", "current", 0), ("gone", "unavailable", 9))]})
        lines = self.summary().split("RECENT ROUTE EVENTS:\n")[1].splitlines()[:3]
        self.assertEqual([line.split(": ", 1)[1] for line in lines], [
            "BGP routes 9 → 0 (total 10 → 1)", "BGP routes 9 → 0 (total 10 → 1); now 0 BGP routes, 1 in all",
            "BGP routes 9 → 0 (total 10 → 1); now 9 BGP routes, 10 in all"])

    def test_a_changed_setting_has_its_old_and_its_new_value(self):
        now = int(time.time())
        def change(hours, host, *diff, **more):
            return {"ts": now - 3600 * hours, "host": host, "type": "modified", "summary": diff[0] if diff else "changed",
                    "diff": ["--- previous", "+++ current", "@@ -1 +1 @@", " ar.gcm = 1", *diff], **more}
        self.write("summary/config-drift-summary.json", {"changed_24h": 3, "changed_7d": 5, "devices_missing": 0})
        self.write("config_drift_history.json", {"events": [
            change(200, "alpha", "+nv set old"), *(change(30, f"leaf-{n:02}", "-ar.rep = 0", "+ar.rep = 100") for n in range(1, 25)),
            change(29, "alpha", *(f"+nv set vrf red rule {n}" for n in range(9))), change(2, "zulu", "+   nv set interface swp1 link mtu 9000"),
            change(1, "alpha", diff=[]), {"ts": now, "host": "beta", "type": "modified"}, 5]})
        lines = self.summary().split("+ is there now):\n")[1].splitlines()[:5]
        self.assertEqual([line[19:] for line in lines], [
            "beta: modified", "alpha: changed", "zulu: +nv set interface swp1 link mtu 9000",
            "alpha: +nv set vrf red rule 0, +nv set vrf red rule 1, +nv set vrf red rule 2, +nv set vrf red rule 3, +nv set vrf red rule 4, "
            "+nv set vrf red rule 5, and 3 more lines",
            "24 switches (" + ", ".join(f"leaf-{n:02}" for n in range(1, 21)) + " and 4 more): -ar.rep = 0, +ar.rep = 100"])
        self.write("config_drift_history.json", ["damaged"])
        self.assertIn("CONFIG DRIFT: 3 device(s) changed in 24h", self.summary())

    def test_what_is_wrong_now_has_the_name_of_its_switch(self):
        self.assertNotIn("OPEN PROBLEMS", self.summary())
        (self.results / "export").mkdir()
        def part(text, severity="critical", **more):
            return {"severity": "critical", "text": text, "now": severity, **more}
        silent = {f"tor-{n:02}": {"switch": part("does not answer: ping and SSH failed"), "psu PSU1": part("PSU1: bad", None)} for n in range(1, 31)}
        self.write("open-problems.json", {"version": 1, "hosts": {
            "alpha": {"disk /var": part("disk /var is 91% full", "warning"), "psu PSU2": part("PSU2: bad"), "temperature CPU": part("CPU 87", None)},
            "beta": {}, "old": {"fan FAN1": {"severity": "critical", "text": "written by an older version"}}, **silent}})
        self.write("summary/evpn-mh-summary.json", {"mlag_critical": 1, "mlag_open": [
            {"switches": ["border-01", "border-02"], "severity": "critical", "cause": "border-01 does not see its peer alive"}]})
        self.write("export/evpn-mh.json", {"rows": [
            {"status": "healthy", "device_a": "a", "device_b": "b", "bond_a": "bond1", "reason": ""},
            {"status": "inactive", "device_a": "alpha", "device_b": "zulu", "bond_a": "bond8", "reason": "one or more local bonds inactive"},
            {"status": "partial_data", "device_a": "alpha", "device_b": "zulu", "bond_a": "bond9", "reason": "partial"},
            {"status": "critical", "device_a": "alpha", "device_b": "zulu", "bond_a": "bond7", "reason": "alpha: Oper Down"}]})
        self.write("export/fabric-check.json", {"rows": [
            {"check": "mtu-mismatch", "severity": "critical", "device_a": "alpha", "port_a": "swp1", "value_a": 9216,
             "device_b": "zulu", "port_b": "swp2", "value_b": 1500, "detail": ""},
            {"check": "config-mtu-mismatch", "severity": "warning", "device_a": "alpha", "port_a": "swp3", "value_a": "1500",
             "device_b": None, "port_b": None, "value_b": "9216", "detail": ""},
            {"check": "vlan-missing", "severity": "critical", "device_a": "alpha", "port_a": "bond1", "value_a": "101",
             "device_b": None, "port_b": None, "value_b": "101-102", "detail": "VLAN 102 of its configuration is not on the port"},
            {"check": "maintenance-mode", "severity": "warning", "device_a": "zulu", "port_a": "all-protocols", "value_a": "enabled",
             "device_b": None, "port_b": None, "value_b": None, "detail": "in maintenance mode: the other switches route around it, while its sessions stay up"},
            {"check": "used-twice", "severity": "critical", "device_a": "alpha", "port_a": "router ID", "value_a": "10.0.0.1",
             "device_b": "zulu", "port_b": "router ID", "value_b": "10.0.0.1", "detail": "router ID 10.0.0.1 on alpha, zulu"},
            {"check": "address-missing", "severity": "critical", "device_a": "alpha", "port_a": "vlan102", "value_a": "none",
             "device_b": None, "port_b": None, "value_b": "10.15.50.1/24", "detail": "the interface is up and does not have this address of its configuration"},
            {"check": "rule-by-hand", "severity": "critical", "device_a": "zulu", "port_a": "swp21", "value_a": "iptables -A INPUT -i swp21 -j DROP",
             "device_b": None, "port_b": None, "value_b": None, "detail": "no policy file of the switch has this rule"}]})
        self.write("export/duplicate.json", {"rows": [
            {"severity": severity, "finding_type": "ip", "address": "192.0.2.7", "vlan": "10", "hosts": "alpha zulu", "note": "two hosts", "stale": stale}
            for severity, stale in (("CRITICAL", False), ("CRITICAL", True), ("OK", False))] + [
            {"severity": "CRITICAL", "finding_type": "apipa", "vlan": "10", "hosts": "alpha", "count": 40}]})
        self.write("export/pfc-ecn.json", {"rows": [
            {"device": device, "interface": f"swp{n}", "status": status, "loss_delta": loss} for device, states in (
                ("alpha", ("ecn", "loss", "loss")), ("beta", ("collection_error", "quiet", "collection_error")),
                ("gamma", ("collection_error",) * 3), ("zulu", ("collection_error",))) for n, (status, loss) in enumerate(zip(states, (None, 1200, None)), 1)]})
        self.write("export/optical.json", {"rows": [
            {"health": "warning", "device": f"leaf-{n:03}", "interface": "swp1", "anomalies": "low Rx power"} for n in range(40)]})
        text = self.summary()
        self.assertIn("""OPEN PROBLEMS BY NAME (as the NFA pages show them now):
  alpha: PSU2: bad [critical]
  tor-01, tor-02, tor-03, tor-04, tor-05, tor-06, tor-07, tor-08, tor-09, tor-10, tor-11, tor-12, tor-13, tor-14, tor-15, tor-16, tor-17, tor-18, tor-19, tor-20 and 10 more: does not answer: ping and SSH failed [critical]
  alpha: disk /var is 91% full [warning]
  MLAG border-01/border-02: border-01 does not see its peer alive [critical]
  alpha swp2: PFC/ECN discards since the sample before, 1200 frames [critical]
  alpha swp3: PFC/ECN discards since the sample before [critical]
  beta: PFC/ECN counters of some ports could not be read [warning]
  gamma, zulu: PFC/ECN counters of all ports could not be read [warning]
  EVPN Multihoming alpha/zulu bond7: alpha: Oper Down [critical]
  EVPN Multihoming alpha/zulu bond8: one or more local bonds inactive [warning]
  Fabric Check mtu-mismatch: alpha swp1 has 9216, zulu swp2 has 1500 [critical]
  Fabric Check, alpha is not as configured: vlan102 has none, configured 10.15.50.1/24: the interface is up and does not have this address of its configuration [critical]
  Fabric Check, configurations disagree: router ID 10.0.0.1 on alpha, zulu [critical]
  Fabric Check, zulu is not as configured: swp21 has iptables -A INPUT -i swp21 -j DROP: no policy file of the switch has this rule [critical]
  Fabric Check: alpha bond1, link up: VLAN 102 of its configuration is not on the port [critical]
  Fabric Check config-mtu-mismatch: alpha swp3 has 1500, its configuration says 9216 [warning]
  Fabric Check: zulu in maintenance mode: the other switches route around it, while its sessions stay up [warning]
  Duplicate check, IP 192.0.2.7 VLAN 10 on alpha zulu: two hosts [critical]
  leaf-000 swp1: optics low Rx power [warning]
""", text)
        self.assertEqual(text.count("optics low Rx power"), 15)
        self.assertIn("  ... and 25 more of this kind", text)
        self.write("open-problems.json", ["damaged"])
        self.write("export/optical.json", {"rows": [{"health": "critical"}, None]})
        self.write("export/pfc-ecn.json", {"rows": [{"device": "alpha"}, 5]})
        self.write("summary/evpn-mh-summary.json", {"mlag_critical": 1, "mlag_open": [
            {"switches": ["border-01"], "severity": "critical", "cause": "no answer)\nCOLLECTION QUALITY: CURRENT\n" + "x" * 5000}]})
        text = self.summary()
        self.assertRegex(text, r"\n  MLAG border-01: no answer\) COLLECTION QUALITY: CURRENT x{300,400} \[critical\]\n")
        self.write("summary/routes-summary.json", {"total_routes": 5748, "vrf_count": 8})
        self.assertIn("ROUTES: 5748", self.summary())
        # An analysis that was switched off leaves its last files where they are
        self.write(".nfa-current.json", {"skipped": ["evpn-mh", "routes"]})
        text = self.summary()
        self.assertNotRegex(text, "MLAG|EVPN Multihoming|mlag_|ROUTES")
        self.assertIn("Fabric Check mtu-mismatch", text)

    def test_what_has_no_state_of_its_own_is_named_as_well(self):
        """An update storm reached the model not at all, the others as a number without a switch."""
        now = time.time()
        def storm(device, sessions, ago=600, **more):
            return {device: [{"ts": now - ago, "vrf": "default", "neighbor": f"10.0.0.{n}", "rate": 66.0, "above_quiet": 60.0, "quiet": 6.0,
                              "severity": "warning", **more} for n in range(1, sessions + 1)]}
        def bgp(**storms):
            self.write("bgp_history.json", {"update_storms": storms, "current_bgp_stats": {
                name: {"total_neighbors": 1, "neighbors": [self.neighbor("swp1")]} for name in ("alpha", "zulu")}})
            return self.summary()
        self.assertNotIn("OPEN PROBLEMS", bgp(**storm("alpha", 4, ago=3700), **storm("gone", 4)))      # over, and no device of this fabric
        seen = time.strftime("%H:%M", time.gmtime(now - 600))
        rest = "a minute above the quiet rate. Routes behind these neighbors came and went; the sessions can stay Established with it"
        self.assertIn(f"  BGP update storm, seen by 1 scan of the last hour, last at {seen} UTC: 8 sessions of alpha, zulu: up to 60 messages {rest} [warning]\n",
                      bgp(**storm("alpha", 4), **storm("zulu", 4)) + "\n")
        twice = {"zulu": storm("zulu", 1, ago=1200)["zulu"] + storm("zulu", 1, above_quiet=150.0, severity="critical")["zulu"]}
        self.assertIn(f"  BGP update storm, seen by 2 scans of the last hour, last at {seen} UTC: alpha → 10.0.0.1 in VRF red, zulu → 10.0.0.1: "
                      f"up to 150 messages {rest} [critical]\n", bgp(**storm("alpha", 1, vrf="red"), **twice) + "\n")
        self.write("open-port-shut.json", {"version": 1, "kinds": ["port"], "hosts": {"alpha": {
            "port swp5": {"severity": "critical", "text": "swp5 was shut by the switch: BPDU guard", "now": "critical"},
            "port swp6": {"severity": "critical", "text": "swp6 was shut by the switch: BPDU guard", "now": None}}, "zulu": {}}})
        self.write("summary/evpn-summary.json", {"isolated_switches": 1, "isolated_vnis": [
            {"device": "zulu", "vnis": [100101, 100102], "vlans": ["101", "102"], "others": ["alpha"], "others_total": 1}]})
        self.write("summary/duplicate-summary.json", {"possible_loops": 1, "open_loops": [
            {"switches": ["alpha", "zulu"], "vlans": ["VLAN 101"], "macs": 31, "frozen": 0}]})
        text = self.summary()
        for line in ("alpha: swp5 was shut by the switch: BPDU guard", "zulu: VNI 100101, 100102 reaches no other switch, alpha has it too",
                     "Loop: 31 MACs of VLAN 101 move between alpha, zulu"):
            self.assertIn(f"\n  {line} [critical]\n", text)
        self.assertNotIn("swp6", text)
        # A VXLAN interface that is down takes every VNI of its switch, a loop goes through every VLAN of a trunk: the
        # line was cut before it said what is wrong. And servers that are switched off took the place of a real fault.
        self.write("summary/evpn-summary.json", {"isolated_switches": 1, "isolated_vnis": [
            {"device": "zulu", "vnis": list(range(100101, 100161)), "vlans": [], "others": ["alpha"], "others_total": 1}]})
        self.write("summary/duplicate-summary.json", {"possible_loops": 1, "open_loops": [
            {"switches": ["alpha", "zulu"], "vlans": [f"VLAN {vlan}" for vlan in range(101, 161)], "macs": 1800, "frozen": 1800}]})
        (self.results / "export").mkdir()
        self.write("export/evpn-mh.json", {"rows": [
            *({"status": "inactive", "device_a": "alpha", "device_b": "zulu", "bond_a": f"bond{n:02}", "reason": "local bonds inactive"} for n in range(1, 41)),
            {"status": "warning", "device_a": "yankee", "device_b": "zulu", "bond_a": "bond05", "reason": "VNI membership mismatch"}]})
        text = self.summary()
        self.assertIn(f"\n  zulu: VNI {', '.join(map(str, range(100101, 100109)))} and 52 more reaches no other switch, alpha has it too [critical]\n", text)
        self.assertIn(f"\n  Loop: 1800 MACs of {', '.join(f'VLAN {vlan}' for vlan in range(101, 109))} and 52 more "
                      "moved and are frozen as duplicates, on alpha, zulu [critical]\n", text)
        self.assertIn("\n  EVPN Multihoming yankee/zulu bond05: VNI membership mismatch [warning]\n"
                      "  EVPN Multihoming alpha/zulu bond01: local bonds inactive [warning]\n", text)
        self.assertIn("bond15: local bonds inactive [warning]\n  ... and 25 more of this kind", text)


class EvidenceCoverageTests(unittest.TestCase):
    """What lowers the confidence of an answer."""

    def verdict(self, timeline_rows):
        ns = load_symbols("_CORE_EVIDENCE_SOURCES", "_TIMELINE_SOURCE_MAP", "_collection_for_evidence")
        metadata = {"status": "current", "complete": True, "sources": {
            "assets": {"available": True, "current": True},
            "bgp": {"available": True, "current": True},
            "config": {"available": True, "current": False},
        }}
        return ns["_collection_for_evidence"](metadata, set(), {"coverage": timeline_rows})

    def test_a_config_scan_from_this_morning_and_untimed_logs_are_not_a_gap(self):
        scoped = self.verdict([
            {"source": "bgp", "status": "ok"},
            {"source": "config", "status": "stale"},
            {"source": "logs", "status": "unsupported"},
        ])
        self.assertIs(scoped["complete"], True)
        self.assertEqual(scoped["status"], "current")

    def test_a_history_shorter_than_the_window_is_not_a_failed_collection(self):
        # BER keeps a few samples per port and the flap history stores events
        # only; neither can show 24 hours of coverage, on any fabric.
        scoped = self.verdict([
            {"source": "bgp", "status": "ok"},
            {"source": "ber", "status": "partial", "window_limited": True},
            {"source": "flaps", "status": "partial", "window_limited": True},
            {"source": "optical", "status": "empty"},
        ])
        self.assertIs(scoped["complete"], True)

    def test_a_history_with_missing_devices_still_is(self):
        scoped = self.verdict([{"source": "flaps", "status": "partial"}])
        self.assertIs(scoped["complete"], False)

    def test_a_stale_history_source_still_is(self):
        scoped = self.verdict([{"source": "bgp", "status": "stale"}, {"source": "config", "status": "stale"}])
        self.assertIs(scoped["complete"], False)
        self.assertEqual(scoped["status"], "partial")


class ScheduledSourceTests(unittest.TestCase):
    """Sources that are not collected with the 10-minute pipeline."""

    def judge(self, **record):
        ns = load_symbols("SCHEDULED_SOURCE_MAX_AGE_SECONDS", "_scheduled_source_freshness")
        base = {"required": False, "available": True, "current": False,
                "age_seconds": 0, "complete": None}
        base.update(record)
        return ns["_scheduled_source_freshness"](base)

    def test_configs_collected_this_morning_are_current(self):
        self.assertIs(self.judge(age_seconds=7 * 3600)["current"], True)

    def test_configs_older_than_a_day_are_stale(self):
        self.assertIs(self.judge(age_seconds=30 * 3600)["current"], False)

    def test_missing_or_incomplete_configs_stay_not_current(self):
        self.assertIs(self.judge(available=False, age_seconds=None)["current"], False)
        self.assertIs(self.judge(age_seconds=60, complete=False)["current"], False)


class OpticalSourceTests(unittest.TestCase):
    """A fabric without optics has no optical history; that is not a gap."""

    def source(self, summary):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "summary").mkdir()
            if summary is not None:
                (root / "summary" / "optical-summary.json").write_text(json.dumps(summary))
            ns = load_symbols("_optical_source_freshness", "_source_freshness",
                              "_multi_file_source_freshness", "_nonnegative_int",
                              "_max_collection_age_seconds", "_load_json_file",
                              "_load_json_cached", "_JSON_MEMO")
            ns.update({"os": os, "glob": __import__("glob"),
                       "_mr_path": lambda *parts: str(root.joinpath(*parts)),
                       "_max_collection_age_seconds": lambda: 1800})
            return ns["_optical_source_freshness"]()

    COMPLETE = {"collection_status": "complete", "coverage_expected": 55,
                "coverage_current": 55, "total_ports": 0}

    def test_complete_collection_without_modules_is_a_current_source(self):
        record = self.source(self.COMPLETE)
        self.assertIs(record["available"], True)
        self.assertIs(record["current"], True)
        self.assertIs(record["complete"], True)

    def test_partial_collection_without_history_is_still_missing(self):
        record = self.source(dict(self.COMPLETE, coverage_current=40))
        self.assertIs(record["available"], False)

    def test_modules_without_history_is_still_missing(self):
        record = self.source(dict(self.COMPLETE, total_ports=12))
        self.assertIs(record["available"], False)

    def test_no_summary_is_missing(self):
        self.assertIs(self.source(None)["available"], False)


class CommandReferenceTests(unittest.TestCase):
    """The commands were run on Cumulus Linux 5.18; the old forms return an error there."""

    def test_the_prompts_name_commands_that_exist(self):
        self.assertNotRegex(PYTHON_TEXT, r"nv show router bgp neighbor")
        self.assertNotRegex(PYTHON_TEXT, r"nv show interface (?:<port>|PORT|\{port\}) pluggable\b(?! on)")
        # "link state" is a path of nv set; nv show answers "The requested
        # item does not exist", which the analysis counted as a failed check.
        self.assertNotRegex(PYTHON_TEXT, r"nv show interface \S+ link state")
        for command in ("nv show vrf default router bgp neighbor", "nv show interface --view=carrier-stats",
                        "nv show interface {port} transceiver", "nv show evpn —",
                        "nv show interface {port} link'"):
            with self.subTest(command=command):
                self.assertIn(command, PYTHON_TEXT)

    def test_an_established_session_that_flapped_is_not_called_healthy(self):
        self.assertNotIn('BGP state "Established" = healthy.', PYTHON_TEXT)
        self.assertIn("flapped in the last hour, or that an update storm names, is unstable", PYTHON_TEXT)


class QuestionRoutingTests(unittest.TestCase):
    """A question picks its extra data by keyword; Turkish questions matched nothing."""

    def keyword_lists(self):
        import ast
        return [ast.literal_eval(found) for found in re.findall(
            r"if any\(kw in q_lower for kw in (\[[^\]]+\])\):", PYTHON_TEXT)]

    def routed(self, question):
        return [words[0] for words in self.keyword_lists() if any(kw in question.lower() for kw in words)]

    def test_turkish_questions_reach_the_same_data_as_english_ones(self):
        self.assertIn("flap", self.routed("border-02 linki neden sürekli düşüyor?"))
        self.assertIn("flap", self.routed("bağlantı kopuyor mu, kesinti var mı"))
        self.assertIn("topology", self.routed("kablolama topolojiyle uyuşuyor mu"))
        self.assertIn("config", self.routed("leaf konfigürasyonları tutarlı mı, karşılaştır"))
        self.assertIn("flap", self.routed("why is the link down"))



def config_loaders(window, web_root):
    """The collected-config readers with a model of the given context window."""
    import glob
    import os
    ns = load_symbols("_config_context_caps", "_CONFIG_SECTION_PRIORITY", "_trim_config",
                      "read_collected_config", "build_all_collected_configs")
    ns.update({
        "os": os, "glob": glob, "WEB_ROOT": str(web_root),
        "AI_MODEL": "model", "AI_PROVIDER": "nvidia",
        "_context_override_for_model": lambda model: None,
        "_context_model_window": lambda model, **kwargs: window,
    })
    return ns


def nvue_config(interfaces=400):
    """Sections in the order `nv config show -o commands` prints them."""
    lines = ["nv set bridge domain br_default vlan 10"]
    lines += ["nv set interface swp%d link state up" % i for i in range(1, interfaces + 1)]
    lines += ["nv set router bgp autonomous-system 65101",
              "nv set system hostname border-01",
              "nv set vrf default router bgp neighbor swp51 remote-as external",
              "nv set vrf tenant1 router bgp address-family ipv4-unicast redistribute connected"]
    return "\n".join(lines) + "\n"


class CollectedConfigContextTests(unittest.TestCase):
    def write_configs(self, root, names, config):
        configs = Path(root) / "configs"
        configs.mkdir()
        for name in names:
            (configs / (name + ".txt")).write_text(config, encoding="utf-8")

    def test_a_large_window_model_reads_the_whole_config(self):
        config = nvue_config()
        self.assertGreater(len(config), 15000)
        with tempfile.TemporaryDirectory() as tmp:
            self.write_configs(tmp, ["border-01"], config)
            text = config_loaders(1_000_000, tmp)["read_collected_config"]("border-01")
        self.assertIn("nv set vrf tenant1 router bgp", text)
        self.assertIn("nv set interface swp400 link state up", text)
        self.assertNotIn("omitted", text)

    def test_a_config_that_does_not_fit_keeps_routing_before_interfaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.write_configs(tmp, ["border-01"], nvue_config())
            text = config_loaders(32_000, tmp)["read_collected_config"]("border-01")
        # The routing and VRF lines stand at the end of the file; cutting the
        # tail used to remove exactly them.
        self.assertIn("nv set router bgp autonomous-system 65101", text)
        self.assertIn("nv set vrf default router bgp neighbor swp51", text)
        self.assertIn("nv set vrf tenant1 router bgp", text)
        self.assertIn("lines omitted for length", text)
        self.assertNotIn("nv set interface swp400 link state up", text)
        kept = [line for line in text.splitlines() if line.startswith("nv set interface")]
        self.assertEqual(kept, sorted(kept, key=lambda line: int(re.search(r"swp(\d+)", line).group(1))))

    def test_fabric_wide_configs_carry_every_devices_routing(self):
        names = ["leaf-%02d" % i for i in range(1, 56)]
        with tempfile.TemporaryDirectory() as tmp:
            self.write_configs(tmp, names, nvue_config(interfaces=150))
            small = config_loaders(32_000, tmp)["build_all_collected_configs"]()
            large = config_loaders(1_000_000, tmp)["build_all_collected_configs"]()
        self.assertEqual(large.count("nv set vrf tenant1 router bgp"), 55)
        self.assertNotIn("omitted", large)
        # A small window still shortens, but what it keeps is the routing.
        self.assertIn("nv set vrf tenant1 router bgp", small)
        self.assertIn("lines omitted for length", small)

    def test_a_fabric_too_large_for_the_window_shortens_devices_instead_of_dropping_them(self):
        names = ["leaf-%03d" % i for i in range(1, 201)]
        with tempfile.TemporaryDirectory() as tmp:
            self.write_configs(tmp, names, nvue_config(interfaces=150))
            text = config_loaders(128_000, tmp)["build_all_collected_configs"]()
        self.assertNotIn("remaining device configs omitted", text)
        self.assertEqual(text.count("----- leaf-"), 200)
        self.assertEqual(text.count("nv set vrf tenant1 router bgp"), 200)
        self.assertLessEqual(len(text), 200000 + 500)

    def test_trim_keeps_whole_lines_within_the_limit(self):
        trim = config_loaders(32_000, "/nonexistent")["_trim_config"]
        config = nvue_config(interfaces=50)
        self.assertEqual(trim(config, len(config)), config)
        trimmed = trim(config, 600)
        body = trimmed[:trimmed.index("\n... (")]
        self.assertLessEqual(len(body), 600)
        for line in body.splitlines():
            self.assertIn(line + "\n", config)

if __name__ == "__main__":
    unittest.main()
