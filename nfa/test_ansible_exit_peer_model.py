#!/usr/bin/env python3
"""Fabric Exit: where an external BGP peer is stored and who an edit reaches.

- add-external-peer saves the peer in the device's host_vars
  (vrfs.<vrf>.bgp.peers) as a member of the fabric-exit peer group of the
  profile the VRF already uses. It never creates a profile, never changes a
  VRF's bgp_profile and never writes bgp_profiles.yaml.
- delete/update-external-peer act where the peer is defined. A peer stored in
  a profile that other device/VRFs use is refused until the request names
  each of them (confirmed_shared).
- list-external-peers also lists host-level peers and tells which rows are
  one shared profile entry.
- update-external-peer needs interface/local_ip only for a swpX.VLAN peer.
- A save changes what the dialog shows and nothing else: a policy in the
  role's {inbound, outbound} form and the other keys of a hand-written
  subinterface stay.
- One neighbor is one entry, whatever the spelling of its IPv6 address.

The actions' Python is taken verbatim from html/fabric-api.sh, through the
harness of test_fabric_api_integrity.py / test_fabric_api_interface_edit.py.
"""

from __future__ import annotations

import tempfile
import textwrap
import unittest
from pathlib import Path

from ruamel.yaml import YAML

from test_fabric_api_integrity import (
    LIST_EXTERNAL_PEERS_BODY,
    _bash_single_quoted_var,
    _heredoc_body,
    run_action,
)
from test_fabric_api_interface_edit import UPDATE_EXTERNAL_PEER_BODY

ADD_EXTERNAL_PEER_BODY = _heredoc_body("    add-external-peer)")
DELETE_EXTERNAL_PEER_BODY = _heredoc_body("    delete-external-peer)")

BGP_PROFILES = """\
    bgp_profiles:
      SHARED_EXIT:
        ipv4_unicast_af:
          route_import:
            from_vrf: [svc]
        peer_groups:
          FW_PEER:
            peer_type: external
            peers:
              192.0.2.10: {}
      SHARED_BLEAF:
        peer_groups:
          Underlay:
            peer_type: external
            peers:
              swp1: {}
          External:
            peer_type: external
            peers:
              192.0.2.20:
                soft_reconfiguration: true
      NO_GROUPS:
        l2vpn_evpn_af:
          enable_evpn: true
      AUTO:
        peer_groups:
          External:
            peer_type: external
"""
EDGE = """\
    vrfs:
      fw:
        bgp:
          bgp_profile: SHARED_EXIT
      svc:
        bgp:
          bgp_profile: SHARED_BLEAF
          peers:
            192.0.2.30:
              peer_group: External
              description: fw-svc
            192.0.2.31: {}
      app:
        bgp:
          bgp_profile: NO_GROUPS
    interfaces:
      swp25:
        description: fw
"""
DISCOVERY_HOST = """\
    vrfs:
      default:
        bgp:
          bgp_profile: AUTO
    interfaces:
      swp1:
        ip: 10.254.0.1/31
"""
# A subinterface this page did not create: the role also renders its
# description and ipv6
HAND_WRITTEN_LINK = """\
        description: fw
        subinterfaces:
          3101:
            description: to-wan-edge
            ip: 198.51.100.0/31
            ipv6: 2001:db8:99::/127
            vrf: svc
            vlan: 3101
"""
HAND_WRITTEN_SUBIF = {"description": "to-wan-edge", "ip": "198.51.100.0/31", "ipv6": "2001:db8:99::/127",
                      "vrf": "svc", "vlan": 3101}


class PeerModelCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        group_all.mkdir(parents=True)
        self.bgp_file = group_all / "bgp_profiles.yaml"
        self.bgp_file.write_text(textwrap.dedent(BGP_PROFILES))
        for name in ("edge-a", "edge-b"):
            (self.host_vars / f"{name}.yaml").write_text(textwrap.dedent(EDGE))
        (self.host_vars / "disc-a.yaml").write_text(textwrap.dedent(DISCOVERY_HOST))

    def _bytes(self):
        return {p.name: p.read_bytes() for p in [self.bgp_file, *sorted(self.host_vars.iterdir())]}

    def _host(self, name):
        with open(self.host_vars / f"{name}.yaml") as f:
            return YAML().load(f)

    def _profiles(self):
        with open(self.bgp_file) as f:
            return YAML().load(f)["bgp_profiles"]

    def _write_host(self, name, text, old, new):
        self.assertIn(old, text)
        (self.host_vars / f"{name}.yaml").write_text(textwrap.dedent(text.replace(old, new)))

    def _add(self, **over):
        post = {"device": "edge-a", "vrf": "svc", "interface": "swp25.3101", "vlan_id": 3101,
                "local_ip": "198.51.100.0/31", "remote_peer": "198.51.100.1", "weight": None,
                "policy_name": None, "policy_direction": None, "soft_reconfiguration": False,
                # not read by the action; a stale cached page can send them
                "create_border_profile": True, "border_profile_suffix": "00"}
        post.update(over)
        return run_action(ADD_EXTERNAL_PEER_BODY, post, self.ansible_dir)

    def _delete(self, remote_peer, device="edge-a", vrf="svc", **over):
        post = {"device": device, "vrf": vrf, "remote_peer": remote_peer, "interface": ""}
        post.update(over)
        return run_action(DELETE_EXTERNAL_PEER_BODY, post, self.ansible_dir)

    def _update(self, **over):
        # The fields savePeerEdit() posts for a row without a managed subinterface
        post = {"device": "edge-a", "vrf": "svc", "original_peer": "192.0.2.30", "interface": "",
                "original_interface": "", "local_ip": "", "remote_peer": "192.0.2.30", "weight": 77,
                "policy_name": None, "policy_direction": None, "soft_reconfiguration": False,
                "bfd_enabled": False}
        post.update(over)
        return run_action(UPDATE_EXTERNAL_PEER_BODY, post, self.ansible_dir)


