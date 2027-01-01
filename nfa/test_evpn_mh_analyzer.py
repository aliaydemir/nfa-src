#!/usr/bin/env python3
"""Focused EVPN-MH correlation and HTML contract regressions."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from process_evpn_mh_data import (
    correlate_snapshots,
    judge_forgotten_vlans,
    parse_snapshot,
    render_report,
    summary_counts,
)
from collection_bundle import SECTIONS


ROOT = Path(__file__).resolve().parents[1]


def snapshot(host, *, df, remote=True, oper=True, bypass=False):
    esi = "03:44:38:39:ff:06:08:00:00:24"
    bond = "bond_1_14_18"
    member = "swp18s1"
    flags = {
        "local": "on",
        "ready-for-bgp": "on",
        "bridge-port": "on",
    }
    if df:
        flags["designated-forward"] = "on"
    else:
        flags["non-designated-forward"] = "on"
    if remote:
        flags["remote"] = "on"
    if oper:
        flags["oper-up"] = "on"
    partner_state = (
        ["active"] if bypass
        else ["active", "aggregating", "in_sync", "collecting", "distributing"]
    )
    return {
        "errors": [],
        "esi": {
            esi: {
                "df-preference": 50000 if host.endswith("06") else 40000,
                "flags": flags,
                "local-interface": bond,
                "mac-count": 0 if bypass else 1,
                "vni-count": 1,
                "remote-vtep": {"172.16.2.16": {}} if remote else {},
            }
        },
        "bgp_esi": {
            esi: {
                "inconsistent-vni-count": 0,
                "originator-ip": "172.16.2.14",
                "rd": "172.16.2.14:55",
            }
        },
        "bgp_es_evi": {
            esi: [{"vni": 200215, "flags": "LR", "vteps": "172.16.2.16(V)"}]
        },
        "interfaces": {
            bond: {
                "description": "GPU-2-14-Node-18",
                "type": "bond",
                "bond": {
                    "mode": "lacp",
                    "lacp-bypass": "enabled",
                    "member": {member: {}},
                },
                "evpn": {
                    "multihoming": {
                        "segment": {
                            "state": "enabled",
                            "local-id": 36,
                            "mac-address": "44:38:39:ff:06:08",
                            "df-preference": 50000 if host.endswith("06") else 40000,
                        }
                    }
                },
                "bridge": {"domain": {"br_default": {"access": 215}}},
            }
        },
        "links": [
            {
                "ifname": bond,
                "operstate": "UP" if oper else "DOWN",
                "ifalias": "GPU-2-14-Node-18",
                "linkinfo": {
                    "info_kind": "bond",
                    "info_data": {
                        "ad_info": {
                            "actor_key": 33,
                            "partner_key": 1 if bypass else 33,
                            "partner_mac": (
                                "00:00:00:00:00:00"
                                if bypass else "d2:5d:45:3f:1a:31"
                            ),
                        }
                    },
                },
            },
            {
                "ifname": member,
                "master": bond,
                "linkinfo": {
                    "info_slave_kind": "bond",
                    "info_slave_data": {
                        "state": "ACTIVE",
                        "mii_status": "UP",
                        "ad_actor_oper_port_state_str": [
                            "active", "aggregating", "in_sync",
                            "collecting", "distributing",
                        ],
                        "ad_partner_oper_port_state_str": partner_state,
                    },
                },
            },
        ],
        "bypass": {(bond, member): 1 if bypass else 0},
    }


class EvpnMhAnalyzerTests(unittest.TestCase):
    def test_member_down_overrides_active_and_in_sync_flags(self):
        for mode in ("lacp", "static"):
            peers = {"a": snapshot("a", df=False), "b": snapshot("b", df=True)}
            for device in peers.values():
                next(iter(device["interfaces"].values()))["bond"]["mode"] = mode
            self.assertEqual(correlate_snapshots(peers)[0]["status"], "healthy")
            member = peers["b"]["links"][1]["linkinfo"]["info_slave_data"]
            member["mii_status"] = "DOWN"
            row, = correlate_snapshots(peers)
            self.assertEqual(row["status"], "warning")
            self.assertEqual(row["attachments"][1]["lacp"], "Degraded")
            self.assertIn("physical link down", row["reason"])

    def test_uncertain_and_contradictory_df_are_not_a_healthy_election(self):
        peers = {"a": snapshot("a", df=False), "b": snapshot("b", df=True)}
        flags = next(iter(peers["b"]["esi"].values()))["flags"]
        del flags["designated-forward"]
        row, = correlate_snapshots(peers)
        self.assertEqual(row["status"], "partial_data")
        self.assertIn("missing DF role", row["reason"])
        flags.update({"designated-forward": "on", "non-designated-forward": "on"})
        row, = correlate_snapshots(peers)
        self.assertEqual(row["status"], "warning")
        self.assertIn("conflicting DF", row["reason"])

    def test_null_member_fields_leave_other_attachments_visible(self):
        for key in ("linkinfo", "info_slave_data", "ad_partner_oper_port_state_str",
                    "ad_actor_oper_port_state_str", "mii_status"):
            peers = {"a": snapshot("a", df=False), "b": snapshot("b", df=True)}
            member = peers["b"]["links"][1]
            for row in (member, member["linkinfo"], member["linkinfo"]["info_slave_data"]):
                if key in row:
                    row[key] = None
            segment, = correlate_snapshots(peers)
            self.assertEqual(segment["status"], "partial_data", key)
            self.assertEqual([a["lacp"] for a in segment["attachments"]], ["Synced", "Unknown"])

    def test_explicit_inactive_segment_and_not_ready_peer(self):
        peers = {"a": snapshot("a", df=False), "b": snapshot("b", df=True)}
        flags = next(iter(peers["b"]["esi"].values()))["flags"]
        flags["oper-up"] = "off"
        row, = correlate_snapshots(peers)
        self.assertEqual(row["status"], "inactive")
        self.assertIn("kernel bond is UP", row["reason"])
        del flags["oper-up"]
        flags["ready-for-bgp"] = False
        row, = correlate_snapshots(peers)
        self.assertEqual(row["status"], "warning")
        self.assertIn("ready-for-bgp", row["reason"])
        del flags["ready-for-bgp"]
        self.assertEqual(correlate_snapshots(peers)[0]["status"], "healthy")

    def test_local_and_advertised_es_evi_must_agree(self):
        peers = {"a": snapshot("a", df=False), "b": snapshot("b", df=True)}
        esi = next(iter(peers["b"]["esi"]))
        local = {"vni": 200216, "flags": "L"}
        peers["b"]["es_evi"] = {esi.upper(): [local]}
        segment, = correlate_snapshots(peers)
        self.assertEqual(segment["status"], "warning")
        self.assertIn("local ES-EVI VNI membership mismatch", segment["reason"])
        local["flags"] = "R"
        self.assertEqual(correlate_snapshots(peers)[0]["status"], "healthy")
        local["flags"] = "L"
        local["vni"] = 200215
        self.assertEqual(correlate_snapshots(peers)[0]["status"], "healthy")

    def test_evi_count_must_match_both_membership_lists(self):
        for count, clear in ((1, True), (0, False)):
            peers = {"a": snapshot("a", df=False), "b": snapshot("b", df=True)}
            for device in peers.values():
                next(iter(device["esi"].values()))["vni-count"] = count
                if clear:
                    device["bgp_es_evi"].clear()
            row, = correlate_snapshots(peers)
            self.assertEqual(row["status"], "partial_data")
            self.assertIn("EVI memberships", row["reason"])

    def test_malformed_fields_do_not_abort_other_attachments(self):
        peers = {"a": snapshot("a", df=False), "b": snapshot("b", df=True)}
        second = peers["b"]
        next(iter(second["esi"].values())).update({"vni-count": "N/A", "mac-count": []})
        next(iter(second["bgp_esi"].values()))["inconsistent-vni-count"] = "N/A"
        next(iter(second["interfaces"].values()))["evpn"]["multihoming"]["segment"]["df-preference"] = -1
        row, = correlate_snapshots(peers)
        self.assertEqual(row["status"], "partial_data")
        self.assertEqual(len(row["attachments"][1]["incomplete"]), 4)
        self.assertEqual(row["attachments"][0]["vni_count"], 1)

    def test_empty_capture_is_not_a_successfully_reported_zero(self):
        header = "=== EVPN MH ESI JSON ===\n"
        for body in ("", header, "=== EVPN MH GLOBAL JSON ===\n{}\n",
                     header + "{}\n__NFA_EVPN_MH_LOCAL_ESI__:2\n"):
            self.assertTrue(parse_snapshot(body)["errors"])
        self.assertEqual(parse_snapshot(header + "{}\n__NFA_EVPN_MH_LOCAL_ESI__:0\n")["errors"], [])

    def test_bypass_dual_df_is_not_a_conflict(self):
        rows = correlate_snapshots({
            "tan-leaf-06": snapshot("tan-leaf-06", df=True, remote=False, bypass=True),
            "tan-leaf-08": snapshot("tan-leaf-08", df=True, remote=False, bypass=True),
        })
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "bypass")
        self.assertTrue(rows[0]["bypass_active"])
        self.assertIn("LACP bypass active", rows[0]["reason"])

    def test_segment_details_come_from_the_collected_configuration(self):
        # Cumulus Linux 5.18 leaves the bond and EVPN subtrees out of the
        # interface list view, so ES MAC, local ID and VLANs were blank.
        import process_evpn_mh_data as evpn_mh
        configured = evpn_mh.config_interfaces(
            "nv set interface bond_1_14_18 bond member swp18s1\n"
            "nv set interface bond_1_14_18 evpn multihoming segment local-id 7\n"
            "nv set interface bond_1_14_17,bond_1_14_18 bond lacp-bypass on\n"
            "nv set interface bond_1_14_17,bond_1_14_18 bridge domain br_default access 100\n"
            "nv set interface bond_1_14_17,bond_1_14_18 evpn multihoming segment mac-address 44:38:39:ff:02:00\n"
            "nv set interface swp1-2 link state up\n"
        )
        self.assertEqual(sorted(configured), ["bond_1_14_17", "bond_1_14_18"])
        # A fabric-wide segment MAC applies to every bond that has a segment.
        fabric_wide = evpn_mh.config_interfaces(
            "nv set evpn multihoming segment mac-address 44:38:39:be:ef:aa\n"
            "nv set evpn multihoming segment df-preference 50000\n"
            "nv set interface bond1 evpn multihoming segment local-id 1\n"
            "nv set interface bond2 bond mode lacp\n"
        )
        self.assertEqual(
            fabric_wide["bond1"]["evpn"]["multihoming"]["segment"],
            {"local-id": "1", "mac-address": "44:38:39:be:ef:aa", "df-preference": "50000"})
        self.assertNotIn("evpn", fabric_wide["bond2"])
        first = snapshot("leaf-06", df=True)
        # What 5.18 returns for a bond in the list view.
        first["interfaces"] = {"bond_1_14_18": {"type": "bond", "link": {}}}
        first["config_interfaces"] = configured
        reported = snapshot("leaf-08", df=False)
        reported["config_interfaces"] = configured
        rows = correlate_snapshots({"leaf-06": first, "leaf-08": reported})
        attachment = next(item for item in rows[0]["attachments"] if item["hostname"] == "leaf-06")
        self.assertEqual(attachment["segment_mac"], "44:38:39:ff:02:00")
        self.assertEqual(str(attachment["local_id"]), "7")
        self.assertTrue(attachment["bypass_configured"])
        self.assertEqual(attachment["vlans"], ["100"])
        self.assertEqual(attachment["members"], ["swp18s1"])
        # A device that does report the subtree keeps its own answer.
        peer = next(item for item in rows[0]["attachments"] if item["hostname"] == "leaf-08")
        self.assertNotEqual(peer["segment_mac"], "44:38:39:ff:02:00")
        self.assertTrue(peer["segment_mac"])

    def test_a_segment_on_three_switches_is_not_a_fault(self):
        # More than two PEs per Ethernet Segment is supported (the limit of
        # two applies to Spectrum A1); it used to be reported as critical.
        rows = correlate_snapshots({
            "leaf-06": snapshot("leaf-06", df=True),
            "leaf-07": snapshot("leaf-07", df=False),
            "leaf-08": snapshot("leaf-08", df=False),
        })
        self.assertEqual(rows[0]["status"], "healthy")
        self.assertIn("segment on 3 PEs: leaf-06, leaf-07, leaf-08", rows[0]["reason"])

    def test_two_designated_forwarders_among_three_switches_is_critical(self):
        rows = correlate_snapshots({
            "leaf-06": snapshot("leaf-06", df=True),
            "leaf-07": snapshot("leaf-07", df=False),
            "leaf-08": snapshot("leaf-08", df=True),
        })
        self.assertEqual(rows[0]["status"], "critical")
        self.assertIn("2 active PEs are DF", rows[0]["reason"])

    def test_third_pe_cannot_mask_or_fabricate_dual_df(self):
        for second_df in (True, False):
            with self.subTest(second_df=second_df):
                row, = correlate_snapshots({
                    "leaf-06": snapshot("leaf-06", df=True),
                    "leaf-07": snapshot("leaf-07", df=second_df),
                    "leaf-08": snapshot("leaf-08", df=not second_df, oper=False),
                })
                self.assertEqual(row["status"], "critical" if second_df else "inactive")
                self.assertEqual("2 active PEs are DF" in row["reason"], second_df)
                self.assertIn("bonds inactive", row["reason"])

    def test_inactive_third_peer_cannot_hide_missing_df(self):
        for stale_df in (True, False):
            with self.subTest(stale_df=stale_df):
                peers = {
                    "leaf-06": snapshot("leaf-06", df=False),
                    "leaf-07": snapshot("leaf-07", df=False),
                    "leaf-08": snapshot("leaf-08", df=stale_df, oper=False),
                }
                row, = correlate_snapshots(peers)
                self.assertEqual(row["status"], "critical")
                self.assertIn("no active PE is DF", row["reason"])
                self.assertIn("bonds inactive", row["reason"])
                # No proof if an active PE did not report its role.
                active = next(iter(peers["leaf-07"]["esi"].values()))
                del active["flags"]["non-designated-forward"]
                row, = correlate_snapshots(peers)
                self.assertNotIn("no active PE is DF", row["reason"])

    def test_active_remote_dual_df_without_bypass_is_critical(self):
        rows = correlate_snapshots({
            "tan-leaf-06": snapshot("tan-leaf-06", df=True),
            "tan-leaf-08": snapshot("tan-leaf-08", df=True),
        })
        self.assertEqual(rows[0]["status"], "critical")
        self.assertIn("both active remote PEs are DF", rows[0]["reason"])

    def test_bypass_no_df_is_not_a_conflict(self):
        rows = correlate_snapshots({
            "tan-leaf-06": snapshot("tan-leaf-06", df=False, bypass=True),
            "tan-leaf-08": snapshot("tan-leaf-08", df=False, bypass=True),
        })
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "bypass")
        self.assertTrue(rows[0]["bypass_active"])
        self.assertNotIn("no active PE is DF", rows[0]["reason"])
        self.assertIn("LACP bypass active", rows[0]["reason"])

    def test_active_remote_no_df_without_bypass_is_critical(self):
        rows = correlate_snapshots({
            "tan-leaf-06": snapshot("tan-leaf-06", df=False),
            "tan-leaf-08": snapshot("tan-leaf-08", df=False),
        })
        self.assertEqual(rows[0]["status"], "critical")
        self.assertIn("no active PE is DF", rows[0]["reason"])

    def test_normal_pair_is_healthy(self):
        rows = correlate_snapshots({
            "tan-leaf-06": snapshot("tan-leaf-06", df=True),
            "tan-leaf-08": snapshot("tan-leaf-08", df=False),
        })
        self.assertEqual(rows[0]["status"], "healthy")
        self.assertEqual(len(rows[0]["attachments"]), 2)

    def test_esi_matching_is_case_insensitive_in_each_view(self):
        for section in ("esi", "bgp_esi", "bgp_es_evi"):
            right = snapshot("leaf2", df=False)
            right[section] = {k.upper(): v for k, v in right[section].items()}
            peers = {"leaf1": snapshot("leaf1", df=True), "leaf2": right}
            row, = correlate_snapshots(peers)
            self.assertEqual(row["status"], "healthy", section)
            self.assertTrue(all(item["bgp_present"] for item in row["attachments"]))

    def test_esi_aliases_are_deduplicated_and_conflicting_records_reported(self):
        peers = {"leaf1": snapshot("leaf1", df=True), "leaf2": snapshot("leaf2", df=False)}
        right = peers["leaf2"]
        key, = right["esi"]
        right["esi"][key.upper()] = dict(right["esi"][key])
        row, = correlate_snapshots(peers)
        self.assertEqual(len(row["attachments"]), 2)
        self.assertEqual(row["status"], "healthy")
        right["bgp_esi"][key.upper()] = {"rd": "different"}
        row, = correlate_snapshots(peers)
        self.assertEqual(row["status"], "warning")
        self.assertIn("conflicting ESI records on leaf2 bgp_esi", row["reason"])

    def test_partial_bgp_collection_does_not_fabricate_warnings(self):
        left = snapshot("tan-leaf-06", df=True)
        right = snapshot("tan-leaf-08", df=False)
        # The peer's BGP sub-sections failed: its views are empty, not zero.
        right["errors"] = ["EVPN_MH_BGP_ESI", "EVPN_MH_BGP_ES_EVI"]
        right["bgp_esi"] = {}
        right["bgp_es_evi"] = {}
        rows = correlate_snapshots({"tan-leaf-06": left, "tan-leaf-08": right})
        self.assertEqual(rows[0]["status"], "partial_data")
        self.assertNotIn("VNI membership mismatch", rows[0]["reason"])
        self.assertNotIn("BGP ES record missing", rows[0]["reason"])
        self.assertIn("partial BGP collection", rows[0]["reason"])

    def test_the_segments_of_a_switch_that_was_not_read_are_no_orphans(self):
        alone = {"leaf-05": snapshot("leaf-05", df=False)}
        row, = correlate_snapshots(alone, unread=True)
        self.assertEqual((row["status"], row["orphan"], row["reason"]), ("partial_data", False, "peer PE not read in this scan"))
        counts = summary_counts([row])
        self.assertEqual({name: count for name, count in counts.items() if count}, {"total": 1, "partial": 1})
        page = render_report([row], coverage_status="partial", coverage_failures={"leaf-06": "not read"}, generated_at=datetime.now(timezone.utc))
        self.assertIn('id="total-es-label">Local Ethernet Segments (1 partial data)</div>', page)
        # Every switch was read, or the other one is gone from BGP as well
        for snapshots, unread in ((alone, False), ({"leaf-05": snapshot("leaf-05", df=False, remote=False)}, True)):
            row, = correlate_snapshots(snapshots, unread)
            self.assertEqual((row["status"], row["orphan"]), ("warning", True))
            self.assertIn("peer PE not found", row["reason"])

    def test_partial_bgp_keeps_independent_esi_and_evi_checks(self):
        left = snapshot("leaf1", df=True)
        for error in ("EVPN_MH_BGP_ESI", "BGP_ESI_JSON: invalid"):
            right = snapshot("leaf2", df=False)
            right.update(errors=[error], bgp_esi={})
            next(iter(right["bgp_es_evi"].values()))[0]["vni"] = 200216
            row, = correlate_snapshots({"leaf1": left, "leaf2": right})
            self.assertEqual(row["status"], "warning")
            self.assertIn("VNI membership mismatch", row["reason"])
            self.assertNotIn("BGP ES record missing", row["reason"])

        right = snapshot("leaf2", df=False)
        right.update(errors=["EVPN_MH_BGP_ES_EVI"], bgp_es_evi={}, bgp_esi={})
        row, = correlate_snapshots({"leaf1": left, "leaf2": right})
        self.assertEqual(row["status"], "warning")
        self.assertIn("BGP ES record missing", row["reason"])
        self.assertNotIn("VNI membership mismatch", row["reason"])

    def test_partial_third_peer_does_not_mask_two_valid_vni_sets(self):
        peers = {name: snapshot(name, df=name == "leaf-06")
                 for name in ("leaf-06", "leaf-07", "leaf-08")}
        peers["leaf-08"]["errors"] = ["EVPN_MH_BGP_ES_EVI"]
        peers["leaf-08"]["bgp_es_evi"] = {}
        self.assertEqual(correlate_snapshots(peers)[0]["status"], "partial_data")
        next(iter(peers["leaf-07"]["bgp_es_evi"].values()))[0]["vni"] = 200216
        row, = correlate_snapshots(peers)
        self.assertEqual(row["status"], "warning")
        self.assertIn("VNI membership mismatch", row["reason"])
        self.assertIn("partial BGP collection", row["reason"])

    def test_a_vlan_that_one_of_two_switches_does_not_have_yet(self):
        """Added to leaf-05 tonight and to leaf-06 tomorrow: bgpd marks the segment, and each was critical until then."""
        def pair(staged):
            first, second = snapshot("leaf-05", df=False), snapshot("leaf-06", df=True)
            esi = next(iter(first["esi"]))
            first["esi"][esi]["vni-count"] += len(staged)
            first["bgp_esi"][esi]["inconsistent-vni-count"] = 1
            first["bgp_es_evi"][esi] += [{"vni": vni, "flags": "LRI", "vteps": ""} for vni in staged]
            return correlate_snapshots({"leaf-05": first, "leaf-06": second})[0]
        row = pair([200230])
        self.assertEqual((row["status"], row["faults"], row["inconsistent"], row["reason"]), ("warning", [], False, "VNI membership mismatch: leaf-06 lacks 200230"))
        self.assertIn("VNI membership mismatch: leaf-06 lacks 200230, 200231, 200232 (+1 more)", pair(range(200230, 200234))["reason"])
        # leaf-06 has the VLAN, on other ports than this bond: the entry there is that of leaf-05
        first, second = snapshot("leaf-05", df=False), snapshot("leaf-06", df=True)
        esi = next(iter(first["esi"]))
        first["esi"][esi]["vni-count"] += 1
        first["bgp_es_evi"][esi].append({"vni": 200230, "flags": "LRI", "vteps": "172.16.2.16(E)"})
        second["bgp_es_evi"][esi].append({"vni": 200230, "flags": "R", "vteps": "172.16.2.14(V)"})
        row, = correlate_snapshots({"leaf-05": first, "leaf-06": second})
        self.assertEqual((row["status"], row["faults"], row["reason"], row["vnis"]), ("warning", [], "VNI membership mismatch: leaf-06 lacks 200230", [200215, 200230]))
        # Both have the same ones, and BGP has lost the routes of one
        row = pair([])
        self.assertEqual((row["status"], row["faults"], row["inconsistent"]), ("critical", ["BGP reports inconsistent VNI state"], True))

    def test_a_vlan_that_was_forgotten_on_one_of_two_switches(self):
        """It was a warning for as long as it lasted, and no message, while half of the connections were lost."""
        def scan(hours, vnis=(), read=("leaf-05", "leaf-06"), up=True):
            first, second = snapshot("leaf-05", df=False, oper=up), snapshot("leaf-06", df=True, oper=up)
            esi = next(iter(first["esi"]))
            first["esi"][esi]["vni-count"] += len(vnis)
            first["bgp_es_evi"][esi] += [{"vni": vni, "flags": "LRI", "vteps": ""} for vni in vnis]
            rows = correlate_snapshots({name: value for name, value in (("leaf-05", first), ("leaf-06", second)) if name in read}, len(read) < 2)
            judge_forgotten_vlans(rows, set(read), results, 1_800_000_000 + 3600 * hours)
            return rows[0]["status"], rows[0]["faults"], rows[0]["reason"]
        late = lambda text: ("critical", [f"leaf-06 lacks {text} for more than a day"], f"leaf-06 lacks {text} for more than a day")     # and nothing else
        with tempfile.TemporaryDirectory() as directory:
            results = Path(directory)
            self.assertEqual(scan(0)[0], "healthy")
            # Tonight on one of them and tomorrow on the other, while the next ones begin
            for hours, vnis in ((1, [200230]), (25, [200230, 200231]), (26, [200231]), (50, [200231])):
                self.assertEqual(scan(hours, vnis)[0], "warning", hours)
            # It stays so, and a switch that does not answer for a while is no new beginning
            fault = "leaf-06 lacks 200231 for more than a day"
            self.assertEqual(scan(52, [200231, 200232]), ("critical", [fault], fault + "; VNI membership mismatch: leaf-06 lacks 200231, 200232"))
            for read in (["leaf-05"], ["leaf-06"]):
                self.assertEqual(scan(53, [200231, 200232], read)[:2], ("partial_data", []))
            self.assertEqual(scan(80, [200231, 200232]), late("200231, 200232"))
            # With the server off nothing is lost; when it comes up the VLAN is as late as before
            self.assertEqual([scan(hours, [200231, 200232], up=hours != 81)[0] for hours in (81, 82)], ["inactive", "critical"])
            self.assertEqual(scan(82)[0], "healthy")
            self.assertEqual(scan(82, [200231])[0], "warning")
            # 0.1.88 said so at once. It is not over with the update
            (results / "open-segment-lacks.json").unlink()
            (results / "summary").mkdir()
            esi = next(iter(snapshot("leaf-05", df=False)["esi"]))
            (results / "summary/evpn-mh-summary.json").write_text(json.dumps({"es_open": [{"esi": esi, "cause": "BGP reports inconsistent VNI state"}]}))
            self.assertEqual([scan(83, [200231]), scan(84, [200231])], [late("200231")] * 2)

    def test_runtime_member_and_ifalias_fallback(self):
        left = snapshot("tan-leaf-06", df=True)
        right = snapshot("tan-leaf-08", df=False)
        left["interfaces"] = {}
        right["interfaces"] = {}
        rows = correlate_snapshots({"tan-leaf-06": left, "tan-leaf-08": right})
        self.assertEqual(rows[0]["status"], "healthy")
        self.assertEqual(rows[0]["attachments"][0]["members"], ["swp18s1"])
        self.assertEqual(
            rows[0]["attachments"][0]["description"], "GPU-2-14-Node-18"
        )

    def test_parse_snapshot_contract(self):
        content = """__NFA_EVPN_MH_COLLECTION_UTC__:2026-07-10T01:02:03Z
