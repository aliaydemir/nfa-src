#!/usr/bin/env python3
"""Wiring pages: archive retention, scoped result cards and the spelling of
the expected neighbor."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECK_LLDP = (ROOT / "nfa/check-lldp.sh").read_text(encoding="utf-8")
BASH = shutil.which("bash")


def archive_cleanup_block():
    start = CHECK_LLDP.index("# Cleanup old history files")
    return CHECK_LLDP[start:CHECK_LLDP.index("# Show timing", start)]


def gnu_tools_available():
    if not BASH:
        return False
    probe = subprocess.run(
        [BASH, "-c", 'declare -A probe && date -d "1 days ago" "+%Y-%m-%d" >/dev/null'],
        capture_output=True, check=False)
    return probe.returncode == 0


@unittest.skipUnless(gnu_tools_available(), "needs bash 4+ and GNU date")
class ArchiveRetentionTests(unittest.TestCase):
    CLEAN = "Created on 2026-01-01 00-00\n\nGood news, there are no problematic ports...\n"
    PROBLEM = ("Created on 2026-01-01 00-00\n\n===== border-02 =====\n"
               "swp10 Fail fw-01 eth1 None None DOWN\n")

    def run_cleanup(self, files):
        """files: {name: (hours_old, content)} -> names left after the cleanup."""
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "hstr"
            archive.mkdir()
            now = time.time()
            for name, (hours_old, content) in files.items():
                path = archive / name
                path.write_text(content)
                os.utime(path, (now - hours_old * 3600,) * 2)
            script = 'WEB_ROOT=%s\nNFA_PRIV=()\n%s' % (tmp, archive_cleanup_block())
            result = subprocess.run([BASH, "-c", script], capture_output=True,
                                    text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            return sorted(path.name for path in archive.iterdir())

    def day_bucket_hours(self):
        """Hours-old values that fall inside the calendar day two days ago."""
        now = time.localtime()
        since_midnight = now.tm_hour + now.tm_min / 60.0
        start = since_midnight + 24          # 00:00 yesterday
        # Two hours inside the day at both ends, so a DST change cannot
        # push a file into the neighboring day.
        return start + 22, start + 12, start + 2     # early, midday, late that day

    def test_a_day_keeps_its_problem_report_not_its_first_report(self):
        early, midday, late = self.day_bucket_hours()
        kept = self.run_cleanup({
            "Problems-a-first-clean.ini": (early, self.CLEAN),
            "Problems-b-problem.ini": (midday, self.PROBLEM),
            "Problems-c-late-clean.ini": (late, self.CLEAN),
        })
        self.assertEqual(kept, ["Problems-b-problem.ini"])

    def test_a_clean_day_still_keeps_one_report(self):
        early, midday, _ = self.day_bucket_hours()
        kept = self.run_cleanup({
            "Problems-a-first-clean.ini": (early, self.CLEAN),
            "Problems-b-clean.ini": (midday, self.CLEAN),
        })
        self.assertEqual(kept, ["Problems-a-first-clean.ini"])

    def test_the_last_24_hours_are_kept_whole(self):
        kept = self.run_cleanup({
            "Problems-recent-1.ini": (1, self.CLEAN),
            "Problems-recent-2.ini": (5, self.PROBLEM),
        })
        self.assertEqual(kept, ["Problems-recent-1.ini", "Problems-recent-2.ini"])


class ScopedResultCardTests(unittest.TestCase):
    """Verified in a browser; this pins the wiring between the two files."""

    def test_results_page_offers_every_record_to_the_scope_script(self):
        page = (ROOT / "html/lldp.html").read_text(encoding="utf-8")
        # A top-level function declaration is reachable as window.<name>.
        self.assertIn("        function nfaLLDPScopeRecords() {\n"
                      "            return allConnections.map(connection => ({", page)
        self.assertIn("status: determineLLDPStatus(connection).status", page)

    def test_scope_script_counts_records_not_rendered_rows(self):
        script = (ROOT / "html/lifecycle-scope.js").read_text(encoding="utf-8")
        body = script[script.index("function updateLLDP()"):script.index("function updateBGP()")]
        self.assertIn("window.nfaLLDPScopeRecords()", body)
        self.assertLess(body.index("window.nfaLLDPScopeRecords()"),
                        body.index("scopedRows('#lldp-data"))
        self.assertIn("metric('#total-connections', total);", body)


class NeighborSelectionTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("wiring_validator", ROOT / "nfa/lldp-validate.py")
        self.validator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.validator)

    def test_empty_report_requires_the_completion_marker_and_a_table(self):
        from io import StringIO
        from lldp_report import LLDPReportError, parse_lldp_report
        out = StringIO()
        self.validator.write_results_report(out, {"a": []}, "2026-12-14 00-10-00")
        report = out.getvalue()
        self.assertEqual(parse_lldp_report(report).rows, ())
        for broken in (report.split("#")[0], report.split("=")[0] + "# NFA LLDP complete: 0 rows",
                       report + "swp1 Pass b p b p UP"):
            with self.assertRaises(LLDPReportError):
                parse_lldp_report(broken)

    def test_ambiguous_both_directions_have_details_but_no_invented_peer(self):
        from io import StringIO
        from lldp_report import parse_lldp_report
        v = self.validator
        data = {"a": [{"interface": "swp1", "sys_name": name, "port_id": "p"}
                      for name in ["b", "c"]],
                "b": [{"interface": "p", "sys_name": "a", "port_id": "swp1"}]}
        rows = v.check_connections([v.TopologyEdge("a", "swp1", "b", "p")], data, {})
        out = StringIO()
        v.write_results_report(out, rows, "2026-12-14 00-10-00")
        report = parse_lldp_report(out.getvalue())
        self.assertEqual(report.counts.warnings, 2)
        for row, side in zip(report.rows, ["local", "remote"]):
            self.assertEqual((row.actual_device, row.actual_port), ("None", "None"))
            self.assertEqual(row.ambiguity, f"Ambiguous LLDP neighbors on {side} port: b:p, c:p")

    def test_planned_self_cable_checks_both_ends(self):
        v = self.validator
        edge = v.TopologyEdge("a", "swp1", "a", "swp2")
        for status in ("UP", "DOWN"):
            raw = [{"interface": port, "sys_name": "a", "port_id": other}
                   for port, other in (("swp1", "swp2"), ("swp2", "swp1"))]
            rows = v.check_connections([edge], {"a": raw if status == "UP" else []},
                                       {"a": {"swp1": status, "swp2": status}})
            self.assertEqual([r["Port"] for r in rows["a"]], ["swp1", "swp2"])
            self.assertEqual([r["Status"] for r in rows["a"]], ["Pass" if status == "UP" else "Fail"] * 2)

    def test_short_and_qualified_inventory_entries_keep_their_own_ports(self):
        v = self.validator
        for qualified in ("a.east.example", "a.local"):
            data = {"a": [{"interface": "swp1", "sys_name": "b", "port_id": "swp1"}],
                    qualified: [], "b": [{"interface": "swp1", "sys_name": "a", "port_id": "swp1"}]}
            edge = v.TopologyEdge("a", "swp1", "b", "swp1")
            rows = v.check_connections([edge], data, {}, managed_devices=list(data))
            self.assertEqual(rows["a"][0]["Status"], "Pass")
            self.assertFalse(rows.get(qualified))
            self.assertEqual(rows["b"][0]["Status"], "Pass")

    def test_abbreviated_plan_preserves_inventory_keys_for_scopes_and_locations(self):
        v = self.validator
        a, b = "leaf-a.east.example", "leaf-b.east.example"
        edge = v.TopologyEdge("leaf-a", "swp1", "leaf-b", "swp1")
        data = {a: [], b: [{"interface": "swp1", "sys_name": a, "port_id": "swp1"}]}
        rows = v.check_connections([edge], data, {a: {"swp1": "DOWN"}}, managed_devices=[a, b])
        self.assertEqual(set(rows), {a, b})
        self.assertEqual((rows[a][0]["Exp-Nbr"], rows[a][0]["Port-Status"]), (b, "DOWN"))
        self.assertEqual((rows[b][0]["Act-Nbr"], rows[b][0]["Status"]), (a, "Pass"))

    def test_prefixed_port_id_requires_unique_short_name_and_no_literal_match(self):
        v = self.validator
        peer = "leaf.east"
        raw = "Interface: swp1, via: LLDP\n SysName: leaf.east\n PortID: ifname leaf-swp2\n"
        for names, planned, observed, expected in [
                ([peer], [], "", "swp2"),
                ([peer, "leaf.west"], [], "", "leaf-swp2"),
                ([peer, "leaf"], [], "", "leaf-swp2"),
                ([peer], [("a", "swp1", peer, "leaf-swp2")], "", "leaf-swp2"),
                ([peer], [], "leaf-swp2 UP", "leaf-swp2")]:
            with self.subTest(names=names, planned=planned, observed=observed), \
                    tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "leaf.east_lldp_result.ini").write_text(
                    f"===PORT_STATUS_START===\n{observed}\n===PORT_STATUS_END===\n")
                resolver, _ = v.collection_resolver(tmp, names, names, planned)
                row, = v.iter_lldp_neighbors(raw, resolver=resolver)
                self.assertEqual(row.remote_port, expected)

    def test_multiple_peers_on_one_port_cannot_pass_or_choose_an_arbitrary_peer(self):
        v = self.validator
        resolver = v.DeviceNameResolver(["a", "b"])
        edge = v.TopologyEdge("a", "swp1", "b", "swp2")
        for peers in (["b", "B"], ["b", "aux"], ["aux", "b"]):
            with self.subTest(peers=peers), tempfile.TemporaryDirectory() as tmp:
                raw = {"a": [{"interface": "swp1", "sys_name": peer, "port_id": "swp2"}
                             for peer in peers]}
                row, = v.check_connections([edge], raw, {}, resolver=resolver)["a"]
                dest = Path(tmp) / "neighbors.json"
                v.write_neighbors_sidecar(str(dest), raw, resolver, "now")
                data = json.loads(dest.read_text())
                if "aux" in peers:
                    self.assertEqual((row["Status"], row["Act-Nbr"]), ("Fail", "Ambiguous"))
                    self.assertNotIn("a", data["neighbors"])
                    self.assertEqual([p["device"] for p in data["ambiguous_neighbors"]["a"]["swp1"]],
                                     ["aux", "b"])
                else:
                    self.assertEqual(row["Status"], "Pass")
                    self.assertEqual(data["neighbors"]["a"]["swp1"]["device"], "b")

    def test_incomplete_advertisement_is_preserved_without_inventing_a_port(self):
        v = self.validator
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "neighbors.json"
            v.write_neighbors_sidecar(str(destination), {"b": [{"interface": "swp1", "sys_name": "c"}]},
                                      v.DeviceNameResolver(["a", "b", "c"]), "now")
            data = json.loads(destination.read_text())
            self.assertFalse(data["neighbors"])
            self.assertEqual(data["incomplete_neighbors"]["b"]["swp1"], {"device": "c", "port": "Unknown"})


class ExpectedNeighborSpellingTests(unittest.TestCase):
    def test_expected_neighbor_is_written_in_the_canonical_spelling(self):
        source = (ROOT / "nfa/lldp-validate.py").read_text(encoding="utf-8")
        self.assertIn("'Exp-Nbr': resolver.canonical(expected_neighbor_sys_name),", source)
        self.assertNotIn("'Exp-Nbr': expected_neighbor_sys_name,", source)

    def test_resolver_maps_case_and_fqdn_variants_to_the_known_name(self):
        spec = importlib.util.spec_from_file_location(
            "wiring_topology_edges", ROOT / "nfa" / "topology_edges.py")
        module = importlib.util.module_from_spec(spec)
        # Its dataclasses look their module up in sys.modules; Python 3.11 and
        # older fail where it is not there.
        sys.modules[spec.name] = module
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(module)
        resolver = module.DeviceNameResolver(["ew-p1-spine-01", "ew-p1-leaf-02"])
        self.assertEqual(resolver.canonical("EW-P1-SPINE-01"), "ew-p1-spine-01")
        self.assertEqual(resolver.canonical("ew-p1-leaf-02.dc1.example.com"), "ew-p1-leaf-02")
        self.assertEqual(resolver.canonical("gpu-srv-01"), "gpu-srv-01")

        # LLDP combines managed hosts with both ends of every topology edge.
        # A short label on a third edge cannot merge two collected switches.
        names = ["leaf01.east.example", "leaf01.west.example", "leaf01"]
        for ordered in (names, names[::-1]):
            resolver = module.DeviceNameResolver(ordered)
            self.assertEqual([resolver.canonical(n.upper()) for n in names], names)
            for suffix in (".local", ".localdomain", ".cm.cluster"):
                self.assertEqual(resolver.canonical("LEAF01" + suffix), "leaf01")
        resolver = module.DeviceNameResolver(["leaf01", "leaf01.east.example", "leaf01.local"])
        self.assertEqual(resolver.canonical("leaf01.east.example"), "leaf01")
        self.assertEqual(resolver.canonical("leaf01.west.example"), "leaf01.west.example")
        resolver = module.DeviceNameResolver(["leaf01.east.example"])
        self.assertEqual(resolver.canonical("LEAF01"), "leaf01.east.example")
        self.assertEqual(resolver.canonical("leaf01.west.example"), "leaf01.west.example")


if __name__ == "__main__":
    unittest.main()
