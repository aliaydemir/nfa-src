#!/usr/bin/env python3
"""BGP answers of the FRR versions that Cumulus 5.x has had.

FRR 7.5 is in Cumulus 5.0 to 5.5, 8.4 in 5.6 to 5.13, 10 from 5.14 on. Taken
from real routers of FRR 7.5.1, 8.4.7 and 10.7.1 with the same configuration:
a neighbor that is up, one that is down, one in another VRF.
Each version names the VRF in another place, and 7.5 has the descriptions only
in the neighbor detail.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bgp_analyzer import BGPAnalyzer  # noqa: E402

COLUMNS = "Neighbor                 V         AS   MsgRcvd   MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt"
ROWS = {
    "default": ["spine-01(192.0.2.3)      4      65002        32        32        0    0    0 00:01:22            1        1",
                "192.0.2.9                4      65009         0         0        0    0    0    never       Active        0"],
    "RED": ["192.0.2.9                4      65020         0         0        0    0    0    never         Idle        0"],
}
CUT = {"default": ["to spine one (rack", "never comes up"], "RED": ["firewall in RED"]}
FULL = {"default|192.0.2.3": "to spine one (rack 7) port swp1", "default|192.0.2.9": "never comes up",
        "RED|192.0.2.9": "firewall in RED"}


def text(version):
    out = []
    for vrf, rows in ROWS.items():
        number = 0 if vrf == "default" else 31
        if version == "7.5":
            out += ["", f"Instance {vrf}:", "", "IPv4 Unicast Summary:",
                    f"BGP router identifier 10.0.0.1, local AS number 65001 vrf-id {number}"]
        elif version == "8.4":
            out += ["", f"IPv4 Unicast Summary (VRF {vrf}):",
                    f"BGP router identifier 10.0.0.1, local AS number 65001 vrf-id {number}"]
        else:
            out += ["", "IPv4 Unicast Summary:",
                    f"BGP router identifier 10.0.0.1, local AS number 65001 VRF {vrf} vrf-id {number}"]
        out += ["BGP table version 1", "", COLUMNS + ("" if version == "7.5" else " Desc")]
        out += rows if version == "7.5" else [f"{row} {cut}" for row, cut in zip(rows, CUT[vrf])]
        out += ["", f"Total number of neighbors {len(rows)}"]
    return "\n".join(out)


def peers(version, detail):
    vrfs = {}
    for key, description in FULL.items():
        vrf, address = key.split("|")
        up = address == "192.0.2.3"
        state = "Established" if up else "Active" if vrf == "default" else "Idle"
        if detail:
            vrfs.setdefault(vrf, {"vrfName": vrf})[address] = {"remoteAs": 65002, "bgpState": state, "nbrDesc": description}
            continue
        peer = {"remoteAs": 65002, "state": state, "peerUptimeMsec": 82000 if up else 0,
                "connectionsEstablished": int(up), "connectionsDropped": 0}
        if version != "7.5":
            peer["desc"] = description
        vrfs.setdefault(vrf, {"ipv4Unicast": {"vrfName": vrf, "peers": {}}})["ipv4Unicast"]["peers"][address] = peer
    return json.dumps(vrfs)


class OlderFrrTests(unittest.TestCase):
    def test_every_version_gives_the_same_neighbors(self):
        for version in ("7.5", "8.4", "10"):
            with self.subTest(frr=version), tempfile.TemporaryDirectory() as folder:
                analyzer = BGPAnalyzer(folder)
                analyzer.update_bgp_stats("leaf-01", text(version), None, bgp_json_data=peers(version, False),
                                          bgp_neighbors_data=peers(version, True))
                stats = analyzer.current_bgp_stats["leaf-01"]
                self.assertEqual({f"{n['vrf']}|{n['neighbor_name'].split('(')[-1].rstrip(')')}": n["description"]
                                  for n in stats["neighbors"]}, FULL)
                self.assertEqual((stats["total_neighbors"], stats["established_neighbors"]), (3, 1))
                self.assertFalse(stats.get("unresolved_neighbors"))


if __name__ == "__main__":
    unittest.main()
