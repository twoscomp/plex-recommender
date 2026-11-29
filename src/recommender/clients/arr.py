from __future__ import annotations

from .base import BaseClient


class _Arr(BaseClient):
    def __init__(self, url: str, api_key: str, **kw):
        super().__init__(url, headers={"X-Api-Key": api_key}, timeout=60, **kw)

    def tags(self) -> dict[int, str]:
        return {t["id"]: t["label"] for t in self.get("/api/v3/tag")}


class Radarr(_Arr):
    name = "radarr"

    def movies(self) -> list[dict]:
        return self.get("/api/v3/movie")

    def exclusions(self) -> list[dict]:
        return self.get("/api/v3/exclusions")

    def movie_history(self, movie_id: int) -> list[dict]:
        return self.get("/api/v3/history/movie", movieId=movie_id)


class Sonarr(_Arr):
    name = "sonarr"

    def series(self) -> list[dict]:
        return self.get("/api/v3/series")

    def exclusions(self) -> list[dict]:
        r = self.get("/api/v3/importlistexclusion/paged", pageSize=1000)
        return r.get("records", [])
