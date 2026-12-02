#!/usr/bin/env python3
"""The PFC/ECN snapshot parser looks for markers only where a marker can be.

Nearly every line of a snapshot is JSON between two markers. Such a line is
passed over before the marker patterns are tried; what counts as a marker,
and what a snapshot parses to, is as before.
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_pfc_ecn_data as pfc  # noqa: E402

PAYLOAD = {"egress-queue-stats": {"3": {"ecn-marked-frames": 7, "tx-frames": 100}}}
BODY = json.dumps(PAYLOAD, indent=2)


def snapshot(*lines):
    return "\n".join(lines) + "\n"


class MarkerLineTests(unittest.TestCase):
    def test_collector_markers_delimit_a_port(self):
        ports = pfc.parse_pfc_ecn_snapshot(snapshot(
            "__NFA_PFC_ECN_INVENTORY_STATUS__:OK:1",
            "__NFA_PFC_ECN_PORT_START__:swp1", BODY,
            "__NFA_PFC_ECN_PORT_STATUS__:swp1:OK:0", "__NFA_PFC_ECN_PORT_END__:swp1"))
        self.assertEqual(ports["swp1"]["status"], "ok")
        self.assertEqual(ports["swp1"]["payload"], PAYLOAD)

    def test_markers_are_found_indented_and_in_either_letter_case(self):
        text = snapshot(
            "  __NFA_PFC_ECN_PORT_START__:swp1  ", BODY,
            "\t__nfa_pfc_ecn_port_status__:swp1:ok:0", "__NFA_PFC_ECN_PORT_END__:swp1 ")
        ports = pfc.parse_pfc_ecn_snapshot(text)
        self.assertEqual((ports["swp1"]["status"], ports["swp1"]["return_code"]), ("ok", 0))
        self.assertEqual(pfc.validate_inventory_contract(
            snapshot(" __nfa_pfc_ecn_inventory_status__:ok:1 ") + text, ports), (True, None))

    def test_legacy_markers_still_delimit_a_port(self):
        ports = pfc.parse_pfc_ecn_snapshot(snapshot(
            "===PFC_ECN_PORT_START port=swp2===", BODY,
            "===PFC_ECN_PORT_END port=swp2 status=ok==="))
        self.assertEqual(ports["swp2"]["payload"], PAYLOAD)

    def test_a_body_line_that_only_looks_like_a_marker_stays_body_text(self):
        # Not a marker of this port, so it is part of the payload and spoils it.
        for stray in ("==== not a marker", "__NFA_SOMETHING_ELSE__:swp1",
                      "__NFA_PFC_ECN_PORT_END__:swp9"):
            with self.subTest(stray=stray):
                ports = pfc.parse_pfc_ecn_snapshot(snapshot(
                    "__NFA_PFC_ECN_PORT_START__:swp1", BODY, stray,
                    "__NFA_PFC_ECN_PORT_STATUS__:swp1:OK:0", "__NFA_PFC_ECN_PORT_END__:swp1"))
                self.assertEqual(ports["swp1"]["status"], "error")
                self.assertIn("invalid JSON payload", ports["swp1"]["error"])

    def test_text_outside_a_port_is_ignored(self):
        ports = pfc.parse_pfc_ecn_snapshot(snapshot(
            "Warning: something on stderr", "{ not for any port }",
            "__NFA_PFC_ECN_PORT_START__:swp1", BODY,
            "__NFA_PFC_ECN_PORT_STATUS__:swp1:OK:0", "__NFA_PFC_ECN_PORT_END__:swp1", "trailer"))
        self.assertEqual(list(ports), ["swp1"])
        self.assertEqual(ports["swp1"]["payload"], PAYLOAD)

    def test_inventory_markers_are_counted_wherever_they_stand(self):
        ports = {"swp1": {}}
        self.assertEqual(pfc.validate_inventory_contract(snapshot(
            BODY, "__NFA_PFC_ECN_INVENTORY_STATUS__:OK:1", BODY,
            "__NFA_PFC_ECN_INVENTORY_STATUS__:OK:1"), ports),
            (False, "duplicate inventory status marker"))
        self.assertEqual(pfc.validate_inventory_contract(snapshot(
            "__NFA_PFC_ECN_INVENTORY_COUNT__:1", BODY, "__NFA_PFC_ECN_INVENTORY_COUNT__:1"), ports),
            (False, "duplicate inventory count marker"))

    def test_every_marker_pattern_begins_the_way_the_parser_expects(self):
        for pattern in (pfc.COLLECTOR_START_RE, pfc.COLLECTOR_STATUS_RE, pfc.COLLECTOR_END_RE,
                        pfc.LEGACY_START_RE, pfc.LEGACY_END_RE):
            self.assertIn(pattern.pattern.lstrip("^")[:2], pfc._MARKER_STARTS, pattern.pattern)
        for pattern in (pfc.INVENTORY_STATUS_RE, pfc.INVENTORY_COUNT_RE):
            self.assertTrue(pattern.pattern.startswith("^__"), pattern.pattern)


if __name__ == "__main__":
    unittest.main()
