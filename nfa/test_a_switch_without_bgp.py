#!/usr/bin/env python3
"""A switch without BGP answers that it has no neighbors.

FRR says "% BGP instance not found" there, or, with bgpd switched off, nothing
on stdout and exit status 1. Both counted as a failed collection: the BGP
report of a network without BGP was "unavailable", the overall health N/A, and
the summary for Slack was never sent. Beside one switch without BGP the report
of all the others was partial for good.
"""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from bgp_analyzer import BGPAnalyzer  # noqa: E402
from process_bgp_data import bgp_output_is_valid  # noqa: E402

MONITOR = (ROOT / "nfa/monitor.sh").read_text(encoding="utf-8")


class SwitchWithoutBgpTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.analyzer = BGPAnalyzer(str(self.root))

    def ask(self, *, running, daemons):
        """What the scan of such a switch keeps: exit status and text of every BGP command."""
        start = MONITOR.index("        _nfa_bgp_off=false\n")
        block = MONITOR[start:MONITOR.index("            _nfa_bgp_neighbors_status=$?\n        fi\n", start)]
        start = MONITOR.index("            if _nfa_ask_bgp \"\"")
        routes = MONITOR[start:MONITOR.index("            rm -f \"$_evpn_tmp\"", start)].replace("'\\''", "'")
        (self.root / "daemons").write_text(daemons)
        script = f"""
            _nfa_scope_selected() {{ [ "$1" = bgp ]; }}
            _nfa_run_bounded() {{ "$@"; }}
            sudo() {{ "$@"; }}
            pgrep() {{ [ "$*" = "-x bgpd" ] && {'true' if running else 'false'}; }}
            vtysh() {{ {'echo "asked: $2"' if running else 'echo "bgpd is not running" >&2; return 1'}; }}
            _nfa_snapshot_dir={self.root}; _evpn_tmp={self.root}/routes
            {block.replace("/etc/frr/daemons", str(self.root / "daemons"))}
            _nfa_bgp_neighbors_status=$?
            fi
            echo "$_nfa_bgp_status $_nfa_bgp_json_status $_nfa_bgp_neighbors_status"
            cat {self.root}/bgp-summary {self.root}/bgp-summary-json {self.root}/bgp-neighbors
            {routes}"""
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=10)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return result.stdout.splitlines()

    def test_a_daemon_that_is_switched_off_is_an_answer(self):
        said = self.ask(running=False, daemons="zebra=yes\nbgpd=no\nospfd=no\n")
        self.assertEqual(said, ["0 0 0", "% BGP process not configured: bgpd is switched off", "{}", "{}",
                                "__NFA_EVPN_ROUTE_COUNT__:2:0", "__NFA_EVPN_ROUTE_COUNT__:3:0", "__NFA_EVPN_ROUTE_COUNT__:5:0"])
        self.assertTrue(bgp_output_is_valid(self.analyzer, said[1]), said[1])

    def test_a_daemon_that_should_run_is_an_error(self):
        for daemons in ("zebra=yes\nbgpd=yes\n", "#bgpd=no\n", ""):
            with self.subTest(daemons=daemons):
                self.assertEqual(self.ask(running=False, daemons=daemons),
                                 ["1 1 1", "__NFA_COLLECTION_ERROR__:EVPN_ROUTES"])

    def test_a_running_daemon_is_asked_whatever_the_file_says(self):
        for daemons in ("bgpd=yes\n", "bgpd=no\n"):
            with self.subTest(daemons=daemons):
                self.assertEqual(self.ask(running=True, daemons=daemons)[:4], [
                    "0 0 0", "asked: show bgp vrf all sum", "asked: show bgp vrf all summary json",
                    "asked: show bgp vrf all neighbors json"])

    def test_the_words_of_frr_for_no_instance_are_an_answer(self):
        # bgpd/bgp_vty.c, bgp_show_all_instances_summary_vty()
        self.assertTrue(bgp_output_is_valid(self.analyzer, "% BGP instance not found\n"))
        for nothing in ("", "\n", "bgpd is not running\n", "% Unknown command: show bgp vrf all sum\n",
                        "__NFA_COLLECTION_ERROR__:BGP_SUMMARY\n% BGP instance not found\n"):
            with self.subTest(text=nothing):
                self.assertFalse(bgp_output_is_valid(self.analyzer, nothing))


if __name__ == "__main__":
    unittest.main()
