#!/usr/bin/env python3
"""EVPN MH ID of a bond and EVPN Multihoming of the device, in fabric-api.sh.

bonding_ports.j2 renders the Ethernet segment of a bond only when evpn_mh is
defined, so:
- create-bond and update-interface (bond) refuse a new or changed EVPN MH ID
  on a device without evpn_mh; an ID a bond already carries can be kept and
  cleared.
- delete-evpn-mh is refused while bonds of the device carry an EVPN MH ID.
- Both rules stand down when a group_vars file defines evpn_mh at its top
  level, because group membership is not resolved here.
Every refusal has a fixed message and leaves the host file byte-identical.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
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
UPDATE_INTERFACE_BODY = _heredoc_body("    update-interface)")
DELETE_EVPN_MH_BODY = _heredoc_body('    "delete-evpn-mh")')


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


def _needs_mh(mh_id, bond):
    return (f"EVPN MH ID {mh_id} needs EVPN Multihoming, which is not configured on leaf-01: bond {bond} would be "
            "generated as a plain bond with no Ethernet segment. Configure EVPN Multihoming on leaf-01 first, or "
            "leave EVPN MH ID empty.")


NO_MH = textwrap.dedent("""\
    h_name: leaf-01
    interfaces:
      swp20:
        description: to_srv-a
    bonds:
      bond_old:
        bond_members:
          - swp20
        evpn_mh_id: 21
""")

WITH_MH = textwrap.dedent("""\
    h_name: leaf-01
    evpn_mh:
      sysmac: 44:38:39:ff:0a:00
      df_preference: 10000
    interfaces:
      swp20:
        description: to_srv-a
    bonds:
      bond_srv01:
        bond_members:
          - swp20
        evpn_mh_id: 1
      bond_srv02:
        bond_members:
          - swp21
        evpn_mh_id: "2"
      bond_plain:
        bond_members:
          - swp22
