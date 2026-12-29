"""Offline unit tests for the extended ApifyClient public read methods.

Covers fetch_profile, search_posts, fetch_company_posts, and search_people:
exact actor payload keys, parameter validation and clamping, normalization,
caching, and empty-response handling. No network calls.
"""
from __future__ import annotations

import pathlib
import sys
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib.apify_client import ApifyClient, ApifyError  # noqa: E402


class ExtendedPublicReads(unittest.TestCase):
    def setUp(self):
        self.client = ApifyClient(token="test-token")

    def test_fetch_profile_sends_exact_payload_and_normalizes(self):
        raw = {
            "full_name": "Jane Doe",
            "headline": "Founder at Acme",
            "summary": "Building developer tools.",
            "location": "Austin, TX",
            "profile_url": "https://www.linkedin.com/in/janedoe",
            "public_identifier": "janedoe",
            "followers_count": 4200,
            "connections_count": 500,
            "current_title": "Founder",
            "current_company_name": "Acme",
            "years_of_experience": 9,
            "months_in_current_role": 24,
            "experience": [{"title": "Founder", "company": "Acme"}],
            "education": [{"school": "UT Austin"}],
            "skills": ["Python", "B2B SaaS"],
            "recommendations_count": 6,
            "email": "jane@acme.example",
            "email_status": "verified",
            "email_quality_score": 98,
            "company_size": "11-50",
            "company_employee_count": 28,
            "company_industry": "Software Development",
            "recent_posts": [{"text": "Shipped v2"}],
        }
        with patch.object(self.client, "_do_request", return_value=[raw]) as req:
            result = self.client.fetch_profile(
                "https://www.linkedin.com/in/janedoe",
                include_email=True,
                include_company=True,
                include_posts=True,
                include_full_profile=True,
                max_posts=99,
            )

        actor, payload = req.call_args.args
        self.assertEqual(actor, ApifyClient.PROFILE_ACTOR)
        self.assertEqual(
            payload,
            {
                "profileUrls": ["https://www.linkedin.com/in/janedoe"],
                "maxResults": 1,
                "includeEmail": True,
                "includeFullProfile": True,
                "includeCompany": True,
                "includePosts": True,
                "maxPostsPerProfile": 50,
            },
        )
        self.assertEqual(result["full_name"], "Jane Doe")
        self.assertEqual(result["headline"], "Founder at Acme")
        self.assertEqual(result["summary"], "Building developer tools.")
        self.assertEqual(result["skills"], ["Python", "B2B SaaS"])
        self.assertEqual(result["email"], "jane@acme.example")
        self.assertEqual(result["company_size"], "11-50")
        self.assertEqual(result["_raw"], raw)

    def test_fetch_profile_validation_and_empty_error(self):
        with self.assertRaises(ValueError):
            self.client.fetch_profile("   ")
        with self.assertRaises(ValueError):
            self.client.fetch_profile("https://www.linkedin.com/in/x", max_posts=0)
        with patch.object(self.client, "_do_request", return_value=[]):
            with self.assertRaises(ApifyError):
                self.client.fetch_profile("https://www.linkedin.com/in/missing")

    def test_fetch_profile_leaves_paid_extras_off_by_default(self):
        with patch.object(self.client, "_do_request",
                          return_value=[{"_status": "scraped", "full_name": "Jane"}]) as req:
            result = self.client.fetch_profile("janedoe")
        payload = req.call_args.args[1]
        for key in ("includeEmail", "includeCompany", "includePosts"):
            self.assertIs(payload[key], False, key)
        self.assertEqual(result["full_name"], "Jane")

    def test_fetch_profile_rejects_status_only_rows(self):
        for status, hint in (("not_found", "private"), ("retry_later", "force_refresh")):
            with self.subTest(status=status):
                client = ApifyClient(token="test-token")
                row = {"_status": status, "source_url": "x"}
                with patch.object(client, "_do_request", return_value=[row]):
                    with self.assertRaisesRegex(ApifyError, f"{status}.*{hint}"):
                        client.fetch_profile("https://www.linkedin.com/in/x")

    def test_large_reads_are_clamped(self):
        calls = (
            (lambda: self.client.search_posts("ai", max_results=9999), "maxResults", 200),
            (lambda: self.client.fetch_company_posts("acme", max_posts=9999), "maxPosts", 200),
            (lambda: self.client.search_people(keywords="ai", max_results=9999), "maxResults", 100),
        )
        for call, key, cap in calls:
            with patch.object(self.client, "_do_request", return_value=[]) as req:
                call()
            self.assertEqual(req.call_args.args[1][key], cap)

    def test_search_posts_payload_and_validation(self):
        rows = [{"postUrl": "https://www.linkedin.com/posts/1", "description": "Hello"}, "bad"]
        with patch.object(self.client, "_do_request", return_value=rows) as req:
            out = self.client.search_posts(
                "ai agents",
                max_results=10,
                date_posted="last-month",
                sort_by="date",
                content_type="documents",
            )
        actor, payload = req.call_args.args
        self.assertEqual(actor, ApifyClient.POST_SEARCH_ACTOR)
        self.assertEqual(
            payload,
            {
                "query": "ai agents",
                "maxResults": 10,
                "datePosted": "last-month",
                "sortBy": "date",
                "contentType": "documents",
                "includeComments": False,
            },
        )
        self.assertEqual(len(out), 1)

        with self.assertRaises(ValueError):
            self.client.search_posts("")
        with self.assertRaises(ValueError):
            self.client.search_posts("ai", max_results=0)
        with self.assertRaises(ValueError):
            self.client.search_posts("ai", date_posted="yesterday")
        with self.assertRaises(ValueError):
            self.client.search_posts("ai", sort_by="top")
        with self.assertRaises(ValueError):
            self.client.search_posts("ai", content_type="polls")

    def test_fetch_company_posts_payload_and_validation(self):
        rows = [{"postId": "1", "text": "Launch day"}, {"postId": "2", "text": "Hiring"}]
        with patch.object(self.client, "_do_request", return_value=rows) as req:
            out = self.client.fetch_company_posts(
                "https://www.linkedin.com/company/acme",
                max_posts=1,
                posted_since="2026-12-01",
                sort_by="engagement",
                include_company_profile=False,
            )
        actor, payload = req.call_args.args
        self.assertEqual(actor, ApifyClient.COMPANY_POSTS_ACTOR)
        self.assertEqual(
            payload,
            {
                "companyUrls": ["https://www.linkedin.com/company/acme"],
                "maxPosts": 1,
                "postedSince": "2026-12-01",
                "sortBy": "engagement",
                "includeCompanyProfile": False,
            },
        )
        self.assertEqual(len(out), 1)

        with self.assertRaises(ValueError):
            self.client.fetch_company_posts("")
        with self.assertRaises(ValueError):
            self.client.fetch_company_posts("https://www.linkedin.com/company/a", max_posts=0)
        with self.assertRaises(ValueError):
            self.client.fetch_company_posts("https://www.linkedin.com/company/a", sort_by="oldest")

    def test_search_people_payload_caching_and_validation(self):
        rows = [{"fullName": "Alex Smith", "headline": "VP Engineering"}]
        with patch.object(self.client, "_do_request", return_value=rows) as req:
            first = self.client.search_people(
                keywords="developer tools",
                job_title="VP Engineering",
                seniority="VP",
                max_results=15,
            )
            second = self.client.search_people(
                keywords="developer tools",
                job_title="VP Engineering",
                seniority="VP",
                max_results=15,
            )
        self.assertEqual(req.call_count, 1)
        actor, payload = req.call_args.args
        self.assertEqual(actor, ApifyClient.PEOPLE_SEARCH_ACTOR)
        self.assertEqual(
            payload,
            {
                "maxResults": 15,
                "enrichProfiles": False,
                "keywords": "developer tools",
                "jobTitle": "VP Engineering",
                "seniority": "VP",
            },
        )
        self.assertEqual(first, second)

        with self.assertRaises(ValueError):
            self.client.search_people()
        with self.assertRaises(ValueError):
            self.client.search_people(keywords="saas", max_results=0)
        with self.assertRaises(ValueError):
            self.client.search_people(keywords="saas", seniority="Intern")


if __name__ == "__main__":
    unittest.main()
