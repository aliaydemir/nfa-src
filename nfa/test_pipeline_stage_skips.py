#!/usr/bin/env python3
"""Stage-skip toggles in bin/nfa (SKIP_ASSETS/LLDP/MONITOR/FABRIC_SCAN/ALERTS).

Static pins lock the gating shape (verbose-only notices, withheld pipeline
identity, stale-marker suppression); functional runs drive the real script
with stub stages through a stub config helper. The pgrep-based
wait_until_not_running loops were removed (the exclusive flock already
serializes collectors and could hang on unrelated processes such as an
editor with assets.sh open), so full-pipeline runs are exercised directly.
"""

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
NFA_BIN = SCRIPT_DIR.parent / "bin" / "nfa"
FABRIC_SCAN = SCRIPT_DIR / "fabric-scan.sh"
SEARCH_API = SCRIPT_DIR.parent / "html" / "search-api.sh"

STAGE_SKIP_KEYS = (
    "SKIP_ASSETS", "SKIP_LLDP", "SKIP_MONITOR", "SKIP_FABRIC_SCAN",
    "SKIP_ALERTS",
)


class StageSkipStaticContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = NFA_BIN.read_text(encoding="utf-8")

    def test_every_stage_flag_is_normalized(self):
        self.assertIn("normalize_bool()", self.source)
        for key in STAGE_SKIP_KEYS:
            self.assertIn(
                f'{key}="$(normalize_bool "${{{key}:-false}}")"', self.source,
                f"{key} must normalize to a strict true/false",
            )

    def test_skip_notices_are_verbose_only(self):
        # The scheduled cron line has no output redirect; unconditional stdout
        # would become recurring cron mail.
        self.assertIn('log_notice() {', self.source)
        self.assertIn('[[ "$QUIET" == "true" ]] || echo "$1"', self.source)
        for key in STAGE_SKIP_KEYS:
            self.assertIn(f"({key}=true)", self.source,
                          f"{key} skip notice missing")
        self.assertNotIn('echo "Asset discovery skipped', self.source.replace(
            'log_notice "Asset discovery skipped', ''))

    def test_pipeline_identity_withheld_when_sources_are_skipped(self):
        # A run that did not refresh assets/LLDP must publish under the
        # incomplete-pipeline contract or the manifest mtime check fails.
        self.assertIn(
            'if [[ "$SKIP_ASSETS" == "true" || "$SKIP_LLDP" == "true" ]]; then',
            self.source,
        )
        self.assertIn("unset NFA_PIPELINE_ID NFA_PIPELINE_STARTED_AT",
                      self.source)

    def test_skip_monitor_suppresses_pre_monitor_stale_marking(self):
        # With the monitor stage skipped the published reports belong to an
        # older generation; an assets/LLDP failure must not stale them.
        self.assertEqual(
            self.source.count(
                'if [[ "$SKIP_MONITOR" != "true" ]]; then'), 4,
            "collecting marker + assets/LLDP failures + raw-inputs invariant",
        )

    def test_skip_fabric_scan_counts_as_success(self):
        self.assertIn('if [[ "$SKIP_FABRIC_SCAN" == "true" ]]; then',
                      self.source)
        self.assertIn("fabric_status=0", self.source)

    def test_skip_alerts_gates_both_alert_invocations(self):
        # Pinned strings stay intact for test_post_pipeline_scheduling.
        pre = self.source.index(
            "run_command python3 ./check_alerts.py --assets-only")
        self.assertIn('if [[ "$SKIP_ALERTS" == "true" ]]; then',
                      self.source[:pre])
        post_gate = self.source.rindex('if [[ "$SKIP_ALERTS" == "true" ]]; then')
        self.assertIn("run_command python3 ./check_alerts.py",
                      self.source[post_gate:])

    def test_pgrep_wait_loops_removed(self):
        # The exclusive flock taken before any stage is the serialization
        # mechanism; a pgrep -f wait under the held lock could only ever
        # match unrelated processes (an editor with assets.sh open) and
        # hang the locked pipeline forever.
        self.assertNotIn("wait_until_not_running", self.source)
        self.assertNotIn("pgrep", self.source)

    def test_fabric_scan_self_gate_with_force_escape(self):
        scan = FABRIC_SCAN.read_text(encoding="utf-8")
        self.assertIn("SKIP_FABRIC_SCAN", scan)
        self.assertIn("NFA_FABRIC_SCAN_FORCE", scan)
        self.assertIn("fabric scan disabled by configuration", scan)
        api = SEARCH_API.read_text(encoding="utf-8")
        self.assertIn("NFA_FABRIC_SCAN_FORCE=1 exec nohup bash", api)