class AddExternalPeerTest(PeerModelCase):
    def test_profile_without_exit_group_is_refused_and_nothing_changes(self):
        for vrf, profile in (("fw", "SHARED_EXIT"), ("app", "NO_GROUPS")):
            before = self._bytes()
            result = self._add(vrf=vrf, interface="swp25.3100")
            self.assertFalse(result.get("success"), result)
            self.assertIn(f"BGP profile {profile} (VRF {vrf} on edge-a) has no external peer group", result["error"])
            self.assertIn("Nothing was changed.", result["error"])
            self.assertEqual(self._bytes(), before)

    def test_peer_is_saved_in_host_vars_only(self):
        before = self._bytes()
        result = self._add(weight=50)
        self.assertTrue(result.get("success"), result)
        self.assertEqual((result["bgp_profile"], result["peer_group"], result["profile_created"]),
                         ("SHARED_BLEAF", "External", False))
        after = self._bytes()
        self.assertEqual(after["bgp_profiles.yaml"], before["bgp_profiles.yaml"])
        self.assertEqual(after["edge-b.yaml"], before["edge-b.yaml"])
        host = self._host("edge-a")
        self.assertEqual(host["vrfs"]["svc"]["bgp"]["bgp_profile"], "SHARED_BLEAF")
        self.assertEqual(dict(host["vrfs"]["svc"]["bgp"]["peers"]["198.51.100.1"]),
                         {"peer_group": "External", "weight": 50})
        self.assertEqual(dict(host["interfaces"]["swp25"]["subinterfaces"][3101]),
                         {"ip": "198.51.100.0/31", "vlan": 3101, "vrf": "svc"})
        # the same profile on a second device is not a collision
        self.assertTrue(self._add(device="edge-b", remote_peer="198.51.100.3",
                                  local_ip="198.51.100.2/31").get("success"))

    def test_policy_and_soft_reconfiguration_use_the_shape_the_role_reads(self):
        result = self._add(policy_name="rm_in", policy_direction="inbound", soft_reconfiguration=True)
        self.assertTrue(result.get("success"), result)
        node = self._host("edge-a")["vrfs"]["svc"]["bgp"]["peers"]["198.51.100.1"]
        self.assertEqual({k: (dict(v) if hasattr(v, "items") else v) for k, v in node.items()},
                         {"peer_group": "External", "policy": {"name": "rm_in", "direction": "inbound"},
                          "soft_reconfiguration": True})

    def test_list_form_peers_are_promoted_to_a_mapping(self):
        self._write_host("edge-a", EDGE, """\
          peers:
            192.0.2.30:
              peer_group: External
              description: fw-svc
            192.0.2.31: {}
""", """\
          peers:
            - 192.0.2.31
""")
        self.assertTrue(self._add().get("success"))
        peers = self._host("edge-a")["vrfs"]["svc"]["bgp"]["peers"]
        self.assertEqual({k: dict(v) for k, v in peers.items()},
                         {"192.0.2.31": {}, "198.51.100.1": {"peer_group": "External"}})

    def test_neighbor_the_vrf_already_has_is_refused(self):
        before = self._bytes()
        self.assertEqual(self._add(remote_peer="192.0.2.30").get("error"),
                         "Peer 192.0.2.30 already exists in VRF svc on edge-a")
        self.assertEqual(self._add(remote_peer="192.0.2.20").get("error"),
                         "Peer 192.0.2.20 already exists in peer group External of BGP profile SHARED_BLEAF")
        self.assertEqual(self._bytes(), before)

    def test_first_explicit_peer_does_not_switch_off_auto_discovery(self):
        before = self._bytes()
        result = self._add(device="disc-a", vrf="default", interface="swp9.3101")
        self.assertFalse(result.get("success"), result)
        self.assertIn("10.254.0.0/16 auto-discovery", result["error"])
        self.assertEqual(self._bytes(), before)
        # a peers key that is already there has switched discovery off
        self._write_host("disc-a", DISCOVERY_HOST, "bgp_profile: AUTO", "bgp_profile: AUTO\n          peers: {}")
        self.assertTrue(self._add(device="disc-a", vrf="default", interface="swp9.3101").get("success"))

    def test_vrf_without_a_usable_profile_is_refused(self):
        self._write_host("edge-a", EDGE, "bgp_profile: NO_GROUPS", "asn: 65001")
        self._write_host("edge-b", EDGE, "bgp_profile: NO_GROUPS", "bgp_profile: GONE")
        before = self._bytes()
        self.assertEqual(self._add(vrf="app").get("error"), "No BGP profile configured for VRF app")
        self.assertEqual(self._add(device="edge-b", vrf="app").get("error"), "BGP profile GONE not found")
        self.assertEqual(self._bytes(), before)

    def test_a_peer_that_is_not_on_the_link_is_refused(self):
        """A local IP without its mask became /31, which does not hold the peer, and all of it was "configured successfully"."""
        before = self._bytes()
        for local, peer, problem in (
                ("203.0.113.9", "203.0.113.10", "The peer 203.0.113.10 is not in the subnet of the local IP, 203.0.113.8/31. 203.0.113.9 was entered without a prefix length "
                                                "and taken as 203.0.113.9/31; write it, such as 203.0.113.9/30"),
                ("203.0.113.5/30", "203.0.113.12", "The peer 203.0.113.12 is not in the subnet of the local IP, 203.0.113.4/30"),
                ("203.0.113.13/30", "203.0.113.13", "The peer 203.0.113.13 is the local IP itself"),
                ("2001:db8::9", "2001:db8::a", "taken as 2001:db8::9/127")):
            with self.subTest(local):
                self.assertIn(problem, self._add(local_ip=local, remote_peer=peer)["error"])
        self.assertEqual(self._bytes(), before)
        self.assertTrue(self._add(local_ip="203.0.113.9/30", remote_peer="203.0.113.10")["success"])
        # The same link once more, on another port
        self.assertIn("203.0.113.10/30 overlaps 203.0.113.9/30 of swp25.", self._add(interface="swp26.3102", local_ip="203.0.113.10/30", remote_peer="203.0.113.9")["error"])

    def test_a_peer_group_with_multihop_has_peers_behind_the_link(self):
        link = {"interface": "swp26.3105", "local_ip": "203.0.113.17/30", "remote_peer": "198.51.100.77"}
        self.assertIn("is not in the subnet", self._add(**link)["error"])
        profiles = self.bgp_file.read_text()
        self.assertEqual(profiles.count("      External:\n"), profiles.count("      External:\n        "))
        self.bgp_file.write_text(profiles.replace("      External:\n", "      External:\n        multihop_ttl: 2\n"))
        self.assertTrue(self._add(**link)["success"])
        self.assertTrue(self._update(original_peer="198.51.100.77", remote_peer="198.51.100.78", weight=None, interface="swp26.3105",
                                     original_interface="swp26.3105", local_ip="203.0.113.17/30")["success"])
        self.assertIn("is the local IP itself", self._add(**dict(link, interface="swp26.3106", local_ip="203.0.113.21/30", remote_peer="203.0.113.21"))["error"])

    def test_one_neighbor_cannot_be_added_under_two_spellings(self):
        # the role renders every key of vrfs.<vrf>.bgp.peers as its own neighbor
        result = self._add(remote_peer="2001:DB8::1", local_ip="2001:db8::/127")
        self.assertTrue(result.get("success"), result)
        self.assertIn("2001:db8::1", self._host("edge-a")["vrfs"]["svc"]["bgp"]["peers"])
        before = self._bytes()
        for vlan, spelling in ((3102, "2001:db8::1"), (3103, "2001:DB8::1"), (3104, "2001:db8:0:0:0:0:0:1")):
            result = self._add(remote_peer=spelling, interface=f"swp25.{vlan}", local_ip="2001:db8:2::/127")
            self.assertEqual(result.get("error"), "Peer 2001:db8::1 already exists in VRF svc on edge-a")
        self.assertEqual(self._bytes(), before)

    def test_add_then_delete_leaves_the_inventory_as_it_was(self):
        before = self._host("edge-a")
        files = self._bytes()
        self.assertTrue(self._add(weight=50).get("success"))
        # the peer is on this device, the shared profile and its other users are not written
        added = self._bytes()
        self.assertEqual(added["bgp_profiles.yaml"], files["bgp_profiles.yaml"])
        self.assertEqual(added["edge-b.yaml"], files["edge-b.yaml"])
        self.assertEqual(dict(self._host("edge-a")["vrfs"]["svc"]["bgp"]["peers"]["198.51.100.1"]),
                         {"peer_group": "External", "weight": 50})
        result = self._delete("198.51.100.1", interface="swp25.3101")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["message"], "Deleted external peer 198.51.100.1 from edge-a")
        self.assertEqual(self._host("edge-a"), before)
        self.assertEqual(self._bytes()["bgp_profiles.yaml"], files["bgp_profiles.yaml"])


