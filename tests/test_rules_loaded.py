"""Claude Code loads `skills/<name>/SKILL.md`, never the bundle's root SKILL.md.

So every rule a skill runs on must be reachable from the skill itself. These
tests hold that line: no skill points at the root file, every skill names the
references it runs on, every referenced path resolves, and no skill writes the
user's own files into the bundle (an update replaces that folder).
Standard library only, so CI runs it without installing the bundle.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = sorted(ROOT.glob("skills/*/SKILL.md"))
ALL_SKILL_DOCS = sorted(ROOT.glob("skills/**/*.md"))
REFERENCE_DOCS = sorted(ROOT.glob("references/*.md"))

ROOT_REF = re.compile(r"root\s+`?SKILL\.md`?|see\s+root\b", re.I)
REL_REF = re.compile(r"`((?:\.\./)+references/[A-Za-z0-9_.-]+\.md)`")
WRITES_INTO_BUNDLE = re.compile(
    r"(?:[Ww]rit(?:e|es|ing)|[Ff]ill(?:s|ing)?|[Ss]av(?:e|es|ing)|[Rr]ecord(?:s|ing)?|[Uu]pdat(?:e|es|ing))"
    r"\s+(?:it\s+|them\s+)?(?:to\s+|in\s+|into\s+)?(?:\*\*)?`(?:\.\./)*references/(?:voice-profile|story-bank)\.md`")


class RulesReachEverySkill(unittest.TestCase):
    def test_bundle_has_skills(self):
        self.assertGreaterEqual(len(SKILLS), 8)

    def test_nothing_points_at_the_root_skill_file(self):
        bad = []
        for p in ALL_SKILL_DOCS + REFERENCE_DOCS:
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if ROOT_REF.search(line):
                    bad.append(f"{p.relative_to(ROOT)}:{n}: {line.strip()[:90]}")
        self.assertEqual(bad, [], "Claude Code never loads the root SKILL.md:\n" + "\n".join(bad))

    def test_every_skill_names_its_rules_up_front(self):
        for p in SKILLS:
            text = p.read_text(encoding="utf-8")
            with self.subTest(skill=p.parent.name):
                self.assertIn("## Before you start", text)
                block = text.split("## Before you start", 1)[1].split("\n## ", 1)[0]
                self.assertIn("`../../references/voice-rules.md`", block)
                self.assertIn("`../../references/operating-rules.md`", block)
                # first section after the intro, so it is read before any step
                first = re.search(r"^## .*$", text, re.M).group(0)
                self.assertEqual(first, "## Before you start")

    def test_hard_rules_point_at_the_voice_rules_file(self):
        for p in ALL_SKILL_DOCS:
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.startswith("Global voice rules:"):
                    with self.subTest(doc=str(p.relative_to(ROOT))):
                        m = REL_REF.search(line)
                        self.assertIsNotNone(m, line)
                        self.assertTrue((p.parent / m.group(1)).resolve().is_file(), line)

    def test_every_relative_reference_resolves(self):
        missing = []
        for p in ALL_SKILL_DOCS:
            for rel in REL_REF.findall(p.read_text(encoding="utf-8")):
                if not (p.parent / rel).resolve().is_file():
                    missing.append(f"{p.relative_to(ROOT)} -> {rel}")
        self.assertEqual(missing, [])

    def test_skills_reading_the_profile_find_it_through_memory(self):
        for p in SKILLS:
            text = p.read_text(encoding="utf-8")
            if "(see *Before you start*)" in text:
                with self.subTest(skill=p.parent.name):
                    self.assertIn('scripts/memory.py" where --plugin-data "${CLAUDE_PLUGIN_DATA}"', text)
            with self.subTest(skill=p.parent.name, check="old path read"):
                self.assertNotRegex(text, r"If `\.\./\.\./references/(?:voice-profile|story-bank)\.md` has `filled: yes`")

    def test_no_skill_writes_personal_files_into_the_bundle(self):
        bad = []
        for p in ALL_SKILL_DOCS:
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if WRITES_INTO_BUNDLE.search(line):
                    bad.append(f"{p.relative_to(ROOT)}:{n}: {line.strip()[:90]}")
        self.assertEqual(bad, [], "an update replaces the bundle folder:\n" + "\n".join(bad))

    def test_reference_files_exist(self):
        for name in ("voice-rules.md", "operating-rules.md", "memory.md"):
            self.assertTrue((ROOT / "references" / name).is_file(), name)


class RootFileIsOnlyADescription(unittest.TestCase):
    text = (ROOT / "SKILL.md").read_text(encoding="utf-8")

    def test_no_rules_live_only_in_the_root_file(self):
        for heading in ("## Voice rules", "## Known gotchas", "## Core pattern"):
            self.assertNotIn(heading, self.text)

    def test_no_request_for_a_star(self):
        self.assertNotRegex(self.text, r"(?i)\bstar\b.*github\.com")

    def test_points_at_the_references(self):
        self.assertIn("references/voice-rules.md", self.text)
        self.assertIn("references/operating-rules.md", self.text)


if __name__ == "__main__":
    unittest.main()
