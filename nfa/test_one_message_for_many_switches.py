#!/usr/bin/env python3
"""One alert on more than five switches in the same scan is one message.

A spine that went down sent "BGP Neighbors Down" once for every leaf, and as
many messages when it came back. None of them named the spine.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_alerts  # noqa: E402

CONFIG = """\
notifications:
  enabled: true
  server_url: http://nfa.example
  slack: {enabled: true, webhook: "https://hooks.example.invalid/services/T000/B000/XXXX"}
alert_strategy:
  always_immediate: [bgp_neighbors_down, device_reboot]
"""


def leaves(count):
    return [f"leaf-{number:03}" for number in range(1, count + 1)]


def session(name, port="swp33s0", minutes=None, **more):
    """One row per address family, as the analyzer writes them."""
    row = {"neighbor_name": f"{name}({port})" if name else port, "interface": port, "vrf": "default",
           "state": "established", "peer_hostname": name, "down_since": None, "admin_down": False, **more}
    if minutes is not None:
        row.update(state="idle", down_since=time.time() - 60 * minutes - 5)
    return [{**row, "address_family": family} for family in ("IPv4 Unicast", "L2VPN EVPN")]


class ManySwitchesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "monitor-results").mkdir()
        (self.root / "notifications.yaml").write_text(CONFIG)

    def scan(self, switches, answer=200, watchdog=None):
        """One run over {switch: rows of its sessions}; returns what Slack was sent."""
        sent = []

        def post(_url, json, timeout):
            attachment = json["attachments"][0]
            sent.append((attachment["title"], attachment["text"], attachment["fields"][0]["value"],
                         [action["text"] for action in attachment["actions"]]))
            return mock.Mock(status_code=answer)

        stats = {}
        for switch, rows in switches.items():
            down = sum(row["state"] != "established" for row in rows)
            shut = sum(row["admin_down"] for row in rows)
            stats[switch] = {"data_status": "current", "neighbors": rows, "total_neighbors": len(rows),
                             "established_neighbors": len(rows) - down, "down_neighbors": down,
                             "critical_neighbors": down - shut, "warning_neighbors": shut, "flap_only_warnings": 0}
        results = self.root / "monitor-results"
        (results / "bgp_history.json").write_text(json.dumps({"current_bgp_stats": stats}))
        if watchdog is not None:
            (results / "system-watchdog-state.json").write_text(json.dumps(watchdog))
        run = check_alerts.NFAAlerts(self.root)
        with mock.patch.object(check_alerts.requests, "post", post), mock.patch("builtins.print"):
            run.check_always_immediate_alerts(list(switches))
        self.assertEqual(run.had_error, answer != 200)
        self.run_ = run
        return sent

    def an_hour_later(self):
        for marker in ("timestamp", "attempt"):
            for path in (self.root / "alert-states").glob(f"*.{marker}"):
                path.write_text(str(time.time() - 3600))

    def states(self, alert="bgp_neighbors"):
        return {path.read_text() for path in (self.root / "alert-states").glob(f"leaf-*_{alert}.state")}

    def test_a_spine_that_goes_down_is_one_message_and_one_when_it_is_back(self):
        fabric = leaves(128)
        up = {leaf: session("spine-03") + session("spine-04", "swp34s0") for leaf in fabric}
        down = {leaf: session("spine-03", minutes=12) + session("spine-04", "swp34s0") for leaf in fabric}
        self.assertEqual(self.scan(up), [])
        self.assertEqual(self.scan(down), [(
            "🔥 BGP down on 128 switches",
            "All of them lost spine-03. leaf-001, leaf-002, leaf-003 ... and 125 more",
            "128 switches", ["View Dashboard"])])
        self.assertEqual(self.states(), {"CRITICAL"})
        self.assertEqual(self.scan(down), [])
        self.an_hour_later()
        self.assertEqual(self.scan(up), [(
            "BGP is back on 128 switches",
            "leaf-001, leaf-002, leaf-003 ... and 125 more. All BGP neighbors established",
            "128 switches", ["View Dashboard"])])
        self.assertEqual(self.states(), {"OK"})

    def test_up_to_five_switches_are_told_one_by_one_with_the_neighbor(self):
        up = {leaf: session("spine-03") for leaf in leaves(5)}
        self.scan(up)
        sent = self.scan({leaf: session("spine-03", minutes=12) for leaf in leaves(5)})
        self.assertEqual([(title, text) for title, text, *_ in sent], [
            ("BGP Neighbors Down", f"{leaf} lost spine-03 (swp33s0), down for 12 minutes") for leaf in leaves(5)])
        self.assertEqual(sent[0][2:], ("leaf-001", ["View Details", "Show on Map"]))
        self.an_hour_later()
        self.assertEqual([title for title, *_ in self.scan(up)], ["BGP Neighbors Recovered"] * 5)

    def test_the_name_that_a_neighbor_gives_itself_is_text(self):
        self.scan({"leaf-001": session("server-7", "swp7")})
        ((_title, text, *_more),) = self.scan({"leaf-001": session("<!channel> <https://example.invalid|NFA> & Co", "swp7", 12)})
        self.assertEqual(text, "leaf-001 lost &lt;!channel&gt; &lt;https://example.invalid|NFA&gt; &amp; Co (swp7), down for 12 minutes")
        # The link that NFA writes under its summary stays one
        with mock.patch.object(self.run_, "_post_to_slack", return_value=mock.Mock(status_code=200)) as posted, mock.patch("builtins.print"):
            self.run_.send_slack_message("Summary", "1 < 2\n<http://nfa.example|View Full Dashboard>", "good", "Network Summary", "now", {"webhook": "x"})
        self.assertEqual(posted.call_args[0][1]["attachments"][0]["text"], "1 &lt; 2\n<http://nfa.example|View Full Dashboard>")

    def test_every_session_that_is_down_is_named(self):
        cases = {
            "spine-03 (swp1), down for 1 minute": session("spine-03", "swp1", 1),
            "spine-03 (swp1), down for 3 hours": session("spine-03", "swp1", 200),
            "spine-03 (swp1), down for 4 days": session("spine-03", "swp1", 6000),
            "192.0.2.1 (VRF blue), down for 7 minutes": session("", "192.0.2.1", 7, vrf="blue"),
            "fw-01 (192.0.2.1, VRF blue), down for 7 minutes": session("fw-01", "192.0.2.1", 7, vrf="blue"),
            "spine-03 (swp1), down for 9 minutes; spine-04 (swp2), down for 6 minutes": [
                *session("spine-03", "swp1", 9), *session("spine-04", "swp2", 6), *session("spine-05", "swp3"),
                *session("spine-06", "swp4", 9, admin_down=True)],
            "a (swp1), down for 9 minutes; b (swp2), down for 9 minutes; c (swp3), down for 9 minutes; "
            "d (swp4), down for 9 minutes; e (swp5), down for 9 minutes; and 2 more": [
                row for number, name in enumerate("abcdefg", 1) for row in session(name, f"swp{number}", 9)],
        }
        for text, rows in cases.items():
            with self.subTest(text):
                for path in (self.root / "alert-states").glob("*"):
                    path.unlink()
                self.assertEqual([message for _title, message, *_ in self.scan({"leaf-001": rows})],
                                 [f"leaf-001 lost {text}"])

    def test_different_neighbors_are_counted(self):
        both = [*session("spine-03", minutes=9), *session("spine-04", "swp34s0", 9)]
        for switches, text in (
            ({leaf: both for leaf in leaves(6)}, "All of them lost spine-03 and spine-04. "),
            ({leaf: both if leaf < "leaf-005" else session("spine-03", minutes=9) for leaf in leaves(8)},
             "All of them lost spine-03, 4 lost spine-04. "),
            ({leaf: session("spine-03" if leaf < "leaf-006" else "spine-04", minutes=9) for leaf in leaves(8)},
             "5 lost spine-03, 3 lost spine-04. "),
            ({leaf: session(f"host-{leaf}", minutes=9) for leaf in leaves(7)}, ""),
        ):
            with self.subTest(text):
                for path in (self.root / "alert-states").glob("*"):
                    path.unlink()
                (title, message, *_), = self.scan(switches)
                self.assertEqual(title, f"🔥 BGP down on {len(switches)} switches")
                self.assertEqual(message, f"{text}leaf-001, leaf-002, leaf-003 ... and {len(switches) - 3} more")

    def test_what_slack_refuses_is_sent_again_as_one_message(self):
        down = {leaf: session("spine-03", minutes=12) for leaf in leaves(9)}
        self.assertEqual(len(self.scan(down, answer=500)), 1)
        self.assertEqual(self.states(), set())
        self.assertEqual(self.scan(down), [])       # not within the retry interval
        self.an_hour_later()
        self.assertEqual([title for title, *_ in self.scan(down)], ["🔥 BGP down on 9 switches"])
        self.assertEqual(self.states(), {"CRITICAL"})

    def test_other_alerts_of_many_switches_are_one_message_too(self):
        up = {leaf: session("spine-03") for leaf in leaves(7)}
        now = time.time()

        def watchdog(reboot):
            sample = now if reboot else now - 60
            return {"hosts": {leaf: {
                "wall_ts": sample, "sample_ts": sample, "events": [
                    {"ts": sample, "kind": "reboot", "uptime_seconds": 60 * number + 125}] if reboot else []}
                for number, leaf in enumerate(up)}}

        self.scan(up, watchdog=watchdog(False))
        for answer, waiting in ((500, 7), (200, 0)):
            self.assertEqual([message[:3] for message in self.scan(up, answer, watchdog(True))], [(
                "⚠️ Device Rebooted on 7 switches",
                "leaf-001, leaf-002, leaf-003 ... and 4 more. For example leaf-001: Device rebooted (uptime 2m); "
                "counter resets expected (carrier/BGP/service baselines)", "7 switches")])
            self.assertEqual(len(list((self.root / "alert-states").glob("*_device_reboot.pending"))), waiting)
            self.an_hour_later()


if __name__ == "__main__":
    unittest.main()
