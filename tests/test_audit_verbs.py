"""The AI-verb pattern of the audit, on a verb that opens a sentence.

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


class VerbsAtTheStartOfASentence(unittest.TestCase):
    def test_a_capitalised_verb_counts_like_any_other(self):
        scope = patterns()
        verb = re.compile(scope["DENSITY_PATTERNS"]["vocab_verbs"])
        for text in ("Unlock growth.", "Leverage AI.", "Harnessing data, we grew."):
            with self.subTest(text=text):
                self.assertTrue(verb.search(text))
        density = scope["paragraph_density"]
        self.assertEqual(density("Unlock growth. Leverage AI. Empower teams."),
                         density("unlock growth. leverage AI. empower teams."))


if __name__ == "__main__":
    unittest.main()
