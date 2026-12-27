"""The selftest hands over a platform id to paste. It must not pick the account."""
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


class PlatformIdSuggestion(unittest.TestCase):
    def report(self, *connections):
        def get(url, **kwargs):
            body = {"connections": list(connections)}
            return mock.Mock(status_code=200, json=lambda: body)

        out = io.StringIO()
        with mock.patch.dict(os.environ, {"PUBLORA_API_KEY": "k"}, clear=True), \
                mock.patch("lib._env.load_env"), \
                mock.patch("lib._env.find_unloaded_token_file", return_value=None), \
                mock.patch("requests.get", side_effect=get), \
                contextlib.redirect_stdout(out):
            selftest.phase_accounts(offline=False)
        return out.getvalue()

    def test_every_linkedin_channel_is_offered_when_there_are_several(self):
        out = self.report({"platformId": "linkedin-AAA", "displayName": "Personal"},
                          {"platformId": "linkedin-BBB", "displayName": "Company"},
                          {"platformId": "twitter-CCC", "displayName": "X"})
        self.assertIn("several LinkedIn channels", out)
        self.assertIn("LINKEDIN_PLATFORM_ID=linkedin-AAA  (Personal)", out)
        self.assertIn("LINKEDIN_PLATFORM_ID=linkedin-BBB  (Company)", out)
        self.assertNotIn("twitter-CCC", out)

    def test_a_single_channel_is_still_the_line_to_paste(self):
        out = self.report({"platformId": "linkedin-AAA", "name": "Personal"})
        self.assertIn("LINKEDIN_PLATFORM_ID=linkedin-AAA  (Personal)", out)
        self.assertNotIn("several", out)


if __name__ == "__main__":
    unittest.main()
