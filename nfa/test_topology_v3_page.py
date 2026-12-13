#!/usr/bin/env python3
"""Topology 3D (preview), html/topology/v3.html: the fabric of Topology v2 in space.

The page draws what Topology v2 draws, with the same model and the same
structure (v2-layout.js); only where each device stands is its own
(v3-layout.js, tested by test_topology_v3_layout.mjs). It turns, zooms and
answers a click with a device's neighbours and with what the analyses say
about it (v2-details.js, as in Topology v2), flies from problem to problem
and traces the paths between two devices.

These tests keep the page inside the NFA that serves it: it loads its own
four scripts and nothing else, reads the topology and the analysis documents
Topology v2 reads, and only after sign-in. An explicit demo or a local file
draws a made-up fabric and says so. A failed session check never does.
"""

from __future__ import annotations

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "html" / "topology" / "v3.html"
LAYOUT = ROOT / "html" / "topology" / "v3-layout.js"
DETAILS = ROOT / "html" / "topology" / "v2-details.js"
SITE = (ROOT / "etc" / "nginx" / "sites-available" / "nfa").read_text(encoding="utf-8")


class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = PAGE.read_text(encoding="utf-8")
        cls.layout = LAYOUT.read_text(encoding="utf-8")
        cls.details = DETAILS.read_text(encoding="utf-8")

    def test_nothing_is_loaded_from_another_place(self):
        for text in (self.page, self.layout):
            self.assertIsNone(re.search(r"https?://", text))
            self.assertNotIn("@import", text)
            self.assertIsNone(re.search(r"url\(", text))
            self.assertIsNone(re.search(r"\bimport\s*\(", text))
        page = self.page
        self.assertIsNone(re.search(r"""(?:src|href|action)\s*=\s*["']//""", page))
        self.assertEqual(
            re.findall(r"""<script[^>]*\ssrc\s*=\s*["']([^"']+)["']""", page),
            ["/css/auth.js", "v2-layout.js", "v2-details.js", "v3-layout.js"],
        )
        self.assertEqual(re.findall(r"""<link\b[^>]*\shref\s*=\s*["']([^"']+)["']""", page), ["/png/nfa-mark.svg"])
        self.assertIsNone(re.search(r"<(?:img|iframe|audio|video|source|object|embed)\b", page, re.I))

    def test_it_reads_the_topology_and_the_analyses_and_nothing_else(self):
        # Two reads: the topology, and the documents v2-details.js names, the
        # ones Topology v2 reads. Every one of them is a path on this server.
        self.assertEqual(
            re.findall(r"\bfetch\(\s*([^,)]+)", self.page),
            ["'topology.js?_=' + Date.now(", "D.SOURCES[key]"],
        )
        self.assertEqual(self.page.count("fetch("), 2)
        self.assertNotIn("XMLHttpRequest", self.page)
        self.assertNotIn("WebSocket", self.page)
        self.assertNotIn("fetch(", self.layout)
        self.assertNotIn("fetch(", self.details)
        sources = re.search(r"const SOURCES = \{(.*?)\};", self.details, re.S)
        self.assertIsNotNone(sources)
        paths = re.findall(r":\s*'([^']+)'", sources.group(1))
        self.assertGreaterEqual(len(paths), 9)
        for path in paths:
            self.assertRegex(path, r"^/(?!/)[A-Za-z0-9_./?=&-]+$")
        # Each is asked for with the session of this page and never changes anything.
        self.assertIn("fetch(D.SOURCES[key], { credentials: 'same-origin', cache: 'no-cache' })", self.page)
        self.assertNotIn("method:", self.page)

    def test_the_topology_is_read_only_after_sign_in(self):
        start = self.page[self.page.index("// ---------- start ----------"):]
        check = start.index("signedIn = await NFAAuth.checkWithRetry()")
        gate = start.index("if (signedIn) {")
        load = start.index("await load();")
        self.assertLess(check, gate)
        self.assertLess(gate, load)
        self.assertEqual(len(re.findall(r"(?<![A-Za-z])load\(\)", start)), 1)
        self.assertEqual(start.count("setInterval(load, REFRESH_MS)"), 1)
        # ?demo draws the made-up fabric without asking who is there.
        self.assertIn("demo === null && location.protocol !== 'file:'", start)
        self.assertEqual(len(re.findall(r"(?<![A-Za-z])load\(\)", self.page)), 1)

    def test_the_analyses_are_read_only_after_sign_in(self):
        start = self.page[self.page.index("// ---------- start ----------"):]
        gate = start.index("if (signedIn) {")
        leave = start.index("return;", gate)
        first = start.index("loadDetails();")
        self.assertLess(gate, first)
        self.assertLess(first, leave)
        self.assertEqual(self.page.count("loadDetails()"), 1)
        self.assertEqual(self.page.count("setInterval(loadDetails, DETAILS_MS)"), 1)
        self.assertLess(start.index("setInterval(loadDetails, DETAILS_MS)"), leave)
        # A made-up fabric has no analyses: its panel gives no verdict.
        self.assertIn("const detail = S.example ? null : D.device(S.details, n.name, wiringOf(sel.i));", self.page)

    def test_a_finding_links_to_its_page_on_this_server(self):
        pages = re.search(r"const PAGES = \{(.*?)\};", self.details, re.S)
        self.assertIsNotNone(pages)
        for path in re.findall(r":\s*'([^']+)'", pages.group(1)):
            self.assertRegex(path, r"^/(?!/)[A-Za-z0-9_./-]+$")
        self.assertIn("el('a', { href: finding.href, target: '_self' }, finding.text)", self.page)
        # The device page is a path the model has already checked to be local.
        self.assertIn("el('a', { class: 'page', href: info.href, target: '_self' }, 'Open device page')", self.page)

    def test_problems_paths_and_silent_endpoints_come_from_the_layout(self):
        # What is a problem, where the tour stops and how a path runs are
        # decided in v3-layout.js, where the tests can reach them.
        self.assertIn("S.stops = V.stops(S.model, lay);", self.page)
        self.assertIn("V.paths(S.model, S.lay, i, j)", self.page)
        self.assertIn("return { GEO, bezier, layout, adjacency, stops, paths, example };", self.layout)
        self.assertIn("const col = RGB[e.state], kind = e.problem ? 2 : !e.access ? 0 : e.far ? 5 : 1;", self.page)
        self.assertIn("S.prefs.problems && !edges[i].problem ? 3", self.page)
        for text in (self.page,):
            self.assertIsNone(re.search(r"\b(?:stops|paths|domesOf)\s*=\s*\(", text))

    def test_what_is_made_up_is_called_an_example(self):
        start = self.page[self.page.index("// ---------- start ----------"):]
        self.assertLess(start.index("S.example = 'Example fabric';"), start.index("S.data = V.example("))
        self.assertIn("S.example].filter(Boolean).join(' · ')", self.page)
        self.assertIn("return { nodes, links, example: true };", self.layout)

    def test_names_are_written_as_text_never_as_markup(self):
        for word in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "createContextualFragment"):
            self.assertNotIn(word, self.page)

    def test_the_model_and_the_structure_are_topology_v2s(self):
        self.assertIn("S.model = L.buildModel(S.data);", self.page)
        self.assertIn("S.lay = V.layout(S.model, { showEndpoints: S.prefs.endpoints });", self.page)
        self.assertIn("factory(require('./v2-layout.js'))", self.layout)
        self.assertIn("factory(root.TopologyV2Layout)", self.layout)
        self.assertIn("L.structure(model, opt)", self.layout)
        for text in (self.page, self.layout):
            self.assertIsNone(re.search(r"\b(?:buildModel|structure|inferTiers)\s*=", text))

    def test_a_browser_without_webgl2_is_sent_to_topology_v2(self):
        self.assertIn("canvas.getContext('webgl2'", self.page)
        self.assertIn("if (!gl) { say('This view needs WebGL2, which this browser does not offer.', ['v2.html', 'Open Topology v2']); return; }", self.page)

    def test_a_changed_layout_is_fetched_again(self):
        # nginx lets the browser keep the scripts of /topology/ but has it ask
        # each time whether they changed, so a page and its layout never differ.
        block = re.search(r"location ~\* \^/\(\?:([^)]*)\)\.\+\\\.\(\?:([^)]*)\)\$ \{(.*?)\}", SITE, re.S)
        self.assertIsNotNone(block)
        self.assertIn("topology/", block.group(1).split("|"))
        self.assertIn("js", block.group(2).split("|"))
        self.assertIn('add_header Cache-Control "public, no-cache";', block.group(3))


if __name__ == "__main__":
    unittest.main()
