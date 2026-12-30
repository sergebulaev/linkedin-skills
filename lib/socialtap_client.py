"""Thin SocialTap client for the LinkedIn Skills project.

Optional second read backend, next to the Apify one in `lib/apify_client.py`.
Apify stays the default: when both `APIFY_TOKEN` and `SOCIALTAP_API_KEY`
are set, the Apify client wins.

Auth: `SOCIALTAP_API_KEY` env var (or constructor arg), sent as an
`x-api-key` header (never as a `?token=` query parameter, which would leak
the credential into proxy logs and error traces).

Endpoints used (all GET, under `https://socialtap.dev`):
  - `GET /v1/linkedin/post`           -> fetch_post
  - `GET /v1/linkedin/comments`       -> fetch_post_comments
  - `GET /v1/linkedin/profile_comments` -> fetch_user_recent_comments
  - `GET /v1/linkedin/post_reactions` -> fetch_post_engagers (likers)
  - `GET /v1/linkedin/comments`       -> fetch_post_engagers (commenters)
  - `GET /v1/linkedin/post_reposts`   -> fetch_post_engagers (reshares)

Record shapes match the ones the skills already read (pinned in
`tests/test_response_shapes.py`), so a skill can consume either backend
without branching on field names. Differences from the Apify records that
are documented in `references/mcp-read-layer.md`, not papered over:

  - the first page of comments is LinkedIn's top comments without replies,
    so reply threads come from the second page on;
  - a user's recent comments carry the parent post and the exact time, but
    not the comment's own URN.

Caching: in-process LRU (256 entries, 6h TTL). Pass `force_refresh=True`
on any method to bypass. Retries on transient 408/429/5xx (3 attempts with
exponential backoff + jitter).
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

# The record shapes are the ones the skills read (see
# tests/test_response_shapes.py), so the post normalizer is shared with the
# Apify client rather than duplicated.
from .apify_client import ApifyClient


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
    BASE_URL = "https://socialtap.dev"

    POST_PATH = "/v1/linkedin/post"
    COMMENTS_PATH = "/v1/linkedin/comments"
    PROFILE_COMMENTS_PATH = "/v1/linkedin/profile_comments"
    POST_REACTIONS_PATH = "/v1/linkedin/post_reactions"
    POST_REPOSTS_PATH = "/v1/linkedin/post_reposts"

    #: What the engager endpoints answer for one audience at a time.
    ENGAGER_TYPES = ("likers", "commenters", "reshares")

    #: Which path serves each engager audience.
    ENGAGER_PATHS = {
        "likers": POST_REACTIONS_PATH,
        "commenters": COMMENTS_PATH,
        "reshares": POST_REPOSTS_PATH,
    }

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
            Dict with the same fields as `ApifyClient._normalize_post`
            produces: text, urn, shareUrn, canShare, url, type,
            authorName, authorHeadline, authorProfileUrl, authorFollowers,
            numLikes, numComments, numShares, reactions, postedAtISO,
            isReshare, resharedPost. `shareUrn` comes from the post's
            `content_urn`.
        """
        data = self._cached_get(self.POST_PATH, {"url": post_url}, force_refresh=force_refresh)
        if not isinstance(data, dict) or not data:
            raise SocialTapError(
                f"no post returned for {post_url}: unexpected response shape"
            )
        post = ApifyClient._normalize_post(data)
        # SocialTap sends `content_urn`; map it to shareUrn if present
        content_urn = data.get("content_urn") or (data.get("post") or {}).get("content_urn")
        if content_urn:
            post["shareUrn"] = content_urn
        if not post.get("text") and not post.get("authorName"):
            # A private or deleted post comes back empty; treat it as
            # unavailable so callers fall back to asking the user to paste.
            raise SocialTapError(
                f"post not retrievable (private, removed, or login-walled): {post_url}"
            )
        return post

    # ---- Post comments ----------------------------------------------------

    #: What the comments endpoint can sort by. Default to "most relevant",
    #: because a busy post's newest comments carry no replies at all.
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
            scrape_replies: Accepted and ignored; replies come back in each
                comment's `replies` list either way.
            force_refresh: Bypass cache.
        """
        if sort_order not in self.COMMENT_SORT_ORDERS:
            raise ValueError(
                f"sort_order must be one of {self.COMMENT_SORT_ORDERS}, got {sort_order!r}"
            )
        rows = self._cached_get(
            self.COMMENTS_PATH, {"url": post_id, "limit": max(1, max_items)}, force_refresh=force_refresh
        )
        return self._comment_rows(rows)

    # ---- Profile (user) recent comments ----------------------------------

    def fetch_user_recent_comments(
        self,
        *,
        username: str,
        result_limit: int = 30,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Return a user's most recent comments across LinkedIn.

        Each item carries the parent post and the exact time, but not the
        comment's own URN (unlike the Apify profile-comments shape).
        """
        rows = self._cached_get(
            self.PROFILE_COMMENTS_PATH, {"username": username, "limit": max(1, result_limit)},
            force_refresh=force_refresh,
        )
        return [self._normalize_profile_comment(row) for row in rows]

    # ---- Post engagers (likers + commenters + reshare) ------------------

    def fetch_post_engagers(
        self,
        *,
        post_url: str,
        max_items: int = 50,
        types: Sequence[str] = ("likers", "commenters"),
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Return the people who liked, commented on, or reshared a post.

        The endpoint answers for one audience at a time, so each requested
        type costs one GET, and the total budget is split evenly across the
        requested types. Every row is tagged with its `type`.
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
            path = self.ENGAGER_PATHS[kind]
            rows = self._cached_get(
                path, {"url": post_url, "limit": per_type}, force_refresh=force_refresh
            )
            if not isinstance(rows, list):
                continue
            for r in rows:
                if isinstance(r, dict) and "summary" not in r:
                    engagers.append({**r, "type": r.get("type", kind)})
        return engagers[:max_items]

    # ---- account ----------------------------------------------------------

    def account(self) -> dict[str, Any]:
        """Return the account the key belongs to (free)."""
        data = self._cached_get(self.ACCOUNT_PATH, {}, force_refresh=False)
        return data if isinstance(data, dict) else {}

    ACCOUNT_PATH = "/v1/account"

    # ---- Cache helpers ----------------------------------------------------

    @staticmethod
    def _cache_key(path: str, payload: dict[str, Any]) -> str:
        return f"{path}::{json.dumps(payload, sort_keys=True, default=str)}"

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

    def _cached_get(
        self, path: str, params: dict[str, Any], *, force_refresh: bool = False
    ) -> Any:
        key = self._cache_key(path, params)
        if not force_refresh:
            cached = self._cache_get(key)
            if cached is not None:
                return cached

        data = self._request(path, params)
        if not isinstance(data, (dict, list)):
            raise SocialTapError(
                f"Unexpected response from SocialTap {path}: "
                f"expected an object or a list, got {type(data).__name__}"
            )
        self._cache_put(key, data)
        return data

    @_retry()
    def _request(
        self, path: str, params: dict[str, Any]
    ) -> Any:
        # The token goes in the header, never the query string: a token in
        # the URL leaks into proxy logs, shell history, error traces and
        # Referer headers; a header does not.
        url = f"{self.BASE_URL}{path}"
        r = self._session.get(
            url,
            params=params,
            headers={"x-api-key": self.token},
            timeout=self.timeout,
        )
        if r.status_code >= 400:
            try:
                body = r.json()
            except Exception:
                body = {"error": r.text[:500]}
            raise SocialTapError(f"HTTP {r.status_code}: {body}")
        try:
            return r.json()
        except ValueError as e:
            raise SocialTapError(
                f"non-JSON response: {r.text[:300]}"
            ) from e

    # ---- Record normalization --------------------------------------------

    def _comment_rows(self, rows: Any) -> list[dict[str, Any]]:
        """Rows from the comments endpoints, normalized to the comment
        record shape the skills read: every comment carries a `replies`
        list (possibly empty), and no summary rows leak through."""
        if rows is None:
            return []
        if not isinstance(rows, list):
            raise SocialTapError(
                f"Expected a list of comments, got {type(rows).__name__}"
            )
        out: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict) or "summary" in row:
                continue
            comment = dict(row)
            if "replies" not in comment:
                comment["replies"] = []
            out.append(comment)
        return out

    def _normalize_profile_comment(self, row: dict[str, Any]) -> dict[str, Any]:
        """Map a SocialTap recent-comment row to the profile-comments
        record shape: comment_text, comment_urn (absent here), commenter,
        is_pinned, created_at, comment_stats, post, comment_link,
        source_profile, page_number."""
        post = row.get("post") or {}
        commenter = row.get("commenter") or row.get("author") or {}
        return {
            "comment_text": row.get("text") or row.get("comment_text"),
            "comment_urn": row.get("comment_urn"),
            "commenter": commenter,
            "is_pinned": bool(row.get("is_pinned", False)),
            "created_at": row.get("created_at"),
            "comment_stats": row.get("comment_stats") or row.get("stats"),
            "post": post,
            "comment_link": row.get("comment_link") or row.get("comment_url"),
            "source_profile": row.get("source_profile") or row.get("username"),
            "page_number": row.get("page_number", 1),
        }
