#!/usr/bin/env python3
"""Every page loads the theme, and the shell carries the button for it."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGES = sorted([*(ROOT / "html").glob("*.html"), *(ROOT / "html/topology").glob("*.html")])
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


class GeneratedReportTests(unittest.TestCase):
    """A report opened in a tab of its own has no shell around it to turn it over."""

    GENERATORS = ("bgp_analyzer", "ber_analyzer", "generate_hardware_html", "duplicate_analyzer",
                  "optical_analyzer", "link_flap_analyzer", "process_fabric_check_data",
                  "process_evpn_mh_data", "process_config_drift_data", "process_log_data",
                  "process_routes_data", "process_pfc_ecn_data")

    def test_every_report_generator_writes_the_theme_into_its_head(self):
        for name in self.GENERATORS:
            with self.subTest(generator=name):
                source = (ROOT / "nfa" / (name + ".py")).read_text(encoding="utf-8")
                self.assertEqual(source.count(TAG), 1)
                self.assertLess(source.index("<head>"), source.index(TAG))
                self.assertLess(source.index(TAG), source.index("</head>", source.index(TAG)))

    def test_no_generator_with_a_page_of_its_own_is_left_out(self):
        writers = sorted(path.stem for path in (ROOT / "nfa").glob("*.py")
                         if not path.name.startswith("test_")
                         and "<head>" in path.read_text(encoding="utf-8"))
        self.assertEqual(writers, sorted(self.GENERATORS))

    def test_pages_written_by_the_collector_carry_it_too(self):
        monitor = (ROOT / "nfa" / "monitor.sh").read_text(encoding="utf-8")
        self.assertEqual(monitor.count("<head>"), monitor.count(TAG))
        self.assertGreaterEqual(monitor.count(TAG), 9)


class EditorFollowsTheThemeTests(unittest.TestCase):
    EDITOR = (ROOT / "html" / "fabric-editor.html").read_text(encoding="utf-8")

    def test_its_button_changes_the_theme_of_the_whole_ui(self):
        self.assertIn("if (window.NFATheme) NFATheme.set(isDarkTheme ? 'light' : 'dark');", self.EDITOR)
        self.assertIn("NFATheme.onChange(function (choice, shown) { applyEditorTheme(shown !== 'light'); });",
                      self.EDITOR)
        # The choice of the page alone is gone: one theme everywhere.
        self.assertNotIn("editor-theme", self.EDITOR)

    def test_its_own_light_design_is_shown_not_the_dark_one_turned_over(self):
        self.assertRegex(self.EDITOR, r'(?m)^<html[^>]* data-theme-own>$')
        theme = (ROOT / "html" / "css" / "theme.js").read_text(encoding="utf-8")
        # On its own the page is left alone; inside the shell its root turns
        # back what the shell turns over.
        self.assertIn(':not([data-theme-framed]):not([data-theme-own]) { filter: \' + TURN', theme)
        self.assertIn('[data-theme-framed][data-theme-own] { filter: \' + TURN', theme)

    def test_no_other_page_claims_a_light_design(self):
        for page in PAGES:
            if page.name != "fabric-editor.html":
                self.assertNotIn("data-theme-own", page.read_text(encoding="utf-8"), page.name)

class ShellButtonTests(unittest.TestCase):
    def test_button_sits_in_the_footer_left_of_the_sidebar_toggle(self):
        footer = SHELL[SHELL.index('<div class="footer-wrapper">'):SHELL.index('class="mobile-menu-btn"')]
        button = re.search(r'<button class="sidebar-toggle sidebar-toggle-bottom theme-toggle" '
                           r'id="theme-toggle" type="button" onclick="NFATheme\.next\(\)"', footer)
        self.assertIsNotNone(button)
        self.assertLess(footer.index('id="version-display"'), button.start())
        self.assertLess(button.start(), footer.index('onclick="toggleSidebar()"'))

    def test_button_sits_at_the_top_as_well_left_of_the_sidebar_toggle(self):
        # The footer is at the end of a long menu; the pair is at the top too.
        top = SHELL[SHELL.index('<div id="sidebar">'):SHELL.index('<div class="logo-section"')]
        button = re.search(r'<button class="sidebar-toggle theme-toggle theme-toggle-top" '
                           r'id="theme-toggle-top" type="button" onclick="NFATheme\.next\(\)"', top)
        self.assertIsNotNone(button)
        self.assertLess(button.start(), top.index('onclick="toggleSidebar()"'))
        # Beside the toggle (30px wide, 10px from the edge), with the gap of the footer.
        self.assertIn(".theme-toggle-top { right: 46px; margin-right: 0; }", SHELL)
        # The logo starts below the two buttons; a collapsed sidebar and a
        # phone, which show no buttons there, keep the padding they had.
        self.assertRegex(SHELL, r"(?m)^        \.logo-section \{[^}]*padding: 28px 0 10px;")
        self.assertRegex(SHELL, r"#sidebar\.collapsed \.logo-section \{[^}]*padding: 5px 0;")
        phone = SHELL[SHELL.index("@media (max-width: 768px) {"):SHELL.index("</style>")]
        self.assertIn(".sidebar-toggle, .sidebar-toggle-bottom { display: none; }\n"
                      "            .logo-section { padding-top: 10px; }", phone)
        # Stacked in a collapsed sidebar, the buttons keep their height.
        collapsed = re.search(r"#sidebar\.collapsed \.sidebar-toggle \{([^}]*)\}", SHELL).group(1)
        self.assertIn("flex-shrink: 0;", collapsed)

    def test_both_buttons_follow_the_choice(self):
        self.assertEqual(len(re.findall(r'<button class="[^"]*\btheme-toggle\b[^"]*"', SHELL)), 2)
        self.assertIn("document.querySelectorAll('.theme-toggle').forEach(function (button) {", SHELL)
        self.assertIn("button.querySelector('path').setAttribute('d', icons[choice]);", SHELL)
        self.assertNotIn("getElementById('theme-toggle", SHELL)

    def test_icon_and_tooltip_follow_the_choice(self):
        self.assertIn("NFATheme.onChange(function (choice) {", SHELL)
        for choice in ("dark", "light", "auto"):
            self.assertRegex(SHELL, r"(?m)^\s+%s: 'M[^']+'," % choice)
        self.assertIn("'Theme: ' + names[choice] + '. Click for ' + following[choice] + '.'", SHELL)


if __name__ == "__main__":
    unittest.main()
