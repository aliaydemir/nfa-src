#!/usr/bin/env python3
"""A model that is to be left out is left out in every spelling.

mlxlink can reset the ASIC of some platforms. Setup writes the models that are always left
out as SN2010, and asks for more as "2410": SN2410, or the name on the Assets page, was
saved without a word and compared with a "SN" in front of it. The switch was read.
"""

from pathlib import Path
import shlex
import subprocess
import unittest

SOURCE = (Path(__file__).resolve().parent / "collect-transceiver-fw.sh").read_text(encoding="utf-8")


def part(begin, end):
    return begin + SOURCE.split(begin, 1)[1].split(end, 1)[0]


class SkipModelTests(unittest.TestCase):
    def left_out(self, typed, model):
        """What the server and, where it does not know the model, the switch itself decides."""
        script = (f"TRANSCEIVER_FW_SKIP_MODELS={shlex.quote(typed)}\n" + part('\nTRANSCEIVER_FW_SKIP_MODELS="2010', "# Cumulus Linux 5.11.0")
                  + part("model_matches_skip() {", "\ncollect_fw() {") + "\nskip_model_pattern=$SKIP_MODEL_PATTERN\n"
                  + part("matches_skip_model() {", "\n        model=$(get_model)")
                  + f"\nfor check in model_matches_skip matches_skip_model; do $check {shlex.quote(model)} && echo out || echo read; done")
        answers = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20, check=True).stdout.split()
        self.assertEqual(len(set(answers)), 1, (typed, model, answers))
        return answers[0] == "out"

    def test_every_spelling_of_a_model(self):
        for typed in ("2410", "SN2410", "sn2410", "MSN2410", "MSN2410-CB2F", "SN2700,SN2410", "SN2700, msn2410-cb2fc 3700", "2700\n2410"):
            for model in ("SN2410", "MSN2410-CB2F", "Mellanox SN2410"):
                self.assertTrue(self.left_out(typed, model), (typed, model))
            for model in ("SN2700C", "SN5610", "MSN3420-CB2F"):
                self.assertFalse(self.left_out(typed, model), (typed, model))

    def test_the_four_that_are_always_left_out(self):
        for typed in ("", "SN2410"):
            for model in ("SN2010", "MSN2100-CB2F", "SN2201", "SN2210"):
                self.assertTrue(self.left_out(typed, model), (typed, model))
            self.assertFalse(self.left_out(typed, "SN4600C"))


if __name__ == "__main__":
    unittest.main()
