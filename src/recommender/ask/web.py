"""The discuss loop's web lookup (web-search spec W1-W9): `WebSearch`, one per process, shared by all answers.

`search(query)` returns `(result, record)`. `result` is what the model sees: at most MAX_SOURCES sources
`{site, title, date, text}`, at most WEB_CHARS once serialised, or `{"error": ...}`. `record` is what is stored with
the ask (`ask_web`): `{query, urls, status, ms, cached}`, where `status` is ok | empty | error | cached | limit | invalid.
(`refused`, a query naming a viewer, is decided by the ToolBox before anything gets here.)

Web text is the least trusted input (W5). Before the model sees it, markdown, links, Discord mentions, "@" and
invisible characters are stripped. The model never gets URLs, only hostnames. Every failure (timeout, 429, 5xx, a bad
key, the daily backstop) becomes an "unavailable" result, never an exception (W8). Identical queries within CACHE_S
are answered from memory. The daily backstop counts real Brave calls; it is seeded the first time each Chicago day
comes up, from that day's stored rows, so a restart doesn't reset it. The seed can come out low: calls still running
when an answer timed out, answers whose finish lost its compare-and-set, and every CLI call are never stored. That's
fine for a backstop; the in-memory count holds them until a restart.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import unicodedata
from typing import Any, Callable
from urllib.parse import urlparse

from .model import _DISCORD, _INVISIBLE, _MDLINK, _URL
from .store import day_start

log = logging.getLogger(__name__)

WEB_CHARS = 6000
MAX_SOURCES = 5
QUERY_CHARS = 200
TITLE_CHARS = 120
MIN_TEXT = 200
CACHE_S = 86400
CACHE_MAX = 500
UNAVAILABLE = "web search is unavailable right now; answer from the TMDB lookups"
LIMIT = "the daily web search limit is reached; answer from the TMDB lookups"

_MARKUP = re.compile(r"[*_~`|#>]+")
_WS = re.compile(r"\s+")


def clean(text: Any, limit: int | None = None) -> str:
    """Plain text from web text: no markdown links, URLs, mentions, "@", markup characters or invisible characters."""
    if not isinstance(text, str):
        return ""
    s = unicodedata.normalize("NFKC", _INVISIBLE.sub("", text))
    for _ in range(3):
        s = _MDLINK.sub(r"\1", s)
    s = _DISCORD.sub("", s)
    s = _URL.sub("", s)
    s = s.replace("@", "")
    s = _MARKUP.sub(" ", s)
    s = _WS.sub(" ", s).strip()
    if limit is not None and len(s) > limit:
        s = s[:limit].rstrip() + "…"
    return s


def norm_query(q: Any) -> str | None:
    s = clean(q, None)
    s = s[:QUERY_CHARS].strip()
    return s or None


def site(url: str) -> str:
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _date(age: Any) -> str | None:
    """`sources[url].age` is [full date, YYYY-MM-DD, relative, ISO]; empty when Brave doesn't know."""
    if isinstance(age, list) and len(age) > 1 and isinstance(age[1], str) and len(age[1]) == 10:
        return age[1]
    return None


