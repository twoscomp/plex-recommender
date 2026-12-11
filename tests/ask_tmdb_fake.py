"""A fake TMDB v3 over httpx.MockTransport, from tests/fixtures/ask/tmdb/catalog.json (synthetic titles).
Shared by the discord-ask tests. No network."""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx

from recommender.ask.resolve import norm
from recommender.clients.tmdb import interactive_tmdb

CATALOG = json.loads((Path(__file__).parent / "fixtures/ask/tmdb/catalog.json").read_text())


class FakeTmdb:
    """Serves search, details and collections. Search is fuzzy like TMDB's: an entry comes back when any query
    word of 3+ letters starts one of its title words, so near misses ("Paper Lantern" for "Paper Lanterns") are in
    the results and the resolver's exact check is what rejects them. `calls` records every request path; `down`
    makes every request fail like an outage (`"connect"` or an HTTP status); `ignore_adult` returns adult entries
    even with `include_adult=false` (TMDB has done this)."""

    def __init__(self, catalog: dict | None = None):
        self.catalog = catalog or CATALOG
        self.calls: list[str] = []
        self.methods: list[str] = []       # every request's HTTP method (discuss: reads only)
        self.down: str | int | None = None
        self.ignore_adult = False
        self.searches: list[tuple[str, list[int]]] = []   # (query, ids returned)

    def _by_id(self, kind: str, i: int) -> dict | None:
        return next((x for x in self.catalog[kind] if x["id"] == i), None)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.path)
        self.methods.append(request.method)
        if self.down == "connect":
            raise httpx.ConnectError("down", request=request)
        if isinstance(self.down, int):
            return httpx.Response(self.down, json={"status_message": "x"})
        p, q = request.url.path.removeprefix("/3"), request.url.params
        if m := re.fullmatch(r"/search/(movie|tv)", p):
            kind, words = m.group(1), norm(q.get("query", "")).split()
            year = q.get("year") or q.get("first_air_date_year")
            out = []
            for x in self.catalog[kind]:
                if q.get("include_adult") == "false" and x.get("adult") and not self.ignore_adult:
                    continue
                names = " ".join(norm(x.get(k) or "") for k in ("title", "name", "original_title", "original_name")).split()
                date = x.get("release_date") or x.get("first_air_date") or ""
                fuzzy = any(n.startswith(w[:-1] if len(w) > 3 else w) for w in words if len(w) >= 3 for n in names)
                if (fuzzy or (words and all(w in names for w in words))) and (not year or date[:4] == year):
                    out.append(x)
            self.searches.append((q.get("query", ""), [x["id"] for x in out]))
            return httpx.Response(200, json={"page": 1, "results": out, "total_results": len(out)})
        if p == "/search/collection":
            words = norm(q.get("query", "")).split()
            out = [{"id": c["id"], "name": c["name"], "adult": c.get("adult", False)} for c in self.catalog["collection"]
                   if all(w in norm(c["name"]).split() for w in words)]
            return httpx.Response(200, json={"results": out})
        if m := re.fullmatch(r"/(movie|tv)/(\d+)", p):
            x = self._by_id(m.group(1), int(m.group(2)))
            return httpx.Response(200, json=x) if x else httpx.Response(404, json={"status_code": 34})
        if p == "/search/person":                         # ask-discuss: people, from an optional "person" list
            words = norm(q.get("query", "")).split()
            out = [{k: x[k] for k in ("id", "name", "known_for_department", "adult") if k in x}
                   for x in self.catalog.get("person", []) if words and all(w in norm(x["name"]).split() for w in words)]
            return httpx.Response(200, json={"results": out})
        if m := re.fullmatch(r"/person/(\d+)/combined_credits", p):
            x = self._by_id("person", int(m.group(1))) if "person" in self.catalog else None
            if not x:
                return httpx.Response(404, json={"status_code": 34})
            return httpx.Response(200, json={"cast": x.get("cast", []), "crew": x.get("crew", [])})
        if m := re.fullmatch(r"/collection/(\d+)", p):
            c = self._by_id("collection", int(m.group(1)))
            if not c:
                return httpx.Response(404, json={"status_code": 34})
            parts = [p if isinstance(p, dict) else self._by_id("movie", p) for p in c["parts"]]
            return httpx.Response(200, json={"id": c["id"], "name": c["name"], "parts": parts})
        return httpx.Response(404, json={})

    def client(self, db=None):
        return interactive_tmdb("test-key", db, transport=httpx.MockTransport(self.handler))
