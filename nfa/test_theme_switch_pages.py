#!/usr/bin/env python3
"""Every page loads the theme, and the shell carries the button for it."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGES = sorted((ROOT / "html").glob("*.html"))
TAG = '<script src="/css/theme.js"></script>'
SHELL = (ROOT / "html" / "index.html").read_text(encoding="utf-8")
SITE = (ROOT / "etc" / "nginx" / "sites-available" / "nfa").read_text(encoding="utf-8")


class ThemeOnEveryPageTests(unittest.TestCase):
    def test_every_page_loads_the_theme_once_in_its_head(self):
        self.assertGreaterEqual(len(PAGES), 30)
        for page in PAGES:
            with self.subTest(page=page.name):
                text = page.read_text(encoding="utf-8")
                self.assertEqual(text.count(TAG), 1)
                # In the head, before anything is drawn: no dark flash.
                self.assertLess(text.index(TAG), text.index("</head>"))

    def test_the_login_page_can_load_it_before_login(self):
        self.assertTrue((ROOT / "html" / "css" / "theme.js").is_file())
        self.assertIn(r"location ~* ^/(?:css/|png/|monaco/|topology/).+\.(?:js|css|", SITE)


class ShellButtonTests(unittest.TestCase):
    def test_button_sits_in_the_footer_left_of_the_sidebar_toggle(self):
        footer = SHELL[SHELL.index('<div class="footer-wrapper">'):SHELL.index('class="mobile-menu-btn"')]
        button = re.search(r'<button class="sidebar-toggle sidebar-toggle-bottom theme-toggle" '
                           r'id="theme-toggle" type="button" onclick="NFATheme\.next\(\)"', footer)
        self.assertIsNotNone(button)
        self.assertLess(footer.index('id="version-display"'), button.start())
        self.assertLess(button.start(), footer.index('onclick="toggleSidebar()"'))

    def test_icon_and_tooltip_follow_the_choice(self):
        self.assertIn("NFATheme.onChange(function (choice) {", SHELL)
        for choice in ("dark", "light", "auto"):
            self.assertRegex(SHELL, r"(?m)^\s+%s: 'M[^']+'," % choice)
        self.assertIn("'Theme: ' + names[choice] + '. Click for ' + following[choice] + '.'", SHELL)


if __name__ == "__main__":
    unittest.main()
