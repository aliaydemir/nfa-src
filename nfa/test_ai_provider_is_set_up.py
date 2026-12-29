#!/usr/bin/env python3
"""Whether somebody has set up an AI provider, for the notice of Ask-AI.

An installation writes "ollama", "llama3.2" and a local address into
/etc/nfa.conf. Only an Ollama that answers there makes that a setting.
"""

import re
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
API = (ROOT / "html" / "ai-api.sh").read_text(encoding="utf-8")
SHIPPED = {"AI_PROVIDER": "ollama", "AI_MODEL": "llama3.2", "OLLAMA_URL": "http://localhost:11434"}


class ProviderIsSetUpTests(unittest.TestCase):
    def asked(self, answers=False, **changes):
        space = {**SHIPPED, **changes}
        exec(re.search(r"^def _provider_is_set_up\(\):\n(?:    .*\n|\n)+", API, re.M)[0], space)
        with mock.patch("urllib.request.urlopen", side_effect=None if answers else ConnectionRefusedError()) as asked:
            return space["_provider_is_set_up"](), asked.call_count

    def test_the_shipped_settings_count_when_an_ollama_answers(self):
        self.assertEqual(self.asked(), (False, 1))
        self.assertEqual(self.asked(OLLAMA_URL="http://localhost:11434/"), (False, 1))
        self.assertEqual(self.asked(answers=True), (True, 1))

    def test_any_other_setting_counts_without_a_question(self):
        for changes in ({"AI_PROVIDER": "openai"}, {"AI_MODEL": "llama3.3"}, {"OLLAMA_URL": "http://192.0.2.9:11434"}):
            self.assertEqual(self.asked(**changes), (True, 0), changes)

    def test_these_are_the_settings_an_installation_writes(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        for name, value in SHIPPED.items():
            self.assertIn(f'_SAVE_{name}="${{{name}:-{value}}}"', installer)
        self.assertIn('"set_up": _provider_is_set_up(),', API)


if __name__ == "__main__":
    unittest.main()
