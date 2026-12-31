#!/usr/bin/env python3
"""create-bond / update-interface (bond) / delete-bond in fabric-api.sh.

- A new bond name must be usable as an interface name (1-15 characters, letter
  first), must not be reserved for another interface type and must not collide
  with an interface of the device.
- An EVPN MH ID must be a whole number in the NVUE range and unique among the
  bonds of the device.
- Every refusal has a fixed message and leaves the host file byte-identical.
- Bonds that already exist under a name the rule would refuse stay editable
  and deletable.
- The bond edit neither writes nor removes bond_mode, a key the role never reads.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import textwrap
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
    end = SCRIPT_TEXT.index("'", start)
    return SCRIPT_TEXT[start:end]


def _heredoc_body(case_marker, opener="python3 << PYTHON\n"):
    """Extract the python heredoc body of a case branch by its case label."""
    case_start = SCRIPT_TEXT.index("\n" + case_marker + "\n")
    open_pos = SCRIPT_TEXT.index(opener, case_start)
    body_start = open_pos + len(opener)
    body_end = SCRIPT_TEXT.index("\nPYTHON\n", body_start)
    body = SCRIPT_TEXT[body_start:body_end]
    # Expand the shared defs exactly as the unquoted heredoc would
    for var in ("NFA_MODE_FLOOR_DEF", "NFA_ATOMIC_WRITE_DEF", "NFA_VALIDATORS_DEF", "NFA_REF_SCAN_DEF"):
        body = body.replace("$" + var, _bash_single_quoted_var(var))
    if "$NFA" in body:
        raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


CREATE_BOND_BODY = _heredoc_body("    create-bond)")
DELETE_BOND_BODY = _heredoc_body("    delete-bond)")
UPDATE_INTERFACE_BODY = _heredoc_body("    update-interface)")

NAME_ERROR = "Invalid bond name: use 1-15 characters, starting with a letter, then letters, digits, _ or -"
RANGE_ERROR = "EVPN MH ID must be a whole number between 1 and 16777215"

HOST = textwrap.dedent("""\
    evpn_mh:
      sysmac: 44:38:39:ff:0a:00
    interfaces:
      swp20:
        description: to_srv-a
      uplink1:
        description: named port
    bonds:
      bond_srv01:
        bond_members:
          - swp20
        evpn_mh_id: 1
        sw_port_profile: ACCESS_VLAN_100
      bond_srv02:
        bond_members:
          - swp21
        evpn_mh_id: "2"
        mlag_id: 7
