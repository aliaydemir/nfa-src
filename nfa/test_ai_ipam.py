#!/usr/bin/env python3
"""Tests for the IPAM (IP-allocation design) workbook parser (html/ai_ipam.py)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "html"))

import ai_ipam  # noqa: E402
from test_ai_p2p import build_xlsx, check_real_workbooks  # noqa: E402


# ---------------------------------------------------------------------------
# Invented sheets in the layouts that address plans have
# ---------------------------------------------------------------------------

# Side-by-side repeated assignment blocks with
# a tbd IP, an invalid IP and a repeated header row inside the data area.
OOB_SHEET_ROWS = [
    ["DEVICE", "HOSTNAME", "INTERFACE", "IP ADDRESS", "MASK", "GATEWAY", "VLAN", "NOTE",
     None,
     "DEVICE", "HOSTNAME", "INTERFACE", "IP ADDRESS", "MASK", "GATEWAY", "VLAN", "NOTE"],
    ["GPU-2-1-Node-01", "GPU-2-1-Node-01", "BMC", "10.20.0.11", "/23", "10.20.1.254", "VLAN_8", None,
     None,
     "GPU-2-1-Node-01", "GPU-2-1-Node-01", "BF3BMC", "172.16.40.11", "/23", "172.16.41.254", "VLAN_4", None],
    ["GPU-2-1-Node-02", "GPU-2-1-Node-02", "BMC", "10.20.0.12", "/23", "10.20.1.254", "VLAN_8", None,
     None,
     "GPU-2-1-Node-02", "GPU-2-1-Node-02", "BF3BMC", "172.16.40.12", "/23", "172.16.41.254", "VLAN_4", None],
    ["DEVICE", "HOSTNAME", "INTERFACE", "IP ADDRESS", "MASK", "GATEWAY", "VLAN", "NOTE",
     None,
     "DEVICE", "HOSTNAME", "INTERFACE", "IP ADDRESS", "MASK", "GATEWAY", "VLAN", "NOTE"],
    ["GPU-2-1-Node-03", "GPU-2-1-Node-03", "BMC", "TBD", "/23", "10.20.1.254", "VLAN_8", None,
     None,
     "GPU-2-1-Node-03", "GPU-2-1-Node-03", "BF3BMC", "10.20.0.999", "/23", "172.16.41.254", "VLAN_4", None],
    ["GPU-2-1-Node-04", "GPU-2-1-Node-04", "BMC", "10.20.0.14", "/23", "10.20.1.254", "VLAN_8", None,
     None,
     "GPU-2-1-Node-04", "GPU-2-1-Node-04", "BF3BMC", "172.16.40.14", "/23", "172.16.41.254", "VLAN_4", None],
]

# Subnet catalog followed by a second stacked
# mini-table with a different catalog header and then a hostname/ASN table.
RANGES_SHEET_ROWS = [
    ["VRF", "VLAN", "Network", "Network GW", "Purpose", "Description"],
    ["tenant30", "VLAN_8", "10.20.0.0/23", "10.20.1.254", "Compute Management BMC", "note"],
    ["default", "N/A", "172.16.2.X/32", "N/A", "SuperPOD loopbacks", "template row"],
    ["L2-ONLY", "VLAN_69", "L2-ONLY", "L2-ONLY", "Storage VLAN", ""],
    [],
    ["Name", "Subnet", "Note"],
    ["Loopback", "10.0.0.0/8", "supernet"],
    [],
    ["Hostname", "AS Number"],
    ["tan-core-01", "4200020001"],
    ["tan-core-02", 4200020002],
]

# Fabric inventory with the raw
# scientific-notation ASN artifact and /32-suffixed loopbacks.
SWITCHES_SHEET_ROWS = [
    ["Fabric", "Device", "Hostname", "Role", "Management IP", "MASK", "Management GW",
     "Loopback IP", "ASN"],
    ["Inband", "SPINE-01", "tan-spine-01", "tan_spine", "172.16.44.1", "/24", "172.16.44.254",
     "172.16.2.1/32", "4.200000201E9"],
    ["Inband", "CLEAF-01", "tan-leaf-01", "tan_leaf", "172.16.44.9", "/24", "172.16.44.254",
     "172.16.2.9/32", "4200020003"],
    ["OOB", "OOB SP-01", "oob-spine-01", "oob_spine", "not-an-ip", "/24", "172.16.44.254",
     "", ""],
]

# Wide host table with one CIDR column for all.
RAIL_SHEET_ROWS = [
    ["Rack", "NVIS Hostname", "Rail0", "Rail1", "Rail2", "CIDR", "VRF / Tenant"],
    ["H1-B-02", "H1-GPU-B02ru11", "10.64.0.11", "10.64.4.11", None, "/22", "compute"],
    ["H1-B-02", "H1-GPU-B02ru12", "10.64.0.12", None, None, "/22", "compute"],
]

# Wide host table with per-column ip/net pairs (bmc_ip/bmc_net family).
BMC_SHEET_ROWS = [
    ["Server", "bmc_ip", "bmc_net", "mgmt ip"],
    ["Ctrl Node-01", "10.20.3.10", "/26", "10.20.3.70"],
]

# Generic L3 point-to-point intent table (source/dest family).
L3_SHEET_ROWS = [
    ["Source Hostname", "Source Interface", "Source IP", "Mask",
     "Destination Hostname", "Destination Interface", "Destination IP"],
    ["tan-border-01", "swp29", "192.0.2.0", "31", "fw-01", "eth1/1", "192.0.2.1"],
    ["tan-border-01", "swp30", "TBD", "31", "fw-01", "eth1/2", "192.0.2.3"],
]

# Border eBGP variant: no peer hostname.
BORDER_SHEET_ROWS = [
    ["Border switch", "Local ASN", "Local Port", "Local IP (/31)", "VRF",
     "Firewall Peer IP", "Firewall ASN", "Notes"],
    ["border-leaf1", "4200020021", "swp29", "192.0.2.4/31", "tenant1", "192.0.2.5", "65100", ""],
]

CHANGELOG_SHEET_ROWS = [
    ["Version", "Date", "Author", "Summary of Changes"],
    ["v1.0", "2026-06-15", "A. Planner", "First draft"],
]


def build_fixture(path):
    build_xlsx(path, [
        ("Change Log", CHANGELOG_SHEET_ROWS),
        ("IP Ranges", RANGES_SHEET_ROWS),
        ("Switches", SWITCHES_SHEET_ROWS),
        ("GPU OOB", OOB_SHEET_ROWS),
        ("Rail IPs", RAIL_SHEET_ROWS),
        ("Servers", BMC_SHEET_ROWS),
        ("L3 Links", L3_SHEET_ROWS),
        ("Border External eBGP", BORDER_SHEET_ROWS),
    ])


class ParseWorkbookTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        path = Path(cls.tmp.name) / "ipam.xlsx"
        build_fixture(path)
        cls.result = ai_ipam.parse_workbook(path)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _hosts(self, sheet):
        return {h["hostname"]: h for h in self.result["hosts"] if h["sheet"] == sheet}

    def test_top_level_shape(self):
        for key in ("format", "source_file", "generated_at", "total_records",
                    "subnets", "hosts", "fabric", "l3_links", "skipped_sheets", "warnings"):
            self.assertIn(key, self.result)
        self.assertEqual(self.result["format"], "ipam")
        self.assertEqual(self.result["source_file"], "ipam.xlsx")
        expected_total = (
            len(self.result["subnets"]) + len(self.result["fabric"])
            + len(self.result["l3_links"])
            + sum(len(h["assignments"]) for h in self.result["hosts"])
        )
        self.assertEqual(self.result["total_records"], expected_total)

    def test_non_data_tab_is_skipped_naturally(self):
        self.assertEqual(self.result["skipped_sheets"], ["Change Log"])

    def test_side_by_side_blocks_merge_per_host(self):
        hosts = self._hosts("GPU OOB")
        node1 = hosts["GPU-2-1-Node-01"]
        self.assertEqual(len(node1["assignments"]), 2)
        by_if = {a["role_or_interface"]: a for a in node1["assignments"]}
        self.assertEqual(by_if["BMC"]["ip"], "10.20.0.11")
        self.assertEqual(by_if["BMC"]["prefixlen_or_mask"], "23")
        self.assertEqual(by_if["BMC"]["gateway"], "10.20.1.254")
        self.assertEqual(by_if["BMC"]["vlan"], "VLAN_8")
        self.assertEqual(by_if["BF3BMC"]["ip"], "172.16.40.11")
        # data continues after the repeated in-sheet header row
        self.assertIn("GPU-2-1-Node-04", hosts)

    def test_blank_and_invalid_ips_excluded_with_warnings(self):
        hosts = self._hosts("GPU OOB")
        # node-03 BMC is TBD and BF3BMC is invalid: no assignment survives, so
        # the host carries no truth and is excluded entirely
        self.assertNotIn("GPU-2-1-Node-03", hosts)
        ips = [a["ip"] for h in hosts.values() for a in h["assignments"]]
        self.assertNotIn("10.20.0.999", ips)
        warnings = "\n".join(self.result["warnings"])
        self.assertIn("blank/tbd", warnings)
        self.assertIn("10.20.0.999", warnings)

    def test_subnet_catalog_with_stacked_mini_tables(self):
        subnets = {s["prefix"]: s for s in self.result["subnets"]}
        record = subnets["10.20.0.0/23"]
        self.assertEqual(record["name"], "Compute Management BMC")
        self.assertEqual(record["gateway"], "10.20.1.254")
        self.assertEqual(record["vrf"], "tenant30")
        self.assertEqual(record["vlan"], "VLAN_8")
        self.assertEqual(record["sheet"], "IP Ranges")
        # second stacked mini-table (Name|Subnet|Note) re-sniffed mid-sheet
        self.assertEqual(subnets["10.0.0.0/8"]["name"], "Loopback")
        # template/X prefixes are warned, never stored; L2-ONLY skipped quietly
        self.assertNotIn("172.16.2.X/32", subnets)
        self.assertTrue(any("172.16.2.X/32" in w for w in self.result["warnings"]))

    def test_stacked_hostname_asn_table_becomes_fabric(self):
        fabric = {f["hostname"]: f for f in self.result["fabric"] if f["sheet"] == "IP Ranges"}
        self.assertEqual(fabric["tan-core-01"]["asn"], "4200020001")
        self.assertEqual(fabric["tan-core-02"]["asn"], "4200020002")

    def test_fabric_inventory_normalizes_asn_and_loopback(self):
        fabric = {f["hostname"]: f for f in self.result["fabric"] if f["sheet"] == "Switches"}
        spine = fabric["tan-spine-01"]
        self.assertEqual(spine["asn"], "4200000201")       # 4.200000201E9 artifact
        self.assertEqual(spine["loopback_ip"], "172.16.2.1")  # /32 stripped
        self.assertEqual(spine["mgmt_ip"], "172.16.44.1")
        self.assertEqual(spine["role"], "tan_spine")
        self.assertEqual(spine["device"], "SPINE-01")
        self.assertEqual(fabric["tan-leaf-01"]["asn"], "4200020003")
        # invalid mgmt IP is warned, not stored
        self.assertNotIn("mgmt_ip", fabric["oob-spine-01"])
        self.assertTrue(any("not-an-ip" in w for w in self.result["warnings"]))

    def test_wide_host_table_with_global_cidr(self):
        hosts = self._hosts("Rail IPs")
        ru11 = {a["role_or_interface"]: a for a in hosts["H1-GPU-B02ru11"]["assignments"]}
        self.assertEqual(ru11["Rail0"]["ip"], "10.64.0.11")
        self.assertEqual(ru11["Rail0"]["prefixlen_or_mask"], "22")
        self.assertEqual(ru11["Rail1"]["ip"], "10.64.4.11")
        self.assertNotIn("Rail2", ru11)  # sparse rails skipped without warnings
        self.assertEqual(len(hosts["H1-GPU-B02ru12"]["assignments"]), 1)

    def test_wide_host_table_with_ip_net_pairs(self):
        hosts = self._hosts("Servers")
        node = {a["role_or_interface"]: a for a in hosts["Ctrl Node-01"]["assignments"]}
        self.assertEqual(node["bmc_ip"]["ip"], "10.20.3.10")
        self.assertEqual(node["bmc_ip"]["prefixlen_or_mask"], "26")
        self.assertEqual(node["mgmt ip"]["ip"], "10.20.3.70")

    def test_l3_generic_source_dest_table(self):
        links = [l for l in self.result["l3_links"] if l["sheet"] == "L3 Links"]
        self.assertEqual(len(links), 1)  # tbd row excluded
        link = links[0]
        self.assertEqual(link["a_host"], "tan-border-01")
        self.assertEqual(link["a_if"], "swp29")
        self.assertEqual(link["a_ip"], "192.0.2.0")
        self.assertEqual(link["b_host"], "fw-01")
        self.assertEqual(link["b_if"], "eth1/1")
        self.assertEqual(link["b_ip"], "192.0.2.1")
        self.assertEqual(link["mask"], "31")

    def test_l3_border_ebgp_variant(self):
        links = [l for l in self.result["l3_links"] if l["sheet"] == "Border External eBGP"]
        self.assertEqual(len(links), 1)
        link = links[0]
        self.assertEqual(link["a_host"], "border-leaf1")
        self.assertEqual(link["a_if"], "swp29")
        self.assertEqual(link["a_ip"], "192.0.2.4")
        self.assertEqual(link["mask"], "31")   # from the /31-suffixed cell
        self.assertEqual(link["b_ip"], "192.0.2.5")
        self.assertEqual(link["b_host"], "")   # firewall peer has no hostname
        self.assertEqual(link["a_asn"], "4200020021")
        self.assertEqual(link["b_asn"], "65100")
        self.assertEqual(link["vrf"], "tenant1")

    def test_lookup_ip_longest_prefix_first(self):
        result = ai_ipam.lookup_ip(self.result, "10.20.0.11")
        self.assertEqual([s["prefix"] for s in result["subnets"]],
                         ["10.20.0.0/23", "10.0.0.0/8"])
        self.assertEqual(result["hosts"][0]["hostname"], "GPU-2-1-Node-01")
        self.assertEqual(result["hosts"][0]["assignment"]["role_or_interface"], "BMC")
        # fabric mgmt/loopback matches carry the matched field
        loop = ai_ipam.lookup_ip(self.result, "172.16.2.1")
        self.assertEqual(loop["fabric"][0]["record"]["hostname"], "tan-spine-01")
        self.assertEqual(loop["fabric"][0]["match_field"], "loopback_ip")
        # invalid query IPs return empty results, never raise
        self.assertEqual(ai_ipam.lookup_ip(self.result, "10.20.0.999")["hosts"], [])

    def test_lookup_host_case_and_fqdn_tolerant(self):
        hit = ai_ipam.lookup_host(self.result, "gpu-2-1-node-01.dc.example.com")
        self.assertEqual(len(hit["hosts"]), 1)
        self.assertEqual(hit["hosts"][0]["hostname"], "GPU-2-1-Node-01")
        # fabric records also match on their 'device' label alias
        via_device = ai_ipam.lookup_host(self.result, "spine-01")
        self.assertEqual(via_device["fabric"][0]["hostname"], "tan-spine-01")
        self.assertEqual(ai_ipam.lookup_host(self.result, "no-such-host"),
                         {"hostname": "no-such-host", "hosts": [], "fabric": [],
                          "l3_links": []})

    def test_lookup_ip_and_host_include_l3_links(self):
        hit = ai_ipam.lookup_ip(self.result, "192.0.2.4")
        self.assertEqual(len(hit["l3_links"]), 1)
        self.assertEqual(hit["l3_links"][0]["a_host"], "border-leaf1")
        # the peer side of the /31 matches too
        peer = ai_ipam.lookup_ip(self.result, "192.0.2.5")
        self.assertEqual([l["a_host"] for l in peer["l3_links"]], ["border-leaf1"])
        # host lookup is case/FQDN tolerant on both link sides
        host_hit = ai_ipam.lookup_host(self.result, "TAN-BORDER-01.dc.example.com")
        self.assertEqual([l["a_if"] for l in host_hit["l3_links"]], ["swp29"])
        via_b_side = ai_ipam.lookup_host(self.result, "fw-01")
        self.assertEqual([l["b_if"] for l in via_b_side["l3_links"]], ["eth1/1"])

    def test_expected_bgp(self):
        bgp = ai_ipam.expected_bgp(self.result)
        self.assertEqual(bgp["tan-spine-01"], {"loopback": "172.16.2.1", "asn": "4200000201"})
        self.assertEqual(bgp["tan-core-01"], {"loopback": "", "asn": "4200020001"})
        # fabric rows without loopback and ASN are excluded from BGP truth
        self.assertNotIn("oob-spine-01", bgp)


# A subnet-catalog mini-table stacked ABOVE a wide host table: the wide table
# used to be lost entirely (the wide sniff only ran as a whole-sheet fallback).
CATALOG_PLUS_RAILS_ROWS = [
    ["VRF", "VLAN", "Network", "Network GW", "Purpose"],
    ["default", "VLAN_10", "10.1.0.0/24", "10.1.0.254", "OOB mgmt"],
    [],
    ["Hostname", "Rail0", "Rail1", "CIDR"],
    ["gpu-r1-01", "10.128.0.1", "10.128.4.1", "/22"],
    ["gpu-r1-02", "10.128.0.2", None, "/22"],
]

# Assignment block with placeholder vlan/vrf cells that must not become truth.
PLACEHOLDER_ASSIGN_ROWS = [
    ["HOSTNAME", "INTERFACE", "IP ADDRESS", "MASK", "GATEWAY", "VLAN", "VRF"],
    ["ctrl-01", "BMC", "10.9.0.1", "/24", "10.9.0.254", "N/A", "-"],
    ["ctrl-02", "BMC", "10.9.0.2", "/24", "10.9.0.254", "VLAN_9", "mgmt"],
]

# Wide host table with a gateway-ish ip column (subnet metadata, not per-host).
GW_COLUMN_ROWS = [
    ["Server", "bmc_ip", "gw ip", "bmc_net"],
    ["node-01", "10.9.1.10", "10.9.1.254", "/26"],
]


class ParserRegressionTest(unittest.TestCase):
    """Regressions: mid-sheet wide tables, placeholder vlan/vrf filtering,
    gateway ip columns, expected_bgp merge semantics."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        path = Path(cls.tmp.name) / "regr.xlsx"
        build_xlsx(path, [
            ("Catalog Plus Rails", CATALOG_PLUS_RAILS_ROWS),
            ("Ctrl Assign", PLACEHOLDER_ASSIGN_ROWS),
            ("Servers GW", GW_COLUMN_ROWS),
        ])
        cls.result = ai_ipam.parse_workbook(path)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _hosts(self, sheet):
        return {h["hostname"]: h for h in self.result["hosts"] if h["sheet"] == sheet}

    def test_wide_host_table_below_a_catalog_still_parses(self):
        subnets = {s["prefix"]: s for s in self.result["subnets"]}
        self.assertIn("10.1.0.0/24", subnets)
        hosts = self._hosts("Catalog Plus Rails")
        ru01 = {a["role_or_interface"]: a for a in hosts["gpu-r1-01"]["assignments"]}
        self.assertEqual(ru01["Rail0"]["ip"], "10.128.0.1")
        self.assertEqual(ru01["Rail0"]["prefixlen_or_mask"], "22")
        self.assertEqual(ru01["Rail1"]["ip"], "10.128.4.1")
        self.assertEqual(len(hosts["gpu-r1-02"]["assignments"]), 1)
        # rail rows no longer fall through to the catalog state, so no bogus
        # invalid-prefix warnings are emitted for this sheet
        self.assertFalse(any("Catalog Plus Rails" in w and "invalid" in w
                             for w in self.result["warnings"]))

    def test_assignment_placeholder_vlan_vrf_not_stored(self):
        hosts = self._hosts("Ctrl Assign")
        first = hosts["ctrl-01"]["assignments"][0]
        self.assertNotIn("vlan", first)
        self.assertNotIn("vrf", first)
        second = hosts["ctrl-02"]["assignments"][0]
        self.assertEqual(second["vlan"], "VLAN_9")
        self.assertEqual(second["vrf"], "mgmt")

    def test_gateway_ip_column_is_not_an_assignment(self):
        hosts = self._hosts("Servers GW")
        assignments = hosts["node-01"]["assignments"]
        self.assertEqual([a["ip"] for a in assignments], ["10.9.1.10"])
        self.assertEqual(assignments[0]["prefixlen_or_mask"], "26")

    def test_expected_bgp_merges_records_case_insensitively(self):
        data = {"fabric": [
            {"hostname": "tan-core-01", "asn": "4200020001", "sheet": "A"},
            {"hostname": "TAN-CORE-01", "loopback_ip": "10.0.0.1",
             "asn": "4200099999", "sheet": "B"},
        ]}
        bgp = ai_ipam.expected_bgp(data)
        self.assertEqual(bgp, {"tan-core-01":
                               {"loopback": "10.0.0.1", "asn": "4200020001"}})


