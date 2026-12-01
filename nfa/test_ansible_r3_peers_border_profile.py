#!/usr/bin/env python3
"""delete-external-peer keeps an OVERLAY_BORDER_* profile, and the VRF on it,
while the VRF still has peers of its own or names a peer group of the profile.

The last peer stored in the fabric-exit group of an OVERLAY_BORDER_* profile
takes the emptied profile with it and moves the VRF to OVERLAY_LEAF. Peers
the VRF holds itself (vrfs.<vrf>.bgp.peers, where add-external-peer saves
them) are members of the peer groups of that profile: roles/nvue_yaml refuses
a device whose peer names a peer group the profile of its VRF does not have,
and list-external-peers shows a peer only under a fabric-exit group of that
profile. So while the VRF holds a peer, the profile and the VRF stay as they
are. The role refuses in the same way a peer group that the VRF names in
peer_group_overrides or in a dynamic-neighbor listen range, so these keep the
profile as well. Made-up names and documentation address ranges.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

import yaml as pyyaml


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "html" / "fabric-api.sh"
SCRIPT_TEXT = SCRIPT_PATH.read_text(encoding="utf-8")


def _bash_single_quoted_var(name):
    """Extract the value of a NAME='...' bash assignment (no inner quotes)."""
    marker = name + "='"
    start = SCRIPT_TEXT.index(marker) + len(marker)
    return SCRIPT_TEXT[start:SCRIPT_TEXT.index("'", start)]


def _heredoc_body(marker, opener="python3 << PYTHON\n"):
    """Extract the python heredoc body of a case branch by marker."""
    start = SCRIPT_TEXT.index(opener, SCRIPT_TEXT.index(marker)) + len(opener)
    body = SCRIPT_TEXT[start:SCRIPT_TEXT.index("\nPYTHON\n", start)]
    # Expand the shared defs exactly as the unquoted heredoc would
    body = re.sub(r"^\$(NFA_[A-Z_]+_DEF)$", lambda m: _bash_single_quoted_var(m.group(1)), body, flags=re.M)
    if "$NFA" in body:
        raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


DELETE_EXTERNAL_PEER_BODY = _heredoc_body("\n    delete-external-peer)\n")
LIST_EXTERNAL_PEERS_BODY = _heredoc_body("\n    list-external-peers)\n", "python3 << 'PYTHON'\n")


def run_action(body, post_data, ansible_dir):
    """Exec a heredoc body with POST_DATA/ANSIBLE_DIR set; return its JSON."""
    saved = {k: os.environ.get(k) for k in ("POST_DATA", "ANSIBLE_DIR", "NFA_DIR")}
    os.environ["POST_DATA"] = json.dumps(post_data)
    os.environ["ANSIBLE_DIR"] = str(ansible_dir)
    os.environ["NFA_DIR"] = str(ROOT / "nfa")
    stdout = io.StringIO()
    hook = sys.excepthook
    try:
        with contextlib.redirect_stdout(stdout):
            try:
                exec(compile(body, str(SCRIPT_PATH), "exec"), {"__name__": "__main__"})
            except SystemExit:
                pass
    finally:
        sys.excepthook = hook
        for key, val in saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
    return json.loads(stdout.getvalue().strip().splitlines()[-1])


PROFILES = """\
bgp_profiles:
  OVERLAY_LEAF:
    ipv4_unicast_af:
      redistribute_connected_routes: true
  OVERLAY_BORDER_01:
    ipv4_unicast_af:
      redistribute_connected_routes: true
    peer_groups:
      External:
        peer_type: external
        fabric_exit: true
        peers:
          192.0.2.1: {}
"""
HOST = """\
vrfs:
  default:
    lo: 198.51.100.1
  red:
    l3vni: 4001
    bgp:
      bgp_profile: OVERLAY_BORDER_01
%sinterfaces:
  swp1:
    description: wan
    subinterfaces:
      100:
        ip: 192.0.2.0/31
        vlan: 100
        vrf: red
      101:
        ip: 192.0.2.4/31
        vlan: 101
        vrf: red
