#!/usr/bin/env python3
"""MLAG view of the EVPN-MH report, and the LACP rate of ES bonds.

NFA had no view of MLAG: a pair that lost its peer every hour (LACP fast on
a peerlink whose switches stalled for seconds) showed up only as log lines.
The collector now sends the state of clagd and the bonding files of the
kernel with the EVPN-MH data of a device, and the report has a second view,
opened with ?view=mlag: the pairs, their MLAG interfaces, the LACP state
and rate of both ends, and how often a bond went down against how often its
member links failed. The ES panels of the EVPN-MH view show the LACP rate.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import mlag_analysis  # noqa: E402
import process_evpn_mh_data as evpn_mh  # noqa: E402
# Imported as a module: its test classes would run a second time here
import test_evpn_mh_analyzer as mh_fixture  # noqa: E402

MONITOR = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")


def bonding_file(rate="slow", members=(("swp31", 0), ("swp32", 0)), actor=61, partner=61,
                 mii="up", member_mii="up", states=True):
    """A bonding file as root reads it (the port states are shown to root only)."""
    lines = [
        "Ethernet Channel Bonding Driver: v6.1.0", "",
        "Bonding Mode: IEEE 802.3ad Dynamic link aggregation",
        "Transmit Hash Policy: layer3+4 (1)", f"MII Status: {mii}", "MII Polling Interval (ms): 100", "",
        "802.3ad info", "LACP active: on", f"LACP rate: {rate}", "Min links: 1",
        "System MAC address: 44:38:39:ff:00:31", "Active Aggregator Info:",
        "\tAggregator ID: 1", "\tNumber of ports: 2", "\tPartner Mac Address: 44:38:39:ff:00:32",
    ]
    for name, failures in members:
        lines += ["", f"Slave Interface: {name}", f"MII Status: {member_mii}", "Speed: 1000 Mbps", "Duplex: full",
                  f"Link Failure Count: {failures}", "Aggregator ID: 1", "Actor Churned Count: 5",
                  "Partner Churned Count: 14"]
        if states:
            lines += ["details actor lacp pdu:", "    system priority: 65535", "    port key: 9",
                      f"    port state: {actor}", "details partner lacp pdu:", "    system priority: 65535",
                      "    oper key: 9", f"    port state: {partner}"]
    return lines


def bonds(**named):
    """The MLAG BONDS block: {name: (carrier_changes, bonding file lines)}."""
    lines = []
    for name, (changes, body) in named.items():
        lines += [f"@@BOND {name} {changes}"] + body
    return lines


def clag(role="primary", our="48:b0:2d:00:00:04", peer="48:b0:2d:00:02:5c", alive=True, backup=True,
         sys_mac="44:38:39:ff:00:31", interfaces=None):
    interfaces = {"bond1": {"clagId": 1, "operstate": "up", "peerIf": "bond1", "status": "dual"}} \
        if interfaces is None else interfaces
    return json.dumps({"clagIntfs": interfaces, "status": {
        "backupActive": backup, "backupIp": "192.0.2.2", "backupReason": "", "backupVrf": "mgmt",
        "ourId": our, "ourPriority": 1000 if role == "primary" else 2000, "ourRole": role,
        "peerAlive": alive, "peerId": peer, "peerIf": "peerlink.4094", "peerIp": "fe80::1",
        "peerPriority": 2000, "peerRole": "secondary" if role == "primary" else "primary",
        "sysMac": sys_mac, "vxlanAnycast": "192.0.2.30"}}, indent=4).splitlines()


def device(clag_lines=None, **named):
    named = named or {"peerlink": (2, bonding_file()), "bond1": (2, bonding_file(members=(("swp1", 0),)))}
    return mlag_analysis.parse_device(clag_lines if clag_lines is not None else clag(), bonds(**named))


def pair(first=None, second=None):
    first = first or device()
    second = second or device(clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04"))
    return mlag_analysis.correlate({"border-01": first, "border-02": second})


class BondingFileTest(unittest.TestCase):
    def test_rate_members_and_port_states(self):
        bond = mlag_analysis.parse_bonds(bonds(peerlink=(4, bonding_file())))["peerlink"]
        self.assertEqual((bond["mode"], bond["mii"], bond["lacp_rate"], bond["lacp"]),
                         ("802.3ad", "up", "slow", "Synced"))
        self.assertEqual(bond["partner_mac"], "44:38:39:ff:00:32")
        self.assertEqual([item["name"] for item in bond["members"]], ["swp31", "swp32"])
        member = bond["members"][0]
        self.assertEqual((member["mii"], member["link_failures"], member["actor_churned"],
                          member["partner_churned"], member["synced"], member["partner_rate"]),
                         ("up", 0, 5, 14, True, "slow"))
        self.assertEqual((bond["members_up"], bond["partner_rate"]), (2, "slow"))

    def test_partner_that_asks_for_the_short_timeout_is_fast(self):
        bond = mlag_analysis.parse_bonds(bonds(bond1=(0, bonding_file(rate="fast", actor=63, partner=63))))["bond1"]
        self.assertEqual((bond["lacp_rate"], bond["partner_rate"], bond["lacp"]), ("fast", "fast", "Synced"))
        mixed = mlag_analysis.parse_bonds(bonds(bond1=(0, bonding_file(rate="slow", actor=61, partner=63))))["bond1"]
        self.assertEqual((mixed["lacp_rate"], mixed["partner_rate"]), ("slow", "fast"))

    def test_states_of_a_bond(self):
        for name, body, state in (
                ("unsynced member", bonding_file(partner=7), "Degraded"),
                ("member down", bonding_file(member_mii="down"), "Degraded"),
                ("bond down", bonding_file(mii="down", member_mii="down"), "Down"),
                ("no members", bonding_file(members=()), "No members"),
                ("port states not readable", bonding_file(states=False), "Up"),
        ):
            with self.subTest(name):
                self.assertEqual(mlag_analysis.parse_bonds(bonds(bond1=(0, body)))["bond1"]["lacp"], state)

    def test_bond_lost_while_its_links_stayed_up(self):
        # 1363 carrier changes are 681 times down; no member link failed
        bond = mlag_analysis.parse_bonds(bonds(peerlink=(1363, bonding_file())))["peerlink"]
        self.assertEqual((bond["downs"], bond["link_failures"], bond["downs_with_links_up"]), (681, 0, 681))
        # Both links failed each time the bond went down: the links explain it
        bond = mlag_analysis.parse_bonds(
            bonds(bond1=(6, bonding_file(members=(("swp1", 3), ("swp2", 4))))))["bond1"]
        self.assertEqual((bond["downs"], bond["link_failures"], bond["downs_with_links_up"]), (3, 7, 0))
        # One link failed once, the bond went down 15 // 2 = 7 times
        bond = mlag_analysis.parse_bonds(bonds(bond1=(15, bonding_file(members=(("swp10", 1),)))))["bond1"]
        self.assertEqual(bond["downs_with_links_up"], 6)

    def test_counter_that_was_not_read(self):
        bond = mlag_analysis.parse_bonds(["@@BOND bond1 "] + bonding_file())["bond1"]
        self.assertEqual((bond["carrier_changes"], bond["downs"], bond["downs_with_links_up"]), (None, None, None))

    def test_device_without_mlag(self):
        for answer in (['{"errorMsg": "Unable to communicate with clagd. Is it running?"}'], [], ["not json"]):
            self.assertIsNone(mlag_analysis.parse_clag(answer))


class PairTest(unittest.TestCase):
    def test_healthy_pair_lists_the_primary_first(self):
        rows = mlag_analysis.correlate({
            "border-02": device(clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04")),
            "border-01": device(),
            "leaf-01": mlag_analysis.parse_device(['{"errorMsg": "not running"}'], bonds()),
        })
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(([side["hostname"] for side in row["sides"]], row["severity"], row["reasons"]),
                         (["border-01", "border-02"], "healthy", []))
        self.assertEqual((row["dual"], [item["name"] for item in row["interfaces"]]), (1, ["bond1"]))
        self.assertEqual(row["sides"][0]["peerlink"]["lacp_rate"], "slow")
        self.assertEqual(mlag_analysis.summary_counts(rows),
                         {"pairs": 1, "healthy": 1, "warning": 0, "critical": 0, "interfaces": 1, "single": 0})

    def grade(self, **kwargs):
        row = pair(**kwargs)[0]
        return row["severity"], row["reasons"]

    def test_peer_not_alive_is_critical(self):
        level, why = self.grade(first=device(clag(alive=False)))
        self.assertEqual((level, why), ("critical", ["border-01 does not see its peer alive"]))

    def test_both_primary_and_another_system_mac_are_critical(self):
        second = device(clag("primary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04", sys_mac="44:38:39:ff:00:99"))
        level, why = self.grade(second=second)
        self.assertEqual(level, "critical")
        self.assertEqual(why, ["both switches are primary", "the system MAC differs between the two switches"])

    def test_inactive_backup_is_a_warning(self):
        self.assertEqual(self.grade(first=device(clag(backup=False))),
                         ("warning", ["backup link of border-01 is inactive"]))

    def test_single_connected_interface_is_a_warning(self):
        single = {"bond1": {"clagId": 1, "operstate": "up", "peerIf": "bond1", "status": "single"}}
        level, why = self.grade(first=device(clag(interfaces=single)))
        self.assertEqual((level, why), ("warning", ["bond1: single connected"]))
        self.assertEqual(mlag_analysis.summary_counts(pair(first=device(clag(interfaces=single))))["single"], 1)

    def test_conflict_and_proto_down_are_critical(self):
        for field, text in (("conflicts", "conflict: native VLAN mismatch"), ("protoDownReason", "proto-down: vlan mismatch")):
            with self.subTest(field):
                broken = {"bond1": {"clagId": 1, "operstate": "up", "peerIf": "bond1", "status": "dual",
                                    field: text.split(": ", 1)[1]}}
                self.assertEqual(self.grade(first=device(clag(interfaces=broken))), ("critical", ["bond1: " + text]))

    def test_lacp_rate_that_differs_between_the_switches_is_a_warning(self):
        fast = device(peerlink=(2, bonding_file(rate="fast", actor=63, partner=61)),
                      bond1=(2, bonding_file(rate="fast", members=(("swp1", 0),))))
        level, why = self.grade(first=fast)
        self.assertEqual(level, "warning")
        self.assertEqual(why, ["LACP rate of the peerlink differs between the two switches",
                               "bond1: LACP rate differs between the two switches"])

    def test_peerlink_down_is_critical_degraded_a_warning(self):
        down = device(peerlink=(3, bonding_file(mii="down", member_mii="down")), bond1=(2, bonding_file()))
        self.assertEqual(self.grade(first=down), ("critical", ["peerlink of border-01 is down"]))
        degraded = device(peerlink=(3, bonding_file(partner=7)), bond1=(2, bonding_file()))
        self.assertEqual(self.grade(first=degraded), ("warning", ["peerlink of border-01 is degraded"]))

    def test_pair_that_lost_its_peer_is_still_one_row(self):
        # Neither switch names the other any more; they share the system MAC
        rows = mlag_analysis.correlate({
            "border-01": device(clag(peer="", alive=False)),
            "border-02": device(clag("secondary", our="48:b0:2d:00:02:5c", peer="", alive=False)),
            "leaf-01": device(clag(our="aa", peer="", sys_mac="44:38:39:ff:00:77")),
        })
        self.assertEqual([[side["hostname"] for side in row["sides"]] for row in rows],
                         [["border-01", "border-02"], ["leaf-01"]])
        self.assertEqual(rows[0]["severity"], "critical")

    def test_peer_outside_the_collection(self):
        rows = mlag_analysis.correlate({"border-01": device()})
        self.assertEqual((rows[0]["severity"], rows[0]["reasons"], len(rows[0]["sides"])),
                         ("warning", ["the peer switch is not in the collection"], 1))

    def test_interface_on_one_switch_only(self):
        level, why = self.grade(second=device(clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04",
                                                   interfaces={})))
        self.assertEqual((level, why), ("warning", ["bond1: configured on one switch of the pair only"]))

    def test_problems_come_first(self):
        rows = mlag_analysis.correlate({
            "a1": device(clag(our="aa", peer="ab")), "a2": device(clag("secondary", our="ab", peer="aa")),
            "b1": device(clag(our="ba", peer="bb", alive=False)), "b2": device(clag("secondary", our="bb", peer="ba")),
        })
        self.assertEqual([row["severity"] for row in rows], ["critical", "healthy"])


def snapshot_text(clag_lines, bond_lines, links=None):
    lines = ["__NFA_EVPN_MH_COLLECTION_UTC__:2026-12-01T09:30:05Z", "__NFA_EVPN_MH_FORMAT__:1",
             "=== EVPN MH GLOBAL JSON ===", "{}", "__NFA_EVPN_MH_COVERAGE__:GLOBAL:OK",
             "=== EVPN MH ESI JSON ===", "{}", "__NFA_EVPN_MH_COVERAGE__:ESI:OK",
             "__NFA_EVPN_MH_LOCAL_ESI__:0", "__NFA_EVPN_MH_COVERAGE__:DETAIL:SKIPPED_NO_LOCAL_ESI"]
    if links is not None:
        lines += ["=== EVPN MH LINK DETAIL JSON ===", json.dumps(links)]
    lines += ["=== MLAG CLAG JSON ==="] + list(clag_lines) + ["__NFA_EVPN_MH_COVERAGE__:MLAG:OK",
                                                             "=== MLAG BONDS ==="] + list(bond_lines)
    return "\n".join(lines) + "\n"


class ReportTest(unittest.TestCase):
    def rows(self):
        first = evpn_mh.parse_snapshot(snapshot_text(clag(), bonds(
            peerlink=(1363, bonding_file()), bond1=(2, bonding_file(members=(("swp1", 0),))))))
        second = evpn_mh.parse_snapshot(snapshot_text(
            clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04"),
            bonds(peerlink=(1363, bonding_file()), bond1=(2, bonding_file(members=(("swp1", 0),))))))
        self.assertEqual((first["errors"], first["coverage"]["MLAG"]), ([], "OK"))
        return mlag_analysis.correlate({"border-01": first["mlag"], "border-02": second["mlag"]})

    def page(self, mlag_rows=()):
        return evpn_mh.render_report([], coverage_status="current", coverage_failures={},
                                     generated_at=datetime(2026, 12, 1, tzinfo=timezone.utc), mlag_rows=mlag_rows)

    def test_snapshot_carries_the_mlag_block(self):
        rows = self.rows()
        self.assertEqual((len(rows), rows[0]["severity"]), (1, "healthy"))
        self.assertEqual(rows[0]["sides"][0]["peerlink"]["downs_with_links_up"], 681)

    def test_snapshot_of_an_older_collector_has_no_mlag(self):
        parsed = evpn_mh.parse_snapshot("=== EVPN MH GLOBAL JSON ===\n{}\n=== EVPN MH ESI JSON ===\n{}\n")
        self.assertEqual(parsed["mlag"], {"clag": None, "bonds": {}})
        self.assertEqual(mlag_analysis.correlate({"leaf-01": parsed["mlag"]}), [])

    def test_report_holds_both_views_and_shows_evpn_mh_by_default(self):
        page = self.page(self.rows())
        self.assertIn('<div id="view-evpn-mh">', page)
        self.assertIn('<div id="view-mlag" hidden>', page)
        self.assertIn("get('view')==='mlag'", page)
        self.assertIn("document.title='MLAG Analysis'", page)
        self.assertEqual(page.count("<title>EVPN Multi-Homing Analysis</title>"), 1)
        row = re.search(r'<tr class="mlag-row status-healthy".*?</tr>', page, re.S).group(0)
        self.assertIn('<td class="cell-device">border-01 (primary)</td>', row)
        self.assertIn('<td class="cell-peer">border-02 (secondary)</td>', row)
        self.assertIn("<td><code>peerlink</code> Synced</td><td>slow</td><td>1 / 1</td>", row)
        data = json.loads(re.search(r"const MLAG_ROWS=(\[.*?\]);\n", page, re.S).group(1))
        self.assertEqual(data[0]["interfaces"][0]["sides"][0]["bond"]["lacp_rate"], "slow")

    def test_report_without_a_pair_says_so(self):
        page = self.page()
        self.assertIn("No MLAG pair was found in the current collection.", page)
        self.assertIn('id="mlag-pairs">0<', page)

    def test_names_are_escaped(self):
        rows = mlag_analysis.correlate({"<b>x</b>": device(clag(interfaces={"</script><i>": {
            "clagId": 1, "operstate": "up", "peerIf": "x", "status": "dual"}}))})
        page = self.page(rows)
        self.assertNotIn("<b>x</b>", page)
        self.assertNotIn("</script><i>", page)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_scripts_of_the_report_are_valid(self):
        page = self.page(self.rows())
        scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
        self.assertEqual(len(scripts), 2)
        with tempfile.TemporaryDirectory() as tmp:
            for index, script in enumerate(scripts):
                path = Path(tmp) / f"script{index}.js"
                path.write_text(script, encoding="utf-8")
                result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)


class EsBondRateTest(unittest.TestCase):
    """The ES panels of the EVPN-MH view show the LACP rate of the bond."""

    def attachment(self, links, bond_lines=()):
        snapshot = evpn_mh.parse_snapshot(snapshot_text([], bond_lines, links=links))
        return evpn_mh.build_attachment("leaf-05", "03:44:38:39:ff:00:01:00:00:01",
                                        {"local-interface": "bond1", "oper-up": "on"}, snapshot)

    def links(self, rate=None, partner=("active", "aggregating", "in_sync", "collecting", "distributing")):
        info = {"mode": "802.3ad", "ad_info": {}}
        if rate:
            info["ad_lacp_rate"] = rate
        state = ["active", "aggregating", "in_sync", "collecting", "distributing"]
        return [
            {"ifname": "bond1", "operstate": "UP", "linkinfo": {"info_kind": "bond", "info_data": info}},
            {"ifname": "swp1", "master": "bond1", "linkinfo": {"info_slave_kind": "bond", "info_slave_data": {
                "state": "ACTIVE", "mii_status": "UP", "ad_actor_oper_port_state_str": state,
                "ad_partner_oper_port_state_str": list(partner)}}},
        ]

    def test_rate_of_the_kernel_and_of_the_partner(self):
        item = self.attachment(self.links("slow"))
        self.assertEqual((item["lacp"], item["lacp_rate"], item["partner_rate"]), ("Synced", "slow", "slow"))
        fast = self.attachment(self.links("fast", partner=(
            "active", "short_timeout", "aggregating", "in_sync", "collecting", "distributing")))
        self.assertEqual((fast["lacp_rate"], fast["partner_rate"]), ("fast", "fast"))

    def test_rate_from_the_bonding_file_when_the_link_detail_has_none(self):
        item = self.attachment(self.links(), bonds(bond1=(0, bonding_file(rate="fast", members=(("swp1", 0),)))))
        self.assertEqual(item["lacp_rate"], "fast")
        self.assertEqual(self.attachment(self.links())["lacp_rate"], "")

    def test_row_shows_the_rate_next_to_the_state(self):
        self.assertEqual(evpn_mh._lacp_text({"lacp": "Synced", "lacp_rate": "slow"}), "Synced (slow)")
        self.assertEqual(evpn_mh._lacp_text({"lacp": "Down"}), "Down")
        self.assertEqual(evpn_mh._lacp_text({}), "—")
        snapshots = {"leaf-06": mh_fixture.snapshot("leaf-06", df=True),
                     "leaf-08": mh_fixture.snapshot("leaf-08", df=False)}
        for host, rate in (("leaf-06", "slow"), ("leaf-08", "fast")):
            snapshots[host]["links"][0]["linkinfo"]["info_data"]["ad_lacp_rate"] = rate
        page = evpn_mh.render_report(evpn_mh.correlate_snapshots(snapshots), coverage_status="current",
                                     coverage_failures={}, generated_at=datetime(2026, 12, 1, tzinfo=timezone.utc))
        self.assertIn('<td class="cell-lacp">Synced (slow) / Synced (fast)</td>', page)
        # and when the page turns the row around for the selected device
        self.assertIn("const lacp=item=>(item.lacp||'—')+(item.lacp_rate?' ('+item.lacp_rate+')':'');", page)

    def test_panel_has_the_rate(self):
        page = evpn_mh.render_report([], coverage_status="current", coverage_failures={},
                                     generated_at=datetime(2026, 12, 1, tzinfo=timezone.utc))
        self.assertIn("<span>LACP Rate</span><span>${esc(item.lacp_rate||'—')}", page)


class CollectorTest(unittest.TestCase):
    def test_mlag_is_collected_inside_the_evpn_mh_section_on_every_device(self):
        start = MONITOR.index('echo "===EVPN_MH_DATA_START==="')
        section = MONITOR[start:MONITOR.index('echo "===EVPN_MH_DATA_END==="', start)]
        clag_at = section.index('echo "=== MLAG CLAG JSON ==="')
        # Not inside the branch of devices with a local ES
        self.assertGreater(clag_at, section.index("DETAIL:SKIPPED_NO_LOCAL_ESI"))
        self.assertIn("sudo clagctl -j", section)
        self.assertIn('echo "=== MLAG BONDS ==="', section)
        self.assertIn('echo "@@BOND ${_mlag_bond} ${_mlag_carrier}"', section)
        self.assertIn("/proc/net/bonding/*", section)
        # The remote script is one single-quoted argument of ssh
        self.assertNotIn("'", section[clag_at:])
        for header in ("=== MLAG CLAG JSON ===", "=== MLAG BONDS ==="):
            self.assertIn(header, evpn_mh.SECTION_HEADERS)


if __name__ == "__main__":
    unittest.main()
