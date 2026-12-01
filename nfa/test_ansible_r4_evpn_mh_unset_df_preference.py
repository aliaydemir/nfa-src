#!/usr/bin/env python3
"""save-evpn-mh leaves an evpn_mh without df_preference without one.

The role renders df-preference only when evpn_mh.df_preference is set, so a
hand-written block may carry sysmac alone. A request that names no
df_preference (the dialog's "Not set" entry) must not add the key: the host
file stays byte for byte as it was when nothing else changed. 50000 is only
the default of a block that is created.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import yaml as pyyaml

from test_fabric_api_integrity import _heredoc_body, run_action


SAVE_EVPN_MH_BODY = _heredoc_body('\n    "save-evpn-mh")\n')

# Hand-written layout: leading ---, aligned values, indented lists
NO_DF = (
    "---\n"
    "# leaf of an ESI-LAG pair\n"
    "h_name:  leaf-07\n"
    "lo_ip:   10.0.0.7/32\n"
    "\n"
    "evpn_mh:\n"
    "  sysmac: 44:38:39:ff:0a:00     # ES system MAC\n"
    "\n"
    "bonds:\n"
    "  bond1:\n"
    "    bond_members:\n"
    "      - swp1\n"
    "    evpn_mh_id: 1\n"
)
WITH_DF = NO_DF.replace(
    "  sysmac: 44:38:39:ff:0a:00     # ES system MAC\n",
    "  sysmac: 44:38:39:ff:0a:00     # ES system MAC\n"
    "  df_preference: 10000          # odd leaf of the pair\n")


class SaveEvpnMhUnsetDfPreferenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        host_vars = self.ansible_dir / "inventory" / "host_vars"
        host_vars.mkdir(parents=True)
        self.host_file = host_vars / "leaf-07.yaml"

    def _text(self):
        return self.host_file.read_text(encoding="utf-8")

    def _save(self, evpn_mh):
        return run_action(SAVE_EVPN_MH_BODY, {"device": "leaf-07", "evpn_mh": evpn_mh}, self.ansible_dir)

    def test_untouched_save_adds_no_df_preference(self):
        self.host_file.write_text(NO_DF, encoding="utf-8")
        result = self._save({"sysmac": "44:38:39:ff:0a:00"})
        self.assertEqual(result, {"success": True, "message": "EVPN Multihoming saved"})
        self.assertNotIn("df_preference", pyyaml.safe_load(self._text())["evpn_mh"])
        self.assertEqual(self._text(), NO_DF)

    def test_sysmac_edit_adds_no_df_preference(self):
        self.host_file.write_text(NO_DF, encoding="utf-8")
        self.assertTrue(self._save({"sysmac": "44:38:39:ff:0a:01"})["success"])
        self.assertEqual(pyyaml.safe_load(self._text())["evpn_mh"], {"sysmac": "44:38:39:ff:0a:01"})
        self.assertIn("# ES system MAC", self._text())

    def test_a_picked_value_is_written(self):
        self.host_file.write_text(NO_DF, encoding="utf-8")
        self.assertTrue(self._save({"sysmac": "44:38:39:ff:0a:00", "df_preference": 40000})["success"])
        self.assertEqual(pyyaml.safe_load(self._text())["evpn_mh"],
                         {"sysmac": "44:38:39:ff:0a:00", "df_preference": 40000})

    def test_request_without_the_key_keeps_a_stored_value(self):
        self.host_file.write_text(WITH_DF, encoding="utf-8")
        self.assertTrue(self._save({"sysmac": "44:38:39:ff:0a:00"})["success"])
        self.assertEqual(self._text(), WITH_DF)

    def test_a_created_block_still_defaults_to_50000(self):
        self.host_file.write_text("---\nh_name:  leaf-07\n", encoding="utf-8")
        self.assertTrue(self._save({"sysmac": "44:38:39:ff:0a:00"})["success"])
        self.assertEqual(pyyaml.safe_load(self._text())["evpn_mh"],
                         {"sysmac": "44:38:39:ff:0a:00", "df_preference": 50000})


if __name__ == "__main__":
    unittest.main()