"""
# name -> (the peers the VRF holds itself, as stored, the same as loaded)
OWN_PEERS = {
    "peer that names the group": (
        "      peers:\n        192.0.2.5:\n          peer_group: External\n",
        {"192.0.2.5": {"peer_group": "External"}}),
    "peer without a peer_group": (
        "      peers:\n        192.0.2.5: {}\n", {"192.0.2.5": {}}),
    "plain list of peers": (
        "      peers:\n      - 192.0.2.5\n", ["192.0.2.5"]),
}
# A second peer group of the border profile, for a listen range to name
SERVERS_GROUP = "      Servers:\n        peer_type: external\n"
# name -> (the key next to bgp_profile that names a peer group, as stored, the
# same as loaded)
NAMED_GROUPS = {
    "peer_group_overrides": (
        "      peer_group_overrides:\n        External:\n          description: wan-edge\n",
        {"peer_group_overrides": {"External": {"description": "wan-edge"}}}),
    "dynamic-neighbor listen range": (
        "      dynamic_neighbor:\n        listen_range:\n          198.51.100.0/24: Servers\n",
        {"dynamic_neighbor": {"listen_range": {"198.51.100.0/24": "Servers"}}}),
}
DELETE = {"device": "border1", "vrf": "red", "interface": "swp1.100", "remote_peer": "192.0.2.1"}


def _dangling_peer_groups(host, profiles):
    """What the role preflight refuses: a peer, a peer_group_overrides entry
    or a dynamic-neighbor listen range that names a peer group the profile of
    its VRF does not have."""
    bad = []
    for vrf_name, vrf in host["vrfs"].items():
        bgp = vrf.get("bgp") if isinstance(vrf, dict) else None
        if not isinstance(bgp, dict):
            continue
        known = list((profiles.get(bgp.get("bgp_profile")) or {}).get("peer_groups") or {})
        peers = bgp.get("peers")
        for peer, cfg in (peers.items() if isinstance(peers, dict) else ()):
            if isinstance(cfg, dict) and cfg.get("peer_group") is not None and cfg["peer_group"] not in known:
                bad.append((vrf_name, peer, cfg["peer_group"]))
        for group in bgp.get("peer_group_overrides") or {}:
            if group not in known:
                bad.append((vrf_name, "peer_group_overrides", group))
        for prefix, group in ((bgp.get("dynamic_neighbor") or {}).get("listen_range") or {}).items():
            if group not in known:
                bad.append((vrf_name, prefix, group))
    return bad


class BorderProfileTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        group_all.mkdir(parents=True)
        self.profiles = group_all / "bgp_profiles.yaml"
        self.host = self.host_vars / "border1.yaml"

    def _write(self, own_peers):
        self.profiles.write_text(PROFILES)
        self.host.write_text(HOST % own_peers)

    def _loaded(self):
        return (pyyaml.safe_load(self.host.read_text()),
                pyyaml.safe_load(self.profiles.read_text())["bgp_profiles"])

    def _listed(self):
        result = run_action(LIST_EXTERNAL_PEERS_BODY, {}, self.ansible_dir)
        self.assertIs(result["success"], True)
        return [(row["device"], row["vrf"], row["bgp_profile"], row["peer_group"],
                 row["remote_peer"], row["source"], row["interface"]) for row in result["peers"]]


class VrfWithOwnPeersKeepsItsProfileTest(BorderProfileTestBase):
    def test_last_profile_peer_goes_and_profile_and_vrf_stay(self):
        for name, (own_peers, loaded_peers) in OWN_PEERS.items():
            with self.subTest(own_peers=name):
                self._write(own_peers)
                result = run_action(DELETE_EXTERNAL_PEER_BODY, DELETE, self.ansible_dir)
                self.assertEqual(result, {
                    "success": True, "message": "Deleted external peer 192.0.2.1 from border1",
                    "subinterface_removed": True, "peer_removed": True, "profile_deleted": False})
                host, profiles = self._loaded()
                # The peer and its subinterface are gone
                self.assertEqual(list(host["interfaces"]["swp1"]["subinterfaces"]), [101])
                # The emptied key stays: without it the role would give the
                # group the neighbors it discovers in 10.254.0.0/16
                self.assertEqual(profiles["OVERLAY_BORDER_01"]["peer_groups"]["External"],
                                 {"peer_type": "external", "fabric_exit": True, "peers": {}})
                self.assertEqual(host["vrfs"]["red"]["bgp"],
                                 {"bgp_profile": "OVERLAY_BORDER_01", "peers": loaded_peers})
                self.assertEqual(_dangling_peer_groups(host, profiles), [])

    def test_remaining_peer_is_still_listed_for_the_page(self):
        for name, (own_peers, _loaded_peers) in OWN_PEERS.items():
            with self.subTest(own_peers=name):
                self._write(own_peers)
                self.assertEqual(sorted(row[4:6] for row in self._listed()),
                                 [("192.0.2.1", "profile"), ("192.0.2.5", "host")])
                self.assertIs(run_action(DELETE_EXTERNAL_PEER_BODY, DELETE, self.ansible_dir)["success"], True)
                self.assertEqual(self._listed(), [
                    ("border1", "red", "OVERLAY_BORDER_01", "External", "192.0.2.5", "host", "swp1.101")])

    def test_remaining_peer_can_then_be_deleted(self):
        self._write(OWN_PEERS["peer that names the group"][0])
        self.assertIs(run_action(DELETE_EXTERNAL_PEER_BODY, DELETE, self.ansible_dir)["success"], True)
        result = run_action(DELETE_EXTERNAL_PEER_BODY, dict(DELETE, interface="swp1.101", remote_peer="192.0.2.5"),
                            self.ansible_dir)
        self.assertIs(result["success"], True)
        self.assertIs(result["peer_removed"], True)
        self.assertIs(result["subinterface_removed"], True)
        host, profiles = self._loaded()
        self.assertNotIn("peers", host["vrfs"]["red"]["bgp"])
        self.assertNotIn("subinterfaces", host["interfaces"]["swp1"])
        self.assertEqual(_dangling_peer_groups(host, profiles), [])
        self.assertEqual(self._listed(), [])


class VrfThatNamesPeerGroupsKeepsItsProfileTest(BorderProfileTestBase):
    def test_last_profile_peer_goes_and_profile_and_vrf_stay(self):
        for name, (named, loaded) in NAMED_GROUPS.items():
            with self.subTest(names_a_group_in=name):
                self.profiles.write_text(PROFILES + SERVERS_GROUP)
                self.host.write_text(HOST % named)
                result = run_action(DELETE_EXTERNAL_PEER_BODY, DELETE, self.ansible_dir)
                self.assertEqual(result, {
                    "success": True, "message": "Deleted external peer 192.0.2.1 from border1",
                    "subinterface_removed": True, "peer_removed": True, "profile_deleted": False})
                host, profiles = self._loaded()
                self.assertEqual(list(host["interfaces"]["swp1"]["subinterfaces"]), [101])
                self.assertEqual(profiles["OVERLAY_BORDER_01"]["peer_groups"], {
                    "External": {"peer_type": "external", "fabric_exit": True, "peers": {}},
                    "Servers": {"peer_type": "external"}})
                self.assertEqual(host["vrfs"]["red"]["bgp"], dict({"bgp_profile": "OVERLAY_BORDER_01"}, **loaded))
                self.assertEqual(_dangling_peer_groups(host, profiles), [])


class VrfWithoutOwnPeersTest(BorderProfileTestBase):
    """The emptied border profile still goes when nothing of the VRF needs it."""

    def test_profile_is_deleted_and_vrf_moves_to_overlay_leaf(self):
        for name, own_peers, bgp in (
                ("no peers key", "", {"bgp_profile": "OVERLAY_LEAF"}),
                ("empty peers key", "      peers: {}\n", {"bgp_profile": "OVERLAY_LEAF", "peers": {}}),
                ("empty peer_group_overrides", "      peer_group_overrides: {}\n",
                 {"bgp_profile": "OVERLAY_LEAF", "peer_group_overrides": {}}),
                ("dynamic_neighbor without a listen range", "      dynamic_neighbor:\n        limit: 10\n",
                 {"bgp_profile": "OVERLAY_LEAF", "dynamic_neighbor": {"limit": 10}})):
            with self.subTest(own_peers=name):
                self._write(own_peers)
                result = run_action(DELETE_EXTERNAL_PEER_BODY, DELETE, self.ansible_dir)
                self.assertEqual(result, {
                    "success": True, "message": "Deleted external peer 192.0.2.1 from border1",
                    "subinterface_removed": True, "peer_removed": True, "profile_deleted": True})
                host, profiles = self._loaded()
                self.assertEqual(list(profiles), ["OVERLAY_LEAF"])
                self.assertEqual(host["vrfs"]["red"]["bgp"], bgp)
                self.assertEqual(_dangling_peer_groups(host, profiles), [])


class ProfileWithAnotherPeerGroupTest(BorderProfileTestBase):
    """A border profile whose other peer group still has peers is not empty:
    it stays, and the VRF stays on it."""

    def test_profile_with_peers_in_another_group_stays(self):
        for name, group in (
                ("mapping of peers", "      Transit:\n        peer_type: external\n        peers:\n          203.0.113.9: {}\n"),
                ("list of peers", "      Transit:\n        peer_type: external\n        peers:\n        - swp9\n")):
            with self.subTest(other_group=name):
                self.profiles.write_text(PROFILES + group)
                self.host.write_text(HOST % "")
                result = run_action(DELETE_EXTERNAL_PEER_BODY, DELETE, self.ansible_dir)
                self.assertIs(result["success"], True, result)
                self.assertIs(result["peer_removed"], True)
                self.assertIs(result["profile_deleted"], False)
                host, profiles = self._loaded()
                self.assertEqual(list(profiles), ["OVERLAY_LEAF", "OVERLAY_BORDER_01"])
                self.assertEqual(host["vrfs"]["red"]["bgp"]["bgp_profile"], "OVERLAY_BORDER_01")
                self.assertTrue(profiles["OVERLAY_BORDER_01"]["peer_groups"]["Transit"]["peers"])
                self.assertEqual(profiles["OVERLAY_BORDER_01"]["peer_groups"]["External"]["peers"], {})

    def test_profile_whose_other_group_has_no_peers_still_goes(self):
        self.profiles.write_text(PROFILES + SERVERS_GROUP)
        self.host.write_text(HOST % "")
        result = run_action(DELETE_EXTERNAL_PEER_BODY, DELETE, self.ansible_dir)
        self.assertIs(result["profile_deleted"], True, result)
        self.assertEqual(list(self._loaded()[1]), ["OVERLAY_LEAF"])


if __name__ == "__main__":
    unittest.main()
