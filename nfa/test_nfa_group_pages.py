#!/usr/bin/env python3
"""Small page contracts from the Fabric/Telemetry/Setup review."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TelemetryInterfaceTableTests(unittest.TestCase):
    def test_switch_provided_labels_are_escaped(self):
        page = (ROOT / "html/telemetry.html").read_text(encoding="utf-8")
        self.assertIn("<td>${escapeHtml(row.device)}</td>", page)
        self.assertIn("${escapeHtml(row.iface)}</td>", page)
        self.assertNotIn("<td>${row.device}</td>", page)


class SetupMaintenanceTests(unittest.TestCase):
    def test_a_failed_size_probe_is_not_shown_as_zero(self):
        page = (ROOT / "html/setup.html").read_text(encoding="utf-8")
        self.assertNotIn("(d.monitor_mb||0)", page)
        self.assertNotIn("(d.backup_mb||0)", page)
        self.assertIn("d.probe_failed?'Sizes could not be measured'", page)


if __name__ == "__main__":
    unittest.main()
