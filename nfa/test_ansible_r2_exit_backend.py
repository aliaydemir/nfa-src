#!/usr/bin/env python3
"""Fabric Exit: who a shared edit reaches, what a delete leaves, how BFD is read.

- delete/update-external-peer change a peer stored in a shared profile only
  when the request names every other user the backend finds
  (confirmed_shared). The list a page holds can miss one, so apply_to_shared
  alone confirms nobody.
- Deleting the last peer of a peers key that carries a comment or a blank
  line leaves a file YAML readers can load, and the key stays as an empty
  value. A flow-style peers key keeps its comments. atomic_write_many refuses
  any document that cannot be read back, before the first file is staged, and
  checks that without a second round-trip load.
- A peer group with bfd.profile has BFD on: the list says so, a save leaves
  enable_bfd alone and a request to switch BFD off is refused.
- A save writes enable_bfd only when the request changes it. The stored
  value counts the way Ansible reads it: a plain no/off is false.
- A peer on lo or on a routed port is saved without an interface rewrite.
- The README says where Fabric Exit saves a peer and what the fabric_exit
  mark is used for.

The actions' Python is taken verbatim from html/fabric-api.sh, through the
harness of test_fabric_api_integrity.py and the fixtures of
test_ansible_exit_peer_model.py.
"""

from __future__ import annotations

import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import yaml as pyyaml
from ruamel.yaml import YAML

from nfa import fabric_transactions as tx
from test_ansible_exit_peer_model import BGP_PROFILES, DISCOVERY_HOST, EDGE, PeerModelCase
from test_fabric_api_integrity import (
    LIST_EXTERNAL_PEERS_BODY,
    ROOT,
    SCRIPT_TEXT,
    _bash_single_quoted_var,
    run_action,
)
from test_fabric_api_interface_edit import UPDATE_EXTERNAL_PEER_BODY

# A value that the writing loader reads and the list's PyYAML loader does not
ODD = "odd: !!custom value\n"
VAULTED = "snmp_secret: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  6162636465\n"


class SharedConfirmationNamesTest(PeerModelCase):
    """edge-c uses SHARED_BLEAF too, in a file the list cannot read."""

    def setUp(self):
        super().setUp()
        (self.host_vars / "edge-c.yaml").write_text(textwrap.dedent(EDGE) + ODD)

    def _refused(self, result, verb, named):
        self.assertEqual((result.get("success"), result.get("shared"), result.get("shared_with")),
                         (False, True, ["edge-b/svc", "edge-c/svc"]), result)
        self.assertIn("which is also used by: edge-b/svc, edge-c/svc. " + verb, result["error"])
        not_named = " Not named when this was confirmed: edge-c/svc. Nothing was changed."
        if named:
            self.assertTrue(result["error"].endswith(verb + not_named), result["error"])
        else:
            self.assertTrue(result["error"].endswith(verb + " Nothing was changed."), result["error"])

    def test_list_names_only_the_rows_it_can_read(self):
        listed = run_action(LIST_EXTERNAL_PEERS_BODY, {}, self.ansible_dir)
        self.assertEqual(listed.get("warning"), "Some host_vars files could not be parsed: edge-c.yaml")
        rows = [r for r in listed["peers"] if r["remote_peer"] == "192.0.2.20"]
        self.assertEqual([(r["device"], r["shared_with"]) for r in rows],
                         [("edge-a", ["edge-b/svc"]), ("edge-b", ["edge-a/svc"])])

    def test_delete_is_refused_until_every_user_is_named(self):
        before = self._bytes()
        verb = "Deleting it removes the neighbor from all of them."
        self._refused(self._delete("192.0.2.20", apply_to_shared=True, confirmed_shared=["edge-b/svc"]), verb, True)
        # the flag alone, and names that are not a list, confirm nobody
        self._refused(self._delete("192.0.2.20", apply_to_shared=True), verb, False)
        self._refused(self._delete("192.0.2.20", apply_to_shared=True, confirmed_shared="edge-b/svc, edge-c/svc"),
                      verb, False)
        self.assertEqual(self._bytes(), before)

        # every user is named; the order and a name that is no user do not matter
        result = self._delete("192.0.2.20", confirmed_shared=["edge-c/svc", "edge-b/svc", "gone/svc"])
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["message"], "Deleted external peer 192.0.2.20 from BGP profile SHARED_BLEAF "
                                            "(edge-a/svc, edge-b/svc, edge-c/svc)")
        self.assertNotIn("192.0.2.20", self._profiles()["SHARED_BLEAF"]["peer_groups"]["External"]["peers"])

    def test_update_is_refused_until_every_user_is_named(self):
        before = self._bytes()
        verb = "Saving changes the neighbor on all of them."
        post = {"original_peer": "192.0.2.20", "remote_peer": "192.0.2.20", "apply_to_shared": True}
        self._refused(self._update(confirmed_shared=["edge-b/svc"], **post), verb, True)
        self._refused(self._update(**post), verb, False)
        self.assertEqual(self._bytes(), before)

        result = self._update(confirmed_shared=["edge-b/svc", "edge-c/svc"], **post)
        self.assertTrue(result.get("success"), result)
        peers = self._profiles()["SHARED_BLEAF"]["peer_groups"]["External"]["peers"]
        self.assertEqual(peers["192.0.2.20"]["weight"], 77)

    def test_user_added_after_the_page_loaded_is_not_confirmed(self):
        # no unreadable file at all: the page named edge-b, then edge-d starts using the profile
        (self.host_vars / "edge-c.yaml").unlink()
        named = [r["shared_with"] for r in run_action(LIST_EXTERNAL_PEERS_BODY, {}, self.ansible_dir)["peers"]
                 if (r["device"], r["remote_peer"]) == ("edge-a", "192.0.2.20")][0]
        self.assertEqual(named, ["edge-b/svc"])
        (self.host_vars / "edge-d.yaml").write_text(textwrap.dedent(EDGE))
        before = self._bytes()
        result = self._delete("192.0.2.20", apply_to_shared=True, confirmed_shared=named)
        self.assertEqual((result.get("success"), result.get("shared_with")), (False, ["edge-b/svc", "edge-d/svc"]))
        self.assertIn(" Not named when this was confirmed: edge-d/svc. Nothing was changed.", result["error"])
        self.assertEqual(self._bytes(), before)


