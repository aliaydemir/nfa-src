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

    def ask(self, *, running, daemons, frr="enabled"):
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
            systemctl() {{ [ "$*" = "is-enabled frr" ] && echo {frr}; }}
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

    def test_a_switch_on_which_frr_does_not_run_at_all(self):
        """For layer 2 alone and kept without NVUE: "BGP, Duplicate IP: partial collection coverage" for good."""
        nothing = ["0 0 0", "% BGP process not configured: bgpd is switched off", "{}", "{}",
                   "__NFA_EVPN_ROUTE_COUNT__:2:0", "__NFA_EVPN_ROUTE_COUNT__:3:0", "__NFA_EVPN_ROUTE_COUNT__:5:0"]
        for frr in ("disabled", "masked"):
            self.assertEqual(self.ask(running=False, daemons="bgpd=yes\n", frr=frr), nothing)
            # A daemon that runs all the same is asked
            self.assertEqual(self.ask(running=True, daemons="bgpd=yes\n", frr=frr)[1], "asked: show bgp vrf all sum")
        for frr in ("enabled", "static", "not-found", ""):
            self.assertEqual(self.ask(running=False, daemons="bgpd=yes\n", frr=frr)[0], "1 1 1")

    def test_the_other_questions_to_frr(self):
        def block(start, end):
            at = MONITOR.index(start)
            return MONITOR[at:MONITOR.index(end, at) + len(end)]
        vni = block('        if [ "$_nfa_frr_off" = true ]; then\n            _nfa_evpn_vni_status=0\n', "            _nfa_evpn_vni_status=$?\n        fi\n")
        functions = block("        _dup_run() {\n", "        }\n        echo \"=== DUP VNI MAP ===\"\n").rpartition("        echo")[0]
        calls = [line for line in MONITOR.splitlines() if line.strip().startswith(("_dup_run ", "_dup_filter "))]
        self.assertEqual(len(calls), 6)
        for off, status in (("true", "OK"), ("false", "ERROR")):
            with tempfile.TemporaryDirectory() as folder:
                script = (f"_nfa_frr_off={off}; _nfa_snapshot_dir={folder}; : > {folder}/evpn-vni\n_nfa_scope_selected() {{ [ \"$1\" = bgp ]; }}\n"
                          "_nfa_run_bounded() { \"$@\"; }\nsudo() { \"$@\"; }\nvtysh() { echo 'failed to connect to any daemons' >&2; return 1; }\n"
                          + vni + functions + "\n".join(calls) + f"\necho \"vni $_nfa_evpn_vni_status $(wc -c < {folder}/evpn-vni)\"\n")
                result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20)
            said = result.stdout.splitlines()
            self.assertEqual([line for line in said if "COVERAGE" in line],
                             [f"__NFA_DUP_COVERAGE__:{name}:{status}" for name in ("CONFIG", "SELF", "ARP_DUPLICATES", "MAC_DUPLICATES", "MAC_MOBILITY", "ARP_MOBILITY")])
            self.assertEqual(said[-1].split()[:2], ["vni", "0" if off == "true" else "1"])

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
