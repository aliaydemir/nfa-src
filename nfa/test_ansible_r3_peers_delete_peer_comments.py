#!/usr/bin/env python3
"""delete-external-peer leaves the comment block that follows the peers where
it is, whatever is left of the peers.

ruamel stores the comment lines that follow a block on the last entry of that
block: a plain del or remove of that entry deletes them, and lines moved for
a key that goes end up in front of a key that stays.

- a peer stored in the fabric-exit group of the BGP profile: the lines that
  introduce the next peer group stay, also when the peer is the last entry of
  the group
- a peer the VRF holds itself (vrfs.<vrf>.bgp.peers): the comment that
  introduces the next VRF stays in front of that VRF, also when the emptied
  peers key has to stay (10.254.0.0/16 auto-discovery)
- the last peer of an OVERLAY_BORDER_* profile, which takes the emptied
  profile with it: the lines that introduce the next profile stay

Every case compares the whole file: only the lines of the peer change. Made-up
names and documentation address ranges.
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


class DeletePeerTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        host_vars = self.ansible_dir / "inventory" / "host_vars"
        host_vars.mkdir(parents=True)
        group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        group_all.mkdir(parents=True)
        self.profiles = group_all / "bgp_profiles.yaml"
        self.host = host_vars / "border1.yaml"

    def _delete(self, **more):
        post = {"device": "border1", "vrf": "red", "interface": "", "remote_peer": "192.0.2.1"}
        post.update(more)
        result = run_action(DELETE_EXTERNAL_PEER_BODY, post, self.ansible_dir)
        self.assertEqual({k: v for k, v in result.items() if k != "message"}, {
            "success": True, "subinterface_removed": bool(post["interface"]),
            "peer_removed": True, "profile_deleted": False}, result)


# The peer is stored in the profile
PROFILE_HOST = """\
vrfs:
  red:
    l3vni: 4001
    bgp:
      bgp_profile: BORDER
"""
PROFILE_HEAD = """\
bgp_profiles:
  BORDER:
    peer_groups:
      External:
        fabric_exit: true
"""
PROFILE_TAIL = """\

      # NOTE-TRANSIT first line
      # NOTE-TRANSIT second line
      Transit:
        peer_type: external
        peers:
          198.51.100.9: {}

  # NOTE-LEAF
  LEAF:
    ipv4_unicast_af:
      redistribute_connected_routes: true
"""
# name -> (the peers key before, the peers key after 192.0.2.1 is deleted)
PROFILE_PEERS = {
    "only peer, with settings": (
        "        peers:\n          192.0.2.1:\n            weight: 5\n",
        "        peers: {}\n"),
    "last of two": (
        "        peers:\n          192.0.2.9: {}\n          192.0.2.1:\n            weight: 5\n",
        "        peers:\n          192.0.2.9: {}\n"),
    "first of two": (
        "        peers:\n          192.0.2.1:\n            weight: 5\n          192.0.2.9:\n            weight: 7\n",
        "        peers:\n          192.0.2.9:\n            weight: 7\n"),
    "list, only peer": (
        "        peers:\n        - 192.0.2.1\n",
        "        peers: []\n"),
    "list, last of two": (
        "        peers:\n        - 192.0.2.9\n        - 192.0.2.1\n",
        "        peers:\n        - 192.0.2.9\n"),
    # The list as ruamel writes it, under a comment on the key line
    "list, only peer, comment on the key line": (
        "        peers:   # NOTE-KEY\n        - 192.0.2.1\n",
        "        peers: [] # NOTE-KEY\n"),
}


class ProfilePeerCommentTest(DeletePeerTestBase):
    def test_comment_block_of_the_next_peer_group_stays(self):
        for name, (before, after) in PROFILE_PEERS.items():
            with self.subTest(peers=name):
                self.host.write_text(PROFILE_HOST)
                self.profiles.write_text(PROFILE_HEAD + before + PROFILE_TAIL)
                self._delete()
                self.assertEqual(self.profiles.read_text(), PROFILE_HEAD + after + PROFILE_TAIL)
                self.assertEqual(self.host.read_text(), PROFILE_HOST)

    def test_group_that_ends_the_file_keeps_the_closing_comment(self):
        for name, (before, after) in PROFILE_PEERS.items():
            with self.subTest(peers=name):
                self.host.write_text(PROFILE_HOST)
                self.profiles.write_text(PROFILE_HEAD + before + "\n# NOTE-END\n")
                self._delete()
                self.assertEqual(self.profiles.read_text(), PROFILE_HEAD + after + "\n# NOTE-END\n")

    def test_comment_between_the_key_and_the_only_peer_stays_readable(self):
        # ruamel writes {} at column 0 behind such a line: the key takes a
        # plain {} and the line stays behind it
        self.host.write_text(PROFILE_HOST)
        self.profiles.write_text(
            PROFILE_HEAD + "        peers:   # NOTE-KEY\n          # NOTE-FIREWALL\n"
            "          192.0.2.1:\n            weight: 5\n" + PROFILE_TAIL)
        self._delete()
        text = self.profiles.read_text()
        groups = pyyaml.safe_load(text)["bgp_profiles"]["BORDER"]["peer_groups"]
        self.assertEqual(groups["External"], {"fabric_exit": True, "peers": {}})
        self.assertEqual(groups["Transit"], {"peer_type": "external", "peers": {"198.51.100.9": {}}})
        for note in ("# NOTE-KEY", "# NOTE-FIREWALL", "# NOTE-TRANSIT first line", "# NOTE-LEAF"):
            self.assertEqual(text.count(note), 1, note)
        self.assertLess(text.index("# NOTE-FIREWALL"), text.index("# NOTE-TRANSIT first line"))
        self.assertTrue(text.endswith(PROFILE_TAIL))


# The peer is the last one of an OVERLAY_BORDER_* profile that nothing else
# uses: the profile goes with it and the VRF moves to OVERLAY_LEAF
BORDER_HOST = PROFILE_HOST.replace("BORDER", "OVERLAY_BORDER_01")
LEAF_PROFILE = """\
bgp_profiles:
  OVERLAY_LEAF:
    ipv4_unicast_af:
      redistribute_connected_routes: true