# Each layout puts a comment or a blank line on the peers key itself
PEERS = "            peers:\n              192.0.2.20:\n"
LAYOUTS = {
    "comment line above the only peer": (PEERS, "            peers:\n              # fw-01 (VLAN 2001 SVI)\n"
                                                "              192.0.2.20:\n"),
    "comment after the peers key": (PEERS, "            peers:   # WAN edge\n              192.0.2.20:\n"),
    "blank line under the peers key": (PEERS, "            peers:\n\n              192.0.2.20:\n"),
    "list form with a comment line": (PEERS + "                soft_reconfiguration: true\n",
                                      "            peers:\n              # fw-01\n              - 192.0.2.20\n"),
    "flow list below a comment line": (PEERS + "                soft_reconfiguration: true\n",
                                       "            peers:\n              # fw-01\n              [192.0.2.20]\n"),
    "flow list below a blank line": (PEERS + "                soft_reconfiguration: true\n",
                                     "            peers:\n\n              [192.0.2.20]\n"),
}


class EmptiedPeersTest(PeerModelCase):
    def test_last_profile_peer_under_a_comment_leaves_a_loadable_file(self):
        for name, (old, new) in LAYOUTS.items():
            with self.subTest(layout=name):
                self.assertIn(old, BGP_PROFILES)
                self.bgp_file.write_text(textwrap.dedent(BGP_PROFILES.replace(old, new)))
                result = self._delete("192.0.2.20", confirmed_shared=["edge-b/svc"])
                self.assertTrue(result.get("success"), result)
                # PyYAML is what Ansible and the list read with
                groups = pyyaml.safe_load(self.bgp_file.read_text())["bgp_profiles"]["SHARED_BLEAF"]["peer_groups"]
                # the key stays: the role gives discovered neighbors to a group without one
                self.assertIn("peers", groups["External"])
                self.assertFalse(groups["External"]["peers"])
                self.assertEqual(groups["Underlay"]["peers"], {"swp1": {}})

    def test_last_host_peer_kept_for_discovery_under_a_comment_leaves_a_loadable_file(self):
        self._write_host("disc-a", DISCOVERY_HOST, "bgp_profile: AUTO",
                         "bgp_profile: AUTO\n          peers:\n            # fw-01\n            192.0.2.40:\n"
                         "              peer_group: External")
        result = self._delete("192.0.2.40", device="disc-a", vrf="default")
        self.assertTrue(result.get("success"), result)
        loaded = pyyaml.safe_load((self.host_vars / "disc-a.yaml").read_text())
        self.assertEqual(loaded["vrfs"]["default"]["bgp"]["peers"], {})

    def test_flow_style_peers_on_the_key_line_keep_their_comments(self):
        # ruamel writes an emptied flow collection on the key line, comments
        # included. The comment that ends that line also holds the comment
        # lines after it, here the ones that introduce the next profile.
        old = PEERS + "                soft_reconfiguration: true\n"
        tail = "   # fw-01\n      # EVPN only,\n      # no neighbors of its own\n"
        self.assertIn(old, BGP_PROFILES)
        for flow, empty in (("[192.0.2.20]", []), ("{192.0.2.20: {}}", {})):
            with self.subTest(flow=flow):
                new = "            peers: " + flow + tail
                self.bgp_file.write_text(textwrap.dedent(BGP_PROFILES.replace(old, new)))
                result = self._delete("192.0.2.20", confirmed_shared=["edge-b/svc"])
                self.assertTrue(result.get("success"), result)
                text = self.bgp_file.read_text()
                self.assertRegex(text, r"\n {8}peers: (\[\]|\{\}) +# fw-01\n  # EVPN only,\n"
                                       r"  # no neighbors of its own\n  NO_GROUPS:\n")
                groups = pyyaml.safe_load(text)["bgp_profiles"]["SHARED_BLEAF"]["peer_groups"]
                self.assertEqual(groups["External"]["peers"], empty)

    def test_plain_empty_keeps_the_kind_of_the_container(self):
        ns = {}
        exec(_bash_single_quoted_var("NFA_REF_SCAN_DEF"), ns)
        plain = {"peers": [], "other": 1}
        ns["_plain_empty"](plain, "peers")
        self.assertEqual(plain, {"peers": [], "other": 1})
        loaded = YAML().load("g:\n  peers:   # edge\n    192.0.2.1: {}\n  other: 1\n")
        del loaded["g"]["peers"]["192.0.2.1"]
        ns["_plain_empty"](loaded["g"], "peers")
        self.assertEqual(loaded["g"]["peers"], {})
        self.assertNotIn("peers", loaded["g"].ca.items)

    def test_last_sub_interface_of_the_only_port_under_a_comment_leaves_a_loadable_file(self):
        # The port the delete empties stays, as an empty mapping. The delete
        # dropped it, which left interfaces empty under its comment: the
        # writer refused what it could not read back, and the peer could not
        # be deleted (UnloadableDumpTest below holds the writer to that)
        host = textwrap.dedent("""\
            vrfs:
              svc:
                bgp:
                  bgp_profile: SHARED_BLEAF
                  peers:
                    192.0.2.30:
                      peer_group: External
                    192.0.2.31: {}
            interfaces:
              # links to the firewall
              swp25:
                subinterfaces:
                  3101:
                    ip: 192.0.2.29/30
                    vlan: 3101
                    vrf: svc
        """)
        (self.host_vars / "edge-a.yaml").write_text(host)
        result = self._delete("192.0.2.30", interface="swp25.3101")
        self.assertTrue(result.get("success"), result)
        self.assertIs(result["subinterface_removed"], True)
        text = (self.host_vars / "edge-a.yaml").read_text()
        # PyYAML is what Ansible and the list read with
        loaded = pyyaml.safe_load(text)
        self.assertEqual(loaded["interfaces"], {"swp25": {}})
        self.assertEqual(loaded["vrfs"]["svc"]["bgp"]["peers"], {"192.0.2.31": {}})
        self.assertIn("interfaces:\n  # links to the firewall\n  swp25: {}\n", text)
        self.assertEqual(sorted(p.name for p in self.ansible_dir.iterdir()), ["inventory"])


