#!/usr/bin/env python3
"""A link between two switches that keeps flapping is a critical finding.

Seen on a fabric with real transceivers: one backend leaf-spine link flapped
20 times between two collections, 5 in the next two hours and 25 in the 7.7
hours after, and its routing session went down with it. The flaps of a port
gave 55 points at most, a WARNING, whether there were 24 in the day or 99:
the spine end was 67 with its weak receiver and the leaf end 52.75, beside
nine ports of the out-of-band leaves that servers had taken down and up 20
to 99 times.

A link is one between two switches when NFA reads the port at each of its
ends, by the design or by what LLDP heard. The flaps of such a port give up
to 80 points, a CRITICAL with no other reason from about thirty in a day or
six in the last hour. A port to a server reads as it did.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from predictive_engine import (  # noqa: E402
    DayOneAnomalyScorer,
    FeatureExtractor,
    NFASnapshot,
    NFASnapshotLoader,
    PhysicalPortSample,
    PredictiveRiskModel,
)
from predictive_engine.features import switch_link_ports  # noqa: E402
from predictive_engine.model import FLAP_POINTS_MAX, FLAP_POINTS_MAX_SWITCH_LINK  # noqa: E402

NOW = 1_796_797_920.0
HOUR = 3600.0
AGES = (9.75, 7.73, 0.0)

READ = {"leaf01:swp1s0", "leaf01:swp2s0", "leaf01:swp3s0", "spine01:swp1s0", "spine01:swp2s0", "oob01:swp1"}


def link(a_dev, a_port, b_dev, b_port):
    return {"a_dev": a_dev, "a_port": a_port, "b_dev": b_dev, "b_port": b_port}


class SwitchLinkTests(unittest.TestCase):
    def test_a_link_of_the_design_with_a_port_read_at_each_end(self):
        self.assertEqual(
            switch_link_ports([link("leaf01", "swp1s0", "spine01", "swp1s0")], [], READ),
            {"leaf01:swp1s0", "spine01:swp1s0"})

    def test_a_link_to_a_server_is_none(self):
        self.assertEqual(switch_link_ports([link("leaf01", "swp2s0", "gpu01", "eth1")], [], READ), set())

    def test_the_management_port_of_a_switch_is_none(self):
        # The out-of-band leaf reads its port; the eth0 of the spine is not a port NFA reads.
        self.assertEqual(switch_link_ports([link("oob01", "swp1", "spine01", "eth0")], [], READ), set())
        self.assertEqual(switch_link_ports([], [("oob01", "swp1", "spine01", "eth0")], READ), set())

    def test_a_link_that_only_lldp_heard(self):
        self.assertEqual(
            switch_link_ports([], [("spine01", "swp2s0", "leaf01", "swp3s0")], READ),
            {"leaf01:swp3s0", "spine01:swp2s0"})

    def test_a_neighbor_that_is_no_switch_of_this_fabric(self):
        self.assertEqual(switch_link_ports([], [("leaf01", "swp2s0", "gpu01", "swp1s0")], READ), set())

    def test_a_switch_cabled_to_itself_is_no_link_between_two(self):
        self.assertEqual(switch_link_ports([link("leaf01", "swp1s0", "leaf01", "swp2s0")], [], READ), set())

    def test_the_design_and_lldp_together(self):
        found = switch_link_ports(
            [link("leaf01", "swp1s0", "spine01", "swp1s0"), link("leaf01", "swp2s0", "gpu01", "eth1")],
            [("leaf01", "swp1s0", "spine01", "swp1s0"), ("leaf01", "swp3s0", "spine01", "swp2s0")], READ)
        self.assertEqual(found, {"leaf01:swp1s0", "spine01:swp1s0", "leaf01:swp3s0", "spine01:swp2s0"})


class LoadedSnapshotTests(unittest.TestCase):
    """What the loader makes of the files of a collection."""

    def load(self, *, dot=None, neighbors=()):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "monitor-results"
            (root / "export").mkdir(parents=True)
            ports = [("leaf01", "swp1s0"), ("leaf01", "swp2s0"), ("spine01", "swp1s0"), ("oob01", "swp1")]
            (root / "export" / "flap.json").write_text(json.dumps({"rows": [
                {"device": device, "interface": port, "flaps_1h": 0, "flaps_24h": 0, "total_transitions": 2}
                for device, port in ports]}))
            heard = dict(neighbors)
            (root / "export" / "ber.json").write_text(json.dumps({"rows": [
                {"device": device, "interface": port, "raw_ber": 1e-10, "status": "excellent",
                 "neighbor_device": heard.get((device, port), ("", ""))[0],
                 "neighbor_port": heard.get((device, port), ("", ""))[1]}
                for device, port in ports]}))
            if dot is not None:
                (Path(tmp) / "topology.dot").write_text(dot)
            return NFASnapshotLoader().load(root, now=NOW)

    def test_the_links_of_the_design(self):
        snapshot = self.load(dot="""graph "fabric" {
            "leaf01":"swp1s0" -- "spine01":"swp1s0"
            "leaf01":"swp2s0" -- "gpu01":"eth1"
            "oob01":"swp1" -- "spine01":"eth0"
        }""")
        self.assertEqual(snapshot.switch_link_ports, {"leaf01:swp1s0", "spine01:swp1s0"})

    def test_a_link_the_design_does_not_have(self):
        snapshot = self.load(
            dot='graph "fabric" { "leaf01":"swp2s0" -- "gpu01":"eth1" }',
            neighbors={("leaf01", "swp1s0"): ("spine01", "swp1s0"), ("leaf01", "swp2s0"): ("gpu01", "eth1"),
                       ("oob01", "swp1"): ("spine01", "eth0")})
        self.assertEqual(snapshot.switch_link_ports, {"leaf01:swp1s0", "spine01:swp1s0"})

    def test_no_design_at_all(self):
        snapshot = self.load(neighbors={("spine01", "swp1s0"): ("leaf01", "swp1s0")})
        self.assertEqual(snapshot.switch_link_ports, {"leaf01:swp1s0", "spine01:swp1s0"})

    def test_a_fabric_with_no_link_known(self):
        self.assertEqual(self.load().switch_link_ports, set())

    def test_the_port_is_told_which_it_is(self):
        snapshot = self.load(dot='graph "fabric" { "leaf01":"swp1s0" -- "spine01":"swp1s0" }')
        told = {features.entity_key: features.context["switch_link"]
                for features in FeatureExtractor().extract_physical(snapshot)}
        self.assertEqual(told, {"leaf01:swp1s0": True, "spine01:swp1s0": True,
                                "leaf01:swp2s0": False, "oob01:swp1": False})


def snapshot_of(flaps, *, switch_link, device="leaf01", **port1):
    """Eight ports of one switch; the first flapped ``flaps`` = (in the last hour, in the day)."""
    snapshot = NFASnapshot(timestamp=NOW)
    for number in range(1, 9):
        name = f"swp{number}s0"
        snapshot.physical[f"{device}:{name}"] = [
            PhysicalPortSample(**{
                "device": device, "port": name, "timestamp": NOW - age * HOUR,
                "rx_power_dbm": 2.40, "tx_power_dbm": 2.10, "bias_current_ma": 105.0,
                "temperature_c": 48.0, "link_margin_db": 7.9, "raw_ber": 1e-10, "effective_ber": 15e-255,
                "health_status": "excellent", "ber_grade": "excellent",
                **({"flaps_1h": flaps[0], "flaps_24h": flaps[1], **port1} if number == 1 else {}),
            })
            for age in AGES
        ]
    if switch_link:
        snapshot.switch_link_ports = {f"{device}:swp1s0"}
    return snapshot


class FlapPointsTests(unittest.TestCase):
    """The points of the first tier, which no trained model moves."""

    def points(self, flaps, *, switch_link):
        features = FeatureExtractor().extract_physical(snapshot_of(flaps, switch_link=switch_link))
        port = next(f for f in features if f.entity_key == "leaf01:swp1s0")
        return DayOneAnomalyScorer().score(port)

    def test_a_port_to_a_server_stops_at_55(self):
        for flaps in ((0, 24), (1, 50), (0, 99), (9, 99)):
            with self.subTest(flaps=flaps):
                assessment = self.points(flaps, switch_link=False)
                self.assertEqual(assessment.score, FLAP_POINTS_MAX)
                self.assertEqual(assessment.reasons, [f"link carrier instability ({flaps[0]} flaps/1h, {flaps[1]}/24h)"])

    def test_a_link_between_two_switches_goes_on_to_80(self):
        for flaps, points in (((0, 20), 45.0), ((0, 24), 55.0), ((0, 30), 70.0), ((0, 32), 75.0),
                              ((0, 33), 77.5), ((1, 28), 76.0), ((1, 50), 80.0), ((0, 99), 80.0),
                              ((5, 5), 62.5), ((6, 6), 76.0), ((9, 99), 80.0)):
            with self.subTest(flaps=flaps):
                assessment = self.points(flaps, switch_link=True)
                self.assertEqual(assessment.score, points)
                self.assertEqual(
                    assessment.reasons,
                    [f"link carrier instability ({flaps[0]} flaps/1h, {flaps[1]}/24h, between two switches)"])
        self.assertEqual(self.points((1, 50), switch_link=True).score, FLAP_POINTS_MAX_SWITCH_LINK)

    def test_a_few_flaps_read_alike_on_both(self):
        for flaps, points in (((0, 3), 2.5), ((1, 4), 16.0), ((0, 4), 5.0), ((3, 4), 32.0)):
            with self.subTest(flaps=flaps):
                self.assertEqual(self.points(flaps, switch_link=False).score, points)
                self.assertEqual(self.points(flaps, switch_link=True).score, points)

    def test_a_port_that_did_not_flap_says_nothing_of_its_link(self):
        for switch_link in (False, True):
            with self.subTest(switch_link=switch_link):
                assessment = self.points((0, 2), switch_link=switch_link)
                self.assertEqual(assessment.score, 0.0)
                self.assertEqual(assessment.reasons, ["optical, BER, and link stability metrics nominal"])


class PredictedSeverityTests(unittest.TestCase):
    """The same through the model."""

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def signal(self, flaps, *, switch_link, **port1):
        features = self.extractor.extract_all(snapshot_of(flaps, switch_link=switch_link, **port1))
        return {signal.port: signal for signal in self.model.predict_features(features)}["swp1s0"]

    def test_the_link_as_the_fabric_had_it(self):
        leaf_end = self.signal((1, 49), switch_link=True)
        self.assertEqual(leaf_end.severity, "CRITICAL", leaf_end.risk_score)
        self.assertEqual(leaf_end.top_reasons, ["link carrier instability (1 flaps/1h, 49/24h, between two switches)"])
        self.assertGreaterEqual(leaf_end.risk_score, 74.0)
        # The spine end received 3 dB less than the other ports of its switch.
        spine_end = self.signal((1, 50), switch_link=True, rx_power_dbm=-0.60)
        self.assertEqual(spine_end.severity, "CRITICAL", spine_end.risk_score)
        self.assertIn("link carrier instability (1 flaps/1h, 50/24h, between two switches)", spine_end.top_reasons)
        self.assertGreater(spine_end.risk_score, leaf_end.risk_score)

    def test_as_it_was_read_before(self):
        before = self.signal((1, 49), switch_link=False)
        self.assertEqual(before.severity, "WARNING")
        self.assertEqual(before.risk_score, 52.75)

    def test_a_port_a_server_took_down_all_day_stays_a_warning(self):
        for flaps in ((0, 20), (0, 26), (0, 99), (3, 99)):
            with self.subTest(flaps=flaps):
                signal = self.signal(flaps, switch_link=False)
                self.assertEqual(signal.severity, "WARNING", signal.risk_score)
                self.assertEqual(signal.top_reasons, [f"link carrier instability ({flaps[0]} flaps/1h, {flaps[1]}/24h)"])

    def test_a_warning_has_two_to_three_days(self):
        """A link with thirty flaps in a day stood as a warning with "24h" below the card "Warning Risk (48-72h)"."""
        for flaps, switch_link in (((0, 5), True), ((0, 20), True), ((0, 30), True), ((5, 5), True), ((0, 99), False), ((5, 5), False)):
            with self.subTest(flaps=flaps, switch_link=switch_link):
                signal = self.signal(flaps, switch_link=switch_link)
                self.assertEqual(signal.severity, "WARNING", signal.risk_score)
                self.assertGreaterEqual(signal.horizon_hours, 48)
        self.assertEqual(self.signal((6, 6), switch_link=True).horizon_hours, 24)

    def test_a_switch_link_that_flapped_twenty_times_is_a_warning(self):
        signal = self.signal((0, 20), switch_link=True)
        self.assertEqual(signal.severity, "WARNING", signal.risk_score)
        self.assertEqual(signal.risk_score, self.signal((0, 20), switch_link=False).risk_score)

    def test_thirty_three_in_a_day_or_six_in_the_last_hour_are_critical(self):
        for flaps in ((0, 33), (1, 28), (6, 6), (0, 60)):
            with self.subTest(flaps=flaps):
                signal = self.signal(flaps, switch_link=True)
                self.assertEqual(signal.severity, "CRITICAL", signal.risk_score)

    def test_a_switch_link_that_flapped_a_few_times_is_no_finding(self):
        for flaps in ((0, 3), (1, 4), (0, 4)):
            with self.subTest(flaps=flaps):
                signal = self.signal(flaps, switch_link=True)
                self.assertEqual(signal.severity, "INFO", signal.risk_score)
                self.assertEqual(signal.risk_score, self.signal(flaps, switch_link=False).risk_score)


if __name__ == "__main__":
    unittest.main()
