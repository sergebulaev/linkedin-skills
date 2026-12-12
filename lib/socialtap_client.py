"""Thin SocialTap client for the LinkedIn Skills project.

Provides an alternative read backend to Apify using SocialTap's LinkedIn API.
Four methods mirror ApifyClient: fetch_post, fetch_post_comments,
fetch_user_recent_comments, fetch_post_engagers.

Auth: SOCIALTAP_API_KEY env var (or constructor arg), sent as an
`Authorization: Bearer` header.

Endpoints used (SocialTap v1):
  - GET /v1/linkedin/post
      Fetch post body, author, stats, and the reshare `share_urn` by post URL
      (query param `url`). Output is normalized to the flat contract by
      `_normalize_post`. Use for hook extraction, pre-comment context, and
      resolving the reshare parent URN.
  - GET /v1/linkedin/comments
      Fetch comments on a post (by post URL, query param `url`).
      Paginated - first page contains top-level comments without replies;
      subsequent pages contain replies. Use for reply-handler thread structure.
  - GET /v1/linkedin/profile_comments
      Fetch a user's recent comments by username (query param `username`).
      Response lacks comment URN (only parent post and time).
  - GET /v1/linkedin/post_reactions
      Fetch the people who liked or commented on a post (by post URL,
      query param `url`). Use for engagement analytics.

Caching: in-process LRU (256 entries, 6h TTL). Pass `force_refresh=True` on
any method to bypass. Retries on transient 408/429/5xx (3 attempts with
exponential backoff + jitter).

Key differences from Apify:
  - Comments: first page has no replies; replies come on subsequent pages
  - Profile comments: missing comment URN (only parent post + time)
  - Engagers: uses post_reactions endpoint, normalized to Apify shape
"""
from __future__ import annotations
import json
import os
import random
import time
from collections import OrderedDict
from copy import deepcopy
from typing import Any, Optional, Sequence

import requests

from ._env import load_env


class SocialTapError(RuntimeError):
    pass


RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504}
CACHE_MAX_ENTRIES = 256
CACHE_TTL_SECONDS = 6 * 60 * 60


def _retry(attempts: int = 3, base_delay: float = 0.6):
    def decorator(fn):
        def wrapper(*args, **kwargs):
            last_exc: Optional[Exception] = None
            for attempt in range(attempts):
                try:
                    return fn(*args, **kwargs)
                except SocialTapError as e:
                    msg = str(e)
                    retryable = any(f"HTTP {s}" in msg for s in RETRYABLE_STATUSES)
                    if not retryable or attempt == attempts - 1:
                        raise
                    last_exc = e
                except (requests.ConnectionError, requests.Timeout) as e:
                    if attempt == attempts - 1:
                        raise
                    last_exc = e
                time.sleep(base_delay * (2**attempt) + random.uniform(0, 0.25))
            assert last_exc is not None
            raise last_exc

        return wrapper

    return decorator


