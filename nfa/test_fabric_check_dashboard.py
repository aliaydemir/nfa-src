#!/usr/bin/env python3
"""The Fabric Check cards of the start page say what the analysis page says.

A check that compared nothing has no result. The analysis page writes N/A for
it; the start page wrote 0 on the card of the same run, which reads as "every
port runs with the MTU of its configuration" on a fabric where not one port
could be compared.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "nfa"))

# Imported as a module: its test classes would run a second time here
import test_new_analysis_pages as page_fixture  # noqa: E402

CARDS = {"LINKS CHECKED": "fc-links", "MTU MISMATCHES": "fc-mtu-mismatch",
         "SPEED MISMATCHES": "fc-speed-mismatch", "CONFIG &ne; RUNNING MTU": "fc-config-mismatch"}

# The start page's own functions and the lines that fill the four cards, on
# the summaries of stdin.
START_PAGE = r"""
const fs = require('fs'), vm = require('vm');
const page = fs.readFileSync('html/start.html', 'utf8');
function slice(from, to) {
    const begin = page.indexOf(from), end = page.indexOf(to, begin);
    if (begin < 0 || end < 0) throw new Error('moved: ' + from);
    return page.slice(begin, end);
}
const source = slice('function dashboardMetric(', 'function duplicateDashboardMetric(') +
    slice('function summaryJsonNumber(', 'async function fetchDashboardSummaryJson(') +
    slice('function updateDashboardCard(', 'function requestDashboardRefresh(') +
    "const fabricCheckData = summaryDataFromDomainJson('fabric-check', payload);" +
    slice("updateDashboardCard('fc-links'", '// Calculate overall network statistics');
console.log(JSON.stringify(JSON.parse(fs.readFileSync(0, 'utf8')).map(payload => {
    const cards = {};
    const classes = () => {
        const set = new Set(['card-as-written']);
        return { set, add: name => { set.delete('card-as-written'); set.add(name); },
            remove: (...names) => names.forEach(name => set.delete(name)) };
    };
    const getElementById = id => {
        const card = { classList: classes() };
        cards[id] = cards[id] || { classList: classes(), closest: () => card, card };
        return cards[id];
    };
    vm.runInNewContext(source, { payload, document: { getElementById } });
    return Object.fromEntries(Object.entries(cards).map(([id, element]) =>
        [id, [[...element.card.classList.set].join(' '), String(element.textContent)]]));
})));
"""


@unittest.skipUnless(shutil.which("node"), "node is needed for the start page")
class FabricCheckCardTests(unittest.TestCase):
    def analyze(self, sidecar, config_lines=""):
        """What the analysis page shows for a fabric, and the summary the start page reads."""
        with tempfile.TemporaryDirectory() as tmp:
            page_fixture.FabricCheckAnalyzerTests()._run(tmp, sidecar, config_lines=config_lines)
            results = Path(tmp) / "monitor-results"
            page = (results / "fabric-check-analysis.html").read_text(encoding="utf-8")
            summary = json.loads((results / "summary" / "fabric-check-summary.json").read_text(encoding="utf-8"))
        cards = {label: [look, value] for look, value, label in re.findall(
            r"<div class='summary-card ([\w-]+)[^>]*><div class='metric'>([^<]*)</div>"
            r"<div class='metric-label'>([^<]*)</div>", page)}
        return {CARDS[label]: cards[label] for label in CARDS}, summary

    def start_page(self, *summaries):
        result = subprocess.run(["node", "-e", START_PAGE], cwd=ROOT, input=json.dumps(summaries),
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    @staticmethod
    def fabric(**ports):
        """One cable between Leaf1 and Spine1 with these attributes at its ends."""
        return {"version": 1, "created": "2026-07-31 09-12-33",
                "neighbors": {"Leaf1": {"swp49": {"device": "Spine1", "port": "swp1"}},
                              "Spine1": {"swp1": {"device": "Leaf1", "port": "swp49"}}},
                "ports": {"Leaf1": {"swp49": {"oper": "UP", **ports["leaf"]}},
                          "Spine1": {"swp1": {"oper": "UP", **ports["spine"]}}}}

    def test_both_pages_show_the_same_cards(self):
        same = {"speed": 400000, "mtu": 9216}
        running = "nv set interface swp49 link mtu %d\n"
        clean, critical = ["card-excellent", "0"], ["card-critical", "1"]
        warning, nothing = ["card-warning", "1"], ["card-info", "N/A"]
        # The checks in the order MTU, speed, configured against running MTU.
        expected = {
            "every value agrees": ((same, same, running % 9216), (clean, clean, clean)),
            "no configuration to compare with": ((same, same, ""), (clean, clean, nothing)),
            "the configuration says something else": ((same, same, running % 9000), (clean, clean, warning)),
            "both ends differ": ((same, {"speed": 100000, "mtu": 1500}, ""), (critical, critical, nothing)),
            "no speed": (({"mtu": 9216}, {"mtu": 9216}, ""), (clean, nothing, nothing)),
            "no values at all": (({}, {}, ""), (nothing, nothing, nothing)),
        }
        analyzed = [self.analyze(self.fabric(leaf=leaf, spine=spine), config)
                    for (leaf, spine, config), _cards in expected.values()]
        shown = self.start_page(*(summary for _cards, summary in analyzed))
        for name, (_fabric, checks), (analysis, _summary), start in zip(
                expected, expected.values(), analyzed, shown):
            with self.subTest(fabric=name):
                self.assertEqual([analysis[card] for card in list(CARDS.values())[1:]], list(checks))
                self.assertEqual({card: start[card] for card in list(CARDS.values())[1:]},
                                 {card: analysis[card] for card in list(CARDS.values())[1:]})
                self.assertEqual(start["fc-links"][1], analysis["fc-links"][1])

    def test_a_summary_without_the_compared_counts_keeps_its_numbers(self):
        _cards, summary = self.analyze(self.fabric(leaf={"mtu": 9216}, spine={"mtu": 1500}))
        for field in ("links_mtu_compared", "links_speed_compared", "ports_config_compared"):
            del summary[field]
        shown = self.start_page(summary, dict(summary, collection_status="unavailable"))
        self.assertEqual([shown[0][card][1] for card in list(CARDS.values())[1:]], ["1", "0", "0"])
        self.assertEqual({tuple(shown[1][card]) for card in list(CARDS.values())[1:]}, {("card-info", "N/A")})


if __name__ == "__main__":
    unittest.main()
