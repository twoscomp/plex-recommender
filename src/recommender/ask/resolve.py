"""Title resolution for discord-ask (plan §2.5, spec A3): every title shown is exactly one real TMDB entry.

- `resolve(title, year, media_type)`: a candidate matches when its normalised title or original title equals the
  normalised name. Then an exact year wins if it's unique, else a year one off if that's unique (each checked with
  TMDB's year-filtered search, so the check is complete for that year); with no year, only a unique exact-title
  match on the first page of TMDB's search (20 results, the most popular first: a rarer namesake further down
  isn't seen, but whatever is chosen is still a real entry with that exact title). Anything else (none, or more than one) is dropped. There's no fuzzy matching and no
  "closest" result: an invented title is never corrected into a real, similar one (A3.1). Adult entries are
  dropped (A3.7).
- `exact_matches(query)`: a typed title looked up with no model (status and "request X" questions): the exact
  normalised matches across movies and shows, at most 5, the most popular on TMDB first.
- `target_facts`, `collection`, `collection_by_name`, `catch_up_parts`, `franchise_parts`: the target title's TMDB
  facts and its collection (A3.3, A3.6).

Everything is read through `Tmdb.fetch` (no DB cache) and kept in a bounded in-memory TTL cache, so nothing is
written to `engine.db`. TMDB unreachable or refusing us (a transport error, 401/403, 429, 5xx, or a body that isn't
JSON) raises `Unavailable` (A7.6), status-only. A 400/404/422 about one title drops that title only.
"""

from __future__ import annotations

import datetime as dt
import math
import threading
import time
import unicodedata
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from ..clients.base import ApiError
from ..ids import norm_title

MAX_LOOKUP = 5
PARALLEL = 6
OVERVIEW_CHARS = 600


class Unavailable(RuntimeError):
    """TMDB couldn't be reached; the message is status-only."""


class TtlCache:
    """A bounded, thread-safe LRU cache whose entries expire after `ttl_s`."""

    def __init__(self, max_entries: int = 2000, ttl_s: float = 12 * 3600, clock: Callable[[], float] = time.monotonic):
        self.max_entries, self.ttl_s, self.clock = max_entries, ttl_s, clock
        self._data: OrderedDict[Any, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Any) -> Any | None:
        with self._lock:
            hit = self._data.get(key)
            if hit is None:
                return None
            if self.clock() - hit[0] > self.ttl_s:
                del self._data[key]
                return None
            self._data.move_to_end(key)
            return hit[1]

    def put(self, key: Any, value: Any) -> None:
        with self._lock:
            self._data[key] = (self.clock(), value)
            self._data.move_to_end(key)
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)

    def __len__(self) -> int:
        return len(self._data)


def norm(title: str) -> str:
    """`ids.norm_title` after folding accents, so "Amélie" and "Amelie" are the same title."""
    folded = "".join(c for c in unicodedata.normalize("NFKD", title or "") if not unicodedata.combining(c))
    return norm_title(folded)


def _collection_norm(name: str) -> str:
    """A collection name without a leading "the" or a trailing "collection": "The Avengers Collection" and
    "Avengers" are the same franchise; "Aveng" is not."""
    n = norm(name)
    n = n[: -len(" collection")] if n.endswith(" collection") else n
    return n[len("the "):] if n.startswith("the ") else n


@dataclass(frozen=True)
class Title:
    media_type: str                   # movie | tv
    tmdb_id: int
    title: str                        # TMDB's title, not the asker's or the model's spelling
    year: int | None
    release_date: str | None          # YYYY-MM-DD (first air date for shows)


@dataclass(frozen=True)
class Target:
    title: Title
    status: str | None                # TMDB's status: Released, Post Production, ...
    overview: str
    collection_id: int | None
    collection_name: str | None
    new: bool                         # out within new_title_days, or not out yet (A3.6 warning)


def _date(item: dict) -> str | None:
    d = item.get("release_date") or item.get("first_air_date") or ""
    return d if len(d) >= 10 else None


