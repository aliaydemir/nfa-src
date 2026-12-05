#!/usr/bin/env python3
"""The 3D film, html/film/pulse.html: one page that needs nothing from outside NFA.

It opens from the About dialog and from the login page. Signed in, it draws
the fabric of the NFA that serves it from three documents NFA already
publishes; signed out it draws an example. Its end card shows the installed
version and leads back to NFA. These tests keep the page self-contained and
keep the URLs it reads together with the nginx locations that serve them.
"""

from __future__ import annotations

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
FILM = ROOT / "html" / "film" / "pulse.html"
INDEX = ROOT / "html" / "index.html"
LOGIN = ROOT / "html" / "login.html"
SITE = (ROOT / "etc" / "nginx" / "sites-available" / "nfa").read_text(encoding="utf-8")

# Everything the film asks of the NFA that serves it.
READS = {
    "/VERSION",
    "/auth-api?action=check",
    "/topology/topology.js?_=",
    "/lldp_results/export_json",
    "/predictive/export_json",
}


class SelfContainedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = FILM.read_text(encoding="utf-8")

    def test_the_film_lives_in_the_web_root(self):
        self.assertTrue(FILM.is_file())
        self.assertFalse((ROOT / "presentation" / "nfa-pulse-3d.html").exists())

    def test_nothing_is_loaded_from_another_place(self):
        page = self.page
        self.assertIsNone(re.search(r"https?://", page))
        self.assertIsNone(re.search(r"""(?:src|href|action)\s*=\s*["']//""", page))
        self.assertIsNone(re.search(r"<script[^>]*\ssrc\s*=", page, re.I))
        self.assertIsNone(re.search(r"<link\b", page, re.I))
        self.assertIsNone(re.search(r"<(?:img|iframe|audio|video|source|object|embed)\b", page, re.I))
        self.assertNotIn("@import", page)
        self.assertIsNone(re.search(r"url\(", page))
        self.assertIsNone(re.search(r"\bimport\s*\(", page))

    def test_it_reads_five_things_of_this_nfa_and_nothing_else(self):
        page = self.page
        self.assertEqual(set(re.findall(r"""fetchWithin\(\s*['"]([^'"]+)['"]""", page)), READS)
        # One fetch, inside fetchWithin, and no other way to the network.
        self.assertEqual(len(re.findall(r"\bfetch\(", page)), 1)
        self.assertIn("credentials: 'same-origin'", page)
        for other in ("XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "localStorage", "document.cookie"):
            with self.subTest(other=other):
                self.assertNotIn(other, page)

    def test_the_fabric_is_read_only_after_sign_in(self):
        body = self.page[self.page.index("async function loadModel()"):self.page.index("async function boot()")]
        check = body.index("/auth-api?action=check")
        self.assertIn("auth.authenticated !== true) return { model: exampleModel()", body)
        for url in ("/topology/topology.js", "/lldp_results/export_json", "/predictive/export_json"):
            with self.subTest(url=url):
                self.assertLess(check, body.index(url))

    def test_nginx_serves_every_url_it_reads(self):
        self.assertIn("location = /auth-api {", SITE)
        self.assertIn("location = /lldp_results/export_json {", SITE)
        self.assertIn("location = /predictive/export_json {", SITE)
        self.assertIn(r"location ~* ^/(?:css/|png/|monaco/|topology/).+\.(?:js|", SITE)
        # The installer and the image put VERSION next to the pages.
        self.assertIn('sudo cp VERSION "$WEB_ROOT/"', (ROOT / "install.sh").read_text(encoding="utf-8"))
        self.assertIn("COPY VERSION /var/www/html/", (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8"))

    def test_the_page_itself_is_not_behind_the_admin_gate(self):
        gate = re.search(r"location ~ \^/\(\?:([a-z|-]+)\)\\\.html\$ \{", SITE)
        self.assertIsNotNone(gate)
        self.assertNotIn("film", gate.group(1).split("|"))
        self.assertNotIn("pulse", gate.group(1).split("|"))

    def test_the_end_card_shows_the_version_and_the_way_back(self):
        page = self.page
        self.assertIn("ver: VERSION ? 'NFA ' + VERSION : ''", page)
        self.assertRegex(page, r'<a id="back" href="/" hidden>Back to NFA</a>')
        # The way back is offered only when an NFA served the page.
        self.assertIn("if (VERSION) $('back').hidden = false;", page)
        self.assertIn("window.opener", page)


class EntryPointTests(unittest.TestCase):
    def test_the_about_dialog_opens_the_film_in_a_window_of_its_own(self):
        index = INDEX.read_text(encoding="utf-8")
        self.assertIn('id="about-film" onclick="openFilm()"', index)
        self.assertIn("window.open('/film/pulse.html', 'nfa-film')", index)
        modal = index[index.index('<div id="about-modal"'):]
        self.assertIn("openFilm()", modal[:modal.index("</div>\n    </div>")])

    def test_the_login_page_links_to_the_film(self):
        login = LOGIN.read_text(encoding="utf-8")
        self.assertIn('<a class="film-link" href="/film/pulse.html" target="_blank" rel="noopener">', login)


if __name__ == "__main__":
    unittest.main()
