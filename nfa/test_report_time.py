#!/usr/bin/env python3
"""The times of the analysis reports, on the clock of the viewer.

A report is written on the server and carried the wall clock of the server,
while the start page and the pages that draw their tables in the browser show
the viewer's: one and the same run read 16:50 on the first page and 13:50 on
the next. A report now marks each of its times with the epoch, and
/css/local-time.js writes it on the clock of the viewer (test_local_time.mjs).

These tests let every report writer write its page from invented data. They
fail if a page shows a time without the mark, or does not load the script, or
if the filter of a column lists something its cells do not show.
"""

import contextlib
import copy
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import generate_hardware_html  # noqa: E402
import process_ber_data  # noqa: E402
import process_evpn_mh_data  # noqa: E402
import process_log_data  # noqa: E402
import process_pfc_ecn_data  # noqa: E402
from bgp_analyzer import BGPAnalyzer  # noqa: E402
from duplicate_analyzer import DuplicateAnalyzer  # noqa: E402
from link_flap_analyzer import LinkFlapAnalyzer  # noqa: E402
from optical_analyzer import OpticalAnalyzer  # noqa: E402
from report_time import local_time  # noqa: E402
# Imported as modules: their test classes would run a second time here
import test_bgp_timers_and_last_reset as bgp_fixture  # noqa: E402
import test_new_analysis_pages as page_fixture  # noqa: E402
from test_theme_switch_pages import GeneratedReportTests  # noqa: E402

GENERATORS = GeneratedReportTests.GENERATORS
del GeneratedReportTests

