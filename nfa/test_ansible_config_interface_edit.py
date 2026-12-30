#!/usr/bin/env python3
"""update-interface in fabric-api.sh: keys the interface form does not show.

- subif: the description belongs to the sub-interface (the key the role
  renders); the parent port keeps its own description.
- l2: a port with ipv6 / ipv6_nd is refused instead of losing its vrf while
  the IPv6 address stays behind; a port without IPv6 keys still switches.
- breakout: a stored value the page list does not offer is kept when it is
  posted back, and an empty value still removes the key.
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
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.host_file = self.host_vars / "dev1.yaml"

    def _write(self, text):
        self.host_file.write_text(textwrap.dedent(text), encoding="utf-8")
        return self.host_file.read_text(encoding="utf-8")

    def _text(self):
        return self.host_file.read_text(encoding="utf-8")

    def _interfaces(self):
        return pyyaml.safe_load(self._text())["interfaces"]

    def _update(self, **fields):
        post = {"device": "dev1"}
        post.update(fields)
        return run_action(UPDATE_INTERFACE_BODY, post, self.ansible_dir)


PARENT_ONLY = """\
    interfaces:
      swp11:
        description: to_fw-a
        ip: 192.0.2.1/29
        vrf: EDGE
"""

PARENT_WITH_SUBIF = """\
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
"""


SUBIF_BEFORE_COMMENTS = """\
    interfaces:
      swp11:
        description: to_fw-a
        subinterfaces:
          '100':
            vlan: 100
            ip: 192.0.2.9/29
            vrf: EDGE
            description: fw transit v100
      # NOTE one
      # NOTE two
      swp12:
        description: to_fw-b
"""


class SubinterfaceDescriptionTest(_HostFileCase):
    """The posted description is the sub-interface's own, never the parent's."""

    def test_create_stores_the_description_on_the_subinterface(self):
        self._write(PARENT_ONLY)
        result = self._update(interface_name="swp11.100", interface_type="subif", vlan_id="100",
                              ip="192.0.2.9/29", vrf="", description="transit to fw v100")
        self.assertTrue(result.get("success"), result)
        swp11 = self._interfaces()["swp11"]
        self.assertEqual(swp11["description"], "to_fw-a")
        self.assertEqual(swp11["subinterfaces"],
                         {"100": {"vlan": 100, "ip": "192.0.2.9/29", "description": "transit to fw v100"}})

    def test_edit_changes_the_subinterface_description_only(self):
        self._write(PARENT_WITH_SUBIF)
        result = self._update(interface_name="swp11.100", interface_type="subif", vlan_id="100",
                              ip="192.0.2.9/29", vrf="EDGE", description="fw transit (edited)")
        self.assertTrue(result.get("success"), result)
        swp11 = self._interfaces()["swp11"]
        self.assertEqual(swp11["description"], "to_fw-a")
        self.assertEqual(swp11["subinterfaces"]["100"]["description"], "fw transit (edited)")

    def test_unchanged_save_changes_nothing(self):
        before = pyyaml.safe_load(self._write(PARENT_WITH_SUBIF))["interfaces"]
        result = self._update(interface_name="swp11.100", interface_type="subif", vlan_id="100",
                              ip="192.0.2.9/29", vrf="EDGE", description="fw transit v100")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._interfaces(), before)

    def test_empty_description_clears_the_subinterface_description(self):
        self._write(PARENT_WITH_SUBIF)
        result = self._update(interface_name="swp11.100", interface_type="subif", vlan_id="100",
                              ip="192.0.2.9/29", vrf="EDGE", description="")
        self.assertTrue(result.get("success"), result)
        swp11 = self._interfaces()["swp11"]
        self.assertEqual(swp11["description"], "to_fw-a")
        self.assertEqual(swp11["subinterfaces"]["100"], {"ip": "192.0.2.9/29", "vrf": "EDGE", "vlan": 100})

    def test_request_without_description_leaves_it_alone(self):
        self._write(PARENT_WITH_SUBIF)
        result = self._update(interface_name="swp11.100", interface_type="subif", vlan_id="100",
                              ip="192.0.2.10/29", vrf="EDGE")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._interfaces()["swp11"]["subinterfaces"]["100"],
                         {"description": "fw transit v100", "ip": "192.0.2.10/29", "vrf": "EDGE", "vlan": 100})

    # The comments between two ports are stored on the last key of the port
    # above them, here the last key of the sub-interface
    def _assert_notes_stay_between_the_ports(self, last_subif_line):
        text = self._text()
        self.assertLess(text.index(last_subif_line), text.index("# NOTE one"))
        self.assertLess(text.index("# NOTE one"), text.index("# NOTE two"))
        self.assertLess(text.index("# NOTE two"), text.index("swp12:"))
        self.assertEqual(self._interfaces()["swp12"], {"description": "to_fw-b"})

    def test_clearing_the_description_keeps_the_comments_after_the_port(self):
        self._write(SUBIF_BEFORE_COMMENTS)
        result = self._update(interface_name="swp11.100", interface_type="subif", vlan_id="100",
                              ip="192.0.2.9/29", vrf="EDGE", description="")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._interfaces()["swp11"]["subinterfaces"]["100"],
                         {"vlan": 100, "ip": "192.0.2.9/29", "vrf": "EDGE"})
        self._assert_notes_stay_between_the_ports("vrf: EDGE")

    def test_new_description_is_written_in_front_of_the_comments_after_the_port(self):
        self._write(SUBIF_BEFORE_COMMENTS.replace("            description: fw transit v100\n", ""))
        result = self._update(interface_name="swp11.100", interface_type="subif", vlan_id="100",
                              ip="192.0.2.9/29", vrf="EDGE", description="fw transit (new)")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._interfaces()["swp11"]["subinterfaces"]["100"],
                         {"vlan": 100, "ip": "192.0.2.9/29", "vrf": "EDGE", "description": "fw transit (new)"})
        self._assert_notes_stay_between_the_ports("description: fw transit (new)")


ROUTED_V6 = """\
    interfaces:
      swp10:
        description: to_host_a
        ipv6: 2001:db8:10:1::1/64
        vrf: TENANT6
        ipv6_nd:
          state: true
          mtu: 9000
