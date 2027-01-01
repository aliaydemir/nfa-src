#!/usr/bin/env python3
"""The views of Cable Check can be read on a phone, and look the same on a desktop.

On a screen of 390 pixels the titles of the BER and Hardware tables stood letter
by letter below each other, and the buttons of Link Flap were outside of it.
"""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
STYLE = (ROOT / "html/css/mobile.css").read_text(encoding="utf-8")
# The view in cable.html -> what writes the page
SOURCES = {
    "/lldp.html": "html/lldp.html",
    "/monitor-results/link-flap-analysis.html": "nfa/link_flap_analyzer.py",
    "/monitor-results/ber-analysis.html": "nfa/ber_analyzer.py",
    "/monitor-results/hardware-analysis.html": "nfa/generate_hardware_html.py",
}


class CableCheckOnAPhoneTests(unittest.TestCase):
    def test_every_view_has_the_rules_for_a_phone(self):
        shell = (ROOT / "html/cable.html").read_text(encoding="utf-8")
        views = re.findall(r"^ +[a-z]+: '(/[^']+)',?$", shell[shell.index("var VIEWS = {"):shell.index("};")], re.M)
        # The matrix has rules of its own in cabling-matrix.css
        self.assertEqual(sorted(views), sorted([*SOURCES, "/matrix.html"]))
        for view, source in SOURCES.items():
            with self.subTest(view=view):
                text = (ROOT / source).read_text(encoding="utf-8")
                self.assertEqual(len(re.findall(r'<link rel="stylesheet"[^>]* href="/css/mobile\.css">', text)), 1)
                self.assertRegex(text, r'\n<body class="cable-view"(?:\{coverage_attrs\})?>\n')

    def test_the_wide_tables_are_named_as_in_the_reports(self):
        for table, source in (("ber-table", "nfa/ber_analyzer.py"), ("hardware-table", "nfa/generate_hardware_html.py")):
            self.assertIn(".cable-view #%s" % table, STYLE)
            self.assertIn('id="%s"' % table, (ROOT / source).read_text(encoding="utf-8"))

    def test_a_desktop_sees_none_of_it(self):
        rules = re.sub(r"/\*.*?\*/", "", STYLE, flags=re.S).strip()
        self.assertTrue(rules.startswith("@media (max-width: 768px) {"))
        depth = 0
        for at, letter in enumerate(rules):
            depth += {"{": 1, "}": -1}.get(letter, 0)
            if letter == "}" and depth == 0:
                self.assertEqual(rules[at + 1:].strip(), "")


class PagesWithAListBesideThemTests(unittest.TestCase):
    """A list of 250 to 350 pixels beside the page left nothing of a phone, and the page did not scroll: "Deploy",
    "Next" in Setup and all of the Command Runner were out of reach."""

    def page(self, name):
        return (ROOT / "html" / name).read_text(encoding="utf-8")

    def test_the_list_goes_on_top(self):
        for name in ("dev-conf.html", "device.html", "fabric-config.html", "fabric-deploy.html", "fabric-migration.html"):
            with self.subTest(name):
                self.assertIn('\n<body class="device-list-page">\n', self.page(name))
        for name, parts in (("console.html", ("wrap", "cr-left", "hdr")), ("commands.html", ("cr-container", "cr-left")),
                            ("setup.html", ("su-wrap", "su-steps", "su-main", "su-panels")), ("search.html", ("global-search-box", "search-buttons"))):
            for part in parts:
                with self.subTest(name, part=part):
                    self.assertIn('class="%s"' % part, self.page(name))
                    self.assertRegex(STYLE, r"\n {4,8}(?:\.wrap )?\.%s(?:,| \{)\n" % part)

    def test_a_table_that_is_wider_than_the_window_can_be_moved(self):
        """Half of a screen cut the last seven columns of Transceivers off, and a phone six of Optical."""
        for name, part in (("html/transceiver.html", "table-container"), ("nfa/optical_analyzer.py", "section-content-table")):
            with self.subTest(name):
                self.assertRegex((ROOT / name).read_text(encoding="utf-8"), r"\n {8}\.%s \{[^}]*overflow-x: auto;" % part)

    def test_the_buttons_of_a_narrow_window_go_into_a_second_line(self):
        for name, part in (("fabric-config.html", "action-buttons"), ("fabric-config.html", "content-header"),
                           ("fabric-deploy.html", "deploy-actions"), ("fabric-migration.html", "panel-header"), ("dev-conf.html", "action-buttons")):
            with self.subTest(name, part=part):
                self.assertRegex(self.page(name), r"\n        \.%s \{[^}]*flex-wrap: wrap;" % part)


if __name__ == "__main__":
    unittest.main()
