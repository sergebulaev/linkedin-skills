"""`check_no_secrets.py` promises to catch a tracked `.env` wherever it sits."""
from __future__ import annotations

import contextlib
import io
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts import check_no_secrets  # noqa: E402


class TrackedEnvFiles(unittest.TestCase):
    def scan(self, rel):
        out = io.StringIO()
        with mock.patch.object(check_no_secrets, "tracked_files", return_value=[rel]), \
                contextlib.redirect_stdout(out):
            return check_no_secrets.main(), out.getvalue()

    def test_an_env_file_is_reported_at_any_depth(self):
        for rel in (".env", ".env.local", "config/.env",
                    "skills/linkedin-humanizer/scripts/.env", "app/.env.production"):
            with self.subTest(path=rel):
                status, out = self.scan(rel)
                self.assertEqual(status, 1)
                self.assertIn(f"{rel}: a .env file is tracked", out)

    def test_the_documented_templates_are_allowed_at_any_depth(self):
        for rel in (".env.example", "app/.env.sample", "app/detectors.env.example"):
            with self.subTest(path=rel):
                self.assertEqual(self.scan(rel)[0], 0)


if __name__ == "__main__":
    unittest.main()
