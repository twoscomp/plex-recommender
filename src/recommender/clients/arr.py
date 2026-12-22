from __future__ import annotations

from .base import BaseClient


class _Arr(BaseClient):
    def __init__(self, url: str, api_key: str, **kw):
        super().__init__(url, headers={"X-Api-Key": api_key}, timeout=60, **kw)

    def tags(self) -> dict[int, str]:
        return {t["id"]: t["label"] for t in self.get("/api/v3/tag")}

    def tag_id(self, label: str, create: bool = True) -> int | None:
        for tid, l in self.tags().items():
            if l == label:
                return tid
        return self.post("/api/v3/tag", {"label": label})["id"] if create else None

    def quality_profiles(self) -> dict[str, int]:
        return {p["name"]: p["id"] for p in self.get("/api/v3/qualityprofile")}

    def root_folders(self) -> set[str]:
        return {r["path"].rstrip("/") for r in self.get("/api/v3/rootfolder")}

    def commands(self) -> list[dict]:
        """Recent commands (queued, running and lately finished): the grab check reads search results here."""
        return self.get("/api/v3/command")


def _grabbed(history: list[dict], since: str | None) -> bool:
    # both Arrs write ISO dates in UTC with a Z; compared as instants, not strings
    import datetime as dt

    def ts(v: object) -> float | None:
        try:
            return dt.datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    floor = ts(since) if since else None
    return any(h.get("eventType") == "grabbed" and (floor is None or (ts(h.get("date")) or 0) >= floor)
               for h in history)


class Radarr(_Arr):
    name = "radarr"

    def movies(self) -> list[dict]:
        return self.get("/api/v3/movie")

    def exclusions(self) -> list[dict]:
        return self.get("/api/v3/exclusions")

    def movie_history(self, movie_id: int) -> list[dict]:
        return self.get("/api/v3/history/movie", movieId=movie_id)

    def movie(self, movie_id: int) -> dict:
        return self.get(f"/api/v3/movie/{movie_id}")

    def lookup(self, tmdb_id: int) -> dict:
        return self.get("/api/v3/movie/lookup/tmdb", tmdbId=tmdb_id)

    def add(self, body: dict) -> dict:
        return self.post("/api/v3/movie", body)

    def edit_tags(self, ids: list[int], tag_ids: list[int], apply: str) -> None:
        self.put("/api/v3/movie/editor", {"movieIds": ids, "tags": tag_ids, "applyTags": apply})

    def set_monitored(self, ids: list[int], monitored: bool) -> None:
        """Editor endpoint: only ids and the monitored flag are sent, nothing else on the entry changes."""
        self.put("/api/v3/movie/editor", {"movieIds": ids, "monitored": monitored})

    def queue_for(self, movie_id: int) -> list[dict]:
        """Queue items of one movie, delay-pending releases included."""
        return self.get("/api/v3/queue/details", movieId=movie_id)

    def grabbed(self, movie_id: int, since: str | None = None) -> bool:
        """A `grabbed` history event (at or after `since`, ISO UTC, if given)."""
        return _grabbed(self.movie_history(movie_id), since)


class Sonarr(_Arr):
    name = "sonarr"

    def series(self) -> list[dict]:
        return self.get("/api/v3/series")

    def exclusions(self) -> list[dict]:
        r = self.get("/api/v3/importlistexclusion/paged", pageSize=1000)
        return r.get("records", [])

    def one(self, series_id: int) -> dict:
        return self.get(f"/api/v3/series/{series_id}")

    def lookup(self, tvdb_id: int) -> dict | None:
        hits = self.get("/api/v3/series/lookup", term=f"tvdb:{tvdb_id}")
        return hits[0] if hits else None

    def add(self, body: dict) -> dict:
        return self.post("/api/v3/series", body)

    def update(self, series: dict) -> dict:
        return self.put(f"/api/v3/series/{series['id']}", series)

    def search_series(self, series_id: int) -> None:
        self.post("/api/v3/command", {"name": "SeriesSearch", "seriesId": series_id})

    def episode_files(self, series_id: int) -> list[dict]:
        return self.get("/api/v3/episodefile", seriesId=series_id)

    def edit_tags(self, ids: list[int], tag_ids: list[int], apply: str) -> None:
        self.put("/api/v3/series/editor", {"seriesIds": ids, "tags": tag_ids, "applyTags": apply})

    def set_monitored(self, ids: list[int], monitored: bool) -> None:
        """Editor endpoint: only ids and the series' monitored flag (episode monitoring is left as is)."""
        self.put("/api/v3/series/editor", {"seriesIds": ids, "monitored": monitored})

    def queue_for(self, series_id: int) -> list[dict]:
        """Queue items of one series, delay-pending releases included."""
        return self.get("/api/v3/queue/details", seriesId=series_id)

    def grabbed(self, series_id: int, since: str | None = None) -> bool:
        """A `grabbed` history event (at or after `since`, ISO UTC, if given)."""
        return _grabbed(self.get("/api/v3/history/series", seriesId=series_id), since)
