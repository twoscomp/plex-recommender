"""The answer builder of discord-ask (plan §2.4-§2.6, spec A1.4, A2.5, A3, A4, A5, A6.1, A6.7-A6.12, A7.4, A7.6,
A8.2, A10.1).

`build_answer(question, routed, asker, deps, ...)` returns a complete `Answer`: the header, the groups of rows, the
fixed lines, what may be selected for a request (with seasons and cost), and what the model cost. It's pure apart
from the injected clients (TMDB resolver, Seerr, the model, the snapshot history) and never writes; the service
saves `Answer.title_rows()` with `ask_title` and finishes the question in one transaction.

Rules kept here:
- every row is one real TMDB entry (resolver); names the model gave that don't resolve are dropped and counted, and
  names not checked before the deadline are counted apart (never called "couldn't be matched");
- a list's target is the first row (source `target`): drawn as the header, never repeated in the groups, and
  requestable like any other row (A3.6, A6.1);
- statuses come from Seerr, read in parallel within SEERR_BUDGET_S; a title Seerr didn't answer for is "status
  unknown", never "Not here", and then there are no request controls at all (A7.6);
- only `TitleStatus.requestable` titles that fit the asker's remaining quota are offered, only for an asker who can
  request, only with requests on, and only when the quota could be read (A6.7, A6.8);
- no model-written text appears outside the labelled rows and notes (A3.5, A8.5): fixed lines carry only what the
  asker typed or TMDB's names;
- every model call made counts in `model_calls`, also when the answer ends in an error (the daily cap);
- the requester of anything is never read or shown (A4.3, A10.1); the model gets only the asker's data (A10.2).
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Callable

from . import history as hist
from . import texts
from .model import AskModel, Parsed
from .people import Asker
from .resolve import Resolver, Title, Unavailable, catch_up_parts, franchise_parts
from .router import Routed
from .status import Quota, TitleStatus, cost, title_status, watch_url

log = logging.getLogger(__name__)

SEERR_BUDGET_S = 10.0
SEERR_MIN_S = 3.0                    # even past the question's deadline, Seerr gets this long (no false "down")
FINISHED_FOR_MODEL = 50
_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="ask-io")   # never joined: late results are dropped
_clock: Callable[[], float] = time.monotonic


@dataclass
class Row:
    media_type: str
    tmdb_id: int
    title: str
    year: int | None
    release_date: str | None
    source: str                          # target | collection | history | model | lookup
    note: str | None = None
    status: TitleStatus | None = None    # None: Seerr wasn't asked or didn't answer ("status unknown")
    finished_by: int | None = None       # only when ≥ 3 (A5.4)
    watch: str | None = None
    requestable: bool = False
    over: str | None = None              # why a requestable status isn't offered: too_many_seasons | over_quota
    shown: bool = False

    @property
    def key(self) -> tuple[str, int]:
        return (self.media_type, self.tmdb_id)

    @property
    def cost(self) -> tuple[int, int]:
        return cost(self.media_type, self.status.seasons if self.status else ())


@dataclass
class Header:
    title: Title
    status: str | None                   # TMDB's status (Released, Post Production, ...)
    new: bool
    overview: str = ""
    row: Row | None = None               # the target row (status, requestable): drawn here, not in the groups


@dataclass
class Answer:
    kind: str                            # help | pointer | other_person | off_topic | too_long | status | request
                                         # | my_requests | list | recommend | no_model | capped | tmdb_down | not_found
    outcome: str = "answered"            # answered | no_answer | failed (for finish_question)
    text: str | None = None              # a fixed reply with no rows
    header: Header | None = None
    groups: list[tuple[str, list[Row]]] = field(default_factory=list)   # what's drawn below the header, in order
    rows: list[Row] = field(default_factory=list)       # every resolved row, shown or not (saved as ask_title)
    more: int = 0
    dropped: list[str] = field(default_factory=list)    # model names that didn't resolve (stored, not shown)
    unchecked: int = 0                   # model names not checked before the deadline
    model_resolved: int | None = None    # model names that matched TMDB (before dedup and filters): K2 = this / +dropped
    lines: list[str] = field(default_factory=list)
    quota: Quota | None = None
    controls: bool = False               # the select is offered
    preselect: tuple[str, int] | None = None   # "request X" with one requestable match: straight to Confirm (A6.11)
    model_label: bool = False            # A3.4: any shown title or note chosen by the model
    retry: bool = False                  # Try again (A7.3)
    wrong: bool = True                   # Wrong? (K4)
    model_calls: int = 0
    model_ms: int = 0
    model_name: str | None = None
    error: str | None = None
    target_key: tuple[str, int] | None = None

    @property
    def requestable(self) -> list[Row]:
        return [r for r in self.rows if r.shown and r.requestable] if self.controls else []

    def title_rows(self) -> list[dict[str, Any]]:
        return [{"media_type": r.media_type, "tmdb_id": r.tmdb_id, "pos": i, "title": r.title, "year": r.year,
                 "source": r.source, "note": r.note, "status": r.status.status if r.status else "unknown",
                 "seasons": list(r.status.seasons) if (r.status and r.media_type == "tv") else None,
                 "shown": r.shown, "requestable": bool(self.controls and r.shown and r.requestable)}
                for i, r in enumerate(self.rows)]


@dataclass
class Deps:
    resolver: Resolver
    seerr: Any                           # SeerrAsk
    model: AskModel | None               # None: no LiteLLM key or URL
    db: Any
    details: Callable[[str, int], dict | None]     # memory-backed TMDB details (engine cache, then warm cache)
    machine_id: str | None = None
    today: Callable[[], dt.date] = dt.date.today   # the Chicago date
    max_titles: int = 10
    requests_enabled: bool = False
    per_10min: int = 5
    per_day: int = 20
    question_days: int = 30


class _Meter:
    """Model costs across every step of one question, kept even when the answer ends in an error."""

    def __init__(self) -> None:
        self.calls, self.ms, self.name = 0, 0, None

    def add(self, call: Any) -> None:
        if call is None:
            return
        if call.made:
            self.calls += 1
        self.ms += call.ms
        self.name = call.model or call.label or self.name

    def stamp(self, ans: Answer) -> Answer:
        ans.model_calls, ans.model_ms, ans.model_name = self.calls, self.ms, self.name
        return ans


# --- helpers -----------------------------------------------------------------------------------------------


def _left(deadline: float) -> float:
    return max(0.0, deadline - _clock())


def _row(t: Title, source: str, note: str | None = None) -> Row:
    return Row(t.media_type, t.tmdb_id, t.title, t.year, t.release_date, source, note)


def _release_key(r: Row) -> tuple:
    return (r.release_date is None, r.release_date or "", r.tmdb_id)


def _fixed(kind: str, text: str) -> Answer:
    return Answer(kind, text=text, wrong=False)


def _no_answer(error: str) -> Answer:
    return Answer("no_model", outcome="no_answer", text=texts.NO_MODEL, retry=True, wrong=False, error=error)


def _no_model(state: str) -> Answer:
    if state == "capped":
        ans = _fixed("capped", texts.CAPPED)
        ans.error = "capped"
        return ans
    return _no_answer("no_model")


def _year_typed(question: str, year: int | None) -> bool:
    return year is not None and str(year) in question


def _dropped_line(n: int) -> str:
    return texts.DROPPED[1] if n == 1 else texts.DROPPED_MANY.format(n=n)


# --- Seerr: statuses and quota ------------------------------------------------------------------------------


def _statuses(rows: list[Row], deps: Deps, deadline: float) -> bool:
    """Each row's Seerr status, in parallel within SEERR_BUDGET_S (at least SEERR_MIN_S even past the deadline).
    False when any title couldn't be checked: then every status is unknown (never "Not here" for an unchecked
    title) and nothing is requestable."""
    if not rows:
        return True
    today = deps.today()
    futs = {_POOL.submit(deps.seerr.media, r.media_type, r.tmdb_id): r for r in rows}
    done, pending = wait(futs, timeout=min(SEERR_BUDGET_S, max(SEERR_MIN_S, _left(deadline))))
    for f in pending:
        f.cancel()
    ok = not pending
    for f in done:
        r = futs[f]
        try:
            r.status = title_status(f.result(), r.media_type, today)
        except Exception as e:                       # noqa: BLE001 - any Seerr failure: unknown, no controls
            log.warning("ask: Seerr status unreadable (%s)", type(e).__name__)
            ok = False
            continue
        r.watch = watch_url(r.status, deps.machine_id)
    if not ok:
        for r in rows:
            r.status, r.watch = None, None
    return ok


def _quota_line(q: Quota) -> str:
    """A6.7's line: "Your Seerr quota: 5 of 7 movies and 3 of 7 seasons left in the last 7 days." (per side when
    the windows differ; "no limit on …" for an unlimited side)."""
    if q.movie_left is None and q.tv_left is None:
        return "Your Seerr account has no quota limit."
    sides = [(left, limit, days or 7, what) for left, limit, days, what in
             ((q.movie_left, q.movie_limit, q.days.get("movie"), "movies"), (q.tv_left, q.tv_limit, q.days.get("tv"), "seasons"))
             if left is not None]
    unlimited = [w for left, w in ((q.movie_left, "movies"), (q.tv_left, "seasons")) if left is None]
    if len({d for _, _, d, _ in sides}) == 1:
        line = "Your Seerr quota: " + " and ".join(f"{l} of {m} {w}" for l, m, _, w in sides) + \
               f" left in the last {sides[0][2]} days"
    else:
        line = "Your Seerr quota: " + "; ".join(f"{l} of {m} {w} left in the last {d} days" for l, m, d, w in sides)
    if unlimited:
        line += f"; no limit on {unlimited[0]}"
    return line + "."


def _offer(ans: Answer, asker: Asker, deps: Deps, link_hint_due: bool, seerr_ok: bool) -> None:
    """Request controls and the lines that explain their absence."""
    shown = [r for r in ans.rows if r.shown]
    candidates = [r for r in shown if r.status is not None and r.status.requestable]
    if not asker.can_request:
        if asker.state in ("unlinked", "flagged"):
            if link_hint_due:
                ans.lines.append(texts.LINK_HINT)
        elif asker.state in ("no_seerr", "ambiguous_seerr"):
            ans.lines.append(texts.NO_SEERR)
        elif asker.state == "seerr_unknown":
            ans.lines.append(texts.REQUESTS_UNAVAILABLE)
        return
    if not seerr_ok:
        return                                         # SEERR_DOWN already said; no controls
    if not deps.requests_enabled:
        if candidates:
            ans.lines.append(texts.REQUESTS_OFF)
        return
    if not candidates:
        return
    try:
        q = Quota.from_seerr(deps.seerr.quota(asker.seerr_user_id))
    except Exception as e:                             # noqa: BLE001 - ApiError or an odd body: fail closed
        log.warning("ask: Seerr quota unreadable (%s)", type(e).__name__)
        ans.lines.append(texts.QUOTA_DOWN)
        return
    ans.quota = q
    for r in candidates:
        movies, seasons = r.cost
        if r.media_type == "tv" and q.too_many_seasons(seasons):
            r.over = "too_many_seasons"
        elif not q.fits(movies, seasons):
            r.over = "over_quota"
        else:
            r.requestable = True
    ans.lines.append(_quota_line(q))
    ans.controls = any(r.requestable for r in shown)


def _cut(ans: Answer, ordered: list[Row], limit: int) -> None:
    for i, r in enumerate(ordered):
        r.shown = i < limit
    ans.more = max(0, len(ordered) - limit)


def _finish_rows(ans: Answer, asker: Asker, deps: Deps, deadline: float, link_hint_due: bool) -> Answer:
    shown = [r for r in ans.rows if r.shown]
    seerr_ok = _statuses(shown, deps, deadline)        # the target row is one of them
    if not seerr_ok:
        ans.lines.insert(0, texts.SEERR_DOWN)
    if ans.more:
        ans.lines.append(texts.MORE.format(n=ans.more))
    _offer(ans, asker, deps, link_hint_due, seerr_ok)
    ans.model_label = any(r.shown and (r.source == "model" or r.note) for r in ans.rows)
    return ans


# --- lookups and my requests --------------------------------------------------------------------------------


def _lookup(titles: list[str], year: int | None, deps: Deps) -> tuple[list[Title], int]:
    """Exact TMDB matches for the first of `titles` that has any (with a year: the one resolved title)."""
    for t in titles:
        if not t:
            continue
        if year is not None:
            got = deps.resolver.resolve(t, year, None)
            if got is not None:
                return [got], 1
            continue
        found, total = deps.resolver.exact_matches(t)
        if found:
            return found, total
    return [], 0


def _lookup_answer(kind: str, found: list[Title], total: int, asker: Asker, deps: Deps, deadline: float,
                   link_hint_due: bool) -> Answer:
    ans = Answer(kind)
    ans.rows = [_row(t, "lookup") for t in found]
    _cut(ans, ans.rows, deps.max_titles)
    ans.groups = [("TMDB matches", [r for r in ans.rows if r.shown])]
    if total > len(found):
        ans.lines.append(texts.LOOKUP_MORE.format(n=total - len(found)))
    _finish_rows(ans, asker, deps, deadline, link_hint_due)
    if kind == "request" and len(found) == 1 and ans.controls and ans.rows[0].requestable:
        ans.preselect = ans.rows[0].key
    return ans


def _my_requests(asker: Asker, deps: Deps) -> Answer:
    ans = Answer("my_requests", wrong=False)
    if not asker.can_request:
        _offer(ans, asker, deps, link_hint_due=True, seerr_ok=True)
        if not ans.lines:
            ans.lines.append(texts.LINK_HINT)
        return ans
    try:
        reqs = deps.seerr.user_requests(asker.seerr_user_id, take=10)
    except Exception as e:                             # noqa: BLE001
        log.warning("ask: Seerr requests unreadable (%s)", type(e).__name__)
        ans.lines.append(texts.SEERR_DOWN)
        return ans
    if not reqs:
        ans.text = texts.NO_REQUESTS
        return ans
    for q in reqs:
        t = deps.resolver.title_of(q["media_type"], q["tmdb_id"])
        if t is None:
            continue
        r = _row(t, "lookup")
        ms, rs = q.get("media_status"), q.get("status")
        status = ("available" if ms == 5 else "partial" if ms == 4 else "blocked" if ms == 6
                  else "not_here" if ms == 7 else "declined" if rs == 3 else "approved" if rs == 2
                  else "pending" if rs == 1 else "requested")
        r.status = TitleStatus(status, media_type=r.media_type)
        r.shown = True
        ans.rows.append(r)
    if not ans.rows:
        ans.lines.append(texts.REQUESTS_UNREADABLE)   # Seerr had requests; TMDB knew none of them
        return ans
    ans.groups = [("Your latest requests", ans.rows)]
    return ans


# --- the model's titles -------------------------------------------------------------------------------------


def _resolve_suggestions(sugg: list, deps: Deps, deadline: float) -> tuple[list[tuple[Title, Any]], list[str], int]:
    """(resolved in the model's order, names that didn't resolve, names not checked before the deadline)."""
    futs = {_POOL.submit(deps.resolver.resolve, s.title, s.year, s.media_type): s for s in sugg}
    done, pending = wait(futs, timeout=_left(deadline))
    for f in pending:
        f.cancel()
    got, dropped = [], []
    for f, s in futs.items():
        if f not in done:
            continue
        try:
            t = f.result()
        except Unavailable:
            raise
        except Exception:                              # noqa: BLE001 - one bad name: dropped
            t = None
        if t is None:
            dropped.append(s.title)
        else:
            got.append((t, s))
    order = {id(s): i for i, s in enumerate(sugg)}
    got.sort(key=lambda ts: order[id(ts[1])])
    return got, dropped, len(pending)


def _model_lines(ans: Answer) -> None:
    if ans.dropped:
        ans.lines.append(_dropped_line(len(ans.dropped)))
    if ans.unchecked:
        ans.lines.append(texts.UNCHECKED.format(n=ans.unchecked))


def _list_answer(question: str, parsed: Parsed, asker: Asker, deps: Deps, deadline: float, link_hint_due: bool,
                 meter: _Meter) -> Answer:
    ans = Answer("list")
    target = header = None
    coll_id = None
    if parsed.target is not None:
        t = parsed.target
        target = deps.resolver.resolve(t.title, t.year, t.media_type)
        if target is None and t.year is not None and not _year_typed(question, t.year):
            target = deps.resolver.resolve(t.title, None, t.media_type)      # the model's year was a guess
        facts = deps.resolver.target_facts(target) if target is not None else None
        if facts is not None:
            target = facts.title
            header = Header(facts.title, facts.status, facts.new, facts.overview)
            coll_id = facts.collection_id
        else:
            target = None
            ans.lines.append(texts.TARGET_NOT_FOUND)
    if coll_id is None and parsed.franchise:
        coll_id = deps.resolver.collection_by_name(parsed.franchise)
    coll_name, parts = None, []
    if coll_id is not None:
        got = deps.resolver.collection(coll_id)
        if got is not None:
            coll_name, parts = got
    coll = catch_up_parts(parts, target) if target is not None else franchise_parts(parts)
    ans.target_key = (target.media_type, target.tmdb_id) if target is not None else None
    payload = {"question": question, "wants": parsed.wants, "media": parsed.media,
               "target": None if header is None else {
                   "title": header.title.title, "year": header.title.year, "release_date": header.title.release_date,
                   "status": header.status, "overview": header.overview, "collection": coll_name},
               "collection_titles": [{"title": p.title, "year": p.year} for p in coll]}
    sugg, call = deps.model.suggest(payload, deadline)
    meter.add(call)
    if sugg is None:
        if not coll:
            return _no_answer(call.kind)
        sugg = []                                      # the collection alone still answers a list question
    resolved, ans.dropped, ans.unchecked = _resolve_suggestions(sugg, deps, deadline)
    ans.model_resolved = len(resolved)
    seen = {(p.media_type, p.tmdb_id) for p in coll}
    if ans.target_key:
        seen.add(ans.target_key)
    coll_rows = [_row(p, "collection") for p in coll]
    model_rows = []
    for t, s in resolved:
        k = (t.media_type, t.tmdb_id)
        if k in seen:
            for r in coll_rows:                        # a model title already in the collection: shown once
                if r.key == k and s.note and not r.note:
                    r.note = s.note
            continue
        seen.add(k)
        model_rows.append(_row(t, "model", s.note))
    target_rows = [_row(header.title, "target")] if header is not None else []
    # the most relevant first: target, collection, then the model's own order; the cut keeps the model's top picks
    ans.rows = target_rows + coll_rows + model_rows
    _cut(ans, ans.rows, deps.max_titles)
    if header is not None:
        header.row = target_rows[0]
    ans.header = header
    if any(r.shown for r in coll_rows):
        ans.groups.append((f"TMDB collection: {coll_name}", [r for r in coll_rows if r.shown]))
    shown_model = sorted((r for r in model_rows if r.shown), key=_release_key)   # drawn in release order (A4.4)
    if shown_model:
        ans.groups.append(("Model's suggestion", shown_model))
    if header is not None and header.new:
        ans.lines.append(texts.NEW_TITLE_TV if header.title.media_type == "tv" else texts.NEW_TITLE)
    _model_lines(ans)
    return _finish_rows(ans, asker, deps, deadline, link_hint_due)


def _recommend_answer(question: str, parsed: Parsed, asker: Asker, deps: Deps, deadline: float,
                      link_hint_due: bool, meter: _Meter) -> Answer:
    ans = Answer("recommend")
    idx = hist.snapshot_index(deps.db)
    view = hist.asker_view(deps.db, idx, asker.viewer_id, deps.details)
    if not view.personalised:
        ans.lines.append(texts.NOT_PERSONALISED.get(view.reason or "unlinked", texts.NOT_PERSONALISED["unlinked"]))
    types = ["movie", "tv"] if parsed.media == "any" else [parsed.media]
    pool: list[dict] = []
    if idx is not None:
        for mt in types:
            pool += hist.shortlist(idx, view, mt, deps.details)
        pool.sort(key=lambda r: (-r["score"], r["tmdb_id"]))
        pool = pool[: hist.SHORTLIST_MAX]

    def name(key: tuple[str, int]) -> dict:
        item = (idx.library.get(key) if idx else None) or {}
        d = deps.details(*key) or {}
        return {"title": item.get("title") or d.get("title") or d.get("name") or "", "year": item.get("year"),
                "type": key[0]}
    payload = {"question": question, "wants": parsed.wants, "media": parsed.media,
               "your_history": [name(k) for k in view.history] if view.personalised else [],
               "on_server": [{"title": r["title"], "year": r["year"], "type": r["media_type"]} for r in pool],
               "finished": [name(k) for k in sorted(view.finished)[:FINISHED_FOR_MODEL]] if view.personalised else []}
    sugg, call = deps.model.suggest(payload, deadline)
    meter.add(call)
    if sugg is None:
        return _no_answer(call.kind)
    resolved, ans.dropped, ans.unchecked = _resolve_suggestions(sugg, deps, deadline)
    ans.model_resolved = len(resolved)
    rows, seen = [], set()
    for t, s in resolved:
        k = (t.media_type, t.tmdb_id)
        if k in seen or k in view.finished or t.media_type not in types:      # A5.2; "a movie" means a movie
            continue
        seen.add(k)
        rows.append(_row(t, "model", s.note))
    lib = set(idx.library) if idx else set()
    limit = deps.max_titles
    on = [r for r in rows if r.key in lib]             # A4.4: on Plex first, the model's order within each part
    off = [r for r in rows if r.key not in lib]

    def half_on_plex() -> bool:
        n = min(limit, len(on) + len(off))
        return n > 0 and 2 * min(len(on), limit) >= n
    for item in pool:                                  # A5.6: at least half on Plex when the server has enough
        if half_on_plex():
            break
        k = (item["media_type"], item["tmdb_id"])
        if k in seen:
            continue
        seen.add(k)
        on.append(Row(k[0], k[1], item["title"], item["year"], None, "history"))
    ordered = on + off
    if idx is not None and idx.finishers is not None:
        for r in ordered:
            r.finished_by = hist.finished_count(idx, r.key)
    ans.rows = ordered
    _cut(ans, ordered, limit)
    # groups keep the on-Plex-first order; each row carries its own source label (A3.4)
    on_shown = [r for r in on if r.shown]
    off_shown = [r for r in off if r.shown]
    if on_shown:
        ans.groups.append(("On Plex now", on_shown))
    if off_shown:
        ans.groups.append(("Not on Plex yet", off_shown))
    _model_lines(ans)
    return _finish_rows(ans, asker, deps, deadline, link_hint_due)


# --- entry point --------------------------------------------------------------------------------------------


def build_answer(question: str, routed: Routed | None, asker: Asker, deps: Deps, *, deadline: float,
                 model_state: str = "ok", link_hint_due: bool = False) -> Answer:
    """`model_state`: ok | capped (the daily cap: model questions refused) | off (no key/URL). Never raises for
    TMDB being down; the model calls already made are counted either way."""
    meter = _Meter()
    try:
        ans = _build(question, routed, asker, deps, deadline, model_state, link_hint_due, meter)
    except Unavailable:
        ans = Answer("tmdb_down", outcome="failed", text=texts.TMDB_DOWN, retry=True, wrong=False, error="tmdb")
    return meter.stamp(ans)


def _build(question: str, routed: Routed | None, asker: Asker, deps: Deps, deadline: float, model_state: str,
           link_hint_due: bool, meter: _Meter) -> Answer:
    help_text = texts.help_text(deps.per_10min, deps.per_day, deps.question_days)
    model_ok = model_state == "ok" and deps.model is not None
    if routed is not None:
        if routed.kind in ("help", "empty"):
            return _fixed("help", help_text)
        if routed.kind == "too_long":
            return _fixed("too_long", texts.TOO_LONG)
        if routed.kind == "pointer":
            return _fixed("pointer", texts.POINTER)
        if routed.kind == "other_person":
            return _fixed("other_person", texts.OTHER_PERSON)
        if routed.kind == "my_requests":
            return _my_requests(asker, deps)
        if routed.kind in ("status", "request"):
            if not (routed.open and model_ok):
                found, total = _lookup(list(routed.alts or (routed.title or "",)), routed.year, deps)
                if found:
                    return _lookup_answer(routed.kind, found, total, asker, deps, deadline, link_hint_due)
                if not model_ok:
                    return _fixed("not_found", texts.NOT_FOUND.format(title=routed.title or ""))   # typed by the asker
            # an open capture, or no exact match: the model reads the question
    if not model_ok:
        return _no_model(model_state if model_state != "ok" else "off")
    parsed, call = deps.model.parse(question, deadline)
    meter.add(call)
    if parsed is None:
        return _no_answer(call.kind)
    return _from_parsed(question, parsed, asker, deps, deadline, link_hint_due, help_text, meter)


def _from_parsed(question: str, parsed: Parsed, asker: Asker, deps: Deps, deadline: float, link_hint_due: bool,
                 help_text: str, meter: _Meter) -> Answer:
    k = parsed.kind
    if k == "help":
        return _fixed("help", help_text)
    if k == "other_person":
        return _fixed("other_person", texts.OTHER_PERSON)
    if k == "off_topic":
        return _fixed("off_topic", texts.OFF_TOPIC)
    if k == "my_requests":
        return _my_requests(asker, deps)
    if k in ("status", "request"):
        if parsed.target is None:
            return _fixed("off_topic", texts.OFF_TOPIC)
        t = parsed.target
        found, total = _lookup([t.title], t.year, deps)
        if not found and t.year is not None and not _year_typed(question, t.year):
            found, total = _lookup([t.title], None, deps)
        if not found:
            return _fixed("not_found", texts.NOT_FOUND_GENERIC)       # never the model's text in a fixed line
        return _lookup_answer(k, found, total, asker, deps, deadline, link_hint_due)
    if k == "list" and (parsed.target is not None or parsed.franchise):
        return _list_answer(question, parsed, asker, deps, deadline, link_hint_due, meter)
    return _recommend_answer(question, parsed, asker, deps, deadline, link_hint_due, meter)
