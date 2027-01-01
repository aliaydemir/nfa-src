#!/usr/bin/env python3
"""What a healthy network writes that was built in another way than the one NFA was developed on.

Each of these was an alarm that no repair could end, for nothing was broken.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "html"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import lldp_export  # noqa: E402
import lldp_report  # noqa: E402
from bgp_analyzer import BGPAnalyzer, BGPHealth  # noqa: E402


class AddressFamilyTests(unittest.TestCase):
    """A session that is up while the peer takes no part in one of its address families: IPv6 to a firewall that has none.

    bgpd prints "NoNeg" in the table, where the number of prefixes stands. Its JSON says "Established" up to
    5.16.0, so that the two disagreed for good, and "NoNeg" since.
    """

    ROWS = {"fw-01": "NoNeg    NoNeg fw-01", "fw-02": "(Policy) (Policy) fw-02", "fw-03": "12 (Policy) fw-03", "fw-04": "12 40 fw-04"}

    def table(self, family="IPv6 Unicast"):
        return (f"{family} Summary (VRF RED):\nBGP router identifier 10.0.0.1, local AS number 65001 vrf-id 9\n\n"
                "Neighbor        V         AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc\n"
                + "".join(f"10.1.1.{n} 4 65530 100 100 0 0 0 1d02h03m {row}\n" for n, row in enumerate(self.ROWS.values(), 1))
                + "\nTotal number of neighbors 4\n")

    def states(self, word):
        return json.dumps({"RED": {"ipv6Unicast": {"vrfName": "RED", "totalPeers": 4, "peers": {
            f"10.1.1.{n}": {"state": word if n == 1 else "Established", "peerUptimeMsec": 93780000, "msgRcvd": 100, "msgSent": 100,
                            "connectionsEstablished": 1, "connectionsDropped": 0} for n in range(1, 5)}}}})

    def test_a_family_that_the_peer_does_not_speak(self):
        for word in ("Established", "NoNeg"):
            with self.subTest(word), tempfile.TemporaryDirectory() as folder:
                analyzer = BGPAnalyzer(folder)
                for scan in range(3):
                    analyzer.update_bgp_stats("border-01", self.table(), bgp_json_data=self.states(word), captured_ns=int((1_750_000_000 + 600 * scan) * 1e9))
                stats = analyzer.current_bgp_stats["border-01"]
                self.assertEqual([(row["neighbor_ip"], row["state"], row["prefixes_received"], row["prefixes_sent"], row["description"]) for row in stats["neighbors"]],
                                 [("10.1.1.1", "established", 0, 0, "fw-01"), ("10.1.1.2", "established", 0, 0, "fw-02"),
                                  ("10.1.1.3", "established", 12, 0, "fw-03"), ("10.1.1.4", "established", 12, 40, "fw-04")])
                self.assertEqual((stats["unresolved_neighbors"], stats["down_neighbors"], stats["warning_neighbors"]), ([], 0, 0))

    def test_a_state_that_nobody_knows_stays_unknown(self):
        with tempfile.TemporaryDirectory() as folder:
            analyzer = BGPAnalyzer(folder)
            (neighbor,) = analyzer.parse_bgp_output("IPv4 Unicast Summary:\nswp1 4 65530 100 100 0 0 0 1d02h03m Sleeping 0 fw-01\n")
            self.assertIs(analyzer.assess_neighbor_health(neighbor), BGPHealth.UNKNOWN)


class CableTests(unittest.TestCase):
    def test_the_export_has_the_words_of_the_page(self):
        """The same three as in test_wiring_diagnostics.mjs."""
        def health(device, port):
            return lldp_export.classify(lldp_report.LLDPRow("leaf-01", "swp1", "No-Info", "gpu-01", "eth1", device, port, "UP"))
        self.assertEqual(health("None", "None"), ("NO INFO", "No LLDP Response Received"))
        self.assertEqual(health("Unknown", "Unknown"), ("NO INFO", "The neighbor sends no name"))
        self.assertEqual(health("gpu-01", "Unknown"), ("NO INFO", "The neighbor is the right one, its port has no interface name"))


if __name__ == "__main__":
    unittest.main()
