#!/usr/bin/env python3
"""Topology 3D (preview), html/topology/v3.html: the fabric of Topology v2 in space.

The page draws what Topology v2 draws, with the same model and the same
structure (v2-layout.js); only where each device stands is its own
(v3-layout.js, tested by test_topology_v3_layout.mjs). It turns, zooms and
shows a filtered fabric with LLDP and reachability as its health layers.
What the analyses say stands in the panel of a device, each finding with its
report and its own age; none of it reaches the drawing or the problem tour
(test_topology_v3_app.mjs uses the page and checks that).
A failed sign-in never silently switches to the example fabric.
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
        cls.tools = (PAGE.parent / "v3-tools.js").read_text()
        cls.traffic = (PAGE.parent / "v3-traffic.js").read_text()
        cls.layout = LAYOUT.read_text(encoding="utf-8")
        cls.details = DETAILS.read_text(encoding="utf-8")

    def test_nothing_is_loaded_from_another_place(self):
        for text in (self.page, self.layout, self.tools, self.traffic):
            # The SVG namespace passed to createElementNS is never fetched.
            self.assertIsNone(re.search(r"https?://", text.replace("const ns = 'http://www.w3.org/2000/svg';", "")))
            self.assertNotIn("@import", text)
            self.assertIsNone(re.search(r"url\(", text))
            self.assertIsNone(re.search(r"\bimport\s*\(", text))
        page = self.page
        self.assertIsNone(re.search(r"""(?:src|href|action)\s*=\s*["']//""", page))
        self.assertEqual(
            re.findall(r"""<script[^>]*\ssrc\s*=\s*["']([^"']+)["']""", page),
            ["/css/theme.js", "/css/auth.js", "v2-layout.js", "v2-details.js", "map-tools.js", "/css/csv-file.js?v=20261229-1", "map-lists.js",
             "/css/analysis-scope.js?v=20261230-1", "v3-layout.js?v=20261225-1", "v3-tools.js", "v3-traffic.js"],
        )
        self.assertEqual(re.findall(r"""<link\b[^>]*\shref\s*=\s*["']([^"']+)["']""", page), ["/png/nfa-mark.svg"])
        self.assertIsNone(re.search(r"<(?:img|iframe|audio|video|source|object|embed)\b", page, re.I))

    def test_topology_readers_are_local_and_every_document_keeps_its_own_time(self):
        # Three reads: whether the session still is one (map-tools.js names the
        # file), the topology, and the documents v2-details.js names, the ones
        # Topology v2 reads. Every one of them is a path on this server.
        self.assertEqual(
            re.findall(r"\bfetch\(\s*([^,)]+)", self.page),
            ["url", "'topology.js?_=' + Date.now(", "D.SOURCES[key]"],
        )
        self.assertEqual(self.page.count("fetch("), 3)
        shared = (PAGE.parent / "map-tools.js").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"\brequest\(\s*([^,)]+)", shared), ["'/monitor-results/.nfa-current.json'"])
        self.assertIn("await M.collection(async (url) => {", self.page)
        self.assertNotIn("XMLHttpRequest", self.page)
        self.assertNotIn("WebSocket", self.page)
        self.assertNotIn("fetch(", self.layout)
        self.assertNotIn("fetch(", self.tools)
        self.assertIn("const keys = Object.keys(D.SOURCES);", self.page)
        # A device is judged without the wiring: that is what the drawing shows.
        self.assertIn("D.device(S.details, n.name, { unreachable: info.unreachable })", self.page)
        self.assertEqual(self.page.count("D.device("), 1)
        self.assertIn("D.pairs(", self.page)
        self.assertIn("if (!S.signedIn || !S.model) return;", self.page)
        self.assertEqual(self.traffic.count("fetch("), 1)
        self.assertIn("fetch('/fabric-api.sh?action=prometheus-query'", self.traffic)
        self.assertIn("mode: 'same-origin'", self.traffic)
        self.assertNotIn("fetch(", self.details)
        sources = re.search(r"const SOURCES = \{(.*?)\};", self.details, re.S)
        self.assertIsNotNone(sources)
        paths = re.findall(r":\s*'([^']+)'", sources.group(1))
        self.assertGreaterEqual(len(paths), 9)
        for path in paths:
            self.assertRegex(path, r"^/(?!/)[A-Za-z0-9_./?=&-]+$")
        # Each is asked for with the session of this page and never changes anything.
        self.assertIn("fetch(D.SOURCES[key], { credentials: 'same-origin', cache: 'no-cache', signal: request.signal })", self.page)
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

    def test_inventory_is_read_only_after_sign_in(self):
        start = self.page[self.page.index("// ---------- start ----------"):]
        gate = start.index("if (signedIn) {")
        leave = start.index("return;", gate)
        first = start.index("loadDetails();")
        self.assertLess(gate, first)
        self.assertLess(first, leave)
        # And once more, when somebody signed in again while the page was open.
        self.assertEqual(self.page.count("loadDetails()"), 2)
        self.assertIn("if (back && await NFAAuth.check()) loadDetails();", self.page)
        self.assertEqual(self.page.count("setInterval(loadDetails, DETAILS_MS)"), 1)
        self.assertLess(start.index("setInterval(loadDetails, DETAILS_MS)"), leave)
        self.assertIn("S.signedIn = true;", start[gate:leave])

    def test_device_page_is_local(self):
        # The device page is a path the model has already checked to be local.
        self.assertIn("link('Open device page', href,", self.page)
        # Both pages are for administrators only.
        links = self.page[self.page.index("const deviceLinks ="):self.page.index("// ---------- what the analyses say")]
        self.assertLess(links.index("if (!S.signedIn || !NFAAuth.isAdmin()) return links;"), links.index("link('Open device page'"))
        self.assertIn("if (S.managed.has(name) && name !== '__nfa_host__')", links)
        self.assertIn("link('Console', '/console.html?target=' + encodeURIComponent(name)", self.page)

    def test_problems_paths_and_silent_endpoints_come_from_the_layout(self):
        # What is a problem, where the tour stops and how a path runs are
        # decided in v3-layout.js, where the tests can reach them.
        self.assertIn("S.stops = V.stops(S.model, lay, reach());", self.page)
        self.assertIn("T.trace(S.model, S.lay, i, j, S)", self.page)
        self.assertIn("return { GEO, bezier, isProblem, facets, layout, adjacency, stops, paths, example };", self.layout)
        self.assertIn("const kind = e.problem ? 2 : !e.access ? 0 : e.far ? 5 : 1;", self.page)
        self.assertIn("problems && !edges[i].problem ? 3", self.page)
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
        self.assertIn("S.base = V.layout(S.model, { showEndpoints: S.prefs.endpoints });", self.page)
        self.assertIn("factory(require('./v2-layout.js'), () => require('../css/analysis-scope.js'))", self.layout)
        self.assertIn("factory(root.TopologyV2Layout, () => root.NFAAnalysisScope)", self.layout)
        # Resolve tiers from the full graph before applying visibility.
        self.assertIn("L.structure(grouped)", self.layout)
        self.assertIn("opt.showEndpoints !== false", self.layout)
        for text in (self.page, self.layout):
            self.assertIsNone(re.search(r"\b(?:buildModel|structure|inferTiers)\s*=", text))

    def test_a_browser_without_webgl2_is_sent_to_topology_v2(self):
        self.assertIn("canvas.getContext('webgl2'", self.page)
        # With the address of what was asked for (test_topology_v3_app.mjs).
        self.assertIn("const flat = () => ['v2.html' + location.search, 'Open Topology v2'];", self.page)
        self.assertIn("say('This view needs WebGL2, which this browser does not offer.', flat());", self.page)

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
