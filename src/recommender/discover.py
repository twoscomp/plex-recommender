"""Phase 3a: candidate pools per lane, with source attribution (design §4.3)."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

from .clients.tmdb import Tmdb
from .config import Config
from .lanes import lane_of, media_type_of
from .profile import GENRE_NAMES, TasteProfile

log = logging.getLogger(__name__)

NAME_TO_MOVIE_GENRE = {v: k for k, v in GENRE_NAMES.items()}
# movie genre -> TMDB TV genre for /discover/tv
TV_GENRE = {28: 10759, 12: 10759, 878: 10765, 14: 10765, 10752: 10768}
LANG_CODES = {"en": ["en"], "ko": ["ko"], "zh": ["zh", "cn"], "ja": ["ja"], "hi": ["hi", "ta", "te"],
              "es": ["es"], "fr": ["fr"], "th": ["th"]}


@dataclass
class Candidate:
    tmdb_id: int
    media_type: str
    lane: str
    title: str
    year: int | None
    genre_ids: list[int]
    language: str
    vote_average: float
    vote_count: int
    popularity: float
    adult: bool
    sources: set[str] = field(default_factory=set)
    seed_affinity: float = 0.0
    seeds: dict[int, float] = field(default_factory=dict)  # seed tmdb_id -> contribution (both directions)
    llm_why: str | None = None
    # lineage (observation only: nothing below changes a decision)
    seeds_fwd: dict[int, float] = field(default_factory=dict)   # found in the seed's own recommendations
    seeds_rev: dict[int, float] = field(default_factory=dict)   # the seed is in this title's recommendations
    drop_reason: str | None = None                               # why it left the lane, if it did

    @property
    def key(self) -> tuple[str, int]:
        return (self.media_type, self.tmdb_id)


def _from_result(r: dict, media_type: str) -> tuple[Candidate, str]:
    date = r.get("release_date") or r.get("first_air_date") or ""
    genre_ids = r.get("genre_ids") or [g["id"] for g in r.get("genres", [])]
    lang = r.get("original_language", "")
    c = Candidate(
        tmdb_id=r["id"], media_type=media_type, lane=lane_of(media_type, genre_ids, lang),
        title=r.get("title") or r.get("name") or "?", year=int(date[:4]) if date[:4].isdigit() else None,
        genre_ids=list(genre_ids), language=lang,
        vote_average=float(r.get("vote_average") or 0), vote_count=int(r.get("vote_count") or 0),
        popularity=float(r.get("popularity") or 0), adult=bool(r.get("adult")),
    )
    return c, c.lane


class Pool:
    def __init__(self, lane: str):
        self.lane = lane
        self.items: dict[tuple[str, int], Candidate] = {}

    def add(self, r: dict, media_type: str, source: str) -> Candidate | None:
        c, lane = _from_result(r, media_type)
        if lane != self.lane:
            return None
        existing = self.items.setdefault(c.key, c)
        existing.sources.add(source)
        return existing


def _bayes(c: Candidate, m: float = 500, prior: float = 6.8) -> float:
    return (c.vote_count * c.vote_average + m * prior) / (c.vote_count + m)


def discover_lane(lane: str, profile: TasteProfile, tmdb: Tmdb, cfg: Config,
                  llm_suggestions: list[dict] | None = None, today=None,
                  overflow: list[Candidate] | None = None) -> list[Candidate]:
    """The lane's candidate pool. Candidates cut by `max_candidates_per_lane` are appended to
    `overflow` (if given) with drop reason `pool_cap`, so lineage can account for them."""
    mt = media_type_of(lane)
    pool = Pool(lane)
    d = cfg.discover

    # seed_recs: TMDB item-to-item recommendations of what the server engaged with.
    # Each seed spreads its rank_score over its recommendations (earlier = more), so a title
    # recommended by several favourites beats one recommended only by the biggest favourite.
    for seed in profile.seeds:
        hits: list[tuple[Candidate, float]] = []
        for page in range(1, d.seed_rec_pages + 1):
            for pos, r in enumerate(tmdb.recommendations(seed.media_type, seed.tmdb_id, page)):
                c = pool.add(r, seed.media_type, "seed_recs")
                if c is not None:
                    hits.append((c, 1 / (1 + (pos + 20 * (page - 1)) / 20)))
        total = sum(w for _, w in hits) or 1
        for c, w in hits:
            share = seed.rank_score * w / total
            c.seed_affinity += share
            c.seeds[seed.tmdb_id] = c.seeds.get(seed.tmdb_id, 0) + share
            c.seeds_fwd[seed.tmdb_id] = c.seeds_fwd.get(seed.tmdb_id, 0) + share

    # discover: top-rated within the lane's favourite genres and languages
    floor = 300 if mt == "movie" else 100
    anime = lane.startswith("anime")
    genres = [NAME_TO_MOVIE_GENRE[g] for g in profile.genres if g in NAME_TO_MOVIE_GENRE][: d.discover_genres]
    langs = [l for l in profile.languages if l in LANG_CODES][: d.discover_languages] or ["en"]
    if anime:
        langs = ["ja", "zh"]
    for g in genres:
        gid = TV_GENRE.get(g, g) if mt == "tv" else g
        with_genres = f"16,{gid}" if anime and gid != 16 else str(gid)
        for lb in langs:
            for code in LANG_CODES[lb][:1]:
                for r in tmdb.discover(mt, with_genres=with_genres, with_original_language=code,
                                       sort_by="vote_average.desc", **{"vote_count.gte": floor // (3 if code != "en" else 1)},
                                       include_adult="false", page=1):
                    pool.add(r, mt, "discover")

    # new releases: big titles enter the pool as soon as they can be downloaded
    import datetime as _dt
    today = today or _dt.date.today()
    if mt == "movie":
        since = (today - _dt.timedelta(days=d.new_release_days_movie)).isoformat()
        q = {"release_date.gte": since, "release_date.lte": today.isoformat(), "with_release_type": "4|5",
             "sort_by": "popularity.desc", "vote_count.gte": 50, "include_adult": "false"}
    else:
        since = (today - _dt.timedelta(days=d.new_release_days_tv)).isoformat()
        q = {"first_air_date.gte": since, "first_air_date.lte": today.isoformat(),
             "sort_by": "popularity.desc", "vote_count.gte": 20}
    if anime:
        q["with_genres"] = "16"
    for page in range(1, d.new_release_pages + 1):
        for r in tmdb.discover(mt, page=page, **q):
            pool.add(r, mt, "new_release")

    # trending this week
    for page in range(1, d.trending_pages + 1):
        for r in tmdb.trending(mt, page):
            pool.add(r, mt, "trending")

    # llm deep cuts (already resolved to TMDB results)
    for s in llm_suggestions or []:
        c = pool.add(s["result"], mt, "llm")
        if c is not None:
            c.llm_why = s.get("why")

    items = list(pool.items.values())
    if len(items) > d.max_candidates_per_lane:
        top_aff = max((c.seed_affinity for c in items), default=1) or 1
        pre = lambda c: (0.6 * c.seed_affinity / top_aff + 0.4 * (_bayes(c) - 5) / 4
                         + (1 if {"llm", "new_release"} & c.sources else 0))
        ordered = sorted(items, key=lambda c: (-pre(c), c.tmdb_id))
        items = ordered[: d.max_candidates_per_lane]
        if overflow is not None:
            for c in ordered[d.max_candidates_per_lane:]:
                c.drop_reason = "pool_cap"
                overflow.append(c)
    log.info("lane %s: %d candidates (%s)", lane, len(items),
             ", ".join(f"{s} {sum(s in c.sources for c in items)}" for s in ("seed_recs", "discover", "new_release", "trending", "llm")))
    return sorted(items, key=lambda c: c.tmdb_id)
