"""`selftest.py --offline` promises never to touch the network."""
from __future__ import annotations

import contextlib
import io
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts import selftest  # noqa: E402


class OfflineStaysOffline(unittest.TestCase):
    def scripts_run(self, *flags):
        """The check scripts a run starts, without starting any of them."""
        started = []

        def run(cmd, **kwargs):
            started.extend(pathlib.Path(str(part)).name for part in cmd)
            return mock.Mock(returncode=0, stdout="", stderr="Ran 1 test")

        with mock.patch.object(sys, "argv", ["selftest.py", *flags]), \
                mock.patch.object(selftest.subprocess, "run", side_effect=run), \
                mock.patch.object(selftest, "phase_install",
                                  return_value=mock.Mock(failed=False)), \
                mock.patch.object(selftest, "phase_accounts",
                                  return_value=(mock.Mock(failed=False), {})), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(selftest.main(), 0)
        return started

    def test_offline_does_not_fetch_the_apify_schemas(self):
        started = self.scripts_run("--offline")
        self.assertNotIn("check_actor_inputs.py", started)
        self.assertIn("check_frontmatter.py", started)

    def test_a_normal_run_still_checks_them(self):
        self.assertIn("check_actor_inputs.py", self.scripts_run())


if __name__ == "__main__":
    unittest.main()
