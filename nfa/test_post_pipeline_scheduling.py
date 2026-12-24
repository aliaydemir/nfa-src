#!/usr/bin/env python3
"""Regression contracts for post-pipeline scheduling and lock priority."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
ENTRYPOINT = (ROOT / "docker/docker-entrypoint.sh").read_text(encoding="utf-8")
NFA = (ROOT / "bin/nfa").read_text(encoding="utf-8")
AI_ANALYZER = ROOT / "bin/nfa-ai-analyze"
AI_ANALYZER_TEXT = AI_ANALYZER.read_text(encoding="utf-8")


class PostPipelineSchedulingTests(unittest.TestCase):
    def test_scheduled_full_pipeline_waits_for_cache_scan_without_duplicating_full_run(self):
        self.assertIn(
            'echo "$nfa_schedule $user NFA_MONITOR_LOCK_WAIT_SECONDS=300 '
            '/usr/local/bin/nfa"',
            INSTALL,
        )
        self.assertIn(
            "$NFA_CRON nfa NFA_MONITOR_LOCK_WAIT_SECONDS=300 "
            "/usr/local/bin/nfa",
            ENTRYPOINT,
        )
        self.assertIn('flock -w "$LOCK_WAIT_SECONDS" 9', NFA)
        self.assertIn(
            "A newer full monitoring generation completed while this scheduled "
            "run waited",
            NFA,
        )

    def test_scheduled_fabric_scan_yields_lock_priority_for_thirty_seconds(self):
        native = (
            'echo "* * * * * $user /bin/sleep 30 && cd $q_install '
            '&& ./fabric-scan.sh >/dev/null 2>&1"'
        )
        docker = (
            "* * * * * nfa /bin/sleep 30 && cd /home/nfa/nfa "
            "&& ./fabric-scan.sh > /dev/null 2>&1"
        )
        self.assertIn(native, INSTALL)
        self.assertIn(docker, ENTRYPOINT)
        self.assertNotIn(
            'echo "* * * * * $user cd $q_install && ./fabric-scan.sh',
            INSTALL,
        )
        self.assertNotIn(
            "* * * * * nfa cd /home/nfa/nfa && ./fabric-scan.sh",
            ENTRYPOINT,
        )

    def test_fixed_clock_ai_cron_is_replaced_by_post_pipeline_trigger(self):
        self.assertNotIn(
            'echo "7 * * * * $user /usr/local/bin/nfa-ai-analyze"',
            INSTALL,
        )
        self.assertNotIn(
            "7 * * * * nfa /usr/local/bin/nfa-ai-analyze",
            ENTRYPOINT,
        )
        launch = 'nohup "$AI_ANALYZER" --if-due >/dev/null 2>&1 9>&- &'
        self.assertIn(launch, NFA)
        self.assertIn('if [[ $fabric_status -eq 0 && -x "$AI_ANALYZER" ]]', NFA)
        self.assertLess(NFA.index("run_command ./fabric-scan.sh"), NFA.index(launch))
        self.assertLess(
            NFA.index("run_command python3 ./check_alerts.py"),
            NFA.index(launch),
        )
        self.assertIn('data.get("persisted") is True', AI_ANALYZER_TEXT)

    def test_if_due_throttles_attempts_but_manual_cli_can_force_one(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            web = root / "web"
            state.mkdir()
            web.mkdir()
            count = root / "count"
            (web / "ai-api.sh").write_text(
                """#!/bin/bash
