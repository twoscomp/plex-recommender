"""TMDB v3 with a SQLite-backed cache (titles' metadata barely changes; lists are refreshed weekly)."""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

from .base import ApiError, BaseClient

DAY = 86400
log = logging.getLogger(__name__)


class Tmdb(BaseClient):
    name = "tmdb"

    def __init__(self, api_key: str, db, url: str = "https://api.themoviedb.org/3", **kw):
        super().__init__(url, params={"api_key": api_key}, **kw)
        self.db = db
        self.recorder = None          # archive.Recorder while a run's cycle is being recorded

    @staticmethod
    def cache_key(path: str, **params) -> str:
        """The one place the cache/archive key is built (replays depend on it matching)."""
        return "tmdb:" + path + "?" + json.dumps(params, sort_keys=True)

    def cached(self, path: str, max_age_s: float | None = 7 * DAY, **params) -> Any:
        key = self.cache_key(path, **params)
        hit = self.db.cache_get(key, max_age_s)
        if hit is not None:
            if self.recorder is not None:
                self.recorder.add(key, hit)
            return hit
        try:
            body = self.get(path, **params)
        except ApiError as e:
            if self.recorder is not None and e.status == 404:   # some callers turn this into [] uncached
                from ..archive import NOT_FOUND
                self.recorder.add(key, NOT_FOUND)
            raise
        self.db.cache_put(key, body)
        if self.recorder is not None:
            self.recorder.add(key, body)
        return body

    @staticmethod
    def details_path(media_type: str, tmdb_id: int) -> tuple[str, dict]:
        extra = "external_ids,release_dates,keywords" if media_type == "movie" else "external_ids,content_ratings,keywords"
        return f"/{media_type}/{tmdb_id}", {"append_to_response": extra}

    @classmethod
    def details_key(cls, media_type: str, tmdb_id: int) -> str:
        """The cache key `details` reads and writes: the one place it's built for readers of the cache too."""
        path, params = cls.details_path(media_type, tmdb_id)
        return cls.cache_key(path, **params)

    def details(self, media_type: str, tmdb_id: int) -> dict:
        """movie|tv details with external ids and release dates; cached 30 days."""
        """Returns {} for IDs TMDB no longer knows (merged or deleted entries); that answer is cached too."""
        path, params = self.details_path(media_type, tmdb_id)
        try:
            return self.cached(path, 30 * DAY, **params)
        except ApiError as e:
            if "HTTP 404" not in str(e):
                raise
            self.db.cache_put(self.cache_key(path, **params), {})
            return {}

    def find_by_imdb(self, imdb_id: str) -> dict:
        return self.cached(f"/find/{imdb_id}", None, external_source="imdb_id")

    def find_by_tvdb(self, tvdb_id: int | str) -> dict:
        return self.cached(f"/find/{tvdb_id}", None, external_source="tvdb_id")

    # --- list endpoints (cached 7 days) ---------------------------------------------
    def recommendations(self, media_type: str, tmdb_id: int, page: int = 1) -> list[dict]:
        try:
            return self.cached(f"/{media_type}/{tmdb_id}/recommendations", page=page).get("results", [])
        except ApiError as e:
            if "HTTP 404" in str(e):
                return []
            raise

    def discover(self, media_type: str, **params) -> list[dict]:
        return self.cached(f"/discover/{media_type}", **params).get("results", [])

    def trending(self, media_type: str, page: int = 1) -> list[dict]:
        return self.cached(f"/trending/{media_type}/week", 1 * DAY, page=page).get("results", [])

    def tv_status(self, tmdb_id: int) -> dict:
        """TV details without extras, at most a day old: seasons, last/next episode to air.
        Returns {} for IDs TMDB no longer knows; that answer is cached too."""
        try:
            return self.cached(f"/tv/{tmdb_id}", 1 * DAY)
        except ApiError as e:
            if e.status != 404:
                raise
            self.db.cache_put(self.cache_key(f"/tv/{tmdb_id}"), {})
            return {}

    def tv_season(self, tmdb_id: int, season: int) -> dict:
        """One season's episodes (`episode_number`, `air_date`), at most a day old (tv-feedback's abandoned
        check). Returns {} for a season or show TMDB doesn't know; that answer is cached too."""
        path = f"/tv/{int(tmdb_id)}/season/{int(season)}"
        try:
            return self.cached(path, 1 * DAY)
        except ApiError as e:
            if e.status != 404:
                raise
            self.db.cache_put(self.cache_key(path), {})
            return {}

    def search(self, media_type: str, query: str, year: int | None = None, max_age_s: float = 30 * DAY) -> list[dict]:
        params = {"query": query}
        if year:
            params["year" if media_type == "movie" else "first_air_date_year"] = year
        return self.cached(f"/search/{media_type}", max_age_s, **params).get("results", [])

    # --- uncached reads (discord-ask: cached in memory by ask/resolve.py, never in engine.db) -------------
    def fetch(self, path: str, **params) -> Any:
        """One GET with no DB cache and no archive: an interactive caller keeps its own memory cache."""
        return self.get(path, **params)

    def collection(self, collection_id: int) -> dict:
        """A TMDB collection (name, parts with release dates and the adult flag); uncached."""
        return self.fetch(f"/collection/{int(collection_id)}")

    def search_collection(self, query: str) -> list[dict]:
        return self.fetch("/search/collection", query=query).get("results", [])


