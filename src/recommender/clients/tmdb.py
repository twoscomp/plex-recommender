"""TMDB v3 with a SQLite-backed cache (titles' metadata barely changes; lists are refreshed weekly)."""

from __future__ import annotations

import json
from typing import Any

from .base import ApiError, BaseClient

DAY = 86400


class Tmdb(BaseClient):
    name = "tmdb"

    def __init__(self, api_key: str, db, url: str = "https://api.themoviedb.org/3", **kw):
        super().__init__(url, params={"api_key": api_key}, **kw)
        self.db = db

    def cached(self, path: str, max_age_s: float | None = 7 * DAY, **params) -> Any:
        key = "tmdb:" + path + "?" + json.dumps(params, sort_keys=True)
        hit = self.db.cache_get(key, max_age_s)
        if hit is not None:
            return hit
        body = self.get(path, **params)
        self.db.cache_put(key, body)
        return body

    def details(self, media_type: str, tmdb_id: int) -> dict:
        """movie|tv details with external ids and release dates; cached 30 days."""
        """Returns {} for IDs TMDB no longer knows (merged or deleted entries); that answer is cached too."""
        extra = "external_ids,release_dates" if media_type == "movie" else "external_ids,content_ratings"
        try:
            return self.cached(f"/{media_type}/{tmdb_id}", 30 * DAY, append_to_response=extra)
        except ApiError as e:
            if "HTTP 404" not in str(e):
                raise
            key = "tmdb:" + f"/{media_type}/{tmdb_id}" + "?" + json.dumps({"append_to_response": extra}, sort_keys=True)
            self.db.cache_put(key, {})
            return {}

    def find_by_imdb(self, imdb_id: str) -> dict:
        return self.cached(f"/find/{imdb_id}", None, external_source="imdb_id")

    def find_by_tvdb(self, tvdb_id: int | str) -> dict:
        return self.cached(f"/find/{tvdb_id}", None, external_source="tvdb_id")
