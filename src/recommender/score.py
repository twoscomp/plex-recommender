"""Phase 3b: hard filters, feature scores, reasons, and per-lane selection (design §4.4-4.6).

Deterministic: the same snapshot, TMDB cache and LLM answers give the same picks (ties -> TMDB ID).
"""

from __future__ import annotations

import datetime as dt
import logging
import math
from collections import Counter
from dataclasses import dataclass, field

from .clients.tmdb import Tmdb
from .config import Config
from .discover import Candidate
from .lanes import keyword_ids, lane_of_details
from .profile import GENRE_NAMES, TasteProfile, genres_of, lang_bucket, year_of

log = logging.getLogger(__name__)


@dataclass
class Scored:
    c: Candidate
    details: dict
    features: dict[str, float]
    score: float
    reason: str
    genres: list[str] = field(default_factory=list)
    new_release: bool = False
    # lineage (observation only)
    main_genre: str | None = None        # the genre bucket feedback multipliers use (T35)
    rank: int | None = None              # 1-based position by score among the lane's survivors
    pick_rank: int | None = None         # 1-based pick order, if picked
    mmr_penalty: float | None = None     # diversity penalty when picked (0 for reserved slots); None if not picked
    slot: str | None = None              # how it was picked: new_release | mmr


# --- exclusion sets from the snapshot ------------------------------------------------
@dataclass
class Exclusions:
    have: set[tuple[str, int]]          # in Radarr/Sonarr/Plex/Seerr/exclusions
    have_tvdb: set[int]
    watched: set[tuple[str, int]]
    recommended: set[tuple[str, int]]   # ever picked by the engine (live runs only)
    watchers: dict[tuple[str, int], int] = field(default_factory=dict)  # distinct users per title


def build_exclusions(snap: dict, recommended: set[tuple[str, int]], watched_pct: int) -> Exclusions:
    have: set[tuple[str, int]] = set()
    have_tvdb: set[int] = set()
    for m in snap["radarr"]:
        have.add(("movie", m["tmdb_id"]))
    for s in snap["sonarr"]:
        if s["tmdb_id"]:
            have.add(("tv", s["tmdb_id"]))
        have_tvdb.add(s["tvdb_id"])
    for role, mt in (("movies", "movie"), ("anime_movies", "movie"), ("tv", "tv"), ("anime", "tv")):
        for it in snap["library"].get(role, []):
            if it.get("tmdb_id"):
                have.add((mt, it["tmdb_id"]))
            if mt == "tv" and str(it.get("tvdb_id") or "").isdigit():
                have_tvdb.add(int(it["tvdb_id"]))
    for r in snap["requests"]:
        have.add((r["media_type"], r["tmdb_id"]))
    have |= {("movie", t) for t in snap["exclusions"]["movie"]}
    have_tvdb |= set(snap["exclusions"]["tv_tvdb"])
    watched = {(p["media_type"], p["tmdb_id"]) for p in snap["plays"]
               if p["media_type"] == "tv" or p["percent_complete"] >= watched_pct}
    users: dict[tuple[str, int], set] = {}
    for p in snap["plays"]:
        if p["media_type"] == "tv" or p["percent_complete"] >= 50:
            users.setdefault((p["media_type"], p["tmdb_id"]), set()).add(p["user"])
    return Exclusions(have, have_tvdb, watched, recommended, {k: len(v) for k, v in users.items()})


# --- release checks -------------------------------------------------------------------
def movie_released(d: dict, today: dt.date, grace_days: int) -> bool:
    found_any = False
    for country in (d.get("release_dates") or {}).get("results", []):
        for rd in country.get("release_dates", []):
            found_any = True
            day = dt.date.fromisoformat(rd["release_date"][:10])
            if rd.get("type") in (4, 5, 6) and day <= today:
                return True
            if rd.get("type") in (2, 3) and day <= today - dt.timedelta(days=grace_days):
                return True
    if not found_any and d.get("release_date"):
        return dt.date.fromisoformat(d["release_date"]) <= today - dt.timedelta(days=365)
    return False


