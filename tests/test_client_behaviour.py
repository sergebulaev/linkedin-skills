"""What the clients do before anything leaves the machine.

`check_actor_inputs.py` proves the payload keys exist in the actor's schema.
These prove the values: clamps applied, budgets split, bad arguments refused,
and the cache keyed on everything that changes the answer.

Offline. The network layer is replaced, so nothing is spent and no key is read.
"""
from __future__ import annotations

import unittest
from collections import OrderedDict
from unittest import mock

from lib.apify_client import ApifyClient, ApifyError

#: Not a credential. A literal beside `token =` reads as one to the
#: plugin scanner, which fails the build on it.
FAKE_TOKEN = "-".join(("test", "token"))


def client_with_spy(rows_per_call=0):
    """An ApifyClient whose actor runs are recorded instead of made."""
    calls = []

    def spy(self, actor_id, payload, *, force_refresh=False):
        calls.append({"actor": actor_id, **payload})
        return [{"name": f"row{i}"} for i in range(rows_per_call)]

    client = ApifyClient.__new__(ApifyClient)        # no token, never constructed
    return client, calls, mock.patch.object(ApifyClient, "_run_sync", spy)


class CommentLimits(unittest.TestCase):
    def test_limit_is_clamped_to_the_actors_maximum(self):
        """The schema caps `limit` at 100. Asking for more used to be sent
        verbatim, which the actor ignored entirely."""
        client, calls, patch = client_with_spy()
        with patch:
            client.fetch_post_comments(post_id="1", max_items=5000)
        self.assertEqual(calls[0]["limit"], 100)

    def test_a_small_limit_is_passed_through(self):
        client, calls, patch = client_with_spy()
        with patch:
            client.fetch_post_comments(post_id="1", max_items=7)
        self.assertEqual(calls[0]["limit"], 7)

    def test_sort_defaults_to_relevance_not_the_actors_default(self):
        """The actor defaults to "most recent", whose newest comments carry no
        reply threads at all on a busy post. Every caller here needs threads."""
        client, calls, patch = client_with_spy()
        with patch:
            client.fetch_post_comments(post_id="1")
        self.assertEqual(calls[0]["sortOrder"], "most relevant")

    def test_an_unknown_sort_is_refused_before_it_is_billed(self):
        client, _, patch = client_with_spy()
        with patch, self.assertRaises(ValueError):
            client.fetch_post_comments(post_id="1", sort_order="newest")

    def test_the_dead_argument_is_accepted_and_not_forwarded(self):
        """`scrape_replies` is not an input of that actor and never was. It stays
        in the signature so existing callers keep working."""
        client, calls, patch = client_with_spy()
        with patch:
            client.fetch_post_comments(post_id="1", scrape_replies=True)
        self.assertNotIn("scrapeReplies", calls[0])

    def test_the_run_summary_row_is_dropped(self):
        """The actor appends {"summary": {...}} to the dataset, and returns it
        alone when a post has no comments. Callers must never see it."""
        def spy(self, actor_id, payload, *, force_refresh=False):
            return [{"summary": {"total": 0}}, {"text": "a real comment"}]

        client = ApifyClient.__new__(ApifyClient)
        with mock.patch.object(ApifyClient, "_run_sync", spy):
            rows = client.fetch_post_comments(post_id="1")
        self.assertEqual(rows, [{"text": "a real comment"}])


