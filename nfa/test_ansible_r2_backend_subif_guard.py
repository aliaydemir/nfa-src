#!/usr/bin/env python3
"""delete-subinterface refuses while a Fabric Exit peer of the device lives on it.

Fabric Exit > Add saves a peer in vrfs.<vrf>.bgp.peers of the device, as a
member of the fabric-exit peer group of the VRF profile. Deleting the
subinterface that carries the peer would leave a neighbor with no interface in
its subnet, so the guard counts those peers like the ones stored in the shared
profile. The peer and the subinterface are removed together on Fabric Exit.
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

from ruamel.yaml import YAML


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "html" / "fabric-api.sh"
SCRIPT_TEXT = SCRIPT_PATH.read_text(encoding="utf-8")


def _bash_single_quoted_var(name):
    """Extract the value of a NAME='...' bash assignment (no inner quotes)."""
    marker = name + "='"
    start = SCRIPT_TEXT.index(marker) + len(marker)
    return SCRIPT_TEXT[start:SCRIPT_TEXT.index("'", start)]


def _heredoc_body(marker, opener="python3 << PYTHON\n"):
    """Extract the python heredoc body of a case branch/function by marker."""
    start = SCRIPT_TEXT.index(opener, SCRIPT_TEXT.index(marker)) + len(opener)
    body = SCRIPT_TEXT[start:SCRIPT_TEXT.index("\nPYTHON\n", start)]
    # Expand the shared defs exactly as the unquoted heredoc would
    body = re.sub(r"^\$(NFA_[A-Z_]+_DEF)$", lambda m: _bash_single_quoted_var(m.group(1)), body, flags=re.M)
    if "$NFA" in body:
        raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


DELETE_SUBINTERFACE_BODY = _heredoc_body("\n    delete-subinterface)\n")
ADD_EXTERNAL_PEER_BODY = _heredoc_body("\n    add-external-peer)\n")
DELETE_EXTERNAL_PEER_BODY = _heredoc_body("\n    delete-external-peer)\n")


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


BGP_PROFILES = """\
bgp_profiles:
  TENANT:
    peer_groups:
      External:
        peer_type: external
        peers:
          10.250.0.1:
  OTHER:
    peer_groups:
      WAN:
        fabric_exit: true
        peers:
          - 10.251.0.1
  MIXED:
    peer_groups:
      Fabric:
        peer_type: external
      External:
        peer_type: external
  LISTEN:
    peer_groups:
      Servers:
        peer_type: external
      External:
        peer_type: external
  BARE:
    peer_groups:
      External:
