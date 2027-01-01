#!/usr/bin/env python3
"""Immediate-mode optical alert: when a degradation may be called cleared.

A switch with a degrading optic next to a link-down port has a combined
alert state, and its end is announced as a green "Optical Warning Cleared" /
"Optical Critical Cleared". That recovery was decided from the number of
link-down ports alone, so it was also sent when the degraded port had merely
stopped answering, timed out or been pulled, when it went down in the run in
which another link came back, and while another port newly failed.

* The state records which ports were degraded and which were otherwise
  impaired. "Cleared" needs every degraded port healthy again and no port
  newly down, unreadable or unplugged; a degraded port stays on record until
  it is seen healthy. Anything else is the plain warning of what is left.
* An unplugged or unreadable port next to a warning forms a combined state as
  a link-down one does: the warning alerts at once and its end is a recovery,
  not a second "module is unplugged" / "diagnostics are incomplete" warning.

Shard fixtures (health per port) run through the real
check_processed_network_alerts. A fake Slack sender records deliveries offline.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from test_audit_beralert_alerts import HOST, AlertSiteTestCase, without_ports  # noqa: E402


LINK_DOWN = ("WARNING", "Optical Warning", "reports a monitored optical link is down")
UNPLUGGED = ("WARNING", "Optical Warning",
             "reports an expected optical module is unplugged")
UNREADABLE = ("WARNING", "Optical Warning",
              "reports current diagnostics are incomplete or unknown")
CRITICAL = ("CRITICAL", "Optical Critical", "reports a critical condition")


def beside(message, condition):
    """A module that is pulled is named with the link that is dark."""
    return (*message[:2], message[2] + "; an expected optical module is also unplugged") if condition == "unplugged" else message


class OpticalStateTestCase(AlertSiteTestCase):
    def setUp(self):
        super().setUp()
        # Shard era without a BER shard: the BER domain stays silent.
        (self.results / "ber-history").mkdir()

    def publish(self, **ports):
        shard_dir = self.results / "optical-history"
        shard_dir.mkdir(exist_ok=True)
        (shard_dir / f"{HOST}.json").write_text(json.dumps({
            "version": 1, "host": HOST, "history": {},
            "current": {
                f"{HOST}:{name}": {"health_status": health}
                for name, health in ports.items()
            },
        }))

    def run_once(self, _options=None, **ports):
        """One alert run: (state name, [(severity, title, text)])."""
        self.publish(**ports)
        alerts = self.immediate(**(_options or {}))
        return (
            alerts.get_alert_state(HOST, "optical_health").partition(":")[0],
            [(severity, title, without_ports(message))
             for severity, title, message in alerts.delivered],
        )

    def recorded_ports(self):
        """[degraded, otherwise impaired] ports of the persisted state."""
        state = self.checker().get_alert_state(HOST, "optical_health")
        return json.loads(state.partition(":")[2])

    def assert_never_green(self, deliveries):
        self.assertFalse(
            [item for item in deliveries if item[0] == "RECOVERED"], deliveries
        )


class DegradedPortThatDidNotRecoverTests(OpticalStateTestCase):
    """The degraded port is gone, not healthy: no recovery is announced."""

    def test_degraded_port_that_stops_answering_or_is_pulled_is_not_cleared(self):
        cases = {
            "critical, then unreadable": ("critical", "unknown", "CRITICAL+DOWN"),
            "critical, then pulled": ("critical", "unplugged", "CRITICAL+DOWN"),
            "warning, then unreadable": ("warning", "unknown", "WARNINGS+DOWN"),
            "warning, then pulled": ("warning", "unplugged", "WARNINGS+DOWN"),
        }
        for label, (degraded, afterwards, combined) in cases.items():
            with self.subTest(label):
                for state in (self.root / "alert-states").glob("*"):
                    state.unlink()
                # A twin-port module (two port rows) next to a link-down port.
                self.run_once(swp6s0="excellent", swp6s1="excellent",
                              swp10="down")
                state, _ = self.run_once(swp6s0="excellent", swp6s1=degraded,
                                         swp10="down")
                self.assertEqual(state, combined)
                self.assertEqual(self.recorded_ports(), [["swp6s1"], ["swp10"]])

                state, deliveries = self.run_once(
                    swp6s0=afterwards, swp6s1=afterwards, swp10="down"
                )
                self.assertEqual((state, deliveries), ("DOWN", [beside(LINK_DOWN, afterwards)]))
                # ... and nothing follows while the picture stays the same.
                self.assertEqual(
                    self.run_once(swp6s0=afterwards, swp6s1=afterwards,
                                  swp10="down"),
                    ("DOWN", []),
                )

    def test_degraded_port_going_down_while_another_link_returns(self):
        # The number of down links is the same before and after.
        for degraded in ("warning", "critical"):
            with self.subTest(degraded=degraded):
                for state in (self.root / "alert-states").glob("*"):
                    state.unlink()
                self.run_once(swp1=degraded, swp2="down", swp3="excellent")
                state, deliveries = self.run_once(
                    swp1="down", swp2="excellent", swp3="excellent"
                )
                self.assertEqual((state, deliveries), ("DOWN", [LINK_DOWN]))

    def test_degraded_port_missing_from_the_report_is_not_cleared(self):
        # An unexpected module that is pulled leaves no row at all.
        self.run_once(swp1="warning", swp2="down")
        state, deliveries = self.run_once(swp2="down")
        self.assertEqual((state, deliveries), ("DOWN", [LINK_DOWN]))

    def test_degraded_port_stays_on_record_until_it_is_healthy(self):
        self.run_once(swp1="warning", swp2="down", swp3="warning")
        # swp1 stops answering while swp3 keeps the warning: same state, no
        # alert, and swp1 is still recorded as degraded.
        state, deliveries = self.run_once(
            swp1="unknown", swp2="down", swp3="warning"
        )
        self.assertEqual((state, deliveries), ("WARNINGS+DOWN", []))
        self.assertEqual(self.recorded_ports(),
                         [["swp1", "swp3"], ["swp1", "swp2"]])

        state, deliveries = self.run_once(
            swp1="unknown", swp2="down", swp3="excellent"
        )
        self.assertEqual((state, deliveries), ("DOWN", [LINK_DOWN]))

    def test_recorded_port_that_recovers_later_lets_the_warning_clear(self):
        self.run_once(swp1="warning", swp2="down", swp3="warning")
        self.run_once(swp1="unknown", swp2="down", swp3="warning")
        # swp1 answers again and is healthy; swp3 still warns.
        state, deliveries = self.run_once(
            swp1="excellent", swp2="down", swp3="warning"
        )
        self.assertEqual((state, deliveries), ("WARNINGS+DOWN", []))
        self.assertEqual(self.recorded_ports(), [["swp3"], ["swp2"]])

        state, deliveries = self.run_once(
            swp1="excellent", swp2="down", swp3="excellent"
        )
        self.assertEqual(state, "DOWN")
        self.assertEqual(
            [(severity, title) for severity, title, _ in deliveries],
            [("RECOVERED", "Optical Warning Cleared")],
        )

    def test_critical_port_dying_under_a_second_critical_is_not_cleared(self):
        # Link changes under a critical are recorded without an alert, so
        # the state must remember that the port which went down was critical.
        state, deliveries = self.run_once(swp1="critical", swp2="critical")
        self.assertEqual((state, deliveries), ("CRITICAL", [CRITICAL]))
        self.assertEqual(self.recorded_ports(), [["swp1", "swp2"], []])

        state, deliveries = self.run_once(swp1="down", swp2="critical")
        self.assertEqual((state, deliveries), ("CRITICAL+DOWN", []))
        self.assertEqual(self.recorded_ports(), [["swp1", "swp2"], ["swp1"]])

        state, deliveries = self.run_once(swp1="down", swp2="excellent")
        self.assertEqual((state, deliveries), ("DOWN", [LINK_DOWN]))

    def test_warning_port_failing_under_a_second_warning_is_not_cleared(self):
        self.run_once(swp1="warning", swp2="warning")
        state, deliveries = self.run_once(swp1="unplugged", swp2="warning")
        self.assertEqual(state, "WARNINGS+UNPLUGGED")
        self.assertEqual(
            [text for _, _, text in deliveries],
            ["reports a warning condition; "
             "an expected optical module is also unplugged"],
        )
        state, deliveries = self.run_once(swp1="unplugged", swp2="excellent")
        self.assertEqual((state, deliveries), ("UNPLUGGED", [UNPLUGGED]))


class NothingElseGotWorseTests(OpticalStateTestCase):
    """A recovery is not announced in a run in which another port failed."""

    def test_cleared_warning_with_a_newly_failed_port_is_a_warning(self):
        for failure in ("unplugged", "unknown", "down"):
            with self.subTest(failure=failure):
                for state in (self.root / "alert-states").glob("*"):
                    state.unlink()
                self.run_once(swp1="warning", swp2="down", swp3="excellent")
                state, deliveries = self.run_once(
                    swp1="excellent", swp2="down", swp3=failure
                )
                self.assertEqual((state, deliveries), ("DOWN", [beside(LINK_DOWN, failure)]))

    def test_port_that_was_already_impaired_does_not_block_the_recovery(self):
        self.run_once(swp1="warning", swp2="down", swp3="unplugged",
                      swp4="unknown")
        self.assertEqual(self.recorded_ports(),
                         [["swp1"], ["swp2", "swp3", "swp4"]])
        # The unreadable port answers again; nothing new is impaired.
        state, deliveries = self.run_once(
            swp1="excellent", swp2="down", swp3="unplugged", swp4="good"
        )
        self.assertEqual(state, "DOWN")
        self.assertEqual(deliveries, [(
            "RECOVERED", "Optical Warning Cleared",
            "no longer reports a warning condition; "
            "a monitored optical link is still down; an expected optical module is still unplugged",
        )])

    def test_other_condition_changing_kind_is_not_a_recovery(self):
        # The link returned, but the warning's end leaves a module that was
        # unplugged all along and never announced behind the link-down state.
        self.run_once(swp1="warning", swp2="down", swp3="unplugged")
        state, deliveries = self.run_once(
            swp1="excellent", swp2="excellent", swp3="unplugged"
        )
        self.assertEqual((state, deliveries), ("UNPLUGGED", [UNPLUGGED]))

    def test_link_down_warning_is_delivered_with_recoveries_disabled(self):
        quiet = {"send_recovery": False}
        self.run_once(quiet, swp1="warning", swp2="down")
        # The warning port died: a warning, not a recovery, so it is sent.
        state, deliveries = self.run_once(quiet, swp1="down", swp2="down")
        self.assertEqual((state, deliveries), ("DOWN", [LINK_DOWN]))

        # A real recovery stays silent with recoveries disabled.
        self.run_once(quiet, swp1="warning", swp2="down")
        state, deliveries = self.run_once(quiet, swp1="excellent", swp2="down")
        self.assertEqual((state, deliveries), ("DOWN", []))

    def test_state_without_a_readable_port_record_is_never_cleared(self):
        for record in ("WARNINGS+DOWN:1", "WARNINGS+DOWN", "WARNINGS+DOWN:{",
                       'WARNINGS+DOWN:[["swp1"]]', "WARNINGS+DOWN:[1,2]"):
            with self.subTest(record=record):
                for state in (self.root / "alert-states").glob("*"):
                    state.unlink()
                self.checker().set_alert_state(HOST, "optical_health", record)
                state, deliveries = self.run_once(swp1="excellent", swp2="down")
                self.assertEqual((state, deliveries), ("DOWN", [LINK_DOWN]))


class PendingMeasurementTests(OpticalStateTestCase):
    def run_optical_collection(self, content):
        from test_optical_history_shards import OpticalShardAnalyzerRunTests

        worker = OpticalShardAnalyzerRunTests()
        worker.result_dir = self.results
        worker.data_dir = self.results / "optical-data"
        worker.data_dir.mkdir(exist_ok=True)
        files = {HOST: content} if content is not None else {}
        self.assertTrue(worker._run({HOST: "OK"}, files))
        return self.immediate()

    def test_a_dac_replacing_a_hot_optic_retires_the_fault_without_recovery(self):
        from test_optical_history_shards import LEAF1_FILE

        port = f"{HOST}:swp1"
        other = LEAF1_FILE.replace("swp1", "swp2").partition("\n")[2]
        hot = LEAF1_FILE.replace("31.50", "90.50")
        copper = (LEAF1_FILE.partition("Interface state: up")[0] +
                  "Interface state: up\nPassive copper cable, no diagnostics available here today\n")

        for first, grade, unknown, summary_grade in (
                (hot, "CRITICAL", 0, "CRITICAL"),
                (copper, "CRITICAL", 1, "WARNING"),
                (None, "CRITICAL", 1, None),  # same sample cannot confirm retirement
                (copper, "OK", 0, "INFO")):
            alerts = self.run_optical_collection(first + other if first else None)
            shard = json.loads((self.results / "optical-history" / f"{HOST}.json").read_text())
            self.assertEqual(port in shard.get("pending_metrics", {}), grade == "CRITICAL")
            self.assertEqual(port in shard["history"], grade == "CRITICAL")
            self.assertEqual(alerts.get_alert_state(HOST, "optical_health").partition(":")[0], grade)
            self.assertEqual([row[0] for row in alerts.delivered],
                             ["CRITICAL"] if first == hot else [])
            summary = json.loads((self.results / "summary" / "optical-summary.json").read_text())
            self.assertEqual(summary["unknown"], unknown)
            self.assertEqual(summary["collection_status"], "partial" if unknown else "complete")
            self.assertEqual([row[0] for row in self.summary(real=("optical",))],
                             [summary_grade] if summary_grade else [])

    def test_last_optic_requires_positive_copper_evidence_before_retirement(self):
        from test_optical_history_shards import LEAF1_FILE

        hot = LEAF1_FILE.replace("31.50", "90.50")
        empty = LEAF1_FILE.partition("Interface state: up")[0]
        copper = empty + "Interface state: up\nPassive copper cable\n"
        self.assertEqual(self.run_optical_collection(hot).delivered[0][0], "CRITICAL")
        for content in (empty, empty, copper + "__NFA_COLLECTION_ERROR__:OPTICAL_LINK_INVENTORY\n",
                        copper, None):
            alerts = self.run_optical_collection(content)
            self.assertTrue(alerts.get_alert_state(HOST, "optical_health").startswith("CRITICAL"))
            self.assertEqual(alerts.delivered, [])
            summary = json.loads((self.results / "summary" / "optical-summary.json").read_text())
            self.assertEqual(summary["unknown"], 1)
            self.assertEqual(summary["collection_status"], "partial")
        alerts = self.run_optical_collection(copper)
        self.assertEqual(alerts.get_alert_state(HOST, "optical_health"), "OK")
        self.assertEqual(alerts.delivered, [])
        # An unrefreshed shard is never evidence of a current replacement.
        from optical_analyzer import OpticalAnalyzer
        analyzer = OpticalAnalyzer(str(self.results), load_history=False)
        self.assertTrue(analyzer.clear_stale_shard_current(set()))
        self.assertEqual(self.checker().get_device_optical_status(HOST), "not_applicable")

    def test_last_missing_fault_rearms_after_two_confirmed_empty_cage_inventories(self):
        from test_optical_history_shards import LEAF1_FILE

        hot = LEAF1_FILE.replace("31.50", "90.50")
        other = "=== OPTICAL DIAGNOSTICS ===\n--- Interface: swp2\n"
        down = other + "Interface state: down\nNo transceiver data available\n"
        for content, grade, unknown, delivered in (
                (hot, "CRITICAL", 0, ["CRITICAL"]),
                (down, "CRITICAL", 1, []),
                (None, "CRITICAL", 1, []),  # reread the same file
                (down, "OK", 0, []),
                (hot, "CRITICAL", 0, ["CRITICAL"])):
            alerts = self.run_optical_collection(content)
            self.assertEqual(alerts.get_alert_state(HOST, "optical_health").partition(":")[0], grade)
            self.assertEqual([row[0] for row in alerts.delivered], delivered)
            summary = json.loads((self.results / "summary" / "optical-summary.json").read_text())
            self.assertEqual(summary["unknown"], unknown)
            self.assertEqual(summary["collection_status"], "partial" if unknown else "complete")

    def test_inconclusive_inventory_does_not_confirm_or_start_last_optic_retirement(self):
        from test_optical_history_shards import LEAF1_FILE

        hot = LEAF1_FILE.replace("31.50", "90.50")
        header = "=== OPTICAL DIAGNOSTICS ===\n"
        other = header + "--- Interface: swp2\n"
        down = other + "Interface state: down\nNo transceiver data available\n"
        self.run_optical_collection(hot)
        for incomplete in (header, other, other + "unrecognized module data\n",
                           other + "Interface state: up\nNo module data available\n",
                           down + "__NFA_COLLECTION_ERROR__:OPTICAL_LINK_INVENTORY\n"):
            for content in (down, incomplete, incomplete):
                alerts = self.run_optical_collection(content)
                self.assertTrue(alerts.get_alert_state(HOST, "optical_health").startswith("CRITICAL"))
                self.assertEqual(alerts.delivered, [])
                shard = json.loads((self.results / "optical-history" / f"{HOST}.json").read_text())
                self.assertIn(f"{HOST}:swp1", shard["pending_metrics"])
                self.assertFalse(shard.get("optics_retired"))
                if content == incomplete:
                    self.assertFalse(shard.get("missing_faults"))

    def pending(self, **ports):
        self.publish(swp2="excellent", **ports)
        shard = self.results / "optical-history" / f"{HOST}.json"
        payload = json.loads(shard.read_text())
        payload["pending_metrics"] = {f"{HOST}:swp1": ["temperature"]}
        if "swp1" not in ports:
            payload["missing_faults"] = [f"{HOST}:swp1"]
        shard.write_text(json.dumps(payload))
        alerts = self.immediate()
        self.assert_never_green(alerts.delivered)

    def test_unknown_then_missing_cannot_recover_before_retirement(self):
        self.pending(swp1="critical")
        self.pending(swp1="unknown")
        self.assertEqual(self.recorded_ports()[0], ["swp1"])
        self.pending()
        self.assertEqual(self.recorded_ports()[0], ["swp1"])
        self.assertEqual(self.run_once(swp2="excellent"), ("OK", []))

    def test_legacy_unknown_state_recovers_only_after_a_real_measurement(self):
        self.checker().set_alert_state(HOST, "optical_health", "WARNING_UNKNOWN")
        self.pending()
        self.assertEqual(self.recorded_ports()[0], ["swp1"])
        state, deliveries = self.run_once(swp1="excellent", swp2="excellent")
        self.assertEqual(state, "OK")
        self.assertEqual([row[0] for row in deliveries], ["RECOVERED"])
        self.assertEqual(self.run_once(swp1="excellent", swp2="excellent"), ("OK", []))


class UnpluggedAndUnreadableTests(OpticalStateTestCase):
    """A warning next to an unplugged or unreadable port behaves as it does
    next to a link-down one."""

    CONDITIONS = {
        "unplugged": ("UNPLUGGED", "WARNINGS+UNPLUGGED", UNPLUGGED,
                      "an expected optical module is {}unplugged"),
        "unknown": ("WARNING_UNKNOWN", "WARNINGS+UNKNOWN", UNREADABLE,
                    "current diagnostics are {}incomplete or unknown"),
    }

    def test_warning_next_to_the_condition_is_announced_and_cleared(self):
        for health, (plain, combined, first, text) in self.CONDITIONS.items():
            with self.subTest(health=health):
                for state in (self.root / "alert-states").glob("*"):
                    state.unlink()
                self.assertEqual(self.run_once(swp1="excellent", swp2=health),
                                 (plain, [first]))
                self.assertEqual(self.run_once(swp1="warning", swp2=health), (
                    combined, [(
                        "WARNING", "Optical Warning",
                        "reports a warning condition; " + text.format("also "),
                    )],
                ))
                self.assertEqual(self.recorded_ports(), [["swp1"], ["swp2"]])
                self.assertEqual(self.run_once(swp1="warning", swp2=health),
                                 (combined, []))
                self.assertEqual(self.run_once(swp1="excellent", swp2=health), (
                    plain, [(
                        "RECOVERED", "Optical Warning Cleared",
                        "no longer reports a warning condition; "
                        + text.format("still "),
                    )],
                ))
                self.assertEqual(
                    self.run_once(swp1="excellent", swp2="excellent"),
                    ("OK", [("RECOVERED", "Optical Recovered", "is healthy")]),
                )

    def test_critical_next_to_the_condition_is_cleared(self):
        for health, (plain, _combined, _first, text) in self.CONDITIONS.items():
            with self.subTest(health=health):
                for state in (self.root / "alert-states").glob("*"):
                    state.unlink()
                self.run_once(swp1="excellent", swp2=health)
                state, deliveries = self.run_once(swp1="critical", swp2=health)
                self.assertEqual(
                    (state, deliveries),
                    (f"CRITICAL+{health.upper()}", [(*CRITICAL[:2], CRITICAL[2] + "; " + text.format("also "))]),
                )
                self.assertEqual(self.run_once(swp1="excellent", swp2=health), (
                    plain, [(
                        "RECOVERED", "Optical Critical Cleared",
                        "no longer reports a critical condition; "
                        + text.format("still "),
                    )],
                ))

    def test_new_warning_does_not_wait_out_the_repeat_interval(self):
        throttled = {"min_interval": 30}
        for health, (plain, combined, first, _text) in self.CONDITIONS.items():
            with self.subTest(health=health):
                for state in (self.root / "alert-states").glob("*"):
                    state.unlink()
                # The condition's own alert has just been delivered.
                self.assertEqual(
                    self.run_once(throttled, swp1="excellent", swp2=health),
                    (plain, [first]),
                )
                state, deliveries = self.run_once(
                    throttled, swp1="warning", swp2=health
                )
                self.assertEqual(state, combined)
                self.assertEqual(
                    [(severity, title) for severity, title, _ in deliveries],
                    [("WARNING", "Optical Warning")],
                )

    def test_combined_states_rank_between_a_warning_and_a_critical(self):
        rank = self.checker()._state_severity_rank
        for combined in ('WARNINGS+UNPLUGGED:[["swp1"],["swp2"]]',
                         'WARNINGS+UNKNOWN:[["swp1"],["swp2"]]',
                         'WARNINGS+DOWN:[["swp1"],["swp2"]]'):
            with self.subTest(combined=combined):
                self.assertGreater(rank(combined), rank("UNPLUGGED"))
                self.assertGreater(rank(combined), rank("WARNING_UNKNOWN"))
                self.assertGreater(rank(combined), rank('WARNINGS:[["swp1"],[]]'))
                self.assertLess(rank(combined), rank('CRITICAL:[["swp1"],[]]'))
        self.assertEqual(rank('CRITICAL+UNPLUGGED:[["swp1"],["swp2"]]'),
                         rank("CRITICAL"))


class ComesAndGoesTests(OpticalStateTestCase):
    """A module at its limit sent a warning and its end by turns, up to 72 a day, and never which one it was."""

    def told(self, slack=True, **ports):
        for path in (self.root / "alert-states").glob("*"):      # ten minutes later
            if path.suffix in (".timestamp", ".attempt", ".rearmed"):
                path.write_text(str(float(path.read_text()) - 600))
            elif path.suffix == ".known":
                last, said, rows = json.loads(path.read_text())
                path.write_text(json.dumps([last - 600, said, [[*key, told if isinstance(told, (bool, str)) else told - 600, at - 600, back and back - 600]
                                                               for *key, told, at, back in rows]]))
        self.publish(**ports)
        if not slack:           # it does not take the message
            alerts = self.checker(min_interval=30)
            alerts.send_slack_message = lambda *args: False
            with contextlib.redirect_stdout(io.StringIO()):
                alerts.check_processed_network_alerts(HOST)
            return []
        return [message.replace("Processed Optical analysis ", "") for _severity, _title, message in self.immediate(min_interval=30).delivered]

    def test_a_module_at_its_limit_is_told_once(self):
        for beside, also, end in (({}, "", "is healthy"), ({"swp10": "down"}, "; a monitored optical link is also down (swp10)",
                                                          "no longer reports a {} condition; a monitored optical link is still down (swp10)")):
            for grade in ("warning", "critical"):
                with self.subTest(grade, beside=beside):
                    self.told(swp6="excellent", **beside)
                    sent = [text for turn in range(72) for text in self.told(swp6="excellent" if turn % 2 else grade, **beside)]
                    self.assertEqual(sent, [f"reports a {grade} condition: swp6 {grade}{also}"])
                    self.assertEqual([text for _ in range(8) for text in self.told(swp6="excellent", **beside)], [end.format(grade)])
                    for path in (self.root / "alert-states").iterdir():
                        path.unlink()

    def test_a_link_that_goes_dark_now_and_then_is_told_once(self):
        self.told(swp6="excellent")
        self.assertEqual([text for turn in range(72) for text in self.told(swp6="excellent" if turn % 2 else "down")],
                         ["reports a monitored optical link is down (swp6)"])

    def test_a_link_that_comes_and_goes_does_not_hide_another_one(self):
        """With swp6 down for ten minutes in every fifty, swp7 went dark for good and nobody was told."""
        for condition, text in (("down", "reports a monitored optical link is down"), ("unplugged", "reports an expected optical module is unplugged")):
            with self.subTest(condition):
                self.told(swp6="excellent", swp7="good")
                sent = [told for turn in range(30) for told in self.told(swp6="excellent" if turn % 5 else condition, swp7="good")]
                self.assertEqual(sent, [f"{text} (swp6)", "is healthy", f"{text} (swp6)"])
                self.assertEqual([self.told(swp6="excellent", swp7=condition) for _ in range(8)], [[f"{text} (swp7)"], *[[]] * 7])
                # Beside one that is still dark the state was told, as in every version
                self.assertEqual([self.told(swp6=condition, swp7=condition) for _ in range(4)], [[]] * 4)
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_a_message_that_slack_does_not_take_is_sent_again(self):
        """In the next scan the link was one that had been there before, and nobody was told."""
        # Nor does a link that nobody was told of stand for another one
        for dark in ("swp7", "swp8"):
            with self.subTest(dark):
                good = dict(swp6="excellent", swp7="good", swp8="good")
                self.told(**good)
                for turn in range(14):
                    self.told(**good if turn % 5 else {**good, "swp6": "down"})
                self.told(slack=False, **{**good, "swp7": "down"})
                self.assertEqual([self.told(**{**good, dark: "down"}) for _ in range(5)],
                                 [[f"reports a monitored optical link is down ({dark})"], *[[]] * 4])
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_a_link_that_was_dark_beside_another_is_told_when_it_is_dark_alone(self):
        """It counted as told while the other one was there, and for 70 minutes after that, which no message had said."""
        self.told(swp6="excellent", swp7="good")
        for turn in range(16):
            self.told(swp6="excellent" if turn % 5 else "down", swp7="good")
        self.assertEqual(self.told(swp6="down", swp7="down"), [])
        for good in (1, 3, 5):
            with self.subTest(good=good):
                self.assertEqual([self.told(swp6="excellent", swp7="good") for _ in range(good)], [[]] * good)
                self.assertEqual([self.told(swp6="excellent", swp7="down") for _ in range(3)],
                                 [["reports a monitored optical link is down (swp7)"] if good == 1 else [], [], []])

    def test_a_second_dark_link_is_told_when_it_has_been_dark_for_an_hour(self):
        """Beside the first one it was on the page only, for as long as both of them were dark."""
        for condition, text in (("down", "reports a monitored optical link is down"), ("unplugged", "reports an expected optical module is unplugged")):
            for updated in (False, True):
                with self.subTest(condition, updated=updated):
                    good = dict(swp6="good", swp7="good", swp8="good")
                    self.told(**good)
                    # The spines reboot one after the other: one message
                    self.assertEqual([self.told(**{**good, port: condition}) for port in ("swp6", "swp6", "swp7", "swp7", "swp8", "swp8")],
                                     [[f"{text} (swp6)"], *[[]] * 5])
                    both = {**good, "swp8": condition, "swp7": condition}
                    self.assertEqual(self.told(**both), [])
                    if updated:         # 0.1.87 wrote a word in place of the time
                        known = next((self.root / "alert-states").glob("*optical_health.known"))
                        last, said, rows = json.loads(known.read_text())
                        known.write_text(json.dumps([last, said, [[*key, told if isinstance(told, bool) else "beside", at, back] for *key, told, at, back in rows]]))
                    # An hour after swp8, which the message names first, or after the update
                    self.assertEqual([self.told(**both) for _ in range(8)],
                                     [*[[]] * 5, [f"{text} (swp7, swp8)"], [], []] if updated else [*[[]] * 3, [f"{text} (swp8, swp7)"], *[[]] * 4])
                    for path in (self.root / "alert-states").iterdir():
                        path.unlink()

    def test_the_end_of_a_critical_tells_of_the_dark_link_as_well(self):
        """Half an hour after "Critical Cleared; a monitored optical link is still down" the same was a warning of its own, and the
        critical one that came back was known and no message."""
        beside = dict(swp7="down")
        self.told(swp6="excellent", swp7="good")
        self.assertEqual([self.told(swp6="critical", swp7="good")[:1], *(self.told(swp6="critical", **beside) for _ in range(6))],
                         [["reports a critical condition: swp6 critical"], *[[]] * 6])
        end = "no longer reports a critical condition; a monitored optical link is still down (swp7)"
        self.assertEqual([self.told(swp6="excellent", **beside) for _ in range(6)], [[end], *[[]] * 5])
        self.assertEqual(self.told(swp6="critical", **beside), ["reports a critical condition: swp6 critical; a monitored optical link is also down (swp7)"])

    def test_what_is_wrong_beside_a_critical_module_is_told_when_it_has_been_there_for_an_hour(self):
        """A module at its limit stays for weeks, and nobody was told of the link that went dark beside it."""
        critical = "reports a critical condition: {}swp6 critical; a monitored optical link is also down (swp7)"
        good = dict(swp6="critical", swp7="good", swp8="good")
        self.assertEqual([self.told(**good) for _ in range(3)], [["reports a critical condition: swp6 critical"], [], []])
        dark = {**good, "swp7": "down"}
        self.assertEqual([self.told(**dark) for _ in range(9)], [*[[]] * 6, [critical.format("")], [], []])
        # It is back, and dark again beside a second critical module: that message names it, and it is told
        self.assertEqual([self.told(**good) for _ in range(9)], [[]] * 9)
        self.assertEqual([self.told(**dark) for _ in range(3)], [[]] * 3)
        self.assertEqual([self.told(**{**dark, "swp8": "critical"}) for _ in range(9)], [[critical.format("swp8 critical, ")], *[[]] * 8])

    def test_a_module_that_is_pulled_beside_a_dark_link_is_told(self):
        """A switch nearly always has a dark link, and the state was told."""
        down, pulled = "reports a monitored optical link is down (swp6)", "an expected optical module is {}unplugged (swp7)"
        self.assertEqual([self.told(swp6="down", swp7="good") for _ in range(3)], [[down], [], []])
        self.assertEqual([self.told(swp6="down", swp7="unplugged") for _ in range(9)], [[f"{down}; {pulled.format('also ')}"], *[[]] * 8])
        # The link is back: what is left was told, and its end is
        self.assertEqual([self.told(swp6="good", swp7="unplugged") for _ in range(4)], [[]] * 4)
        self.assertEqual(self.told(swp6="good", swp7="good"), ["is healthy"])
        # And a link that goes dark beside a pulled module
        self.assertEqual([self.told(swp6="good", swp7="unplugged") for _ in range(8)], [["reports " + pulled.format("")], *[[]] * 7])
        self.assertEqual([self.told(swp6="down", swp7="unplugged") for _ in range(3)], [[f"{down}; {pulled.format('also ')}"], [], []])

    def test_a_weak_port_beside_a_link_that_comes_and_goes_is_told_once(self):
        """Each time the link was back the weak one was a message again, up to 18 in 14 hours."""
        self.told(swp6="excellent", swp7="good")
        weak, dark = "reports a warning condition: swp7 warning", "a monitored optical link is {}down (swp6)"
        sent = [text for turn in range(85) for text in self.told(swp6="excellent" if turn % 5 else "down", swp7="good" if turn < 12 else "warning")]
        self.assertEqual(sent, ["reports " + dark.format(""), "is healthy", "reports " + dark.format(""), weak])
        # Another link that goes dark for good, or the weak port worse, is no return of these
        self.assertEqual([self.told(swp6="excellent", swp7="warning", swp8="down") for _ in range(4)], [[f"{weak}; a monitored optical link is also down (swp8)"], [], [], []])
        self.assertEqual(self.told(swp6="excellent", swp7="critical", swp8="down"), ["reports a critical condition: swp7 critical; a monitored optical link is also down (swp8)"])

    def test_a_second_module_is_another_fault(self):
        self.told(swp6="critical", swp7="good")
        told = [self.told(swp6="critical", swp7=grade) for grade in ("good", "good", "good", "warning", "critical", "critical", "critical", "critical")]
        self.assertEqual(told, [[], [], [], ["reports a critical condition: swp7 warning, swp6 critical"], [], [],       # one message in half an hour
                                ["reports a critical condition: swp7 critical, swp6 critical"], []])


class StateFormatTests(OpticalStateTestCase):
    def test_throttled_recovery_rearms_a_different_port(self):
        options = {"min_interval": 30}
        self.assertEqual(self.run_once(options, swp1="critical", swp2="good")[1],
                         [CRITICAL])
        self.assertFalse(self.run_once(options, swp1="good", swp2="good")[1])
        self.assertEqual(self.run_once(options, swp1="good", swp2="critical")[1],
                         [CRITICAL])
        self.assertFalse(self.run_once(options, swp1="good", swp2="critical")[1])

    def test_state_written_before_the_port_record_is_adopted_silently(self):
        # The last commit stored the bare name; the same condition must not
        # be announced again only because the record gained its ports.
        for bare, health in (("WARNINGS", "warning"), ("CRITICAL", "critical")):
            with self.subTest(bare=bare):
                (self.root / "alert-states" / f"{HOST}_optical_health.known").unlink(missing_ok=True)
                self.checker().set_alert_state(HOST, "optical_health", bare)
                state, deliveries = self.run_once(swp1=health, swp2="excellent")
                self.assertEqual((state, deliveries), (bare, []))
                self.assertEqual(self.recorded_ports(), [["swp1"], []])

    def test_ber_states_carry_no_port_record(self):
        # Only the optical domain knows its ports; the BER state stays bare.
        alerts = self.checker()
        self.assertTrue(alerts._notify_processed_health(
            HOST, "ber_health", "BER", "warnings"
        ))
        self.assertEqual(alerts.get_alert_state(HOST, "ber_health"), "WARNINGS")
        self.assertTrue(alerts._notify_processed_health(
            HOST, "ber_health", "BER", "critical"
        ))
        self.assertEqual(alerts.get_alert_state(HOST, "ber_health"), "CRITICAL")


if __name__ == "__main__":
    unittest.main()