def interactive_tmdb(api_key: str, db: Any, **kw) -> Tmdb:
    """The client for questions someone is waiting on: no retries (a retry loop would outlast the answer's
    deadline) and a 5 s timeout (review checklist: interactive clients)."""
    return Tmdb(api_key, db, retries=0, timeout=5, **kw)


CONSOLE_PREFIX = "console:"


class ConsoleCacheView:
    """engine.db's caches as the console must use them (plan §2.10, R18).

    Reads see the engine's rows first, then the console's own. Writes always go under a `console:`
    key prefix, so the console never overwrites or adds to what the engine reads:
    - `http_cache`: engine TMDB rows are the inputs of a Monday run (and of the 7 Dec backfill);
    - `id_map`: the console resolves with less information than the engine (no live library), so
      an "unresolved" written under the engine's key would stop the engine trying its own
      fallbacks for that play.
    Everything else is passed through to the DB.
    """

    BUSY_MS = 1000

    def __init__(self, db: Any):
        self._db = db

    def cache_get(self, key: str, max_age_s: float | None) -> Any | None:
        hit = self._db.cache_get(key, max_age_s)
        return hit if hit is not None else self._db.cache_get(CONSOLE_PREFIX + key, max_age_s)

    def cache_put(self, key: str, value: Any) -> None:
        self._best_effort(self._db.cache_put, CONSOLE_PREFIX + key, value)

    def get_id(self, key: str) -> Any:
        row = self._db.get_id(key)
        return row if row is not None else self._db.get_id(CONSOLE_PREFIX + key)

    def put_id(self, key: str, tmdb_id: int | None, media_type: str | None, source: str) -> None:
        self._best_effort(self._db.put_id, CONSOLE_PREFIX + key, tmdb_id, media_type, source)

    def _best_effort(self, fn: Any, *args: Any) -> None:
        """It's only a cache: wait briefly for the lock, and on failure roll back and skip, so a
        busy DB (the old engine's Monday run) never leaves this thread's connection mid-transaction."""
        conn = self._db.conn
        prev = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        conn.execute(f"PRAGMA busy_timeout = {self.BUSY_MS}")
        try:
            fn(*args)
        except sqlite3.OperationalError as e:
            if conn.in_transaction:
                conn.rollback()
            log.info("console cache write skipped (%s)", e)
        finally:
            conn.execute(f"PRAGMA busy_timeout = {int(prev)}")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._db, name)


def cached_details(db: Any, media_type: str, tmdb_id: int) -> dict | None:
    """A title's TMDB details from the cache only, at any age: the fresher of the engine's row and the
    console's own (`console:` prefix), since an old pick's engine row can be months older. Never fetches.
    None when neither has it; {} when TMDB said it doesn't know the id."""
    key = Tmdb.details_key(media_type, tmdb_id)
    conn = getattr(db, "_db", db).conn
    row = conn.execute("SELECT body FROM http_cache WHERE key IN (?, ?) ORDER BY fetched_at DESC, key = ? DESC LIMIT 1",
                       (key, CONSOLE_PREFIX + key, key)).fetchone()     # a tie goes to the engine's row
    return json.loads(row[0]) if row else None