"""
HOST = ("vrfs:\n  default: {}\n  BLUE:\n    bgp:\n      bgp_profile: %s\n%s"
        "interfaces:\n  swp1:\n    description: wan\n    subinterfaces:\n"
        "      1001:\n        ip: %s\n        vlan: 1001\n        vrf: BLUE\n")


def refusal(peer, profile, group):
    return {
        "success": False,
        "error": "Subinterface swp1.1001 carries the Fabric Exit BGP peer %s (VRF BLUE, profile %s, "
                 "peer group %s). Delete the peer on the Fabric Exit page instead - that removes the "
                 "peer and this subinterface together." % (peer, profile, group),
        "references": [{"peer": peer, "vrf": "BLUE", "bgp_profile": profile, "peer_group": group}],
    }


DELETED = {"success": True, "message": "Subinterface swp1.1001 deleted"}


class SubifGuardTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        self.group_all.mkdir(parents=True)
        (self.group_all / "bgp_profiles.yaml").write_text(BGP_PROFILES)

    def host(self, text, name="leaf1.yaml"):
        path = self.host_vars / name
        path.write_text(text)
        return path

    def inventory_bytes(self):
        return {p: p.read_bytes()
                for p in sorted((self.ansible_dir / "inventory").rglob("*")) if p.is_file()}

    @staticmethod
    def load(path):
        return YAML(typ="safe").load(path.read_text())

    def delete(self, name="swp1.1001"):
        return run_action(DELETE_SUBINTERFACE_BODY, {"device": "leaf1", "name": name}, self.ansible_dir)


class HostLevelPeerTest(SubifGuardTestBase):
    def test_peer_saved_on_the_device_blocks(self):
        cases = {
            "explicit exit group, the form add-external-peer writes":
                ("TENANT", "      peers:\n        10.77.0.1:\n          peer_group: External\n", "External"),
            "group marked fabric_exit, with other peer settings":
                ("OTHER", "      peers:\n        10.77.0.1:\n          peer_group: WAN\n          weight: 50\n",
                 "WAN"),
            "no peer_group: the first peer group of the profile":
                ("TENANT", "      peers:\n        10.77.0.1:\n", "External"),
            "empty peer settings":
                ("TENANT", "      peers:\n        10.77.0.1: {}\n", "External"),
            "peers as a plain list":
                ("TENANT", "      peers:\n        - 10.77.0.1\n", "External"),
            "External group without a body in the profile":
                ("BARE", "      peers:\n        10.77.0.1:\n          peer_group: External\n", "External"),
            "first group is a listen-range group, so the next one is the default":
                ("LISTEN", "      dynamic_neighbor:\n        listen_range:\n          10.9.0.0/24: Servers\n"
                           "      peers:\n        10.77.0.1:\n", "External"),
        }
        for name, (profile, peers, group) in cases.items():
            with self.subTest(case=name):
                self.host(HOST % (profile, peers, "10.77.0.0/31"))
                before = self.inventory_bytes()
                self.assertEqual(self.delete(), refusal("10.77.0.1", profile, group))
                self.assertEqual(self.inventory_bytes(), before)

    def test_peer_inside_the_ipv6_subnet_blocks(self):
        host = HOST % ("TENANT", "      peers:\n        FD00:77::1:\n          peer_group: External\n",
                       "10.77.0.0/31")
        self.host(host + "        ipv6: fd00:77::/127\n")
        before = self.inventory_bytes()
        self.assertEqual(self.delete(), refusal("FD00:77::1", "TENANT", "External"))
        self.assertEqual(self.inventory_bytes(), before)

    def test_device_peer_that_is_not_a_fabric_exit_peer_here_does_not_block(self):
        cases = {
            "member of a peer group that is not a fabric-exit group":
                ("MIXED", "      peers:\n        10.77.0.1:\n          peer_group: Fabric\n"),
            "no peer_group and the first peer group is not a fabric-exit group":
                ("MIXED", "      peers:\n        10.77.0.1:\n"),
            "peer outside the subinterface subnet":
                ("TENANT", "      peers:\n        10.78.0.1:\n          peer_group: External\n"),
            "unnumbered peer name":
                ("TENANT", "      peers:\n        swp7:\n          peer_group: External\n"),
            "peers of another VRF":
                ("TENANT", "  RED:\n    bgp:\n      bgp_profile: TENANT\n      peers:\n"
                           "        10.77.0.1:\n          peer_group: External\n"),
            "peer group the profile does not have":
                ("TENANT", "      peers:\n        10.77.0.1:\n          peer_group: Gone\n"),
        }
        for name, (profile, peers) in cases.items():
            with self.subTest(case=name):
                leaf = self.host(HOST % (profile, peers, "10.77.0.0/31"))
                self.assertEqual(self.delete(), DELETED)
                self.assertEqual(self.load(leaf)["interfaces"]["swp1"], {"description": "wan"})

    def test_peer_in_the_profile_and_on_the_device_is_named_once(self):
        self.host(HOST % ("TENANT", "      peers:\n        10.250.0.1:\n          peer_group: External\n",
                          "10.250.0.0/31"))
        self.assertEqual(self.delete(), refusal("10.250.0.1", "TENANT", "External"))

    def test_profile_peer_and_device_peer_are_both_named(self):
        self.host(HOST % ("TENANT", "      peers:\n        10.250.0.2:\n          peer_group: External\n",
                          "10.250.0.0/29"))
        result = self.delete()
        self.assertFalse(result["success"])
        self.assertEqual([r["peer"] for r in result["references"]], ["10.250.0.1", "10.250.0.2"])
        self.assertIn("carries the Fabric Exit BGP peer 10.250.0.1, 10.250.0.2 (VRF BLUE", result["error"])


class AddThenDeleteTest(SubifGuardTestBase):
    """What Fabric Exit > Add stores is what the guard looks for."""

    def setUp(self):
        super().setUp()
        (self.ansible_dir / "inventory" / "inventory.ini").write_text("[edge]\nleaf1\n")

    def test_peer_added_on_fabric_exit_blocks_and_is_removed_with_its_subinterface(self):
        leaf = self.host("vrfs:\n  default: {}\n  BLUE:\n    l3vni: 4001\n    bgp:\n      bgp_profile: TENANT\n"
                         "interfaces:\n  swp1:\n    description: wan\n")
        added = run_action(ADD_EXTERNAL_PEER_BODY, {
            "device": "leaf1", "vrf": "BLUE", "interface": "swp1.1001", "vlan_id": 1001,
            "local_ip": "10.77.0.0/31", "remote_peer": "10.77.0.1"}, self.ansible_dir)
        self.assertTrue(added["success"], added)
        self.assertIn(1001, self.load(leaf)["interfaces"]["swp1"]["subinterfaces"])

        before = self.inventory_bytes()
        self.assertEqual(self.delete(), refusal("10.77.0.1", "TENANT", "External"))
        self.assertEqual(self.inventory_bytes(), before)

        removed = run_action(DELETE_EXTERNAL_PEER_BODY, {
            "device": "leaf1", "vrf": "BLUE", "remote_peer": "10.77.0.1", "interface": "swp1.1001"},
            self.ansible_dir)
        self.assertTrue(removed["success"], removed)
        self.assertTrue(removed["peer_removed"])
        self.assertTrue(removed["subinterface_removed"])
        data = self.load(leaf)
        self.assertNotIn("subinterfaces", data["interfaces"]["swp1"])
        self.assertFalse((data["vrfs"]["BLUE"]["bgp"].get("peers") or {}))


class HelperSourceTest(unittest.TestCase):
    """NFA_REF_SCAN_DEF is a single-quoted bash string expanded into unquoted
    heredocs: a quote ends it early, and bash rewrites $, backtick and
    backslash sequences."""

    def test_string_is_safe_to_expand(self):
        scan = _bash_single_quoted_var("NFA_REF_SCAN_DEF")
        for name in ("_subif_external_peers", "_unpin_l3vni_vlan", "_vlan_templates_in_group_vars"):
            self.assertIn("def " + name + "(", scan)
        for char in ("$", "`", "\\"):
            self.assertNotIn(char, scan)
        compile(scan, "NFA_REF_SCAN_DEF", "exec")
        # Nothing follows the string but the next statement of the script
        self.assertTrue(SCRIPT_TEXT[SCRIPT_TEXT.index("NFA_REF_SCAN_DEF='") + len("NFA_REF_SCAN_DEF='") + len(scan):]
                        .startswith("'\n"))


if __name__ == "__main__":
    unittest.main()
