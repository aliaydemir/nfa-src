#!/usr/bin/env python3
"""What a healthy network writes that was built in another way than the one NFA was developed on.

Each of these was an alarm that no repair could end, for nothing was broken.
"""

import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "html"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import duplicate_analyzer  # noqa: E402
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


class MovedAddressTests(unittest.TestCase):
    """The collector sends 800 rows of the addresses that moved ten times. A leaf with 1,000 VNIs filled them
    with headings, and after a year of live migrations more than 800 have moved: partial coverage for good."""

    HEAD = "\nVNI {} #MACs (local and remote) {}\n\nFlags: N=sync-neighs, I=local-inactive, P=peer-active, X=peer-proxy\nMAC               Type   Flags Intf/Remote ES/VTEP            VLAN  Seq #'s\n"
    MAC = "00:50:56:00:{:02x}:{:02x} {}        {:<30} {:<5} {}"

    def sample(self, vnis, shell):
        """*vnis*: {VNI: [sequence of a row, ...]}; what the switch sends of it."""
        source = (Path(__file__).resolve().parent / "monitor.sh").read_text()
        function = re.search(r"(?ms)^        _dup_filter\(\) \{\n.*?^        \}\n", source)[0]
        calls = [call.replace("_nfa_run_bounded sudo vtysh", "answer") for call in re.findall(r"(?m)^ +(_dup_filter (?:MAC_MOBILITY|CONFIG) .*)$", source)]
        self.assertEqual(len(calls), 2)
        with tempfile.TemporaryDirectory() as folder:
            number, text = 0, ""
            for vni, rows in vnis.items():
                text += self.HEAD.format(vni, len(rows))
                for row in rows:
                    number += 1
                    text += self.MAC.format(number >> 8, number & 255, "local " if number % 2 else "remote", "swp1" if number % 2 else "10.0.0.9", 10 if number % 2 else "", row) + "\n"
            Path(folder, "answer").write_text(text)
            script = f'_nfa_snapshot_dir={folder}\nanswer() {{ case "$2" in "show evpn") echo "Duplicate address detection: Enable"; echo "  Detection max-moves 5, time 180";; *) cat {folder}/answer;; esac; }}\n'
            done = subprocess.run([shell, "-s"], input=script + function + "\n".join(calls) + "\n", capture_output=True, text=True, timeout=60)
            self.assertEqual(done.stderr, "")
            self.assertEqual([file.name for file in Path(folder).iterdir()], ["answer"])
            return done.stdout.splitlines()

    def test_the_rows_that_moved_most_and_no_heading_without_one(self):
        for shell in ("/bin/sh", "/bin/bash"):
            quiet = self.sample({10000 + number: ["0/0"] for number in range(1000)}, shell)
            self.assertEqual(quiet[-2:], ["__NFA_DUP_SAMPLE_META__:MAC_MOBILITY:MATCHES=0:EMITTED=0:CAP=800:TRUNCATED=NO", "__NFA_DUP_COVERAGE__:MAC_MOBILITY:OK"])
            # Another sample goes as it is
            self.assertEqual(quiet[:3], ["Duplicate address detection: Enable", "  Detection max-moves 5, time 180", "__NFA_DUP_SAMPLE_META__:CONFIG:MATCHES=2:EMITTED=2:CAP=800:TRUNCATED=NO"])
            few = self.sample({10: ["0/0", "12/3"], 20: ["0/1"], 30: ["4/31", "10/10", "9/9"]}, shell)
            self.assertEqual([line.split()[0:2] if line.startswith("VNI") else line.split()[-1] for line in few[4:-2]], [["VNI", "30"], "4/31", ["VNI", "10"], "12/3", ["VNI", "30"], "10/10"])
            many = self.sample({10: ["0/10"] * 1200, 20: ["12/11"] * 2, 30: ["0/0", "250/251"]}, shell)
            self.assertEqual(many[4:6], ["VNI 30", self.MAC.format(1204 >> 8, 1204 & 255, "remote", "10.0.0.9", "", "250/251")])
            self.assertEqual((many[6], sum(line.endswith(("/10", "/11", "/251")) for line in many)), ("VNI 20", 800))
            self.assertEqual(many[-2:], ["__NFA_DUP_SAMPLE_META__:MAC_MOBILITY:MATCHES=1203:EMITTED=800:CAP=800:TRUNCATED=YES", "__NFA_DUP_COVERAGE__:MAC_MOBILITY:TRUNCATED"])

    def test_a_sample_that_was_cut_is_an_answer(self):
        with tempfile.TemporaryDirectory() as folder:
            analyzer = duplicate_analyzer.DuplicateAnalyzer(folder)
            sources = {"COLLECTION_TIMESTAMP": "OK", "ARP_DUPLICATES": "OK", "MAC_DUPLICATES": "OK", "MAC_MOBILITY": "TRUNCATED", "FDB_LOCAL": "OK", "NEIGH": "OK"}
            for mobility, partial in (("TRUNCATED", False), ("ERROR", True)):
                analyzer.collection_meta = {"leaf-01": {"timestamp": analyzer.analysis_now, "sources": {**sources, "MAC_MOBILITY": mobility}, "samples": {}, "arp_section_present": True}}
                with mock.patch.object(duplicate_analyzer, "read_asset_snapshot", return_value=({"leaf-01": "OK"}, time.time(), True)), \
                        mock.patch.object(duplicate_analyzer, "asset_snapshot_is_valid", return_value=True):
                    analyzer._finalize_coverage()
                self.assertEqual((analyzer.coverage["partial"], len(analyzer.coverage["failures"])), (partial, int(partial)))


if __name__ == "__main__":
    unittest.main()