""")

DELETE_REFUSED = ("Cannot delete EVPN Multihoming on leaf-01: 2 bond(s) still carry an EVPN MH ID (bond_srv01, "
                  "bond_srv02). Without EVPN Multihoming they would be generated as plain bonds with no Ethernet "
                  "segment. Clear EVPN MH ID on these bonds first.")


class _Case(unittest.TestCase):
    fixture = NO_MH

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        host_vars = self.ansible_dir / "inventory" / "host_vars"
        host_vars.mkdir(parents=True)
        self.host_file = host_vars / "leaf-01.yaml"
        self.host_file.write_text(self.fixture, encoding="utf-8")

    def _text(self):
        return self.host_file.read_text(encoding="utf-8")

    def _data(self):
        return pyyaml.safe_load(self._text())

    def _group_vars(self, relative, text):
        path = self.ansible_dir / "inventory" / "group_vars" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _create(self, name, mh_id):
        return run_action(CREATE_BOND_BODY, {
            "device": "leaf-01", "bond_name": name, "profile": "", "evpn_mh_id": mh_id,
            "bond_mode": "lacp", "lacp_bypass": False, "description": "",
        }, self.ansible_dir)

    def _update(self, name, mh_id, members=("swp20",)):
        return run_action(UPDATE_INTERFACE_BODY, {
            "device": "leaf-01", "interface_name": name, "interface_type": "bond", "profile": "",
            "description": "", "bond_members": list(members), "evpn_mh_id": mh_id, "lacp_bypass": False,
        }, self.ansible_dir)

    def _delete_mh(self):
        return run_action(DELETE_EVPN_MH_BODY, {"device": "leaf-01"}, self.ansible_dir)

    def _assert_refused(self, result, error):
        self.assertEqual(result, {"success": False, "error": error})
        self.assertEqual(self._text(), self.fixture)


class EvpnMhIdWithoutEvpnMhTest(_Case):
    def test_create_refuses_an_id_and_accepts_an_empty_one(self):
        self._assert_refused(self._create("bond_new", "13"), _needs_mh(13, "bond_new"))
        self.assertEqual(self._create("bond_new", ""), {"success": True, "message": "Bond bond_new created"})
        self.assertEqual(self._data()["bonds"]["bond_new"], {"bond_members": []})

    def test_update_that_creates_a_bond_refuses_an_id(self):
        self._assert_refused(self._update("bond_new", "13", members=["swp30"]), _needs_mh(13, "bond_new"))

    def test_bond_that_already_carries_an_id_keeps_it(self):
        self.assertEqual(self._update("bond_old", "21"), {"success": True, "message": "bond bond_old updated"})
        self.assertEqual(self._data()["bonds"]["bond_old"], {"bond_members": ["swp20"], "evpn_mh_id": 21})

    def test_changing_the_id_is_refused(self):
        self._assert_refused(self._update("bond_old", "22"), _needs_mh(22, "bond_old"))

    def test_the_id_can_be_cleared(self):
        self.assertEqual(self._update("bond_old", ""), {"success": True, "message": "bond bond_old updated"})
        self.assertEqual(self._data()["bonds"]["bond_old"], {"bond_members": ["swp20"]})

    def test_range_and_duplicate_errors_come_first(self):
        self._assert_refused(self._create("bond_new", "0"), "EVPN MH ID must be a whole number between 1 and 16777215")
        self._assert_refused(self._create("bond_new", "21"), "EVPN MH ID 21 is already used by bond bond_old on this device")

    def test_evpn_mh_in_group_vars_lets_the_id_through(self):
        self._group_vars("pair/mh.yaml", "evpn_mh:\n  sysmac: 44:38:39:ff:0a:00\n")
        self.assertEqual(self._create("bond_new", "13"), {"success": True, "message": "Bond bond_new created"})
        self.assertEqual(self._data()["bonds"]["bond_new"], {"evpn_mh_id": 13, "bond_members": []})
        self.assertEqual(self._update("bond_old", "22"), {"success": True, "message": "bond bond_old updated"})
        self.assertEqual(self._data()["bonds"]["bond_old"]["evpn_mh_id"], 22)

    def test_a_yml_group_file_counts_as_well(self):
        self._group_vars("all.yml", "ntp_server: 192.0.2.123\nevpn_mh:\n  sysmac: 44:38:39:ff:0a:00\n")
        self.assertTrue(self._create("bond_new", "13")["success"])

    def test_group_files_without_a_top_level_evpn_mh_change_nothing(self):
        # a nested mention, a file that is a list, and a file that does not parse
        self._group_vars("all/notes.yaml", "docs:\n  evpn_mh: see the design guide\n")
        self._group_vars("all/list.yaml", "- evpn_mh\n")
        self._group_vars("all/broken.yaml", "evpn_mh: [\n")
        self._assert_refused(self._create("bond_new", "13"), _needs_mh(13, "bond_new"))


class EvpnMhIdWithEvpnMhTest(_Case):
    fixture = WITH_MH

    def test_create_and_update_accept_a_free_id(self):
        self.assertEqual(self._create("bond_new", "7"), {"success": True, "message": "Bond bond_new created"})
        self.assertEqual(self._data()["bonds"]["bond_new"], {"evpn_mh_id": 7, "bond_members": []})
        self.assertEqual(self._update("bond_plain", "9", members=["swp22"]),
                         {"success": True, "message": "bond bond_plain updated"})
        self.assertEqual(self._data()["bonds"]["bond_plain"], {"bond_members": ["swp22"], "evpn_mh_id": 9})

    def test_an_evpn_mh_key_without_a_value_counts_as_defined(self):
        # the role tests "evpn_mh is defined", which holds for an empty key
        self.host_file.write_text("h_name: leaf-01\nevpn_mh:\n", encoding="utf-8")
        self.assertTrue(self._create("bond_new", "7")["success"])


class DeleteEvpnMhTest(_Case):
    fixture = WITH_MH

    def test_delete_is_refused_while_bonds_carry_an_id(self):
        result = self._delete_mh()
        self.assertEqual(result, {"success": False, "error": DELETE_REFUSED, "bonds": ["bond_srv01", "bond_srv02"]})
        self.assertEqual(self._text(), self.fixture)
        self.assertIn("evpn_mh", self._data())

    def test_delete_works_once_the_ids_are_cleared(self):
        self.assertTrue(self._update("bond_srv01", "")["success"])
        self.assertTrue(self._update("bond_srv02", "", members=["swp21"])["success"])
        self.assertEqual(self._delete_mh(), {"success": True, "message": "EVPN Multihoming deleted"})
        data = self._data()
        self.assertNotIn("evpn_mh", data)
        self.assertEqual(sorted(data["bonds"]), ["bond_plain", "bond_srv01", "bond_srv02"])

    def test_delete_without_bonds_or_with_plain_bonds_works(self):
        no_bonds = "h_name: leaf-01\nevpn_mh:\n  sysmac: 44:38:39:ff:0a:00\n"
        plain_bonds = textwrap.dedent("""\
            evpn_mh:
              sysmac: 44:38:39:ff:0a:00
            bonds:
              bond1:
                bond_members: []
              bond2:
              bond3:
                evpn_mh_id:
        """)
        for fixture in (no_bonds, plain_bonds):
            with self.subTest(fixture=fixture):
                self.host_file.write_text(fixture, encoding="utf-8")
                self.assertEqual(self._delete_mh(), {"success": True, "message": "EVPN Multihoming deleted"})
                self.assertNotIn("evpn_mh", self._data())

    def test_delete_on_a_device_without_evpn_mh_keeps_its_message(self):
        self.host_file.write_text(NO_MH, encoding="utf-8")
        self.assertEqual(self._delete_mh(), {"success": False, "error": "EVPN Multihoming not configured"})
        self.assertEqual(self._text(), NO_MH)

    def test_evpn_mh_in_group_vars_lets_the_delete_through(self):
        self._group_vars("pair/mh.yaml", "evpn_mh:\n  sysmac: 44:38:39:ff:0a:01\n")
        self.assertEqual(self._delete_mh(), {"success": True, "message": "EVPN Multihoming deleted"})
        data = self._data()
        self.assertNotIn("evpn_mh", data)
        self.assertEqual(data["bonds"]["bond_srv01"]["evpn_mh_id"], 1)


class SharedDefinitionTest(unittest.TestCase):
    def test_the_helper_sits_in_the_validators_block_with_valid_quoting(self):
        validators = _bash_single_quoted_var("NFA_VALIDATORS_DEF")
        self.assertIn("def _v_evpn_mh_in_group_vars(_ansible_dir, _yaml):", validators)
        # a single quote inside the block would end the bash string early
        self.assertIn("def _v_unknown_devices(_names):", validators)
        compile(validators, "NFA_VALIDATORS_DEF", "exec")
        subprocess.run(["bash", "-n", str(SCRIPT_PATH)], check=True)


if __name__ == "__main__":
    unittest.main()
