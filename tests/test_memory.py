"""The author's memory: where it is, which profile counts, where a new one goes.

A plugin update replaces the bundle's folder, so the one property that matters
is that the user's filled files are read from, and written to, a folder the
update does not touch, while a profile filled in the old place keeps working.
Loads lib/memory.py by path: the package __init__ needs `requests`, this does not.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("bundle_memory_under_test", ROOT / "lib" / "memory.py")
memory = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = memory
_spec.loader.exec_module(memory)

FILLED = "# Voice & Brand Profile\n\n## Status\n\n- filled: yes\n"
BLANK = "# Voice & Brand Profile\n\n## Status\n\n- filled: no\n"


class Lookup(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cwd = self.tmp / "work"
        self.cwd.mkdir()
        patcher = mock.patch.dict(os.environ, {memory.ENV: ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_names_follow_the_platform(self):
        self.assertEqual(memory.DIR_NAME, f"{memory.PLATFORM}-memory")
        self.assertEqual(memory.ENV, f"{memory.PLATFORM.upper()}_MEMORY_DIR")

    def test_working_folder_wins(self):
        (self.cwd / memory.DIR_NAME).mkdir()
        loc = memory.resolve(cwd=self.cwd, plugin_data=str(self.tmp / "pd"))
        self.assertEqual((loc.source, loc.exists), ("workspace", True))

    def test_env_needs_an_absolute_path(self):
        with mock.patch.dict(os.environ, {memory.ENV: "relative/dir"}):
            self.assertNotEqual(memory.resolve(cwd=self.cwd).source, "env")
        with mock.patch.dict(os.environ, {memory.ENV: str(self.tmp / "m")}):
            self.assertEqual(memory.resolve(cwd=self.cwd).source, "env")

    def test_plugin_data_used_unless_literal(self):
        loc = memory.resolve(cwd=self.cwd, plugin_data=str(self.tmp / "pd"))
        self.assertEqual(loc.source, "plugin_data")
        self.assertEqual(loc.path, self.tmp / "pd" / "memory")
        loc = memory.resolve(cwd=self.cwd, plugin_data="${CLAUDE_PLUGIN_DATA}")
        self.assertIn(loc.source, ("new", "clone"))

    def test_chat_mode_without_disk(self):
        if (memory.BUNDLE / ".git").exists() and (memory.BUNDLE / "memory").is_dir():
            self.skipTest("a memory/ folder exists in this clone")
        self.assertEqual(memory.resolve(cwd=self.cwd, chat=True).source, "chat")


class WhichProfileCounts(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bundle = self.tmp / "bundle"
        (self.bundle / "references").mkdir(parents=True)
        self.root = self.tmp / "mem"
        self.root.mkdir()
        patcher = mock.patch.object(memory, "BUNDLE", self.bundle)
        patcher.start()
        self.addCleanup(patcher.stop)

    def put(self, where, text, name="voice-profile.md"):
        (where / name).write_text(text, encoding="utf-8")

    def test_filled_memory_copy_wins(self):
        self.put(self.root, FILLED)
        self.put(self.bundle / "references", FILLED)
        self.assertEqual(memory.voice_profile_path(self.root), self.root / "voice-profile.md")

    def test_old_filled_profile_still_read(self):
        self.put(self.root, BLANK)
        self.put(self.bundle / "references", FILLED)
        self.assertEqual(memory.voice_profile_path(self.root),
                         self.bundle / "references" / "voice-profile.md")

    def test_template_when_nothing_is_filled(self):
        self.put(self.bundle / "references", BLANK)
        self.assertEqual(memory.voice_profile_path(None), self.bundle / "references" / "voice-profile.md")
        self.assertFalse(memory.is_filled(memory.voice_profile_path(None)))

    def test_story_bank_same_rule(self):
        self.put(self.bundle / "references", FILLED, "story-bank.md")
        self.assertEqual(memory.story_bank_path(self.root), self.bundle / "references" / "story-bank.md")

    def test_writes_go_to_memory_never_references(self):
        self.assertEqual(memory.profile_target(self.root), self.root / "voice-profile.md")
        self.assertEqual(memory.story_bank_target(self.root), self.root / "story-bank.md")


class InitAndCli(unittest.TestCase):
    def test_init_copies_template_and_refuses_overwrite(self):
        dest = Path(tempfile.mkdtemp()) / "m"
        memory.init(dest)
        self.assertTrue((dest / "README.md").is_file())
        with self.assertRaises(FileExistsError):
            memory.init(dest)

    def test_cli_runs_without_the_package(self):
        work = Path(tempfile.mkdtemp())
        out = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "memory.py"), "where",
                              "--plugin-data", str(work / "pd"), "--cwd", str(work)],
                             capture_output=True, encoding="utf-8", env={**os.environ, memory.ENV: ""})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn(f"memory: {work / 'pd' / 'memory'}", out.stdout)
        self.assertIn("voice-profile (write): " + str(work / "pd" / "memory" / "voice-profile.md"), out.stdout)

    def test_cli_init_creates_the_folder(self):
        work = Path(tempfile.mkdtemp())
        out = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "memory.py"), "init",
                              "--plugin-data", str(work / "pd"), "--cwd", str(work)],
                             capture_output=True, encoding="utf-8", env={**os.environ, memory.ENV: ""})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue((work / "pd" / "memory" / "README.md").is_file())

    def test_cli_ignores_a_literal_plugin_data(self):
        work = Path(tempfile.mkdtemp())
        out = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "memory.py"), "where",
                              "--plugin-data", "${CLAUDE_PLUGIN_DATA}", "--cwd", str(work)],
                             capture_output=True, encoding="utf-8", env={**os.environ, memory.ENV: ""})
        self.assertNotIn("${", out.stdout.splitlines()[0])


class KeptPrivate(unittest.TestCase):
    def test_memory_folders_are_gitignored(self):
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
        self.assertIn(f"{memory.DIR_NAME}/", ignored)
        self.assertIn("/memory/", ignored)

    def test_codex_package_carries_the_blank_template(self):
        pkg = ROOT / ".codex-marketplace" / ROOT.name / "memory.example"
        if not pkg.parent.is_dir():
            self.skipTest("no Codex package in this checkout")
        for src in (ROOT / "memory.example").rglob("*.md"):
            copy = pkg / src.relative_to(ROOT / "memory.example")
            with self.subTest(file=src.name):
                self.assertTrue(copy.is_file())
                self.assertGreater(copy.stat().st_size, 0)

    def test_yes_gate_is_strict(self):
        self.assertTrue(memory.is_explicit_yes("yes"))
        self.assertTrue(memory.is_explicit_yes("да, P-001", ids=["P-001"]))
        # The first answer learn-from-edits.md offers the author.
        self.assertTrue(memory.is_explicit_yes("yes to all", ids=["P-001", "P-002"]))
        for reply in ("looks good but", "maybe later", "", "yes to most",
                      "yes to all but P-002", "no to all"):
            self.assertFalse(memory.is_explicit_yes(reply), reply)


class SurvivesAnUpdate(unittest.TestCase):
    """Claude Code keeps each plugin version in its own folder, so the profile
    a user filled in place under an earlier release sits next to the running
    one. It must still be read, and nothing new may be created in the bundle."""

    def setUp(self):
        self.cache = Path(tempfile.mkdtemp()) / "plugin"
        self.old = self.cache / "1.0.0"
        self.new = self.cache / "1.0.1"
        for d in (self.old, self.new):
            (d / "references").mkdir(parents=True)
            (d / "references" / "voice-profile.md").write_text(BLANK, encoding="utf-8")
        patcher = mock.patch.object(memory, "BUNDLE", self.new)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_profile_filled_under_an_earlier_version_is_still_read(self):
        (self.old / "references" / "voice-profile.md").write_text(FILLED, encoding="utf-8")
        self.assertEqual(memory.voice_profile_path(None), self.old / "references" / "voice-profile.md")

    def test_memory_copy_still_wins_over_an_old_version(self):
        (self.old / "references" / "voice-profile.md").write_text(FILLED, encoding="utf-8")
        root = Path(tempfile.mkdtemp())
        (root / "voice-profile.md").write_text(FILLED, encoding="utf-8")
        self.assertEqual(memory.voice_profile_path(root), root / "voice-profile.md")

    def test_a_git_clone_does_not_look_at_sibling_folders(self):
        (self.old / "references" / "voice-profile.md").write_text(FILLED, encoding="utf-8")
        (self.new / ".git").mkdir()
        self.assertEqual(memory.voice_profile_path(None), self.new / "references" / "voice-profile.md")

    def test_init_refuses_a_folder_inside_the_installed_bundle(self):
        with self.assertRaises(ValueError):
            memory.init(self.new / f"{memory.DIR_NAME}")
        loc = memory.resolve(cwd=self.new, plugin_data="${CLAUDE_PLUGIN_DATA}")
        self.assertTrue(memory.inside_installed_bundle(loc.path))


class NewFolderIsIgnored(unittest.TestCase):
    def test_init_writes_a_gitignore_that_ignores_everything(self):
        dest = Path(tempfile.mkdtemp()) / "m"
        memory.init(dest)
        self.assertEqual((dest / ".gitignore").read_text(encoding="utf-8").split()[-1], "*")


class CodexPackageTemplates(unittest.TestCase):
    """The package ships what git holds, never a working-tree fill."""

    def _index(self, rel):
        out = subprocess.run(["git", "show", f":{rel}"], cwd=ROOT, capture_output=True, encoding="utf-8")
        return out.stdout if out.returncode == 0 else None

    def test_personal_templates_match_the_index_and_are_blank(self):
        pkg = ROOT / ".codex-marketplace" / ROOT.name / "references"
        if not pkg.is_dir():
            self.skipTest("no Codex package in this checkout")
        for name in ("voice-profile.md", "story-bank.md"):
            src = self._index(f"references/{name}")
            if src is None:
                continue
            with self.subTest(file=name):
                text = (pkg / name).read_text(encoding="utf-8")
                self.assertEqual(text, src)
                self.assertRegex(text, r"(?m)^\s*[-*]?\s*filled:\s*no\b")


if __name__ == "__main__":
    unittest.main()
