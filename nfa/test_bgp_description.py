#!/usr/bin/env python3
"""BGP page: the description of a neighbor is the configured one, in full.

The text summary of FRR cuts a description to 20 characters, and in its place
prints the software version of a peer that has no description. The page and
the export showed "to_spine-a_rack12_po" and "FRRouting/10.6.0". The JSON
summary of the same collection carries the description itself.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from bgp_analyzer import BGPAnalyzer  # noqa: E402

HEAD = """
{family} Summary{vrf}:
BGP router identifier 192.0.2.1, local AS number 65001 VRF {name} vrf-id 0

Neighbor        V         AS   MsgRcvd   MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
"""
ROW = "{peer:<15} 4      65002       100       100        9    0    0 01:02:03            5        5 {shown}\n"


def text(sections):
    out = ""
    for (vrf, family), rows in sections.items():
        out += HEAD.format(family=family, vrf="" if vrf == "default" else f" (VRF {vrf})", name=vrf)
        out += "".join(ROW.format(peer=peer, shown=shown) for peer, shown, _ in rows)
    return out


def document(sections):
    names = {"IPv4 Unicast": "ipv4Unicast", "L2VPN EVPN": "l2VpnEvpn"}
    out = {}
    for (vrf, family), rows in sections.items():
        peers = {peer.split("(")[-1].rstrip(")"): dict(
            {"remoteAs": 65002, "state": "Established", "peerUptimeMsec": 3723000}, **extra)
            for peer, _, extra in rows}
        out.setdefault(vrf, {})[names[family]] = {"vrfName": vrf, "peers": peers, "totalPeers": len(peers)}
    return json.dumps(out)


class BgpDescriptionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.analyzer = BGPAnalyzer(str(self.root))

    def shown(self, sections, with_json=True):
        self.analyzer.update_bgp_stats(
            "leaf-a", text(sections), bgp_json_data=document(sections) if with_json else None)
        return {(n["vrf"], n["address_family"], n["neighbor_name"]): n["description"]
                for n in self.analyzer.current_bgp_stats["leaf-a"]["neighbors"]}

    def test_a_long_description_is_shown_in_full(self):
        full = {"desc": "to_spine-a_rack12_port7", "softwareVersion": "FRRouting/10.6.0"}
        sections = {("default", "IPv4 Unicast"): [("spine-a(swp1)", "to_spine-a_rack12_po", full)],
                    ("default", "L2VPN EVPN"): [("spine-a(swp1)", "to_spine-a_rack12_po", full)]}
        self.assertEqual(set(self.shown(sections).values()), {"to_spine-a_rack12_port7"})
        self.analyzer.export_bgp_data_for_web(str(self.root / "bgp-analysis.html"))
        rows = json.loads((self.root / "export/bgp.json").read_text())["rows"]
        self.assertEqual([row["description"] for row in rows], ["to_spine-a_rack12_port7"] * 2)

    def test_a_software_version_is_no_description(self):
        sections = {("default", "IPv4 Unicast"): [
            ("spine-a(swp1)", "FRRouting/10.6.0", {"softwareVersion": "FRRouting/10.6.0"})]}
        self.assertEqual(list(self.shown(sections).values()), ["N/A"])

    def test_the_same_peer_has_its_own_description_in_each_vrf(self):
        sections = {("default", "IPv4 Unicast"): [("192.0.2.9", "firewall-inside-of-r", {"desc": "firewall-inside-of-rack-12"})],
                    ("red", "IPv4 Unicast"): [("192.0.2.9", "firewall-inside-of-r", {"desc": "firewall-inside-of-rack-14"})]}
        self.assertEqual(self.shown(sections), {
            ("default", "IPv4 Unicast", "192.0.2.9"): "firewall-inside-of-rack-12",
            ("red", "IPv4 Unicast", "192.0.2.9"): "firewall-inside-of-rack-14"})

    def test_what_the_json_does_not_say_stays_as_the_text_has_it(self):
        # No JSON at all, and an FRR whose JSON names neither of the two.
        sections = {("default", "IPv4 Unicast"): [("spine-a(swp1)", "uplink to spine", {})]}
        self.assertEqual(list(self.shown(sections, with_json=False).values()), ["uplink to spine"])
        self.assertEqual(list(self.shown(sections).values()), ["uplink to spine"])


if __name__ == "__main__":
    unittest.main()
