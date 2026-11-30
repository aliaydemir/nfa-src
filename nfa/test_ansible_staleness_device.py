#!/usr/bin/env python3
"""Fabric Config writes that depend on the loaded device are refused once its host_vars changed.

delete-dhcp-relay and save-dhcp-relay address a relay by its position in the
list, and update-interface and save-evpn-mh write every value of their form.
Sent from a page that loaded the device before someone else saved, they
would delete or overwrite the wrong entry, or put old values back, and still
report success. get-device returns the sha256 of the host_vars file it
parsed, the page posts it back as expected_revision, and the four actions
answer with a conflict and write nothing when the file is no longer that
one. A request without expected_revision is not checked.

The Python of every action is taken verbatim from html/fabric-api.sh.
"""

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_fabric_api_integrity import (  # noqa: E402
    SCRIPT_PATH, SCRIPT_TEXT, _bash_single_quoted_var)


def _body(marker, opener="python3 << PYTHON\n"):
    """Heredoc body of a function or case branch, shared defs expanded as bash would."""
    start = SCRIPT_TEXT.index(opener, SCRIPT_TEXT.index("\n" + marker + "\n")) + len(opener)
    body = SCRIPT_TEXT[start:SCRIPT_TEXT.index("\nPYTHON\n", start)]
    if opener.endswith("<< PYTHON\n"):
        for var in ("NFA_MODE_FLOOR_DEF", "NFA_ATOMIC_WRITE_DEF", "NFA_VALIDATORS_DEF", "NFA_REF_SCAN_DEF"):
            body = body.replace("$" + var, _bash_single_quoted_var(var))
        if "$NFA" in body:
            raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


GET_DEVICE = _body("get_device() {", opener="python3 << 'PYTHON'\n")
UPDATE_INTERFACE = _body("    update-interface)")
SAVE_RELAY = _body('    "save-dhcp-relay")')
DELETE_RELAY = _body('    "delete-dhcp-relay")')
SAVE_EVPN_MH = _body('    "save-evpn-mh")')

HOST = "leaf1"
HOST_VARS = """\
# keep me
bonds:
  bond_srv01:
    description: to_srv-01
    bond_members:
      - swp20
    evpn_mh_id: 1
    sw_port_profile: ACCESS_100
evpn_mh:
  sysmac: 44:38:39:ff:0a:00
  df_preference: 30000
dhcp_relay:
  - vrf: red
    interfaces: [vlan111]
    servers: [192.0.2.10]
    upstream: [vlan3001_l3]
  - vrf: blue
    interfaces: [vlan112]
    servers: [192.0.2.30]
    upstream: [vlan3002_l3]
"""


def conflict_text(filename):
    return (filename + " was changed on the server after this page loaded it. Nothing was saved. "
            "Reload to see the current values, then repeat your change.")


def run(body, ansible_dir, post=None, hostname=None):
    """Exec a heredoc body with its environment set; return its JSON."""
    env = {"ANSIBLE_DIR": str(ansible_dir), "POST_DATA": None, "DEVICE_HOSTNAME": hostname}
    if post is not None:
        env["POST_DATA"] = json.dumps(post)
    saved = {key: os.environ.get(key) for key in env}
    for key, val in env.items():
        if val is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = val
    stdout = io.StringIO()
    try:
        with contextlib.redirect_stdout(stdout):
            try:
                exec(compile(body, str(SCRIPT_PATH), "exec"), {"__name__": "__main__"})
            except SystemExit:
                pass
    finally:
        for key, val in saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
    return json.loads(stdout.getvalue().strip().splitlines()[-1])


class DeviceRevisionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        inventory = self.ansible_dir / "inventory"
        (inventory / "host_vars").mkdir(parents=True)
        (inventory / "hosts").write_text("[leaf]\n" + HOST + " ansible_host=192.0.2.1\n", encoding="utf-8")
        self.host_file = inventory / "host_vars" / (HOST + ".yaml")
        self.host_file.write_text(HOST_VARS, encoding="utf-8")

    def sha(self):
        return hashlib.sha256(self.host_file.read_bytes()).hexdigest()

    def data(self):
        return YAML(typ="safe").load(self.host_file.read_bytes())

    def page_load(self):
        return run(GET_DEVICE, self.ansible_dir, hostname=HOST)

    def bond_post(self, **changes):
        # What saveInterfaceEdit() posts for the bond as it is stored
        post = {"device": HOST, "interface_name": "bond_srv01", "interface_type": "bond",
                "description": "to_srv-01", "profile": "ACCESS_100", "bond_members": ["swp20"],
                "evpn_mh_id": "1", "lacp_bypass": False}
        post.update(changes)
        return post

    def assert_conflict(self, result):
        self.assertEqual(result, {"success": False, "conflict": True, "current_revision": self.sha(),
                                  "error": conflict_text(self.host_file.name)})

    # ---- get-device

    def test_get_device_returns_the_revision_of_the_bytes_it_parsed(self):
        loaded = self.page_load()
        self.assertIs(loaded["success"], True, loaded)
        self.assertEqual(loaded["revision"], self.sha())
        self.assertEqual(loaded["config"], self.data())

    def test_get_device_without_host_vars_has_an_empty_revision(self):
        self.host_file.unlink()
        loaded = self.page_load()
        self.assertEqual((loaded["success"], loaded["config"], loaded["revision"]), (True, {}, ""))

    def test_get_device_reads_a_file_with_a_byte_order_mark_and_crlf(self):
        # The file is parsed from its bytes; what a text read accepted still loads
        self.host_file.write_bytes(b"\xef\xbb\xbf" + HOST_VARS.replace("\n", "\r\n").encode("utf-8"))
        loaded = self.page_load()
        self.assertEqual(loaded["revision"], self.sha())
        self.assertEqual(loaded["config"]["bonds"]["bond_srv01"]["bond_members"], ["swp20"])
        self.assertEqual([relay["vrf"] for relay in loaded["config"]["dhcp_relay"]], ["red", "blue"])

    def test_a_yaml_error_in_host_vars_names_the_file(self):
        # get-device parses two files; parsed as a bare byte string the error
        # would read 'in "<byte string>", line N' and not say which one
        self.host_file.write_text(HOST_VARS + "\tbroken: [\n", encoding="utf-8")
        loaded = self.page_load()
        self.assertIs(loaded["success"], False, loaded)
        self.assertIn('in "%s", line ' % self.host_file, loaded["error"])
        self.assertNotIn("<byte string>", loaded["error"])

    # ---- writes from a page that loaded the device before another save

    def test_stale_page_cannot_delete_the_relay_that_moved_to_its_index(self):
        rev = self.page_load()["revision"]                       # both pages list [red, blue]
        post = {"device": HOST, "index": 0, "expected_revision": rev}
        self.assertEqual(run(DELETE_RELAY, self.ansible_dir, post),
                         {"success": True, "message": "DHCP relay deleted"})   # the first deletes red
        before = self.host_file.read_bytes()
        self.assert_conflict(run(DELETE_RELAY, self.ansible_dir, post))        # the second still means red
        self.assertEqual(self.host_file.read_bytes(), before)
        self.assertEqual([relay["vrf"] for relay in self.data()["dhcp_relay"]], ["blue"])

    def test_stale_bond_form_cannot_put_the_old_members_back(self):
        rev = self.page_load()["revision"]
        added = run(UPDATE_INTERFACE, self.ansible_dir,
                    self.bond_post(bond_members=["swp20", "swp26"], expected_revision=rev))
        self.assertIs(added["success"], True, added)
        before = self.host_file.read_bytes()
        # The second form still lists swp20 only and changes the description
        stale = run(UPDATE_INTERFACE, self.ansible_dir, self.bond_post(description="rack 7", expected_revision=rev))
        self.assert_conflict(stale)
        self.assertEqual(self.host_file.read_bytes(), before)
        bond = self.data()["bonds"]["bond_srv01"]
        self.assertEqual((bond["bond_members"], bond["description"]), (["swp20", "swp26"], "to_srv-01"))

    def test_stale_relay_save_cannot_overwrite_the_entry_that_moved_to_its_index(self):
        rev = self.page_load()["revision"]
        run(DELETE_RELAY, self.ansible_dir, {"device": HOST, "index": 0, "expected_revision": rev})
        before = self.host_file.read_bytes()
        stale = run(SAVE_RELAY, self.ansible_dir,
                    {"device": HOST, "index": 0, "vrf": "red", "interfaces": ["vlan111"],
                     "servers": ["192.0.2.99"], "upstream": ["vlan3001_l3"], "expected_revision": rev})
        self.assert_conflict(stale)
        self.assertEqual(self.host_file.read_bytes(), before)
        self.assertEqual([relay["vrf"] for relay in self.data()["dhcp_relay"]], ["blue"])

    def test_stale_evpn_mh_form_is_refused(self):
        rev = self.page_load()["revision"]
        run(UPDATE_INTERFACE, self.ansible_dir, self.bond_post(description="changed", expected_revision=rev))
        before = self.host_file.read_bytes()
        stale = run(SAVE_EVPN_MH, self.ansible_dir,
                    {"device": HOST, "expected_revision": rev,
                     "evpn_mh": {"sysmac": "44:38:39:ff:0a:99", "df_preference": 1}})
        self.assert_conflict(stale)
        self.assertEqual(self.host_file.read_bytes(), before)

    def test_a_change_made_outside_the_page_refuses_as_well(self):
        rev = self.page_load()["revision"]
        self.host_file.write_text(HOST_VARS + "# edited by hand\n", encoding="utf-8")
        self.assert_conflict(run(UPDATE_INTERFACE, self.ansible_dir, self.bond_post(expected_revision=rev)))

    def test_every_interface_type_is_checked(self):
        rev = "0" * 64
        before = self.host_file.read_bytes()
        for post in ({"interface_type": "l2", "interface_name": "swp5", "profile": "ACCESS_100"},
                     {"interface_type": "l3", "interface_name": "swp6", "ip": "192.0.2.65/31", "vrf": "default"},
                     {"interface_type": "subif", "interface_name": "swp7.100", "vlan_id": "100",
                      "ip": "192.0.2.67/31", "vrf": "default"},
                     {"interface_type": "bond-member", "interface_name": "swp8", "target_bond": "bond_srv01"},
                     {"interface_type": "breakout", "interface_name": "swp9", "breakout": "4x25G"}):
            with self.subTest(interface_type=post["interface_type"]):
                self.assert_conflict(run(UPDATE_INTERFACE, self.ansible_dir,
                                         dict(post, device=HOST, description="", expected_revision=rev)))
        self.assertEqual(self.host_file.read_bytes(), before)

    # ---- what stays as it is

    def test_the_current_revision_is_accepted_and_a_reload_gives_the_next_one(self):
        rev = self.page_load()["revision"]
        self.assertEqual(run(UPDATE_INTERFACE, self.ansible_dir, self.bond_post(description="one", expected_revision=rev)),
                         {"success": True, "message": "bond bond_srv01 updated"})
        next_rev = self.page_load()["revision"]
        self.assertNotEqual(next_rev, rev)
        again = run(UPDATE_INTERFACE, self.ansible_dir, self.bond_post(description="two", expected_revision=next_rev))
        self.assertIs(again["success"], True, again)
        self.assertEqual(self.data()["bonds"]["bond_srv01"]["description"], "two")
        self.assertTrue(self.host_file.read_text(encoding="utf-8").startswith("# keep me\n"))

    def test_a_matching_revision_writes_what_a_request_without_one_writes(self):
        unchecked = run(UPDATE_INTERFACE, self.ansible_dir, self.bond_post(description="same"))
        written = self.host_file.read_bytes()
        self.host_file.write_text(HOST_VARS, encoding="utf-8")
        checked = run(UPDATE_INTERFACE, self.ansible_dir, self.bond_post(description="same", expected_revision=self.sha()))
        self.assertEqual(checked, unchecked)
        self.assertEqual(self.host_file.read_bytes(), written)
        self.assertNotEqual(written, HOST_VARS.encode("utf-8"))

    def test_requests_without_expected_revision_are_not_checked(self):
        # No reload in between: each write is made on a file the caller never read
        self.assertIs(run(UPDATE_INTERFACE, self.ansible_dir, self.bond_post(description="no revision"))["success"], True)
        self.assertEqual(run(DELETE_RELAY, self.ansible_dir, {"device": HOST, "index": 1}),
                         {"success": True, "message": "DHCP relay deleted"})
        self.assertEqual(run(SAVE_EVPN_MH, self.ansible_dir,
                             {"device": HOST, "evpn_mh": {"sysmac": "44:38:39:ff:0a:01", "df_preference": 20000}}),
                         {"success": True, "message": "EVPN Multihoming saved"})
        self.assertEqual(run(SAVE_RELAY, self.ansible_dir,
                             {"device": HOST, "index": None, "vrf": "green", "interfaces": ["vlan113"],
                              "servers": ["192.0.2.40"], "upstream": ["vlan3003_l3"]}),
                         {"success": True, "message": "DHCP relay saved"})
        self.assertEqual([relay["vrf"] for relay in self.data()["dhcp_relay"]], ["red", "green"])

    def test_expected_revision_that_is_not_a_string_is_refused_without_writing(self):
        before = self.host_file.read_bytes()
        posts = ((UPDATE_INTERFACE, self.bond_post()),
                 (DELETE_RELAY, {"device": HOST, "index": 0}),
                 (SAVE_RELAY, {"device": HOST, "index": 0, "vrf": "red", "interfaces": ["vlan111"],
                               "servers": ["192.0.2.10"], "upstream": ["vlan3001_l3"]}),
                 (SAVE_EVPN_MH, {"device": HOST, "evpn_mh": {"sysmac": "44:38:39:ff:0a:00", "df_preference": 30000}}))
        for number, (body, post) in enumerate(posts):
            for bad in (123, True, ["x"], {"a": 1}):
                with self.subTest(action=number, bad=bad):
                    self.assertEqual(run(body, self.ansible_dir, dict(post, expected_revision=bad)),
                                     {"success": False, "error": "Invalid expected_revision"})
        self.assertEqual(self.host_file.read_bytes(), before)

    def test_existing_refusals_keep_their_text(self):
        rev = self.sha()
        self.assertEqual(run(DELETE_RELAY, self.ansible_dir, {"device": HOST, "index": 5, "expected_revision": rev}),
                         {"success": False, "error": "DHCP relay entry not found"})
        self.assertEqual(run(SAVE_RELAY, self.ansible_dir,
                             {"device": HOST, "index": 5, "vrf": "green", "interfaces": ["vlan113"],
                              "servers": ["192.0.2.40"], "upstream": ["vlan3003_l3"], "expected_revision": rev}),
                         {"success": False, "error": "DHCP relay entry not found (the list may have changed "
                                                      "since the page was loaded); reload and retry"})
        # Input errors are reported before the revision is looked at
        self.assertEqual(run(SAVE_EVPN_MH, self.ansible_dir,
                             {"device": HOST, "evpn_mh": {"sysmac": "not-a-mac"}, "expected_revision": "0" * 64}),
                         {"success": False, "error": "Invalid system MAC (expected xx:xx:xx:xx:xx:xx)"})
        self.assertEqual(run(UPDATE_INTERFACE, self.ansible_dir,
                             self.bond_post(interface_name="bad name", expected_revision="0" * 64)),
                         {"success": False, "error": "Invalid interface name: bad name"})

    def test_a_yml_host_file_is_checked_against_its_own_bytes(self):
        yml = self.host_file.with_suffix(".yml")
        self.host_file.rename(yml)
        self.host_file = yml
        rev = self.page_load()["revision"]
        self.assertEqual(rev, self.sha())
        self.assertIs(run(UPDATE_INTERFACE, self.ansible_dir, self.bond_post(description="yml", expected_revision=rev))["success"],
                      True)
        self.assert_conflict(run(UPDATE_INTERFACE, self.ansible_dir, self.bond_post(description="again", expected_revision=rev)))


if __name__ == "__main__":
    unittest.main()
