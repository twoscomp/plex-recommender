"""Shared HTTP plumbing: one httpx client per service, retries on 429/5xx and connect errors."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}


class ApiError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class BaseClient:
    name = "api"

    def __init__(self, base_url: str, *, headers: dict | None = None, params: dict | None = None,
                 timeout: float = 30.0, retries: int = 3, transport: httpx.BaseTransport | None = None):
        self.http = httpx.Client(base_url=base_url.rstrip("/"), headers=headers or {}, params=params or {},
                                 timeout=timeout, follow_redirects=True, transport=transport)
        self.retries = retries

    def _request(self, method: str, path: str, **kw) -> httpx.Response:
        delay = 1.0
        for attempt in range(self.retries + 1):
            try:
                r = self.http.request(method, path, **kw)
            except httpx.TransportError as e:
                if attempt == self.retries:
                    raise ApiError(f"{self.name}: {method} {path}: {e}") from e
                log.warning("%s: %s %s: %s; retrying in %.0fs", self.name, method, path, e, delay)
            else:
                if r.status_code not in RETRY_STATUS or attempt == self.retries:
                    if r.is_error:
                        raise ApiError(f"{self.name}: {method} {path}: HTTP {r.status_code}: {r.text[:200]}",
                                       status=r.status_code)
                    return r
                wait = float(r.headers.get("Retry-After", delay))
                log.warning("%s: %s %s: HTTP %s; retrying in %.0fs", self.name, method, path, r.status_code, wait)
                delay = wait
            time.sleep(delay)
            delay *= 2
        raise AssertionError("unreachable")

    def get(self, path: str, **params) -> Any:
        return self._request("GET", path, params=params).json()

    def post(self, path: str, json: Any) -> Any:
        return self._request("POST", path, json=json).json()

    def put(self, path: str, json: Any) -> Any:
        return self._request("PUT", path, json=json).json()