class ListExternalPeersTest(PeerModelCase):
    def _list(self):
        result = run_action(LIST_EXTERNAL_PEERS_BODY, {}, self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        return result, {(p["device"], p["vrf"], p["remote_peer"]): p for p in result["peers"]}

    def test_host_level_peers_are_listed_and_shared_profile_peers_are_marked(self):
        result, rows = self._list()
        self.assertEqual(len(result["peers"]), 4)
        # 192.0.2.31 has no peer_group: the role puts it in the first peer
        # group of the profile (Underlay), which is not a fabric-exit group
        self.assertEqual(sorted(rows), sorted(
            (device, "svc", ip) for device in ("edge-a", "edge-b") for ip in ("192.0.2.20", "192.0.2.30")))
        shared = rows[("edge-a", "svc", "192.0.2.20")]
        self.assertEqual((shared["source"], shared["shared_with"]), ("profile", ["edge-b/svc"]))
        self.assertEqual(rows[("edge-b", "svc", "192.0.2.20")]["shared_with"], ["edge-a/svc"])
        own = rows[("edge-a", "svc", "192.0.2.30")]
        self.assertEqual((own["source"], own["shared_with"], own["peer_group"]), ("host", [], "External"))
        self.assertEqual(sorted(d["hostname"] for d in result["devices"]), ["edge-a", "edge-b"])

    def test_every_profile_with_an_exit_group_can_take_a_peer(self):
        result, _ = self._list()
        # AUTO has an External group without peers; SHARED_EXIT has no exit group
        self.assertEqual(result["bgp_profiles"], {
            "SHARED_BLEAF": {"has_external": True, "peer_group": "External", "bfd_enabled": False},
            "AUTO": {"has_external": True, "peer_group": "External", "bfd_enabled": False},
        })

    def test_host_row_takes_its_settings_from_the_host_entry_and_the_group(self):
        self._write_host("disc-a", DISCOVERY_HOST, "bgp_profile: AUTO", "bgp_profile: AUTO\n          peers: {}")
        self.assertTrue(self._add(device="disc-a", vrf="default", interface="swp9.3101", weight=50,
                                  policy_name="rm_in", policy_direction="inbound",
                                  soft_reconfiguration=True).get("success"))
        profiles = textwrap.dedent(BGP_PROFILES)
        self.bgp_file.write_text(profiles.replace(
            "  AUTO:\n    peer_groups:\n      External:\n        peer_type: external\n",
            "  AUTO:\n    peer_groups:\n      External:\n        peer_type: external\n        enable_bfd: true\n"))
        self.assertIn("enable_bfd: true", self.bgp_file.read_text())
        result, rows = self._list()
        row = rows[("disc-a", "default", "198.51.100.1")]
        self.assertEqual(row, {
            "device": "disc-a", "vrf": "default", "bgp_profile": "AUTO", "peer_group": "External",
            "source": "host", "shared_with": [], "interface": "swp9.3101", "local_ip": "198.51.100.0",
            "local_ip_cidr": "198.51.100.0/31", "remote_peer": "198.51.100.1", "weight": 50,
            "policy_name": "rm_in", "policy_direction": "inbound", "soft_reconfiguration": True,
            "bfd_enabled": True,
        })
        # a device whose only rows are host-level peers is still a device of the page
        self.assertIn("disc-a", [d["hostname"] for d in result["devices"]])

    def test_peer_without_peer_group_follows_the_first_static_group(self):
        # Cilium only serves a listen range, so the role puts a peer without
        # peer_group into External, the first other group of the profile
        self.bgp_file.write_text(textwrap.dedent("""\
            bgp_profiles:
              K8S:
                peer_groups:
                  Cilium:
                    peer_type: external
                  External:
                    peer_type: external
        """))
        (self.host_vars / "edge-a.yaml").write_text(textwrap.dedent("""\
            vrfs:
              svc:
                bgp:
                  bgp_profile: K8S
                  dynamic_neighbor:
                    listen_range:
                      203.0.113.0/24: Cilium
                  peers:
                    - 192.0.2.40
        """))
        (self.host_vars / "edge-b.yaml").unlink()
        result, rows = self._list()
        self.assertEqual(list(rows), [("edge-a", "svc", "192.0.2.40")])
        self.assertEqual(rows[("edge-a", "svc", "192.0.2.40")]["peer_group"], "External")


class DeleteExternalPeerTest(PeerModelCase):
    def test_host_level_peer_is_removed_from_this_device_only(self):
        before = self._bytes()
        result = self._delete("192.0.2.30")
        self.assertTrue(result.get("success"), result)
        after = self._bytes()
        self.assertEqual(after["bgp_profiles.yaml"], before["bgp_profiles.yaml"])
        self.assertEqual(after["edge-b.yaml"], before["edge-b.yaml"])
        self.assertEqual(list(self._host("edge-a")["vrfs"]["svc"]["bgp"]["peers"]), ["192.0.2.31"])

    def test_last_host_level_peer_drops_the_key_unless_discovery_would_return(self):
        for ip in ("192.0.2.30", "192.0.2.31"):
            self.assertTrue(self._delete(ip).get("success"))
        self.assertNotIn("peers", self._host("edge-a")["vrfs"]["svc"]["bgp"])
        # Without the key the role would discover the 10.254.0.0/16 neighbors
        # of this VRF again: the emptied mapping stays
        self._write_host("disc-a", DISCOVERY_HOST, "bgp_profile: AUTO",
                         "bgp_profile: AUTO\n          peers:\n            192.0.2.40:\n              peer_group: External")
        result = self._delete("192.0.2.40", device="disc-a", vrf="default")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(dict(self._host("disc-a")["vrfs"]["default"]["bgp"]["peers"]), {})

    def test_shared_profile_peer_needs_confirmation(self):
        before = self._bytes()
        result = self._delete("192.0.2.20")
        self.assertFalse(result.get("success"), result)
        self.assertTrue(result.get("shared"))
        self.assertIn("Peer 192.0.2.20 is defined in BGP profile SHARED_BLEAF (peer group External), "
                      "which is also used by: edge-b/svc. Deleting it removes the neighbor from all of them.",
                      result["error"])
        self.assertEqual(result.get("shared_with"), ["edge-b/svc"])
        self.assertEqual(self._bytes(), before)

        # The confirmation names who it covers: the flag alone confirms nobody
        result = self._delete("192.0.2.20", apply_to_shared=True, confirmed_shared=["edge-b/svc"])
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["message"],
                         "Deleted external peer 192.0.2.20 from BGP profile SHARED_BLEAF (edge-a/svc, edge-b/svc)")
        self.assertNotIn("192.0.2.20", self._profiles()["SHARED_BLEAF"]["peer_groups"]["External"]["peers"])
        self.assertEqual({k: v for k, v in self._bytes().items() if k != "bgp_profiles.yaml"},
                         {k: v for k, v in before.items() if k != "bgp_profiles.yaml"})

    def test_profile_used_from_group_vars_is_named_and_can_be_confirmed(self):
        # The guard also counts group_vars files, which are not a device and
        # have no row in the list: the refusal names them for the page
        (self.host_vars / "edge-b.yaml").unlink()
        group = self.ansible_dir / "inventory" / "group_vars" / "leaf"
        group.mkdir()
        (group / "vrfs.yaml").write_text("vrfs:\n  svc:\n    bgp:\n      bgp_profile: SHARED_BLEAF\n")
        rows = run_action(LIST_EXTERNAL_PEERS_BODY, {}, self.ansible_dir)["peers"]
        self.assertEqual([r["shared_with"] for r in rows if r["remote_peer"] == "192.0.2.20"], [[]])
        before = self._bytes()
        for refused in (self._delete("192.0.2.20"), self._update(original_peer="192.0.2.20", remote_peer="192.0.2.20")):
            self.assertEqual((refused.get("success"), refused.get("shared"), refused.get("shared_with")),
                             (False, True, ["group_vars/leaf/vrfs.yaml (VRF svc)"]))
            self.assertIn("which is also used by: group_vars/leaf/vrfs.yaml (VRF svc). ", refused["error"])
        self.assertEqual(self._bytes(), before)

        # The confirmation names who it covers: the flag alone confirms nobody
        result = self._delete("192.0.2.20", apply_to_shared=True,
                              confirmed_shared=["group_vars/leaf/vrfs.yaml (VRF svc)"])
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["message"], "Deleted external peer 192.0.2.20 from BGP profile SHARED_BLEAF "
                                            "(edge-a/svc, group_vars/leaf/vrfs.yaml (VRF svc))")

    def test_host_level_peer_is_found_under_another_spelling_of_its_address(self):
        self._write_host("edge-a", EDGE, "            192.0.2.31: {}\n",
                         '            192.0.2.31: {}\n            "2001:DB8::9":\n              peer_group: External\n')
        result = self._delete("2001:db8::9")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(list(self._host("edge-a")["vrfs"]["svc"]["bgp"]["peers"]), ["192.0.2.30", "192.0.2.31"])

    def test_refused_shared_delete_keeps_the_subinterface(self):
        self._write_host("edge-a", EDGE, "        description: fw\n", """\
        description: fw
        subinterfaces:
          3000:
            ip: 192.0.2.21/31
            vlan: 3000
            vrf: svc
""")
        before = self._bytes()
        result = self._delete("192.0.2.20", interface="swp25.3000")
        self.assertTrue(result.get("shared"), result)
        self.assertEqual(self._bytes(), before)

    def test_profile_peer_of_a_single_device_vrf_needs_no_confirmation(self):
        (self.host_vars / "edge-b.yaml").unlink()
        before = self._bytes()
        result = self._delete("192.0.2.20")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["message"], "Deleted external peer 192.0.2.20 from edge-a")
        self.assertNotIn("192.0.2.20", self._profiles()["SHARED_BLEAF"]["peer_groups"]["External"]["peers"])
        self.assertEqual(self._bytes()["edge-a.yaml"], before["edge-a.yaml"])


