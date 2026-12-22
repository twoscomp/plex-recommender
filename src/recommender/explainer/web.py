"""Usage tuning 5: one web search for an About text the model couldn't write (`{"known": false}`).

The query is the title, year and kind only (no viewer data). Brave's answer is shaped like discuss's web lookup
(`ask.web.shape`: markup, links, mentions and invisible characters stripped, hostnames only), then filtered in
code: a source is kept only if its title or text names the pick's title (or original title) and its year. No
match, no second model call: a different film with the same title is worse than no description.

The daily cap (`explain.web_search_per_day`) counts Brave calls before they're made, in the shared DB (`kv`
key `explain_web:<Chicago day start>`, one BEGIN IMMEDIATE per take), so a restart, a failed unit or the
`--retry-unknown` CLI running beside the console can't go past it. A DB failure takes nothing (no search).
Every failure returns no sources (the About part stays `unknown_film`), never an exception.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
from typing import Any, Callable

from ..ask.web import shape
from .store import day_start

log = logging.getLogger(__name__)

WEB_MARK = "about:web"          # in explanation_attempt.detail: this unit made a Brave call (audit)
KV_PREFIX = "explain_web:"      # the daily count, one kv row per Chicago day


def _norm(s: Any) -> str:
    s = unicodedata.normalize("NFKC", s if isinstance(s, str) else "").casefold()
    return re.sub(r"[^\w]+", " ", s).strip()


def query(title: str, year: int | None, kind: str) -> str:
    return " ".join(x for x in (title, str(year) if year else "", "film" if kind == "film" else "TV series") if x)


def matching(sources: list[dict[str, Any]], titles: list[str], year: int | None) -> list[dict[str, Any]]:
    """The sources that name one of `titles` (as whole words) and, if known, the year."""
    wanted = [t for t in (_norm(x) for x in titles if x) if t]
    out = []
    for s in sources:
        hay = f" {_norm(s.get('title'))} {_norm(s.get('text'))} "
        if any(f" {t} " in hay for t in wanted) and (year is None or f" {year} " in hay):
            out.append(s)
    return out


class AboutWeb:
    def __init__(self, client: Any, per_day: int, *, take: Callable[[float, int], bool] | None = None,
                 clock: Callable[[], float] = time.time):
        """`client.context(q)` is Brave's raw JSON; `take(day_start, per_day)` reserves one call (False: the cap
        is reached). Without `take` the count is in memory only (tests)."""
        self.client, self.per_day, self.clock = client, per_day, clock
        self._take_fn = take
        self._lock = threading.Lock()
        self._mem: dict[float, int] = {}

    def _take(self) -> bool | None:
        """True: one call reserved; False: today's cap is reached; None: the count couldn't be written (busy)."""
        today = day_start(self.clock())
        if self._take_fn is not None:
            try:
                return bool(self._take_fn(today, self.per_day))
            except Exception as e:  # noqa: BLE001 - no reservation, no search
                log.info("explainer: web search count unwritable (%s)", type(e).__name__)
                return None
        with self._lock:
            if self._mem.get(today, 0) >= self.per_day:
                return False
            self._mem[today] = self._mem.get(today, 0) + 1
            return True

    def lookup(self, facts: dict[str, Any]) -> tuple[str, list[dict[str, Any]], list[str]]:
        """(status, matching sources, their URLs). status: ok | no_match | empty | error | limit | busy."""
        took = self._take()
        if took is None:
            return "busy", [], []
        if not took:
            log.warning("explainer: web search daily cap reached (%d)", self.per_day)
            return "limit", [], []
        try:
            sources, urls = shape(self.client.context(query(facts["title"], facts.get("year"), facts["kind"])))
        except Exception as e:  # noqa: BLE001 - the About part stays unknown
            log.info("explainer: web search failed (%s%s)", type(e).__name__,
                     f" {getattr(e, 'status', '')}" if getattr(e, "status", None) else "")
            return "error", [], []
        if not sources:
            return "empty", [], []
        keep = matching(sources, [facts["title"], facts.get("original_title") or ""], facts.get("year"))
        if not keep:
            return "no_match", [], []
        kept_urls = [u for s, u in zip(sources, urls) if s in keep]
        return "ok", keep, kept_urls


def about_web_from(cfg: Any, api_key: str | None, db: Any, store: Any = None) -> AboutWeb | None:
    """The explainer's web lookup, or None (no key, or `explain.web_search_per_day` is 0)."""
    per_day = getattr(cfg.explain, "web_search_per_day", 0)
    if per_day <= 0 or not (api_key or "").strip():
        return None
    from ..clients.brave import BraveContext
    from ..feedback.store import FeedbackStore, kv_get, kv_set
    fs = store or FeedbackStore(db)

    def take(start: float, cap: int) -> bool:
        def write(c: Any) -> bool:
            key = f"{KV_PREFIX}{int(start)}"
            n = int(kv_get(c, key) or 0)
            if n >= cap:
                return False
            kv_set(c, key, str(n + 1))
            return True
        return fs.write_now(write, busy_ms=5000)
    return AboutWeb(BraveContext(api_key.strip()), per_day, take=take)
