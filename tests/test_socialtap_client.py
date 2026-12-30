"""Offline tests for SocialTap client behavior.

These protect the client-side contract around validation, caching,
force-refresh, transient HTTP failures, and record normalisation.
No credentials and no real SocialTap network calls are used.
"""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from lib.socialtap_client import SocialTapClient, SocialTapError


def make_client() -> SocialTapClient:
    """Create a SocialTapClient using a temporary test environment variable."""
    with patch.dict(os.environ, {"SOCIALTAP_API_KEY": "test"}):
        return SocialTapClient()


class Validation(unittest.TestCase):
    def test_missing_token_raises(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(SocialTapError):
                SocialTapClient()

    def test_token_is_read_from_environment(self):
        client = make_client()
        self.assertEqual(client.token, "test")

    def test_token_can_be_passed_explicitly(self):
        client = SocialTapClient(token="passed-token")
        self.assertEqual(client.token, "passed-token")


class Normalization(unittest.TestCase):
    """Posts are flattened by ApifyClient._normalize_post (shared contract);
    comments/engagers rows keep their record shape."""

    def setUp(self):
        self.client = make_client()

    @patch.object(SocialTapClient, "_request")
    def test_fetch_post_normalizes_to_the_apify_shape(self, request):
        request.return_value = {
            "post": {
                "text": "post text",
                "url": "https://www.linkedin.com/posts/x",
                "type": "image",
                "urn": {"activity_urn": "123"},
            },
            "author": {"name": "Alice", "headline": "Founder", "profile_url": "http://a"},
            "stats": {"total_reactions": 5, "reactions": {}, "comments": 2, "shares": 1},
            "is_reshared": False,
        }
        post = self.client.fetch_post("https://www.linkedin.com/posts/x")
        self.assertEqual(post["text"], "post text")
        self.assertEqual(post["authorName"], "Alice")
        self.assertTrue(post["urn"])
        self.assertIsInstance(post["numLikes"], int)

    @patch.object(SocialTapClient, "_request")
    def test_private_post_raises(self, request):
        request.return_value = {"post": {}, "author": {}, "stats": {}}
        with self.assertRaises(SocialTapError):
            self.client.fetch_post("https://www.linkedin.com/posts/x")

    @patch.object(SocialTapClient, "_request")
    def test_comments_rows_keep_replies_list(self, request):
        request.return_value = [
            {"comment_id": "1", "text": "a"},
            {"summary": {"total": 0}},
        ]
        rows = self.client.fetch_post_comments(post_id="x")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["comment_id"], "1")
        self.assertEqual(rows[0]["replies"], [])
        self.assertEqual(request.call_count, 1)

    @patch.object(SocialTapClient, "_request")
    def test_profile_comment_shape(self, request):
        request.return_value = [{
            "text": "comment text",
            "commenter": {"name": "Bob"},
            "created_at": {"timestamp": 123, "formatted": "2026-01-01", "relative": "1w"},
            "comment_stats": {"total_reactions": 2},
            "post": {"post_text": "parent", "post_url": "http://p"},
        }]
        rows = self.client.fetch_user_recent_comments(username="bob")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["comment_text"], "comment text")
        self.assertEqual(row["commenter"]["name"], "Bob")
        self.assertTrue(row["post"])

    @patch.object(SocialTapClient, "_request")
    def test_engagers_tagged_by_type(self, request):
        def side_effect(path, params):
            return [{"name": path.split("/")[-1], "type": "likers"}]

        request.side_effect = side_effect
        rows = self.client.fetch_post_engagers(
            post_url="x", max_items=3, types=("likers", "commenters", "reshares")
        )
        self.assertEqual(len(rows), 3)
        self.assertEqual({r["type"] for r in rows}, {"likers"})


class Cache(unittest.TestCase):
    def setUp(self):
        self.client = make_client()
        self.response = {
            "post": {"text": "t", "url": "u", "urn": {"activity_urn": "1"}},
            "author": {"name": "Alice"},
            "stats": {"total_reactions": 1, "reactions": {}, "comments": 1, "shares": 1},
            "is_reshared": False,
        }

    @patch.object(SocialTapClient, "_request")
    def test_second_identical_call_uses_cache(self, request):
        request.return_value = self.response
        first = self.client.fetch_post("u")
        second = self.client.fetch_post("u")
        self.assertEqual(first, second)
        request.assert_called_once()

    @patch.object(SocialTapClient, "_request")
    def test_force_refresh_bypasses_cache(self, request):
        request.return_value = self.response
        self.client.fetch_post("u")
        self.client.fetch_post("u", force_refresh=True)
        self.assertEqual(request.call_count, 2)

    @patch.object(SocialTapClient, "_request")
    def test_cached_result_isolated_from_mutation(self, request):
        request.return_value = self.response
        first = self.client.fetch_post("u")
        first["text"] = "mutation"
        second = self.client.fetch_post("u")
        self.assertEqual(second["text"], "t")
        request.assert_called_once()


class RetryBehaviour(unittest.TestCase):
    def setUp(self):
        self.client = make_client()

    @patch("lib.socialtap_client.time.sleep")
    @patch.object(SocialTapClient, "_request")
    def test_rate_limit_is_retried(self, request, sleep):
        request.side_effect = [
            SocialTapError("HTTP 429: rate limited"),
            self._post_response(),
        ]
        result = self.client.fetch_post("u")
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once()

    @patch.object(SocialTapClient, "_request")
    def test_bad_request_is_not_retried(self, request):
        request.side_effect = SocialTapError("HTTP 400: invalid")
        with self.assertRaises(SocialTapError):
            self.client.fetch_post("u")
        request.assert_called_once()

    @staticmethod
    def _post_response():
        return {
            "post": {"text": "t", "url": "u", "urn": {"activity_urn": "1"}},
            "author": {"name": "Alice"},
            "stats": {"total_reactions": 1, "reactions": {}, "comments": 1, "shares": 1},
            "is_reshared": False,
        }


class Account(unittest.TestCase):
    @patch.object(SocialTapClient, "_request")
    def test_account_queries_get_account_path(self, request):
        request.return_value = {"data": {"name": "me", "email": "me@example.com"}}
        result = self.client.account()
        self.assertEqual(result, {"data": {"name": "me", "email": "me@example.com"}})


if __name__ == "__main__":
    unittest.main()
