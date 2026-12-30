#!/usr/bin/env python3
"""save-dhcp-relay in fabric-api.sh: an edit must not flatten what the form cannot show.

- An entry with named server_groups, or a giaddr that is a list or pins an
  address, is refused and the host file stays byte-identical.
- A flat entry is updated in place: only vrf / interfaces / servers / upstream
  / giaddr are written, every other key and the comments stay, including the
  lines that follow the entry in the file when its last key is removed,
  replaced or added.
- The same interfaces in another order are no change (the page posts them in
  the order of its own list).
- vrf, the interfaces and giaddr are rendered as mapping keys, so only plain
  names are accepted.
- An empty upstream list is refused: the role needs at least one upstream
  interface per server group, and nothing downstream would stop the write.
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


SAVE_DHCP_RELAY_BODY = _heredoc_body('    "save-dhcp-relay")')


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


GROUPED = textwrap.dedent("""\
    h_name: tor-01
    dhcp_relay:
      - vrf: MGMT
        giaddr:
          MGMT:
            address: 192.0.2.31
        source_ip: giaddress
        server_groups:
          bmc_servers:
            interfaces:
              - vlan101
              - vlan102
            servers:
              - 198.51.100.10
              - 198.51.100.11
            upstream:
              - vlan4001_l3
          console_servers:
            interfaces:
              - vlan104
            servers:
              - 198.51.100.20
            upstream:
              - vlan4001_l3

    # notes that follow the relay block
    lldp:
      state: true
""")

FLAT = textwrap.dedent("""\
    h_name: tor-01
    dhcp_relay:
      - vrf: MGMT  # c1
        interfaces:
          - vlan103
          - vlan104
        servers:
          - 198.51.100.10
        upstream:
          - vlan4001_l3
          - swp51  # c2
        giaddr: MGMT
        source_ip: giaddress  # c3
        agent:
          state: true
          remote_id: '{{ h_name }}'

    # TRAILING
    lldp:
      state: true
""")

# The flat form as the page writes it and the role documents it: giaddr is the
# last key, so the lines that follow the entry in the file are stored on it
# (without giaddr: on the last upstream entry).
FLAT_FORM = textwrap.dedent("""\
    h_name: tor-01
    dhcp_relay:
      - vrf: MGMT
        interfaces:
          - vlan104  # c-if104
          - vlan103
        servers:
          - 198.51.100.10
        upstream:
          - vlan4001_l3  # c-up
        giaddr: MGMT

    # TRAILING one
    # TRAILING two
    lldp:
      state: true
