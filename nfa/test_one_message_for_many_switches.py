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

    def scan(self, switches, answer=200, watchdog=None, brief=False):
        """One run over {switch: rows of its sessions}; returns what Slack was sent. *brief*: all that are down are in their first minutes."""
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
            silent = sum(row.get("no_prefixes", False) for row in rows)
            stats[switch] = {"data_status": "current", "neighbors": rows, "total_neighbors": len(rows),
                             "established_neighbors": len(rows) - down, "down_neighbors": down,
                             "critical_neighbors": 0 if brief else down - shut, "warning_neighbors": shut + silent + (down - shut if brief else 0), "flap_only_warnings": 0}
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

    def an_hour_later(self, named=0):
        for marker in ("timestamp", "attempt"):
            for path in (self.root / "alert-states").glob(f"*.{marker}"):
                path.write_text(str(time.time() - 3600))
        for path in (self.root / "alert-states").glob("*.known") if named else ():
            last, said, rows = json.loads(path.read_text())
            path.write_text(json.dumps([last - 3600 * named, said, [[*key, at - 3600 * named, back and back - 3600 * named]
                                                                    for *key, at, back in rows]]))

    def later(self, minutes):
        """All that is kept of the messages is older by so much."""
        for path in (self.root / "alert-states").iterdir():
            if path.suffix in (".timestamp", ".attempt", ".rearmed"):
                path.write_text(str(float(path.read_text()) - 60 * minutes))
            elif path.suffix == ".known":
                last, said, rows = json.loads(path.read_text())
                path.write_text(json.dumps([last - 60 * minutes, said, [[*key, at - 60 * minutes, back and back - 60 * minutes]
                                                                        for *key, at, back in rows]]))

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

    def test_a_neighbor_that_is_lost_later_is_told_with_the_others(self):
        """The last spine of a leaf went ten minutes after the first, and nothing was sent."""
        def leaf(*minutes, name="leaf-001"):
            return {name: [row for number, down in enumerate(minutes, 1) for row in session(f"spine-{number}", f"swp{number}", down)]}

        def lost(sent):
            return [text for _title, text, *_ in sent]
        self.assertEqual(lost(self.scan(leaf(12, None, None))), ["leaf-001 lost spine-1 (swp1), down for 12 minutes"])
        self.assertEqual(self.scan(leaf(22, 7, None)), [])          # half an hour lies between two messages
        self.an_hour_later()
        self.assertEqual(self.scan(leaf(22, 7, None), answer=500), [("BGP Neighbors Down", *lost_two[1:]) for lost_two in [
            ("", "leaf-001 lost spine-2 (swp2), down for 7 minutes; spine-1 (swp1), down for 22 minutes", "leaf-001", ["View Details", "Show on Map"])]])
        self.an_hour_later()                                        # Slack did not take it
        self.assertEqual(lost(self.scan(leaf(22, 7, None))), ["leaf-001 lost spine-2 (swp2), down for 7 minutes; spine-1 (swp1), down for 22 minutes"])
        self.an_hour_later()
        # The same ones again, one that is back, one that flaps, one down for a moment: nothing new
        for sessions in (leaf(32, 17, None), leaf(42, None, None), leaf(52, 6, None), leaf(62, 16, 2)):
            self.assertEqual(self.scan(sessions), [])
        # Back for an hour, and lost again
        self.assertEqual(self.scan(leaf(72, None, None)), [])
        self.an_hour_later(named=3)
        self.assertEqual(lost(self.scan(leaf(250, 6, None))), ["leaf-001 lost spine-2 (swp2), down for 6 minutes; spine-1 (swp1), down for 4 hours"])
        # Scans that are hours apart
        self.an_hour_later(named=5)
        self.assertEqual(self.scan(leaf(550, 306, None)), [])
        # Another outage begins with its own names
        self.an_hour_later(named=1)
        self.assertEqual(len(self.scan(leaf(None, None, None))), 1)
        self.assertEqual(lost(self.scan(leaf(None, None, 9))), ["leaf-001 lost spine-3 (swp3), down for 9 minutes"])
        self.an_hour_later()
        self.assertEqual(lost(self.scan(leaf(6, None, 49))), ["leaf-001 lost spine-1 (swp1), down for 6 minutes; spine-3 (swp3), down for 49 minutes"])

    def test_a_neighbor_that_comes_and_goes_is_told_once(self):
        """Down for two minutes at one scan, for eight at the next, and up in between."""
        def scan(minutes):
            sent = self.scan({"leaf-001": session("spine-1", "swp1", minutes) + session("spine-2", "swp2")})
            self.later(10)
            return [title for title, *_ in sent]
        self.assertEqual([scan(minutes) for minutes in (None, 8, None, 2, None, 12, 1, None, 7)], [[], ["BGP Neighbors Down"], *[[]] * 7])
        # Its end is told when it has stayed away for an hour
        self.assertEqual([scan(None) for _ in range(7)], [[]] * 5 + [["BGP Neighbors Recovered"], []])

    def test_short_drops_do_not_keep_an_outage_open(self):
        """Down for twenty minutes, then for one or two of every twenty: "BGP Neighbors Down" was the last word for days."""
        def scan(minutes):
            rows = session("spine-1", "swp1", minutes) + session("spine-2", "swp2")
            brief = minutes is not None and minutes < 5
            sent = self.scan({"leaf-001": [{**row, "health": "warning" if brief else "critical"} if row["state"] == "idle" else row for row in rows]}, brief=brief)
            self.later(10)
            return [title for title, *_ in sent]
        self.assertEqual([scan(minutes) for minutes in (8, 18, None, 8)], [["BGP Neighbors Down"], [], [], []])
        self.assertEqual([title for turn in range(12) for title in scan(None if turn % 2 else 2)], ["BGP Neighbors Recovered"])

    def test_a_session_without_prefixes_keeps_no_outage_open(self):
        """"BGP Neighbors Recovered" came when the week of the server's session was over."""
        server = session("server-7", "swp7", no_prefixes=True, no_prefixes_since=time.time() - 7200, prefixes_received=0, prefixes_before=1)[:1]
        self.assertEqual(self.scan({"leaf-001": server + session("spine-1", "swp1")}), [])
        [(_title, text, *_more)] = self.scan({"leaf-001": server + session("spine-1", "swp1", 12)})
        self.assertEqual(text, "leaf-001 lost spine-1 (swp1), down for 12 minutes. It gets no prefixes any more from server-7 (swp7), 1 before")
        self.an_hour_later()
        self.assertEqual([sent[:2] for sent in self.scan({"leaf-001": server + session("spine-1", "swp1")})], [
            ("BGP Neighbors Recovered", "All BGP neighbors established. No prefixes come from server-7 (swp7), 1 before")])

    def test_an_outage_that_an_older_version_reported_names_nobody_twice(self):
        both, more = ({"leaf-001": session("spine-1", "swp1", 90) + session("spine-2", "swp2", down)} for down in (None, 8))
        self.assertEqual(len(self.scan(both)), 1)
        (self.root / "alert-states/leaf-001_bgp_neighbors.known").unlink()
        self.an_hour_later()
        self.assertEqual([len(self.scan(switches)) for switches in (both, both, more, more)], [0, 0, 1, 0])

    def test_what_went_down_after_an_older_version_spoke_is_told(self):
        """Two spines are upgraded in one night, and NFA between them: the second one was taken for the first."""
        spines = lambda first, second: {"leaf-001": session("spine-1", "swp1", first) + session("spine-2", "swp2", second)}
        for title, *after in (("while the first comes back", spines(None, 1), spines(None, 11)), ("all are up in between, and that is not told yet", spines(None, None), spines(None, 8)),
                              ("both, one for a shorter time", spines(33, 12), spines(43, 22))):
            with self.subTest(title):
                self.assertEqual(len(self.scan(spines(12, None))), 1)
                (self.root / "alert-states/leaf-001_bgp_neighbors.known").unlink()
                sent = []
                for switches in after:
                    self.later(20)
                    sent += self.scan(switches)
                ((_title, text, *_more),) = sent
                self.assertRegex(text, "^leaf-001 lost spine-2 ")
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_a_second_spine_is_one_more_message_for_all_of_its_leaves(self):
        first, second = ({leaf: session("spine-03", minutes=50) + session("spine-04", "swp34s0", down) for leaf in leaves(9)} for down in (None, 9))
        self.scan(first)
        self.an_hour_later()
        self.assertEqual([(title, text) for title, text, *_ in self.scan(second)], [
            ("🔥 BGP down on 9 switches", "All of them lost spine-04 and spine-03. leaf-001, leaf-002, leaf-003 ... and 6 more")])
        self.an_hour_later()
        self.assertEqual(self.scan(second), [])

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
            "spine-04 (swp2), down for 6 minutes; spine-03 (swp1), down for 9 minutes": [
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
            # Three spines that nobody has built yet, and the one that is lost now
            ({leaf: [row for number, down in enumerate((9000, 9000, 9000, 6), 1) for row in session(f"spine-{number}", f"swp{number}", down)]
              for leaf in leaves(6)}, "All of them lost spine-4 and spine-1 and spine-2 (+1 more). "),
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

    def test_a_line_that_only_one_of_them_wrote_is_named(self):
        """Five switches logged a lost neighbor, the sixth a dying disk: it was in no message, and counted as told."""
        run, sent = check_alerts.NFAAlerts(self.root), []
        run.send_notification = lambda title, message, *_more: sent.append((title, message)) or True
        # Each on another port, as when a rack loses its power
        said = [*(f"bgpd[{number}]: neighbor swp{number}(spine-0{number}) Down" for number in range(5)), "smartd[812]: /dev/sda, FAILED SMART self-check",
                "switchd[9]: x", "clagd[9]: y"]
        run._held = [check_alerts._Alert("Critical System Logs", text, "CRITICAL", leaf, "system_logs", "CRITICAL", None) for leaf, text in zip(leaves(8), said)]
        run._deliver_held()
        self.assertEqual(sent, [("Critical System Logs on 8 switches", "leaf-001, leaf-002, leaf-003 ... and 5 more. For example leaf-001: bgpd[0]: neighbor swp0(spine-00) Down; "
                                 "leaf-006: smartd[812]: /dev/sda, FAILED SMART self-check; leaf-007: switchd[9]: x (+1 other)")])
        # A spine dies, and the leaves notice it in three ways
        sent.clear()
        said = [f"bgpd[{number}]: neighbor swp{number} Down {why}" for number, why in enumerate(("Interface down", "BFD down", "Hold Timer Expired") * 3)] + ["smartd[812]: FAILED"]
        run._held = [check_alerts._Alert("Critical System Logs", text, "CRITICAL", leaf, "system_logs", "CRITICAL", None) for leaf, text in zip(leaves(10), said)]
        run._deliver_held()
        self.assertIn("For example leaf-001: bgpd[0]: neighbor swp0 Down Interface down; leaf-010: smartd[812]: FAILED; ", sent[0][1])


if __name__ == "__main__":
    unittest.main()