"""
BORDER_PROFILE = """\
  OVERLAY_BORDER_01:
    ipv4_unicast_af:
      redistribute_connected_routes: true
    peer_groups:
      External:
        fabric_exit: true
"""
NEXT_PROFILE = """\

  # NOTE-STORAGE first line
  # NOTE-STORAGE second line
  STORAGE:
    ipv4_unicast_af:
      redistribute_connected_routes: true
"""
# name -> the peers key of the fabric-exit group
BORDER_PEERS = {
    "peer with settings": "        peers:\n          192.0.2.1:\n            weight: 5\n",
    "peer without settings": "        peers:\n          192.0.2.1: {}\n",
    "list": "        peers:\n        - 192.0.2.1\n",
}


class DeletedProfileCommentTest(DeletePeerTestBase):
    def test_comment_block_of_the_next_profile_stays(self):
        for name, peers in BORDER_PEERS.items():
            for follows, tail in (("next profile", NEXT_PROFILE), ("end of the file", "\n# NOTE-END\n"),
                                  ("next profile and end", NEXT_PROFILE + "\n# NOTE-END\n")):
                with self.subTest(peers=name, follows=follows):
                    self.host.write_text(BORDER_HOST)
                    self.profiles.write_text(LEAF_PROFILE + BORDER_PROFILE + peers + tail)
                    result = run_action(DELETE_EXTERNAL_PEER_BODY, {
                        "device": "border1", "vrf": "red", "interface": "", "remote_peer": "192.0.2.1"},
                        self.ansible_dir)
                    self.assertEqual({k: v for k, v in result.items() if k != "message"}, {
                        "success": True, "subinterface_removed": False,
                        "peer_removed": True, "profile_deleted": True}, result)
                    # Only the lines of the profile are gone
                    self.assertEqual(self.profiles.read_text(), LEAF_PROFILE + tail)
                    self.assertEqual(self.host.read_text(), PROFILE_HOST.replace("BORDER", "OVERLAY_LEAF"))


# The peer is stored in host_vars. The profile has a peer group without a
# peers key, so the role discovers the neighbors of a VRF that has an
# interface inside 10.254.0.0/16 and no peers key of its own.
HOST_PROFILES = """\
bgp_profiles:
  BORDER:
    peer_groups:
      Fabric:
        peer_type: external
      External:
        peer_type: external
"""
HOST_HEAD = """\
vrfs:
  default:
    lo: 198.51.100.1
  red:
    l3vni: 4001
    bgp:
      bgp_profile: BORDER
"""
HOST_TAIL = """\

  # NOTE-BLUE first line
  # NOTE-BLUE second line
  blue:
    l3vni: 4002

# NOTE-INTERFACES
interfaces:
  swp1:
    ip: %s
    vrf: red
  swp2:
    description: wan