=== EVPN MH ESI JSON ===
{"03:44:38:39:ff:06:08:00:00:24":{"local-interface":"bond1"}}
__NFA_EVPN_MH_COVERAGE__:ESI:OK
__NFA_EVPN_MH_LOCAL_ESI__:1
=== EVPN MH BYPASS STATE ===
bond1|swp1|1
__NFA_EVPN_MH_COVERAGE__:BYPASS:OK
"""
        parsed = parse_snapshot(content)
        self.assertEqual(parsed["local_count"], 1)
        self.assertEqual(parsed["coverage"]["ESI"], "OK")
        self.assertEqual(parsed["bypass"][("bond1", "swp1")], 1)

    def test_device_first_html_and_shared_scripts(self):
        rows = correlate_snapshots({
            "tan-leaf-06": snapshot("tan-leaf-06", df=True),
            "tan-leaf-08": snapshot("tan-leaf-08", df=False),
        })
        page = render_report(
            rows,
            coverage_status="current",
            coverage_failures={},
            generated_at=datetime.now(timezone.utc),
        )
        # A filter that matches nothing says so and the active card is marked.
        self.assertIn("empty.id='mh-filter-empty';", page)
        self.assertIn("card.classList.toggle('active',active);", page)
        self.assertLess(page.index(">Device<span"), page.index(">Peer Device<span"))
        self.assertIn('id="deviceSearch"', page)
        self.assertIn('id="run-analysis"', page)
        self.assertIn("/p2p-alias.js", page)
        self.assertIn("/css/analysis-guard.js", page)
        self.assertIn('data-analysis-summary="evpn-mh"', page)
        self.assertIn('data-critical-es="0"', page)
        self.assertIn('data-warning-es="0"', page)
        self.assertIn('data-bypass-issue-es="0"', page)
        self.assertIn('id="evpn-mh-table"', page)
        self.assertEqual(page.count('class="sortable"'), 10)
        self.assertIn("function sortTable(column,header)", page)


class EvpnMhIntegrationContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.monitor = (ROOT / "nfa/monitor.sh").read_text(encoding="utf-8")
        cls.trigger = (ROOT / "html/trigger-monitor.sh").read_text(encoding="utf-8")
        cls.daemon = (ROOT / "bin/nfa-trigger").read_text(encoding="utf-8")
        cls.index = (ROOT / "html/index.html").read_text(encoding="utf-8")
        cls.guard = (ROOT / "html/css/analysis-guard.js").read_text(encoding="utf-8")
        cls.lifecycle = (ROOT / "html/lifecycle-scope.js").read_text(encoding="utf-8")

    def test_a_count_of_problems_has_the_colour_of_its_card(self):
        rows = correlate_snapshots({
            "tan-leaf-06": snapshot("tan-leaf-06", df=True),
            "tan-leaf-08": snapshot("tan-leaf-08", df=True),
        })
        self.assertEqual([row["status"] for row in rows], ["critical"])
        page = render_report(rows, coverage_status="current", coverage_failures={},
                             generated_at=datetime.now(timezone.utc))
        self.assertIn('<div class="metric found" id="critical-es">1</div>', page)
        self.assertIn('<div class="metric" id="warning-es">0</div>', page)
        self.assertIn(".metric.found { color:var(--sev); }", page)
        # Segments of a fabric differ in their last byte only: it is not cut off.
        self.assertIn('<td class="cell-esi"><code>%s</code></td>' % rows[0]["esi"], page)
        self.assertIn(".cell-esi { max-width:none; }", page)

    def test_collection_bundle_and_bounded_sources(self):
        self.assertIn("EVPN_MH_DATA", SECTIONS)
        self.assertLess(SECTIONS.index("EVPN_MH_DATA"), SECTIONS.index("DUP_DATA"))
        for command in (
            "nv show evpn multihoming -o json",
            "nv show evpn multihoming esi -o json",
            "nv show evpn multihoming bgp-info esi -o json",
            'sudo vtysh -c "show evpn es-evi"',
            'sudo vtysh -c "show bgp l2vpn evpn es-evi"',
            "nv show interface --applied -o json",
            "ip -d -j link show",
        ):
            self.assertIn(f"_nfa_run_bounded {command}", self.monitor)

    def test_scope_round_trip_contract(self):
        self.assertIn("evpn-mh) SCOPE_CODE=9", self.trigger)
        self.assertIn("9) MONITOR_REQUEST_SCOPE=evpn-mh", self.daemon)
        self.assertIn("all|bgp|evpn-mh|duplicate", self.daemon)
        self.assertIn("all|bgp|evpn-mh|duplicate", self.monitor)
        self.assertIn("'evpn-mh': true", self.guard)
        self.assertIn("'evpn-mh-analysis.html': { scope: 'evpn-mh'", self.guard)

    def test_menu_order_and_lifecycle_contract(self):
        bgp = self.index.index("/monitor-results/bgp-analysis.html")
        evpn_mh = self.index.index("/monitor-results/evpn-mh-analysis.html")
        duplicate = self.index.index("/monitor-results/duplicate-analysis.html")
        self.assertLess(bgp, evpn_mh)
        self.assertLess(evpn_mh, duplicate)
        self.assertIn("/evpn-mh-analysis.html", self.lifecycle)
        self.assertIn("function updateEvpnMh()", self.lifecycle)
        self.assertIn("#evpn-mh-table", self.lifecycle)


if __name__ == "__main__":
    unittest.main()
