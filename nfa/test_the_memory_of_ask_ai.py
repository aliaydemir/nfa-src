#!/usr/bin/env python3
"""A save of the memory of Ask-AI replaces all facts of the site.

A second tab had added one with "remember:" while the window was open, and it was gone.
"""

import json
import re
import unittest
from pathlib import Path

API = (Path(__file__).resolve().parents[1] / "html/ai-api.sh").read_text(encoding="utf-8")


class Answer(Exception):
    pass


class MemoryTests(unittest.TestCase):
    def save(self, existing, **request):
        """(the answer, the facts afterwards)"""
        facts = list(existing)

        def answer(body):
            raise Answer(body)

        def save_learnings(items):
            facts[:] = items
            return items

        space = {"json": json, "time": __import__("time"), "POST_DATA": json.dumps(request), "save_learnings": save_learnings,
                 "_append_learning_event": lambda event: None, "_locked_learnings_update": lambda change: change(list(facts)),
                 "result_json": answer, "error_json": lambda text: answer({"success": False, "error": text})}
        code = re.search(r"^elif ACTION == 'save-learnings':\n((?:    .*\n|\n)+)", API, re.M)[1]
        with self.assertRaises(Answer) as said:
            exec("if True:\n" + code, space)
        return said.exception.args[0], [fact["text"] for fact in facts]

    def test_a_fact_that_came_meanwhile_is_not_replaced(self):
        had, new = [{"text": "rack 1 is dgx-02", "ts": 1}], {"text": "leaf-07 is in the lab"}
        said, facts = self.save([*had, {"text": "from another tab", "ts": 2}], learnings=[*had, new], read=["rack 1 is dgx-02"])
        self.assertEqual((said["success"], facts), (False, ["rack 1 is dgx-02", "from another tab"]))
        self.assertIn("the memory has changed since this window was opened", said["error"])

    def test_every_other_save_goes_on(self):
        had = [{"text": "rack 1 is dgx-02", "ts": 1}]
        for request in ({"read": ["rack 1 is dgx-02"]}, {}):        # the page, and a program that does not say what it had
            self.assertEqual(self.save(had, learnings=[{"text": "new"}], **request), ({"success": True, "count": 1}, ["new"]))
        self.assertEqual(self.save([], learnings=[{"text": "the first"}], read=[]), ({"success": True, "count": 1}, ["the first"]))


if __name__ == "__main__":
    unittest.main()
