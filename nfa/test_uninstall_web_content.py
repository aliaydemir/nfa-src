#!/usr/bin/env python3
"""uninstall.sh removes from the web root everything html/ puts there.

install.sh copies html/* into the web root. The web root can serve other
sites too, so uninstall.sh never deletes it: its step "8. Web content"
removes the files named in WEB_TARGETS and the directories named in WEB_DIRS,
and nothing else. A page or a helper added to html/ and to neither list stays
in the web root after an uninstall. These tests keep the two lists together
with what html/ ships.
"""

from __future__ import annotations

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "html"
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
UNINSTALL = (ROOT / "uninstall.sh").read_text(encoding="utf-8")

# Entries of html/ that an uninstall leaves in the web root on purpose, each
# with the reason. There is none today.
KEPT: dict[str, str] = {}

ENTRY = re.compile(r'"\$WEB_ROOT/([^"/]+)"')


def listed(name):
    """One bash array of uninstall.sh: its names under the web root, and the
    words in it that are not written as "$WEB_ROOT/<name>"."""
    body = re.search(rf"^{name}=\(\n(.*?)^\)$", UNINSTALL, re.S | re.M)
    if body is None:
        raise AssertionError(f"uninstall.sh has no {name}=( ... ) list")
    names, unread = set(), []
    for word in body.group(1).replace("\\\n", "\n").split():
        entry = ENTRY.fullmatch(word)
        if entry:
            names.add(entry.group(1))
        else:
            unread.append(word)
    return names, unread


def shipped():
    """What `cp -r html/*` copies: the top level of html/, without dotfiles."""
    files, dirs = set(), set()
    for path in HTML.iterdir():
        if path.name.startswith("."):
            continue
        (dirs if path.is_dir() else files).add(path.name)
    return files, dirs


class WebContentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.targets, cls.unread_targets = listed("WEB_TARGETS")
        cls.dirs, cls.unread_dirs = listed("WEB_DIRS")
        cls.files, cls.folders = shipped()

    def test_install_copies_the_top_level_of_html(self):
        self.assertIn('sudo cp -r html/* "$WEB_ROOT/"', INSTALL)

    def test_the_lists_are_read_whole(self):
        self.assertEqual(self.unread_targets, [])
        self.assertEqual(self.unread_dirs, [])
        self.assertIn("index.html", self.targets)
        self.assertIn("css", self.dirs)

    def test_every_shipped_file_is_removed(self):
        left = sorted(self.files - self.targets - set(KEPT))
        self.assertEqual(
            left, [],
            "html/ ships these files and uninstall.sh leaves them in the web "
            "root: add them to WEB_TARGETS, or to KEPT here with the reason",
        )

    def test_every_shipped_directory_is_removed(self):
        left = sorted(self.folders - self.dirs - set(KEPT))
        self.assertEqual(
            left, [],
            "html/ ships these directories and uninstall.sh leaves them in "
            "the web root: add them to WEB_DIRS, or to KEPT here with the reason",
        )


if __name__ == "__main__":
    unittest.main()