"""
DISCOVERED = HOST_TAIL % "10.254.0.1/31"
NOT_DISCOVERED = HOST_TAIL % "198.51.100.3/31"
# name -> (the peers key before, after with auto-discovery, after without)
HOST_PEERS = {
    "only peer": (
        "      peers:\n        192.0.2.1:\n          peer_group: External\n",
        "      peers: {}\n", ""),
    "last of two": (
        "      peers:\n        192.0.2.9:\n          peer_group: External\n"
        "        192.0.2.1:\n          peer_group: External\n          weight: 5\n",
        "      peers:\n        192.0.2.9:\n          peer_group: External\n",
        "      peers:\n        192.0.2.9:\n          peer_group: External\n"),
    "list, only peer": (
        "      peers:\n      - 192.0.2.1\n",
        "      peers: []\n", ""),
    "list, last of two": (
        "      peers:\n      - 192.0.2.9\n      - 192.0.2.1\n",
        "      peers:\n      - 192.0.2.9\n",
        "      peers:\n      - 192.0.2.9\n"),
    # The list as ruamel writes it, under a comment on the key line
    "list, only peer, comment on the key line": (
        "      peers:   # NOTE-KEY\n      - 192.0.2.1\n",
        "      peers: [] # NOTE-KEY\n", ""),
}


class HostPeerCommentTest(DeletePeerTestBase):
    def setUp(self):
        super().setUp()
        self.profiles.write_text(HOST_PROFILES)

    def test_emptied_key_that_stays_keeps_the_next_vrf_comment_behind_it(self):
        # Dropping the key would switch the auto-discovery back on
        for name, (before, after, _dropped) in HOST_PEERS.items():
            with self.subTest(peers=name):
                self.host.write_text(HOST_HEAD + before + DISCOVERED)
                self._delete()
                self.assertEqual(self.host.read_text(), HOST_HEAD + after + DISCOVERED)

    def test_emptied_key_that_goes_leaves_the_next_vrf_comment(self):
        for name, (before, _kept, after) in HOST_PEERS.items():
            with self.subTest(peers=name):
                self.host.write_text(HOST_HEAD + before + NOT_DISCOVERED)
                self._delete()
                self.assertEqual(self.host.read_text(), HOST_HEAD + after + NOT_DISCOVERED)

    def test_comment_between_the_key_and_the_only_peer_stays_readable(self):
        self.host.write_text(
            HOST_HEAD + "      peers:   # NOTE-KEY\n        # NOTE-FIREWALL\n"
            "        192.0.2.1:\n          peer_group: External\n" + DISCOVERED)
        self._delete()
        text = self.host.read_text()
        vrfs = pyyaml.safe_load(text)["vrfs"]
        self.assertEqual(vrfs["red"], {"l3vni": 4001, "bgp": {"bgp_profile": "BORDER", "peers": {}}})
        self.assertEqual(vrfs["blue"], {"l3vni": 4002})
        for note in ("# NOTE-KEY", "# NOTE-FIREWALL", "# NOTE-BLUE first line", "# NOTE-INTERFACES"):
            self.assertEqual(text.count(note), 1, note)
        self.assertLess(text.index("peers: {}"), text.index("# NOTE-FIREWALL"))
        self.assertLess(text.index("# NOTE-FIREWALL"), text.index("# NOTE-BLUE first line"))
        self.assertTrue(text.endswith(DISCOVERED))

    def test_add_then_delete_gives_the_file_back(self):
        # The VRF lists its neighbors itself (an empty peers key here), which
        # is what add-external-peer asks for before the first explicit peer
        for name, tail in (("auto-discovery", DISCOVERED), ("no auto-discovery", NOT_DISCOVERED)):
            with self.subTest(vrf=name):
                before = HOST_HEAD + "      peers: {}\n" + tail
                self.host.write_text(before)
                added = run_action(ADD_EXTERNAL_PEER_BODY, {
                    "device": "border1", "vrf": "red", "interface": "swp2.100", "vlan_id": "100",
                    "local_ip": "192.0.2.0/31", "remote_peer": "192.0.2.1"}, self.ansible_dir)
                self.assertIs(added["success"], True, added)
                self.assertIn("192.0.2.1", pyyaml.safe_load(self.host.read_text())["vrfs"]["red"]["bgp"]["peers"])
                self._delete(interface="swp2.100")
                after = self.host.read_text()
                if name == "auto-discovery":
                    self.assertEqual(after, before)
                else:
                    # Nothing would be discovered, so the emptied key goes
                    self.assertEqual(after, HOST_HEAD + tail)


if __name__ == "__main__":
    unittest.main()