def _title(item: dict, media_type: str) -> Title:
    d = _date(item)
    return Title(media_type, int(item["id"]), item.get("title") or item.get("name") or "",
                 int(d[:4]) if d else None, d)


def _latin(name: str) -> bool:
    """True unless the name has letters that `norm` would throw away (CJK, Cyrillic, ...): such a name would
    shrink to a fragment ("ドラゴンボールZ" to "z") and match titles it isn't."""
    folded = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
    return not any(c.isalpha() and not c.isascii() and "LATIN" not in unicodedata.name(c, "") for c in folded)


def _names(item: dict) -> set[str]:
    return {norm(n) for k in ("title", "name", "original_title", "original_name")
            if (n := item.get(k)) and isinstance(n, str) and _latin(n)} - {""}


def _release_key(t: Title) -> tuple:
    return (t.release_date is None, t.release_date or "", t.tmdb_id)


class Resolver:
    def __init__(self, tmdb: Any, cache: TtlCache | None = None, *, new_title_days: int = 365,
                 today: Callable[[], dt.date] = dt.date.today):
        self.tmdb = tmdb
        self.cache = cache if cache is not None else TtlCache()
        self.new_title_days = new_title_days
        self.today = today

    # --- reads -----------------------------------------------------------------------------------------
    def _get(self, path: str, **params) -> Any | None:
        """A TMDB body (a dict) from the memory cache or one uncached GET. None when TMDB says this one request is
        wrong (400, 404, 422): the title is dropped, the answer goes on."""
        key = (path, tuple(sorted(params.items())))
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        try:
            body = self.tmdb.fetch(path, **params)
        except ApiError as e:
            if e.status in (400, 404, 422):
                return None
            raise Unavailable(f"tmdb: {e.status or 'unreachable'}") from None
        except ValueError:                                # a 200 that isn't JSON (a proxy page, a cut-off body)
            raise Unavailable("tmdb: bad response") from None
        if not isinstance(body, dict):
            raise Unavailable("tmdb: bad response")
        self.cache.put(key, body)
        return body

    def _search(self, media_type: str, query: str, year: int | None) -> list[dict]:
        params: dict[str, Any] = {"query": query, "include_adult": "false"}
        if year:
            params["year" if media_type == "movie" else "first_air_date_year"] = year
        body = self._get(f"/search/{media_type}", **params) or {}
        return [r for r in body.get("results") or [] if isinstance(r, dict) and r.get("id") and not r.get("adult")]

    # --- resolution ------------------------------------------------------------------------------------
    def resolve(self, title: str, year: int | None = None, media_type: str | None = None) -> Title | None:
        name = norm(title)
        if not name:
            return None
        types = [media_type] if media_type in ("movie", "tv") else ["movie", "tv"]

        def exact(year_param: int | None) -> list[Title]:
            out: dict[tuple[str, int], Title] = {}
            for mt in types:
                for r in self._search(mt, title, year_param):
                    if name in _names(r):
                        t = _title(r, mt)
                        out[(mt, t.tmdb_id)] = t
            return list(out.values())

        if year is None:
            found = exact(None)
            return found[0] if len(found) == 1 else None
        same = [t for t in exact(year) if t.year == year]
        if len(same) == 1:
            return same[0]
        if same:
            return None                                   # two exact matches in the same year: ambiguous
        near = [t for y in (year - 1, year + 1) for t in exact(y) if t.year == y]
        return near[0] if len(near) == 1 else None

    def resolve_many(self, items: Iterable[tuple[str, int | None, str | None]]) -> list[Title | None]:
        """`resolve` for several names at once, up to PARALLEL in worker threads; results in input order."""
        items = list(items)
        if not items:
            return []
        with ThreadPoolExecutor(max_workers=min(PARALLEL, len(items))) as pool:
            return list(pool.map(lambda i: self.resolve(*i), items))

    def exact_matches(self, query: str, media_type: str | None = None) -> tuple[list[Title], int]:
        """(the MAX_LOOKUP most popular exact matches, most popular first; how many there were in all), so an answer
        can say how many it left out. Popularity is TMDB's own (the order its search uses): "Severance" means the
        2022 show, not the five older films of that name (T17, found in the live smoke test)."""
        name = norm(query)
        if not name:
            return [], 0
        out: dict[tuple[str, int], tuple[float, Title]] = {}
        for mt in ([media_type] if media_type in ("movie", "tv") else ["movie", "tv"]):
            for r in self._search(mt, query, None):
                if name in _names(r):
                    t = _title(r, mt)
                    pop = r.get("popularity")
                    ok = isinstance(pop, (int, float)) and not isinstance(pop, bool) and math.isfinite(pop)
                    out[(mt, t.tmdb_id)] = (float(pop) if ok else 0.0, t)   # NaN would make the order arbitrary
        ranked = sorted(out.values(), key=lambda pt: (-pt[0], _release_key(pt[1])))
        return [t for _, t in ranked[:MAX_LOOKUP]], len(ranked)

    # --- targets and collections ------------------------------------------------------------------------
    def target_facts(self, t: Title) -> Target | None:
        d = self._get(f"/{t.media_type}/{t.tmdb_id}")
        if not d or d.get("adult"):
            return None
        title = _title(d, t.media_type)
        coll = d.get("belongs_to_collection") or {}
        return Target(title=title, status=d.get("status"), overview=(d.get("overview") or "")[:OVERVIEW_CHARS],
                      collection_id=int(coll["id"]) if coll.get("id") else None, collection_name=coll.get("name"),
                      new=self._is_new(title.release_date))

    def title_of(self, media_type: str, tmdb_id: int) -> Title | None:
        """TMDB's title and year for an id (memory-cached), e.g. for a Seerr request row that has no title."""
        if media_type not in ("movie", "tv"):
            return None
        d = self._get(f"/{media_type}/{int(tmdb_id)}")
        if not d or d.get("adult"):
            return None
        return _title(d, media_type)

    def _is_new(self, release_date: str | None) -> bool:
        if release_date is None:
            return True                                   # no date yet: not out
        try:
            d = dt.date.fromisoformat(release_date[:10])
        except ValueError:
            return True
        return d > self.today() - dt.timedelta(days=self.new_title_days)

    def collection(self, collection_id: int) -> tuple[str, list[Title]] | None:
        """(name, parts in release order); adult parts dropped. None if TMDB doesn't know it."""
        body = self._get(f"/collection/{int(collection_id)}")
        if not body:
            return None
        parts = [_title(p, "movie") for p in body.get("parts") or []
                 if isinstance(p, dict) and p.get("id") and not p.get("adult") and p.get("media_type", "movie") == "movie"]
        return body.get("name") or "", sorted(parts, key=_release_key)

    def collection_by_name(self, franchise: str) -> int | None:
        """A collection whose name is exactly the franchise (a leading "The" and a trailing "Collection" ignored on
        both sides); a partial name doesn't match, and two exact matches are ambiguous."""
        want = _collection_norm(franchise)
        if not want:
            return None
        body = self._get("/search/collection", query=franchise) or {}
        hits = [r for r in body.get("results") or []
                if isinstance(r, dict) and r.get("id") and not r.get("adult") and _collection_norm(r.get("name") or "") == want]
        return int(hits[0]["id"]) if len(hits) == 1 else None


def catch_up_parts(parts: list[Title], target: Title) -> list[Title]:
    """What comes before the target: parts released before its release date, the target itself left out.
    Without a target date, every dated part counts as before it."""
    cut = target.release_date
    return [p for p in parts if (p.media_type, p.tmdb_id) != (target.media_type, target.tmdb_id)
            and p.release_date is not None and (cut is None or p.release_date < cut)]


def franchise_parts(parts: list[Title]) -> list[Title]:
    """A franchise list: every part, unreleased ones included (they show their date)."""
    return list(parts)