""")
FLAT_FORM_NO_GIADDR = FLAT_FORM.replace("    giaddr: MGMT\n", "")

SERVER_GROUPS_ERROR = (
    "This DHCP relay cannot be edited here: it uses named server groups (server_groups). "
    "Edit inventory/host_vars/tor-01.yaml in the Fabric Editor instead; nothing was changed."
)
GIADDR_SHAPE_ERROR = (
    "This DHCP relay cannot be edited here: its gateway interface (giaddr) is a list or pins an address. "
    "Edit inventory/host_vars/tor-01.yaml in the Fabric Editor instead; nothing was changed."
)
GIADDR_NAME_ERROR = "Invalid gateway interface (giaddr): enter one interface or VRF name (letters, digits, _ . -)"
VRF_NAME_ERROR = "Invalid VRF name (allowed: letters, digits, _ . -)"
INTERFACE_NAME_ERROR = "Invalid interface name (allowed: letters, digits, _ . -)"
STALE_INDEX_ERROR = (
    "DHCP relay entry not found (the list may have changed since the page was loaded); reload and retry"
)


class SaveDhcpRelayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.host_file = self.host_vars / "tor-01.yaml"

    def _write(self, text):
        self.host_file.write_text(text, encoding="utf-8")

    def _text(self):
        return self.host_file.read_text(encoding="utf-8")

    def _relays(self):
        return pyyaml.safe_load(self._text()).get("dhcp_relay")

    def _save(self, **fields):
        post = {"device": "tor-01", "vrf": "MGMT", "interfaces": ["vlan103", "vlan104"],
                "servers": ["198.51.100.10"], "upstream": ["vlan4001_l3", "swp51"]}
        post.update(fields)
        return run_action(SAVE_DHCP_RELAY_BODY, post, self.ansible_dir)

    def _assert_refused(self, result, error, fixture):
        self.assertEqual(result, {"success": False, "error": error})
        self.assertEqual(self._text(), fixture)

    # --- shapes the form cannot show ---------------------------------------
    def test_entry_with_named_server_groups_is_refused_unchanged(self):
        self._write(GROUPED)
        result = self._save(index=0, interfaces=["vlan101", "vlan102"], upstream=["vlan4001_l3"])
        self._assert_refused(result, SERVER_GROUPS_ERROR, GROUPED)

    def test_payload_of_a_form_that_could_not_show_the_entry_is_refused(self):
        # What the page posts after a mapping giaddr was put into its text input
        self._write(GROUPED)
        result = self._save(index=0, interfaces=["vlan101", "vlan102"], upstream=["vlan4001_l3"],
                            giaddr="[object Object]")
        self._assert_refused(result, GIADDR_NAME_ERROR, GROUPED)

    def test_giaddr_that_pins_an_address_or_is_a_list_is_refused_unchanged(self):
        for giaddr in ("giaddr:\n      MGMT:\n        address: 192.0.2.32", "giaddr:\n      - MGMT\n      - lo"):
            with self.subTest(giaddr=giaddr):
                fixture = FLAT.replace("giaddr: MGMT", giaddr)
                self._write(fixture)
                self._assert_refused(self._save(index=0), GIADDR_SHAPE_ERROR, fixture)

    def test_entry_that_is_not_a_mapping_is_refused_unchanged(self):
        fixture = "h_name: tor-01\ndhcp_relay:\n  - MGMT\n"
        self._write(fixture)
        result = self._save(index=0)
        self.assertFalse(result["success"])
        self.assertIn("cannot be edited here: the stored entry is not a mapping", result["error"])
        self.assertEqual(self._text(), fixture)

    def test_empty_server_groups_key_stays_editable_and_is_kept(self):
        self._write(FLAT.replace("    source_ip: giaddress  # c3\n", "    source_ip: giaddress  # c3\n    server_groups: {}\n"))
        result = self._save(index=0, servers=["198.51.100.10", "198.51.100.11"], giaddr="MGMT")
        self.assertEqual(result, {"success": True, "message": "DHCP relay saved"})
        entry = self._relays()[0]
        self.assertEqual(entry["server_groups"], {})
        self.assertEqual(entry["servers"], ["198.51.100.10", "198.51.100.11"])

    # --- in-place update ---------------------------------------------------
    def test_unchanged_save_keeps_data_and_comments(self):
        self._write(FLAT)
        before = pyyaml.safe_load(FLAT)
        result = self._save(index=0, giaddr="MGMT")
        self.assertEqual(result, {"success": True, "message": "DHCP relay saved"})
        self.assertEqual(pyyaml.safe_load(self._text()), before)
        for comment in ("# c1", "# c2", "# c3", "# TRAILING"):
            self.assertIn(comment, self._text())

    def test_update_writes_only_the_keys_of_the_form(self):
        self._write(FLAT)
        result = self._save(index=0, interfaces=["vlan103"], servers=["198.51.100.10", "198.51.100.11"])
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._relays(), [{
            "vrf": "MGMT",
            "interfaces": ["vlan103"],
            "servers": ["198.51.100.10", "198.51.100.11"],
            "upstream": ["vlan4001_l3", "swp51"],
            # giaddr was not posted, so it is removed; the form does not model the next two
            "source_ip": "giaddress",
            "agent": {"state": True, "remote_id": "{{ h_name }}"},
        }])
        for comment in ("# c1", "# c2", "# c3", "# TRAILING"):
            self.assertIn(comment, self._text())
        self.assertEqual(pyyaml.safe_load(self._text())["lldp"], {"state": True})

    # --- the lines that follow the entry in the file -----------------------
    def _assert_trailing_block_follows_the_entry(self, last_entry_line):
        text = self._text()
        for comment in ("# TRAILING one", "# TRAILING two", "# c-if104", "# c-up"):
            self.assertIn(comment, text)
        self.assertLess(text.index(last_entry_line), text.index("# TRAILING one"))
        self.assertLess(text.index("# TRAILING two"), text.index("lldp:"))
        self.assertEqual(pyyaml.safe_load(text)["lldp"], {"state": True})

    def test_removing_giaddr_as_the_last_key_keeps_the_lines_after_the_entry(self):
        self._write(FLAT_FORM)
        result = self._save(index=0, interfaces=["vlan103", "vlan104"], upstream=["vlan4001_l3"])
        self.assertEqual(result, {"success": True, "message": "DHCP relay saved"})
        self.assertEqual(self._relays(), [{"vrf": "MGMT", "interfaces": ["vlan104", "vlan103"],
                                           "servers": ["198.51.100.10"], "upstream": ["vlan4001_l3"]}])
        self._assert_trailing_block_follows_the_entry("- vlan4001_l3")

    def test_changing_the_last_list_keeps_the_lines_after_the_entry(self):
        flow = FLAT_FORM_NO_GIADDR.replace("    upstream:\n      - vlan4001_l3  # c-up\n",
                                           "    upstream: [vlan4001_l3]  # c-up\n")
        self.assertNotEqual(flow, FLAT_FORM_NO_GIADDR)
        for fixture in (FLAT_FORM_NO_GIADDR, flow):
            with self.subTest(fixture=fixture):
                self._write(fixture)
                result = self._save(index=0, interfaces=["vlan103", "vlan104"], upstream=["vlan4001_l3", "swp51"])
                self.assertTrue(result.get("success"), result)
                self.assertEqual(self._relays()[0]["upstream"], ["vlan4001_l3", "swp51"])
                self._assert_trailing_block_follows_the_entry("swp51")

    def test_removing_the_last_list_entry_keeps_the_lines_after_the_entry(self):
        self._write(FLAT_FORM_NO_GIADDR.replace("      - vlan4001_l3  # c-up\n",
                                                "      - vlan4001_l3  # c-up\n      - swp51  # c-gone\n"))
        result = self._save(index=0, interfaces=["vlan103", "vlan104"], upstream=["vlan4001_l3"])
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._relays()[0]["upstream"], ["vlan4001_l3"])
        self.assertNotIn("# c-gone", self._text())
        self._assert_trailing_block_follows_the_entry("- vlan4001_l3")

    def test_new_giaddr_is_written_in_front_of_the_lines_after_the_entry(self):
        self._write(FLAT_FORM_NO_GIADDR)
        result = self._save(index=0, interfaces=["vlan103", "vlan104"], upstream=["vlan4001_l3"], giaddr="MGMT")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._relays()[0]["giaddr"], "MGMT")
        self.assertEqual(list(self._relays()[0]), ["vrf", "interfaces", "servers", "upstream", "giaddr"])
        self._assert_trailing_block_follows_the_entry("giaddr: MGMT")

    # --- interfaces posted in the order of the page ------------------------
    def test_same_interfaces_in_another_order_leave_the_stored_list_alone(self):
        # The page posts its options in ascending order; the stored list is not
        self._write(FLAT_FORM)
        before = pyyaml.safe_load(FLAT_FORM)
        result = self._save(index=0, interfaces=["vlan103", "vlan104"], upstream=["vlan4001_l3"], giaddr="MGMT")
        self.assertEqual(result, {"success": True, "message": "DHCP relay saved"})
        self.assertEqual(pyyaml.safe_load(self._text()), before)
        self.assertEqual(self._relays()[0]["interfaces"], ["vlan104", "vlan103"])
        self._assert_trailing_block_follows_the_entry("giaddr: MGMT")

    def test_changed_interfaces_are_written_and_kept_entries_keep_their_comment(self):
        self._write(FLAT_FORM)
        result = self._save(index=0, interfaces=["vlan104", "vlan105"], upstream=["vlan4001_l3"], giaddr="MGMT")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._relays()[0]["interfaces"], ["vlan104", "vlan105"])
        self._assert_trailing_block_follows_the_entry("giaddr: MGMT")

    # --- lists another part of the file shares -----------------------------
    def test_a_list_shared_through_an_anchor_changes_for_the_edited_entry_only(self):
        fixture = textwrap.dedent("""\
            h_name: tor-01
            dhcp_relay:
              - vrf: MGMT
                interfaces: &ifs
                  - vlan103
                servers:
                  - 198.51.100.10
                upstream: &up
                  - vlan4001_l3
              - vrf: OTHER
                interfaces: *ifs
                servers:
                  - 198.51.100.10
                upstream: *up
        """)
        other = {"vrf": "OTHER", "interfaces": ["vlan103"], "servers": ["198.51.100.10"], "upstream": ["vlan4001_l3"]}
        mgmt = {**other, "vrf": "MGMT"}
        # the entry that defines the anchors, then the one that uses the aliases
        self._write(fixture)
        result = self._save(index=0, interfaces=["vlan103", "vlan105"], upstream=["swp51"])
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._relays(), [{**mgmt, "interfaces": ["vlan103", "vlan105"], "upstream": ["swp51"]}, other])
        self._write(fixture)
        result = self._save(index=1, vrf="OTHER", interfaces=["vlan103", "vlan105"], upstream=["swp51"])
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self._relays(), [mgmt, {**other, "interfaces": ["vlan103", "vlan105"], "upstream": ["swp51"]}])

    def test_a_list_that_comes_from_a_merge_key_is_overridden_not_changed(self):
        self._write(textwrap.dedent("""\
            h_name: tor-01
            relay_defaults: &defaults
              servers:
                - 198.51.100.10
              upstream:
                - vlan4001_l3
            # after defaults
            dhcp_relay:
              - <<: *defaults
                vrf: MGMT
                interfaces:
                  - vlan103

            # TRAILING
            lldp:
              state: true
        """))
        result = self._save(index=0, interfaces=["vlan103"], servers=["198.51.100.11"],
                            upstream=["vlan4001_l3"], giaddr="lo")
        self.assertTrue(result.get("success"), result)
        data = pyyaml.safe_load(self._text())
        self.assertEqual(data["relay_defaults"], {"servers": ["198.51.100.10"], "upstream": ["vlan4001_l3"]})
        self.assertEqual(data["dhcp_relay"], [{"vrf": "MGMT", "interfaces": ["vlan103"], "servers": ["198.51.100.11"],
                                               "upstream": ["vlan4001_l3"], "giaddr": "lo"}])
        text = self._text()
        self.assertLess(text.index("# after defaults"), text.index("dhcp_relay:"))
        self.assertLess(text.index("giaddr: lo"), text.index("# TRAILING"))
        self.assertLess(text.index("# TRAILING"), text.index("lldp:"))

    # --- names that are rendered as mapping keys ---------------------------
    def test_values_that_are_not_plain_names_are_refused_unchanged(self):
        self._write(FLAT)
        cases = [
            ({"giaddr": "lo: {}\n          source-ip: auto"}, GIADDR_NAME_ERROR),
            ({"giaddr": "lo vlan10"}, GIADDR_NAME_ERROR),
            ({"giaddr": {"MGMT": {"address": "192.0.2.1"}}}, GIADDR_NAME_ERROR),
            ({"giaddr": ["MGMT"]}, GIADDR_NAME_ERROR),
            ({"giaddr": 5}, GIADDR_NAME_ERROR),
            ({"vrf": "MGMT:\n  x"}, VRF_NAME_ERROR),
            ({"vrf": "MGMT\n"}, VRF_NAME_ERROR),
            ({"vrf": {"a": 1}}, VRF_NAME_ERROR),
            ({"interfaces": ["vlan103: {}"]}, INTERFACE_NAME_ERROR),
        ]
        for fields, error in cases:
            with self.subTest(fields=fields):
                self._assert_refused(self._save(index=0, **fields), error, FLAT)

    def test_plain_names_are_accepted(self):
        self._write(FLAT)
        result = self._save(index=0, giaddr=" lo ", interfaces=["swp1.100", "bond-1", "vlan103"])
        self.assertTrue(result.get("success"), result)
        entry = self._relays()[0]
        self.assertEqual(entry["giaddr"], "lo")
        self.assertEqual(entry["interfaces"], ["swp1.100", "bond-1", "vlan103"])

        self._write(FLAT)
        result = self._save(index=0, giaddr=None)
        self.assertTrue(result.get("success"), result)
        self.assertNotIn("giaddr", self._relays()[0])

    # --- upstream ----------------------------------------------------------
    def test_empty_upstream_is_refused_on_create_and_on_update(self):
        error = ("No upstream interface was given for VRF MGMT; a DHCP relay needs at least one. The form derives "
                 "it from the L3VNI VLAN (vxlan_int) of the VRF: reload the page and retry, define vxlan_int for "
                 "the VRF if it has none, or add the relay in the Fabric Editor.")
        self._write(FLAT)
        self._assert_refused(self._save(index=0, upstream=[]), error, FLAT)
        bare = "h_name: tor-01\n"
        self._write(bare)
        self._assert_refused(self._save(index=None, upstream=[]), error, bare)

    # --- behaviour that stays ----------------------------------------------
    def test_create_appends_the_flat_entry_in_key_order(self):
        self._write("h_name: tor-01\n")
        result = self._save(index=None, giaddr="lo")
        self.assertEqual(result, {"success": True, "message": "DHCP relay saved"})
        relays = self._relays()
        self.assertEqual(relays, [{"vrf": "MGMT", "interfaces": ["vlan103", "vlan104"],
                                   "servers": ["198.51.100.10"], "upstream": ["vlan4001_l3", "swp51"],
                                   "giaddr": "lo"}])
        self.assertEqual(list(relays[0]), ["vrf", "interfaces", "servers", "upstream", "giaddr"])

        again = self._save(index=None)
        self.assertEqual(again, {"success": False, "error":
                                 "A DHCP relay for VRF MGMT already exists on this device; edit that entry instead"})

    def test_what_was_typed_twice_is_there_once(self):
        """The role writes each server and interface as a key: a second one stopped Generate."""
        self._write("h_name: tor-01\n")
        self.assertTrue(self._save(servers=["198.51.100.10", "2001:db8::1", "198.51.100.11", "198.51.100.10", "2001:DB8:0::1"],
                                   interfaces=["vlan103", "vlan104", "vlan103"], upstream=["swp51", "swp51"])["success"])
        (relay,) = self._relays()
        self.assertEqual((relay["interfaces"], relay["upstream"], relay["servers"]), (["vlan103", "vlan104"], ["swp51"], ["198.51.100.10", "2001:db8::1", "198.51.100.11"]))

    def test_stale_index_keeps_its_message(self):
        self._write(FLAT)
        for index in (7, True):
            with self.subTest(index=index):
                self._assert_refused(self._save(index=index), STALE_INDEX_ERROR, FLAT)


if __name__ == "__main__":
    unittest.main()