class UpdateExternalPeerTest(PeerModelCase):
    def test_host_level_peer_without_interface_is_saved_on_this_device_only(self):
        before = self._bytes()
        result = self._update()
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["message"], "Updated external peer 192.0.2.30 on edge-a")
        after = self._bytes()
        self.assertEqual(after["bgp_profiles.yaml"], before["bgp_profiles.yaml"])
        self.assertEqual(after["edge-b.yaml"], before["edge-b.yaml"])
        self.assertEqual(dict(self._host("edge-a")["vrfs"]["svc"]["bgp"]["peers"]["192.0.2.30"]),
                         {"peer_group": "External", "description": "fw-svc", "weight": 77})

    def test_host_level_peer_ip_change_renames_the_entry(self):
        result = self._update(remote_peer="192.0.2.33", weight=None, soft_reconfiguration=True)
        self.assertTrue(result.get("success"), result)
        peers = self._host("edge-a")["vrfs"]["svc"]["bgp"]["peers"]
        self.assertEqual({k: dict(v) for k, v in peers.items()}, {
            "192.0.2.31": {},
            "192.0.2.33": {"peer_group": "External", "description": "fw-svc", "soft_reconfiguration": True},
        })

    def test_host_level_peer_writes_the_profile_only_for_a_bfd_change(self):
        before = self._bytes()
        self.assertTrue(self._update(bfd_enabled=True).get("success"))
        after = self._bytes()
        self.assertNotEqual(after["bgp_profiles.yaml"], before["bgp_profiles.yaml"])
        groups = self._profiles()["SHARED_BLEAF"]["peer_groups"]
        self.assertIs(groups["External"]["enable_bfd"], True)
        self.assertNotIn("enable_bfd", groups["Underlay"])
        # the group already has the requested value: the profile file is left alone
        self.assertTrue(self._update(bfd_enabled=True, weight=78).get("success"))
        self.assertEqual(self._bytes()["bgp_profiles.yaml"], after["bgp_profiles.yaml"])

    def test_host_level_peer_keeps_its_subinterface_in_the_same_file(self):
        self.assertTrue(self._add().get("success"))
        before = self._bytes()
        result = self._update(original_peer="198.51.100.1", remote_peer="198.51.100.1", weight=10,
                              interface="swp25.3101", original_interface="swp25.3101",
                              local_ip="198.51.100.0/31")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["message"], "Updated external peer 198.51.100.1 on edge-a (swp25.3101)")
        self.assertEqual(self._bytes()["bgp_profiles.yaml"], before["bgp_profiles.yaml"])
        host = self._host("edge-a")
        self.assertEqual(dict(host["vrfs"]["svc"]["bgp"]["peers"]["198.51.100.1"]),
                         {"peer_group": "External", "weight": 10})
        self.assertEqual(dict(host["interfaces"]["swp25"]["subinterfaces"][3101]),
                         {"ip": "198.51.100.0/31", "vlan": 3101, "vrf": "svc"})

    def test_shared_profile_peer_needs_confirmation(self):
        before = self._bytes()
        result = self._update(original_peer="192.0.2.20", remote_peer="192.0.2.20")
        self.assertFalse(result.get("success"), result)
        self.assertTrue(result.get("shared"))
        self.assertIn("Peer 192.0.2.20 is defined in BGP profile SHARED_BLEAF (peer group External), "
                      "which is also used by: edge-b/svc. Saving changes the neighbor on all of them.",
                      result["error"])
        self.assertEqual(result.get("shared_with"), ["edge-b/svc"])
        self.assertEqual(self._bytes(), before)

        # The confirmation names who it covers: the flag alone confirms nobody
        result = self._update(original_peer="192.0.2.20", remote_peer="192.0.2.20", apply_to_shared=True,
                              confirmed_shared=["edge-b/svc"])
        self.assertTrue(result.get("success"), result)
        peer = self._profiles()["SHARED_BLEAF"]["peer_groups"]["External"]["peers"]["192.0.2.20"]
        self.assertEqual(dict(peer), {"weight": 77})
        self.assertEqual({k: v for k, v in self._bytes().items() if k != "bgp_profiles.yaml"},
                         {k: v for k, v in before.items() if k != "bgp_profiles.yaml"})

    def test_peer_ip_the_vrf_already_has_is_refused(self):
        before = self._bytes()
        # 192.0.2.20 is a peer of the profile's External group, 192.0.2.31 a host-level peer
        for taken in ("192.0.2.20", "192.0.2.31"):
            self.assertEqual(self._update(remote_peer=taken).get("error"),
                             f"Peer {taken} already exists in VRF svc on edge-a")
        self.assertEqual(self._bytes(), before)

    def test_peer_address_is_compared_by_value(self):
        # hand-written, not in the canonical spelling
        self._write_host("edge-a", EDGE, "            192.0.2.31: {}\n",
                         '            192.0.2.31: {}\n            "2001:DB8::9":\n              peer_group: External\n')
        before = self._bytes()
        self.assertEqual(self._update(remote_peer="2001:db8:0::9").get("error"),
                         "Peer 2001:db8::9 already exists in VRF svc on edge-a")
        self.assertEqual(self._bytes(), before)
        # the same address retyped is not a rename: the entry keeps its key
        result = self._update(original_peer="2001:DB8::9", remote_peer="2001:db8::9", weight=5)
        self.assertTrue(result.get("success"), result)
        peers = self._host("edge-a")["vrfs"]["svc"]["bgp"]["peers"]
        self.assertEqual(list(peers), ["192.0.2.30", "192.0.2.31", "2001:DB8::9"])
        self.assertEqual(dict(peers["2001:DB8::9"]), {"peer_group": "External", "weight": 5})
        # a new address is stored in its canonical spelling
        self.assertTrue(self._update(remote_peer="2001:DB8::A").get("success"))
        peers = self._host("edge-a")["vrfs"]["svc"]["bgp"]["peers"]
        self.assertEqual(sorted(peers), ["192.0.2.31", "2001:DB8::9", "2001:db8::a"])
        self.assertEqual(peers["2001:db8::a"]["description"], "fw-svc")

    def _peer_policy(self, lines):
        # 192.0.2.30 of edge-a with a hand-written policy
        self._write_host("edge-a", EDGE, "              description: fw-svc\n",
                         "              description: fw-svc\n              policy:\n"
                         + "".join(f"                {line}\n" for line in lines))

    def _policy(self):
        policy = self._host("edge-a")["vrfs"]["svc"]["bgp"]["peers"]["192.0.2.30"].get("policy")
        return None if policy is None else dict(policy)

    def test_policy_the_dialog_cannot_show_survives_a_save(self):
        # The role also reads policy: {inbound, outbound}. The list shows no
        # policy for such a peer, so the dialog posts none
        self._peer_policy(["inbound: rm_in", "outbound: rm_out"])
        before = self._host("edge-a")
        self.assertTrue(self._update(weight=None).get("success"))
        self.assertEqual(self._host("edge-a"), before)

    def test_policy_keeps_the_keys_the_dialog_does_not_know(self):
        self._peer_policy(["name: rm_in", "direction: inbound", "address_family: ipv6-unicast"])
        # the dialog posts the policy it showed
        self.assertTrue(self._update(policy_name="rm_in", policy_direction="inbound").get("success"))
        self.assertEqual(self._policy(), {"name": "rm_in", "direction": "inbound", "address_family": "ipv6-unicast"})
        self.assertTrue(self._update(policy_name="rm_new", policy_direction="outbound").get("success"))
        self.assertEqual(self._policy(), {"name": "rm_new", "direction": "outbound", "address_family": "ipv6-unicast"})
        # switched off in the dialog: the policy it showed is removed
        self.assertTrue(self._update().get("success"))
        self.assertIsNone(self._policy())

    def test_policy_is_not_stored_where_the_role_would_not_read_it(self):
        self._peer_policy(["inbound: rm_in"])
        before = self._bytes()
        # the role reads policy.inbound before name/direction
        error = self._update(policy_name="rm_new", policy_direction="inbound").get("error", "")
        self.assertIn("Peer 192.0.2.30 already has an inbound route policy (rm_in) stored as policy.inbound", error)
        self.assertIn("Nothing was changed.", error)
        self.assertEqual(self._bytes(), before)
        # the other direction is free, and switching it off again removes only that
        self.assertTrue(self._update(policy_name="rm_out", policy_direction="outbound").get("success"))
        self.assertEqual(self._policy(), {"inbound": "rm_in", "name": "rm_out", "direction": "outbound"})
        self.assertTrue(self._update().get("success"))
        self.assertEqual(self._policy(), {"inbound": "rm_in"})

    def test_profile_level_peer_keeps_a_policy_the_dialog_cannot_show(self):
        (self.host_vars / "edge-b.yaml").unlink()
        profiles = textwrap.dedent(BGP_PROFILES)
        self.bgp_file.write_text(profiles.replace(
            "            soft_reconfiguration: true\n",
            "            soft_reconfiguration: true\n            policy:\n              outbound: rm_out\n"))
        result = self._update(original_peer="192.0.2.20", remote_peer="192.0.2.20", weight=None,
                              soft_reconfiguration=True)
        self.assertTrue(result.get("success"), result)
        peer = self._profiles()["SHARED_BLEAF"]["peer_groups"]["External"]["peers"]["192.0.2.20"]
        self.assertEqual({k: (dict(v) if hasattr(v, "items") else v) for k, v in peer.items()},
                         {"soft_reconfiguration": True, "policy": {"outbound": "rm_out"}})

    def _hand_written_link(self):
        # swp25.3101 and its host-level peer, neither created by this page
        text = EDGE.replace("            192.0.2.31: {}\n",
                            "            192.0.2.31: {}\n            198.51.100.1:\n              peer_group: External\n")
        self._write_host("edge-a", text, "        description: fw\n", HAND_WRITTEN_LINK)
        # the fields savePeerEdit() posts for that row when nothing was edited
        return {"original_peer": "198.51.100.1", "remote_peer": "198.51.100.1", "weight": None,
                "interface": "swp25.3101", "original_interface": "swp25.3101", "local_ip": "198.51.100.0/31"}

    def test_unchanged_save_keeps_a_hand_written_subinterface(self):
        link = self._hand_written_link()
        before = self._host("edge-a")
        self.assertTrue(self._update(**link).get("success"))
        self.assertEqual(self._host("edge-a"), before)
        # a new local IP changes the address and nothing else
        link["local_ip"] = "198.51.100.4/31"
        self.assertEqual(self._update(**link).get("error"), "The peer 198.51.100.1 is not in the subnet of the local IP, 198.51.100.4/31. Nothing was changed.")
        link.update(original_peer="198.51.100.1", remote_peer="198.51.100.5")
        self.assertTrue(self._update(**link).get("success"))
        self.assertEqual(dict(self._host("edge-a")["interfaces"]["swp25"]["subinterfaces"][3101]),
                         dict(HAND_WRITTEN_SUBIF, ip="198.51.100.4/31"))

    def test_moved_subinterface_takes_its_other_keys_along(self):
        link = self._hand_written_link()
        link["interface"] = "swp26.3101"
        self.assertTrue(self._update(**link).get("success"))
        interfaces = self._host("edge-a")["interfaces"]
        self.assertNotIn("subinterfaces", interfaces["swp25"])
        self.assertEqual({k: dict(v) for k, v in interfaces["swp26"]["subinterfaces"].items()},
                         {3101: HAND_WRITTEN_SUBIF})

    def test_subinterface_still_needs_a_local_ip(self):
        before = self._bytes()
        self.assertEqual(self._update(interface="swp25.3101").get("error"), "Missing required fields")
        self.assertEqual(self._update(remote_peer="").get("error"), "Missing required fields")
        self.assertEqual(self._update(local_ip="not-an-ip").get("error"), "Invalid local IP: not-an-ip")
        self.assertEqual(self._bytes(), before)


