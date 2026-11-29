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