class UnloadableDumpTest(unittest.TestCase):
    def test_dump_that_cannot_be_read_back_is_refused_and_nothing_is_written(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        host, profile = root / "host.yaml", root / "profile.yaml"
        host.write_text("old: host\n")
        text = "g:\n  peers:\n    # fw-01\n    192.0.2.1: {}\n  other: 1\n"
        profile.write_text(text)
        yaml = YAML()
        data = yaml.load(text)
        # ruamel writes the emptied mapping as {} at column 0
        del data["g"]["peers"]["192.0.2.1"]
        with self.assertRaises(ValueError) as caught:
            tx.atomic_write_many(yaml, [({"new": "host"}, host), (data, profile)], root)
        self.assertEqual(str(caught.exception),
                         "Refusing to write profile.yaml: the YAML generated for it cannot be read back "
                         "(could not find expected ':'). Nothing was changed. The usual cause is a comment or "
                         "blank line directly under a key whose last entry this change removes: move or remove "
                         "it in profile.yaml and retry.")
        self.assertEqual(host.read_text(), "old: host\n")
        self.assertEqual(profile.read_text(), text)
        # no staged file and no journal
        self.assertEqual(sorted(p.name for p in root.iterdir()), ["host.yaml", "profile.yaml"])

    def test_read_back_is_not_a_round_trip_load(self):
        # The round-trip load is the slow part of a save, and the scans of
        # the VLAN actions are held to a number of them: the check only parses
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        host = root / "host.yaml"
        host.write_text("hostname: edge-a\n")
        yaml = YAML()
        data = yaml.load(host.read_text())
        data["hostname"] = "edge-b"
        with mock.patch.object(YAML, "load") as load:
            tx.atomic_write_many(yaml, [(data, host)], root)
        load.assert_not_called()
        self.assertEqual(host.read_text(), "hostname: edge-b\n")

    def test_tagged_values_are_written(self):
        # only the syntax is checked: nothing has to construct a !vault scalar
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        host = root / "host.yaml"
        host.write_text("hostname: edge-a\n" + VAULTED)
        yaml = YAML()
        data = yaml.load(host.read_text())
        data["hostname"] = "edge-b"
        tx.atomic_write_many(yaml, [(data, host)], root)
        self.assertEqual(host.read_text(), "hostname: edge-b\n" + VAULTED)


BFD_OFF_REFUSED = ('Peer group External gets BFD from bfd.profile "overlay", which this page cannot switch off. '
                   "Remove the bfd block of the peer group in bgp_profiles.yaml to disable BFD. Nothing was changed.")
EXTERNAL = "          External:\n            peer_type: external\n            peers:\n              192.0.2.20:\n"


class BfdProfileGroupTest(PeerModelCase):
    """SHARED_BLEAF/External gets BFD from bfd.profile, the form the role renders first.

    The group holds the profile-level peer 192.0.2.20 and is the group of the
    host-level peer 192.0.2.30 on edge-a/svc.
    """

    # the page sends the names it showed next to the flag
    PROFILE_PEER = {"original_peer": "192.0.2.20", "remote_peer": "192.0.2.20", "apply_to_shared": True,
                    "confirmed_shared": ["edge-b/svc"]}

    def setUp(self):
        super().setUp()
        self._with_bfd("            bfd:\n              profile: overlay\n")

    def _with_bfd(self, keys):
        self.assertIn(EXTERNAL, BGP_PROFILES)
        self.bgp_file.write_text(textwrap.dedent(BGP_PROFILES.replace(
            EXTERNAL, EXTERNAL.replace("            peers:\n", keys + "            peers:\n"))))

    def _save(self, **over):
        # savePeerEdit() always posts bfd_enabled; a caller of the API may leave it out
        post = {"device": "edge-a", "vrf": "svc", "original_peer": "192.0.2.30", "interface": "",
                "original_interface": "", "local_ip": "", "remote_peer": "192.0.2.30", "weight": 77,
                "policy_name": None, "policy_direction": None, "soft_reconfiguration": False}
        post.update(over)
        return run_action(UPDATE_EXTERNAL_PEER_BODY, post, self.ansible_dir)

    def _external(self):
        return self._profiles()["SHARED_BLEAF"]["peer_groups"]["External"]

    def _listed(self):
        listed = run_action(LIST_EXTERNAL_PEERS_BODY, {}, self.ansible_dir)
        return listed, {(r["device"], r["vrf"], r["remote_peer"]): r for r in listed["peers"]}

    def test_group_is_listed_with_bfd_on(self):
        listed, rows = self._listed()
        self.assertIs(rows[("edge-a", "svc", "192.0.2.30")]["bfd_enabled"], True)   # host-level
        self.assertIs(rows[("edge-b", "svc", "192.0.2.20")]["bfd_enabled"], True)   # profile-level
        self.assertTrue(all(r["bfd_enabled"] is True for r in listed["peers"] if r["bgp_profile"] == "SHARED_BLEAF"))
        self.assertIs(listed["bgp_profiles"]["SHARED_BLEAF"]["bfd_enabled"], True)
        self.assertIs(listed["bgp_profiles"]["AUTO"]["bfd_enabled"], False)

    def test_enable_bfd_false_does_not_hide_the_profile(self):
        self._with_bfd("            bfd:\n              profile: overlay\n            enable_bfd: false\n")
        listed, _ = self._listed()
        self.assertTrue(all(r["bfd_enabled"] is True for r in listed["peers"] if r["bgp_profile"] == "SHARED_BLEAF"))

    def test_null_bfd_profile_is_not_bfd(self):
        # the role skips a profile that is null and falls back to enable_bfd
        self._with_bfd("            bfd:\n              profile:\n")
        listed, _ = self._listed()
        self.assertIs(listed["bgp_profiles"]["SHARED_BLEAF"]["bfd_enabled"], False)
        self.assertTrue(self._save(bfd_enabled=True).get("success"))
        self.assertIs(self._external()["enable_bfd"], True)

    def test_save_with_bfd_on_or_unsent_leaves_the_group_keys_alone(self):
        for over in ({"bfd_enabled": True}, {}):
            with self.subTest(over=over):
                self._with_bfd("            bfd:\n              profile: overlay\n")
                (self.host_vars / "edge-a.yaml").write_text(textwrap.dedent(EDGE))
                before = self.bgp_file.read_bytes()
                result = self._save(**over)
                self.assertTrue(result.get("success"), result)
                self.assertEqual(self.bgp_file.read_bytes(), before)

                result = self._save(**self.PROFILE_PEER, **over)
                self.assertTrue(result.get("success"), result)
                self.assertNotIn("enable_bfd", self._external())
                self.assertEqual(dict(self._external()["bfd"]), {"profile": "overlay"})
                self.assertEqual(dict(self._external()["peers"]["192.0.2.20"]), {"weight": 77})

    def test_bfd_off_is_refused_and_nothing_changes(self):
        before = self._bytes()
        unconfirmed = {"original_peer": "192.0.2.20", "remote_peer": "192.0.2.20"}
        for post in ({}, self.PROFILE_PEER, unconfirmed):
            with self.subTest(post=post):
                result = self._save(bfd_enabled=False, **post)
                self.assertFalse(result.get("success"), result)
                self.assertEqual(result["error"], BFD_OFF_REFUSED)
                # refused before the question about the other users of the profile
                self.assertNotIn("shared", result)
                self.assertEqual(self._bytes(), before)


class ProfileLevelBfdTest(PeerModelCase):
    """SHARED_BLEAF/External has no BFD key; 192.0.2.20 is its profile-level peer."""

    def _save(self, **over):
        # what savePeerEdit() posts for that row as the list shows it
        post = {"original_peer": "192.0.2.20", "remote_peer": "192.0.2.20", "weight": None,
                "soft_reconfiguration": True, "bfd_enabled": False, "apply_to_shared": True,
                "confirmed_shared": ["edge-b/svc"]}
        post.update(over)
        return self._update(**post)

    def _external(self):
        return self._profiles()["SHARED_BLEAF"]["peer_groups"]["External"]

    def _read(self):
        # the group as PyYAML reads it, which is what Ansible and the list do
        return pyyaml.safe_load(self.bgp_file.read_text())["bgp_profiles"]["SHARED_BLEAF"]["peer_groups"]["External"]

    def test_unchanged_bfd_state_adds_no_key(self):
        before = self._profiles()
        result = self._save()
        self.assertTrue(result.get("success"), result)
        self.assertNotIn("enable_bfd", self._external())
        self.assertEqual(self._profiles(), before)

    def test_stored_state_is_what_unchanged_is_compared_with(self):
        text = textwrap.dedent(BGP_PROFILES.replace(
            EXTERNAL, EXTERNAL.replace("            peers:\n", "            enable_bfd: true\n            peers:\n")))
        self.bgp_file.write_text(text)
        self.assertTrue(self._save(bfd_enabled=True).get("success"))
        self.assertEqual(self.bgp_file.read_text().count("enable_bfd"), 1)
        self.assertIs(self._external()["enable_bfd"], True)

    def test_stored_state_is_read_the_way_ansible_reads_it(self):
        # Ansible and the list read a plain no/off as false and yes/on as
        # true (YAML 1.1). The writer loads YAML 1.2, where they are text, and
        # a quoted "no" is text for both. 192.0.2.30 is the host-level peer of
        # the same group on edge-a.
        host_level = {"original_peer": "192.0.2.30", "remote_peer": "192.0.2.30"}
        for spelling, read in (("no", False), ("off", False), ("No", False), ("OFF", False),
                               ("yes", True), ("On", True), ('"no"', "no")):
            state = bool(read)
            for row, post in (("profile-level", {}), ("host-level", host_level)):
                with self.subTest(spelling=spelling, row=row):
                    line = f"enable_bfd: {spelling}\n"
                    keys = "            " + line + "            peers:\n"
                    self.bgp_file.write_text(textwrap.dedent(BGP_PROFILES.replace(
                        EXTERNAL, EXTERNAL.replace("            peers:\n", keys))))
                    (self.host_vars / "edge-a.yaml").write_text(textwrap.dedent(EDGE))
                    before = self._read()
                    self.assertEqual(before["enable_bfd"], read)
                    listed = run_action(LIST_EXTERNAL_PEERS_BODY, {}, self.ansible_dir)
                    self.assertIs(listed["bgp_profiles"]["SHARED_BLEAF"]["bfd_enabled"], state)

                    # the select as the page preselects it: the line stays as it is written
                    self.assertTrue(self._save(bfd_enabled=state, **post).get("success"))
                    self.assertIn(line, self.bgp_file.read_text())
                    self.assertEqual(self._read(), before)

                    self.assertTrue(self._save(bfd_enabled=not state, **post).get("success"))
                    self.assertIs(self._read()["enable_bfd"], not state)

    def test_a_bfd_change_is_still_written(self):
        self.assertTrue(self._save(bfd_enabled=True).get("success"))
        self.assertIs(self._external()["enable_bfd"], True)
        self.assertNotIn("enable_bfd", self._profiles()["SHARED_BLEAF"]["peer_groups"]["Underlay"])
        self.assertTrue(self._save(bfd_enabled=False).get("success"))
        self.assertIs(self._external()["enable_bfd"], False)


class UnmanagedInterfaceTest(PeerModelCase):
    def test_peer_on_lo_or_a_routed_port_is_saved_without_an_interface_rewrite(self):
        # what savePeerEdit() posts for such a row: the interface name, no local IP
        for interface in ("lo", "swp11"):
            with self.subTest(interface=interface):
                before = self._bytes()
                result = self._update(interface=interface, original_interface=interface, weight=60)
                self.assertTrue(result.get("success"), result)
                self.assertEqual(result["message"], f"Updated external peer 192.0.2.30 on edge-a ({interface})")
                host = self._host("edge-a")
                self.assertEqual(host["vrfs"]["svc"]["bgp"]["peers"]["192.0.2.30"]["weight"], 60)
                self.assertEqual(host["interfaces"], {"swp25": {"description": "fw"}})
                self.assertEqual(self._bytes()["bgp_profiles.yaml"], before["bgp_profiles.yaml"])


class ReadmeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        start = readme.index("Key conventions used by NFA:")
        cls.text = " ".join(readme[start:readme.index("\n## ", start)].split())

    def test_the_tag_is_not_described_as_fabric_exit_only(self):
        self.assertNotIn("it only affects NFA's Fabric Exit UI", self.text)
        self.assertIn("**Fabric Config**, which refuses to delete a subinterface", self.text)
        # the peers Add External Peer saves are guarded too, not only those of the profile
        self.assertIn("while a Fabric Exit peer (listed in a marked group of the VRF's `bgp_profile`, or saved in "
                      "`host_vars` as a member of one) lies in that subinterface's subnet", self.text)
        # the refusal delete-subinterface gives
        self.assertIn("Delete the peer on the Fabric Exit page instead", self.text)
        self.assertIn("Delete the peer on the Fabric Exit page instead", SCRIPT_TEXT)

    def test_where_add_external_peer_saves_is_documented(self):
        self.assertIn("`vrfs.<vrf>.bgp.peers.<address>` with `peer_group`", self.text)
        self.assertIn("`bgp_profiles.yaml` is not written", self.text)
        self.assertIn("A profile without a marked peer group is refused", self.text)
        self.assertIn("new_peer = {'peer_group': external_pg_name}", SCRIPT_TEXT)


if __name__ == "__main__":
    unittest.main()