def season1_aired(d: dict) -> bool:
    last = d.get("last_episode_to_air")
    if not last:
        return False
    if d.get("status") in ("Ended", "Canceled") or last.get("season_number", 0) > 1:
        return True
    s1 = next((s for s in d.get("seasons", []) if s.get("season_number") == 1), None)
    return bool(s1) and last.get("season_number") == 1 and last.get("episode_number", 0) >= s1.get("episode_count", 1)


def franchise_ok(d: dict, tmdb: Tmdb, ex: Exclusions) -> bool:
    """A franchise entry is fine if it's the first film, or the server already has/watched any part."""
    coll = d.get("belongs_to_collection")
    if not coll:
        return True
    parts = tmdb.cached(f"/collection/{coll['id']}", 30 * 86400).get("parts", [])
    if any(("movie", p["id"]) in ex.have or ("movie", p["id"]) in ex.watched for p in parts):
        return True
    dated = sorted((p.get("release_date") or "9999", p["id"]) for p in parts if p.get("release_date"))
    return not dated or dated[0][1] == d["id"]


def anticipated_sequel(d: dict, tmdb: Tmdb, ex: Exclusions, today: dt.date, f) -> bool:
    """Unreleased sequel worth adding early: an earlier part was watched by enough people here,
    and the theatrical release is near or past. Radarr waits for a real release before grabbing."""
    coll, rel = d.get("belongs_to_collection"), d.get("release_date")
    if not coll or not rel:
        return False
    if dt.date.fromisoformat(rel) > today + dt.timedelta(days=f.anticipated_days_before):
        return False
    parts = tmdb.cached(f"/collection/{coll['id']}", 30 * 86400).get("parts", [])
    earlier = [p for p in parts if p["id"] != d["id"] and (p.get("release_date") or "9999") < rel]
    return any(ex.watchers.get(("movie", p["id"]), 0) >= f.anticipated_min_watchers for p in earlier)


# --- scoring --------------------------------------------------------------------------
def bayes(vote_avg: float, votes: int, m: float, prior: float) -> float:
    return (votes * vote_avg + m * prior) / (votes + m)


def taste_match(genres: list[int], lang: str, p: TasteProfile) -> float:
    names = [GENRE_NAMES.get(g) for g in genres if GENRE_NAMES.get(g)]
    if names and p.genres:
        pnorm = math.sqrt(sum(v * v for v in p.genres.values()))
        dot = sum(p.genres.get(n, 0) for n in names) / len(names)
        cos = dot / (pnorm * math.sqrt(1 / len(names))) if pnorm else 0.0
    else:
        cos = 0.0
    top = max(p.languages.values(), default=1) or 1
    lang_fit = math.sqrt(p.languages.get(lang, 0) / top)
    return 0.7 * min(1.0, cos) + 0.3 * lang_fit


def reason_for(s_feats: dict, c: Candidate, seed_titles: dict[int, tuple[str, int]], top_genre: str | None) -> str:
    if c.seeds:
        best = max(c.seeds, key=lambda k: (c.seeds[k], -k))
        title, n = seed_titles.get(best, ("a favourite", 0))
        who = f"{n} people watched" if n > 1 else "someone watched"
        others = len(c.seeds) - 1
        tail = f" (and {others} other favourite{'s' if others > 1 else ''})" if others else ""
        return f"Because {who} {title}{tail}"
    if "llm" in c.sources and c.llm_why:
        return c.llm_why.strip().rstrip(".")
    if "discover" in c.sources:
        decade = f"{c.year // 10 * 10}s " if c.year else ""
        return f"Highly rated {top_genre or ''} from the {decade}".replace("  ", " ").strip()
    if "anticipated" in c.sources:
        return "Coming soon: the next part of a series people here watched"
    if "new_release" in c.sources:
        return "New this year"
    if "trending" in c.sources:
        return "Trending this week"
    return ""


