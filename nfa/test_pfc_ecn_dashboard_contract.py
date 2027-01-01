#!/usr/bin/env python3
"""Focused tests for the PFC/ECN dashboard summary contract."""

import re
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import process_pfc_ecn_data as analyzer


BASE_COUNTERS = {
    "ecn_marked_frames": 100,
    "tx_frames": 1000,
    "tx_uc_buffer_discards": 4,
    "wred_discards": 5,
    "rx_pause_frames": 200,
    "tx_pause_frames": 300,
}


class SummaryMetadataParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.summary = None

    def handle_starttag(self, _tag, attrs):
        values = dict(attrs)
        if values.get("data-analysis-summary") == "pfc-ecn":
            self.summary = values


def summary_metadata(report):
    parser = SummaryMetadataParser()
    parser.feed(report)
    parser.close()
    if parser.summary is None:
        raise AssertionError("PFC/ECN summary metadata is missing")
    return parser.summary


def card_metric(report, card_id):
    section = report.split(f'id="{card_id}"', 1)[1]
    return section.split('<div class="metric">', 1)[1].split("</div>", 1)[0]


class PfcEcnDashboardContractTests(unittest.TestCase):
    def test_billions_of_frames_break_behind_a_comma(self):
        # The column is narrow: "+5,569,917,6" stood above "94"
        self.assertEqual(analyzer._fmt_delta(5569917694), "+5,<wbr>569,<wbr>917,<wbr>694")
        self.assertEqual([analyzer._fmt_total(None), analyzer._fmt_delta(None), analyzer._fmt_total(0), analyzer._fmt_delta(0)],
                         ["&mdash;", "&mdash;", "0", "+0"])
        # The file that "Download CSV" makes has the plain number
        current = dict(BASE_COUNTERS, ecn_marked_frames=1234667, rx_pause_frames=5000200, tx_pause_frames=7000300, tx_frames=9001000)
        report = analyzer.render_report([analyzer.build_port_record(
            "leaf1", "swp1", current, {"timestamp": 1000, "counters": BASE_COUNTERS}, 1600)], expected_hosts=1, current_hosts=1)
        values = re.findall(r'data-csv-value="([^"]*)"', report)
        self.assertEqual([value.split(" / ")[0] for value in values if value.startswith("+")], ["+1,234,567", "+5,000,000", "+7,000,000"])

    def test_complete_interval_publishes_raw_numeric_metrics(self):
        current = dict(BASE_COUNTERS)
        current.update({
            "ecn_marked_frames": 110,
            "tx_frames": 1100,
            "tx_uc_buffer_discards": 5,
            "rx_pause_frames": 205,
            "tx_pause_frames": 303,
        })
        record = analyzer.build_port_record(
            "leaf1", "swp1", current,
            {"timestamp": 1000, "counters": BASE_COUNTERS}, 1010,
        )
        report = analyzer.render_report(
            [record], expected_hosts=1, current_hosts=1
        )
        summary = summary_metadata(report)

        self.assertEqual(summary["data-collection-status"], "current")
        self.assertEqual(summary["data-coverage-status"], "complete")
        self.assertEqual(summary["data-interval-status"], "complete")
        self.assertEqual(summary["data-total-ports"], "1")
        self.assertEqual(summary["data-ready-ports"], "1")
        self.assertEqual(summary["data-ecn-active-ports"], "1")
        self.assertEqual(summary["data-pfc-rx-active-ports"], "1")
        self.assertEqual(summary["data-pfc-tx-active-ports"], "1")
        self.assertEqual(summary["data-discard-ready-ports"], "1")
        self.assertEqual(summary["data-discard-active-ports"], "1")

    def test_what_is_discarded_after_a_reboot_counts(self):
        """The counters of a switch that has rebooted begin again: 5,000 packets lost since then were in no count when the counter had not been 0 before."""
        before = {**BASE_COUNTERS, "tx_uc_buffer_discards": 9000, "wred_discards": 9000}
        record = analyzer.build_port_record("leaf1", "swp1", {**BASE_COUNTERS, "tx_uc_buffer_discards": 5000, "wred_discards": 0}, {"timestamp": 1000, "counters": before}, 1010)
        self.assertEqual((record["loss_delta"], record["loss_minimum"], record["sample_status"]), (None, 5000, "analyzed"))
        quiet = analyzer.build_port_record("leaf1", "swp1", {**BASE_COUNTERS, "tx_uc_buffer_discards": 0, "wred_discards": 0}, {"timestamp": 1000, "counters": before}, 1010)
        self.assertIsNone(quiet["loss_minimum"])

    def test_a_class_that_is_not_lossless_drops_as_it_is_meant_to(self):
        """A switch without RoCE, or with one of its lossy modes: the number stands in the row, and nothing is red."""
        current = {**BASE_COUNTERS, "tx_frames": 1100, "tx_uc_buffer_discards": 12}
        for lossy, signal, active in ((False, "loss", "1"), (True, "quiet", "0")):
            record = analyzer.build_port_record("leaf1", "swp1", current, {"timestamp": 1000, "counters": BASE_COUNTERS}, 1010, lossy=lossy)
            report = analyzer.render_report([record], expected_hosts=1, current_hosts=1)
            self.assertEqual((record["signal"], record["loss_delta"], summary_metadata(report)["data-discard-active-ports"]), (signal, 8, active))
            self.assertIn(f'data-loss-active="{active}"', report)
            self.assertIn("+8", report)

    def test_reset_preserves_independent_interval_activity(self):
        current = dict(BASE_COUNTERS)
        current.update({
            "ecn_marked_frames": 120,
            "rx_pause_frames": 210,
            "tx_pause_frames": 2,
        })
        reset = analyzer.build_port_record(
            "leaf1", "swp1", current,
            {"timestamp": 1000, "counters": BASE_COUNTERS}, 1010,
        )
        self.assertEqual(reset["sample_issue"], "counter_reset")

        report = analyzer.render_report(
            [reset], expected_hosts=1, current_hosts=1
        )
        summary = summary_metadata(report)
        self.assertEqual(summary["data-ready-ports"], "1")
        self.assertEqual(summary["data-interval-status"], "partial")
        self.assertEqual(summary["data-ecn-active-ports"], "1")
        self.assertEqual(summary["data-pfc-rx-active-ports"], "1")
        self.assertEqual(summary["data-pfc-tx-active-ports"], "0")
        self.assertEqual(summary["data-discard-ready-ports"], "1")
        self.assertEqual(summary["data-discard-active-ports"], "0")
        self.assertIn('data-ecn-active="1"', report)
        self.assertIn('data-rx-active="1"', report)
        self.assertIn('data-tx-active="0"', report)
        self.assertIn('data-loss-active="0"', report)

        current.update(ecn_marked_frames=1, tx_pause_frames=313)
        record = analyzer.build_port_record(
            "leaf1", "swp1", current, {"timestamp": 1000, "counters": BASE_COUNTERS}, 1010)
        counts = analyzer.summarize_records([record], 1, 1)
        self.assertEqual(counts["pfc_rx_active_ports"], 1)
        self.assertEqual(counts["pfc_tx_active_ports"], 1)
        self.assertEqual(counts["ecn_ready_ports"], 0)
        self.assertEqual(counts["collection_status"], "partial")

    def test_partial_or_unknown_device_coverage_cannot_claim_complete_interval(self):
        record = analyzer.build_port_record(
            "leaf1", "swp1", BASE_COUNTERS,
            {"timestamp": 1000, "counters": BASE_COUNTERS}, 1010,
        )
        partial = summary_metadata(analyzer.render_report(
            [record], expected_hosts=2, current_hosts=1
        ))
        self.assertEqual(partial["data-coverage-status"], "partial")
        self.assertEqual(partial["data-interval-status"], "partial")

        unknown = summary_metadata(analyzer.render_report([record]))
        self.assertEqual(unknown["data-collection-status"], "partial")
        self.assertEqual(unknown["data-coverage-status"], "partial")
        self.assertEqual(unknown["data-interval-status"], "partial")
        self.assertNotIn("data-coverage-current", unknown)
        self.assertNotIn("data-coverage-expected", unknown)

    def test_missing_discard_counter_never_becomes_authoritative_zero(self):
        current = dict(BASE_COUNTERS)
        current["wred_discards"] = None
        record = analyzer.build_port_record(
            "leaf1", "swp1", current,
            {"timestamp": 1000, "counters": BASE_COUNTERS}, 1010,
        )
        self.assertEqual(record["sample_status"], "analyzed")
        self.assertIsNone(record["loss_delta"])
        report = analyzer.render_report([record], expected_hosts=1, current_hosts=1)
        summary = summary_metadata(report)
        self.assertEqual(summary["data-ready-ports"], "1")
        self.assertEqual(summary["data-discard-ready-ports"], "0")
        self.assertEqual(summary["data-discard-active-ports"], "0")
        self.assertEqual(card_metric(report, "loss-card"), "&mdash;")

    def test_mismatched_counter_windows_do_not_produce_an_ecn_percentage(self):
        prev = {"timestamp": 1120, "counters": dict(BASE_COUNTERS,
                tx_frames=2000, ecn_marked_frames=0),
                "counter_timestamps": {"ecn_marked_frames": 1000}}
        record = analyzer.build_port_record("leaf1", "swp1", dict(
            BASE_COUNTERS, tx_frames=2010, ecn_marked_frames=150), prev, 1240)
        self.assertIsNone(record["ecn_share_percent"])
        self.assertEqual(record["rates"]["ecn_marked_frames"], 150 / 240)

    def test_missing_wred_does_not_hide_confirmed_buffer_discard(self):
        current = dict(BASE_COUNTERS, wred_discards=None,
                       tx_uc_buffer_discards=BASE_COUNTERS["tx_uc_buffer_discards"] + 200)
        record = analyzer.build_port_record("leaf1", "swp1", current,
            {"timestamp": 1000, "counters": BASE_COUNTERS}, 1010)
        self.assertIsNone(record["loss_delta"])
        self.assertEqual(record["signal"], "loss")
        page = analyzer.render_report([record], expected_hosts=1, current_hosts=1)
        self.assertEqual(summary_metadata(page)["data-discard-active-ports"], "1")
        self.assertIn('data-loss-active="1"', page)
        self.assertIn("≥200", page)

    def test_ecn_only_fleet_never_claims_healthy_pfc_zeros(self):
        # A fleet whose ports expose ECN counters but no PFC pause counters
        # never measured PFC; the summary must say "unavailable", not "0".
        baseline = {
            "ecn_marked_frames": 100,
            "tx_frames": 1000,
            "tx_uc_buffer_discards": 4,
            "wred_discards": 5,
        }
        current = dict(baseline)
        current.update({
            "ecn_marked_frames": 110,
            "tx_frames": 1100,
            "rx_pause_frames": None,
            "tx_pause_frames": None,
        })
        record = analyzer.build_port_record(
            "leaf1", "swp1", current,
            {"timestamp": 1000, "counters": baseline}, 1010,
        )
        self.assertEqual(record["sample_status"], "analyzed")
        self.assertTrue(record["ecn_ready"])
        self.assertFalse(record["pfc_ready"])

        metrics = analyzer.summarize_records([record], 1, 1)
        self.assertEqual(metrics["ready_ports"], 1)
        self.assertEqual(metrics["ecn_ready_ports"], 1)
        self.assertEqual(metrics["pfc_ready_ports"], 0)

        report = analyzer.render_report(
            [record], expected_hosts=1, current_hosts=1
        )
        summary = summary_metadata(report)
        self.assertEqual(summary["data-ready-ports"], "1")
        self.assertEqual(summary["data-ecn-ready-ports"], "1")
        self.assertEqual(summary["data-pfc-ready-ports"], "0")
        # The PFC cards get the same unavailable em-dash the row cells use;
        # the measured ECN family renders active/ready.
        self.assertEqual(card_metric(report, "ecn-card"), "1/1")
        self.assertEqual(card_metric(report, "rx-card"), "&mdash;")
        self.assertEqual(card_metric(report, "tx-card"), "&mdash;")

    def test_a_card_has_the_colour_of_a_problem_only_when_there_is_one(self):
        quiet = {"timestamp": 1000, "counters": dict(BASE_COUNTERS)}
        for change, problems in (({}, []), ({"rx_pause_frames": 205}, ["rx"]),
                                 ({"tx_pause_frames": 303, "wred_discards": 9}, ["tx", "loss"])):
            with self.subTest(change=change):
                report = analyzer.render_report([analyzer.build_port_record(
                    "leaf1", "swp1", {**BASE_COUNTERS, **change}, quiet, 1010)], expected_hosts=1, current_hosts=1)
                self.assertEqual([card for card in ("rx", "tx", "loss")
                                  if 'id="%s-card" class="summary-card card-good"' % card not in report], problems)

    def test_independent_pause_counter_coverage(self):
        for rx, tx in [(1, None), (None, 1)]:
            with self.subTest(rx=rx, tx=tx):
                prev = {"timestamp": 5, "counters": dict.fromkeys(analyzer.COUNTER_PATHS, 0)}
                records = [
                    analyzer.build_port_record("ew-p1-leaf", f"swp{i}", {
                        "ecn_marked_frames": 3, "rx_pause_frames": r, "tx_pause_frames": t,
                    }, prev, 65)
                    for i, (r, t) in enumerate([(int(bool(rx)), int(bool(tx))), (rx, tx)], 1)
                ]
                report = analyzer.render_report(records)
                self.assertEqual(card_metric(report, "rx-card"), "2/2" if rx else "0/1")
                self.assertEqual(card_metric(report, "tx-card"), "2/2" if tx else "0/1")

    def test_measured_families_render_active_over_ready_counts(self):
        current = dict(BASE_COUNTERS)
        current.update({
            "ecn_marked_frames": 110,
            "tx_frames": 1100,
            "rx_pause_frames": 205,
            "tx_pause_frames": 303,
        })
        record = analyzer.build_port_record(
            "leaf1", "swp1", current,
            {"timestamp": 1000, "counters": BASE_COUNTERS}, 1010,
        )
        report = analyzer.render_report(
            [record], expected_hosts=1, current_hosts=1
        )
        self.assertEqual(card_metric(report, "ecn-card"), "1/1")
        self.assertEqual(card_metric(report, "rx-card"), "1/1")
        self.assertEqual(card_metric(report, "tx-card"), "1/1")

    def test_unavailable_collection_preserves_coverage_diagnostics(self):
        report = analyzer.render_report(
            [], expected_hosts=2, current_hosts=0,
            collection_unavailable=True,
        )
        summary = summary_metadata(report)
        self.assertEqual(summary["data-collection-status"], "unavailable")
        self.assertEqual(summary["data-coverage-status"], "unavailable")
        self.assertEqual(summary["data-coverage-current"], "0")
        self.assertEqual(summary["data-coverage-expected"], "2")
        self.assertEqual(summary["data-interval-status"], "unavailable")
        self.assertEqual(summary["data-discard-ready-ports"], "0")
        self.assertIn('data-collection-status="unavailable"', report)

    def test_detail_report_accepts_dashboard_filter_links(self):
        report = analyzer.render_report([])
        self.assertIn("new URLSearchParams(window.location.search)", report)
        self.assertIn("item.dataset.cardFilter === requested", report)
        self.assertIn("applyRequestedCardFilter();", report)

    def test_detail_panels_fetch_per_device_history_shards(self):
        record = analyzer.build_port_record(
            "leaf1", "swp1", BASE_COUNTERS,
            {"timestamp": 1000, "counters": BASE_COUNTERS}, 1010,
        )
        report = analyzer.render_report(
            [record], expected_hosts=1, current_hosts=1
        )
        # The browser resolves the shard URL relative to the report, which the
        # analyzer writes next to the shard directory under monitor-results/.
        # The path must come from the same constant the shard writer uses.
        self.assertIn(f"fetch('{analyzer.HISTORY_DIR_NAME}/'", report)
        self.assertIn(
            f"const PFC_DETAIL_SAMPLES = {analyzer.HISTORY_DETAIL_SAMPLES};",
            report,
        )
        # Rows must stay wired to the async panel loader: the device attribute
        # selects the shard, the port key selects the trail inside it.
        self.assertIn('data-device="leaf1"', report)
        self.assertIn('data-port-key="leaf1:swp1"', report)
        self.assertIn('onclick="togglePfcDetails(this)"', report)
        # The fabric-wide inline history blob must not come back; at scale it
        # alone made the page unloadable.
        self.assertNotIn("pfc-history-data", report)

    def test_quiet_rows_defer_and_attention_rows_render_inline(self):
        quiet = analyzer.build_port_record(
            "leaf1", "swp1", BASE_COUNTERS,
            {"timestamp": 1000, "counters": BASE_COUNTERS}, 1010,
        )
        self.assertEqual(quiet.get("signal"), "quiet")
        reset_counters = dict(BASE_COUNTERS)
        reset_counters["ecn_marked_frames"] = 1
        reset = analyzer.build_port_record(
            "leaf2", "swp2", reset_counters,
            {"timestamp": 1000, "counters": BASE_COUNTERS}, 1010,
        )
        self.assertEqual(reset["sample_issue"], "counter_reset")
        report = analyzer.render_report(
            [quiet, reset], expected_hosts=2, current_hosts=2
        )
        tbody = report.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
        deferred = report.split('id="pfc-deferred-rows">', 1)[1].split(
            "</script>", 1
        )[0]
        # Quiet rows must not cost synchronous parse/layout; rows needing
        # attention must be visible before hydration.
        self.assertNotIn('data-port-key="leaf1:swp1"', tbody)
        self.assertIn('data-port-key="leaf1:swp1"', deferred)
        self.assertIn('data-port-key="leaf2:swp2"', tbody)
        self.assertNotIn('data-port-key="leaf2:swp2"', deferred)
        # The hydrator needs the row count and the exact join sentinel.
        self.assertIn("const hydrationTotal = 1;", report)
        self.assertIn(
            f"const DEFERRED_ROW_SENTINEL = '{analyzer.DEFERRED_ROW_SENTINEL}';",
            report,
        )
        # The device dropdown is fed server-side so deferred devices appear
        # before their rows hydrate.
        device_list = report.split('id="pfc-device-list">', 1)[1].split(
            "</script>", 1
        )[0]
        self.assertIn('"leaf1"', device_list)
        self.assertIn('"leaf2"', device_list)

    def test_inline_row_cap_overflows_into_deferred_payload(self):
        counters = dict(BASE_COUNTERS)
        counters["ecn_marked_frames"] = 1
        records = []
        for index in range(analyzer.INLINE_ROW_CAP + 3):
            record = analyzer.build_port_record(
                f"leaf{index}", "swp1", counters,
                {"timestamp": 1000, "counters": BASE_COUNTERS}, 1010,
            )
            self.assertEqual(record["signal"], "counter_reset")
            records.append(record)
        report = analyzer.render_report(
            records,
            expected_hosts=len(records), current_hosts=len(records),
        )
        tbody = report.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
        self.assertEqual(tbody.count("port-row"), analyzer.INLINE_ROW_CAP)
        self.assertIn("const hydrationTotal = 3;", report)
        # Until every deferred row lands, a DOM-walking export silently
        # truncates the CSV; the button stays disabled while hydrating.
        self.assertIn("csvButton.disabled = !finished", report)


if __name__ == "__main__":
    unittest.main()