class SharedHelpersTest(unittest.TestCase):
    """The helpers the three write actions share (NFA_REF_SCAN_DEF)."""

    @classmethod
    def setUpClass(cls):
        cls.ns = {}
        exec(_bash_single_quoted_var("NFA_REF_SCAN_DEF"), cls.ns)

    def test_exit_peer_group_is_the_first_tagged_or_named_group(self):
        exit_group = self.ns["_exit_peer_group"]
        self.assertEqual(exit_group({"peer_groups": {"A": {}, "WAN": {"fabric_exit": True}, "External": {}}}), "WAN")
        self.assertEqual(exit_group({"peer_groups": {"A": None, "External": None}}), "External")
        for profile in (None, {}, {"peer_groups": None}, {"peer_groups": {"A": {"fabric_exit": False}}}):
            self.assertIsNone(exit_group(profile))

    def test_peer_listed_reads_a_mapping_or_a_list(self):
        listed = self.ns["_peer_listed"]
        self.assertTrue(listed({"192.0.2.1": None}, "192.0.2.1"))
        self.assertTrue(listed(["192.0.2.1"], "192.0.2.1"))
        for peers in (None, {}, [], "192.0.2.1", {"192.0.2.2": {}}):
            self.assertFalse(listed(peers, "192.0.2.1"))
        # an address is the same neighbor in every spelling; the stored key is returned
        self.assertTrue(listed({"2001:db8::1": {}}, "2001:DB8:0::1"))
        self.assertEqual(self.ns["_peer_key"](["swp1", "2001:DB8::1"], "2001:db8::1"), "2001:DB8::1")
        self.assertIsNone(self.ns["_peer_key"]({"2001:db8::2": {}}, "2001:db8::1"))
        # a name that is not an address (an unnumbered interface) is compared as text
        self.assertTrue(listed(["swp1"], "swp1"))
        self.assertFalse(listed(["swp1"], "SWP1"))

    def test_auto_discovery_needs_a_peerless_group_and_a_fabric_address_in_the_vrf(self):
        active = self.ns["_vrf_autodiscovery_active"]
        profile = {"peer_groups": {"Underlay": {"peer_type": "external"}}}
        host = {"vrfs": {"default": {"bgp": {}}, "svc": {"bgp": {}}},
                "interfaces": {"swp1": {"ip": "10.254.0.1/31"}, "swp2": None, "lo": {"ip": "192.0.2.1/32"}}}
        self.assertTrue(active(host, "default", profile))
        # the interface is in the default VRF, not in svc
        self.assertFalse(active(host, "svc", profile))
        self.assertTrue(active({"interfaces": {"swp3": {"ip": ["192.0.2.9/31", "10.254.3.0/31"], "vrf": "svc"}}},
                               "svc", profile))
        # no interface inside 10.254.0.0/16 (10.25.4.0/31 only looks similar)
        self.assertFalse(active({"interfaces": {"swp1": {"ip": "10.25.4.0/31"}}}, "default", profile))
        # every group lists its peers, or the only one without serves a listen range
        self.assertFalse(active(host, "default", {"peer_groups": {"Underlay": {"peers": {}}}}))
        listen = {"vrfs": {"default": {"bgp": {"dynamic_neighbor": {"listen_range": {"203.0.113.0/24": "Underlay"}}}}},
                  "interfaces": host["interfaces"]}
        self.assertFalse(active(listen, "default", profile))
        for no_groups in (None, {}, {"peer_groups": None}):
            self.assertFalse(active(host, "default", no_groups))


