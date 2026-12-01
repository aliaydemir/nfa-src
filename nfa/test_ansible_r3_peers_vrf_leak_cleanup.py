#!/usr/bin/env python3
"""The leak clean-up of Remove VRF and Delete VRF leaves a bgp_profiles.yaml
that parses.

- a from_vrf list the clean-up empties stays readable when a comment or a
  blank line stood between the key and its only entry, or a comment on the
  key line (wherever the entry starts): it becomes a plain [] next to the key
  and the comment is kept
- a from_vrf list that other places share, through an anchor or a merge key,
  loses the VRF in every one of them and stays shared
- the new content is read back before it replaces the file: content that no
  YAML reader parses is not written, and the answer says the clean-up failed

Made-up names.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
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
    return SCRIPT_TEXT[start:SCRIPT_TEXT.index("'", start)]


def _heredoc_body(marker, opener="python3 << PYTHON\n"):
    """Extract the python heredoc body of a function by its opening line."""
    start = SCRIPT_TEXT.index(opener, SCRIPT_TEXT.index(marker)) + len(opener)
    body = SCRIPT_TEXT[start:SCRIPT_TEXT.index("\nPYTHON\n", start)]
    # Expand the shared defs exactly as the unquoted heredoc would
    body = re.sub(r"^\$(NFA_[A-Z_]+_DEF)$", lambda m: _bash_single_quoted_var(m.group(1)), body, flags=re.M)
    if "$NFA" in body:
        raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


UNASSIGN_VRF_BODY = _heredoc_body("unassign_vrf() {")
DELETE_VRF_GLOBAL_BODY = _heredoc_body("delete_vrf_global() {")

# What ruamel does to a list on a plain remove, in place of the helper that
# keeps an emptied list readable: the write itself has to notice the result
_PLAIN_REMOVE = (
    "_shared_yaml_keep = _yaml_keep\n"
    "def _yaml_keep(_parent, _pkey, _left, _drop_empty=False):\n"
    "    if not isinstance(_parent[_pkey], list):\n"
    "        return _shared_yaml_keep(_parent, _pkey, _left, _drop_empty)\n"
    "    for _item in [_i for _i in _parent[_pkey] if _i not in _left]:\n"
    "        _parent[_pkey].remove(_item)\n\n")


def _with_plain_remove(body):
    # Defined after the shared helpers, so it is the one the action calls
    marker = "\nimport json\n"
    assert body.count(marker) == 1
    return body.replace(marker, "\n" + _PLAIN_REMOVE + "import json\n")


def run_action(body, post_data, ansible_dir):
    """Exec a heredoc body with POST_DATA/ANSIBLE_DIR set; return its JSON."""
    saved = {k: os.environ.get(k) for k in ("POST_DATA", "ANSIBLE_DIR", "NFA_DIR")}
    os.environ["POST_DATA"] = json.dumps(post_data)
    os.environ["ANSIBLE_DIR"] = str(ansible_dir)
    os.environ["NFA_DIR"] = str(ROOT / "nfa")
    stdout = io.StringIO()
    hook = sys.excepthook
    try:
        with contextlib.redirect_stdout(stdout):
            try:
                exec(compile(body, str(SCRIPT_PATH), "exec"), {"__name__": "__main__"})
            except SystemExit:
                pass
    finally:
        sys.excepthook = hook
        for key, val in saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
    return json.loads(stdout.getvalue().strip().splitlines()[-1])


LEAF = "vrfs:\n  default: {}\n  BLUE:\n    l3vni: 4001\n"
HEAD = "bgp_profiles:\n  SHARED:\n    ipv4_unicast_af:\n      route_import:\n"
TAIL = ("        route_map: IMPORT\n  TENANT:\n    ipv4_unicast_af:\n"
        "      redistribute_connected_routes: true\n")
# name -> (the from_vrf block, the comment that has to survive)
ONLY_ENTRY = {
    "comment line above the entry": (
        "        from_vrf:\n          # tenants that leak into shared\n          - BLUE\n",
        "# tenants that leak into shared"),
    "comment on the key line": (
        "        from_vrf:   # tenants that leak into shared\n          - BLUE\n",
        "# tenants that leak into shared"),
    # Where ruamel writes the entries of a list: every file NFA has saved
    "comment on the key line, entry at the column of the key": (
        "        from_vrf:   # tenants that leak into shared\n        - BLUE\n",
        "# tenants that leak into shared"),
    "blank line above the entry": (
        "        from_vrf:\n\n          - BLUE\n", None),
    "comment above, list ends the file": (
        "        from_vrf:\n          # tenants that leak into shared\n          - BLUE\n",
        "# tenants that leak into shared"),
}
ACTIONS = {
    "unassign-vrf": (UNASSIGN_VRF_BODY, {"device": "leaf1", "vrf": "BLUE"},
                     {"success": True, "leaking_removed": True, "remaining_devices": 0}),
    "delete-vrf-global": (DELETE_VRF_GLOBAL_BODY, {"vrf_name": "BLUE"},
                          {"success": True, "devices_updated": ["leaf1"], "leaking_removed": True}),
}
# A from_vrf list that more than one place uses. name -> (bgp_profiles.yaml
# with %s for the entries of the list, the indentation of those entries)
V6_ALIAS = "    ipv6_unicast_af:\n      route_import:\n        from_vrf: *tenants\n        route_map: IMPORT6\n"
SHARED_LISTS = {
    "alias in the ipv6 family": (
        HEAD + "        from_vrf: &tenants\n%s        route_map: IMPORT\n" + V6_ALIAS, 10),
    "alias in another profile": (
        HEAD + "        from_vrf: &tenants\n%s  OTHER:\n    ipv4_unicast_af:\n      route_import:\n"
        "        from_vrf: *tenants\n", 10),
    "anchor outside the profiles": (
        "x_tenants: &tenants\n%s" + HEAD + "        from_vrf: *tenants\n" + V6_ALIAS, 2),
    "merge key": (
        "x_leak: &leak\n  from_vrf:\n%s" + HEAD + "        <<: *leak\n        route_map: IMPORT\n"
        "    ipv6_unicast_af:\n      route_import:\n        <<: *leak\n", 4),
}
# name -> (the entries before, the entries after)
SHARED_ENTRIES = {
    "one of two": (["BLUE", "RED"], ["RED"]),
    "only entry": (["BLUE"], []),
}


def _from_vrf_lists(node):
    """Every from_vrf list of a loaded file, wherever it is."""
    found = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "from_vrf":
                found.append(value)
            found += _from_vrf_lists(value)
    return found


class LeakCleanupTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        self.group_all.mkdir(parents=True)
        self.profiles = self.group_all / "bgp_profiles.yaml"
        self.leaf = self.host_vars / "leaf1.yaml"
        self.leaf.write_text(LEAF)

    def _route_import(self):
        # PyYAML is what Ansible loads group_vars/all with
        loaded = pyyaml.safe_load(self.profiles.read_text())["bgp_profiles"]
        return loaded["SHARED"]["ipv4_unicast_af"]["route_import"]


class EmptiedFromVrfListTest(LeakCleanupTestBase):
    def test_emptied_list_with_a_comment_or_blank_line_still_parses(self):
        for action, (body, post, answer) in ACTIONS.items():
            for name, (block, comment) in ONLY_ENTRY.items():
                with self.subTest(action=action, shape=name):
                    self.leaf.write_text(LEAF)
                    ends_file = name.endswith("ends the file")
                    self.profiles.write_text(HEAD + block + ("" if ends_file else TAIL))
                    result = run_action(body, post, self.ansible_dir)
                    self.assertEqual(result, answer)
                    text = self.profiles.read_text()
                    loaded = pyyaml.safe_load(text)["bgp_profiles"]
                    self.assertEqual(
                        loaded["SHARED"]["ipv4_unicast_af"]["route_import"],
                        {"from_vrf": []} if ends_file else {"from_vrf": [], "route_map": "IMPORT"})
                    if not ends_file:
                        self.assertEqual(loaded["TENANT"],
                                         {"ipv4_unicast_af": {"redistribute_connected_routes": True}})
                    if comment:
                        self.assertIn(comment, text)
                    self.assertNotIn("BLUE", pyyaml.safe_load(self.leaf.read_text())["vrfs"])

    def test_list_is_shortened_then_emptied_under_its_key_line_comment(self):
        # The first removal leaves the other entry where the file has it,
        # indented or at the column of the key; the second one empties the list
        posts = {"unassign-vrf": lambda vrf: {"device": "leaf1", "vrf": vrf},
                 "delete-vrf-global": lambda vrf: {"vrf_name": vrf}}
        for action, (body, _post, answer) in ACTIONS.items():
            for pad in ("          ", "        "):
                with self.subTest(action=action, entries=pad + "- BLUE"):
                    self.leaf.write_text(LEAF + "  RED:\n    l3vni: 4002\n")
                    key = "        from_vrf:   # tenants that leak into shared\n"
                    self.profiles.write_text(HEAD + key + pad + "- BLUE\n" + pad + "- RED\n" + TAIL)
                    self.assertEqual(run_action(body, posts[action]("RED"), self.ansible_dir), answer)
                    self.assertEqual(self.profiles.read_text(), HEAD + key + pad + "- BLUE\n" + TAIL)
                    self.assertEqual(run_action(body, posts[action]("BLUE"), self.ansible_dir), answer)
                    self.assertEqual(
                        self.profiles.read_text(),
                        HEAD + "        from_vrf: [] # tenants that leak into shared\n" + TAIL)

    def test_list_that_keeps_an_entry_keeps_its_comments(self):
        for action, (body, post, answer) in ACTIONS.items():
            with self.subTest(action=action):
                self.leaf.write_text(LEAF)
                self.profiles.write_text(
                    HEAD + "        from_vrf:\n          # tenants that leak into shared\n"
                    "          - BLUE\n          - RED   # stays\n" + TAIL)
                self.assertEqual(run_action(body, post, self.ansible_dir), answer)
                text = self.profiles.read_text()
                self.assertEqual(self._route_import(), {"from_vrf": ["RED"], "route_map": "IMPORT"})
                self.assertIn("# tenants that leak into shared", text)
                self.assertIn("# stays", text)

    def test_every_occurrence_of_the_vrf_leaves_the_list(self):
        # The answer says the references were removed: none may stay behind
        for action, (body, post, answer) in ACTIONS.items():
            with self.subTest(action=action):
                self.leaf.write_text(LEAF)
                self.profiles.write_text(
                    HEAD + "        from_vrf:\n          - BLUE\n          - RED\n          - BLUE\n" + TAIL)
                self.assertEqual(run_action(body, post, self.ansible_dir), answer)
                self.assertEqual(self._route_import()["from_vrf"], ["RED"])

    def test_file_without_the_vrf_is_left_byte_for_byte(self):
        for action, (body, post, answer) in ACTIONS.items():
            with self.subTest(action=action):
                self.leaf.write_text(LEAF)
                before = (HEAD + "        from_vrf:   # tenants that leak into shared\n"
                          "          -   RED\n" + TAIL)
                self.profiles.write_text(before)
                self.assertEqual(run_action(body, post, self.ansible_dir), dict(answer, leaking_removed=False))
                self.assertEqual(self.profiles.read_text(), before)


class SharedFromVrfListTest(LeakCleanupTestBase):
    """A list behind an anchor or a merge key is one list: the VRF leaves
    every place that uses it."""

    def test_vrf_leaves_every_use_and_the_list_stays_shared(self):
        for action, (body, post, answer) in ACTIONS.items():
            for name, (template, indent) in SHARED_LISTS.items():
                for entries, (listed, left) in SHARED_ENTRIES.items():
                    with self.subTest(action=action, shape=name, entries=entries):
                        self.leaf.write_text(LEAF)
                        before = template % "".join(" " * indent + "- " + entry + "\n" for entry in listed)
                        self.profiles.write_text(before)
                        self.assertEqual(run_action(body, post, self.ansible_dir), answer)
                        text = self.profiles.read_text()
                        lists = _from_vrf_lists(pyyaml.safe_load(text))
                        self.assertEqual(len(lists), len(_from_vrf_lists(pyyaml.safe_load(before))))
                        self.assertEqual([found for found in lists if found != left], [])
                        self.assertNotIn("BLUE", text)
                        # Still one list: the anchor and its aliases are kept
                        for mark in ("&", "*"):
                            self.assertEqual(text.count(mark), before.count(mark), text)

    def test_removal_is_reported_only_when_no_use_keeps_the_vrf(self):
        # ruamel cannot write an emptied shared list that has a comment line
        # between its key and its only entry. Whatever the clean-up does with
        # it, the answer may not say removed while a use still names the VRF
        before = (HEAD + "        from_vrf: &tenants\n          # tenants that leak into shared\n"
                  "          - BLUE\n        route_map: IMPORT\n" + V6_ALIAS)
        for action, (body, post, _answer) in ACTIONS.items():
            with self.subTest(action=action):
                self.leaf.write_text(LEAF)
                self.profiles.write_text(before)
                result = run_action(body, post, self.ansible_dir)
                text = self.profiles.read_text()
                if result["leaking_removed"]:
                    self.assertEqual([found for found in _from_vrf_lists(pyyaml.safe_load(text)) if found], [])
                else:
                    self.assertEqual(text, before)
                    self.assertTrue(result.get("leaking_cleanup_failed") or result.get("file_errors"), result)


class LeakCleanupReadBackTest(LeakCleanupTestBase):
    """Content that cannot be read back never replaces bgp_profiles.yaml."""

    BROKEN = HEAD + "        from_vrf:\n          # tenants that leak into shared\n          - BLUE\n" + TAIL

    def test_unassign_vrf_keeps_the_file_and_reports_the_failed_cleanup(self):
        self.profiles.write_text(self.BROKEN)
        result = run_action(_with_plain_remove(UNASSIGN_VRF_BODY),
                            {"device": "leaf1", "vrf": "BLUE"}, self.ansible_dir)
        self.assertEqual(self.profiles.read_text(), self.BROKEN)
        self.assertIs(result["success"], True)
        self.assertIs(result["leaking_removed"], False)
        self.assertIs(result["leaking_cleanup_failed"], True)
        self.assertTrue(result["warning"].startswith("leak cleanup failed: Refusing to write bgp_profiles.yaml"),
                        result["warning"])
        # No staged copy and no journal stay behind
        self.assertEqual(sorted(p.name for p in self.group_all.iterdir()), ["bgp_profiles.yaml"])
        self.assertEqual(sorted(p.name for p in self.ansible_dir.iterdir()), ["inventory"])

    def test_delete_vrf_global_keeps_the_file_and_reports_the_error(self):
        self.profiles.write_text(self.BROKEN)
        result = run_action(_with_plain_remove(DELETE_VRF_GLOBAL_BODY), {"vrf_name": "BLUE"}, self.ansible_dir)
        self.assertEqual(self.profiles.read_text(), self.BROKEN)
        self.assertIs(result["success"], False)
        # Nothing was written, so no removal is reported next to the error
        self.assertIs(result["leaking_removed"], False)
        self.assertEqual(list(result["file_errors"]), ["bgp_profiles.yaml"])
        self.assertTrue(result["file_errors"]["bgp_profiles.yaml"].startswith(
            "Refusing to write bgp_profiles.yaml"), result["file_errors"])
        self.assertEqual(sorted(p.name for p in self.group_all.iterdir()), ["bgp_profiles.yaml"])
        self.assertEqual(sorted(p.name for p in self.ansible_dir.iterdir()), ["inventory"])

    def test_written_file_keeps_mode_and_stays_group_readable(self):
        for action, (body, post, answer) in ACTIONS.items():
            with self.subTest(action=action):
                self.leaf.write_text(LEAF)
                self.profiles.write_text(HEAD + "        from_vrf:\n          - BLUE\n" + TAIL)
                os.chmod(self.profiles, 0o660)
                self.assertEqual(run_action(body, post, self.ansible_dir), answer)
                self.assertEqual(self.profiles.stat().st_mode & 0o777, 0o664)
                self.assertEqual(sorted(p.name for p in self.group_all.iterdir()), ["bgp_profiles.yaml"])


if __name__ == "__main__":
    unittest.main()
