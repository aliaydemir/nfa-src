"""What README.md says about the playbook output Fabric Deploy reads.

The page tells the operator of a project without the summary boxes to read
"Playbook output NFA reads" in the README. The section is compared here with
the page and the nightly scan script, so the names it quotes are the names the
code looks for. What the page does with such output is covered by
test_ansible_r2_deploy_results_frontend.mjs.
"""

from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
PAGE = (ROOT / "html" / "fabric-deploy.html").read_text(encoding="utf-8")
CRON = (ROOT / "nfa" / "fabric-scan-cron.sh").read_text(encoding="utf-8")
HEADING = "Playbook output NFA reads"


def section():
    start = README.index(f"\n### {HEADING}\n")
    return README[start:README.index("\n### ", start + 1)]


def flat(text):
    return re.sub(r"\s*\n\s*", " ", text)


class PlaybookOutputGuideTests(unittest.TestCase):
    def test_section_sits_in_the_ansible_chapter_before_fabric_migration(self):
        chapter = README[README.index("\n## [15] Ansible Integration\n"):README.index("\n## [16] ")]
        self.assertLess(chapter.index("\n### Feature Dependencies\n"), chapter.index(f"\n### {HEADING}\n"))
        self.assertLess(chapter.index(f"\n### {HEADING}\n"), chapter.index("\n### Fabric Migration\n"))

    def test_hint_of_the_page_names_the_section(self):
        hint = re.search(r"const SUMMARY_CONTRACT_HINT = (.+?);\n", PAGE, re.S).group(1)
        self.assertIn(f'see "{HEADING}" in the README', hint)

    def test_box_titles_are_the_ones_the_page_looks_for(self):
        text = section()
        for title in ("DEPLOY SUMMARY", "CONFIG DIFF SUMMARY", "FAILED SWITCHES", "UNREACHABLE SWITCHES",
                      "SWITCHES WITHOUT DIFF RESULT", "SWITCHES WITH CHANGES"):
            with self.subTest(title=title):
                self.assertIn(f"`║ {title}: ║`", text)
                self.assertIn(f"'{title}'", PAGE)
        # The form of a title line, as the page matches it.
        self.assertIn("A box title is a line of the form `║ <TITLE>: ║`", flat(text))
        self.assertIn(r"line.trim().match(/^║\s*(.+?):\s*║$/)", PAGE)

    def test_count_lines_are_the_ones_the_page_reads(self):
        text = section()
        for name in ("Deployed", "Failed", "Unreachable", "TOTAL", "With changes", "No diff result"):
            with self.subTest(name=name):
                self.assertIn(f"`{name}: <n>`", text)
                self.assertIn(f"block.counts['{name}']", PAGE)

    def test_callback_settings_that_keep_the_summary_on_its_own_lines(self):
        text = flat(section())
        self.assertIn("set `stdout_callback = debug` or `callback_result_format = yaml` in the project's `ansible.cfg`", text)

    def test_what_the_nightly_scan_needs(self):
        text = flat(section())
        self.assertIn("The nightly `fabric-scan-cron.sh` needs only the `SWITCHES WITH CHANGES` heading and the "
                      "`<host>: <n> changes` lines to mark a device", text)
        self.assertIn('"$line" == *"SWITCHES WITH CHANGES"*', CRON)
        self.assertIn(r"([A-Za-z0-9_.-]+):[[:space:]]*[0-9]+[[:space:]]+change", CRON)
        # The two lists it reads to keep an earlier mark.
        self.assertIn('"$line" == *"UNREACHABLE SWITCHES"* || "$line" == *"SWITCHES WITHOUT DIFF RESULT"*', CRON)


if __name__ == "__main__":
    unittest.main()
