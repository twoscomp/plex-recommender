"""Phase 2: the server's taste, computed from a snapshot. Deterministic: same snapshot -> same profile.

Steps (design §4.2):
  1. engagement per (user, title): movie finished (>=50%) = 1; show = episodes watched / aired, /0.8, capped at 1.
     A Seerr request adds 0.5; the owner's star rating adds +1 (>=8/10) or -1 (<=4/10).
  2. recency decay: x 0.5 ** (age_days / half_life)
  3. per-user normalization: every user's vectors sum to 1; users weighted by sqrt(total engagement),
     capped so no one is above `user_cap` of the total.
  4. genre / language / decade weights + a seed set of the titles the server engaged with most.
Anime (Japanese animation, or anything from the anime libraries) is excluded.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
from collections import defaultdict
from dataclasses import asdict, dataclass, field

from .clients.tmdb import Tmdb

log = logging.getLogger(__name__)

# TMDB TV genres folded onto movie genres so one vocabulary covers both.
TV_GENRE_FOLD = {
    10759: (28, 12),     # Action & Adventure
    10765: (878, 14),    # Sci-Fi & Fantasy
    10768: (10752,),     # War & Politics
}
GENRE_NAMES = {
    28: "Action", 12: "Adventure", 16: "Animation", 35: "Comedy", 80: "Crime", 99: "Documentary",
    18: "Drama", 10751: "Family", 14: "Fantasy", 36: "History", 27: "Horror", 10402: "Music",
    9648: "Mystery", 10749: "Romance", 878: "Science Fiction", 10770: "TV Movie", 53: "Thriller",
    10752: "War", 37: "Western", 10762: "Kids", 10763: "News", 10764: "Reality", 10766: "Soap",
    10767: "Talk",
}
LANG_BUCKETS = {"en": "en", "ko": "ko", "zh": "zh", "cn": "zh", "ja": "ja", "hi": "hi", "es": "es",
                "fr": "fr", "th": "th", "ta": "hi", "te": "hi"}
ASIAN = {"ko", "zh", "ja", "th", "hi"}
ANIME_ROLES = {"anime", "anime_movies"}


def genres_of(details: dict) -> list[int]:
    out: list[int] = []
    for g in details.get("genres", []):
        for gid in TV_GENRE_FOLD.get(g["id"], (g["id"],)):
            if gid not in out:
                out.append(gid)
    return out


def lang_bucket(details: dict) -> str:
    return LANG_BUCKETS.get(details.get("original_language", ""), "other")


def year_of(details: dict) -> int | None:
    d = details.get("release_date") or details.get("first_air_date") or ""
    return int(d[:4]) if d[:4].isdigit() else None


def is_anime(details: dict) -> bool:
    return details.get("original_language") == "ja" and 16 in genres_of(details)


def episodes_aired(details: dict) -> int:
    last = details.get("last_episode_to_air") or {}
    n = details.get("number_of_episodes") or 0
    if last and details.get("status") == "Returning Series":
        # number_of_episodes can include announced-but-unaired episodes
        seasons = [s for s in details.get("seasons", []) if s.get("season_number", 0) > 0]
        aired = sum(s.get("episode_count", 0) for s in seasons
                    if s["season_number"] < last.get("season_number", 0))
        aired += last.get("episode_number", 0)
        n = aired or n
    return max(n, 1)


@dataclass
class Seed:
    tmdb_id: int
    media_type: str
    title: str
    year: int | None
    strength: float          # share of the server's total engagement (sums to <=1 over all titles)
    finishers: int           # distinct users who finished it, ever
    genres: list[str]
    language: str


@dataclass
class TasteProfile:
    generated_at: str
    users_counted: int
    genres: dict[str, float]            # genre name -> weight, sums to 1
    languages: dict[str, float]         # bucket -> weight, sums to 1
    decades: dict[str, float]           # "1990s" -> weight, sums to 1
    asian_affinity: float               # share of live-action engagement in Asian languages
    media_mix: dict[str, float]         # movie / tv share of engagement
    user_shares: list[float]            # sorted desc, for checking the cap works
    seeds: list[Seed] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _normalize(d: dict) -> dict:
    total = sum(d.values())
    return {k: v / total for k, v in d.items()} if total else {}


def _cap_shares(raw: dict[str, float], cap: float) -> dict[str, float]:
    """Normalize to sum 1 with no entry above `cap` (water-filling), if feasible."""
    shares = _normalize(raw)
    if cap * len(shares) < 1:
        return shares
    capped: set[str] = set()
    for _ in range(len(shares)):
        over = {k for k, v in shares.items() if v > cap + 1e-12} - capped
        if not over:
            break
        capped |= over
        free = 1 - cap * len(capped)
        rest = _normalize({k: raw[k] for k in shares if k not in capped})
        shares = {k: (cap if k in capped else rest[k] * free) for k in shares}
    return shares


def build_profile(snap: dict, tmdb: Tmdb, *, half_life_days: float = 120, user_cap: float = 0.15,
                  seeds_movies: int = 25, seeds_tv: int = 15, now: float | None = None) -> TasteProfile:
    now = now or dt.datetime.fromisoformat(snap["collected_at"]).timestamp()

    def decay(ts: float) -> float:
        return 0.5 ** (max(0.0, now - ts) / 86400 / half_life_days)

    details: dict[tuple[str, int], dict] = {}

    def det(mt: str, tid: int) -> dict:
        if (mt, tid) not in details:
            details[(mt, tid)] = tmdb.details(mt, tid)
        return details[(mt, tid)]

    # --- 1+2: engagement per (user, title), decayed by last activity ---------------
    movie_best: dict[tuple, tuple[int, float]] = {}            # (user, id) -> (max pct, last date)
    show_eps: dict[tuple, dict[str, float]] = defaultdict(dict)  # (user, id) -> {episode_key: date}
    anime_titles: set[tuple[str, int]] = set()
    for p in snap["plays"]:
        key = (p["media_type"], p["tmdb_id"])
        if p["role"] in ANIME_ROLES:
            anime_titles.add(key)
            continue
        uk = (p["user"], p["media_type"], p["tmdb_id"])
        if p["media_type"] == "movie":
            pct, last = movie_best.get(uk, (0, 0.0))
            movie_best[uk] = (max(pct, p["percent_complete"]), max(last, p["date"]))
        elif p["percent_complete"] >= 50 and p["episode_key"]:
            eps = show_eps[uk]
            eps[p["episode_key"]] = max(eps.get(p["episode_key"], 0.0), p["date"])

    raw: dict[tuple, float] = defaultdict(float)   # (user, mt, id) -> decayed engagement
    finished: dict[tuple[str, int], set[str]] = defaultdict(set)
    for (user, mt, tid), (pct, last) in movie_best.items():
        if pct >= 50:
            raw[(user, mt, tid)] += decay(last)
            finished[(mt, tid)].add(user)
    for (user, mt, tid), eps in show_eps.items():
        if not det(mt, tid):
            continue
        ratio = len(eps) / episodes_aired(det(mt, tid))
        raw[(user, mt, tid)] += min(1.0, ratio / 0.8) * decay(max(eps.values()))
        if ratio >= 0.8:
            finished[(mt, tid)].add(user)
    for r in snap["requests"]:
        ts = dt.datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")).timestamp()
        raw[(r["user"], r["media_type"], r["tmdb_id"])] += 0.5 * decay(ts)
    for role, mt in (("movies", "movie"), ("tv", "tv")):
        for it in snap["library"].get(role, []):
            rating = it.get("user_rating")
            if rating is not None and it.get("tmdb_id"):
                raw[("__owner_rating__", mt, it["tmdb_id"])] += 1.0 if rating >= 8 else (-1.0 if rating <= 4 else 0.0)

    # drop anime and non-positive entries
    eng: dict[str, dict[tuple[str, int], float]] = defaultdict(dict)
    for (user, mt, tid), w in raw.items():
        if w <= 0 or (mt, tid) in anime_titles or not det(mt, tid) or is_anime(det(mt, tid)):
            continue
        eng[user][(mt, tid)] = w

    # --- 3: user shares ---------------------------------------------------------------
    shares = _cap_shares({u: math.sqrt(sum(t.values())) for u, t in eng.items()}, user_cap)

    # --- 4: aggregate -----------------------------------------------------------------
    genres, langs, decades, media = defaultdict(float), defaultdict(float), defaultdict(float), defaultdict(float)
    title_strength: dict[tuple[str, int], float] = defaultdict(float)
    live_action_asian = live_action_total = 0.0
    for user, titles in eng.items():
        total = sum(titles.values())
        for key, w in titles.items():
            share = shares[user] * w / total
            d = det(*key)
            title_strength[key] += share
            media[key[0]] += share
            gs = genres_of(d) or [0]
            for g in gs:
                genres[GENRE_NAMES.get(g, "Other")] += share / len(gs)
            lb = lang_bucket(d)
            langs[lb] += share
            if (y := year_of(d)) is not None:
                decades[f"{y // 10 * 10}s"] += share
            if 16 not in genres_of(d):
                live_action_total += share
                if lb in ASIAN:
                    live_action_asian += share

    def seeds_for(mt: str, n: int) -> list[Seed]:
        ranked = sorted((k for k in title_strength if k[0] == mt),
                        key=lambda k: (-title_strength[k], k[1]))[:n]
        out = []
        for k in ranked:
            d = det(*k)
            out.append(Seed(
                tmdb_id=k[1], media_type=mt, title=d.get("title") or d.get("name") or "?", year=year_of(d),
                strength=round(title_strength[k], 5), finishers=len(finished.get(k, ())),
                genres=[GENRE_NAMES.get(g, str(g)) for g in genres_of(d)], language=lang_bucket(d),
            ))
        return out

    r = lambda d: {k: round(v, 4) for k, v in sorted(_normalize(d).items(), key=lambda kv: (-kv[1], kv[0]))}
    return TasteProfile(
        generated_at=snap["collected_at"],
        users_counted=len(eng),
        genres=r(genres), languages=r(langs), decades=r(decades),
        asian_affinity=round(live_action_asian / live_action_total, 4) if live_action_total else 0.0,
        media_mix=r(media),
        user_shares=sorted((round(v, 4) for v in shares.values()), reverse=True),
        seeds=seeds_for("movie", seeds_movies) + seeds_for("tv", seeds_tv),
    )


def render(p: TasteProfile) -> str:
    lines = [f"# Taste profile ({p.generated_at[:10]})", "",
             f"Users counted: {p.users_counted}. Top user shares: "
             + ", ".join(f"{s:.0%}" for s in p.user_shares[:8]),
             f"Media mix: " + ", ".join(f"{k} {v:.0%}" for k, v in p.media_mix.items()),
             f"Asian live-action affinity: {p.asian_affinity:.0%}", "", "## Genres", ""]
    lines += [f"- {k}: {v:.1%}" for k, v in p.genres.items() if v >= 0.005]
    lines += ["", "## Languages", ""] + [f"- {k}: {v:.1%}" for k, v in p.languages.items()]
    lines += ["", "## Decades", ""] + [f"- {k}: {v:.1%}" for k, v in sorted(p.decades.items(), reverse=True) if v >= 0.005]
    for mt, label in (("movie", "Movie seeds"), ("tv", "TV seeds")):
        lines += ["", f"## {label}", "", "| # | Title | Year | Strength | Finished by | Genres | Lang |", "|---|---|---|---|---|---|---|"]
        for i, s in enumerate((s for s in p.seeds if s.media_type == mt), 1):
            lines.append(f"| {i} | {s.title} | {s.year or ''} | {s.strength:.2%} | {s.finishers} | {', '.join(s.genres)} | {s.language} |")
    return "\n".join(lines) + "\n"