"""


class L2SaveOfRoutedPortTest(_HostFileCase):
    """An L2 save must not strip the vrf of a port that keeps an IPv6 address."""

    def test_port_with_ipv6_keys_is_refused_unchanged(self):
        fixture = self._write(ROUTED_V6)
        result = self._update(interface_name="swp10", interface_type="l2", description="to_host_a (rack 4)",
                              profile="", previous_bond="")
        self.assertEqual(result, {"success": False, "error": (
            "swp10 has IPv6 settings (ipv6, ipv6_nd) that this form does not edit, so it cannot be saved as an "
            "L2 port. Nothing was changed. Edit it in L3 mode, or remove those keys in Fabric Editor first.")})
        self.assertEqual(self._text(), fixture)

    def test_refusal_names_only_the_keys_present(self):
        fixture = self._write("""\
            interfaces:
              swp11:
                ip: 192.0.2.1/29
                ipv6: 2001:db8:99::1/64
                vrf: EDGE
        """)
        result = self._update(interface_name="swp11", interface_type="l2", description="",
                              profile="ACCESS_VLAN_102", previous_bond="")
        self.assertFalse(result["success"])
        self.assertIn("IPv6 settings (ipv6) that this form does not edit", result["error"])
        self.assertEqual(self._text(), fixture)

    def test_l3_description_edit_keeps_every_key(self):
        self._write(ROUTED_V6)
        result = self._update(interface_name="swp10", interface_type="l3", ip="", vrf="TENANT6",
                              description="to_host_a (rack 4)", previous_bond="")
        self.assertEqual(result, {"success": True, "message": "l3 swp10 updated"})
        self.assertEqual(self._interfaces()["swp10"], {
            "description": "to_host_a (rack 4)",
            "ipv6": "2001:db8:10:1::1/64",
            "vrf": "TENANT6",
            "ipv6_nd": {"state": True, "mtu": 9000},
        })

    def test_ipv4_port_still_switches_to_l2(self):
        self._write("""\
            interfaces:
              swp5:
                description: to_fw
                ip: 192.0.2.17/31
                vrf: EDGE
        """)
        result = self._update(interface_name="swp5", interface_type="l2", description="server-05",
                              profile="ACCESS_VLAN_102", previous_bond="")
        self.assertEqual(result, {"success": True, "message": "l2 swp5 updated",
                                  "warning": "dev1 has no VLAN 102, which port profile ACCESS_VLAN_102 needs. Assign that VLAN to dev1 as well."})
        self.assertEqual(self._interfaces()["swp5"], {"description": "server-05", "sw_port_profile": "ACCESS_VLAN_102"})

    def test_access_port_edit_changes_the_description_only(self):
        self._write("""\
            interfaces:
              swp1:
                description: server-01
                sw_port_profile: ACCESS_VLAN_102
                mtu: 9216
        """)
        result = self._update(interface_name="swp1", interface_type="l2", description="server-01 (moved)",
                              profile="ACCESS_VLAN_102", previous_bond="")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._interfaces()["swp1"],
                         {"description": "server-01 (moved)", "sw_port_profile": "ACCESS_VLAN_102", "mtu": 9216})


BREAKOUT = """\
    h_name: spine-01
    interfaces:
      swp1:
        breakout: 8x    # 8x100G towards the leaves
        lanes: 1
      swp2:
        breakout: 2x
"""


class BreakoutValueTest(_HostFileCase):
    """The backend keeps whatever breakout value is posted back; '' removes the key."""

    def test_stored_value_posted_back_leaves_the_file_identical(self):
        fixture = self._write(BREAKOUT)
        result = self._update(interface_name="swp1", interface_type="breakout", description="", breakout="8x")
        self.assertEqual(result, {"success": True, "message": "breakout swp1 updated"})
        self.assertEqual(self._text(), fixture)

    def test_description_edit_keeps_value_lanes_and_comment(self):
        self._write(BREAKOUT)
        result = self._update(interface_name="swp1", interface_type="breakout", description="to leaves",
                              breakout="8x")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._interfaces()["swp1"], {"breakout": "8x", "lanes": 1, "description": "to leaves"})
        self.assertIn("# 8x100G towards the leaves", self._text())

    def test_empty_value_still_removes_the_key(self):
        self._write(BREAKOUT)
        result = self._update(interface_name="swp1", interface_type="breakout", description="to leaves",
                              breakout="")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._interfaces()["swp1"], {"lanes": 1, "description": "to leaves"})


if __name__ == "__main__":
    unittest.main()