MARK = re.compile(r'<nfa-time at="(\d+)"( short)?>([^<]*)</nfa-time>')
WALL_CLOCK = re.compile(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d")
NOW = 1_796_757_003
# What table-filter.js puts into the list of a column for each of the cells.
COLUMN_FILTER = r"""
const fs = require('fs'), vm = require('vm');
const source = fs.readFileSync('html/css/table-filter.js', 'utf8');
const context = vm.createContext({});
vm.runInContext(source.slice(source.indexOf('var NON_DATA_RE'), source.indexOf('var FUNNEL_SVG')), context);
const listed = JSON.parse(fs.readFileSync(0, 'utf8')).map(({dataset, textContent, time}) => context.cellValue({cells: [{
    dataset, textContent, querySelector: name => name === 'nfa-time' && time ? {textContent: time} : null}]}, 0));
process.stdout.write(JSON.stringify(listed));
"""


@contextlib.contextmanager
def server_in(zone):
    try:
        with mock.patch.dict(os.environ, {"TZ": zone}):
            time.tzset()
            yield
    finally:
        time.tzset()


def ber_page(tmp):
    header = ("Inter-|   Receive                                                |  Transmit\n"
              " face |bytes    packets errs drop fifo frame compressed multicast|"
              "bytes    packets errs drop fifo colls carrier compressed\n")
    data = Path(tmp) / "monitor-results" / "ber-data"
    data.mkdir(parents=True)
    for cycle in (1, 2):
        counters = f"{cycle * 10**9} {cycle * 10**6} 0 0 0 0 0 0"
        (data / "leaf-a_interface_errors.txt").write_text(f"{header}  swp1: {counters} {counters}\n")
        assert process_ber_data.process_ber_data_files(str(data))
    return (data.parent / "ber-analysis.html").read_text(encoding="utf-8")


def flap_page(tmp):
    analyzer = LinkFlapAnalyzer(tmp)
    for step, transitions in enumerate((4, 14, 30, 44)):
        with mock.patch("link_flap_analyzer.time.time", return_value=NOW - 1800 + 600 * step):
            analyzer.update_carrier_transitions("leaf-a:swp1", transitions)
    target = os.path.join(tmp, "link-flap-analysis.html")
    with mock.patch("link_flap_analyzer.time.time", return_value=NOW):
        analyzer.export_flap_data_for_web(target)
    return Path(target).read_text(encoding="utf-8")


def optical_page(tmp):
    analyzer = OpticalAnalyzer(tmp, load_history=False)
    analyzer.update_optical_stats("leaf-a:swp1", (
        "Identifier : 0x19 (OSFP 8X Pluggable Transceiver)\n"
        "Module temperature : 40.00 degrees C / 104.00 degrees F\n"
        "Rcvr signal avg optical power (Channel 1) : 1.6300 mW / 2.12 dBm\n"))
    target = os.path.join(tmp, "optical-analysis.html")
    analyzer.export_optical_data_for_web(target)
    return Path(target).read_text(encoding="utf-8")


def bgp_page(tmp):
    analyzer = BGPAnalyzer(tmp)
    analyzer.update_bgp_stats("leaf-a", bgp_fixture.summary(), bgp_neighbors_data=bgp_fixture.detail(
        {"default": {"swp1": bgp_fixture.peer()}}))
    analyzer.current_bgp_stats["leaf-a"]["data_status"] = "current"
    target = os.path.join(tmp, "bgp-analysis.html")
    analyzer.export_bgp_data_for_web(target)
    return Path(target).read_text(encoding="utf-8")


def duplicate_page(tmp):
    analyzer = DuplicateAnalyzer(tmp)
    analyzer.coverage = {"expected": {"leaf-a"}, "current": {"leaf-a"}, "failures": [], "partial": False}
    record = analyzer._blank_ip("15", "100015", "192.0.2.9")
    record.update({"seq": 9, "flagged": True})
    record["authoritative_hosts"].add("leaf-a")
    analyzer.ip_dups[("100015", "192.0.2.9")] = record
    analyzer.log_events[("100015", "192.0.2.9")] = {
        "count": 1, "latest": analyzer.analysis_now - timedelta(minutes=5), "macs": set(), "vteps": set()}
    analyzer.mac_dups[("100015", "02:00:00:00:00:01")] = analyzer._blank_mac("15", "100015", "02:00:00:00:00:01")
    analyzer.apipa["leaf-a"] = {"total": 1, "per_vlan": {"15": 1}}
    analyzer._finalize()
    target = os.path.join(tmp, "duplicate-analysis.html")
    analyzer.export_html(target)
    return Path(target).read_text(encoding="utf-8")


def hardware_page(tmp):
    data = Path(tmp) / "monitor-results" / "hardware-data"
    data.mkdir(parents=True)
    (data / "leaf-a_hardware.txt").write_text("=== HARDWARE HEALTH ===\n")
    before = os.getcwd()
    os.chdir(tmp)
    try:
        with mock.patch.object(generate_hardware_html, "read_asset_snapshot",
                               return_value=({"leaf-a": "OK"}, 1.0, True)), \
                mock.patch.object(generate_hardware_html, "read_collection_outcomes", return_value=None), \
                mock.patch.object(generate_hardware_html, "is_current_collection", return_value=True):
            generate_hardware_html.generate_hardware_html()
    finally:
        os.chdir(before)
    return (data.parent / "hardware-analysis.html").read_text(encoding="utf-8")


def evpn_mh_page(_tmp):
    # The MLAG view is part of this page.
    return process_evpn_mh_data.render_report(
        [], coverage_status="current", coverage_failures={},
        generated_at=datetime.fromtimestamp(NOW, timezone.utc))


def log_page(tmp):
    # A line of a log keeps the clock of the device that wrote it.
    source = Path(tmp) / "leaf-a_logs.txt"
    source.write_text("__NFA_LOG_CLOCK__:2026-12-08T20:40:09+0000\nJOURNALCTL_PRIORITY_LOGS:\n"
                      "Dec 08 20:30:07 leaf-a agentd[1185]: ERROR: Failed to read the board data\n")
    analyzer = process_log_data.LogAnalyzer(tmp)
    assert analyzer.process_device_logs("leaf-a", str(source))
    analyzer.generate_html_report()
    return (Path(tmp) / "log-analysis.html").read_text(encoding="utf-8")


def pfc_page(_tmp):
    counters = dict.fromkeys(("ecn_marked_frames", "tx_frames", "tx_uc_buffer_discards",
                              "rx_pause_frames", "tx_pause_frames"), 0)
    record = process_pfc_ecn_data.build_port_record(
        "leaf-a", "swp1", dict(counters, tx_frames=3000, ecn_marked_frames=1),
        {"timestamp": NOW - 600, "counters": counters}, NOW)
    return process_pfc_ecn_data.render_report([record], expected_hosts=1, current_hosts=1)


def drift_page(tmp):
    config = Path(tmp) / "configs" / "Leaf1.txt"
    config.parent.mkdir()
    run = page_fixture.ConfigDriftAnalyzerTests()._run
    for step, mtu in enumerate((9216, 9000)):
        config.write_text(f"nv set interface swp1 link mtu {mtu}\n")
        run(tmp, NOW - 600 + 600 * step)
    return (Path(tmp) / "monitor-results" / "config-drift-analysis.html").read_text(encoding="utf-8")


def fabric_page(tmp):
    # Old enough for the banner that names the time of the wiring data.
    tests = page_fixture.FabricCheckAnalyzerTests
    sidecar = copy.deepcopy(tests.SIDECAR)
    sidecar["ports"]["Leaf1"]["swp49"]["autoneg"] = "on"
    sidecar["ports"]["Spine1"]["swp1"]["autoneg"] = "off"
    tests()._run(tmp, sidecar, config_lines="nv set interface swp49-50 link mtu 9000\n",
                 sidecar_age=3 * 3600 + 5)
    return (Path(tmp) / "monitor-results" / "fabric-check-analysis.html").read_text(encoding="utf-8")


def routes_page(tmp):
    # A drop, then a scan that stopped: the banner names the time of the last one.
    tests = page_fixture.RoutesAnalyzerTests()
    for step, count in enumerate((100, 40)):
        tests._snapshot(tmp, "Leaf1", count, epoch=NOW - 600 + 600 * step)
        tests._run(tmp, NOW - 600 + 600 * step)
    tests._run(tmp, NOW + 6 * 3600)
    return (Path(tmp) / "monitor-results" / "routes-analysis.html").read_text(encoding="utf-8")


WRITERS = {
    "ber_analyzer": ber_page, "bgp_analyzer": bgp_page, "duplicate_analyzer": duplicate_page,
    "generate_hardware_html": hardware_page, "link_flap_analyzer": flap_page,
    "optical_analyzer": optical_page, "process_config_drift_data": drift_page,
    "process_evpn_mh_data": evpn_mh_page, "process_fabric_check_data": fabric_page,
    "process_log_data": log_page, "process_pfc_ecn_data": pfc_page, "process_routes_data": routes_page,
}


def shown(page):
    """What a page shows: no script, no style and no attribute, and nothing of a marked time."""
    text = re.sub(r"(?s)<(script|style)\b.*?</\1>", " ", page)
    return html.unescape(re.sub(r"<[^>]*>", " ", MARK.sub(" ", text)))


class LocalTimeTests(unittest.TestCase):
    def test_a_time_keeps_the_text_of_the_server_and_carries_its_epoch(self):
        with server_in("UTC"):
            self.assertEqual(local_time(NOW), '<nfa-time at="1796757003">2026-12-08 19:10:03</nfa-time>')
            self.assertEqual(local_time(NOW + 0.9, short=True), '<nfa-time at="1796757003" short>19:10:03</nfa-time>')
        with server_in("America/New_York"):
            self.assertEqual(local_time(NOW), '<nfa-time at="1796757003">2026-12-08 14:10:03</nfa-time>')


class ReportTests(unittest.TestCase):
    """Every report, written by a server three zones away from UTC."""

    @classmethod
    def setUpClass(cls):
        cls.pages = {}
        clean = {name: value for name, value in os.environ.items()
                 if name not in ("NFA_ASSETS_FILE", "NFA_DEVICES_FILE", "NFA_COLLECTION_STATUS_FILE",
                                 "NFA_PIPELINE_ID", "MONITOR_DATA_MAX_AGE_MINUTES")}
        with mock.patch.dict(os.environ, clean, clear=True), server_in("America/New_York"), \
                contextlib.redirect_stdout(io.StringIO()):
            for name, write in WRITERS.items():
                with tempfile.TemporaryDirectory() as tmp:
                    cls.pages[name] = write(tmp)
            cls.marks = {name: [(int(at), bool(short), text, time.strftime(
                "%H:%M:%S" if short else "%Y-%m-%d %H:%M:%S", time.localtime(int(at))))
                for at, short, text in MARK.findall(page)] for name, page in cls.pages.items()}

    def test_every_report_is_covered(self):
        self.assertEqual(sorted(WRITERS), sorted(GENERATORS))

    def test_every_report_loads_the_script_once_at_its_end(self):
        versions = set()
        for name, page in self.pages.items():
            with self.subTest(report=name):
                tags = re.findall(r'<script src="/css/local-time\.js\?v=([\w-]+)"></script>\s*'
                                  r'<script src="/p2p-alias\.js"></script>', page)
                self.assertEqual((len(tags), page.count("local-time.js?v=")), (1, 1))
                # Behind the table and the rows: the script finds them complete.
                self.assertGreater(page.index("/css/local-time.js"), page.rindex("</table>"))
                versions.update(tags)
        self.assertEqual(len(versions), 1, versions)

    def test_the_time_of_a_report_is_marked(self):
        for name, page in self.pages.items():
            with self.subTest(report=name):
                headers = page.count("Last Updated: ")
                self.assertEqual(headers, 2 if name == "process_evpn_mh_data" else 1)
                self.assertEqual(page.count('Last Updated: <nfa-time at="'), headers)

    def test_a_mark_shows_the_time_of_its_epoch(self):
        for name, marks in self.marks.items():
            with self.subTest(report=name):
                self.assertTrue(marks)
                self.assertEqual([text for _at, _short, text, _expected in marks],
                                 [expected for _at, _short, _text, expected in marks])

    def test_no_time_of_the_server_is_shown_without_a_mark(self):
        for name, page in self.pages.items():
            with self.subTest(report=name):
                self.assertEqual(WALL_CLOCK.findall(shown(page)), [])

    def test_times_beside_the_header_are_marked_too(self):
        def cells(name, pattern):
            return re.findall(pattern, self.pages[name])

        self.assertRegex(self.pages["ber_analyzer"], r'<td[^>]*>\s*<nfa-time at="\d+" short>[\d:]{8}</nfa-time>')
        # One port that flapped in three intervals: the last one, then all of them.
        self.assertEqual(len(cells("link_flap_analyzer", r"last flap <nfa-time at=")), 1)
        self.assertRegex(self.pages["link_flap_analyzer"],
                         r'Recent events: <nfa-time at="%d" short>14:10:03</nfa-time> \+\d+ · <nfa-time ' % NOW)
        self.assertRegex(self.pages["process_pfc_ecn_data"],
                         r'>\s*<nfa-time at="%d">2026-12-08 14:10:03</nfa-time><small>' % NOW)
        # The column of the events and two of the devices; the sort keeps the epoch.
        self.assertEqual(len(cells("process_config_drift_data",
                                   r"<td data-sort='(\d+)'><nfa-time at=\"\1\">")), 3)
        self.assertIn('was collected at <b><nfa-time at="', self.pages["process_fabric_check_data"])
        self.assertEqual(cells("process_routes_data", r'last scan <nfa-time at="(\d+)">'), [str(NOW)])

    @unittest.skipUnless(shutil.which("node"), "node is needed for the column filter")
    def test_a_column_filter_lists_what_the_cells_show(self):
        # A cell can sort by a key nobody sees: an epoch, a rank, an age.
        names, cells = [], []
        for name, page in self.pages.items():
            for attributes, content in re.findall(r"(?s)<td([^>]* data-sort=[^>]*)>(.*?)</td>", page):
                mark = MARK.search(content)
                names.append(name)
                cells.append({
                    "dataset": {key: html.unescape(value) for key, _quote, value in
                                re.findall(r" data-(sort|filter)=(['\"])(.*?)\2", attributes)},
                    "textContent": html.unescape(re.sub(r"<[^>]*>", "", content)), "time": mark and mark.group(3)})
        result = subprocess.run(["node", "-e", COLUMN_FILTER], cwd=SCRIPT_DIR.parent, input=json.dumps(cells),
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        words = {}
        for name, cell, listed in zip(names, cells, json.loads(result.stdout)):
            shown_text = cell["textContent"].strip()
            with self.subTest(report=name, cell=shown_text, listed=listed):
                # A count that is not known sorts, and is listed, as a zero.
                self.assertTrue(listed in shown_text.replace(",", "") or (listed == "0" and shown_text in ("—", "N/A")))
            if re.search(r"[^\d.-]", listed):
                words.setdefault(name, set()).add("a time" if re.search(r"\d\d:\d\d:\d\d$", listed) else listed)
        self.assertEqual(words, {
            "ber_analyzer": {"a time", "N/A"},
            "duplicate_analyzer": {"CRITICAL", "WARNING", "HEALTHY", "5m ago"},
            "process_config_drift_data": {"a time", "N/A", "never"},
            "process_fabric_check_data": {"critical", "warning"},
            "process_pfc_ecn_data": {"a time", "leaf-a", "swp1", "ECN marking", "0.0333%", "—"},
            "process_routes_data": {"a time", "N/A"},
        })

    def test_the_bgp_details_carry_epochs_for_the_panel(self):
        page = self.pages["bgp_analyzer"]
        row = json.loads(re.search(r"const bgpRowDetails = (\{.*?\});\n", page, re.S).group(1))["0"]
        self.assertAlmostEqual(row["last_reset_at"], time.time() - 3600, delta=60)
        self.assertNotRegex(row["last_reset"], WALL_CLOCK)


if __name__ == "__main__":
    unittest.main()
