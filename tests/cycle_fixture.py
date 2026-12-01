"""A small, deterministic world for running whole cycles in tests (T11 golden test, later replay/preview).

Everything is synthetic: invented viewers, invented titles. `FakeTmdb` answers every endpoint the
pipeline uses from a seeded RNG keyed by the request, so the same request always gets the same answer
and a cycle is reproducible. The titles are varied enough to exercise every filter: adult, vote counts,
ratings, franchises, unreleased films, unaired seasons, missing TVDB ids, stand-up and anime keywords.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
from pathlib import Path

TODAY = dt.date(2026, 11, 29)
COLLECTED_AT = "2026-11-29T16:00:00+00:00"
HERE = Path(__file__).parent / "fixtures" / "cycle_small"

MOVIE_IDS = range(1000, 1240)
TV_IDS = range(2000, 2160)
MOVIE_GENRES = [28, 12, 35, 80, 18, 14, 27, 9648, 10749, 878, 53, 10752, 37, 99, 10751, 36]
TV_GENRES = [10759, 35, 80, 18, 10765, 9648, 10768, 10751, 99, 37]
NAMES = {28: "Action", 12: "Adventure", 16: "Animation", 35: "Comedy", 80: "Crime", 99: "Documentary",
         18: "Drama", 10751: "Family", 14: "Fantasy", 36: "History", 27: "Horror", 9648: "Mystery",
         10749: "Romance", 878: "Science Fiction", 53: "Thriller", 10752: "War", 37: "Western",
         10759: "Action & Adventure", 10765: "Sci-Fi & Fantasy", 10768: "War & Politics"}
ANIME_KW, STANDUP_KW = 210024, 9716


def _rng(*key) -> random.Random:
    return random.Random(int(hashlib.sha256(repr(key).encode()).hexdigest()[:16], 16))


def _attrs(mt: str, tid: int) -> dict:
    r = _rng("title", mt, tid)
    anime = r.random() < 0.18
    if anime:
        lang = r.choice(["ja", "ja", "ja", "zh"])
        genres = [16] + r.sample(MOVIE_GENRES[:8] if mt == "movie" else TV_GENRES[:6], r.randint(1, 2))
    else:
        lang = r.choices(["en", "ko", "fr", "es", "ja", "hi"], [70, 8, 6, 6, 5, 5])[0]
        genres = r.sample(MOVIE_GENRES if mt == "movie" else TV_GENRES, r.randint(1, 3))
    year = r.choices([r.randint(1975, 2015), r.randint(2016, 2024), 2025, 2026], [45, 35, 12, 8])[0]
    month, day = r.randint(1, 12), r.randint(1, 28)
    date = dt.date(year, month, day)
    votes = int(10 ** r.uniform(1.0, 4.6))
    return {"anime": anime, "lang": lang, "genres": genres, "date": date, "votes": votes,
            "avg": round(r.uniform(5.4, 8.9), 1), "pop": round(r.uniform(1, 400), 2),
            "adult": r.random() < 0.02, "standup": (not anime and r.random() < 0.03),
            "title": f"{'Show' if mt == 'tv' else 'Film'} {tid}"}


def result(mt: str, tid: int) -> dict:
    a = _attrs(mt, tid)
    out = {"id": tid, "genre_ids": a["genres"], "original_language": a["lang"], "vote_average": a["avg"],
           "vote_count": a["votes"], "popularity": a["pop"], "adult": a["adult"]}
    if mt == "movie":
        out.update(title=a["title"], release_date=a["date"].isoformat())
    else:
        out.update(name=a["title"], first_air_date=a["date"].isoformat())
    return out


class FakeTmdb:
    """The parts of `clients.tmdb.Tmdb` the pipeline uses."""

    def __init__(self):
        self.calls = 0

    def details(self, media_type: str, tmdb_id: int) -> dict:
        self.calls += 1
        ids = MOVIE_IDS if media_type == "movie" else TV_IDS
        if tmdb_id not in ids:
            return {}
        a, r = _attrs(media_type, tmdb_id), _rng("details", media_type, tmdb_id)
        kws = ([{"id": ANIME_KW}] if a["anime"] and r.random() < 0.6 else []) + \
              ([{"id": STANDUP_KW}] if a["standup"] else []) + [{"id": 4000 + r.randint(0, 50)}]
        d = {"id": tmdb_id, "genres": [{"id": g, "name": NAMES.get(g, "?")} for g in a["genres"]],
             "original_language": a["lang"], "vote_average": a["avg"], "vote_count": a["votes"],
             "adult": a["adult"]}
        if media_type == "movie":
            rel = a["date"]
            kind = r.choices([4, 3, 5], [70, 22, 8])[0]
            d.update(title=a["title"], release_date=rel.isoformat(), runtime=r.randint(45, 170),
                     keywords={"keywords": kws},
                     release_dates={"results": [{"iso_3166_1": "US", "release_dates": [
                         {"type": kind, "release_date": rel.isoformat() + "T00:00:00.000Z"}]}]})
            if tmdb_id % 23 == 0 or tmdb_id % 23 == 1:
                d["belongs_to_collection"] = {"id": 50 + tmdb_id % 5}
        else:
            ended = r.random() < 0.55
            last_season = r.choice([1, 1, 2, 3])
            seasons = [{"season_number": s, "episode_count": r.randint(6, 12)} for s in range(1, last_season + 1)]
            last_ep = seasons[-1]["episode_count"] if (ended or r.random() < 0.6) else r.randint(1, seasons[-1]["episode_count"])
            d.update(name=a["title"], first_air_date=a["date"].isoformat(), keywords={"results": kws},
                     status="Ended" if ended else "Returning Series",
                     seasons=seasons, number_of_episodes=sum(s["episode_count"] for s in seasons),
                     last_episode_to_air={"season_number": last_season, "episode_number": last_ep}
                     if a["date"] <= TODAY else None,
                     external_ids={"tvdb_id": None if r.random() < 0.06 else 90000 + tmdb_id})
        return d

    def recommendations(self, media_type: str, tmdb_id: int, page: int = 1) -> list[dict]:
        self.calls += 1
        ids = list(MOVIE_IDS if media_type == "movie" else TV_IDS)
        if tmdb_id not in ids or page > 2:
            return []
        r = _rng("recs", media_type, tmdb_id, page)
        return [result(media_type, i) for i in r.sample(ids, 20) if i != tmdb_id]

    def discover(self, media_type: str, **params) -> list[dict]:
        self.calls += 1
        ids = list(MOVIE_IDS if media_type == "movie" else TV_IDS)
        r = _rng("discover", media_type, json.dumps(params, sort_keys=True))
        return [result(media_type, i) for i in r.sample(ids, 20)]

    def trending(self, media_type: str, page: int = 1) -> list[dict]:
        self.calls += 1
        ids = list(MOVIE_IDS if media_type == "movie" else TV_IDS)
        return [result(media_type, i) for i in _rng("trending", media_type, page).sample(ids, 20)]

    def cached(self, path: str, max_age_s: float | None = None, **params) -> dict:
        self.calls += 1
        if path.startswith("/collection/"):
            cid = int(path.rsplit("/", 1)[1])
            parts = [m for m in MOVIE_IDS if (m % 23 in (0, 1)) and 50 + m % 5 == cid]
            return {"parts": [{"id": m, "release_date": _attrs("movie", m)["date"].isoformat()} for m in parts]}
        return {}


def snapshot() -> dict:
    return json.loads((HERE / "snapshot.json").read_text())


def llm_suggestions() -> dict[str, list[dict]]:
    return json.loads((HERE / "llm.json").read_text())


def recommended() -> set[tuple[str, int]]:
    return {tuple(k) for k in json.loads((HERE / "recommended.json").read_text())}


def make_snapshot() -> dict:
    """How snapshot.json was generated (kept for reference; the file is the fixture)."""
    r = _rng("snapshot")
    users = [(101, "alex"), (102, "sam"), (103, "priya"), (104, "kai"), (105, "jo"), (106, "remy")]
    now = dt.datetime.fromisoformat(COLLECTED_AT).timestamp()
    plays = []
    for uid, name in users:
        for tid in r.sample(list(MOVIE_IDS), 9):
            plays.append({"user_id": uid, "user": name, "role": "movies", "tmdb_id": tid, "media_type": "movie",
                          "date": int(now - r.uniform(1, 600) * 86400), "percent_complete": r.choice([30, 80, 100, 100]),
                          "watched_status": 1, "season": None, "episode": None, "episode_key": None, "seconds": 6000})
        for tid in r.sample(list(TV_IDS), 4):
            for ep in range(1, r.randint(2, 14)):
                plays.append({"user_id": uid, "user": name, "role": "tv", "tmdb_id": tid, "media_type": "tv",
                              "date": int(now - r.uniform(1, 400) * 86400), "percent_complete": r.choice([60, 100]),
                              "watched_status": 1, "season": 1, "episode": ep, "episode_key": f"{tid}-{ep}",
                              "seconds": 2500})
    library = {"movies": [{"rating_key": f"m{t}", "title": f"Film {t}", "year": 2020, "tmdb_id": t, "tvdb_id": None,
                           "user_rating": (9 if t % 7 == 0 else None)} for t in r.sample(list(MOVIE_IDS), 30)],
               "tv": [{"rating_key": f"s{t}", "title": f"Show {t}", "year": 2020, "tmdb_id": t,
                       "tvdb_id": str(90000 + t), "user_rating": None} for t in r.sample(list(TV_IDS), 15)],
               "anime": [], "anime_movies": []}
    radarr = [{"id": i, "tmdb_id": t, "title": f"Film {t}", "year": 2020, "tags": [], "added": "2026-01-01T00:00:00Z",
               "has_file": True, "file_added": None, "size": 1} for i, t in enumerate(r.sample(list(MOVIE_IDS), 25))]
    sonarr = [{"id": i, "tmdb_id": t, "tvdb_id": 90000 + t, "title": f"Show {t}", "year": 2020, "tags": [],
               "added": "2026-01-01T00:00:00Z", "size": 1} for i, t in enumerate(r.sample(list(TV_IDS), 10))]
    requests = [{"tmdb_id": t, "media_type": "movie", "user": r.choice(users)[1], "created_at": "2026-10-01T00:00:00Z",
                 "status": 2} for t in r.sample(list(MOVIE_IDS), 6)]
    return {"collected_at": COLLECTED_AT, "history_after": "2024-11-29", "library": library, "radarr": radarr,
            "sonarr": sonarr, "exclusions": {"movie": r.sample(list(MOVIE_IDS), 4), "tv_tvdb": []},
            "requests": requests, "plays": plays, "resolution": {}}


def make_llm() -> dict[str, list[dict]]:
    out = {}
    for lane, mt, ids in (("movie", "movie", [1003, 1050, 1111, 1177]), ("tv", "tv", [2010, 2077]),
                          ("anime_movie", "movie", [1020, 1140]), ("anime_tv", "tv", [2033, 2099])):
        out[lane] = [{"result": result(mt, i), "why": f"A quiet favourite like {i}", "title": f"T{i}", "year": 2010}
                     for i in ids]
    return out


def fixture_transport(calls):
    """Serves the synthetic world over HTTP, as TMDB would (404 for unknown titles)."""
    import httpx
    import re
    fake = FakeTmdb()

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        q = {k: v for k, v in req.url.params.items() if k != "api_key"}
        path = req.url.path.removeprefix("/3")
        if m := re.fullmatch(r"/(movie|tv)/(\d+)", path):
            d = fake.details(m.group(1), int(m.group(2)))
            return httpx.Response(200, json=d) if d else httpx.Response(404, json={"status_code": 34})
        if m := re.fullmatch(r"/(movie|tv)/(\d+)/recommendations", path):
            mt, tid = m.group(1), int(m.group(2))
            if tid not in (MOVIE_IDS if mt == "movie" else TV_IDS) or tid % 41 == 0:   # some real 404s
                return httpx.Response(404, json={"status_code": 34})
            return httpx.Response(200, json={"results": fake.recommendations(mt, tid, int(q.get("page", 1)))})
        if m := re.fullmatch(r"/discover/(movie|tv)", path):
            return httpx.Response(200, json={"results": fake.discover(m.group(1), **q)})
        if m := re.fullmatch(r"/trending/(movie|tv)/week", path):
            return httpx.Response(200, json={"results": fake.trending(m.group(1), int(q.get("page", 1)))})
        if path.startswith("/collection/"):
            return httpx.Response(200, json=fake.cached(path))
        if m := re.fullmatch(r"/search/(movie|tv)", path):              # exact title match, as the LLM resolver needs
            mt = m.group(1)
            hits = re.fullmatch(r"(?:Film|Show) (\d+)", q.get("query", ""))
            tid = int(hits.group(1)) if hits else -1
            ok = tid in (MOVIE_IDS if mt == "movie" else TV_IDS)
            return httpx.Response(200, json={"results": [result(mt, tid)] if ok else []})
        return httpx.Response(404, json={})

    return httpx.MockTransport(handler)
