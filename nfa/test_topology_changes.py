#!/usr/bin/env python3
"""What changed on the map between scans (nfa/topology_changes.py)."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import topology_changes as changes

HOUR, DAY = 3600, 86400
START = 1_800_000_000          # a full hour and a full day: no bucket is cut
START -= START % DAY


def link(a, a_port, b, b_port, state="no", a_status="UP", b_status="UP"):
    return {"srcDevice": a, "srcIfName": a_port, "tgtDevice": b, "tgtIfName": b_port,
            "is_missing": state, "srcPortStatus": a_status, "tgtPortStatus": b_status}


def graph(links, nodes=None, **extra):
    names = nodes if nodes is not None else sorted({
        name for item in links for name in (item["srcDevice"], item["tgtDevice"])})
    return {"nodes": [node if isinstance(node, dict) else {"name": node} for node in names],
            "links": links, **extra}


class Scans:
    """The published file, scan after scan."""

    def __init__(self, root):
        self.path = Path(root) / "topology.js"

    def run(self, data, now):
        changes.record(data, str(self.path), now=now)
        self.path.write_text("var topologyData = " + json.dumps(data, indent=4) + ";")
        os.utime(self.path, (now, now))
        return data["changes"]


def short(event):
    if "device" in event:
        return (event["device"], event["from"], event["to"])
    return (f'{event["a"]}:{event["aPort"]}', f'{event["b"]}:{event["bPort"]}', event["from"], event["to"])


class TestTopologyChanges(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.scans = Scans(tmp.name)

    def test_the_first_scan_starts_an_empty_list(self):
        got = self.scans.run(graph([link("a", "p1", "b", "p1", "yes")]), START)
        self.assertEqual(got, {"since": START, "previous": 0, "events": []})
        # A file nobody can read, or the empty map of a new installation, is no scan.
        for text in ("", "var topologyData = {", 'var topologyData = {"links": [], "nodes": []};'):
            self.scans.path.write_text(text)
            self.assertEqual(self.scans.run(graph([link("a", "p1", "b", "p1")]), START + 60)["events"], [])

    def test_cables_and_devices_that_changed_are_listed(self):
        self.scans.run(graph([
            link("leaf-1", "swp1", "spine-1", "swp1"), link("leaf-2", "swp1", "spine-1", "swp2", "yes"),
            link("leaf-3", "swp1", "spine-1", "swp3", "no_lldp"), link("leaf-4", "swp1", "spine-1", "swp4"),
        ], ["leaf-1", "leaf-2", "leaf-3", "leaf-4", "old-1", "spine-1"]), START)
        got = self.scans.run(graph([
            # The other way round and in another case: still the same cable.
            link("Spine-1", "swp1", "LEAF-1", "swp1", "yes"), link("leaf-2", "swp1", "spine-1", "swp2"),
            link("leaf-3", "swp1", "spine-1", "swp3", "no_lldp"),
            link("leaf-4", "swp1", "spine-1", "swp4", "no", b_status="down"),
            link("leaf-1", "swp9", "leaf-5", "swp9", "fail"),
        ], ["LEAF-1", "leaf-2", {"name": "leaf-3", "unreachable": True}, "leaf-4", "leaf-5", "Spine-1"]), START + 900)
        self.assertEqual((got["since"], got["previous"]), (START, START))
        self.assertEqual([short(event) for event in got["events"]], [
            ("leaf-3", "up", "unreachable"), ("leaf-5", "", "up"), ("old-1", "up", ""),
            ("LEAF-1:swp1", "Spine-1:swp1", "ok", "missing"),
            ("leaf-4:swp1", "spine-1:swp4", "ok", "missing"),        # its port went down
            ("leaf-1:swp9", "leaf-5:swp9", "", "unexpected"),
            ("leaf-2:swp1", "spine-1:swp2", "missing", "ok"),
        ])
        self.assertEqual({event["at"] for event in got["events"]}, {START + 900})
        self.assertNotIn("dropped", got)

    def test_nothing_changed_adds_nothing_and_keeps_the_list(self):
        cable = lambda state: graph([link("a", "p1", "b", "p1", state)])
        self.scans.run(cable("no"), START)
        first = self.scans.run(cable("yes"), START + 900)
        again = self.scans.run(cable("yes"), START + 1800)
        self.assertEqual(again["events"], first["events"])
        self.assertEqual((again["since"], again["previous"]), (START, START + 900))

    def test_a_file_from_before_the_list_is_compared_at_its_own_time(self):
        old = graph([link("a", "p1", "b", "p1")], timestamp="2026-12-24 10:00")
        self.scans.path.write_text("var topologyData = " + json.dumps(old) + ";")
        os.utime(self.scans.path, (START, START))
        got = self.scans.run(graph([link("a", "p1", "b", "p1", "yes")]), START + 900)
        self.assertEqual((got["since"], got["previous"]), (START, START))
        self.assertEqual([short(event) for event in got["events"]], [("a:p1", "b:p1", "ok", "missing")])

    def test_a_week_is_kept(self):
        cable = lambda state: graph([link("a", "p1", "b", "p1", state)])
        self.scans.run(cable("no"), START)
        self.scans.run(cable("yes"), START + HOUR)
        late = self.scans.run(cable("yes"), START + 7 * DAY)
        self.assertEqual(len(late["events"]), 1)
        gone = self.scans.run(cable("yes"), START + 7 * DAY + HOUR)
        self.assertEqual(gone["events"], [])
        self.assertEqual(gone["since"], START + HOUR)

    def test_a_flapping_port_does_not_fill_the_list(self):
        now, state = START, "no"
        self.scans.run(graph([link("a", "p1", "b", "p1", state)]), now)
        for _ in range(4 * 24 * 3):                 # three days, a scan every 15 minutes
            now, state = now + 900, "yes" if state == "no" else "no"
            got = self.scans.run(graph([link("a", "p1", "b", "p1", state)]), now)
        events = got["events"]
        self.assertLess(len(events), 32)
        self.assertEqual(sum(event.get("n", 1) for event in events), 4 * 24 * 3)
        # The newest scan is exact, and every step starts where the one before ended.
        self.assertEqual((events[0]["at"], events[0].get("n")), (now, None))
        for newer, older in zip(events, events[1:]):
            self.assertEqual(newer["from"], older["to"])
            self.assertGreater(newer["at"], older["at"])

    def test_the_list_says_from_when_it_is_complete(self):
        limit = changes.MAX_EVENTS
        cables = lambda count, state: graph([link("a", f"p{i}", "b", f"p{i}", state) for i in range(count)])
        self.scans.run(cables(limit, "no"), START)
        self.scans.run(cables(limit, "yes"), START + 900)
        # Ten more changes push out ten of the older ones.
        mixed = cables(limit, "yes")
        for item in mixed["links"][:10]:
            item["is_missing"] = "no"
        got = self.scans.run(mixed, START + 1800)
        self.assertEqual(len(got["events"]), limit)
        self.assertEqual(sum(event["at"] == START + 1800 for event in got["events"]), 10)
        self.assertEqual(got["since"], START + 900)

        # One scan changes more than the list holds: what matters most stays.
        flood = graph([link("a", f"q{i}", "b", f"q{i}") for i in range(limit)]
                      + [link("a", "z1", "b", "z1", "yes"), link("a", "z2", "b", "z2", "fail")],
                      ["a", "b", {"name": "c", "unreachable": True}])
        got = self.scans.run(flood, START + 2700)
        self.assertEqual(len(got["events"]), limit)
        self.assertGreater(got["dropped"], 0)
        self.assertEqual(got["since"], START + 2700)
        self.assertEqual([short(event) for event in got["events"][:3]], [
            ("c", "", "unreachable"), ("a:z1", "b:z1", "", "missing"), ("a:z2", "b:z2", "", "unexpected")])

    def test_a_damaged_list_is_not_carried_on(self):
        good = {"at": START, "a": "a", "aPort": "p1", "b": "b", "bPort": "p1", "from": "ok", "to": "missing"}
        bad = [None, 7, {"at": "x"}, dict(good, at=START + 9 * DAY), dict(good, to="broken"),
               dict(good, a=""), dict(good, n="many"), {"at": START, "device": "a", "from": "up", "to": "ok"},
               dict(good, at=True)]
        data = graph([link("a", "p1", "b", "p1", "yes")], generatedEpoch=START + 60,
                     changes={"since": "never", "events": [good, *bad]})
        self.scans.path.write_text("var topologyData = " + json.dumps(data) + ";")
        got = self.scans.run(graph([link("a", "p1", "b", "p1", "yes")]), START + 900)
        self.assertEqual(got["events"], [good])
        # Whatever the earlier file holds, the new graph is dated and written.
        self.scans.path.write_text('var topologyData = {"nodes": [{"name": "a"}], "links": [{}]};')
        fresh = graph([link("a", "p1", "b", "p1")])
        changes.record(fresh, str(self.scans.path), now=START + 1800)
        self.assertEqual(fresh["generatedEpoch"], START + 1800)
        self.assertEqual(fresh["changes"]["events"], [])

    def test_a_clock_set_back_leaves_no_event_in_the_future(self):
        cable = lambda state: graph([link("a", "p1", "b", "p1", state)])
        self.scans.run(cable("no"), START + DAY)
        got = self.scans.run(cable("yes"), START)
        self.assertEqual((got["since"], got["previous"]), (START, START))
        self.assertEqual([event["at"] for event in got["events"]], [START])

    def test_both_generators_date_the_graph_and_keep_the_list(self):
        for script in ("generate_topology.py", "generate_topology_full.py"):
            with self.subTest(generator=script), tempfile.TemporaryDirectory() as tmp:
                root, results = Path(tmp), Path(tmp) / "lldp-results"
                results.mkdir()
                (root / "devices.yaml").write_text("devices: {192.0.2.1: leaf-a, 192.0.2.2: leaf-b}\n")
                (root / "topology.dot").write_text('graph { "leaf-a":"swp1" -- "leaf-b":"swp1"; }\n')
                capture = lambda status, peer: (
                    f"Interface: swp1, via: LLDP\n  SysName: {peer}\n  PortID: ifname swp1\n"
                    f"===PORT_STATUS_START===\nswp1 {status}\n===PORT_STATUS_END===\n")
                output = root / "topology.js"

                def run():
                    result = subprocess.run(
                        [sys.executable, str(SCRIPT_DIR / script), str(results), str(output)],
                        cwd=root, capture_output=True, text=True,
                        env={key: value for key, value in os.environ.items() if key != "NFA_LLDP_STAGE_ONLY"})
                    self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                    self.assertNotIn("[WARN] Could not compare", result.stdout)
                    return json.loads(output.read_text().split(" = ", 1)[1].rstrip(";"))

                for device, peer in (("leaf-a", "leaf-b"), ("leaf-b", "leaf-a")):
                    (results / f"{device}_lldp_result.ini").write_text(capture("UP", peer))
                first = run()
                self.assertGreater(first["generatedEpoch"], START - 3650 * DAY)
                self.assertEqual(first["changes"]["events"], [])
                (results / "leaf-b_lldp_result.ini").write_text(capture("DOWN", "leaf-a"))
                second = run()
                self.assertEqual([short(event) for event in second["changes"]["events"]],
                                 [("leaf-a:swp1", "leaf-b:swp1", "ok", "missing")])

    def test_a_staged_graph_is_compared_with_the_published_one(self):
        # check-lldp.sh writes the new graph into its private directory first.
        import generate_topology
        import generate_topology_full
        for module in (generate_topology, generate_topology_full):
            with self.subTest(generator=module.__name__), tempfile.TemporaryDirectory() as tmp:
                root, stage = Path(tmp), Path(tmp) / "stage"
                (root / "topology").mkdir()
                stage.mkdir()
                (root / "devices.yaml").write_text("devices: {192.0.2.1: leaf-a}\n")
                (root / "topology.dot").write_text("graph {}\n")
                published = graph([], ["leaf-a", "leaf-b"], generatedEpoch=START)
                (root / "topology/topology.js").write_text("var topologyData = " + json.dumps(published) + ";")
                (stage / "leaf-a_lldp_result.ini").write_text("===PORT_STATUS_START===\n===PORT_STATUS_END===\n")
                with mock.patch.object(module, "get_web_root", return_value=str(root)), \
                        mock.patch.dict(os.environ, NFA_LLDP_STAGE_ONLY="1"), contextlib.redirect_stdout(io.StringIO()):
                    module.generate_topology_file(
                        str(stage / "topology.js"), str(stage), str(root / "assets.ini"),
                        str(root / "devices.yaml"), str(root / "topology.dot"))
                got = json.loads((stage / "topology.js").read_text().split(" = ", 1)[1].rstrip(";"))
                self.assertEqual([short(event) for event in got["changes"]["events"]], [("leaf-b", "up", "")])


if __name__ == "__main__":
    unittest.main()