class ProfileUsersTest(PeerModelCase):
    def setUp(self):
        super().setUp()
        self.ns = {}
        exec(_bash_single_quoted_var("NFA_REF_SCAN_DEF"), self.ns)
        self.inventory = str(self.ansible_dir / "inventory")
        group = self.ansible_dir / "inventory" / "group_vars" / "leaf"
        group.mkdir()
        (group / "vrfs.yml").write_text("vrfs:\n  svc:\n    bgp:\n      bgp_profile: SHARED_BLEAF\n")

    def test_other_users_are_devices_and_group_files(self):
        users = self.ns["_bgp_profile_other_users"]
        self.assertEqual(users(self.inventory, YAML(), "SHARED_BLEAF", "edge-a", "svc"),
                         ["edge-b/svc", "group_vars/leaf/vrfs.yml (VRF svc)"])
        # a VRF that does not use the profile itself leaves nobody out
        self.assertEqual(users(self.inventory, YAML(), "SHARED_BLEAF", "edge-a", "fw"),
                         ["edge-a/svc", "edge-b/svc", "group_vars/leaf/vrfs.yml (VRF svc)"])
        self.assertEqual(users(self.inventory, YAML(), "NO_GROUPS", "edge-a", "app"), ["edge-b/app"])

    def test_profile_refs_of_the_other_actions_keep_their_shape(self):
        # delete_bgp_profile returns these to its page as they are
        refs = self.ns["_scan_bgp_profile_refs"](self.inventory, YAML(), "SHARED_BLEAF")
        self.assertEqual(sorted(refs, key=lambda r: r["device"]),
                         [{"device": "edge-a", "vrf": "svc"}, {"device": "edge-b", "vrf": "svc"},
                          {"device": "vrfs", "vrf": "svc"}])


class SourceContractTest(unittest.TestCase):
    def test_add_action_cannot_create_or_swap_a_profile(self):
        for gone in ("create_border_profile", "border_profile_suffix", "OVERLAY_BORDER"):
            self.assertNotIn(gone, ADD_EXTERNAL_PEER_BODY, gone)
        # host_vars is the only file the action writes
        self.assertEqual(ADD_EXTERNAL_PEER_BODY.count("_atomic_write_many(yaml,"), 1)
        self.assertIn("_atomic_write_many(yaml, [(host_data, host_file)])", ADD_EXTERNAL_PEER_BODY)


if __name__ == "__main__":
    unittest.main()
