#!/usr/bin/env python3
"""A heading or a port of a cabling plan that NFA cannot place is named, never guessed.

Structured cabling has its patch panels between the two switches, and NFA took "Dest Panel Port"
for the far port: a fabric that was cabled right had a Port Mismatch on every cable, and neither
the upload nor Validate had said anything. Of a server with its two cables in one row it read the
first, or made one cable from Switch A to Switch B that nobody has. And the port 49 of a plan that
writes it 49/1 was swp49s0 in topology.dot, although the last scan lists swp49.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import time
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent / "html"))
sys.path.insert(0, str(SCRIPT_DIR))

import ai_generate  # noqa: E402
import ai_p2p  # noqa: E402
import test_inventory_api as inventory_tests  # noqa: E402  (the program of inventory-api.sh)
from test_a_plan_loses_no_cable import Sheet, parse  # noqa: E402


def read(headings, *rows, above=()):
    """([(device, port, device, port)], warnings) of one sheet."""
    plan = parse(Sheet("Cables", [*above, headings.split("|"), *(row.split("|") for row in rows)]))
    return ([(c["source_name"], c["source_port"], c["dest_name"], c["dest_port"]) for c in plan["connections"]],
            plan["warnings"])


class HeadingTests(unittest.TestCase):
    CABLE = ("leaf01", "swp49", "spine01", "swp1")

    def test_the_panels_between_two_switches_are_passed_over(self):
        for headings in ("Source Device|Source Port|Source Panel|Source Panel Port|Dest Panel|Dest Panel Port|Dest Device|Dest Port",
                         "Source Device|Source Port|Patch Panel A|PP Port A|Patch Panel B|PP Port B|Dest Device|Dest Port",
                         "Device A|Port A|Panel A|Panel Port A|Panel B|Panel Port B|Device B|Port B",
                         "A-End Device|A-End Port|A-End Patch Panel|A-End Panel Port|Z-End Patch Panel|Z-End Panel Port|Z-End Device|Z-End Port",
                         "Name|Port|Patch Panel|Panel Port|Patch Panel|Panel Port|Name|Port",
                         "Switch|Switch Port|ODF|ODF Port|ODF|ODF Port|Spine|Spine Port",
                         "Switch|Front Panel Port|Patchpanel|Patchpanel Port|Patchpanel|Patchpanel Port|Spine|Port",
                         "Hostname|Interface|Patch Panel|PP Port|Patch Panel|PP Port|Hostname|Interface",
                         "Switch|Interface|Source PP|Source PP Port|Dest PP|Dest PP Port|Server|Interface",
                         "Device|Port|Patch Panel A|PP Port A|Patch Panel B|PP Port B|Device|Port"):
            with self.subTest(headings):
                self.assertEqual(read(headings, "leaf01|swp49|PP-R01|11|PP-R09|12|spine01|swp1"), ([self.CABLE], []))
        cables, warnings = read("Name|Port|Panel|Panel Port|Panel|Panel Port|Name|Port", "leaf01|swp49|PP-R01|11|PP-R09|12|spine01|swp1",
                                above=(["Source", None, None, None, "Destination"],))
        self.assertEqual((cables, warnings), ([self.CABLE], []))

    def test_a_sheet_with_one_kind_of_ports_is_read(self):
        for headings in ("Source Switch|Source Breakout Port|Dest Switch|Dest Breakout Port", "Source Switch|Source Panel Port|Dest Switch|Dest Panel Port",
                         "Switch|Breakout Port|Server|NIC", "Name|LAG Port|Name|LAG Port", "Device A|Breakout Port A|Device B|Breakout Port B",
                         "Hostname|Interface|Switch Name|Switch Interface"):
            with self.subTest(headings):
                self.assertEqual(read(headings, "leaf01|swp49|spine01|swp1"), ([self.CABLE], []))
        for headings in ("Device|QSFP Port|Device|QSFP Port|Interface", "Node|Uplink Port|Node2|Uplink Port2|Physical Port", "Name|Interface|Name|Interface|Port"):
            self.assertEqual(read(headings, "leaf01|swp49|spine01|swp1|x")[0], [self.CABLE], headings)
        cables, warnings = read("Switch|Breakout Port|Server|NIC|BMC Port", "leaf01|swp1s0|srv01|ens1f0|bmc")
        self.assertEqual((cables, len(warnings)), ([("leaf01", "swp1s0", "srv01", "ens1f0")], 1))
        self.assertIn("'BMC Port' is not read", warnings[0])
        self.assertEqual(read("Host|Breakout Port|Physical Port|Peer Host|Peer Breakout Port", "leaf01|swp49|x|spine01|swp1")[0], [self.CABLE])
        # The port of a panel is not that of the far switch, which this sheet does not have
        cables, warnings = read("Source Device|Source Port|Dest Device|Dest Panel Port", "leaf01|swp49|spine01|12")
        self.assertEqual((cables, "the two ends of a cable were not recognised" in " ".join(warnings)), ([], True))

    def test_the_two_ends_as_netbox_calls_them(self):
        """A column with the name of the cable, the rack or the system stands beside them."""
        for headings in ("A Device|A Port|B Device|B Port", "Device A|Port A|Device B|Port B", "A Device|A Port|A Type|B Device|B Port|B Type"):
            row = "leaf01|swp49|interface|spine01|swp1|interface" if "Type" in headings else "leaf01|swp49|spine01|swp1"
            for more in ("Name", "System", "Host", "Node"):
                with self.subTest(headings, more=more):
                    self.assertEqual(read(more + "|" + headings, "C-0001|" + row)[0], [self.CABLE])
                    self.assertEqual(read(headings + "|" + more, row + "|C-0001")[0], [self.CABLE])

    def test_another_port_of_the_device_is_no_end_and_is_named(self):
        for headings, row, left in (
                ("Switch|Console Port|Switch Port|Server|NIC", "leaf01|ttyS1|swp1|srv01|eth1", "'Console Port' is"),
                ("Server|BMC Port|NIC|Switch|Switch Port", "srv01|bmc|eth1|leaf01|swp1", "'BMC Port' is"),
                ("Device|Mgmt Port|Port|Peer Device|Peer Port", "leaf01|eth0|swp1|srv01|eth1", "'Mgmt Port' is"),
                ("Server|Server Port|NIC|Switch|Switch Port", "srv01|eth1|CX7-1|leaf01|swp1", "'NIC' is"),
                ("Switch|Switch Port|Breakout Port|LAG Port|Server|Server Port", "leaf01|swp1|2|Po1|srv01|eth1", "'Breakout Port', 'LAG Port' are"),
                ("Switch|Port|Lane|Server|NIC", "leaf01|swp1|2|srv01|eth1", "'Lane' is"),
                # The first one behind its own device, and what is for the service last
                ("Switch|Switch Port|Server|GPU Port|LAG Port", "leaf01|swp1|srv01|eth1|bond0", "'LAG Port' is"),
                ("Switch|Switch Port|Server|BMC Port|Bond Port", "leaf01|swp1|srv01|eth1|bond0", "'Bond Port' is"),
                ("Switch|Port|Server|NIC|Port", "leaf01|swp1|srv01|eth1|1", "'Port' is"),
                ("Server|NIC|Port|Switch|Port", "srv01|eth1|1|leaf01|swp1", "'Port' is"),
                ("Hostname|Interface|Switch Name|Switch Interface|LAG Port", "srv01|eth1|leaf01|swp1|Po1", "'LAG Port' is"),
                ("Server|Console Port|GPU Port|Switch|Switch Port", "srv01|ttyS1|eth1|leaf01|swp1", "'Console Port' is"),
                ("Hostname|NIC|Patch Panel|PP Port|Hostname|Port|Console Port", "srv01|eth1|PP-1|11|leaf01|swp1|ttyS1", "'Console Port' is")):
            with self.subTest(headings):
                cables, warnings = read(headings, row)
                self.assertEqual({cables[0][:2], cables[0][2:]}, {("leaf01", "swp1"), ("srv01", "eth1")})
                self.assertEqual(len(warnings), 1)
                self.assertIn("sheet 'Cables': %s not read. A row is one cable, from " % left, warnings[0])
        # The only port of its end is that end, as the sheet of a management network has it
        self.assertEqual(read("Server|BMC Port|Switch|Switch Port", "srv01|bmc|oob01|swp1"), ([("srv01", "bmc", "oob01", "swp1")], []))

    def test_the_second_cable_of_a_row_is_named(self):
        both = "srv01|eth1|leaf01|swp1|srv01|eth2|leaf02|swp1"
        # Excel puts a number behind a heading that is there twice
        for headings in ("Server|NIC|Switch|Switch Port|Server2|NIC2|Switch2|Switch Port2", "Name|Port|Name2|Port2|Name3|Port3|Name4|Port4",
                         "Source Name|Source Port|Dest Name|Dest Port|Source Name2|Source Port2|Dest Name2|Dest Port2"):
            with self.subTest(headings):
                cables, warnings = read(headings, both)
                self.assertEqual(cables, [("srv01", "eth1", "leaf01", "swp1")])
                self.assertIn("a second cabling table stands to the right of the first one", warnings[0])
        cables, warnings = read("Server|NIC|Switch|Switch Port|NIC2|Switch2|Switch Port2", "srv01|eth1|leaf01|swp1|eth2|leaf02|swp1")
        self.assertEqual(cables, [("srv01", "eth1", "leaf01", "swp1")])
        self.assertEqual(warnings, ["sheet 'Cables': 'NIC2', 'Switch2', 'Switch Port2' are not read. A row is one cable, "
                                    "from 'Server' 'NIC' to 'Switch' 'Switch Port'"])

    def test_no_cable_is_made_up_between_the_two_switches_of_a_server(self):
        for headings, row in (("Server|Switch A|Port A|Switch B|Port B", "srv01|leaf01|swp1|leaf02|swp1"),
                              ("Server|Leaf 1|Port 1|Leaf 2|Port 2", "srv01|leaf01|swp1|leaf02|swp1"),
                              ("Hostname|Port A|Leaf A|Leaf A Port|Port B|Leaf B|Leaf B Port", "srv01|eth1|leaf01|swp1|eth2|leaf02|swp1"),
                              ("Server|NIC1|Switch1|Switch1 Port|Server|NIC2|Switch2|Switch2 Port", "srv01|eth1|leaf01|swp1|srv01|eth2|leaf02|swp1"),
                              ("Server|NIC A|ToR A|ToR A Port|Server|NIC B|ToR B|ToR B Port", "srv01|eth1|leaf01|swp1|srv01|eth2|leaf02|swp1")):
            with self.subTest(headings):
                cables, warnings = read(headings, row)
                self.assertEqual(cables, [])
                self.assertIn("sheet 'Cables': has device and port columns (%s) but the two ends of a cable were not recognised"
                              % headings.replace("|", ", "), warnings[-1])

    def test_such_a_table_below_another_one_is_not_read_with_the_columns_of_that_one(self):
        cables, warnings = read("Source Device|Source Port|Dest Device|Dest Port", "leaf01|swp49|spine01|swp1", "Server|Switch A|Port A|Switch B|Port B",
                                "srv01|leaf01|swp1|leaf02|swp1", "Source Device|Source Port|Dest Device|Dest Port", "leaf02|swp49|spine01|swp2")
        self.assertEqual(cables, [self.CABLE, ("leaf02", "swp49", "spine01", "swp2")])
        self.assertEqual(len(warnings), 1)
        self.assertIn("sheet 'Cables', row 3: has device and port columns (Server, Switch A, Port A, Switch B, Port B)", warnings[0])
        # Nor where the columns of the one below stand elsewhere: NFA asks for a second table to be put there
        above = "Source Rack|Source Device|Source Port|Dest Device|Dest Port", "R1|leaf01|swp49|spine01|swp1", ""
        for headings in ("Switch|Switch Port|Server|NIC", "Source Device|Source Port|Dest Device|Dest Port", "Device|Port|Device|Port", "|Switch|Switch Port|Host|NIC"):
            row = "leaf02|swp1|srv01|eth1"
            self.assertEqual(read(*above, headings, "|" * headings.startswith("|") + row), ([self.CABLE, tuple(row.split("|"))], []), headings)
        for headings in ("Server|NIC|Switch A|Port|Switch B|Port", "Switch|Switch Port|VLAN|Description", "|Switch|Switch Port|VLAN|Description",
                         "|Switch|Interface|IPv4 Address|VRF", "|Device|Interface|IP|Peer", "|Switch|Port|Server|VLAN"):
            cables, warnings = read(*above, headings, "|" * headings.startswith("|") + "srv01|eth0|100|web|leaf02|swp1")
            self.assertEqual((cables, len(warnings)), ([self.CABLE], 1), headings)
            self.assertIn("sheet 'Cables', row 4: has device and port columns (%s)" % headings.strip("|").replace("|", ", "), warnings[0])
        # Devices that are called so
        rows = "R3|Switch 1|Port 5|Server 1|Port 2", "R3|leaf01|swp3|Server 3|Port 1", "R3|Switch 3|Port 7|leaf02|swp9"
        self.assertEqual(read(*above, *rows), ([self.CABLE, *(tuple(row.split("|")[1:]) for row in rows)], []))
        # A row that is not planned yet, or whose devices have no better names, ends no table
        for odd in ("TBD|TBD|Server|NIC", "Firewall|LAN Port|Switch|Uplink Port", "Switch|Mgmt Port|Firewall|Mgmt Port", "Spare||Server|NIC", "Server|iLO Port||"):
            cables, warnings = read("Source Device|Source Port|Dest Device|Dest Port", "leaf01|swp49|spine01|swp1", odd, "leaf02|swp49|spine01|swp2")
            self.assertTrue({self.CABLE, ("leaf02", "swp49", "spine01", "swp2")} <= set(cables), (odd, cables, warnings))
        # Nor in silence when it is the first one of the sheet
        cables, warnings = read("Server|Switch A|Port A|Switch B|Port B", "srv01|leaf01|swp1|leaf02|swp1", "Source Device|Source Port|Dest Device|Dest Port",
                                "leaf01|swp49|spine01|swp1")
        self.assertEqual((cables, len(warnings)), ([self.CABLE], 1))
        self.assertIn("sheet 'Cables', row 1: ", warnings[0])


class PortTests(unittest.TestCase):
    """What the last LLDP run lists decides, for 49/1 as for 49/1/1."""

    def plan(self, *cables):
        return ai_p2p.load_connections([dict(zip(("source_name", "source_port", "dest_name", "dest_port"), cable), row_number=row)
                                        for row, cable in enumerate(cables, 2)])

    def dot(self, plan, live=None, scope="sw-to-sw", **more):
        return [line for line in ai_generate.p2p_to_topology_dot(plan, live_ports=live, scope=scope, **more).splitlines() if " -- " in line]

    def test_an_unsplit_port_that_is_written_with_a_lane(self):
        for written in ("49/1", "49-1", "49/1/1"):
            plan = self.plan(("leaf01", written, "spine01", "1"))
            for live, name in ((["swp49", "swp50"], "swp49"), (["swp49s0", "swp49s1"], "swp49s0"), ([], "swp49s0"), (None, "swp49s0")):
                with self.subTest(written=written, live=live):
                    ports = None if live is None else {"leaf01": live, "spine01": ["swp1"]}
                    self.assertEqual(self.dot(plan, ports), ['"leaf01":"%s" -- "spine01":"swp1"' % name])
                    self.assertEqual(ai_generate.validate_p2p(plan, live_ports=ports)["issues"], [])
        # The plan that writes the whole port beside it as 50 means a lane, and says so. 1 to 48 have no lanes on a switch with 48 of them for SFP
        for others, name in ((("50",), "swp49s0"), (("swp50", "1"), "swp49s0"), (("1", "48"), "swp49"), (("swp50s0",), "swp49"), (("50/1",), "swp49"),
                             (("50/1", "48/1", "65"), "swp49")):       # the one port of an SN5600 that is for SFP
            with self.subTest(others):
                plan = self.plan(("leaf01", "49/1", "spine01", "1"), *(("leaf01", port, "spine02", str(row)) for row, port in enumerate(others, 1)))
                self.assertIn('"leaf01":"%s" -- "spine01":"swp1"' % name, self.dot(plan, {"leaf01": ["swp%d" % port for port in range(1, 51)]}))
        # One cable on two sheets is one port, and two cables are a mistake that Validate names
        same, other = (self.plan(("leaf01", "49/1", "spine01", "1/1"), ("leaf01", "swp49", far, "swp1")) for far in ("spine01", "spine02"))
        self.assertEqual(self.dot(same), ['"leaf01":"swp49" -- "spine01":"swp1"'])
        self.assertEqual([[issue["kind"] for issue in ai_generate.validate_p2p(plan)["issues"]] for plan in (same, other)], [["duplicate-record"], ["breakout-conflict"]])
        with self.assertRaisesRegex(ValueError, "leaf01 port swp49 is cabled both whole and as breakout"):
            self.dot(other)
        # Two lanes in the plan are a port that is to be split, and swp49s0 is a name that somebody wrote
        both = self.plan(("leaf01", "49/1", "spine01", "1"), ("leaf01", "49/2", "spine02", "1"))
        self.assertEqual(self.dot(both, {"leaf01": ["swp49"]}), ['"leaf01":"swp49s0" -- "spine01":"swp1"', '"leaf01":"swp49s1" -- "spine02":"swp1"'])
        self.assertEqual(self.dot(self.plan(("leaf01", "swp49s0", "spine01", "1")), {"leaf01": ["swp49"]}), ['"leaf01":"swp49s0" -- "spine01":"swp1"'])
        # Validate says of both that the switch has no such port yet, as it does of 49/1/1 and 49/1/2
        issues = ai_generate.validate_p2p(both, live_ports={"leaf01": ["swp49"]})["issues"]
        self.assertEqual([issue["kind"] for issue in issues], ["breakout-lane-unconfirmed"] * 2)
        self.assertIn("leaf01 port 49/2 maps to swp49s1, which is absent from the reported ports on this cage (swp49)", issues[1]["message"])

    def test_the_label_of_a_switch_finds_its_ports(self):
        self.assertEqual(self.dot(self.plan(("LEAF-A", "49/1", "spine01", "1")), {"leaf01": ["swp49"]}, device_aliases={"leaf-a": "leaf01"}),
                         ['"leaf01":"swp49" -- "spine01":"swp1"'])

    def test_slot_and_port_of_another_make_are_no_lanes(self):
        for slot in ("1", "1/1"):
            plan, unread = self.plan(("leaf01", slot + "/1", "spine01", "1"), ("leaf01", slot + "/49", "spine01", "2"), ("leaf01", "swp50", "spine01", "3")), []
            self.assertEqual(self.dot(plan, unread=unread), ['"leaf01":"%s/1" -- "spine01":"swp1"' % slot, '"leaf01":"%s/49" -- "spine01":"swp2"' % slot,
                                                            '"leaf01":"swp50" -- "spine01":"swp3"'])
            issue, = ai_generate.validate_p2p(plan)["issues"]
            self.assertEqual((issue["kind"], issue["count"], [issue["message"]]), ("port-not-read", 2, unread))
            self.assertIn("leaf01 %s/1, leaf01 %s/49" % (slot, slot), issue["message"])
        # A stack of Catalyst switches: one such port of the out-of-band network stopped the whole plan
        plan, unread = self.plan(("leaf01", "48", "oob01", "1/0/24"), ("leaf02", "48", "oob01.lab", "2/0/1"), ("leaf03", "48", "oob02", "1/1/48")), []
        self.assertEqual(self.dot(plan, unread=unread), ['"leaf01":"swp48" -- "oob01":"1/0/24"', '"leaf02":"swp48" -- "oob01.lab":"2/0/1"', '"leaf03":"swp48" -- "oob02":"1/1/48"'])
        self.assertEqual((ai_generate.validate_p2p(plan)["issues"], unread), ([], []))
        plan = self.plan(("leaf01", "48", "oob01", "1/0/24"), ("leaf02", "48", "oob01", "1/1/1"))       # its module for uplinks
        self.assertEqual(self.dot(plan), ['"leaf01":"swp48" -- "oob01":"1/0/24"', '"leaf02":"swp48" -- "oob01":"1/1/1"'])
        # A chassis, and a stack of another maker: of the second slot and the second unit are only low ports in the plan
        for first, second in (("1/33", "2/3"), ("1/1/25", "2/1/5")):
            plan, unread = self.plan(("leaf01", "31", "core01", first), ("leaf01", "32", "core01", second), ("leaf01", "33/1", "spine01", "9/1")), []
            self.assertEqual(self.dot(plan, unread=unread)[:2], ['"leaf01":"swp31" -- "core01":"%s"' % first, '"leaf01":"swp32" -- "core01":"%s"' % second])
            self.assertEqual((ai_generate.validate_p2p(plan)["issues"], unread), ([], []))
            # A slip in the plan of a Cumulus switch takes no name from its other ports
            for more, live in (((), {"core01": ["swp1", "swp2s0"]}), ((("leaf02", "31", "core01", "20/1"),), None), ((("leaf02", "31", "core01", "3"),), None)):
                plan = self.plan(("leaf01", "31", "core01", first), ("leaf01", "32", "core01", second), *more)
                self.assertIn('"leaf01":"swp32" -- "core01":"swp2s%d"' % (int(second[-1]) - 1), self.dot(plan, live))
                self.assertEqual([issue["kind"] for issue in ai_generate.validate_p2p(plan, live_ports=live)["issues"] if issue["kind"] == "port-not-read"],
                                 ["port-not-read"])
        for port in ("1/0", "1/1/0", "1/0/1"):       # a lane that somebody counts from 0
            with self.assertRaisesRegex(ValueError, "numbers start at 1"):
                self.dot(self.plan(("leaf01", port, "spine01", "1"), ("leaf02", "48", "oob01", "1/0/24")))
        # Eight lanes are the most that a port has
        eight = self.plan(*(("leaf01", "1/%d" % lane, "srv%02d" % lane, "eth1") for lane in range(1, 9)))
        self.assertEqual(self.dot(eight, scope="full")[7], '"leaf01":"swp1s7" -- "srv08":"eth1"')
        self.assertEqual(ai_generate.validate_p2p(eight)["issues"], [])


class PreviewTests(unittest.TestCase):
    """Generate topology.dot in Inventory says what Validate says, for whoever goes there first."""

    setUpClass = inventory_tests.InventoryApiTests.__dict__["setUpClass"]
    setUp = inventory_tests.InventoryApiTests.setUp
    tearDown = inventory_tests.InventoryApiTests.tearDown
    run_api = inventory_tests.InventoryApiTests.run_api
    seed_version = inventory_tests.InventoryApiTests.seed_version
    set_active = inventory_tests.InventoryApiTests.set_active

    def test_the_last_scan_and_the_router_of_another_make(self):
        scan, created = "ab" * 16, time.strftime("%Y-%m-%d %H-%M-%S")
        results = self.root / "lldp-results"
        results.mkdir()
        (results / "lldp_results.ini").write_text("Created on %s\n# NFA LLDP scan: %s\n" % (created, scan), encoding="utf-8")
        (results / "lldp_neighbors.json").write_text(json.dumps({"created": created, "scan_id": scan, "ports": {
            "leaf01": {"swp49": {"oper": "UP"}, "swp50": {"oper": "UP"}}, "spine01": {"swp1": {"oper": "UP"}}}}), encoding="utf-8")
        (self.root / "devices.yaml").write_text("devices:\n  192.0.2.1: leaf01\n  192.0.2.2: spine01\n", encoding="utf-8")
        self.seed_version("p2p", "1700000001-aaaaaaaa.json", {"connections": [
            dict(source_name="leaf01", source_port=port, dest_name=far, dest_port=far_port, sheet_name="Leafs", row_number=row,
                 network_type="eth", connection_type="general")
            for row, port, far, far_port in ((2, "49/1", "spine01", "1/1"), (3, "50/1", "n9k-1", "1/49"))]})
        self.set_active("p2p", "1700000001-aaaaaaaa.json")
        preview = self.run_api("generate-topology", QS_SCOPE="sw-to-sw", QS_MODE="preview")
        self.assertIn('"leaf01":"swp49" -- "spine01":"swp1"', preview["preview"])
        self.assertIn('"leaf01":"swp50" -- "n9k-1":"1/49"', preview["preview"])
        # The port of another make can be compared as it is; on a switch of its own NFA says more
        self.assertEqual(len(preview["warnings"]), 1, preview["warnings"])
        self.assertIn("1 of the 3 switches in the plan are not in devices.yaml: n9k-1", preview["warnings"][0])


if __name__ == "__main__":
    unittest.main()
