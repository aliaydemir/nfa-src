#!/usr/bin/env python3
"""bulk-create-vlans: a request without a VLAN range creates nothing.

The action has no default range: a request that does not carry both start_id
and end_id (a POST without a body, a plain GET of the action URL) is refused
before anything is read or written, instead of creating VLAN 1 in a profile
named VLAN_1_1_L2.
"""

import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_fabric_api_integrity import SCRIPT_PATH, run_action  # noqa: E402
from test_ansible_vlan_create_validation import (  # noqa: E402
    BULK_CREATE_VLANS_BODY, VlanInventoryTest)

REFUSED = {"success": False, "error": "Start and end VLAN ID are required"}


def run_with_raw_body(raw, ansible_dir):
    """The action with POST_DATA as the CGI hands it over (empty for no body)."""
    saved = {key: os.environ.get(key) for key in ("POST_DATA", "ANSIBLE_DIR")}
    os.environ["POST_DATA"] = raw
    os.environ["ANSIBLE_DIR"] = str(ansible_dir)
    stdout = io.StringIO()
    hook = sys.excepthook
    try:
        with contextlib.redirect_stdout(stdout):
            try:
                exec(compile(BULK_CREATE_VLANS_BODY, str(SCRIPT_PATH), "exec"), {"__name__": "__main__"})
            except SystemExit:
                pass
    finally:
        sys.excepthook = hook
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return json.loads(stdout.getvalue().strip().splitlines()[-1])


class BulkCreateWithoutRangeTest(VlanInventoryTest):
    def test_request_without_range_is_refused(self):
        before = self.vlan_file.read_bytes()
        bodies = ({}, {"start_id": 5}, {"end_id": 5}, {"start_id": None, "end_id": ""}, {"start_id": "", "end_id": 5},
                  {"profile_name": "X", "description": "d", "l2vni_offset": 100000}, [], None)
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual(run_action(BULK_CREATE_VLANS_BODY, body, self.ansible_dir), REFUSED)
                self.assertEqual(self.vlan_file.read_bytes(), before)

    def test_request_without_a_body_is_refused(self):
        # what a GET of the action URL, or a POST with Content-Length 0, leaves in POST_DATA
        before = self.vlan_file.read_bytes()
        for raw in ("", "not json"):
            with self.subTest(raw=raw):
                self.assertEqual(run_with_raw_body(raw, self.ansible_dir), REFUSED)
                self.assertEqual(self.vlan_file.read_bytes(), before)
        self.assertNotIn("VLAN_1_1_L2", self.profiles())

    def test_range_without_profile_name_still_uses_the_default_name(self):
        result = run_action(BULK_CREATE_VLANS_BODY, {"start_id": 700, "end_id": 701}, self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["created_vlans"], [700, 701])
        self.assertEqual(result["created_profiles"], ["VLAN_700_701_L2"])
        self.assertEqual(self.profiles()["VLAN_700_701_L2"]["vlans"], {
            700: {"description": "L2 VLANs 700-701", "l2vni": 100700},
            701: {"description": "L2 VLANs 700-701", "l2vni": 100701}})

    def test_range_given_as_text_is_still_accepted(self):
        result = run_action(BULK_CREATE_VLANS_BODY, {"start_id": "700", "end_id": "700", "profile_name": "ONE"},
                            self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["created_vlans"], [700])

    def test_range_that_is_no_vlan_id_keeps_its_error(self):
        before = self.vlan_file.read_bytes()
        for body in ({"start_id": 0, "end_id": 5}, {"start_id": 9, "end_id": 5}, {"start_id": "a", "end_id": "b"}):
            with self.subTest(body=body):
                self.assertEqual(run_action(BULK_CREATE_VLANS_BODY, body, self.ansible_dir),
                                 {"success": False, "error": "Invalid VLAN ID range"})
                self.assertEqual(self.vlan_file.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
