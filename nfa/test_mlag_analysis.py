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

    def test_the_lost_peer_has_a_name_and_the_reason_is_said(self):
        """The row said "—" and "does not see its peer alive", while NFA knew that clagd does not run on border-02."""
        alone = device(clag(alive=False, backup=False))
        silent = mlag_analysis.parse_device(['{"errorMsg": "Unable to communicate with clagd. Is it running?"}'], bonds())
        here = {"192.0.2.1": "border-01", "192.0.2.2": "border-02"}
        for devices, inventory, sentence, peer in (
                ({"border-01": alone, "border-02": silent}, here, "its peer border-02 alive: clagd does not answer there", "border-02"),
                ({"border-01": alone}, here, "its peer border-02 alive", "border-02"),                # not read in this scan
                ({"border-01": alone, "border-02": silent}, {}, "its peer alive", ""),                 # a backup link to some other address
                ({"border-01": alone}, {"192.0.2.2": "border-01"}, "its peer alive", "")):             # to itself, by mistake
            with self.subTest(sentence=sentence, devices=len(devices)):
                row, = mlag_analysis.correlate(devices, management=inventory)
                self.assertEqual((row["severity"], row["cause"], row["peer"]), ("critical", "border-01 does not see " + sentence, peer))
                self.assertEqual(mlag_analysis.open_pairs([row])[0]["switches"], ["border-01"])       # the same pair for the messages
                self.assertIn(f'<td class="cell-peer">{peer or "—"}</td>', mlag_analysis.render_view([row], updated="now"))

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

    def test_the_second_switch_is_still_to_come(self):
        """"MLAG Pair Broken", critical for the weeks until it was there."""
        down = [line.replace("MII Status: up", "MII Status: down") for line in bonding_file(members=(("swp49", 0), ("swp50", 0)))]
        alone = lambda: {"border-01": device(clag(alive=False, backup=False, peer="00:00:00:00:00:00"), peerlink=(0, down), bond1=(2, bonding_file()))}
        joined = {"border-01": device(), "border-02": device(clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04"))}
        with tempfile.TemporaryDirectory() as folder:
            results = Path(folder) / "monitor-results"
            (results.parent / "lldp-results").mkdir()
            results.mkdir()
            ports = results.parent / "lldp-results/lldp_neighbors.json"

            def scan(devices, *never_up):
                ports.write_text(json.dumps({"ports": {"border-01": {port: {"oper": "DOWN", **({"never_up": True} if port in never_up else {})} for port in ("swp49", "swp50")}}}))
                row, = mlag_analysis.correlate(devices, management={"192.0.2.2": "border-02"}, alone=evpn_mh.never_paired(devices, results))
                return row["severity"], row["cause"]
            missing = ("warning", "border-01 has never seen its peer border-02")
            broken = ("critical", "border-01 does not see its peer border-02 alive")
            # There before NFA looked: nobody knows, unless the peerlink has never had a link
            self.assertEqual([scan(alone()), scan(alone(), "swp49"), scan(alone(), "swp49", "swp50")], [broken, broken, missing])
            self.assertEqual(scan(joined)[0], "healthy")
            # It was there: whatever its ports say after a restart
            self.assertEqual(scan(alone(), "swp49", "swp50"), broken)
            self.assertEqual(json.loads((results / "open-mlag-seen.json").read_text()), {"border-01": True, "border-02": True})
        with tempfile.TemporaryDirectory() as folder:
            results = Path(folder) / "monitor-results"
            results.mkdir()
            evpn_mh.never_paired({"leaf-09": device()}, results)
            # A switch that NFA has watched from its first scan on. Both are there, and not cabled yet: both are primary
            both = {"border-01": alone()["border-01"], "border-02": device(clag(our="48:b0:2d:00:02:5c", alive=False, backup=False, peer="00:00:00:00:00:00"), peerlink=(0, down))}
            row, = mlag_analysis.correlate(both, alone=evpn_mh.never_paired(both, results))
            self.assertEqual((row["severity"], row["cause"]), ("warning", "border-01 has never seen its peer"))
            self.assertIn("both switches are primary", row["reasons"])
            # Another pair of the site is whole, and has the same system MAC
            three = {"border-07": device(), "border-08": device(clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04")), "border-09": alone()["border-01"]}
            self.assertEqual(evpn_mh.never_paired(three, results), {"border-09"})
            # Cabled, and clagd of the two does not find the other; and an old pair that is new to NFA, whose second switch has died
            for changes, lines in ((1, bonding_file(members=(("swp49", 0), ("swp50", 0)))), (2, down)):
                here = {"border-03": device(clag(alive=False, backup=False, peer="00:00:00:00:00:00"), peerlink=(changes, lines))}
                row, = mlag_analysis.correlate(here, alone=evpn_mh.never_paired(here, results))
                self.assertEqual((row["severity"], row["cause"]), ("critical", "border-03 does not see its peer alive"))

    def test_a_bond_that_waits_for_its_server(self):
        """Down on both switches, it made a warning of every pair that has one, on the page, the start page and in Slack."""
        down = [line.replace("MII Status: up", "MII Status: down") for line in bonding_file()]

        def side(role, state, lines, **more):
            waiting = {"bond1": {"clagId": 1, "operstate": state, "peerIf": "bond1", "status": "single" if state == "down" else "dual", **more},
                       "vxlan48": {"clagId": 0, "operstate": more.get("vxlan", "unknown"), "peerIf": "vxlan48", "status": "dual"}}
            ids = ("48:b0:2d:00:00:04", "48:b0:2d:00:02:5c")
            own, other = ids if role == "primary" else ids[::-1]
            return device(clag(role, our=own, peer=other, interfaces=waiting), peerlink=(2, bonding_file()), bond1=(changes, lines))
        changes = 1     # no link since the switch has made the bond
        row, = rows = pair(first=side("primary", "down", down), second=side("secondary", "down", down))
        self.assertEqual((row["severity"], row["reasons"], [(i["name"], i["severity"], i["reasons"]) for i in row["interfaces"] if i["name"] == "bond1"]),
                         ("healthy", [], [("bond1", "inactive", ["down on both switches"])]))
        self.assertEqual((mlag_analysis.summary_counts(rows)["single"], mlag_analysis.open_pairs(rows)), (0, []))
        # The other switch was not read in this scan, or is still to come: every bond prepared on this one was a warning
        for changes, status, severity in ((1, "inactive", "partial_data"), (3, "warning", "warning")):
            row, = mlag_analysis.correlate({"border-01": side("primary", "down", down)}, unread=True)
            self.assertEqual(([i["severity"] for i in row["interfaces"] if i["name"] == "bond1"], row["severity"]), ([status], severity), changes)
        # One that had a link has lost its server, or its LACP: a server that is not in the plan is told of nowhere else
        for had in ((2, 2), (1, 4)):
            sides = []
            for changes in had:
                sides.append(side(("primary", "secondary")[len(sides)], "down", down))
            row, = rows = pair(first=sides[0], second=sides[1])
            self.assertEqual((row["severity"], row["reasons"], mlag_analysis.summary_counts(rows)["single"]), ("warning", ["bond1: down on both switches"], 1), had)
        changes = 1
        # Its cables have a link: a new server that speaks no LACP, with another mode of its bond
        plugged = bonding_file(mii="down", actor=5, partner=0)
        row, = pair(first=side("primary", "down", plugged), second=side("secondary", "down", plugged))
        self.assertEqual((row["severity"], row["reasons"]), ("warning", ["bond1: down on both switches"]))
        # On one of the two it is a server that has lost a cable, and what clagd holds down is no empty bond
        row, = rows = pair(first=side("primary", "down", down), second=side("secondary", "up", bonding_file()))
        self.assertEqual((row["severity"], mlag_analysis.summary_counts(rows)["single"]), ("warning", 1))
        held = {"protoDownReason": "vlan mismatch"}
        self.assertEqual(pair(first=side("primary", "down", down, **held), second=side("secondary", "down", down, **held))[0]["severity"], "critical")
        # A VXLAN interface has no bond: down on both, no host of the pair is reached over the fabric
        self.assertEqual(pair(first=side("primary", "down", down, vxlan="down"), second=side("secondary", "down", down, vxlan="down"))[0]["severity"], "warning")

    def test_a_bond_that_was_up_before_its_switches_started_again(self):
        """The kernel counts from zero then: a rack lost its power and one server did not come back, and nobody was told."""
        down = [line.replace("MII Status: up", "MII Status: down") for line in bonding_file()]
        day, now = 86400, 1_800_000_000
        with tempfile.TemporaryDirectory() as folder:
            results = Path(folder)

            def scan(at, **bonds_of):
                """The bonds that count as linked; *bonds_of*: {border_01: {bond1: (changes, lines)}}"""
                return evpn_mh.linked_bonds({name.replace("_", "-"): device(**found) if found else {} for name, found in bonds_of.items()}, results, now + at)
            self.assertEqual(scan(0, border_01={"bond1": (1, down), "bond2": (2, bonding_file())}), {"border-01": ["bond2"]})
            # It starts again, and is not read for a day
            self.assertEqual(scan(600, border_01={"bond1": (1, down), "bond2": (1, down)}), {"border-01": ["bond2"]})
            self.assertEqual(scan(day, border_01=None), {"border-01": ["bond2"]})
            self.assertEqual(scan(6 * day, border_01={"bond1": (1, down), "bond2": (1, down)}), {"border-01": ["bond2"]})
            # After a week it is a bond without a server, and one that is no longer configured is none at all
            self.assertEqual(scan(8 * day, border_01={"bond1": (1, down), "bond2": (1, down)}), {})
            scan(9 * day, border_01={"bond1": (2, bonding_file()), "bond2": (1, down)})
            self.assertEqual(scan(9 * day + 600, border_01={"bond2": (1, down)}), {})
            for text in ("[]", "{broken", '{"border-01": ["bond1"]}'):
                (results / "open-mlag-bonds.json").write_text(text)
                self.assertEqual(scan(10 * day, border_01={"bond1": (1, down)}), {}, text)
        waiting = {"bond1": {"clagId": 1, "operstate": "down", "peerIf": "bond1", "status": "single"}}
        both = {"border-01": device(clag("primary", interfaces=waiting), peerlink=(2, bonding_file()), bond1=(1, down)),
                "border-02": device(clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04", interfaces=waiting), peerlink=(2, bonding_file()), bond1=(1, down))}
        for linked, severity in (({}, "healthy"), ({"border-02": ["bond1"]}, "warning")):
            row, = mlag_analysis.correlate(both, linked=linked)
            self.assertEqual(row["severity"], severity, linked)

    def test_uncertain_clag_status_cannot_be_healthy(self):
        for entries in ([], None, {"bond1": {"clagId": 1}},
                        {"bond1": {"clagId": 1, "status": "unknown"}}):
            payload = json.loads("\n".join(clag()))
            payload["clagIntfs"] = entries
            first = device([json.dumps(payload)])
            self.assertIn("clagIntfs", evpn_mh.mlag_coverage_failure({"mlag": first}))
            row, = pair(first=first)
            self.assertEqual((row["severity"], row["dual"]), ("warning", 0))

    def test_vxlan_interface_of_a_pair_needs_no_bonding_file(self):
        # clagctl lists the VXLAN interface next to the bonds, with id 0
        for operstate in ("up", "unknown"):  # unknown: the kernel's word for a device without one
            entries = {"bond1": {"clagId": 1, "operstate": "up", "peerIf": "bond1", "status": "dual"},
                       "vxlan48": {"clagId": 0, "operstate": operstate, "peerIf": "vxlan48", "status": "dual"}}
            first = device(clag(interfaces=entries))
            second = device(clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04",
                                 interfaces=entries))
            self.assertEqual(evpn_mh.mlag_coverage_failure({"mlag": first}), "")
            row, = pair(first=first, second=second)
            self.assertEqual((row["severity"], row["reasons"], row["dual"]), ("healthy", [], 2))
        # A bond of the pair that has none is still a gap
        entries["bond2"] = {"clagId": 2, "operstate": "up", "peerIf": "bond2", "status": "dual"}
        first = device(clag(interfaces=entries))
        self.assertEqual(evpn_mh.mlag_coverage_failure({"mlag": first}),
                         "MLAG state unreadable (bond data unavailable for bond2)")

    def test_a_conflict_is_a_warning_and_a_bond_that_clagd_holds_down_is_critical(self):
        """A server with one cable, whose MLAG id stands on one switch, was "MLAG Pair Broken" for good, and every pair was for the minutes after a planned restart."""
        for field, text, level in (("conflicts", "conflict: matching clagid not configured on peer", "warning"), ("conflicts", "conflict: lacp partner mac mismatch", "warning"),
                                   ("protoDown", "proto-down: init-delay", "warning"), ("protoDown", "proto-down: init, init-delay", "warning"),
                                   ("protoDownReason", "proto-down: vlan mismatch", "critical"), ("protoDown", "proto-down: init-delay, duplicate-partner-mac", "critical"),
                                   ("protoDown", "proto-down: vxlan-single, anycast-ip-mismatch", "critical")):
            with self.subTest(text):
                value = text.split(": ", 1)[1]
                broken = {"bond1": {"clagId": 1, "operstate": "up", "peerIf": "bond1", "status": "dual", field: value if field == "protoDownReason" else value.split(", ")}}
                self.assertEqual(self.grade(first=device(clag(interfaces=broken))), (level, ["bond1: " + text]))
        # Both at once: what it holds down decides
        both = {"bond1": {"clagId": 1, "operstate": "up", "peerIf": "bond1", "status": "dual", "conflicts": ["duplicate lacp partner mac"], "protoDown": ["duplicate-partner-mac"]}}
        self.assertEqual(self.grade(first=device(clag(interfaces=both)))[0], "critical")

    def test_what_clagd_finds_different_between_the_two_switches(self):
        """It stands in the answer of 5.1 and later, and the pair was healthy."""
        def with_conflicts(lines, *names, here="9216", there="1500"):
            answer = json.loads("\n".join(lines))
            answer["globalConflicts"] = [{"name": name, "local": here, "peer": there, "description": text} for name, text in names]
            return device(json.dumps(answer, indent=4).splitlines())
        other = clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04")
        mtu, priority = ("peerlink-mtu", "Peerlink MTU mismatch between clag peers"), ("bridge-priority", "bridge stp priority mismatch between clag peers")
        self.assertEqual(self.grade(first=with_conflicts(clag(), mtu), second=with_conflicts(other, mtu, priority, here="1500", there="9216")),
                         ("warning", ["clagd on border-01: Peerlink MTU mismatch between clag peers (9216 here, 1500 there)",
                                      "clagd on border-02: bridge stp priority mismatch between clag peers (1500 here, 9216 there)"]))
        # One switch of the pair is upgraded before the other
        self.assertEqual(self.grade(first=with_conflicts(clag(), ("clag-pkg-version", "clag package version mismatch between clag peers"))), ("healthy", []))
        self.assertEqual(self.grade(first=with_conflicts(clag(), ("peerlink-native-vlan", "native vlan not configured on peerlink"), here="-", there="1")),
                         ("warning", ["clagd on border-01: native vlan not configured on peerlink"]))

    def test_static_and_lacp_on_one_mlag_are_not_compatible(self):
        static = [line.replace("IEEE 802.3ad Dynamic link aggregation", "load balancing (xor)")
                  for line in bonding_file() if not line.startswith("LACP rate:")]
        first = device(peerlink=(2, bonding_file()), bond1=(2, static))
        level, reasons = self.grade(first=first)
        self.assertEqual(level, "warning")
        self.assertIn("bond mode mismatch", str(reasons))
        second = device(clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04"),
                        peerlink=(2, bonding_file()), bond1=(2, static))
        self.assertEqual(self.grade(first=first, second=second), ("healthy", []))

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

    def test_kernel_bond_failure_overrules_clagd_up(self):
        for condition, body in (("Down", bonding_file(mii="down", member_mii="down")),
                                ("No members", bonding_file(members=()))):
            row, = pair(first=device(peerlink=(2, bonding_file()), bond1=(2, body)))
            self.assertEqual(row["severity"], "warning")
            self.assertEqual(row["interfaces"][0]["severity"], "warning")
            self.assertIn(condition + " (clagd reports up)", row["reasons"][0])

    def test_missing_bond_records_are_coverage_gaps_not_peerlink_outages(self):
        for body in ([], bonds(peerlink=(2, []), bond1=(2, bonding_file())),
                     bonds(peerlink=(2, bonding_file())), bonds(bond1=(2, bonding_file()))):
            first = mlag_analysis.parse_device(clag(), body, require_response=True)
            reason = evpn_mh.mlag_coverage_failure({"mlag": first})
            self.assertIn("bond data unavailable", reason)
            level, reasons = self.grade(first=first)
            self.assertEqual(level, "warning")
            self.assertNotIn("is down", str(reasons))

    def test_unilateral_id_cannot_steal_another_switches_peer(self):
        sides = {"a": device(clag(our="aa", peer="bb")),
                 "b": device(clag("secondary", our="bb", peer="cc"))}
        bad, = mlag_analysis.correlate(sides)
        self.assertEqual(bad["severity"], "critical")
        self.assertIn("peer ID cc does not match a ID aa", bad["reasons"][0])
        sides["c"] = device(clag(our="cc", peer="bb"))
        stray, correct = mlag_analysis.correlate(sides)
        self.assertEqual((stray["key"], stray["severity"]), ("a|", "warning"))
        self.assertEqual((correct["key"], correct["severity"]), ("c|b", "healthy"))

    def test_pair_that_lost_its_peer_is_still_one_row(self):
        # Neither switch names the other any more (clagd writes zeros); they share the system MAC
        for nobody in ("", "00:00:00:00:00:00"):
            with self.subTest(nobody):
                rows = mlag_analysis.correlate({
                    "border-01": device(clag(peer=nobody, alive=False)),
                    "border-02": device(clag("secondary", our="48:b0:2d:00:02:5c", peer=nobody, alive=False)),
                    "leaf-01": device(clag(our="aa", peer=nobody, sys_mac="44:38:39:ff:00:77")),
                })
                self.assertEqual([[side["hostname"] for side in row["sides"]] for row in rows],
                                 [["border-01", "border-02"], ["leaf-01"]])
                self.assertEqual(rows[0]["severity"], "critical")

    def test_two_switches_that_lost_each_other_and_both_lead_are_named(self):
        nobody = "00:00:00:00:00:00"
        level, reasons = self.grade(
            first=device(clag(peer=nobody, alive=False, backup=False)),
            second=device(clag("primary", our="48:b0:2d:00:02:5c", peer=nobody, alive=False, backup=False)))
        self.assertEqual(level, "critical")
        self.assertIn("both switches are primary", reasons)

    def test_peer_outside_the_collection(self):
        rows = mlag_analysis.correlate({"border-01": device()})
        self.assertEqual(rows[0]["dual"], 0)
        self.assertEqual((rows[0]["severity"], rows[0]["reasons"], len(rows[0]["sides"])),
                         ("warning", ["the peer switch is not in the collection"], 1))
        # A switch of the inventory was not read: that is the peer
        (row,) = mlag_analysis.correlate({"border-01": device()}, unread=True)
        self.assertEqual((row["severity"], row["reasons"]), ("partial_data", ["the peer switch was not read in this scan"]))
        self.assertEqual({name: count for name, count in mlag_analysis.summary_counts([row]).items() if count},
                         {"pairs": 1, "interfaces": 1})
        view = mlag_analysis.render_view([row], updated="")
        self.assertIn('badge-partial_data">PARTIAL DATA<', view)
        self.assertIn('id="mlag-pairs-label">MLAG Pairs (1 partial data)</div>', view)      # on no other card
        (row,) = mlag_analysis.correlate({"border-01": device(clag(alive=False))}, unread=True)
        self.assertEqual(row["severity"], "critical")

    def test_interface_on_one_switch_only(self):
        row, = pair(second=device(clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04",
                                      interfaces={})))
        self.assertEqual((row["severity"], row["reasons"]),
                         ("warning", ["bond1: configured on one switch of the pair only"]))
        self.assertEqual(row["dual"], 0)

    def test_bonds_of_one_mlag_id_are_one_interface_whatever_their_names(self):
        up = {"clagId": 17, "operstate": "up", "status": "dual"}
        rows = pair(
            device(clag(interfaces={"bond10": dict(up, peerIf="bond20")}),
                   peerlink=(2, bonding_file()), bond10=(2, bonding_file(members=(("swp1", 0),)))),
            device(clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04",
                        interfaces={"bond20": dict(up, peerIf="bond10")}),
                   peerlink=(2, bonding_file()), bond20=(2, bonding_file(members=(("swp1", 0),)))))
        (row,) = rows
        self.assertEqual((row["severity"], row["reasons"], row["dual"]), ("healthy", [], 1))
        (interface,) = row["interfaces"]
        self.assertEqual((interface["name"], interface["severity"]), ("bond10 / bond20", "healthy"))
        # Each switch keeps the name the bond has there, and its own bond.
        self.assertEqual([side["name"] for side in interface["sides"]], ["bond10", "bond20"])
        self.assertTrue(all(side["present"] and side["bond"] for side in interface["sides"]))

    def test_a_bond_of_another_mlag_id_is_no_partner_even_under_the_same_name(self):
        rows = pair(
            device(clag(interfaces={"bond1": {"clagId": 1, "operstate": "up", "status": "single"}})),
            device(clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04",
                        interfaces={"bond1": {"clagId": 2, "operstate": "up", "status": "single"}})))
        names = [(item["name"], [side["present"] for side in item["sides"]])
                 for item in rows[0]["interfaces"]]
        self.assertEqual(names, [("bond1", [True, False]), ("bond1", [False, True])])
        self.assertEqual(rows[0]["severity"], "warning")

    def test_a_bond_without_an_mlag_id_is_paired_by_its_name(self):
        plain = {"operstate": "up", "status": "dual"}
        rows = pair(device(clag(interfaces={"bond1": plain})),
                    device(clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04",
                                interfaces={"bond1": plain})))
        (interface,) = rows[0]["interfaces"]
        self.assertEqual((interface["name"], [side["present"] for side in interface["sides"]]),
                         ("bond1", [True, True]))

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


class CollectionFailureTest(unittest.TestCase):
    """clagctl that returned nothing is said, and hides no pair that was read."""

    def marked(self, marker, clag_lines=()):
        text = snapshot_text(clag_lines, bonds(peerlink=(2, bonding_file()),
                                               bond1=(2, bonding_file(members=(("swp1", 0),)))))
        return text.replace("__NFA_EVPN_MH_COVERAGE__:MLAG:OK", "__NFA_EVPN_MH_COVERAGE__:MLAG:" + marker)

    def test_unreadable_success_is_a_failure_but_absence_is_not(self):
        for marker, reason in (("ABSENT", ""),
                               ("ERROR", "MLAG state not collected (clagctl returned nothing)")):
            with self.subTest(marker=marker):
                snapshot = evpn_mh.parse_snapshot(self.marked(marker))
                self.assertEqual(evpn_mh.mlag_coverage_failure(snapshot), reason)
        # clagd that is not running answers, and is no failure.
        answered = evpn_mh.parse_snapshot(self.marked(
            "OK", ['{"errorMsg": "Unable to communicate with clagd. Is it running?"}']))
        self.assertEqual(evpn_mh.mlag_coverage_failure(answered), "")
        for body in ([], ['{"status":{'], ['{"status":{}}'], ['{"errorMsg":"unexpected"}']):
            incomplete = evpn_mh.parse_snapshot(self.marked("OK", body))
            self.assertIn("MLAG state unreadable", evpn_mh.mlag_coverage_failure(incomplete))
            self.assertIn("bond1", incomplete["mlag"]["bonds"])
        for body in (clag(), ['{"errorMsg": "clagd is not running"}']):
            answered = evpn_mh.parse_snapshot(self.marked("OK", body))
            self.assertEqual(evpn_mh.mlag_coverage_failure(answered), "")
        self.assertEqual(evpn_mh.mlag_coverage_failure({}), "")

    def test_the_report_names_the_switch_and_keeps_the_pairs_that_were_read(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "monitor-results" / "evpn-mh-data"
            data.mkdir(parents=True)
            (data / "border-01_evpn_mh.txt").write_text(self.marked("OK", clag()))
            (data / "border-02_evpn_mh.txt").write_text(self.marked(
                "OK", clag("secondary", our="48:b0:2d:00:02:5c", peer="48:b0:2d:00:00:04")))
            (data / "leaf-07_evpn_mh.txt").write_text(self.marked("ERROR"))
            (data / "leaf-08_evpn_mh.txt").write_text(self.marked("ABSENT"))
            statuses = {name: "OK" for name in ("border-01", "border-02", "leaf-07", "leaf-08")}
            with mock.patch.object(evpn_mh, "read_asset_snapshot", return_value=(statuses, 1.0, True)), \
                    mock.patch.object(evpn_mh, "asset_snapshot_is_valid", return_value=True), \
                    mock.patch.object(evpn_mh, "asset_snapshot_is_authoritative", return_value=True), \
                    mock.patch.object(evpn_mh, "is_current_collection", return_value=True):
                self.assertTrue(evpn_mh.process_evpn_mh_data_files(str(data)))
            page = (data.parent / "evpn-mh-analysis.html").read_text()
        self.assertIn('<body data-coverage-status="partial">', page)
        self.assertEqual(page.count("leaf-07: MLAG state not collected (clagctl returned nothing)"), 2)
        self.assertNotIn("leaf-08:", page)
        # The pair that was read is there, healthy.
        self.assertIn('id="mlag-pairs">1<', page)
        self.assertIn('<td class="cell-device">border-01 (primary)</td>', page)
        self.assertIn('id="mlag-healthy">1<', page)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TableFilterTest(unittest.TestCase):
    """What the CSV holds and the cards count is what the table shows."""

    HARNESS = r"""
const rows = __ROWS__;
const made = (index, row) => ({
  dataset: { mlag: String(index), status: row.severity }, style: { display: '' },
  _classes: new Set(), _attributes: {},
  classList: { contains(name) { return this.owner._classes.has(name); } },
  getAttribute(name) { return this._attributes[name] ?? null; },
  remove() {},
});
const table = rows.map((row, index) => made(index, row));
table.forEach(row => { row.classList.owner = row; });
const cards = {};
let saved = null;
globalThis.window = globalThis;
globalThis.document = {
  querySelectorAll: selector => selector === '#mlag-body tr.mlag-row' ? table : [],
  getElementById: id => id === 'mlag-body' ? null
    : (cards[id] || (cards[id] = { textContent: '', classList: { add() {}, remove() {} }, addEventListener() {} })),
  createElement: () => ({ click() {}, set href(value) {}, set download(value) {} }),
};
globalThis.nfaCSV = (csv) => { saved = csv; };
globalThis.URL = { createObjectURL: () => 'blob:', revokeObjectURL() {} };
globalThis.esc = value => String(value);
__SCRIPT__
const csvDevices = () => { downloadMlagCSV(); return saved.split('\n').slice(1).map(line => line.split('","')[0].slice(1)); };
const counted = () => ['pairs', 'healthy', 'warning', 'critical', 'interfaces', 'single'].map(name => Number(cards['mlag-' + name].textContent));
const out = {};
recountMlagCards();
out.all = { devices: [...new Set(csvDevices())], cards: counted() };
setMlagStatus('critical');
out.critical = { devices: csvDevices(), lines: saved.split('\n').length, cards: counted() };
setMlagStatus('');
// The lifecycle scope of the page keeps the first pair only.
table.forEach((row, index) => { row._attributes['data-lifecycle-scoped-row'] = '1'; if (index) row._classes.add('nfa-lifecycle-hidden'); });
recountMlagCards();
out.scoped = { devices: [...new Set(csvDevices())], cards: counted() };
out.label = [cards['mlag-pairs-label'].textContent];
MLAG_ROWS[0].severity = 'partial_data';
recountMlagCards();
out.label.push(cards['mlag-pairs-label'].textContent);
// A column filter of the table hides it as well.
table[0]._classes.add('tf-hidden');
out.filtered = { lines: (downloadMlagCSV(), saved.split('\n').length) };
console.log(JSON.stringify(out));
"""

    def test_csv_and_cards_follow_the_filter_and_the_scope(self):
        single = {"clagId": 1, "operstate": "up", "status": "single"}
        rows = mlag_analysis.correlate({
            "a1": device(clag(our="aa", peer="ab")), "a2": device(clag("secondary", our="ab", peer="aa")),
            "b1": device(clag(our="ba", peer="bb", interfaces={"bond1": single})),
            "b2": device(clag("secondary", our="bb", peer="ba", interfaces={})),
        })
        self.assertEqual([row["severity"] for row in rows], ["warning", "healthy"])
        page = mlag_analysis.render_view(rows, updated="now")
        script = re.search(r"<script>(.*?)</script>", page, re.S).group(1)
        program = self.HARNESS.replace("__ROWS__", json.dumps(rows)).replace("__SCRIPT__", script)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mlag.js"
            path.write_text(program, encoding="utf-8")
            result = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["all"], {"devices": ["b1", "b2", "a1", "a2"], "cards": [2, 1, 1, 0, 2, 1]})
        # No pair is critical: the header line alone, and the cards as they were.
        self.assertEqual(out["critical"], {"devices": [], "lines": 1, "cards": [2, 1, 1, 0, 2, 1]})
        self.assertEqual(out["scoped"], {"devices": ["b1", "b2"], "cards": [1, 0, 1, 0, 1, 1]})
        self.assertEqual(out["filtered"], {"lines": 1})
        self.assertEqual(out["label"], ["MLAG Pairs", "MLAG Pairs (1 partial data)"])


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
