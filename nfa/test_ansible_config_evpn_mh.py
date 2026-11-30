#!/usr/bin/env python3
"""save-evpn-mh in fabric-api.sh updates the stored mapping in place.

The form models sysmac and df_preference only. Saving must keep every other
key of evpn_mh and the comments of the block, and an unchanged save must
leave the host file byte-identical.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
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


SAVE_EVPN_MH_BODY = _heredoc_body('    "save-evpn-mh")')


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


FIXTURE = (
    "h_name: leaf-07\n"
    "evpn_mh:\n"
    '  sysmac: "44:38:39:ff:0a:00"   # ES system MAC\n'
    "  startup_delay: 180            # not modelled by the form\n"
    "  df_preference: 10000          # odd leaf of the pair\n"
    "\n"
    "vrfs: {}\n"
)
COMMENTS = ("# ES system MAC", "# not modelled by the form", "# odd leaf of the pair")


class SaveEvpnMhTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        host_vars = self.ansible_dir / "inventory" / "host_vars"
        host_vars.mkdir(parents=True)
        self.host_file = host_vars / "leaf-07.yaml"
        self.host_file.write_text(FIXTURE, encoding="utf-8")

    def _text(self):
        return self.host_file.read_text(encoding="utf-8")

    def _save(self, evpn_mh):
        return run_action(SAVE_EVPN_MH_BODY, {"device": "leaf-07", "evpn_mh": evpn_mh}, self.ansible_dir)

    def test_unchanged_save_leaves_the_file_identical(self):
        result = self._save({"sysmac": "44:38:39:ff:0a:00", "df_preference": 10000})
        self.assertEqual(result, {"success": True, "message": "EVPN Multihoming saved"})
        self.assertEqual(self._text(), FIXTURE)

    def test_change_keeps_other_keys_comments_and_quoting(self):
        result = self._save({"sysmac": "44:38:39:ff:0a:01", "df_preference": 40000})
        self.assertTrue(result.get("success"), result)
        self.assertEqual(pyyaml.safe_load(self._text())["evpn_mh"],
                         {"sysmac": "44:38:39:ff:0a:01", "startup_delay": 180, "df_preference": 40000})
        for comment in COMMENTS:
            self.assertIn(comment, self._text())
        self.assertIn('sysmac: "44:38:39:ff:0a:01"', self._text())

    def test_missing_or_null_evpn_mh_is_created(self):
        self.host_file.write_text("h_name: leaf-07\n", encoding="utf-8")
        self.assertTrue(self._save({"sysmac": "44:38:39:ff:0a:00"})["success"])
        self.assertEqual(pyyaml.safe_load(self._text())["evpn_mh"],
                         {"sysmac": "44:38:39:ff:0a:00", "df_preference": 50000})

        self.host_file.write_text("h_name: leaf-07\nevpn_mh:\n", encoding="utf-8")
        self.assertTrue(self._save({"sysmac": "44:38:39:ff:0a:00", "df_preference": 40000})["success"])
        self.assertEqual(pyyaml.safe_load(self._text())["evpn_mh"],
                         {"sysmac": "44:38:39:ff:0a:00", "df_preference": 40000})

    def test_invalid_df_preference_is_refused_unchanged(self):
        for df_preference in (None, 0, 70000, "auto"):
            with self.subTest(df_preference=df_preference):
                result = self._save({"sysmac": "44:38:39:ff:0a:00", "df_preference": df_preference})
                self.assertEqual(result, {"success": False, "error": "Invalid DF preference (must be 1-65535)"})
                self.assertEqual(self._text(), FIXTURE)


if __name__ == "__main__":
    unittest.main()
