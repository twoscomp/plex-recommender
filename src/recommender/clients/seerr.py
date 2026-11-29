from __future__ import annotations

from .base import BaseClient


class Seerr(BaseClient):
    name = "seerr"

    def __init__(self, url: str, api_key: str, **kw):
        super().__init__(url, headers={"X-Api-Key": api_key}, timeout=60, **kw)

    def requests(self) -> list[dict]:
        out, skip, take = [], 0, 100
        while True:
            page = self.get("/api/v1/request", take=take, skip=skip, filter="all", sort="added")
            out += page["results"]
            skip += take
            if skip >= page["pageInfo"]["results"]:
                return out