def score_lane(lane: str, cands: list[Candidate], profile: TasteProfile, tmdb: Tmdb, ex: Exclusions,
               cfg: Config, today: dt.date) -> tuple[list[Scored], Counter]:
    f, sc = cfg.filters, cfg.scoring
    drops: Counter = Counter()
    survivors: list[tuple[Candidate, dict]] = []

    def drop(c: Candidate, why: str) -> None:
        drops[why] += 1
        c.drop_reason = why

    for c in cands:
        # cheap checks first (no TMDB call)
        if c.adult:
            drop(c, "adult"); continue
        if c.key in ex.have:
            drop(c, "already_have"); continue
        if c.key in ex.recommended:
            drop(c, "recommended_before"); continue
        if c.key in ex.watched:
            drop(c, "watched"); continue
        if set(c.genre_ids) & set(f.exclude_genres):
            drop(c, "excluded_genre"); continue
        min_votes = f.min_votes_movie if c.media_type == "movie" else f.min_votes_tv
        if c.vote_count < min_votes:
            drop(c, "too_few_votes"); continue
        floor = f.min_rating_anime if lane.startswith("anime") else f.min_rating
        if c.vote_average < floor or bayes(c.vote_average, c.vote_count, 50, sc.bayes_c) < f.min_bayes:
            drop(c, "low_rating"); continue
        d = tmdb.details(c.media_type, c.tmdb_id)
        if not d:
            drop(c, "tmdb_missing"); continue
        if d.get("adult"):
            drop(c, "adult"); continue
        if lane_of_details(c.media_type, d) != lane:
            drop(c, "lane_mismatch"); continue
        if keyword_ids(d) & set(f.exclude_keywords):
            drop(c, "excluded_keyword"); continue
        if c.media_type == "movie":
            if f.franchise_rule and not franchise_ok(d, tmdb, ex):
                drop(c, "mid_franchise"); continue
            if (d.get("runtime") or 999) < f.min_runtime_movie:
                drop(c, "short"); continue
            if not movie_released(d, today, f.theatrical_grace_days):
                if not (f.anticipated_sequels and anticipated_sequel(d, tmdb, ex, today, f)):
                    drop(c, "not_released"); continue
                c.sources.add("anticipated")
        else:
            tvdb = (d.get("external_ids") or {}).get("tvdb_id")
            if not tvdb:
                drop(c, "no_tvdb_id"); continue
            if tvdb in ex.have_tvdb:
                drop(c, "already_have"); continue
            if not season1_aired(d):
                drop(c, "not_released"); continue
        survivors.append((c, d))

    # Reverse affinity: does the candidate's own TMDB recommendation list contain the server's
    # favourites? Gives titles found by discover/trending/LLM the same footing as seed_recs ones.
    seed_rank = {(s.media_type, s.tmdb_id): s.rank_score for s in profile.seeds}
    for c, _ in survivors:
        recs = tmdb.recommendations(c.media_type, c.tmdb_id, 1)
        hits = [(pos, r["id"]) for pos, r in enumerate(recs) if (c.media_type, r["id"]) in seed_rank]
        if not recs or not hits:
            continue
        norm = sum(1 / (1 + pos / 20) for pos in range(len(recs)))
        for pos, sid in hits:
            share = seed_rank[(c.media_type, sid)] * (1 / (1 + pos / 20)) / norm
            c.seed_affinity += share
            c.seeds[sid] = c.seeds.get(sid, 0) + share
            c.seeds_rev[sid] = c.seeds_rev.get(sid, 0) + share

    seed_titles = {s.tmdb_id: (s.title, s.engagers) for s in profile.seeds}
    seed_engagers = {s.tmdb_id: s.engagers for s in profile.seeds}
    # sqrt compresses the gap between the strongest favourite's recommendations and the rest
    top_aff = max((math.sqrt(c.seed_affinity) for c, _ in survivors), default=0) or 1
    votes = sorted((d.get("vote_count") or c.vote_count) for c, d in survivors)
    m = sc.bayes_m or max(50.0, float(votes[len(votes) // 2]) if votes else 50.0)
    top_votes = max((math.log1p(v) for v in votes), default=0) or 1
    breadth_raw = {c.key: math.log1p(sum(seed_engagers.get(k, 0) for k in c.seeds)) for c, _ in survivors}
    top_breadth = max(breadth_raw.values(), default=0) or 1
    top_genre = next(iter(profile.genres), None)

    lo, hi = sc.saturation_votes.get(lane, [3000, 20000])
    a0, a1 = sc.saturation_age_years

    def released_on(c: Candidate, d: dict) -> dt.date | None:
        if c.media_type == "movie":
            days = [dt.date.fromisoformat(rd["release_date"][:10])
                    for ctry in (d.get("release_dates") or {}).get("results", [])
                    for rd in ctry.get("release_dates", []) if rd.get("type") in (4, 5)]
            if days:
                return min(days)
        date = d.get("release_date") or d.get("first_air_date")
        return dt.date.fromisoformat(date) if date else None

    out = []
    for c, d in survivors:
        g = genres_of(d)
        y = year_of(d) or today.year
        nvotes = d.get("vote_count") or c.vote_count
        q = bayes(d.get("vote_average") or c.vote_average, nvotes, m, sc.bayes_c)
        feats = {
            "seed_affinity": math.sqrt(c.seed_affinity) / top_aff,
            "taste": taste_match(g, lang_bucket(d), profile),
            "quality": min(1.0, max(0.0, (q - 5) / 4)),
            "breadth": breadth_raw[c.key] / top_breadth,
            "freshness": 0.5 ** (max(0, today.year - y) / 4),
            # hidden gem: fewer votes (less likely seen elsewhere), but only as much as the quality earns
            "discovery": (1 - math.log1p(nvotes) / top_votes) * min(1.0, max(0.0, (q - 5) / 4)),
        }
        rel = released_on(c, d)
        age = (today - rel).days / 365.25 if rel else 99
        vote_ramp = min(1.0, max(0.0, math.log(max(nvotes, 1) / lo) / math.log(hi / lo)))
        feats["saturation"] = vote_ramp * min(1.0, max(0.0, (age - a0) / (a1 - a0)))
        window = cfg.discover.new_release_days_movie if c.media_type == "movie" else cfg.discover.new_release_days_tv
        is_new = (rel is not None and 0 <= (today - rel).days <= window) or "anticipated" in c.sources
        score = sum(sc.weights.get(k, 0) * v for k, v in feats.items())
        main_genre = next((GENRE_NAMES[x] for x in g if GENRE_NAMES.get(x) in profile.genres), top_genre)
        out.append(Scored(c=c, details=d, features={k: round(v, 4) for k, v in feats.items()},
                          score=round(score, 5), reason=reason_for(feats, c, seed_titles, main_genre),
                          genres=[GENRE_NAMES.get(x, str(x)) for x in g], new_release=is_new,
                          main_genre=main_genre))
    out.sort(key=lambda s: (-s.score, s.c.tmdb_id))
    for i, s in enumerate(out, 1):
        s.rank = i
    return out, drops


def _similarity(a: Scored, b: Scored) -> float:
    """Half genre overlap, half shared top seeds (so picks don't all come from one favourite)."""
    top = lambda s: set(sorted(s.c.seeds, key=lambda k: (-s.c.seeds[k], k))[:3])
    return 0.5 * _jaccard(a.genres, b.genres) + 0.5 * _jaccard(list(top(a)), list(top(b)))


def select(scored: list[Scored], cap: int, diversity_lambda: float, new_release_slots: int = 0) -> list[Scored]:
    """Reserved slots first: the best new releases (if any qualify). Then greedy MMR:
    next pick = argmax(score - lambda * max similarity to the picks so far)."""
    for s in scored:                     # a second select on the same list mustn't inherit the first one's marks
        s.slot = s.pick_rank = s.mmr_penalty = None
    picks: list[Scored] = [s for s in scored if s.new_release][: min(new_release_slots, cap)]
    for s in picks:
        s.slot, s.mmr_penalty = "new_release", 0.0
    pool = [s for s in scored if s not in picks]
    while pool and len(picks) < cap:
        def mmr(s: Scored) -> tuple[float, int]:
            sim = max((_similarity(s, p) for p in picks), default=0.0)
            return (-(s.score - diversity_lambda * sim), s.c.tmdb_id)
        best = min(pool, key=mmr)
        best.slot = "mmr"
        best.mmr_penalty = round(diversity_lambda * max((_similarity(best, p) for p in picks), default=0.0), 5)
        picks.append(best)
        pool.remove(best)
    for i, s in enumerate(picks, 1):
        s.pick_rank = i
    return picks


def _jaccard(a: list[str], b: list[str]) -> float:
    sa, sb = set(a), set(b)
    return len(sa & sb) / len(sa | sb) if sa | sb else 0.0
