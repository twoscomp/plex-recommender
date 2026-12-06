"""A small synthetic world for resurfacing tests (invented titles and ids)."""

from __future__ import annotations

import copy

from recommender.config import Config
from recommender.resurface import Ctx

RUN_TS = 1_800_000_000.0
DAY = 86400
SECTIONS = {"1": "movies", "2": "tv", "3": "anime", "4": "anime_movies"}
OLD = RUN_TS - 400 * DAY


def good_details(mt, tid, **kw):
    d = {"id": tid, "genres": [{"id": 18, "name": "Drama"}], "vote_average": 7.8, "vote_count": 5000, "adult": False,
         "original_language": "en", "popularity": 10.0}
    if mt == "movie":
        d.update(title=f"Movie {tid}", release_date="2010-01-01", runtime=110, keywords={"keywords": []})
    else:
        d.update(name=f"Show {tid}", first_air_date="2012-01-01", keywords={"results": []},
                 last_episode_to_air={"season_number": 2, "episode_number": 8},
                 seasons=[{"season_number": 1, "episode_count": 8}], external_ids={"tvdb_id": 90000 + tid})
    d.update(kw)
    return d


class DictTmdb:
    def __init__(self, details=None):
        self.d = details or {}
        self.calls = []

    def details(self, mt, tid):
        self.calls.append((mt, tid))
        return self.d.get((mt, tid), good_details(mt, tid))

    def recommendations(self, mt, tid, page=1):
        return []


def world():
    """Movies 101..105, a TV show 201 and an anime show 301, an anime movie 401, all eligible by default."""
    def item(rk, tid, title, tvdb=None, added=OLD):
        return {"rating_key": str(rk), "title": title, "year": 2010, "tmdb_id": tid, "tvdb_id": tvdb, "added_at": added}
    snap = {
        "library": {"movies": [item(1001 + i, 101 + i, f"Movie {101 + i}") for i in range(5)],
                    "tv": [item(2001, 201, "Show 201", tvdb="9201")],
                    "anime": [item(3001, 301, "Anime 301", tvdb="9301")],
                    "anime_movies": [item(4001, 401, "Anime Movie 401")]},
        "radarr": [{"id": 10 + i, "tmdb_id": 101 + i, "title": "", "tags": ["pmm"] if i == 1 else [], "has_file": True}
                   for i in range(5)] + [{"id": 40, "tmdb_id": 401, "title": "", "tags": [], "has_file": True}],
        "sonarr": [{"id": 20, "tmdb_id": 201, "tvdb_id": 9201, "tags": [], "s1_files": 8, "s1_total": 8},
                   {"id": 30, "tmdb_id": 301, "tvdb_id": 9301, "tags": [], "s1_files": 12, "s1_total": 12}],
        "requests": [{"tmdb_id": 101, "media_type": "movie", "status": 2, "created_at": "2026-02-01", "plex_id": 7002},
                     {"tmdb_id": 101, "media_type": "movie", "status": 2, "created_at": "2026-01-01", "plex_id": 7001},
                     {"tmdb_id": 103, "media_type": "movie", "status": 3, "created_at": "2026-01-01", "plex_id": 7003}],
        "plays": [],
        "kids": {"keys": [], "unresolved": 0},
        "collections": {sid: [{"rating_key": f"ls{sid}", "title": "X - Leaving Soon", "home": False,
                               "kind": "leaving_soon"}] for sid in SECTIONS},
        "collection_members": {f"ls{sid}": [] for sid in SECTIONS},
        "labels": {"keep": []},
        "started_before_window": [],
    }
    return snap


def cfg(**resurface):
    return Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                  "plex_sections": SECTIONS, "resurface": resurface})


def ctx(**kw):
    base = dict(cfg=cfg(), run_ts=RUN_TS, recommended=set(), resurfaced=set(), blocks=set())
    base.update(kw)
    return Ctx(**base)


def clone(snap):
    return copy.deepcopy(snap)
