"""The single-hit patterns of the audit, on text with curly apostrophes.

The patterns live in a Markdown code block that the audit runs, so the test
runs the same block, asserts included.
"""
from __future__ import annotations

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOC = ROOT / "skills" / "linkedin-humanizer" / "references" / "audit-ai-tells.md"


def patterns() -> dict:
    code = re.search(r"```python\n(.*?)```", DOC.read_text(encoding="utf-8"), re.S).group(1)
    scope: dict = {}
    exec(compile(code, str(DOC), "exec"), scope)
    return scope


class CurlyApostrophes(unittest.TestCase):
    HITS = {
        "reveal_bridge": "Here's what we learned.",
        "inflated_symbolism": "It's not just speed, it's trust.",
        "neg_parallel": "This isn't about speed, it's about trust.",
        "sincerity_marker": "I'll be honest, this one hurt.",
        "opener_filler": "In today's market, speed wins.",
        "closer_filler": "So, what's your take?",
    }

    def test_a_tell_is_caught_with_either_apostrophe(self):
        ai = patterns()["AI_PATTERNS"]
        for name, text in self.HITS.items():
            for variant in (text, text.replace("'", "\u2019")):
                with self.subTest(pattern=name, text=variant):
                    self.assertTrue(re.search(ai[name], variant))


if __name__ == "__main__":
    unittest.main()