""")


def run_action(body, post_data, ansible_dir):
    """Exec a heredoc body with POST_DATA/ANSIBLE_DIR set; return its JSON."""
    saved = {k: os.environ.get(k) for k in ("POST_DATA", "ANSIBLE_DIR")}
    os.environ["POST_DATA"] = json.dumps(post_data)
    os.environ["ANSIBLE_DIR"] = str(ansible_dir)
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
    out = stdout.getvalue().strip()
    return json.loads(out.splitlines()[-1])


class _BondCase(unittest.TestCase):
    fixture = HOST

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        host_vars = self.ansible_dir / "inventory" / "host_vars"
        host_vars.mkdir(parents=True)
        self.host_file = host_vars / "leaf-01.yaml"
        self.host_file.write_text(self.fixture, encoding="utf-8")

    def _reset(self):
        self.host_file.write_text(self.fixture, encoding="utf-8")

    def _bonds(self):
        return pyyaml.safe_load(self.host_file.read_text(encoding="utf-8")).get("bonds")

    def _create(self, name, mh_id=""):
        return run_action(CREATE_BOND_BODY, {
            "device": "leaf-01", "bond_name": name, "profile": "", "evpn_mh_id": mh_id,
            "bond_mode": "lacp", "lacp_bypass": False, "description": "",
        }, self.ansible_dir)

    def _update(self, name, mh_id, interface_type="bond", **extra):
        post = {"device": "leaf-01", "interface_name": name, "interface_type": interface_type, "profile": "",
                "description": "", "bond_members": ["swp21"], "evpn_mh_id": mh_id, "lacp_bypass": False}
        post.update(extra)
        return run_action(UPDATE_INTERFACE_BODY, post, self.ansible_dir)

    def _assert_refused(self, result, error):
        self.assertEqual(result, {"success": False, "error": error})
        self.assertEqual(self.host_file.read_text(encoding="utf-8"), self.fixture)


class BondNameTest(_BondCase):
    def test_create_refuses_names_the_switch_cannot_use(self):
        for name in ("bond_abcdefghijklmnopqrstuvw", "bond_16chars_xxx", "bond/x", "bond.100", "1bond", "-bond",
                     "bond x"):
            with self.subTest(name=name):
                self._assert_refused(self._create(name), NAME_ERROR)

    def test_create_refuses_names_of_other_interface_types(self):
        for name in ("swp20", "swp99", "swp1s0", "eth0", "lo", "mgmt", "vlan100", "vxlan48", "peerlink",
                     "br_default"):
            with self.subTest(name=name):
                self._assert_refused(self._create(name), f"Bond name {name} is reserved for another interface type")

    def test_create_refuses_the_name_of_an_interface_of_the_device(self):
        self._assert_refused(self._create("uplink1"),
                             "Bond name uplink1 is already used by an interface on this device")
        self.host_file.write_text(self.fixture + "vrfs:\n  RED: {l3vni: 104001}\n", encoding="utf-8")
        refused = {"success": False, "error": "Bond name RED is already used by a VRF on this device"}
        self.assertEqual(self._create("RED"), refused)
        # The same VRF from the group of the device
        self.host_file.write_text(self.fixture, encoding="utf-8")
        inventory = self.host_file.parent.parent
        (inventory / "inventory.ini").write_text(f"[leaf]\n{self.host_file.stem}\n")
        (inventory / "group_vars").mkdir(exist_ok=True)
        (inventory / "group_vars/leaf.yaml").write_text("vrfs:\n  RED: {l3vni: 104001}\n")
        self.assertEqual(self._create("RED"), refused)

    def test_create_of_an_existing_bond_keeps_its_message(self):
        self._assert_refused(self._create("bond_srv01"), "Bond bond_srv01 already exists")

    def test_create_accepts_usable_names(self):
        for name in ("a", "bond_15chars_xx", "Bond-A_1", "bond_1_1_1", "bond0"):
            with self.subTest(name=name):
                self._reset()
                self.assertEqual(self._create(name), {"success": True, "message": f"Bond {name} created"})
                self.assertEqual(self._bonds()[name], {"bond_members": []})

    def test_update_paths_that_create_a_bond_apply_the_same_rule(self):
        self._assert_refused(self._update("swp21", ""), "Bond name swp21 is reserved for another interface type")
        self._assert_refused(self._update("swp30", "", interface_type="bond-member", target_bond="bond/zz"),
                             NAME_ERROR)
        result = self._update("swp30", "", interface_type="bond-member", target_bond="bond_srv01")
        self.assertEqual(result, {"success": True, "message": "bond-member swp30 updated"})
        self.assertEqual(self._bonds()["bond_srv01"]["bond_members"], ["swp20", "swp30"])


class BondEvpnMhIdTest(_BondCase):
    def test_create_refuses_ids_outside_the_range(self):
        for mh_id in ("-5", "0", "99999999999", "16777216", "abc", "1.5", "1e3", 0, True):
            with self.subTest(mh_id=mh_id):
                self._assert_refused(self._create("bond_new", mh_id), RANGE_ERROR)

    def test_create_refuses_an_id_another_bond_uses(self):
        self._assert_refused(self._create("bond_new", "1"),
                             "EVPN MH ID 1 is already used by bond bond_srv01 on this device")
        # the other bond stores its id as a string
        self._assert_refused(self._create("bond_new", "2"),
                             "EVPN MH ID 2 is already used by bond bond_srv02 on this device")

    def test_create_stores_the_id_as_int_and_nothing_when_empty(self):
        for mh_id, stored in (("3", 3), (" 8 ", 8), (16777215, 16777215)):
            with self.subTest(mh_id=mh_id):
                self._reset()
                self.assertTrue(self._create("bond_new", mh_id)["success"])
                self.assertEqual(self._bonds()["bond_new"], {"evpn_mh_id": stored, "bond_members": []})
        for mh_id in ("", None):
            with self.subTest(mh_id=mh_id):
                self._reset()
                self.assertTrue(self._create("bond_new", mh_id)["success"])
                self.assertEqual(self._bonds()["bond_new"], {"bond_members": []})

    def test_update_refuses_bad_and_duplicate_ids(self):
        for mh_id in ("-5", "0", "99999999999", "abc", 0):
            with self.subTest(mh_id=mh_id):
                self._assert_refused(self._update("bond_srv02", mh_id), RANGE_ERROR)
        self._assert_refused(self._update("bond_srv02", "1"),
                             "EVPN MH ID 1 is already used by bond bond_srv01 on this device")

    def test_update_keeps_its_own_id_changes_it_and_clears_it(self):
        self.assertEqual(self._update("bond_srv02", "2"), {"success": True, "message": "bond bond_srv02 updated"})
        self.assertEqual(self._bonds()["bond_srv02"], {"bond_members": ["swp21"], "evpn_mh_id": 2, "mlag_id": 7})
        self.assertTrue(self._update("bond_srv02", "9")["success"])
        self.assertEqual(self._bonds()["bond_srv02"]["evpn_mh_id"], 9)
        self.assertTrue(self._update("bond_srv02", "")["success"])
        self.assertEqual(self._bonds()["bond_srv02"], {"bond_members": ["swp21"], "mlag_id": 7})
        self.assertEqual(self._bonds()["bond_srv01"]["evpn_mh_id"], 1)


class LegacyBondNameTest(_BondCase):
    """A bond that exists under a name the create rule refuses is not locked out."""

    # This class is about the bond name. The device has EVPN Multihoming
    # because the edit below also sets an EVPN MH ID, which is refused on a
    # device without it.
    fixture = textwrap.dedent("""\
        evpn_mh:
          sysmac: 44:38:39:ff:0a:00
        bonds:
          bond.legacy_name_long_xx:
            bond_members:
              - swp1
    """)

    def test_existing_bond_can_be_edited(self):
        result = self._update("bond.legacy_name_long_xx", "4", bond_members=["swp1", "swp2"], description="legacy")
        self.assertEqual(result, {"success": True, "message": "bond bond.legacy_name_long_xx updated"})
        self.assertEqual(self._bonds()["bond.legacy_name_long_xx"],
                         {"bond_members": ["swp1", "swp2"], "evpn_mh_id": 4, "description": "legacy"})

    def test_existing_bond_can_be_deleted(self):
        result = run_action(DELETE_BOND_BODY, {"device": "leaf-01", "name": "bond.legacy_name_long_xx"},
                            self.ansible_dir)
        self.assertEqual(result, {"success": True, "message": "Bond bond.legacy_name_long_xx deleted"})
        self.assertIsNone(self._bonds())


class BondModeKeyTest(_BondCase):
    """bonding_ports.j2 reads 'mode' only; the edit leaves bond_mode as it is."""

    fixture = textwrap.dedent("""\
        bonds:
          bond1:
            bond_members:
              - swp1
            bond_mode: static
            mode: static
          bond2:
            bond_members:
              - swp2
    """)

    def test_edit_keeps_a_stored_bond_mode_and_mode(self):
        result = self._update("bond1", "", bond_members=["swp1"], description="x")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._bonds()["bond1"],
                         {"bond_members": ["swp1"], "bond_mode": "static", "mode": "static", "description": "x"})

    def test_posted_bond_mode_is_not_written(self):
        # a cached copy of the page can still post the key
        result = self._update("bond2", "", bond_members=["swp2"], bond_mode="active", lacp_bypass=True)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._bonds()["bond2"], {"bond_members": ["swp2"], "lacp_bypass": True})


if __name__ == "__main__":
    unittest.main()