class StageSkipFunctionalTests(unittest.TestCase):
    def _write_stub(self, path, body):
        path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def _make_tree(self, conf_extra):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        nfa_dir = root / "nfa"
        web_root = root / "www"
        witness = root / "witness"
        for directory in (nfa_dir, web_root, witness):
            directory.mkdir()
        helper = root / "nfa-config"
        run_user = os.environ.get("USER", "nobody")
        lines = [
            f"echo 'NFA_DIR={nfa_dir}'",
            f"echo 'NFA_USER={run_user}'",
            f"echo 'WEB_ROOT={web_root}'",
        ] + [f"echo '{line}'" for line in conf_extra]
        self._write_stub(helper, "\n".join(lines) + "\n")
        for stage in ("assets.sh", "check-lldp.sh", "monitor.sh",
                      "fabric-scan.sh"):
            name = stage.replace(".sh", "")
            self._write_stub(
                nfa_dir / stage,
                f"echo \"pipeline_id=$NFA_PIPELINE_ID\" > '{witness}/{name}'\n"
                # A real monitor clears the report-state marker on success.
                + ("rm -f monitor-results/.nfa-stale\n"
                   if stage == "monitor.sh" else ""),
            )
        (nfa_dir / "check_alerts.py").write_text(
            f"open(r'{witness}/alerts', 'a').write('ran\\n')\n",
            encoding="utf-8",
        )
        return root, nfa_dir, witness

    def _run(self, root, nfa_dir, verbose=False, extra_env=None):
        env = dict(os.environ)
        env.update({
            "NFA_CONFIG_HELPER": str(root / "nfa-config"),
            "NFA_MONITOR_LOCK_FILE": str(root / "lock"),
            # Point at a non-executable path so the detached AI launch is
            # skipped deterministically.
            "NFA_AI_ANALYZER": str(root / "missing-analyzer"),
        })
        env.update(extra_env or {})
        args = ["bash", str(NFA_BIN)] + (["-"] if verbose else [])
        return subprocess.run(
            args, cwd=nfa_dir, env=env,
            capture_output=True, text=True, timeout=60,
        )

    def test_predictive_skip_reaches_monitor_from_config_or_environment(self):
        for saved, override in [("true", "false"), ("false", "true")]:
            with self.subTest(saved=saved, override=override):
                root, nfa_dir, witness = self._make_tree([
                    "SKIP_ASSETS=true", "SKIP_LLDP=true", "SKIP_ALERTS=true",
                    "SKIP_FABRIC_SCAN=true", f"SKIP_PREDICTIVE={saved}",
                ])
                self._write_stub(
                    nfa_dir / "monitor.sh",
                    f'echo "$SKIP_PREDICTIVE" > "{witness}/skip"\n'
                    'rm -f monitor-results/.nfa-stale\n')
                result = self._run(root, nfa_dir, extra_env={
                    "WEB_ROOT": str(root / "www"), "SKIP_PREDICTIVE": override})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((witness / "skip").read_text().strip(), "true")

    def test_all_stage_skips_run_touches_nothing_and_exits_zero(self):
        root, nfa_dir, witness = self._make_tree([
            "SKIP_ASSETS=true", "SKIP_LLDP=true", "SKIP_MONITOR=true",
            "SKIP_FABRIC_SCAN=true", "SKIP_ALERTS=true",
        ])
        result = self._run(root, nfa_dir)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "", "quiet run must stay silent")
        self.assertEqual(list(witness.iterdir()), [],
                         "no stage may run when every stage is skipped")
        self.assertFalse(
            (nfa_dir / "monitor-results" / ".nfa-stale").exists(),
            "a fully skipped run must not touch the report-state marker",
        )

    def test_all_stage_skips_verbose_prints_each_notice(self):
        root, nfa_dir, _ = self._make_tree([
            "SKIP_ASSETS=true", "SKIP_LLDP=true", "SKIP_MONITOR=true",
            "SKIP_FABRIC_SCAN=true", "SKIP_ALERTS=true",
        ])
        result = self._run(root, nfa_dir, verbose=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for key in STAGE_SKIP_KEYS:
            self.assertIn(f"({key}=true)", result.stdout)

    def test_monitor_runs_without_pipeline_identity_when_sources_skipped(self):
        root, nfa_dir, witness = self._make_tree([
            "SKIP_ASSETS=true", "SKIP_LLDP=true",
            "SKIP_FABRIC_SCAN=true", "SKIP_ALERTS=true",
        ])
        result = self._run(root, nfa_dir)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((witness / "monitor").read_text(encoding="utf-8"),
                         "pipeline_id=\n",
                         "identity must be withheld for a partial run")
        self.assertFalse((witness / "assets").exists())
        self.assertFalse((witness / "check-lldp").exists())
        self.assertFalse((witness / "alerts").exists())

    def test_full_pipeline_run_executes_every_stage_under_one_identity(self):
        # Previously avoided: assets/check-lldp/fabric-scan sat behind a
        # pgrep-based wait that could hang on unrelated processes. With the
        # wait removed the unskipped pipeline is safe to drive end to end.
        root, nfa_dir, witness = self._make_tree([])
        result = self._run(root, nfa_dir)
        self.assertEqual(result.returncode, 0, result.stderr)
        stamps = {
            name: (witness / name).read_text(encoding="utf-8")
            for name in ("assets", "check-lldp", "monitor", "fabric-scan")
        }
        self.assertEqual(len(set(stamps.values())), 1,
                         "all stages must share one pipeline identity")
        self.assertNotEqual(stamps["monitor"], "pipeline_id=\n",
                            "a full run must carry a pipeline identity")
        self.assertEqual((witness / "alerts").read_text(encoding="utf-8"),
                         "ran\n",
                         "assets-only alert pre-check runs exactly once")
        self.assertFalse(
            (nfa_dir / "monitor-results" / ".nfa-stale").exists(),
            "successful monitor must leave the report state current",
        )


if __name__ == "__main__":
    unittest.main()