class EngagerBudget(unittest.TestCase):
    def test_both_audiences_are_asked_for_by_default(self):
        """`type` is required and defaults to likers, so omitting it returned
        likers only while the skill promised commenters too."""
        client, calls, patch = client_with_spy()
        with patch:
            client.fetch_post_engagers(post_url="u")
        self.assertEqual([c["type"] for c in calls], ["likers", "commenters"])

    def test_the_budget_is_split_not_multiplied(self):
        """max_items is the total across audiences, so asking for both costs the
        same as asking for one. The skill's cost table depends on this."""
        client, calls, patch = client_with_spy(rows_per_call=50)
        with patch:
            rows = client.fetch_post_engagers(post_url="u", max_items=100)
        self.assertEqual([c["resultsLimit"] for c in calls], [50, 50])
        self.assertEqual(len(rows), 100)

    def test_the_total_is_never_exceeded(self):
        client, _, patch = client_with_spy(rows_per_call=40)
        with patch:
            rows = client.fetch_post_engagers(post_url="u", max_items=9)
        self.assertLessEqual(len(rows), 9)

    def test_each_row_is_stamped_with_its_audience(self):
        client, _, patch = client_with_spy(rows_per_call=2)
        with patch:
            rows = client.fetch_post_engagers(post_url="u", max_items=4)
        self.assertEqual({r["type"] for r in rows}, {"likers", "commenters"})

    def test_cached_rows_are_not_mutated(self):
        """Rows come out of an LRU cache. Stamping `type` onto them in place
        would poison the cache for the other audience."""
        shared = [{"name": "x"}]

        def spy(self, actor_id, payload, *, force_refresh=False):
            return shared

        client = ApifyClient.__new__(ApifyClient)
        with mock.patch.object(ApifyClient, "_run_sync", spy):
            client.fetch_post_engagers(post_url="u", max_items=4)
        self.assertEqual(shared, [{"name": "x"}], "the cached row was written to")

    def test_an_unknown_audience_is_refused(self):
        client, _, patch = client_with_spy()
        for bad in ((), ("likes",), ("likers", "typo")):
            with self.subTest(types=bad), patch, self.assertRaises(ValueError):
                client.fetch_post_engagers(post_url="u", types=bad)

    def test_zero_budget_is_refused_before_any_actor_run(self):
        client, calls, patch = client_with_spy()
        with patch, self.assertRaises(ValueError):
            client.fetch_post_engagers(post_url="u", max_items=0)
        self.assertEqual(calls, [])


class ProfileCommentLimits(unittest.TestCase):
    def test_limit_is_clamped_to_the_schema_maximum(self):
        client, calls, patch = client_with_spy()
        with patch:
            client.fetch_user_recent_comments(username="someone", result_limit=99999)
        self.assertEqual(calls[0]["limit"], 3000)

    def test_the_username_is_sent_as_a_list(self):
        """The actor takes `usernames`, plural. The singular form was ignored."""
        client, calls, patch = client_with_spy()
        with patch:
            client.fetch_user_recent_comments(username="someone")
        self.assertEqual(calls[0]["usernames"], ["someone"])


class BackendDispatch(unittest.TestCase):
    """Which layer answers, given what is configured. No key means manual, and
    manual must still produce something the user can act on."""

    def test_no_credentials_means_manual_everywhere(self):
        from lib import backend_selector

        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(backend_selector.active_backend(), "manual")
            self.assertEqual(backend_selector.image_backend(), "manual")

    def test_a_custom_poster_takes_over_from_manual(self):
        from lib import backend_selector

        with mock.patch.dict("os.environ", {"LINKEDIN_SKILLS_CUSTOM_POSTER": "/bin/true"}, clear=True):
            self.assertEqual(backend_selector.active_backend(), "diy")

    def test_publora_needs_both_halves(self):
        """A key with no platform id looks exactly like no Publora at all, which
        is why the manual message names the half that is missing."""
        from lib import backend_selector

        with mock.patch.dict("os.environ", {"PUBLORA_API_KEY": "k"}, clear=True):
            self.assertNotEqual(backend_selector.active_backend(), "publora")

    def test_the_manual_message_tells_the_user_what_to_do(self):
        from lib import backend_selector

        with mock.patch.dict("os.environ", {}, clear=True):
            message = backend_selector.manual_mode_message(
                "post", "a drafted post", "https://www.linkedin.com/post/new/"
            )
        self.assertTrue(message.strip(), "manual mode said nothing at all")
        self.assertIn("publora", message.lower(), "manual mode does not mention the write layer")


