"""Brave Search's LLM Context API (web-search W1): one GET per search, for ask-discuss's `web_search` lookup.

The key travels only in the `X-Subscription-Token` header, never in a URL, so httpx's request log and `ApiError`
messages can't show it. No retries: one search has an 8 s budget inside the discuss loop's lookup time, and a
failure only means the answer carries on from TMDB (W8).
"""

from __future__ import annotations

from typing import Any

import httpx

from .base import BaseClient

BASE_URL = "https://api.search.brave.com/res/v1"
PARAMS = {"country": "US", "search_lang": "en", "safesearch": "moderate", "count": 10,
          "maximum_number_of_urls": 5, "maximum_number_of_tokens": 2048, "maximum_number_of_tokens_per_url": 1024,
          "context_threshold_mode": "balanced"}


class BraveContext(BaseClient):
    name = "brave"

    def __init__(self, api_key: str, *, timeout: float = 8.0, transport: httpx.BaseTransport | None = None):
        super().__init__(BASE_URL, headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
                         timeout=timeout, retries=0, transport=transport)
        self.http.follow_redirects = False             # review: httpx would carry the key header to another host

    def context(self, q: str) -> Any:
        return self.get("/llm/context", q=q, **PARAMS)
