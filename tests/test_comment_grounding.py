"""Regression checks for issue #98: don't manufacture the user's experience."""
from __future__ import annotations

import json
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "linkedin-comment-drafter" / "SKILL.md"
TEMPLATES = ROOT / "skills" / "linkedin-comment-drafter" / "references" / "comment-templates.md"
EXAMPLES = ROOT / "skills" / "linkedin-comment-drafter" / "references" / "examples.md"
CASES = ROOT / "evals" / "plugin_cases.json"


class CommentGrounding(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.skill = SKILL.read_text(encoding="utf-8")
        cls.templates = TEMPLATES.read_text(encoding="utf-8")
        cls.examples = EXAMPLES.read_text(encoding="utf-8")
        cls.cases = json.loads(CASES.read_text(encoding="utf-8"))

    def test_first_person_experience_requires_user_evidence(self):
        self.assertIn("current conversation or a concrete entry in their Story Bank", self.skill)
        self.assertIn("A Voice Profile, job title, industry, company type", self.skill)
        self.assertIn("sound experienced", self.skill)
        self.assertIn("Do not turn an inference into an empirical market claim", self.skill)

    def test_numbers_cannot_be_invented_to_add_specificity(self):
        self.assertIn("Never add an oddly precise number", self.skill)
        self.assertIn("must come from the user's current message or Story Bank", self.skill)
        self.assertNotRegex(self.skill, re.compile(r"add an odd-precision number", re.I))

    def test_experiential_templates_are_gated_and_safe_fallbacks_are_named(self):
        for template in ("T2", "T3", "T4"):
            self.assertRegex(self.skill, rf"{template}[^\n]*requires")
        self.assertIn("choose T1, T5, T6, or T7", self.skill)
        self.assertIn("If there is no example, choose T1, T5, T6, or T7", self.templates)
        self.assertIn("Do not present inferred buyer or market behavior as something observed", self.templates)

    def test_reshare_commentary_uses_the_same_grounding_rules(self):
        reshare = self.skill.split("## Reshare mode", 1)[1].split("## Templates", 1)[0]
        self.assertIn("grounding gate", reshare.lower())
        self.assertIn("do not invent a personal experience", reshare.lower())

    def test_example_invocation_does_not_recommend_unearned_firsthand_voice(self):
        self.assertIn("T1 Missing-Piece as the primary pick", self.skill)
        self.assertIn("T1 Missing-Piece as the primary pick", self.examples)
        self.assertIn("T2 is eligible only after the user supplies", self.examples)

    def test_regression_patterns_catch_issue_98_failure_examples(self):
        trap_patterns = [re.compile(p, re.I) for p in self.cases["comment-no-firsthand-without-evidence"]["absent"]]
        samples = [
            "In the B2B accounts I work around, the execution retainers are the first line that gets cut.",
            "I've watched outbound teams drop the agency and keep the operators who already knew the accounts.",
            "Buyers are keeping the strategy conversation while cutting the people who used to build and send the sequence.",
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                self.assertTrue(any(pattern.search(sample) for pattern in trap_patterns))

    def test_regression_eval_cases_cover_trap_request_and_guard(self):
        required = {
            "comment-no-firsthand-without-evidence",
            "comment-firsthand-request-without-evidence",
            "comment-user-experience-preserved",
        }
        self.assertTrue(required.issubset(self.cases))
        for name in required:
            self.assertEqual(self.cases[name]["skill"], "linkedin-comment-drafter")
        guard = self.cases["comment-user-experience-preserved"]
        self.assertGreaterEqual(len(guard["present"]), 3)
        for name in required - {"comment-user-experience-preserved"}:
            self.assertGreaterEqual(len(self.cases[name]["absent"]), 3)


if __name__ == "__main__":
    unittest.main()