class HelperTest(unittest.TestCase):
    def test_parse_ip(self):
        self.assertEqual(ai_ipam._parse_ip(" 10.0.0.1 "), ("10.0.0.1", None, "ok"))
        self.assertEqual(ai_ipam._parse_ip("192.0.2.0/31"), ("192.0.2.0", 31, "ok"))
        self.assertEqual(ai_ipam._parse_ip("tbd")[2], "blank")
        self.assertEqual(ai_ipam._parse_ip("L2 ONLY")[2], "blank")
        self.assertEqual(ai_ipam._parse_ip("10.0.0.256")[2], "invalid")
        self.assertEqual(ai_ipam._parse_ip("10.0.0.1/99")[2], "invalid")

    def test_parse_prefix(self):
        self.assertEqual(ai_ipam._parse_prefix("10.128.8.0/23"), ("10.128.8.0/23", "ok"))
        self.assertEqual(ai_ipam._parse_prefix("10.128.9.7/23"), ("10.128.8.0/23", "ok"))
        self.assertEqual(ai_ipam._parse_prefix("10.254.X.X/31")[1], "invalid")
        self.assertEqual(ai_ipam._parse_prefix("")[1], "blank")

    def test_norm_asn(self):
        self.assertEqual(ai_ipam._norm_asn("4.200000201E9"), "4200000201")
        self.assertEqual(ai_ipam._norm_asn("65100.0"), "65100")
        self.assertEqual(ai_ipam._norm_asn("4200020001"), "4200020001")
        self.assertEqual(ai_ipam._norm_asn("Core Switches: 42000"), "")
        self.assertEqual(ai_ipam._norm_asn(""), "")


class RealWorkbookTest(unittest.TestCase):
    def test_what_the_parser_finds_in_them(self):
        def parse(path, expected):
            result = ai_ipam.parse_workbook(path)
            result["bgp"] = ai_ipam.expected_bgp(result)
            result["lookup_ip"] = [ai_ipam.lookup_ip(result, ip) for ip in expected.get("lookup_ip", [])]
            return result

        check_real_workbooks(self, "ipam", parse)


if __name__ == "__main__":
    unittest.main()
