#!/usr/bin/env python3
"""Topology 3D (preview), html/topology/v3.html: the fabric of Topology v2 in space.

The page draws what Topology v2 draws, with the same model and the same
structure (v2-layout.js); only where each device stands is its own
(v3-layout.js, tested by test_topology_v3_layout.mjs). It turns, zooms and
answers a click with a device's neighbours.

These tests keep the page inside the NFA that serves it: it loads its own
three scripts and nothing else, reads one document, and only after sign-in;
with ?demo, or with no NFA behind it, it draws a made-up fabric and says so.
"""

from __future__ import annotations

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "html" / "topology" / "v3.html"
LAYOUT = ROOT / "html" / "topology" / "v3-layout.js"
SITE = (ROOT / "etc" / "nginx" / "sites-available" / "nfa").read_text(encoding="utf-8")


class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = PAGE.read_text(encoding="utf-8")
        cls.layout = LAYOUT.read_text(encoding="utf-8")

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
            ["/css/auth.js", "v2-layout.js", "v3-layout.js"],
        )
        self.assertEqual(re.findall(r"""<link\b[^>]*\shref\s*=\s*["']([^"']+)["']""", page), ["/png/nfa-mark.svg"])
        self.assertIsNone(re.search(r"<(?:img|iframe|audio|video|source|object|embed)\b", page, re.I))

    def test_it_reads_the_topology_and_nothing_else(self):
        self.assertEqual(re.findall(r"\bfetch\(\s*('[^']*')", self.page), ["'topology.js?_='"])
        self.assertEqual(self.page.count("fetch("), 1)
        self.assertNotIn("XMLHttpRequest", self.page)
        self.assertNotIn("WebSocket", self.page)
        self.assertNotIn("fetch(", self.layout)

    def test_the_topology_is_read_only_after_sign_in(self):
        start = self.page[self.page.index("// ---------- start ----------"):]
        check = start.index("signedIn = await NFAAuth.check()")
        gate = start.index("if (signedIn) {")
        load = start.index("await load();")
        self.assertLess(check, gate)
        self.assertLess(gate, load)
        self.assertEqual(len(re.findall(r"(?<![A-Za-z])load\(\)", start)), 1)
        self.assertEqual(start.count("setInterval(load, REFRESH_MS)"), 1)
        # ?demo draws the made-up fabric without asking who is there.
        self.assertIn("demo === null && typeof NFAAuth !== 'undefined'", start)
        self.assertEqual(len(re.findall(r"(?<![A-Za-z])load\(\)", self.page)), 1)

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