if __name__ == "__main__":
    unittest.main()


class DeleteGuard(unittest.TestCase):
    """Publora's endpoint applies no status guard, so the client applies one.

    Deleting a group whose content is already live wipes the record, the media
    and the stats of a post that stays up on LinkedIn. The dashboard refuses it;
    the public API does not (publora/publora.com#478).
    """

    def client(self, status):
        from lib.publora_client import PubloraClient

        client = PubloraClient.__new__(PubloraClient)
        client.get_post = lambda *, post_group_id: {"postGroup": {"status": status}}
        client.BASE_URL = "https://example.invalid"
        client.timeout = 1
        return client

    def test_a_published_group_is_refused(self):
        from lib.publora_client import PubloraError

        for status in ("published", "partially_published"):
            with self.subTest(status=status), self.assertRaises(PubloraError) as caught:
                self.client(status).delete_post(post_group_id="abc")
            self.assertIn(status, str(caught.exception))
            self.assertIn("LinkedIn", str(caught.exception), "the refusal must say what to do instead")

    def test_a_draft_is_deleted(self):
        client = self.client("draft")
        sent = {}

        def record(url, **kwargs):
            sent["url"] = url
            return mock.Mock(status_code=200, json=lambda: {"success": True})

        client._session = mock.Mock()
        client._session.delete.side_effect = record
        self.assertEqual(client.delete_post(post_group_id="abc"), {"success": True})
        self.assertIn("/delete-post/abc", sent["url"])

    def test_the_guard_can_be_overridden_deliberately(self):
        """Dropping the record of a live post is sometimes what you mean. It
        just must not be the default."""
        client = self.client("published")
        client._session = mock.Mock()
        client._session.delete.return_value = mock.Mock(status_code=200, json=lambda: {"success": True})
        self.assertEqual(client.delete_post(post_group_id="abc", allow_live=True), {"success": True})


class PlatformIdResolution(unittest.TestCase):
    """The second Publora secret, derived rather than demanded.

    A key with no platform id behaves exactly like no key at all, and the id
    lives in a different corner of the dashboard from the key. It is derivable,
    so the bundle asks the API instead of asking the user.
    """

    def client(self, connections):
        from lib.publora_client import PubloraClient

        client = PubloraClient.__new__(PubloraClient)
        client.list_platform_connections = lambda: connections
        return client

    def test_one_linkedin_channel_resolves(self):
        resolved = self.client([
            {"platformId": "instagram-123"},
            {"platformId": "linkedin-abc"},
        ]).resolve_linkedin_platform_id()
        self.assertEqual(resolved, "linkedin-abc")

    def test_several_linkedin_channels_refuse_to_guess(self):
        """Picking one would publish to the wrong account. Ask instead."""
        resolved = self.client([
            {"platformId": "linkedin-abc"},
            {"platformId": "linkedin-xyz"},
        ]).resolve_linkedin_platform_id()
        self.assertIsNone(resolved)

    def test_no_linkedin_channel_resolves_to_nothing(self):
        self.assertIsNone(self.client([{"platformId": "threads-1"}]).resolve_linkedin_platform_id())

    def test_other_platforms_are_never_mistaken_for_linkedin(self):
        """A prefix match, not a substring one: `mylinkedin-` is not LinkedIn."""
        self.assertIsNone(self.client([{"platformId": "mylinkedin-abc"}]).resolve_linkedin_platform_id())


