#!/usr/bin/env python3
"""What the routers say about a duplicate, FRR 7.5 to 10.6 (Cumulus Linux 5.0 to 5.19).

The tables and log lines are those of three routers with a duplicate address and a MAC
that appears behind two of them. Of the three forms of the log line one was read: the
duplicate MAC had no time and one end, and with an even max-moves the address had none
either. Up to Cumulus Linux 5.10 "show evpn vni" has no VLAN column: a conflict had two
rows, one of the VNI and one of the VLAN, and no port.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import test_audit_col_inventory as collector  # noqa: E402  (remote script harness)
from collection_freshness import ASSET_HEADER  # noqa: E402
from duplicate_analyzer import DuplicateAnalyzer  # noqa: E402

VNI_TABLE = {
    "5.10": "VNI        Type VxLAN IF              # MACs   # ARPs   # Remote VTEPs  Tenant VRF                           \n"
            "100100     L2   vxlan100              5        4        2               default                              \n",
    "5.19": "VNI        Type VxLAN IF              # MACs   # ARPs   # Remote VTEPs  Tenant VRF      VLAN       BRIDGE      \n"
            "100100     L2   vxlan100              5        4        2               default         100        br_default  \n",
}
ARP = "\nVNI 100100 #ARP (IPv4 and IPv6, local and remote) 2\n\nFlags: I=local-inactive, P=peer-active, X=peer-proxy\n" \
      "Neighbor        Type   Flags State    MAC               Remote ES/VTEP                 Seq #'s\n"
MACS = "\nVNI 100100 #MACs (local and remote) 4\n\nFlags: N=sync-neighs, I=local-inactive, P=peer-active, X=peer-proxy\n" \
       "MAC               Type   Flags Intf/Remote ES/VTEP            VLAN  Seq #'s\n"
SWITCHES = {
    "leaf-01": {
        "show_evpn_vni_detail": " Local VTEP IP: 10.0.0.1\n",
        "show_evpn_arp-cache_vni_all_duplicate":
            ARP + "10.1.1.50       remote       active   02:00:00:00:05:b1 10.0.0.2                       6/7\n",
        "show_evpn_mac_vni_all_duplicate":
            MACS + "02:00:00:00:05:dd remote       10.0.0.2                             6/7\n",
        "show_evpn_mac_vni_all":
            MACS + "02:00:00:00:05:b1 remote       10.0.0.2                             0/7\n"
                   "02:00:00:00:05:a1 local        swp1                           100   6/0\n"
                   "02:00:00:00:05:dd remote       10.0.0.2                             6/7\n",
        "fdb": "02:00:00:00:05:dd dev vxlan100 vlan 100 extern_learn master br_default \n"
               "02:00:00:00:05:a1 dev swp1 vlan 100 master br_default \n",
        "log": "MAC 02:00:00:00:05:a1 IP 10.1.1.50 detected as duplicate during local update, last VTEP 10.0.0.2\n"
               "MAC 02:00:00:00:05:dd detected as duplicate during local update, last VTEP 10.0.0.2\n",
    },
    "leaf-02": {
        "show_evpn_vni_detail": " Local VTEP IP: 10.0.0.2\n",
        "show_evpn_arp-cache_vni_all_duplicate":
            ARP + "10.1.1.50       local        active   02:00:00:00:05:b1                                7/6\n",
        "show_evpn_mac_vni_all_duplicate":
            MACS + "02:00:00:00:05:dd local        swp3                           100   7/6\n",
        "show_evpn_mac_vni_all":
            MACS + "02:00:00:00:05:b1 local        swp1                           100   7/0\n"
                   "02:00:00:00:05:dd local        swp3                           100   7/6\n",
        "fdb": "02:00:00:00:05:b1 dev swp1 vlan 100 master br_default \n"
               "02:00:00:00:05:dd dev swp3 vlan 100 master br_default \n",
        "log": "MAC 02:00:00:00:05:b1 IP 10.1.1.50 detected as duplicate during local update, last VTEP 10.0.0.1\n"
               "MAC 02:00:00:00:05:dd detected as duplicate during local update, last VTEP 10.0.0.1\n",
    },
}
STAND_INS = {
    "timeout": '#!/bin/sh\nwhile :; do case "$1" in -k) shift 2 ;; -*) shift ;; *) break ;; esac; done\nshift\nexec "$@"\n',
    "sudo": '#!/bin/sh\n[ "$1" != -n ] || shift\ncase "$1 $2" in "test -r") exit 0 ;; "grep -i") exec grep -i "$3" "$ANSWERS/log" ;;\n'
            '/usr/sbin/bridge*) shift; exec bridge "$@" ;; esac\nexec "$@"\n',
    "vtysh": '#!/bin/sh\ncat "$ANSWERS/$(echo "$2" | tr " " _)" 2>/dev/null; true\n',
    "bridge": '#!/bin/sh\ncat "$ANSWERS/fdb"\n',
    "ip": '#!/bin/sh\ntrue\n',
}


def line(ago, message, now=None):
    moment = (now or datetime.now(timezone.utc)) - timedelta(seconds=ago)
    return (moment.isoformat() + " leaf-01 zebra[2301]: [W54X9-8TBKJ][EC 4043309185] VNI 100100: " + message)


class LogLineTests(unittest.TestCase):
    def events(self, *messages):
        with tempfile.TemporaryDirectory() as folder:
            analyzer = DuplicateAnalyzer(folder)
            analyzer._parse_log([line(60, message) for message in messages])
        found = [{key[1]: (entry["count"], entry["vteps"]) for key, entry in table.items()}
                 for table in (analyzer.log_events, analyzer.log_events_mac)]
        for table in (analyzer.log_events, analyzer.log_events_mac):
            for entry in table.values():
                self.assertAlmostEqual(analyzer._recency(entry["latest"]), 60, delta=5)
        return found

    def test_an_address_whichever_switch_moved_last(self):
        # An odd max-moves (5 by default) is reached by the switch's own host, an even one by the other's.
        for end in ("local update, last VTEP 10.0.0.2", "remote update, from VTEP 10.0.0.2"):
            with self.subTest(end=end):
                self.assertEqual(self.events("MAC 02:00:00:00:05:a1 IP 10.1.1.50 detected as duplicate during " + end),
                                 [{"10.1.1.50": (1, {"10.0.0.2"})}, {"02:00:00:00:05:a1": (1, {"10.0.0.2"})}])

    def test_a_mac_and_its_addresses_are_one_event(self):
        for end in ("local update, last VTEP 10.0.0.2", "remote update, from VTEP 10.0.0.2"):
            with self.subTest(end=end):
                self.assertEqual(
                    self.events("MAC 02:00:00:00:05:cc detected as duplicate during " + end,
                                "MAC 02:00:00:00:05:cc IP 10.1.1.51 detected as duplicate during local update, inherit duplicate from MAC",
                                "MAC 02:00:00:00:05:cc IP 10.1.1.52 detected as duplicate during remote update, inherit duplicate from MAC"),
                    [{}, {"02:00:00:00:05:cc": (1, {"10.0.0.2"})}])


class ReportTests(unittest.TestCase):
    def report(self, release):
        """The collector's own script over the answers of the routers, then the report."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        data = root / "nfa" / "monitor-results"
        (data / "dup-data").mkdir(parents=True)
        (root / "bin").mkdir()
        for name, text in STAND_INS.items():
            (root / "bin" / name).write_text(text, encoding="utf-8")
            (root / "bin" / name).chmod(0o755)
        now = datetime.now()
        rows = [f"{name} 192.0.2.{n} 02:00:00:00:00:0{n} S{n} SN2010 5 1:00 OK now" for n, name in enumerate(SWITCHES, 1)]
        (root / "nfa" / "assets.ini").write_text(
            "\n".join([now.strftime("Created on %Y-%m-%d %H-%M-%S"), " ".join(ASSET_HEADER), *rows]) + "\n", encoding="utf-8")
        for name, answers in SWITCHES.items():
            given = root / name
            given.mkdir()
            for command, text in {**answers, "show_evpn_vni": VNI_TABLE[release]}.items():
                if command == "log":
                    text = "".join(line(40, message) + "\n" for message in text.splitlines())
                (given / command).write_text(text, encoding="utf-8")
            ran = subprocess.run(["/bin/sh"], input=collector.remote_script("duplicate"), capture_output=True, text=True, timeout=60,
                                 env={"PATH": f"{root / 'bin'}:/usr/bin:/bin", "ANSWERS": str(given), "HOME": str(root)})
            for mark, suffix in (("DUP", "dup"), ("FDB", "fdb"), ("NEIGH", "neigh")):
                part = re.search(rf"(?ms)^==={mark}_DATA_START===\n(.*?)^==={mark}_DATA_END===", ran.stdout).group(1)
                (data / "dup-data" / f"{name}_{suffix}.txt").write_text(part, encoding="utf-8")
        analyzer = DuplicateAnalyzer(str(data))
        analyzer.parse_all()
        self.assertEqual(analyzer.coverage["failures"], [])
        analyzer.export_html(str(data / "duplicate-analysis.html"))
        export = json.loads((data / "export" / "duplicate.json").read_text(encoding="utf-8"))
        return [(row["severity"], row["address"], row["vlan"], row["local_ports"], row["vteps"], row["events"])
                for row in export["rows"]]

    def test_both_ends_the_vlan_and_the_time_in_every_release(self):
        for release in VNI_TABLE:
            with self.subTest(release=release):
                self.assertEqual(self.report(release), [
                    ("CRITICAL", "10.1.1.50", "100", "leaf-01:swp1 leaf-02:swp1", None, 2),
                    ("CRITICAL", "02:00:00:00:05:dd", "100", "leaf-02:swp3", "leaf-01", None)])


if __name__ == "__main__":
    unittest.main()