def shape(data: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Brave's response → (sources for the model, their URLs for the record), within WEB_CHARS."""
    if not isinstance(data, dict):
        return [], []
    generic = (data.get("grounding") or {}).get("generic") or []
    meta = data.get("sources") or {}
    out, urls = [], []
    for g in generic:
        if not isinstance(g, dict) or not isinstance(g.get("url"), str) or not site(g["url"]):
            continue                                    # no usable host (or a URL urlparse can't read): dropped
        snippets = [clean(s) for s in (g.get("snippets") or []) if isinstance(s, str)]
        text = " … ".join(s for s in snippets if s)
        if not text:
            continue
        m = meta.get(g["url"]) if isinstance(meta, dict) else None
        out.append({"site": site(g["url"]), "title": clean(g.get("title"), TITLE_CHARS),
                    "date": _date(m.get("age")) if isinstance(m, dict) else None, "text": text})
        urls.append(g["url"])
        if len(out) >= MAX_SOURCES:
            break
    _fit(out, urls)
    return out, urls


def _size(sources: list[dict[str, Any]]) -> int:
    return len(json.dumps({"results": sources}, ensure_ascii=False))


def _fit(sources: list[dict[str, Any]], urls: list[str]) -> None:
    """Cut every text to one shared cap (the largest that fits), so each source keeps its share; drop the last
    sources only when a share would fall under MIN_TEXT characters."""
    def cut(t: str, cap: int) -> str:
        return t if len(t) <= cap else t[:cap].rstrip() + "…"
    while sources and _size(sources) > WEB_CHARS:
        full = [s["text"] for s in sources]
        lo, hi = 0, max(map(len, full))
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _size([{**s, "text": cut(t, mid)} for s, t in zip(sources, full)]) <= WEB_CHARS:
                lo = mid
            else:
                hi = mid - 1
        if lo < MIN_TEXT:
            sources.pop()
            urls.pop()
            continue
        for s, t in zip(sources, full):
            s["text"] = cut(t, lo)


class WebSearch:
    def __init__(self, client: Any, per_day: int, *, seed: Callable[[float], int] | None = None,
                 clock: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic):
        """`client.context(q)` is Brave's raw JSON; `seed(day_start)` counts that day's stored Brave calls."""
        self.client, self.per_day, self.seed, self.clock, self.mono = client, per_day, seed, clock, mono
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, list[dict[str, Any]], list[str]]] = {}
        self._day: float | None = None
        self._count = 0

    def _take(self) -> bool:
        """Count one Brave call against today's backstop; False when it's used up."""
        today = day_start(self.clock())
        with self._lock:
            if self._day != today:
                self._day = today
                try:
                    self._count = int(self.seed(today)) if self.seed else 0
                except Exception as e:                  # noqa: BLE001 - a backstop, not worth a failed answer
                    log.info("ask: web search count unreadable (%s)", type(e).__name__)
                    self._count = 0
            if self._count >= self.per_day:
                return False
            self._count += 1
            return True

    def search(self, query: str) -> tuple[dict[str, Any], dict[str, Any]]:
        q = norm_query(query)
        rec: dict[str, Any] = {"query": q, "urls": [], "status": "error", "ms": 0, "cached": 0}
        if q is None:
            rec["status"] = "invalid"
            return {"error": "web_search needs a query"}, rec
        key = q.casefold()
        now = self.clock()
        with self._lock:
            hit = self._cache.get(key)
        if hit and now - hit[0] < CACHE_S:
            rec.update(urls=list(hit[2]), status="cached", cached=1)
            return self._result(hit[1]), rec
        if not self._take():
            rec["status"] = "limit"
            log.warning("ask: web search daily backstop reached (%d)", self.per_day)
            return {"error": LIMIT}, rec
        t = self.mono()
        try:
            data = self.client.context(q)
            sources, urls = shape(data)
        except Exception as e:                          # noqa: BLE001 - W8: never a failed answer because of the web
            rec["ms"] = int((self.mono() - t) * 1000)
            status = getattr(e, "status", None)
            log.info("ask: web search failed (%s%s)", type(e).__name__, f" {status}" if status else "")
            return {"error": UNAVAILABLE}, rec
        rec.update(ms=int((self.mono() - t) * 1000), urls=urls, status="ok" if sources else "empty")
        with self._lock:
            if len(self._cache) >= CACHE_MAX:
                for k, _ in sorted(self._cache.items(), key=lambda kv: kv[1][0])[:CACHE_MAX // 5]:
                    self._cache.pop(k, None)
            self._cache[key] = (now, sources, urls)
        return self._result(sources), rec

    @staticmethod
    def _result(sources: list[dict[str, Any]]) -> dict[str, Any]:
        if not sources:
            return {"results": [], "note": "nothing useful found on the web"}
        return {"results": [dict(s) for s in sources]}


def web_from(cfg: Any, api_key: str | None, db: Any = None) -> WebSearch | None:
    """The process's WebSearch, or None when switched off or without a key (W9: the tool isn't offered then)."""
    if not getattr(cfg.ask, "web_search_enabled", False) or not (api_key or "").strip():
        return None
    from ..clients.brave import BraveContext

    def seed(start: float) -> int:
        if db is None:
            return 0
        return db.conn.execute("SELECT COUNT(*) FROM ask_web WHERE at >= ? AND status IN ('ok', 'empty', 'error')",
                               (start,)).fetchone()[0]
    return WebSearch(BraveContext(api_key.strip()), cfg.ask.web_search_per_day, seed=seed)