class ReshareParentResolution(unittest.TestCase):
    """Resolve the share/ugcPost URN required by the reshare API."""

    def test_share_urn_is_preferred(self):
        from lib.backend_selector import resolve_reshare_parent

        post = {
            "shareUrn": "urn:li:ugcPost:999",
            "urn": "urn:li:activity:123",
        }

        self.assertEqual(
            resolve_reshare_parent(post),
            "urn:li:ugcPost:999",
        )

    def test_share_urn_is_used_unchanged(self):
        from lib.backend_selector import resolve_reshare_parent

        post = {
            "shareUrn": "urn:li:share:999",
        }

        self.assertEqual(
            resolve_reshare_parent(post),
            "urn:li:share:999",
        )

    def test_ugc_post_urn_is_used_when_share_urn_is_missing(self):
        from lib.backend_selector import resolve_reshare_parent

        post = {
            "urn": "urn:li:ugcPost:999",
        }

        self.assertEqual(
            resolve_reshare_parent(post),
            "urn:li:ugcPost:999",
        )

    def test_share_urn_is_used_when_it_is_the_primary_urn(self):
        from lib.backend_selector import resolve_reshare_parent

        post = {
            "urn": "urn:li:share:999",
        }

        self.assertEqual(
            resolve_reshare_parent(post),
            "urn:li:share:999",
        )

    def test_activity_urn_is_only_a_fallback(self):
        from lib.backend_selector import resolve_reshare_parent

        post = {
            "urn": "urn:li:activity:123",
        }

        self.assertEqual(
            resolve_reshare_parent(post),
            "urn:li:share:123",
        )

    def test_unusable_post_returns_none(self):
        from lib.backend_selector import resolve_reshare_parent

        for post in (
            {},
            {"urn": "urn:li:comment:123"},
        ):
            with self.subTest(post=post):
                self.assertIsNone(resolve_reshare_parent(post))

class UnpublishLimits(unittest.TestCase):
    """`unpublish` cancels what has not gone out. It cannot take back what has.

    The name promises more than the call can do, which is exactly why the limit
    is pinned here rather than left to the docstring: Publora answers 409 for a
    live post, and the client refuses before asking.
    """

    def test_it_refuses_a_published_post_before_calling(self):
        from lib import backend_selector
        from lib.publora_client import PubloraError

        client = mock.Mock()
        client.delete_post.side_effect = PubloraError(
            "refusing to delete post group x: status is 'published'")
        with mock.patch.dict("os.environ",
                             {"PUBLORA_API_KEY": "k", "LINKEDIN_PLATFORM_ID": "linkedin-1"},
                             clear=True), \
             mock.patch("lib.publora_client.PubloraClient", return_value=client), \
             self.assertRaises(PubloraError):
            backend_selector.unpublish(post_group_id="x")

    def test_without_an_id_it_does_not_guess(self):
        """No id means no call: there is nothing safe to infer from a blank."""
        from lib import backend_selector

        with mock.patch.dict("os.environ",
                             {"PUBLORA_API_KEY": "k", "LINKEDIN_PLATFORM_ID": "linkedin-1"},
                             clear=True), \
             mock.patch("lib.publora_client.PubloraClient") as client:
            self.assertIsNone(backend_selector.unpublish())
            client.assert_not_called()

    def test_manual_mode_says_there_is_nothing_to_cancel(self):
        from lib import backend_selector

        with mock.patch.dict("os.environ", {}, clear=True):
            result = backend_selector.unpublish(post_group_id="x")
        self.assertEqual(result["mode"], "manual")
        self.assertIn("nothing", result["message"].lower())


