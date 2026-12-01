#!/usr/bin/env python3
"""Interface, bond, sub-interface and EVPN MH saves in fabric-api.sh never
leave a host file that no YAML parser reads.

ruamel writes a block list or mapping that lost its last entry as [] or {} at
column 0 when its key carries a comment (on the key line, on a line between the
key and the first entry, or a blank line there). Such a file does not parse.

- update-interface: the last member that leaves a bond (the bond saved with no
  members, the port saved as L2, L3 or sub-interface, or moved to another
  bond), and a port or sub-interface stanza whose last key is cleared. The
  member list stands indented under its key or at the column of its key,
  which is how every save writes it.
- delete-subinterface: the port whose only key was subinterfaces.
  The save works, the file parses, the emptied key stays as [] or {} and the
  comment lines that stood on it stay in the file.
- update-interface, create-bond, delete-bond, delete-subinterface, save-evpn-mh
  and delete-evpn-mh read the generated file back before it replaces the host
  file: one that does not parse is refused and the host file stays as it is.
- A save that changes nothing writes what a round trip of the file writes.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import yaml as pyyaml
from ruamel.yaml import YAML


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "html" / "fabric-api.sh"
SCRIPT_TEXT = SCRIPT_PATH.read_text(encoding="utf-8")
SHARED = ("NFA_MODE_FLOOR_DEF", "NFA_ATOMIC_WRITE_DEF", "NFA_VALIDATORS_DEF", "NFA_REF_SCAN_DEF")


def _bash_single_quoted_var(name):
    """Extract the value of a NAME='...' bash assignment (no inner quotes)."""
    marker = name + "='"
    start = SCRIPT_TEXT.index(marker) + len(marker)
    end = SCRIPT_TEXT.index("'", start)
    return SCRIPT_TEXT[start:end]


def _heredoc_source(case_marker, opener="python3 << PYTHON\n"):
    """The python heredoc of a case branch as the script holds it."""
    case_start = SCRIPT_TEXT.index("\n" + case_marker + "\n")
    body_start = SCRIPT_TEXT.index(opener, case_start) + len(opener)
    return SCRIPT_TEXT[body_start:SCRIPT_TEXT.index("\nPYTHON\n", body_start)]


def _heredoc_body(case_marker):
    """The heredoc with the shared defs expanded as the unquoted heredoc does."""
    body = _heredoc_source(case_marker)
    for var in SHARED:
        body = body.replace("$" + var, _bash_single_quoted_var(var))
    if "$NFA" in body:
        raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


CASE_MARKERS = {
    "update-interface": "    update-interface)",
    "create-bond": "    create-bond)",
    "delete-bond": "    delete-bond)",
    "delete-subinterface": "    delete-subinterface)",
    "save-evpn-mh": '    "save-evpn-mh")',
    "delete-evpn-mh": '    "delete-evpn-mh")',
}
BODIES = {action: _heredoc_body(marker) for action, marker in CASE_MARKERS.items()}


def run_action(action, post_data, ansible_dir):
    """Exec a heredoc body with POST_DATA/ANSIBLE_DIR set; return its JSON."""
    saved = {k: os.environ.get(k) for k in ("POST_DATA", "ANSIBLE_DIR", "NFA_DIR")}
    os.environ["POST_DATA"] = json.dumps(post_data)
    os.environ["ANSIBLE_DIR"] = str(ansible_dir)
    os.environ["NFA_DIR"] = str(ROOT / "nfa")
    stdout = io.StringIO()
    try:
        with contextlib.redirect_stdout(stdout):
            try:
                exec(compile(BODIES[action], str(SCRIPT_PATH), "exec"), {"__name__": "__main__"})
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


def _round_trip(text):
    """The text as the writers dump it when nothing changes."""
    yaml = YAML()
    yaml.preserve_quotes = True
    stream = io.StringIO()
    yaml.dump(yaml.load(text), stream)
    return stream.getvalue()


# Where a comment stands around "<key>:" and its entries. All but the last
# are on the key: ruamel writes the emptied value at column 0 for each of them.
PLACEMENTS = ("keyline", "above", "above_unindented", "blank", "keyline_above", "after")


def _block(indent, key, entries, placement):
    """Lines of key + entries (already indented) with a comment at placement."""
    pad = " " * indent
    child = " " * (len(entries[0]) - len(entries[0].lstrip()))
    lines = [pad + key + ":" + ("   # note on the key line" if placement.startswith("keyline") else "")]
    if placement in ("above", "keyline_above"):
        lines.append(child + "# note above the first entry")
    if placement == "above_unindented":
        lines.append("# note above the first entry")
    if placement == "blank":
        lines.append("")
    lines += entries
    if placement in ("after", "keyline_after"):
        lines.append(child + "# note after the last entry")
    return lines


def _notes(text):
    return [line.split("#", 1)[1].strip() for line in text.splitlines() if "#" in line]


class _HostFileCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.host_file = self.host_vars / "dev1.yaml"

    def _write(self, lines):
        text = lines if isinstance(lines, str) else "\n".join(lines) + "\n"
        pyyaml.safe_load(text)  # the fixture itself is valid
        self.host_file.write_text(text, encoding="utf-8")
        return text

    def _text(self):
        return self.host_file.read_text(encoding="utf-8")

    def _run(self, action, **fields):
        post = {"device": "dev1"}
        post.update(fields)
        return run_action(action, post, self.ansible_dir)

    def _saved(self, result, fixture, placement=None):
        """The save worked, the file parses and the comments are still there.

        The lines after the last key of a port or sub-interface belong to
        what follows it in the file. Their fate is not part of these tests:
        callers that clear such a stanza name the placement, and for "after"
        only the result is checked.
        """
        self.assertTrue(result.get("success"), result)
        text = self._text()
        try:
            data = pyyaml.safe_load(text)
        except pyyaml.YAMLError as exc:
            self.fail(f"host file no longer parses ({exc}):\n{text}")
        if placement != "after":
            for note in _notes(fixture):
                self.assertIn("# " + note, text)
        self._assert_nothing_left_behind()
        return data

    def _assert_nothing_left_behind(self):
        self.assertEqual(sorted(p.name for p in self.host_vars.iterdir()), ["dev1.yaml"])
        self.assertEqual(sorted(p.name for p in self.ansible_dir.iterdir()), ["inventory"])


class BondMembersEmptiedTest(_HostFileCase):
    """The only member of a bond leaves, in each of the ways a save removes it."""

    # A hand-written file may indent the members under their key. ruamel
    # writes them at the column of the key, so that is the layout of every
    # host file after its first save, and ruamel stores the comments of the
    # key differently for it.
    INDENTED, KEY_COLUMN = "      ", "    "
    # (indentation of the members, placement of the comment)
    SHAPES = tuple((pad, placement) for pad in (INDENTED, KEY_COLUMN) for placement in PLACEMENTS + ("keyline_after",))

    def _fixture(self, placement, member="swp1", pad=INDENTED):
        members = _block(4, "bond_members", [pad + "- " + member], placement)
        return self._write(
            ["interfaces:", "  swp1:", "    description: to_srv-a", "bonds:", "  bond1:"]
            + members
            + ["    description: srv-a", "  bond2:", "    bond_members:", "      - swp2", "vrfs:", "  default: {}"])

    def _assert_emptied(self, result, fixture):
        data = self._saved(result, fixture)
        self.assertEqual(data["bonds"]["bond1"]["bond_members"], [])
        self.assertEqual(data["bonds"]["bond1"]["description"], "srv-a")
        self.assertRegex(self._text(), r"(?m)^    bond_members: \[\]")
        return data

    def _save_bond(self, members):
        return self._run("update-interface", interface_name="bond1", interface_type="bond", description="srv-a",
                         profile="", bond_members=members, evpn_mh_id="", lacp_bypass=False)

    def test_bond_saved_with_no_members(self):
        for pad, placement in self.SHAPES:
            with self.subTest(members=pad + "- swp1", placement=placement):
                fixture = self._fixture(placement, pad=pad)
                self._assert_emptied(self._save_bond([]), fixture)

    def test_member_saved_as_l2_port(self):
        for pad, placement in self.SHAPES:
            with self.subTest(members=pad + "- swp1", placement=placement):
                fixture = self._fixture(placement, pad=pad)
                data = self._assert_emptied(self._run("update-interface", interface_name="swp1", interface_type="l2",
                                                      profile="TRUNK", description="to_srv-a", previous_bond="bond1"),
                                            fixture)
                self.assertEqual(data["interfaces"]["swp1"], {"description": "to_srv-a", "sw_port_profile": "TRUNK"})

    def test_member_saved_as_l3_port(self):
        for pad, placement in self.SHAPES:
            with self.subTest(members=pad + "- swp1", placement=placement):
                fixture = self._fixture(placement, pad=pad)
                data = self._assert_emptied(self._run("update-interface", interface_name="swp1", interface_type="l3",
                                                      ip="192.0.2.1/31", vrf="", description="to_srv-a",
                                                      previous_bond="bond1"), fixture)
                self.assertEqual(data["interfaces"]["swp1"]["ip"], "192.0.2.1/31")

    def test_member_saved_as_subinterface(self):
        for pad, placement in self.SHAPES:
            with self.subTest(members=pad + "- swp1.100", placement=placement):
                fixture = self._fixture(placement, member="swp1.100", pad=pad)
                data = self._assert_emptied(self._run("update-interface", interface_name="swp1.100",
                                                      interface_type="subif", vlan_id="100", ip="192.0.2.1/31",
                                                      vrf="", previous_bond="bond1"), fixture)
                self.assertEqual(data["interfaces"]["swp1"]["subinterfaces"],
                                 {"100": {"vlan": 100, "ip": "192.0.2.1/31"}})

    def test_member_moved_to_another_bond(self):
        for pad, placement in self.SHAPES:
            with self.subTest(members=pad + "- swp1", placement=placement):
                fixture = self._fixture(placement, pad=pad)
                data = self._assert_emptied(self._run("update-interface", interface_name="swp1",
                                                      interface_type="bond-member", target_bond="bond2",
                                                      previous_bond="bond1", description="to_srv-a"), fixture)
                self.assertEqual(data["bonds"]["bond2"]["bond_members"], ["swp2", "swp1"])

    def test_commented_list_at_the_column_of_its_key_is_written_next_to_its_key(self):
        self._write(["bonds:", "  bond1:", "    bond_members:   # uplinks", "    - swp1", "    sw_port_profile: TRUNK",
                     "  bond2:", "    bond_members:", "    - swp2"])
        result = self._run("update-interface", interface_name="swp1", interface_type="l2", profile="TRUNK",
                           description="", previous_bond="bond1")
        self.assertEqual(result, {"success": True, "message": "l2 swp1 updated"})
        self.assertEqual(self._text(), "bonds:\n  bond1:\n    bond_members: [] # uplinks\n    sw_port_profile: TRUNK\n"
                                       "  bond2:\n    bond_members:\n    - swp2\n"
                                       "interfaces:\n  swp1:\n    sw_port_profile: TRUNK\n")

    def test_emptied_list_near_the_end_of_the_file_keeps_the_last_line_break(self):
        # Nothing follows the bond: ruamel has no later line to run into, the
        # save answers success, and the line break it drops is the last one
        members = ["    bond_members:   # uplinks", "    - swp1"]
        for name, bond, expected in (
                ("one key follows", members + ["    description: srv-a"],
                 "    bond_members: [] # uplinks\n    description: srv-a\n"),
                ("the list is the last key", ["    description: srv-a"] + members,
                 "    description: srv-a\n    bond_members: [] # uplinks\n")):
            with self.subTest(name):
                self._write(["bonds:", "  bond1:"] + bond)
                self.assertEqual(self._save_bond([]), {"success": True, "message": "bond bond1 updated"})
                self.assertEqual(self._text(), "bonds:\n  bond1:\n" + expected)

    def test_member_leaves_after_another_save_rewrote_the_list(self):
        fixture = self._fixture("keyline")
        self._saved(self._run("update-interface", interface_name="swp9", interface_type="l2", profile="",
                              description="spare", previous_bond=""), fixture)
        # The save of another port moved the members to the column of their key
        self.assertIn("    bond_members:   # note on the key line\n    - swp1\n", self._text())
        self._assert_emptied(self._run("update-interface", interface_name="swp1", interface_type="l2",
                                       profile="TRUNK", description="to_srv-a", previous_bond="bond1"), fixture)

    def test_list_is_emptied_filled_and_emptied_again(self):
        for pad, placement in self.SHAPES:
            with self.subTest(members=pad + "- swp1", placement=placement):
                fixture = self._fixture(placement, pad=pad)
                for members in ([], ["swp1"], [], ["swp1", "swp3"], []):
                    data = self._saved(self._save_bond(members), fixture)
                    self.assertEqual(data["bonds"]["bond1"]["bond_members"], members)
                    self.assertEqual(data["bonds"]["bond2"]["bond_members"], ["swp2"])

    def test_emptied_list_without_a_comment_stays_next_to_its_key(self):
        self._write(["bonds:", "  bond1:", "    bond_members:", "    - swp1", "    description: srv-a"])
        result = self._run("update-interface", interface_name="swp1", interface_type="l2", profile="",
                           description="", previous_bond="bond1")
        self.assertEqual(result, {"success": True, "message": "l2 swp1 updated"})
        self.assertEqual(self._text(), "bonds:\n  bond1:\n    bond_members: []\n    description: srv-a\n"
                                       "interfaces:\n  swp1: {}\n")

    def test_later_save_fills_the_emptied_list_again(self):
        fixture = self._fixture("keyline_above")
        self._save_bond([])
        data = self._saved(self._save_bond(["swp1", "swp3"]), fixture)
        self.assertEqual(data["bonds"]["bond1"]["bond_members"], ["swp1", "swp3"])


class MemberLeavesOthersStayTest(_HostFileCase):
    """A member leaves a bond that keeps others: their comments stay with them."""

    fixture = textwrap.dedent("""\
        bonds:
          bond1:
            bond_members:   # uplinks
            - swp1   # first uplink
            - swp2   # second uplink
            # more uplinks follow in the next rack
            description: srv-a
    """)

    def _leave(self, port):
        self._write(self.fixture)
        return self._run("update-interface", interface_name=port, interface_type="l2", profile="", description="",
                         previous_bond="bond1")

    def test_first_member_leaves(self):
        result = self._leave("swp1")
        self.assertEqual(result, {"success": True, "message": "l2 swp1 updated"})
        self.assertEqual(self._text(), textwrap.dedent("""\
            bonds:
              bond1:
                bond_members:   # uplinks
                - swp2   # second uplink
                # more uplinks follow in the next rack
                description: srv-a
            interfaces:
              swp1: {}
        """))

    def test_last_member_leaves_and_the_lines_after_the_list_stay(self):
        result = self._leave("swp2")
        self.assertEqual(result, {"success": True, "message": "l2 swp2 updated"})
        self.assertEqual(self._text(), textwrap.dedent("""\
            bonds:
              bond1:
                bond_members:   # uplinks
                - swp1   # first uplink
                # more uplinks follow in the next rack
                description: srv-a
            interfaces:
              swp2: {}
        """))

    def test_port_that_is_no_member_changes_nothing_in_the_bond(self):
        result = self._leave("swp9")
        self.assertEqual(result, {"success": True, "message": "l2 swp9 updated"})
        self.assertEqual(self._text(), self.fixture + "interfaces:\n  swp9: {}\n")

    def test_member_list_that_is_no_list_is_not_rewritten(self):
        fixture = self._write("bonds:\n  bond1:\n    bond_members: swp1   # one port\n")
        result = self._run("update-interface", interface_name="swp1", interface_type="l2", profile="",
                           description="", previous_bond="bond1")
        self.assertFalse(result["success"], result)
        self.assertEqual(self._text(), fixture)


class PortStanzaEmptiedTest(_HostFileCase):
    """The last key of a port is cleared: the port stays as an empty mapping."""

    def _fixture(self, placement, key, value):
        port = _block(2, "swp1", [f"    {key}: {value}"], placement)
        return self._write(["interfaces:", "  swp0:", "    description: first"] + port
                           + ["  swp2:", "    description: last", "bonds:", "  bond1:", "    bond_members: []"])

    def _assert_emptied(self, result, fixture, placement):
        data = self._saved(result, fixture, placement)
        self.assertEqual(data["interfaces"], {"swp0": {"description": "first"}, "swp1": {},
                                              "swp2": {"description": "last"}})
        self.assertRegex(self._text(), r"(?m)^  swp1: \{\}")
        return data

    def _clear(self, key, value, **post):
        """Save swp1, whose only key is key, with a request that removes it."""
        for placement in PLACEMENTS:
            with self.subTest(placement=placement):
                fixture = self._fixture(placement, key, value)
                data = self._assert_emptied(self._run("update-interface", interface_name="swp1", **post), fixture,
                                            placement)
                if post["interface_type"] == "bond-member":
                    self.assertEqual(data["bonds"]["bond1"]["bond_members"], ["swp1"])

    def test_l2_port_with_the_profile_cleared(self):
        self._clear("sw_port_profile", "TRUNK", interface_type="l2", profile="", description="", previous_bond="")

    def test_l2_save_of_a_port_whose_only_key_is_its_address(self):
        self._clear("ip", "192.0.2.1/31", interface_type="l2", profile="", description="", previous_bond="")

    def test_l3_port_with_the_address_cleared(self):
        self._clear("ip", "192.0.2.1/31", interface_type="l3", ip="", vrf="", description="", previous_bond="")

    def test_l3_save_of_a_port_whose_only_key_is_its_profile(self):
        self._clear("sw_port_profile", "TRUNK", interface_type="l3", ip="", vrf="", description="", previous_bond="")

    def test_breakout_cleared(self):
        self._clear("breakout", "4x25G", interface_type="breakout", breakout="", description="")

    def test_description_cleared(self):
        self._clear("description", "spare", interface_type="l2", profile="", description="", previous_bond="")

    def test_port_saved_as_a_bond_member_loses_its_profile(self):
        self._clear("sw_port_profile", "TRUNK", interface_type="bond-member", target_bond="bond1",
                    previous_bond="", description="")

    def test_bond_save_strips_the_address_of_a_new_member(self):
        for placement in PLACEMENTS:
            with self.subTest(placement=placement):
                fixture = self._fixture(placement, "ip", "192.0.2.1/31")
                data = self._assert_emptied(self._run("update-interface", interface_name="bond1",
                                                      interface_type="bond", description="", profile="",
                                                      bond_members=["swp1"], evpn_mh_id="", lacp_bypass=False),
                                            fixture, placement)
                self.assertEqual(data["bonds"]["bond1"]["bond_members"], ["swp1"])

    def test_emptied_port_without_a_comment_stays_next_to_its_name(self):
        self._write(["interfaces:", "  swp1:", "    sw_port_profile: TRUNK", "  swp2:", "    description: last"])
        result = self._run("update-interface", interface_name="swp1", interface_type="l2", profile="",
                           description="", previous_bond="")
        self.assertEqual(result, {"success": True, "message": "l2 swp1 updated"})
        self.assertEqual(self._text(), "interfaces:\n  swp1: {}\n  swp2:\n    description: last\n")

    def test_later_save_fills_the_emptied_port_again(self):
        fixture = self._fixture("keyline_above", "sw_port_profile", "TRUNK")
        self._run("update-interface", interface_name="swp1", interface_type="l2", profile="", description="",
                  previous_bond="")
        data = self._saved(self._run("update-interface", interface_name="swp1", interface_type="l3",
                                     ip="192.0.2.9/31", vrf="", description="uplink", previous_bond=""), fixture)
        self.assertEqual(data["interfaces"]["swp1"], {"ip": "192.0.2.9/31", "description": "uplink"})


class SubinterfaceStanzaEmptiedTest(_HostFileCase):
    """Address and VRF of a sub-interface are cleared: it stays as an empty mapping."""

    def _fixture(self, placement):
        sub = _block(6, "100", ["        ip: 192.0.2.1/31", "        vrf: red"], placement)
        return self._write(["interfaces:", "  swp4:", "    subinterfaces:"] + sub
                           + ["      200:", "        ip: 192.0.2.3/31", "  swp5:", "    description: last"])

    def test_address_and_vrf_cleared(self):
        for placement in PLACEMENTS:
            with self.subTest(placement=placement):
                fixture = self._fixture(placement)
                data = self._saved(self._run("update-interface", interface_name="swp4.100", interface_type="subif",
                                             vlan_id="", ip="", vrf="", description="", previous_bond=""), fixture,
                                   placement)
                self.assertEqual(data["interfaces"]["swp4"]["subinterfaces"], {100: {}, 200: {"ip": "192.0.2.3/31"}})
                self.assertRegex(self._text(), r"(?m)^      100: \{\}")

    def test_emptied_subinterface_without_a_comment_stays_next_to_its_id(self):
        self._write(["interfaces:", "  swp4:", "    subinterfaces:", "      100:", "        ip: 192.0.2.1/31"])
        result = self._run("update-interface", interface_name="swp4.100", interface_type="subif", vlan_id="",
                           ip="", vrf="", previous_bond="")
        self.assertEqual(result, {"success": True, "message": "subif swp4.100 updated"})
        self.assertEqual(self._text(), "interfaces:\n  swp4:\n    subinterfaces:\n      100: {}\n")


class DeleteSubinterfaceTest(_HostFileCase):
    """The last sub-interface of a port that has no other key is deleted."""

    def _fixture(self, placement):
        port = _block(2, "swp4", ["    subinterfaces:", "      100:", "        ip: 192.0.2.1/31"], placement)
        return self._write(["interfaces:"] + port + ["  swp5:", "    description: last"])

    def test_port_stays_as_an_empty_mapping(self):
        for placement in PLACEMENTS:
            with self.subTest(placement=placement):
                fixture = self._fixture(placement)
                data = self._saved(self._run("delete-subinterface", name="swp4.100"), fixture, placement)
                self.assertEqual(data["interfaces"], {"swp4": {}, "swp5": {"description": "last"}})
                self.assertRegex(self._text(), r"(?m)^  swp4: \{\}")

    def test_port_without_a_comment_stays_next_to_its_name(self):
        self._write(["interfaces:", "  swp4:", "    subinterfaces:", "      100:", "        ip: 192.0.2.1/31",
                     "  swp5:", "    description: last"])
        result = self._run("delete-subinterface", name="swp4.100")
        self.assertEqual(result, {"success": True, "message": "Subinterface swp4.100 deleted"})
        self.assertEqual(self._text(), "interfaces:\n  swp4: {}\n  swp5:\n    description: last\n")

    def test_subinterface_id_written_as_text(self):
        fixture = self._write(["interfaces:", "  swp4:   # routed uplink", "    # carries the transit links",
                               "    subinterfaces:", '      "100":', "        ip: 192.0.2.1/31"])
        data = self._saved(self._run("delete-subinterface", name="swp4.100"), fixture)
        self.assertEqual(data["interfaces"], {"swp4": {}})

    def test_port_that_keeps_other_keys_keeps_its_comments(self):
        fixture = self._write(["interfaces:", "  swp4:   # routed uplink", "    # carries the transit links",
                               "    description: uplink", "    subinterfaces:", "      100:",
                               "        ip: 192.0.2.1/31"])
        data = self._saved(self._run("delete-subinterface", name="swp4.100"), fixture)
        self.assertEqual(data["interfaces"], {"swp4": {"description": "uplink"}})


_REAL_DUMP = YAML.dump


def _unreadable_dump(self, data, stream=None, **kwargs):
    # What ruamel generates for an emptied block mapping whose key carries a
    # comment, behind the document itself: the output still follows the
    # document, as that of the real dump does (a document that comes out as
    # it went in is written back as the text it was read from)
    _REAL_DUMP(self, data, stream, **kwargs)
    stream.write("interfaces:\n  swp1:   # uplink\n{}\n")


class ReadBackTest(_HostFileCase):
    """A generated file that does not parse is refused; the host file stays."""

    fixture = textwrap.dedent("""\
        interfaces:
          swp1:
            description: uplink
          swp4:
            subinterfaces:
              100:
                ip: 192.0.2.1/31
        bonds:
          bond1:
            bond_members:
            - swp2
        evpn_mh:
          sysmac: 44:38:39:ff:00:01
          df_preference: 50000
    """)
    requests = (
        ("update-interface", dict(interface_name="swp1", interface_type="l2", profile="", description="x",
                                  previous_bond="")),
        ("create-bond", dict(bond_name="bond2")),
        ("delete-bond", dict(name="bond1")),
        ("delete-subinterface", dict(name="swp4.100")),
        ("save-evpn-mh", dict(evpn_mh=dict(sysmac="44:38:39:ff:00:02", df_preference=100))),
        ("delete-evpn-mh", dict()),
    )

    def test_unreadable_result_is_refused_and_nothing_is_written(self):
        for action, post in self.requests:
            with self.subTest(action=action):
                self._write(self.fixture)
                with mock.patch.object(YAML, "dump", _unreadable_dump):
                    result = self._run(action, **post)
                self.assertFalse(result["success"], result)
                self.assertTrue(result["error"].startswith(
                    "Refusing to write dev1.yaml: the YAML generated for it cannot be read back"), result)
                self.assertIn("Nothing was changed.", result["error"])
                self.assertEqual(self._text(), self.fixture)
                self._assert_nothing_left_behind()

    def test_the_same_requests_are_written_when_the_result_parses(self):
        for action, post in self.requests:
            with self.subTest(action=action):
                self._write(self.fixture)
                result = self._run(action, **post)
                self.assertTrue(result.get("success"), result)
                self.assertNotEqual(self._text(), self.fixture)
                pyyaml.safe_load(self._text())
                self._assert_nothing_left_behind()

    def test_every_writer_expands_the_blocks_it_calls(self):
        # The heredocs are unquoted: a block that is not expanded is a
        # NameError at the first save that needs it
        needs = (("_atomic_write_many(", "NFA_ATOMIC_WRITE_DEF"), ("_yaml_keep(", "NFA_REF_SCAN_DEF"),
                 ("_yaml_keep(", "NFA_VALIDATORS_DEF"))
        for action, marker in CASE_MARKERS.items():
            source = _heredoc_source(marker)
            with self.subTest(action=action):
                self.assertIn("_atomic_write_many(yaml, [(host_data, host_file)])", source)
                # no write that goes around the read-back
                self.assertNotIn("mkstemp", source)
                self.assertNotIn("shutil.move", source)
                for call, block in needs:
                    if call in source:
                        self.assertIn("\n$" + block + "\n", "\n" + source)


class UnchangedSaveTest(_HostFileCase):
    """A dialog saved as it was opened writes what a round trip writes."""

    fixture = textwrap.dedent("""\
        # device notes
        interfaces:
          swp1:   # server port
            # trunk to the rack switch
            sw_port_profile: TRUNK
          swp2:
            ip: 192.0.2.1/31   # p2p
            # the far end is .0
          swp3:
            # split for the storage nodes
            breakout: 4x25G
          swp4:   # transit
            subinterfaces:
              # one per tenant
              100:   # tenant red
                vlan: 100
                ip: 192.0.2.5/31
                vrf: red
          swp5:   # member
            description: to_srv-a
          swp6: {}   # member without a key of its own
          # spare ports below
          swp7: {}
        bonds:
          # server bonds
          bond1:   # srv-a
            bond_members:   # one port per leaf
              # the ports to srv-a
            - swp5
            - swp6
            description: srv-a
          bond2:
            bond_members: []   # no port yet
        evpn_mh:   # ethernet segments
          # shared with the peer leaf
          sysmac: 44:38:39:ff:00:01
          df_preference: 50000
        vrfs:
          red: {}
    """)
    requests = (
        ("update-interface", dict(interface_name="swp1", interface_type="l2", profile="TRUNK", description="",
                                  previous_bond="")),
        ("update-interface", dict(interface_name="swp2", interface_type="l3", ip="192.0.2.1/31", vrf="",
                                  description="", previous_bond="")),
        ("update-interface", dict(interface_name="swp3", interface_type="breakout", breakout="4x25G",
                                  description="")),
        ("update-interface", dict(interface_name="swp4", interface_type="l3", ip="", vrf="", description="",
                                  previous_bond="")),
        ("update-interface", dict(interface_name="swp4.100", interface_type="subif", vlan_id=100,
                                  ip="192.0.2.5/31", vrf="red", description="", previous_bond="")),
        ("update-interface", dict(interface_name="swp5", interface_type="bond-member", target_bond="bond1",
                                  previous_bond="bond1", description="to_srv-a")),
        ("update-interface", dict(interface_name="swp6", interface_type="bond-member", target_bond="bond1",
                                  previous_bond="bond1", description="")),
        ("update-interface", dict(interface_name="swp7", interface_type="l2", profile="", description="",
                                  previous_bond="")),
        ("update-interface", dict(interface_name="bond1", interface_type="bond", profile="", description="srv-a",
                                  bond_members=["swp5", "swp6"], evpn_mh_id="", lacp_bypass=False)),
        ("update-interface", dict(interface_name="bond2", interface_type="bond", profile="", description="",
                                  bond_members=[], evpn_mh_id="", lacp_bypass=False)),
        ("save-evpn-mh", dict(evpn_mh=dict(sysmac="44:38:39:ff:00:01", df_preference=50000))),
    )

    def test_unchanged_saves_write_the_round_trip_of_the_file(self):
        expected = _round_trip(self.fixture)
        for action, post in self.requests:
            with self.subTest(action=action, name=post.get("interface_name", "")):
                self._write(self.fixture)
                result = self._run(action, **post)
                self.assertTrue(result.get("success"), result)
                self.assertEqual(self._text(), expected)
                self._assert_nothing_left_behind()

    def test_the_file_keeps_its_mode(self):
        self._write(self.fixture)
        os.chmod(self.host_file, 0o664)
        self._run("update-interface", interface_name="swp1", interface_type="l2", profile="TRUNK",
                  description="changed", previous_bond="")
        self.assertEqual(self.host_file.stat().st_mode & 0o777, 0o664)
        self.assertIn("description: changed", self._text())


if __name__ == "__main__":
    unittest.main()
