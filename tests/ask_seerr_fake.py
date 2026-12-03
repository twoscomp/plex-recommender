"""A fake Seerr over httpx.MockTransport for discord-ask tests: records every request (method, path, params,
headers, JSON body) and answers from a queue or a router. Synthetic data only. No network."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import httpx

from recommender.clients.seerr import SeerrAsk

SHAPES = json.loads((Path(__file__).parent / "fixtures/ask/seerr/shapes.json").read_text())
KEY = "seerr-admin-key-test"


class FakeSeerr:
    def __init__(self, route: Callable[[httpx.Request], httpx.Response | Exception] | None = None):
        self.seen: list[dict[str, Any]] = []
        self.route = route or (lambda req: httpx.Response(404, json={}))

    def handler(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        self.seen.append({"method": req.method, "path": req.url.path, "params": dict(req.url.params),
                          "headers": {k.lower(): v for k, v in req.headers.items()}, "json": body})
        out = self.route(req)
        if isinstance(out, Exception):
            raise out
        return out

    def client(self) -> SeerrAsk:
        return SeerrAsk("http://seerr.test", KEY, transport=httpx.MockTransport(self.handler))

    def posts(self) -> list[dict[str, Any]]:
        return [s for s in self.seen if s["method"] == "POST"]