class ApifyResponseShapeTests(unittest.TestCase):
    def setUp(self):
        self.client = ApifyClient.__new__(ApifyClient)
        self.client._cache = OrderedDict()

    def test_empty_list_is_a_valid_cacheable_response(self):
        with mock.patch.object(
            self.client, "_do_request", return_value=[]
        ) as request:
            result = self.client._run_sync("test/actor", {"limit": 1})
            cached = self.client._run_sync("test/actor", {"limit": 1})

        self.assertEqual(result, [])
        self.assertEqual(cached, [])
        request.assert_called_once()

    def test_dictionary_response_raises_instead_of_becoming_empty_list(self):
        with mock.patch.object(
            self.client, "_do_request", return_value={"unexpected": "data"}
        ):
            with self.assertRaises(ApifyError):
                self.client._run_sync("test/actor", {"limit": 1})

    def test_malformed_response_is_not_cached(self):
        with mock.patch.object(
            self.client, "_do_request", side_effect=[
                {"unexpected": "data"},
                [{"id": "valid"}],
            ],
        ) as request:
            with self.assertRaises(ApifyError):
                self.client._run_sync("test/actor", {"limit": 1})

            result = self.client._run_sync("test/actor", {"limit": 1})

        self.assertEqual(result, [{"id": "valid"}])
        self.assertEqual(request.call_count, 2)

    def test_none_response_raises_instead_of_becoming_empty_list(self):
        with mock.patch.object(
            self.client, "_do_request", return_value=None
        ):
            with self.assertRaises(ApifyError):
                self.client._run_sync("test/actor", {"limit": 1})

    def test_cached_rows_are_isolated_from_caller_mutation(self):
        response = [
            {
                "id": "post_123",
                "metadata": {"status": "original"},
            }
        ]

        with mock.patch.object(
            self.client, "_do_request", return_value=response
        ) as request:
            first = self.client._run_sync("test/actor", {"limit": 1})
            first[0]["metadata"]["status"] = "mutation of cache-miss result"

            second = self.client._run_sync("test/actor", {"limit": 1})
            self.assertEqual(second[0]["metadata"]["status"], "original")

            second[0]["metadata"]["status"] = "mutation of cache-hit result"

            third = self.client._run_sync("test/actor", {"limit": 1})
            self.assertEqual(third[0]["metadata"]["status"], "original")

        request.assert_called_once()

class PubloraCreatePostIdempotency(unittest.TestCase):
    def test_retries_reuse_the_same_idempotency_key(self):
        import requests
        from lib.publora_client import PubloraClient

        client = PubloraClient.__new__(PubloraClient)
        client.BASE_URL = "https://example.invalid"
        client.timeout = 1
        client._session = mock.Mock()

        success = mock.Mock(status_code=200)
        success.json.return_value = {"id": "post-123"}
        client._session.post.side_effect = [
            requests.Timeout("simulated timeout"),
            success,
        ]

        with mock.patch("lib.publora_client.time.sleep"):
            result = client.create_post(
                content="Offline regression test",
                platforms=["linkedin-test"],
            )

        self.assertEqual(result, {"id": "post-123"})
        self.assertEqual(client._session.post.call_count, 2)

        first_call, second_call = client._session.post.call_args_list
        first_key = first_call.kwargs["headers"]["Idempotency-Key"]
        second_key = second_call.kwargs["headers"]["Idempotency-Key"]

        self.assertTrue(first_key)
        self.assertEqual(first_key, second_key)
        self.assertEqual(first_call.args[0], "https://example.invalid/create-post")
        self.assertEqual(second_call.args[0], "https://example.invalid/create-post")


