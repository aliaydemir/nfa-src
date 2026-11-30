#!/usr/bin/env python3
"""update-interface in fabric-api.sh: saves that are refused instead of written.

- bond-member: a save without a bond is refused (it would only remove the
  port's own profile, address and VRF), and so is a port with ipv6 / ipv6_nd
  (it would lose its vrf while the IPv6 address stays behind).
- bond: the same IPv6 rule for every port in the member list.
- Both IPv6 rules refuse only a save that would change the port: a port that
  already is a member of the bond and has none of the keys a member loses is
  let through, so the bond and its other members stay editable.
- subif with create: an existing sub-interface is refused, not overwritten;
  the edit path, which posts no create flag, still updates it.
- subif: a new sub-interface is refused on a broken-out port and on a bond
  member; one that is already stored there stays editable. Breakout 1x does
  not split the port, so such a port stays a parent.
Every refusal has a fixed message and leaves the host file byte-identical.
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


UPDATE_INTERFACE_BODY = _heredoc_body("    update-interface)")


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


class _HostFileCase(unittest.TestCase):
    fixture = ""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        host_vars = self.ansible_dir / "inventory" / "host_vars"
        host_vars.mkdir(parents=True)
        self.host_file = host_vars / "dev1.yaml"
        self.host_file.write_text(self.fixture, encoding="utf-8")

    def _text(self):
        return self.host_file.read_text(encoding="utf-8")

    def _data(self):
        return pyyaml.safe_load(self._text())

    def _update(self, **fields):
        post = {"device": "dev1"}
        post.update(fields)
        return run_action(UPDATE_INTERFACE_BODY, post, self.ansible_dir)

    def _assert_refused(self, result, error):
        self.assertEqual(result, {"success": False, "error": error})
        self.assertEqual(self._text(), self.fixture)


def _no_bond_error(port):
    return (f"No bond selected for {port}. Nothing was changed. Select a bond, or save the port in L2 or L3 "
            "mode to take it out of a bond.")


def _v6_error(port, keys, as_what):
    return (f"{port} has IPv6 settings ({keys}) that this form does not edit, so it cannot be {as_what}. "
            "Nothing was changed. Remove those keys in Fabric Editor first.")


class BondMemberGuardTest(_HostFileCase):
    fixture = textwrap.dedent("""\
        interfaces:
          swp1:
            description: server-01
            sw_port_profile: ACCESS_VLAN_102
          swp10:
            description: to_host_a
            ipv6: 2001:db8:10:1::1/64
            vrf: TENANT6
            ipv6_nd:
              state: true
          swp11:
            ip: 192.0.2.1/29
            ipv6: 2001:db8:99::1/64
            vrf: EDGE
          swp12:
            description: explicit nulls
            ipv6:
            ipv6_nd:
            vrf: EDGE
          swp20:
            description: to_srv-a
        bonds:
          bond1:
            bond_members:
              - swp20
    """)

    def _member(self, port, target_bond, previous_bond="", description=""):
        return self._update(interface_name=port, interface_type="bond-member", description=description,
                            target_bond=target_bond, previous_bond=previous_bond)

    def _bond(self, name, members):
        return self._update(interface_name=name, interface_type="bond", description="", profile="",
                            bond_members=members, evpn_mh_id="", lacp_bypass=False)

    def test_save_without_a_bond_is_refused_unchanged(self):
        for port, previous in (("swp1", ""), ("swp10", ""), ("swp20", "bond1")):
            with self.subTest(port=port):
                self._assert_refused(self._member(port, "", previous), _no_bond_error(port))
        # a request that leaves the key out is the same request
        self._assert_refused(self._update(interface_name="swp1", interface_type="bond-member", description=""),
                             _no_bond_error("swp1"))

    def test_port_with_ipv6_keys_is_not_saved_as_a_bond_member(self):
        self._assert_refused(self._member("swp10", "bond1"), _v6_error("swp10", "ipv6, ipv6_nd", "saved as a bond member"))
        self._assert_refused(self._member("swp11", "bond1"), _v6_error("swp11", "ipv6", "saved as a bond member"))

    def test_port_with_ipv6_keys_is_not_added_to_the_member_list_of_a_bond(self):
        self._assert_refused(self._bond("bond1", ["swp20", "swp10"]),
                             _v6_error("swp10", "ipv6, ipv6_nd", "made a member of bond bond1"))
        self._assert_refused(self._bond("bond1", ["swp11"]), _v6_error("swp11", "ipv6", "made a member of bond bond1"))
        # the same for a bond this request would create
        self._assert_refused(self._bond("bond2", ["swp11"]), _v6_error("swp11", "ipv6", "made a member of bond bond2"))

    def test_port_without_ipv6_keys_still_joins_a_bond(self):
        result = self._member("swp1", "bond1", description="server-01")
        self.assertEqual(result, {"success": True, "message": "bond-member swp1 updated"})
        data = self._data()
        self.assertEqual(data["interfaces"]["swp1"], {"description": "server-01"})
        self.assertEqual(data["bonds"]["bond1"]["bond_members"], ["swp20", "swp1"])
        # the ports that were refused before are as they were
        self.assertEqual(data["interfaces"]["swp10"]["vrf"], "TENANT6")

    def test_empty_ipv6_keys_do_not_block_the_port(self):
        result = self._member("swp12", "bond1")
        self.assertEqual(result, {"success": True, "message": "bond-member swp12 updated"})
        self.assertEqual(self._data()["interfaces"]["swp12"], {"ipv6": None, "ipv6_nd": None})

    def test_member_list_without_ipv6_ports_is_still_saved(self):
        result = self._bond("bond1", ["swp20", "swp1"])
        self.assertEqual(result, {"success": True, "message": "bond bond1 updated"})
        data = self._data()
        self.assertEqual(data["bonds"]["bond1"]["bond_members"], ["swp20", "swp1"])
        self.assertEqual(data["interfaces"]["swp1"], {"description": "server-01"})
        self.assertEqual(data["interfaces"]["swp10"]["vrf"], "TENANT6")

    def test_member_still_moves_to_another_bond_and_leaves_through_l2(self):
        result = self._member("swp20", "bond2", previous_bond="bond1")
        self.assertEqual(result, {"success": True, "message": "bond-member swp20 updated"})
        self.assertEqual(self._data()["bonds"], {"bond1": {"bond_members": []}, "bond2": {"bond_members": ["swp20"]}})
        result = self._update(interface_name="swp20", interface_type="l2", description="", profile="",
                              previous_bond="bond2")
        self.assertEqual(result, {"success": True, "message": "l2 swp20 updated"})
        self.assertEqual(self._data()["bonds"]["bond2"], {"bond_members": []})


class BondMemberLeftoverIpv6Test(_HostFileCase):
    """A member that already is in the bond blocks a save only when the save would change it."""

    fixture = textwrap.dedent("""\
        interfaces:
          swp10:
            description: to_fw
            ipv6_nd:
              state: true
              mtu: 9000
          swp11:
            description: to_fw_b
            ipv6: 2001:db8:10:1::1/64
            vrf: EDGE
          swp12:
            description: not a member
            ipv6: 2001:db8:10:2::1/64
          swp20:
            description: to_srv-a
        bonds:
          bond1:
            description: old
            bond_members:
              - swp10
              - swp11
          bond2:
            bond_members:
              - swp20
    """)

    def _member(self, port, target_bond, previous_bond, description):
        return self._update(interface_name=port, interface_type="bond-member", description=description,
                            target_bond=target_bond, previous_bond=previous_bond)

    def _bond(self, members, description="old"):
        return self._update(interface_name="bond1", interface_type="bond", description=description, profile="",
                            bond_members=members, evpn_mh_id="", lacp_bypass=False)

    def test_bond_with_such_a_member_can_still_be_edited(self):
        before = self._data()
        result = self._bond(["swp10"], description="renamed")
        self.assertEqual(result, {"success": True, "message": "bond bond1 updated"})
        data = self._data()
        self.assertEqual(data["bonds"]["bond1"], {"description": "renamed", "bond_members": ["swp10"]})
        # neither the member that stays nor the one taken out of the list is rewritten
        self.assertEqual(data["interfaces"], before["interfaces"])

    def test_unchanged_bond_member_save_of_such_a_port_changes_nothing(self):
        result = self._member("swp10", "bond1", "bond1", "to_fw")
        self.assertEqual(result, {"success": True, "message": "bond-member swp10 updated"})
        self.assertEqual(self._data(), pyyaml.safe_load(self.fixture))

    def test_member_the_save_would_strip_is_still_refused(self):
        # swp11 is listed as a member but still has a vrf: the strip would remove
        # it and leave the IPv6 address behind
        self._assert_refused(
            self._bond(["swp10", "swp11"], description="renamed"),
            "swp11 has IPv6 settings (ipv6) that this form does not edit, and saving bond bond1 would remove its "
            "vrf. Nothing was changed. Remove those keys in Fabric Editor first.")
        self._assert_refused(self._member("swp11", "bond1", "bond1", "to_fw_b"),
                             _v6_error("swp11", "ipv6", "saved as a bond member"))

    def test_new_member_and_move_to_another_bond_are_still_refused(self):
        self._assert_refused(self._bond(["swp10", "swp12"]), _v6_error("swp12", "ipv6", "made a member of bond bond1"))
        self._assert_refused(self._member("swp10", "bond2", "bond1", "to_fw"),
                             _v6_error("swp10", "ipv6_nd", "saved as a bond member"))


def _exists_error(name):
    return (f"Subinterface {name} already exists on dev1. Nothing was changed. To change it, open it from the "
            "interface list (Edit).")


class SubinterfaceCreateTest(_HostFileCase):
    """Create Subinterface posts create: true; the Edit dialog does not."""

    fixture = textwrap.dedent("""\
        interfaces:
          swp11:
            description: to_fw-a
            ip: 192.0.2.1/29
            vrf: EDGE
            subinterfaces:
              '100':
                description: fw transit v100
                ip: 192.0.2.9/29
                vrf: EDGE
                vlan: 100
              1002:
                ip: 192.0.2.17/30
                vlan: 1002
                vrf: EDGE
    """)

    def _subs(self):
        return self._data()["interfaces"]["swp11"]["subinterfaces"]

    def test_create_of_an_existing_subinterface_is_refused_unchanged(self):
        result = self._update(interface_name="swp11.100", interface_type="subif", create=True, vlan_id="200",
                              ip="", vrf="", description="")
        self._assert_refused(result, _exists_error("swp11.100"))

    def test_create_of_an_existing_int_keyed_subinterface_is_refused_unchanged(self):
        result = self._update(interface_name="swp11.1002", interface_type="subif", create=True, vlan_id="1002",
                              ip="", vrf="", description="")
        self._assert_refused(result, _exists_error("swp11.1002"))

    def test_create_of_another_id_on_the_same_parent_still_works(self):
        before = self._subs()
        result = self._update(interface_name="swp11.200", interface_type="subif", create=True, vlan_id="200",
                              ip="192.0.2.33/29", vrf="EDGE", description="v200")
        self.assertEqual(result, {"success": True, "message": "subif swp11.200 updated"})
        subs = self._subs()
        self.assertEqual(subs["200"], {"vlan": 200, "ip": "192.0.2.33/29", "vrf": "EDGE", "description": "v200"})
        self.assertEqual(subs["100"], before["100"])
        self.assertEqual(subs[1002], before[1002])

    def test_create_on_a_port_the_inventory_does_not_list_still_works(self):
        result = self._update(interface_name="swp9.300", interface_type="subif", create=True, vlan_id="300",
                              ip="192.0.2.41/31", vrf="", description="")
        self.assertEqual(result, {"success": True, "message": "subif swp9.300 updated"})
        self.assertEqual(self._data()["interfaces"]["swp9"], {"subinterfaces": {"300": {"vlan": 300, "ip": "192.0.2.41/31"}}})

    def test_edit_without_the_create_flag_still_updates_the_existing_entry(self):
        result = self._update(interface_name="swp11.100", interface_type="subif", vlan_id="100",
                              ip="192.0.2.10/29", vrf="EDGE", description="fw transit v100")
        self.assertEqual(result, {"success": True, "message": "subif swp11.100 updated"})
        self.assertEqual(self._subs()["100"],
                         {"description": "fw transit v100", "ip": "192.0.2.10/29", "vrf": "EDGE", "vlan": 100})
        result = self._update(interface_name="swp11.1002", interface_type="subif", create=False, vlan_id="1002",
                              ip="192.0.2.18/30", vrf="EDGE")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._subs()[1002], {"ip": "192.0.2.18/30", "vlan": 1002, "vrf": "EDGE"})
        self.assertNotIn("1002", self._subs())


class SubinterfaceParentTest(_HostFileCase):
    """A new sub-interface needs a parent that exists on the switch as a routed port."""

    fixture = textwrap.dedent("""\
        h_name: dev1
        bonds:
          bond1:
            bond_members:
              - swp5
              - swp6
          bond2:
        interfaces:
          swp1:
            breakout: 2x
            subinterfaces:
              200:
                vlan: 200
          swp1s0:
            description: uplink
          swp3:
            breakout: 1x
            lanes: 4
          swp4:
            breakout: disabled
          swp5:
            description: to_host
          swp6:
            subinterfaces:
              '400':
                vlan: 400
          swp7:
            description: free
    """)

    def _new(self, name, **extra):
        post = {"interface_name": name, "interface_type": "subif", "vlan_id": "300", "ip": "192.0.2.50/31", "vrf": ""}
        post.update(extra)
        return self._update(**post)

    def test_new_subinterface_on_a_broken_out_port_is_refused_unchanged(self):
        error = ("swp1 is broken out (2x): a sub-interface cannot be created on it. Use one of its ports "
                 "(swp1s0, swp1s1, ...) as the parent.")
        self._assert_refused(self._new("swp1.300"), error)
        self._assert_refused(self._new("swp1.300", create=True), error)

    def test_breakout_1x_does_not_split_the_port_so_it_stays_a_parent(self):
        self.assertEqual(self._new("swp3.300", create=True), {"success": True, "message": "subif swp3.300 updated"})
        self.assertEqual(self._data()["interfaces"]["swp3"],
                         {"breakout": "1x", "lanes": 4, "subinterfaces": {"300": {"vlan": 300, "ip": "192.0.2.50/31"}}})

    def test_port_with_another_breakout_value_is_refused_without_naming_ports_it_does_not_have(self):
        self._assert_refused(self._new("swp4.300", create=True),
                             "swp4 is set to breakout disabled: a sub-interface cannot be created on it.")

    def test_new_subinterface_on_a_bond_member_is_refused_unchanged(self):
        error = "swp5 is a member of bond bond1: a sub-interface cannot be created on a bond member."
        self._assert_refused(self._new("swp5.300"), error)
        self._assert_refused(self._new("swp5.300", create=True), error)

    def test_new_subinterface_on_usable_ports_still_works(self):
        for name in ("swp1s0.300", "swp7.300", "swp9.300"):
            with self.subTest(name=name):
                self.host_file.write_text(self.fixture, encoding="utf-8")
                self.assertEqual(self._new(name, create=True), {"success": True, "message": f"subif {name} updated"})
                parent = name.split(".")[0]
                self.assertEqual(self._data()["interfaces"][parent]["subinterfaces"],
                                 {"300": {"vlan": 300, "ip": "192.0.2.50/31"}})

    def test_subinterface_already_stored_on_such_a_parent_stays_editable(self):
        result = self._update(interface_name="swp1.200", interface_type="subif", vlan_id="200", ip="", vrf="",
                              description="kept")
        self.assertEqual(result, {"success": True, "message": "subif swp1.200 updated"})
        self.assertEqual(self._data()["interfaces"]["swp1"]["subinterfaces"], {200: {"vlan": 200, "description": "kept"}})
        result = self._update(interface_name="swp6.400", interface_type="subif", vlan_id="400", ip="192.0.2.60/31",
                              vrf="")
        self.assertEqual(result, {"success": True, "message": "subif swp6.400 updated"})
        self.assertEqual(self._data()["interfaces"]["swp6"]["subinterfaces"], {"400": {"vlan": 400, "ip": "192.0.2.60/31"}})

    def test_unchanged_save_of_a_stored_subinterface_changes_nothing(self):
        result = self._update(interface_name="swp1.200", interface_type="subif", vlan_id="200", ip="", vrf="")
        self.assertEqual(result, {"success": True, "message": "subif swp1.200 updated"})
        self.assertEqual(self._data(), pyyaml.safe_load(self.fixture))


if __name__ == "__main__":
    unittest.main()