printf 'run\\n' >> "$TEST_RUN_COUNT"
printf 'Content-Type: application/json\\n\\n'
printf '{"success":true,"persisted":true}\\n'
""",
                encoding="utf-8",
            )
            environment = dict(os.environ)
            environment.update({
                "AI_PROVIDER": "contract-test",
                "AI_MODEL": "contract-test",
                "AI_STATE_DIR": str(state),
                "WEB_ROOT": str(web),
                "TEST_RUN_COUNT": str(count),
                "NFA_CONFIG_HELPER": str(root / "missing-config-helper"),
                "AI_ANALYSIS_MIN_INTERVAL_SECONDS": "3600",
            })

            first = subprocess.run(
                ["bash", str(AI_ANALYZER), "--if-due"],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            second = subprocess.run(
                ["bash", str(AI_ANALYZER), "--if-due"],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            forced = subprocess.run(
                ["bash", str(AI_ANALYZER)],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            stamp = state / "last-autonomous-attempt"
            stamp_text = stamp.read_text(encoding="utf-8").strip()
            stamp_mode = stamp.stat().st_mode & 0o777
            stamp.unlink()
            (state / "analysis.json").write_text(
                '{"analysis":"recent manual report"}\n', encoding="utf-8"
            )
            after_manual = subprocess.run(
                ["bash", str(AI_ANALYZER), "--if-due"],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(forced.returncode, 0, forced.stderr)
            self.assertEqual(after_manual.returncode, 0, after_manual.stderr)
            self.assertEqual(count.read_text(encoding="utf-8"), "run\nrun\n")
            self.assertRegex(stamp_text, r"^\d+$")
            self.assertEqual(stamp_mode, 0o660)
            self.assertFalse(stamp.exists())

    def test_without_a_key_a_hosted_provider_is_not_asked_and_the_reason_is_kept(self):
        # Every hour the provider answered HTTP 400, and the page showed nothing.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            web = root / "web"
            state.mkdir()
            web.mkdir()
            count = root / "count"
            (web / "ai-api.sh").write_text(
                "#!/bin/bash\nprintf 'run\\n' >> \"$TEST_RUN_COUNT\"\n"
                "printf 'Content-Type: application/json\\n\\n{\"success\":true,\"persisted\":true}\\n'\n",
                encoding="utf-8",
            )

            def run(provider, url="", key=""):
                environment = dict(os.environ, AI_PROVIDER=provider, AI_MODEL="any", AI_API_URL=url,
                                   AI_API_KEY=key, AI_STATE_DIR=str(state), WEB_ROOT=str(web),
                                   TEST_RUN_COUNT=str(count), NFA_CONFIG_HELPER=str(root / "missing-config-helper"))
                count.unlink(missing_ok=True)
                done = subprocess.run(["bash", str(AI_ANALYZER), "--if-due"], env=environment,
                                      capture_output=True, text=True, check=False)
                self.assertEqual(done.returncode, 0, done.stderr)
                return count.exists(), done.stderr

            stamp = state / "last-autonomous-attempt"
            for provider, url in (("nvidia", ""), ("nvidia", "https://inference-api.nvidia.com"),
                                  ("openai", "https://api.openai.com/v1"), ("gemini", "http://proxy.example:8000"),
                                  ("claude", "https://api.anthropic.com/v1")):
                with self.subTest(provider=provider, url=url):
                    asked, errors = run(provider, url)
                    self.assertFalse(asked)
                    self.assertIn("no API key is saved", errors)
                    last = json.loads((state / "last-attempt.json").read_text(encoding="utf-8"))
                    self.assertFalse(last["ok"])
                    self.assertEqual(
                        last["error"],
                        f"no API key is saved for the provider {provider}; add it in the AI settings")
                    self.assertFalse(stamp.exists())
            # An endpoint of the site itself may work without a key.
            for provider, url in (("custom", "http://llm.example:8000/v1"), ("openai", "http://llm.example:8000/v1"),
                                  ("nvidia", "https://nim.example.net")):
                with self.subTest(provider=provider, url=url):
                    self.assertEqual(run(provider, url), (True, ""))
                    stamp.unlink()
            # The first full run after the key is saved starts the analysis.
            self.assertEqual(run("nvidia")[0], False)
            self.assertEqual(run("nvidia", key="saved-key"), (True, ""))
            self.assertTrue(json.loads((state / "last-attempt.json").read_text(encoding="utf-8"))["ok"])


if __name__ == "__main__":
    unittest.main()