class PubloraVisibleWritesAreNotRepeated(unittest.TestCase):
    """A second copy of a comment or reshare is public, and neither endpoint is
    known to deduplicate. Resend only what certainly never arrived."""

    WRITES = {
        "comment": lambda c: c.create_comment(
            post_urn="urn:li:activity:1", message="hi", platform_id="linkedin-test"),
        "reshare": lambda c: c.create_reshare(
            parent="urn:li:share:1", platform_id="linkedin-test"),
    }

    def client(self, *outcomes):
        from lib.publora_client import PubloraClient

        client = PubloraClient.__new__(PubloraClient)
        client.timeout = 1
        client._session = mock.Mock()
        client._session.post.side_effect = list(outcomes)
        return client

    @staticmethod
    def response(status):
        return mock.Mock(status_code=status, json=lambda: {"success": status < 400})

    def test_an_unclear_failure_is_raised_not_resent(self):
        import requests
        from lib.publora_client import PubloraError

        failures = [requests.ReadTimeout("slow"), requests.ConnectionError("reset")]
        failures += [self.response(status) for status in (408, 500, 502, 503, 504)]
        for name, write in self.WRITES.items():
            for failure in failures:
                with self.subTest(write=name, failure=failure):
                    client = self.client(failure, self.response(200))
                    with self.assertRaisesRegex(PubloraError, "before retrying"):
                        write(client)
                    self.assertEqual(client._session.post.call_count, 1)

    def test_a_status_quoted_in_the_error_body_does_not_trigger_a_resend(self):
        from lib.publora_client import PubloraError

        rejected = mock.Mock(status_code=400, json=lambda: {"error": "LinkedIn said HTTP 503"})
        for name, write in self.WRITES.items():
            with self.subTest(write=name), mock.patch("lib.publora_client.time.sleep"):
                client = self.client(rejected, self.response(200))
                with self.assertRaises(PubloraError):
                    write(client)
                self.assertEqual(client._session.post.call_count, 1)

    def test_a_request_that_was_never_processed_is_resent(self):
        import requests

        for name, write in self.WRITES.items():
            for failure in (requests.ConnectTimeout("no route"), self.response(429)):
                with self.subTest(write=name, failure=failure), \
                        mock.patch("lib.publora_client.time.sleep"):
                    client = self.client(failure, self.response(200))
                    self.assertEqual(write(client), {"success": True})
                    self.assertEqual(client._session.post.call_count, 2)


class PublishTargets(unittest.TestCase):
    """`references/operating-rules.md` documents a comment with only a URL."""

    URL = "https://www.linkedin.com/feed/update/urn:li:activity:7320867199693246465/"

    def publish(self, *args, **kwargs):
        from lib import backend_selector

        client = mock.Mock()
        env = {"PUBLORA_API_KEY": "k", "LINKEDIN_PLATFORM_ID": "linkedin-test"}
        with mock.patch.dict("os.environ", env, clear=True), \
                mock.patch("lib.publora_client.PubloraClient", return_value=client):
            try:
                backend_selector.publish(*args, **kwargs)
            finally:
                self.sent = client.create_comment
        return client.create_comment.call_args.kwargs

    def test_a_comment_takes_its_urn_from_the_url(self):
        sent = self.publish("comment", "hi", self.URL)
        self.assertEqual(sent["post_urn"], "urn:li:activity:7320867199693246465")

    def test_an_explicit_urn_wins(self):
        sent = self.publish("comment", "hi", self.URL, post_urn="urn:li:ugcPost:9")
        self.assertEqual(sent["post_urn"], "urn:li:ugcPost:9")

    def test_nothing_is_sent_without_a_urn(self):
        cases = [("comment", "https://www.linkedin.com/feed/"), ("reply", self.URL)]
        for kind, url in cases:
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(ValueError, "post_urn"):
                    self.publish(kind, "hi", url)
                self.sent.assert_not_called()


class MalformedJsonResponseTests(unittest.TestCase):
    def test_apify_malformed_json_raises_apify_error(self):
        from lib.apify_client import ApifyError, ApifyClient

        client = ApifyClient.__new__(ApifyClient)
        client.token = FAKE_TOKEN
        client.timeout = 1
        client._session = mock.Mock()

        response = mock.Mock(status_code=200)
        response.json.side_effect = ValueError("invalid JSON")
        response.text = "not valid JSON"
        client._session.post.return_value = response

        with self.assertRaisesRegex(ApifyError, "non-JSON response"):
            client._do_request("test/actor", {})

    def test_publora_malformed_json_raises_publora_error(self):
        from lib.publora_client import PubloraClient, PubloraError

        response = mock.Mock(status_code=200)
        response.json.side_effect = ValueError("invalid JSON")
        response.text = "not valid JSON"

        with self.assertRaisesRegex(PubloraError, "non-JSON response"):
            PubloraClient._handle(response)
