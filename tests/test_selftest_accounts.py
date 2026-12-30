"""A key is only "rejected" when the service said so."""
from __future__ import annotations

import contextlib
import io
import os
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts import selftest  # noqa: E402

KEYS = {"APIFY_TOKEN": "a", "PUBLORA_API_KEY": "b", "PIXFARO_TOKEN": "c"}


class UnverifiedKeys(unittest.TestCase):
    def accounts(self, **get):
        out = io.StringIO()
        with mock.patch.dict(os.environ, KEYS, clear=True), \
                mock.patch("lib._env.load_env"), \
                mock.patch("requests.get", **get), \
                contextlib.redirect_stdout(out):
            phase, live = selftest.phase_accounts(offline=False)
        self.assertFalse(any(live.values()))
        return phase, out.getvalue()

    def test_no_network_does_not_blame_the_keys(self):
        import requests

        phase, out = self.accounts(side_effect=requests.ConnectionError("no route"))
        self.assertNotIn("rejected", out)
        self.assertEqual(out.count("could not be reached (ConnectionError)"), 3)
        self.assertFalse(phase.failed)

    def test_an_outage_fails_without_blaming_the_keys(self):
        phase, out = self.accounts(return_value=mock.Mock(status_code=503))
        self.assertNotIn("rejected", out)
        self.assertEqual(out.count("unexpected HTTP 503"), 3)
        self.assertTrue(phase.failed)

    def test_a_refused_key_is_still_called_rejected(self):
        for status in (401, 403):
            with self.subTest(status=status):
                phase, out = self.accounts(return_value=mock.Mock(status_code=status))
                self.assertEqual(out.count(f"rejected (HTTP {status})"), 3)
                self.assertTrue(phase.failed)


if __name__ == "__main__":
    unittest.main()