class SocialTapClient:
    BASE_URL = "https://api.socialtap.io/v1"

    def __init__(self, token: Optional[str] = None, timeout: float = 180.0):
        load_env()
        self.token = token or os.getenv("SOCIALTAP_API_KEY")

        if not self.token:
            raise SocialTapError(
                "SOCIALTAP_API_KEY not set. Export it or pass token= explicitly."
            )
        self.timeout = timeout
        self._session = requests.Session()
        self._cache: OrderedDict[str, tuple[float, Any]] = OrderedDict()

    # ---- Post body --------------------------------------------------------

    def fetch_post(
        self, post_url: str, *, force_refresh: bool = False
    ) -> dict[str, Any]:
        """Return the post body, author, and engagement stats for one post.

        Args:
            post_url: Any of LinkedIn's three URN URL shapes works.
            force_refresh: If True, bypass cache and re-fetch from SocialTap.

        Returns:
            Dict with keys: text, authorName, authorProfileUrl, urn, shareUrn,
            canShare, url, numLikes, numComments, numShares, postedAtISO, plus
            extra metadata. `shareUrn` is the reshare parent URN
            (`urn:li:share:*` / `urn:li:ugcPost:*`).
        """
        items = self._run_sync(
            "linkedin/post", {"url": post_url}, force_refresh=force_refresh
        )
        if not items:
            raise SocialTapError(f"no post returned for {post_url}")
        post = self._normalize_post(items[0])
        if not post.get("text") and not post.get("authorName"):
            raise SocialTapError(
                f"post not retrievable (private, removed, or login-walled): {post_url}"
            )
        return post

    @staticmethod
    def _normalize_post(raw: dict[str, Any]) -> dict[str, Any]:
        """Flatten SocialTap's response to the flat post contract the skills consume.
        Keeps the raw payload under `_raw`."""
        # SocialTap response shape (expected):
        # {
        #   "text": "...",
        #   "urn": "urn:li:activity:...",
        #   "share_urn": "urn:li:share:...",
        #   "url": "https://www.linkedin.com/...",
        #   "type": "article|video|image|text",
        #   "author": {"name": "...", "headline": "...", "profile_url": "...", "followers": 123},
        #   "stats": {"total_reactions": 45, "comments": 12, "shares": 3, "reactions": {...}},
        #   "created_at": {"timestamp": 1234567890, "date": "2024-01-15T10:30:00Z"},
        #   "is_reshared": false,
        #   "reshared_post": {...}
        # }
        post = raw.get("post") or raw
        author = raw.get("author") or {}
        stats = raw.get("stats") or {}
        urn = raw.get("urn") or {}

        def _urn(prefix: str, value: Any) -> Optional[str]:
            return f"{prefix}{value}" if value else None

        # SocialTap may return share_urn directly or in urn object
        # urn can be a string (activity URN) or a dict with share_urn/ugcPost_urn/activity_urn
        if isinstance(urn, dict):
            share_urn = raw.get("share_urn") or _urn("urn:li:share:", urn.get("share_urn")) or _urn("urn:li:ugcPost:", urn.get("ugcPost_urn"))
            activity_urn = _urn("urn:li:activity:", urn.get("activity_urn")) or raw.get("urn")
        else:
            # urn is a string (the activity URN)
            share_urn = raw.get("share_urn")
            activity_urn = raw.get("urn")
        return {
            "text": post.get("text"),
            "urn": activity_urn or share_urn,
            "shareUrn": share_urn,
            "canShare": None,
            "url": post.get("url"),
            "type": post.get("type"),
            "authorName": author.get("name"),
            "authorHeadline": author.get("headline"),
            "authorProfileUrl": author.get("profile_url"),
            "authorFollowers": author.get("followers"),
            "numLikes": stats.get("total_reactions"),
            "numComments": stats.get("comments"),
            "numShares": stats.get("shares"),
            "reactions": stats.get("reactions"),
            "postedAtISO": post.get("created_at") or raw.get("created_at"),
            "isReshare": raw.get("is_reshared"),
            "resharedPost": raw.get("reshared_post"),
            "_raw": raw,
        }

    # ---- Post comments ----------------------------------------------------

    #: What the comments endpoint will sort by.
    COMMENT_SORT_ORDERS = ("most relevant", "most recent")

    def fetch_post_comments(
        self,
        *,
        post_id: str,
        max_items: int = 20,
        sort_order: str = "most relevant",
        scrape_replies: bool = False,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Return comments and their replies on a post.

        Args:
            post_id: Activity ID, ugcPost ID, or full post URL.
            max_items: Cap on comments returned.
            sort_order: "most relevant" or "most recent".
            scrape_replies: Accepted and ignored (for Apify compatibility).
            force_refresh: Bypass cache.

        Note:
            SocialTap's first page contains top-level comments without replies.
            Replies are returned on subsequent pages. This method handles
            pagination internally to return a flat list of comments with
            their `replies` arrays populated.
        """
        if sort_order not in self.COMMENT_SORT_ORDERS:
            raise ValueError(
                f"sort_order must be one of {self.COMMENT_SORT_ORDERS}, got {sort_order!r}"
            )
        # Handle pagination to get all comments with replies
        all_comments = self._fetch_all_comment_pages(
            post_id, max_items=max_items, sort_order=sort_order, force_refresh=force_refresh
        )
        # Drop any summary objects (filter on _raw since summary key is lost after normalization)
        return [it for it in all_comments if isinstance(it, dict) and not it.get("_raw", {}).get("summary")]

    def _fetch_all_comment_pages(
        self,
        post_id: str,
        max_items: int,
        sort_order: str,
        force_refresh: bool,
    ) -> list[dict[str, Any]]:
        """Fetch all comment pages and combine them, attaching replies to parents."""
        # Build post URL from post_id if needed
        post_url = post_id if post_id.startswith("http") else f"https://www.linkedin.com/feed/update/{post_id}"

        all_comments: list[dict[str, Any]] = []
        page = 1
        seen_comment_ids = set()

        while len(all_comments) < max_items:
            items = self._run_sync(
                "linkedin/comments",
                {
                    "url": post_url,
                    "page": page,
                    "limit": min(50, max_items - len(all_comments) + 10),
                    "sort_order": sort_order,
                },
                force_refresh=force_refresh and page == 1,
            )

            if not items:
                break

            # First page: top-level comments (no replies)
            # Subsequent pages: replies
            for item in items:
                if not isinstance(item, dict):
                    continue
                comment_id = item.get("comment_id") or item.get("id")
                if comment_id and comment_id in seen_comment_ids:
                    continue
                if comment_id:
                    seen_comment_ids.add(comment_id)

                normalized = self._normalize_comment(item, is_reply=page > 1)
                if normalized:
                    if page == 1:
                        all_comments.append(normalized)
                    else:
                        # It's a reply - attach to parent
                        self._attach_reply(all_comments, normalized)

            # Check if we got fewer items than requested (last page)
            if len(items) < 50:
                break
            page += 1

        return all_comments[:max_items]

    @staticmethod
    def _normalize_comment(raw: dict[str, Any], is_reply: bool = False) -> Optional[dict[str, Any]]:
        """Normalize a SocialTap comment to Apify-compatible shape.

        Expected SocialTap comment shape:
        {
            "comment_id": "...",
            "text": "...",
            "posted_at": {"timestamp": 1234567890, "date": "2024-01-15T10:30:00Z"},
            "is_edited": false,
            "is_pinned": false,
            "comment_url": "https://www.linkedin.com/...",
            "author": {"name": "...", "headline": "...", "profile_url": "...", "followers": 123, "avatar": "..."},
            "stats": {"reactions": 5, "replies": 2},
            "parent_comment_id": "..." (for replies),
            "replies": [...] (only on first page? no - first page has NO replies)
        }
        """
        if not raw.get("text") and not raw.get("comment_id"):
            return None

        author = raw.get("author") or {}
        stats = raw.get("stats") or {}
        posted_at = raw.get("posted_at") or {}

        return {
            "comment_id": raw.get("comment_id"),
            "text": raw.get("text"),
            "posted_at": posted_at,
            "is_edited": raw.get("is_edited", False),
            "is_pinned": raw.get("is_pinned", False),
            "comment_url": raw.get("comment_url"),
            "author": {
                "name": author.get("name"),
                "headline": author.get("headline"),
                "profile_url": author.get("profile_url"),
                "followers": author.get("followers"),
                "avatar": author.get("avatar"),
            },
            "stats": {
                "reactions": stats.get("reactions", 0),
                "replies": stats.get("replies", 0),
            },
            "replies": [] if not is_reply else None,
            "parent_comment_id": raw.get("parent_comment_id"),
            "_raw": raw,
        }

    def _attach_reply(self, comments: list[dict[str, Any]], reply: dict[str, Any]) -> bool:
        """Attach a reply to its parent comment. Returns True if attached."""
        parent_id = reply.get("parent_comment_id")
        if not parent_id:
            return False

        def find_and_attach(comment_list: list[dict[str, Any]]) -> bool:
            for comment in comment_list:
                if comment.get("comment_id") == parent_id:
                    if "replies" not in comment or comment["replies"] is None:
                        comment["replies"] = []
                    comment["replies"].append(reply)
                    return True
                if comment.get("replies"):
                    if find_and_attach(comment["replies"]):
                        return True
            return False

        return find_and_attach(comments)

    # ---- Profile (user) recent comments ----------------------------------

    def fetch_user_recent_comments(
        self,
        *,
        username: str,
        result_limit: int = 30,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Return a user's most recent comments across LinkedIn.

        Args:
            username: LinkedIn username (handle).
            result_limit: Cap on comments returned.
            force_refresh: Bypass cache.

        Note:
            SocialTap's profile comments endpoint lacks the comment URN.
            Only parent post URL and timestamp are available.
        """
        items = self._run_sync(
            "linkedin/profile_comments",
            {"username": username, "limit": min(result_limit, 3000)},
            force_refresh=force_refresh,
        )
        return [self._normalize_profile_comment(it) for it in items if isinstance(it, dict)]

    @staticmethod
    def _normalize_profile_comment(raw: dict[str, Any]) -> dict[str, Any]:
        """Normalize a SocialTap profile comment to Apify-compatible shape.

        Expected SocialTap profile comment shape:
        {
            "comment_text": "...",
            "commenter": {"name": "...", "headline": "...", "profile_url": "...", "followers": 123},
            "is_pinned": false,
            "created_at": {"timestamp": 1234567890, "date": "2024-01-15T10:30:00Z"},
            "comment_stats": {"reactions": 5, "replies": 2},
            "post": {"url": "https://www.linkedin.com/...", "text": "...", "urn": "..."},
            "comment_link": "https://www.linkedin.com/..."
        }

        Note: No comment URN available from SocialTap.
        """
        commenter = raw.get("commenter") or {}
        stats = raw.get("comment_stats") or {}
        post = raw.get("post") or {}
        created_at = raw.get("created_at") or {}

        return {
            "comment_text": raw.get("comment_text"),
            "comment_urn": None,  # Not available from SocialTap
            "commenter": {
                "name": commenter.get("name"),
                "headline": commenter.get("headline"),
                "profile_url": commenter.get("profile_url"),
                "followers": commenter.get("followers"),
            },
            "is_pinned": raw.get("is_pinned", False),
            "created_at": created_at,
            "comment_stats": {
                "reactions": stats.get("reactions", 0),
                "replies": stats.get("replies", 0),
            },
            "post": {
                "url": post.get("url"),
                "text": post.get("text"),
                "urn": post.get("urn"),
            },
            "comment_link": raw.get("comment_link"),
            "_raw": raw,
        }

    # ---- Post engagers (likers + commenters) -----------------------------

    #: What the post_reactions endpoint can return.
    ENGAGER_TYPES = ("likers", "commenters", "reshares")

    def fetch_post_engagers(
        self,
        *,
        post_url: str,
        max_items: int = 50,
        types: Sequence[str] = ("likers", "commenters"),
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Return the people who liked or commented on a post.

        Args:
            post_url: The post to read.
            max_items: Cap on records returned in total, not per type.
            types: Which audiences to fetch, from `ENGAGER_TYPES`.
            force_refresh: Bypass cache.
        """
        wanted = tuple(dict.fromkeys(types))
        unknown = [t for t in wanted if t not in self.ENGAGER_TYPES]
        if not wanted or unknown:
            raise ValueError(
                f"types must be a non-empty subset of {self.ENGAGER_TYPES}, got {types!r}"
            )
        if max_items <= 0:
            raise ValueError("max_items must be greater than 0")

        per_type = max(1, min(max_items // len(wanted), 3000))
        engagers: list[dict[str, Any]] = []
        for kind in wanted:
            rows = self._run_sync(
                "linkedin/post_reactions",
                {"url": post_url, "limit": per_type, "type": kind},
                force_refresh=force_refresh,
            )
            for r in rows:
                if not isinstance(r, dict):
                    continue
                # Map SocialTap reaction_type to Apify-compatible type
                rtype = r.get("reaction_type") or r.get("type") or kind
                engagers.append({**r, "type": rtype})
        return engagers[:max_items]

    # ---- Cache helpers ----------------------------------------------------

    @staticmethod
    def _cache_key(endpoint: str, payload: dict[str, Any]) -> str:
        return f"{endpoint}::{json.dumps(payload, sort_keys=True, default=str)}"

    def _cache_get(self, key: str) -> Optional[Any]:
        entry = self._cache.get(key)
        if entry is None:
            return None
        ts, value = entry
        if time.time() - ts > CACHE_TTL_SECONDS:
            del self._cache[key]
            return None
        self._cache.move_to_end(key)
        return deepcopy(value)

    def _cache_put(self, key: str, value: Any) -> None:
        self._cache[key] = (time.time(), deepcopy(value))
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_MAX_ENTRIES:
            self._cache.popitem(last=False)

    # ---- Internals --------------------------------------------------------

    def _run_sync(
        self,
        endpoint: str,
        payload: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        key = self._cache_key(endpoint, payload)
        if not force_refresh:
            cached = self._cache_get(key)
            if cached is not None:
                return cached

        data = self._do_request(endpoint, payload)
        # SocialTap returns paginated envelope: {data: [...], pagination: {...}}
        # Extract the data array
        if isinstance(data, dict) and "data" in data:
            items = data["data"]
        elif isinstance(data, list):
            items = data
        else:
            raise SocialTapError(
                f"Unexpected response from SocialTap endpoint {endpoint}: "
                f"expected a list or dict with 'data', got {type(data).__name__}"
            )

        self._cache_put(key, items)
        return items

    @_retry()
    def _do_request(
        self, endpoint: str, payload: dict[str, Any]
    ) -> Any:
        # The token goes in the Authorization header, never the query string.
        url = f"{self.BASE_URL}/{endpoint}"
        r = self._session.get(
            url,
            params=payload,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/json",
            },
            timeout=self.timeout,
        )
        if r.status_code >= 400:
            try:
                body = r.json()
            except Exception:
                body = {"error": r.text[:500]}
            raise SocialTapError(f"HTTP {r.status_code}: {body}")
        try:
            data = r.json()
        except ValueError as e:
            raise SocialTapError(
                f"non-JSON response: {r.text[:300]}"
            ) from e

        if isinstance(data, dict) and "error" in data:
            raise SocialTapError(f"endpoint failed: {data['error']}")
        return data