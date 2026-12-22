"""ExplainService: the queue, the daily limit and storage (plan §2.4). One worker, one model call at a time.

- `request(run_id, media_type, tmdb_id, origin)` queues a unit: rewrite and on_demand first, then backfill and
  batch; one entry per pick (a second request only raises its priority). Nothing checks the desktop: a click
  always queues, and LiteLLM's routing decides who answers (owner, 2026-12-01).
- `work_pass()` drains the queue in the supervisor's thread (the supervisor runs a loop's passes one at a time,
  so this is the single worker). Each unit: the facts (T5) → claim a unit under the daily limit (one
  BEGIN IMMEDIATE) → why with at most one corrective retry → About (unless switched off, or too little time is
  left) → one `write_now` that stores the explanation and finishes the attempt. Only complete, checked text is stored (E4.4): when the
  why call gets no answer nothing is stored and the page shows the facts with Try again. A withheld why part is
  stored as withheld (never as ok) and counted (X2).
- `job(...)`: the in-memory state the page polls (queued with N ahead, writing, limit, no_answer).
- `shown(...)`: what the why page shows: the current stored explanation (latest row), whether its facts are
  older than today's (`stale`), and, when a Rewrite came back withheld or without an answer, the previous ok
  why part for the same facts (T1 note: a failed rewrite never hides a good explanation).
- `write_missing()`: queues every live pick with no explanation row yet, at most today's remaining units (an
  explanation from older facts is replaced when its page is opened, E5.5).
- `about_on()` / `set_about(on)`: the About switch, `kv.explain_about`, on by default (E1.8).
- `batch_pass()` (T9, every 60 s, plan §2.5): while a post-run window is open (`batch_window_h` after a live run
  that finished ok, triggered by the schedule, by hand or a top-off), queue that run's picks without a current
  ok explanation, then every other live pick without one, newest first, within today's remaining units. Per pick
  and window at most 2 units: a model failure is retried after 10 minutes, a withheld result not until the next
  window (or a click). It upserts the run's follow-up line (`run_followup`, kind 'explain').
- `stop()`: the console is stopping: the worker finishes its current unit and drains no more.
A withheld pick is re-batched in a later window once; after two withheld results for the same facts it waits
for a click, so a pick that always withholds can't spend a unit in every window (T9 review). A pick settled in
a window isn't re-checked in that window (a facts change mid-window is picked up on opening or next window).

Each unit has one deadline: an on-demand unit gets `timeout_s` in all (E4.3, the page polls for 75 s), a batch
unit three batch timeouts. The required why part runs first (its retry only if 10 s are left), then About with
what remains; each call gets the time remaining (T7 note).

Failures on our side never discard the owner's intent (checklist): a busy database at the claim puts the unit
back in the queue and ends the pass (the next pass retries); three unit errors in a row raise from the pass,
so the supervisor backs off and shows the error, and the rest stays queued. A busy
save waits the connection's 30 s, then records `not_saved`. A model failure (`no_answer`) blocks re-queueing on
opening for 10 minutes (the batch retry rule, T9); failures on our side (busy, error, not_saved) never block.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from ..db import DB
from ..explain import explain
from ..feedback.store import FeedbackStore, is_busy, kv_get, kv_set
from . import check, generate, prompt, render, store
from .client import LiteLlm
from .facts import build_facts
from ..swap import swapped_sql

log = logging.getLogger(__name__)

PRIORITY = {"rewrite": 0, "on_demand": 0, "backfill": 1, "batch": 1}
ABOUT_KEY = "explain_about"
BUSY_MS = 5000
ABOUT_STATUS = {"ok": "ok", "unknown": "unknown_film", "withheld": "withheld", "no_answer": "no_answer"}
NO_ANSWER_HOLD_S = 600                              # a model failure isn't retried on opening for 10 minutes
OUR_SIDE = ("busy", "error", "not_saved")           # never block a retry
MAX_ERRORS = 3                                      # unit errors in a row before a pass gives up
TRIGGERS = ("schedule", "manual", "topoff")         # the live runs that open a post-run window
MAX_WITHHELD = 2                                    # withheld results for the same facts before the batch stops
Key = tuple[int, str, int]


@dataclass
class Job:
    state: str                                      # queued | writing | done | limit | no_answer | skipped
    origin: str
    seq: int
    detail: str | None = None
    finished_at: float | None = None                # clock() when it last finished
    follow_up: str | None = None                    # a Rewrite asked while this unit was writing


class _Requeue(Exception):
    """Our side can't start the unit now (database busy): back in the queue, end the pass."""


class ExplainService:
    def __init__(self, db: DB, store_: FeedbackStore, cfg: Any, llm: LiteLlm, clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic, web: Any = None):
        self.db, self.store, self.cfg, self.llm = db, store_, cfg, llm
        self.web = web                                # explainer.web.AboutWeb, or None (usage tuning 5)
        self.clock, self.monotonic = clock, monotonic
        self._lock = threading.Lock()
        self._worker = threading.Lock()               # one unit at a time, whoever calls work_pass
        self._jobs: dict[Key, Job] = {}
        self._errors = 0                              # unit errors in a row, across passes (a success resets it)
        self.save_busy_ms: int | None = None          # None: the connection's 30 s (tests shorten it)
        self._stopping = False
        self._window: dict[str, Any] = {"run_id": None, "start": 0.0, "units": {}, "settled": set(), "limited": set()}
        self._seq = 0

    # --- the queue --------------------------------------------------------------------------------------

    def request(self, run_id: int, media_type: str, tmdb_id: int, origin: str = "on_demand") -> Job:
        key = (run_id, media_type, tmdb_id)
        with self._lock:
            job = self._jobs.get(key)
            if job and job.state in ("queued", "writing"):
                if job.state == "queued" and origin == "rewrite" and job.origin != "rewrite":
                    if PRIORITY[job.origin] > PRIORITY["rewrite"]:   # moving up: behind earlier clicks (FIFO)
                        self._seq += 1
                        job.seq = self._seq
                    job.origin = "rewrite"              # a Rewrite always replaces a current row
                elif job.state == "queued" and PRIORITY[origin] < PRIORITY[job.origin]:
                    self._seq += 1                      # a click on a batch-queued pick moves it up, behind
                    job.origin, job.seq = origin, self._seq   # earlier clicks (first in, first out)
                elif job.state == "writing" and origin == "rewrite":
                    job.follow_up = origin              # never drop a Rewrite: it runs after this unit
                return replace(job)
            self._seq += 1
            job = self._jobs[key] = Job("queued", origin, self._seq)
            return replace(job)

    def ahead(self, run_id: int, media_type: str, tmdb_id: int) -> int:
        """How many units run before this one (the page's "N ahead")."""
        with self._lock:
            me = self._jobs.get((run_id, media_type, tmdb_id))
            if not me or me.state != "queued":
                return 0
            mine = (PRIORITY[me.origin], me.seq)
            return sum(1 for j in self._jobs.values() if j.state == "writing"
                       or (j.state == "queued" and (PRIORITY[j.origin], j.seq) < mine))

    def job(self, run_id: int, media_type: str, tmdb_id: int) -> Job | None:
        """A copy taken under the lock (a page thread never sees a half-updated job)."""
        with self._lock:
            j = self._jobs.get((run_id, media_type, tmdb_id))
            return replace(j) if j else None

    def _next(self) -> tuple[Key, Job] | None:
        with self._lock:
            queued = [(PRIORITY[j.origin], j.seq, k) for k, j in self._jobs.items() if j.state == "queued"]
            if not queued:
                return None
            _, _, key = min(queued)
            job = self._jobs[key]
            job.state = "writing"
            return key, job

    def _set(self, key: Key, state: str, detail: str | None = None) -> None:
        with self._lock:
            job = self._jobs.get(key)
            if not job:
                return
            if state == "queued":                       # back in the queue, keeping its place
                job.state = "queued"
                return
            job.state, job.detail, job.finished_at = state, detail, self.clock()
            if job.follow_up:                           # a Rewrite asked meanwhile
                self._seq += 1
                job.state, job.origin, job.seq, job.follow_up = "queued", job.follow_up, self._seq, None

    def work_pass(self) -> int:
        """Drain the queue, one unit at a time. Returns the number of units handled."""
        if not self._worker.acquire(blocking=False):
            return 0                                  # another pass is draining the queue
        try:
            return self._drain()
        finally:
            self._worker.release()

    def _drain(self) -> int:
        n = 0
        while not self._stopping and (nxt := self._next()) is not None:
            key, job = nxt
            try:
                state, detail = self._unit(key, job.origin)
            except _Requeue:
                self._set(key, "queued")
                log.warning("explainer: database busy; %d unit(s) wait for the next pass", self.queued())
                break
            except Exception:                       # one bad pick never stops the worker...
                log.exception("explainer: unit for run %s %s %s failed", *key)
                state, detail = "no_answer", "error"
            self._errors = self._errors + 1 if detail == "error" else 0
            self._set(key, state, detail)
            n += 1
            if self._errors >= MAX_ERRORS:                # ...but a systematic failure stalls, it doesn't discard:
                # raising makes the supervisor back off (5 s doubling to 600 s) and show the error
                # (the streak carries over: after the backoff each pass tries one unit until one succeeds)
                raise RuntimeError(f"explainer: {self._errors} units failed in a row; {self.queued()} left queued")
        return n

    def stop(self) -> tuple[int, bool]:
        """Drain no more units (the current one finishes, if the process lives long enough). Returns how many
        stay queued (lost with the process) and whether a unit is in progress."""
        self._stopping = True
        return self.queued(), self._worker.locked()

    def queued(self) -> int:
        with self._lock:
            return sum(1 for j in self._jobs.values() if j.state == "queued")

    # --- one unit ---------------------------------------------------------------------------------------

    def _deadline(self, origin: str) -> Callable[[], float]:
        e = self.cfg.explain
        total = e.timeout_s if PRIORITY[origin] == 0 else 3 * e.batch_timeout_s
        end = self.monotonic() + total
        per_call = e.timeout_s if PRIORITY[origin] == 0 else e.batch_timeout_s
        return lambda: min(per_call, end - self.monotonic())

    def _unit(self, key: Key, origin: str) -> tuple[str, str | None]:
        run_id, mt, tid = key
        if self._pruned(run_id):
            return "skipped", "this preview's details were pruned"
        if not self.is_pick(*key):                    # a runner-up or an unknown id never spends a unit
            return "skipped", "not a pick of this run"
        x = explain(self.db, run_id=run_id, media_type=mt, tmdb_id=tid)
        facts = build_facts(self.db, x)
        if origin != "rewrite" and self._current(key, facts["facts_hash"], ok_only=origin == "batch"):
            return "done", "exists"                   # written meanwhile (a click raced the batch): no second unit
        now = self.clock()
        try:
            attempt = self.store.write_now(lambda c: store.claim_attempt(
                c, run_id=run_id, media_type=mt, tmdb_id=tid, origin=origin, now=now,
                limit=self.cfg.explain.daily_limit), busy_ms=BUSY_MS)
        except sqlite3.OperationalError as e:
            if not is_busy(e):
                raise
            raise _Requeue from None
        if attempt is None:
            return "limit", str(store.day_start(now))  # blocks re-queueing for the rest of this Chicago day
        try:
            return self._write(key, origin, attempt, x, facts)
        except Exception:
            log.exception("explainer: unit for run %s %s %s failed after its claim", *key)
            self._finish(attempt, "no_answer", 0, "error")
            return "no_answer", "error"

    def _write(self, key: Key, origin: str, attempt: int, x: dict, facts: dict) -> tuple[str, str | None]:
        run_id, mt, tid = key
        remaining = self._deadline(origin)
        names = check.known_names(self.db, run_id) | {n for s in facts["payload"]["seeds"]
                                                      for n in s["finished_by"] + s["engaged_by"]}
        why = generate.write_why(self.llm, facts["payload"], names, timeout_s=remaining)   # the required part first
        if why.status == "no_answer":
            self._finish(attempt, "no_answer", why.calls, why.kind)
            return "no_answer", why.kind
        about = None
        if self.about_on() and remaining() < generate.MIN_RETRY_S:   # too little time left: don't wake anything
            about = generate.AboutResult("no_answer", kind="no_time")
        elif self.about_on():
            af = prompt.about_facts(self.db, mt, tid, x["title"], x["year"] if isinstance(x["year"], int) else None,
                                    payload=facts["payload"])
            about = generate.write_about(self.llm, af, names, timeout_s=remaining)
        calls = why.calls + (1 if about is not None and about.kind != "no_time" else 0)
        web_detail, about_web = None, None
        if about is not None and about.status == "unknown":
            about, web_detail, about_web, more = self._about_from_web(af, names, about, remaining)
            calls += more
        row = {"run_id": run_id, "media_type": mt, "tmdb_id": tid, "facts_hash": facts["facts_hash"],
               "prompt_version": prompt.PROMPT_VERSION, "origin": origin, "created_at": self.clock(),
               "why_status": why.status, "why_template": why.fields if why.status == "ok" else None,
               "why_text": render.plain(why.segments) if why.status == "ok" else None,
               "why_failures": (why.codes + [f"retry:{c}" for c in why.retry_codes]) or None,
               "why_model": why.model, "why_label": why.label or None,
               "about_status": ABOUT_STATUS[about.status] if about else "off",
               "about_text": about.text if about and about.status in ("ok", "unknown") else None,
               "about_model": about.model if about else None, "about_label": (about.label or None) if about else None,
               "based_on": {**facts["payload"], "about_web": about_web} if about_web else facts["payload"]}
        outcome = "ok" if why.status == "ok" else "withheld"
        detail = [] if outcome == "ok" else [",".join(why.codes)]
        if about and about.status in ("withheld", "no_answer"):   # nothing lost silently (X2b)
            detail.append("about:" + (",".join(about.codes) or about.kind or about.status))
        if web_detail:
            detail.append(web_detail)

        def write(c: sqlite3.Connection) -> int:
            eid = store.save_explanation(c, row)
            store.finish_attempt(c, attempt, outcome, calls, ";".join(detail) or None)
            return eid
        try:
            self.store.write_now(write, busy_ms=self.save_busy_ms)   # no page waits on this thread
        except sqlite3.OperationalError as e:
            if not is_busy(e):
                raise
            # nothing half-written (the transaction rolled back); recorded as ours, not the model's
            log.warning("explainer: database busy, explanation for run %s not saved", run_id)
            self._finish(attempt, "not_saved", calls, "busy")
            return "no_answer", "not_saved"
        return "done", outcome

    def _about_from_web(self, af: dict, names: set[str], about: generate.AboutResult,
                        remaining: Callable[[], float]) -> tuple[generate.AboutResult, str | None, dict | None, int]:
        """The model didn't know the title: one web search, then a second About call from the sources that name
        this title and year (usage tuning 5). Returns (about, attempt detail, `about_web` for based_on, extra model
        calls). Anything short of an ok answer keeps `unknown` (the fixed sentence)."""
        from .web import WEB_MARK
        if self.web is None or remaining() < generate.MIN_RETRY_S:
            return about, None, None, 0
        status, sources, urls = self.web.lookup(af)
        if status in ("limit", "busy"):                # no Brave call made
            return about, "about:search_cap" if status == "limit" else "about:search_busy", None, 0
        detail = f"{WEB_MARK}:{status}"
        if not sources or remaining() < generate.MIN_RETRY_S:
            return about, detail, None, 0
        second = generate.write_about(self.llm, af, names, timeout_s=remaining, sources=sources)
        if second.status != "ok":
            return about, f"{detail}:{','.join(second.codes) or second.kind or second.status}", None, 1
        from ..ask.web import site
        return second, detail, {"sites": sorted({site(u) for u in urls}), "urls": urls}, 1

    def retry_unknown(self) -> dict[str, int]:
        """D4 backfill: each pick whose latest explanation says `unknown_film` gets the web lookup and, on success,
        its About part updated in place (the why part and everything else stay). One daily unit each."""
        out = {"tried": 0, "ok": 0, "unknown": 0, "limit": 0}
        if self.web is None:
            raise RuntimeError("no web lookup: needs BRAVE_SEARCH_API_KEY and explain.web_search_per_day > 0")
        rows = self.db.conn.execute(
            "SELECT e.* FROM explanation e WHERE e.about_status = 'unknown_film' AND e.id = (SELECT MAX(id) FROM"
            " explanation x WHERE x.run_id = e.run_id AND x.media_type = e.media_type AND x.tmdb_id = e.tmdb_id)"
            " ORDER BY e.id").fetchall()
        for r in rows:
            run_id, mt, tid = r["run_id"], r["media_type"], r["tmdb_id"]
            x = explain(self.db, run_id=run_id, media_type=mt, tmdb_id=tid)
            payload = json.loads(r["based_on"])
            now = self.clock()
            attempt = self.store.write_now(lambda c: store.claim_attempt(
                c, run_id=run_id, media_type=mt, tmdb_id=tid, origin="backfill", now=now,
                limit=self.cfg.explain.daily_limit), busy_ms=BUSY_MS)
            if attempt is None:
                out["limit"] += 1
                break
            out["tried"] += 1
            af = prompt.about_facts(self.db, mt, tid, x["title"], x["year"] if isinstance(x["year"], int) else None,
                                    payload=payload)
            names = check.known_names(self.db, run_id) | {n for s in payload.get("seeds") or []
                                                          for n in s.get("finished_by", []) + s.get("engaged_by", [])}
            end = self.monotonic() + 3 * self.cfg.explain.batch_timeout_s
            remaining = lambda: min(self.cfg.explain.batch_timeout_s, end - self.monotonic())  # noqa: E731
            about, detail, about_web, calls = self._about_from_web(
                af, names, generate.AboutResult("unknown"), remaining)
            if about.status == "ok":
                based = {**payload, "about_web": about_web}

                def write(c: sqlite3.Connection, about=about, based=based, rid=r["id"], detail=detail) -> None:
                    c.execute("UPDATE explanation SET about_status = 'ok', about_text = ?, about_model = ?,"
                              " about_label = ?, based_on = ? WHERE id = ? AND about_status = 'unknown_film'",
                              (about.text, about.model, about.label or None, json.dumps(based), rid))
                    store.finish_attempt(c, attempt, "ok", calls, detail)
                self.store.write_now(write, busy_ms=BUSY_MS)
                out["ok"] += 1
            else:
                # like a first `known: false`: the unit finished and the fixed sentence stays
                self._finish(attempt, "ok", calls, detail or "about:no_time")
                out["unknown"] += 1
            if detail == "about:search_cap":
                out["limit"] += 1
                break
        return out

    def is_pick(self, run_id: int, media_type: str, tmdb_id: int) -> bool:
        """A pick of its run: a recommendation row (live), or a picked or pinned candidate (any run kind)."""
        return bool(self.db.conn.execute(
            "SELECT 1 FROM recommendation WHERE run_id = ? AND media_type = ? AND tmdb_id = ? UNION ALL"
            " SELECT 1 FROM candidate WHERE run_id = ? AND media_type = ? AND tmdb_id = ? AND outcome IN ('picked', 'pinned', 'replacement')"
            " LIMIT 1", (run_id, media_type, tmdb_id) * 2).fetchone())

    def _current(self, key: Key, facts_hash: str, ok_only: bool = False) -> bool:
        """A current row for these facts and prompt. The batch counts only an ok one: a withheld pick is retried
        in the next window (§2.5); a click on a withheld pick changes it only through Try again (a rewrite)."""
        r = store.current_for(self.db.conn, *key)
        return bool(r and r["facts_hash"] == facts_hash and r["prompt_version"] == prompt.PROMPT_VERSION
                    and (not ok_only or r["why_status"] == "ok") and not self._drifted(r))

    @staticmethod
    def _drifted(row: dict[str, Any]) -> bool:
        """An ok row whose stored template, rendered today from the facts it was written from, no longer gives the
        text the checks passed (`why_text`), e.g. render.py's wording changed: not current, so it's replaced (one
        rule for the page, open_pick, a unit's skip and the batch; T10 re-check). Unrenderable counts as drifted."""
        if row.get("why_status") != "ok" or row.get("why_text") is None:
            return False
        try:
            template, payload = json.loads(row["why_template"]), json.loads(row["based_on"])
            return render.plain(render.render_why(template, payload)) != row["why_text"]
        except (TypeError, ValueError, KeyError, AttributeError):
            return True

    def _finish(self, attempt: int, outcome: str, calls: int, detail: str | None) -> None:
        try:
            self.store.write_now(lambda c: store.finish_attempt(c, attempt, outcome, calls, detail), busy_ms=BUSY_MS)
        except sqlite3.OperationalError as e:
            if not is_busy(e):
                raise
            log.warning("explainer: database busy, attempt %s left to the sweep", attempt)

    def _pruned(self, run_id: int) -> bool:
        """A preview whose details were pruned (30 days): the facts are gone, so nothing is written (T10 note)."""
        r = self.db.conn.execute("SELECT kind, lineage_gaps FROM run WHERE id = ?", (run_id,)).fetchone()
        return bool(r and r["kind"] == "preview" and "pruned" in (r["lineage_gaps"] or ""))

    # --- what the page shows ----------------------------------------------------------------------------

    def shown(self, run_id: int, media_type: str, tmdb_id: int, facts_hash: str) -> dict[str, Any]:
        """The current explanation for the page: {row, why_row, stale, job}. `why_row` is the row whose why part
        to show: the latest, except that a rewrite that came back withheld keeps the previous ok text for the
        same facts. `stale`: written from older facts or an older prompt (E5.5)."""
        rows = [dict(r) for r in self.db.conn.execute(
            "SELECT * FROM explanation WHERE run_id = ? AND media_type = ? AND tmdb_id = ? ORDER BY id DESC",
            (run_id, media_type, tmdb_id))]
        row = rows[0] if rows else None
        why_row = row
        if row and row["why_status"] != "ok" and row["origin"] == "rewrite":
            why_row = next((r for r in rows[1:] if r["why_status"] == "ok" and r["facts_hash"] == row["facts_hash"]), row)
        def old(r):
            return bool(r and (r["facts_hash"] != facts_hash or r["prompt_version"] != prompt.PROMPT_VERSION
                               or self._drifted(r)))
        return {"row": row, "why_row": why_row, "stale": old(row), "why_stale": old(why_row),
                "job": self.job(run_id, media_type, tmdb_id)}

    def opening(self, s: dict[str, Any], now: float) -> str:
        """What opening the pick does, given `shown(...)`: one rule for the service and the page (T10 review).
        "current" (nothing to write), "active" (queued or writing), "limit" (today's units are used up),
        "held" (a model failure less than 10 minutes ago), "skipped" (can't be explained), else "queue". A
        failure on our side (busy, error, not_saved) never holds."""
        job = s["job"]
        if job is not None and job.state in ("queued", "writing"):
            return "active"
        if s["row"] is not None and not s["stale"]:
            return "current"
        if job is not None and job.state == "limit" and job.detail == str(store.day_start(now)):
            return "limit"
        if job is not None and job.state == "no_answer" and job.detail not in OUR_SIDE \
                and job.finished_at is not None and now - job.finished_at < NO_ANSWER_HOLD_S:
            return "held"
        if job is not None and job.state == "skipped":
            return "skipped"
        return "queue"

    def open_pick(self, run_id: int, media_type: str, tmdb_id: int, facts_hash: str) -> dict[str, Any]:
        """A why page opening: queue a unit when there is no current explanation, or it's stale (E4.2, E5.5),
        unless `opening` says otherwise."""
        s = self.shown(run_id, media_type, tmdb_id, facts_hash)
        if self.opening(s, self.clock()) == "queue" and not self._pruned(run_id):
            s["job"] = self.request(run_id, media_type, tmdb_id, "on_demand")
        return s

    # --- bulk and switches ------------------------------------------------------------------------------

    def _missing(self) -> tuple[list[Key], list[Key], int]:
        """Live picks with no explanation row (newest run first), those not already queued, and today's room:
        the one selection behind both the /explanations count and the button (T11 review)."""
        left = max(0, self.cfg.explain.daily_limit - store.units_today(self.db.conn, self.clock()) - self.queued())
        missing = [tuple(r) for r in self.db.conn.execute(
            "SELECT rec.run_id, rec.media_type, rec.tmdb_id FROM recommendation rec JOIN run r ON r.id = rec.run_id"
            " WHERE r.kind = 'run' AND rec.kind = 'new' AND NOT EXISTS (SELECT 1 FROM explanation e WHERE e.run_id = rec.run_id"
            " AND e.media_type = rec.media_type AND e.tmdb_id = rec.tmdb_id)"
            " ORDER BY r.started_at DESC, rec.lane, rec.score DESC, rec.id")]
        todo = [k for k in missing if not ((j := self.job(*k)) and j.state in ("queued", "writing"))]
        return missing, todo, left

    def missing_count(self) -> dict[str, int]:
        """What "Write missing explanations now" would queue, without queueing (the /explanations page's count)."""
        missing, todo, left = self._missing()
        return {"missing": len(missing), "queued": len(missing) - len(todo), "would_queue": min(left, len(todo)),
                "left_today": left, "limit_caps": len(todo) > left}

    def write_missing(self, origin: str = "backfill") -> dict[str, int]:
        """Queue every live pick without an explanation (newest run first), at most today's remaining units."""
        missing, todo, left = self._missing()
        for key in todo[:left]:
            self.request(*key, origin=origin)
        return {"missing": len(missing), "queued": min(left, len(todo)), "over_limit": max(0, len(todo) - left)}

    def about_on(self) -> bool:
        return kv_get(self.db.conn, ABOUT_KEY) != "off"

    def set_about(self, on: bool) -> None:
        self.store.write_now(lambda c: kv_set(c, ABOUT_KEY, "on" if on else "off"), busy_ms=BUSY_MS)

    # --- the post-run batch (T9) ------------------------------------------------------------------------

    def window_run(self) -> tuple[int, float] | None:
        """The live run whose post-run window is open now, and when it finished, or None. A live run with no
        trigger (its lineage write failed) counts too: it's still that week's run (T9 review)."""
        since = self.clock() - self.cfg.explain.batch_window_h * 3600
        r = self.db.conn.execute(
            "SELECT id, finished_at FROM run WHERE kind = 'run' AND status = 'ok'"
            " AND (run_trigger IN (?, ?, ?) OR run_trigger IS NULL)"
            " AND finished_at IS NOT NULL AND finished_at >= ? ORDER BY finished_at DESC LIMIT 1",
            TRIGGERS + (since,)).fetchone()
        return (r[0], r[1]) if r else None

    def batch_pass(self) -> dict[str, Any]:
        win = self.window_run()
        queued, errors = 0, 0
        if win is not None:
            queued, errors = self._queue_window(*win)
        # every follow-up still "writing" is kept up to date after its window closes (T9 review)
        open_lines = {r[0] for r in self.db.conn.execute(
            "SELECT run_id FROM run_followup WHERE kind = 'explain' AND status = 'writing'")}
        for run_id in open_lines | ({win[0]} if win else set()):
            self._write_followup(run_id)
        if errors:
            log.warning("explainer: %d pick(s) couldn't be checked in this batch pass", errors)
        return {"window": win[0] if win else None, "queued": queued, "errors": errors}

    def _queue_window(self, run_id: int, started: float) -> tuple[int, int]:
        w = self._window
        if w["run_id"] != run_id:                       # a new window: fresh per-pick unit counts
            w.update(run_id=run_id, start=started, units={}, settled=set(), limited=set())
        left = self.cfg.explain.daily_limit - store.units_today(self.db.conn, self.clock()) - self.queued()
        queued, errors = 0, 0
        now = self.clock()
        own = set(self._run_picks(run_id))
        for key in self._batch_order(run_id):
            if key in w["settled"]:
                continue
            job = self.job(*key)
            if job and job.state in ("queued", "writing"):
                continue
            # units already spent on this pick in this window, by the batch or by a click (T9 review)
            in_window = job is not None and job.finished_at is not None and job.finished_at >= w["start"]
            used = max(w["units"].get(key, 0), 1 if in_window else 0)
            if in_window and job.state != "no_answer":
                continue                                # done (ok or withheld), limit, skipped: not again this window
            if in_window and (used >= 2 or now - job.finished_at < NO_ANSWER_HOLD_S):
                continue                                # a model failure: once more, after 10 minutes
            if left <= 0:                               # no units left today: don't rebuild facts that can't be used
                w["limited"].add(key)                   # (the follow-up counts a written pick by its shown row first)
                continue
            try:
                state = self._batch_state(key, own=key in own)
            except Exception:                           # one bad pick never stalls the batch: skip and count
                log.exception("explainer: batch couldn't check run %s %s %s", *key)
                errors += 1
                continue
            if state == "settled":
                w["settled"].add(key)
                continue
            self.request(*key, origin="batch")
            if key in own and used:                     # the window run's retry goes ahead of older picks
                self._to_front(key)
            w["units"][key] = used + 1
            w["limited"].discard(key)
            queued += 1
            left -= 1
        return queued, errors

    def _to_front(self, key: Key) -> None:
        with self._lock:
            batch = [j.seq for j in self._jobs.values() if j.state == "queued" and PRIORITY[j.origin] == 1]
            job = self._jobs.get(key)
            if job and batch:
                job.seq = min(batch) - 1

    def _run_picks(self, run_id: int) -> list[Key]:
        return [tuple(r) for r in self.db.conn.execute(
            "SELECT run_id, media_type, tmdb_id FROM recommendation rec WHERE run_id = ? AND kind = 'new'"
            f" AND NOT {swapped_sql('rec')}", (run_id,))]

    def _batch_order(self, run_id: int) -> list[Key]:
        """That run's added picks first, then every other live pick, newest run first (the picks list's order)."""
        rows = self.db.conn.execute(
            "SELECT rec.run_id, rec.media_type, rec.tmdb_id FROM recommendation rec JOIN run r ON r.id = rec.run_id"
            f" WHERE r.kind = 'run' AND rec.kind = 'new' AND NOT {swapped_sql('rec')}"
            " ORDER BY rec.run_id != ?, r.started_at DESC, rec.lane, rec.score DESC, rec.id",
            (run_id,)).fetchall()
        return [tuple(r) for r in rows]

    def _batch_state(self, key: Key, own: bool) -> str:
        """"settled" when the pick has a current ok explanation, or a current withheld one that was already
        withheld twice for these facts: a withheld pick gets one more try in a later window, then waits for a
        click, so a pick that always withholds can't spend a unit in every window (T9 review). Else "todo"."""
        r = store.current_for(self.db.conn, *key)
        if not r or r["prompt_version"] != prompt.PROMPT_VERSION or r["why_status"] not in ("ok", "withheld"):
            return "todo"
        x = explain(self.db, run_id=key[0], media_type=key[1], tmdb_id=key[2])
        if r["facts_hash"] != build_facts(self.db, x)["facts_hash"]:
            return "todo"                               # outdated (E5.1 "or with an outdated one")
        if r["why_status"] == "ok":
            return "todo" if self._drifted(dict(r)) else "settled"
        withheld = self.db.conn.execute(
            "SELECT COUNT(*) FROM explanation WHERE run_id = ? AND media_type = ? AND tmdb_id = ? AND facts_hash = ?"
            " AND prompt_version = ? AND why_status = 'withheld'", key + (r["facts_hash"], prompt.PROMPT_VERSION)).fetchone()[0]
        return "settled" if withheld >= MAX_WITHHELD else "todo"

    def _shown_ok(self, key: Key) -> str | None:
        """What the why page shows for the follow-up count (the same rule as `shown`): "ok", "withheld" or None."""
        rows = [dict(r) for r in self.db.conn.execute(
            "SELECT why_status, origin, facts_hash FROM explanation WHERE run_id = ? AND media_type = ? AND tmdb_id = ?"
            " ORDER BY id DESC", key)]
        if not rows:
            return None
        row = rows[0]
        if row["why_status"] != "ok" and row["origin"] == "rewrite" and any(
                r["why_status"] == "ok" and r["facts_hash"] == row["facts_hash"] for r in rows[1:]):
            return "ok"
        return row["why_status"]

    def followup(self, run_id: int) -> tuple[str, str] | None:
        """The run's explain follow-up: (status, detail), e.g. ("partial", "5 of 7 written; 2 not: model didn't
        answer (1), withheld by the checks (1)"). None for a run with no added picks."""
        picks = self._run_picks(run_id)
        if not picks:
            return None
        limited = self._window["limited"] if self._window["run_id"] == run_id else set()
        written, why_not = 0, {}
        for key in picks:
            shown = self._shown_ok(key)
            job = self.job(*key)
            if shown == "ok":
                written += 1
                continue
            if shown == "withheld":
                reason = "withheld by the checks"
            elif job and job.state in ("queued", "writing"):
                reason = "still being written"
            elif (job and job.state == "limit") or key in limited:
                reason = "daily limit reached"
            elif job and job.state == "no_answer" and job.detail in OUR_SIDE:
                reason = "not saved (database busy or an error)"
            elif job and job.state == "no_answer":
                reason = "model didn't answer"
            else:
                reason = "not tried yet"
            why_not[reason] = why_not.get(reason, 0) + 1
        n = len(picks)
        detail = f"{written} of {n} written"
        if why_not:
            detail += f"; {n - written} not: " + ", ".join(f"{k} ({v})" for k, v in sorted(why_not.items()))
        status = "complete" if written == n else "writing" if "still being written" in why_not else "partial"
        return status, detail

    def _write_followup(self, run_id: int) -> None:
        line = self.followup(run_id)
        if line is None:
            return
        status, detail = line
        stored = self.db.conn.execute("SELECT status, detail FROM run_followup WHERE run_id = ? AND kind = 'explain'",
                                      (run_id,)).fetchone()
        if stored and tuple(stored) == (status, detail):
            return                                      # unchanged: no write lock taken
        try:
            self.store.write_now(lambda c: c.execute(
                "INSERT INTO run_followup (run_id, kind, status, detail, at) VALUES (?, 'explain', ?, ?, ?)"
                " ON CONFLICT (run_id, kind) DO UPDATE SET status = excluded.status, detail = excluded.detail,"
                " at = excluded.at", (run_id, status, detail, self.clock())), busy_ms=BUSY_MS)
        except sqlite3.OperationalError as e:
            if not is_busy(e):
                raise
            log.warning("explainer: database busy, follow-up for run %s not updated (next pass)", run_id)


def retry_unknown_cli(cfg: Any, db: DB) -> int:
    """`recommender explain --retry-unknown` (usage tuning D4), run in the console container for its keys."""
    import sys

    from ..config import ConsoleSecrets
    from .web import about_web_from
    secrets = ConsoleSecrets.from_env()
    if not (cfg.urls.litellm and secrets.litellm_api_key):
        print("needs urls.litellm and LITELLM_API_KEY", file=sys.stderr)
        return 2
    web = about_web_from(cfg, secrets.brave_search_api_key, db)
    if web is None:
        print("needs BRAVE_SEARCH_API_KEY and explain.web_search_per_day > 0", file=sys.stderr)
        return 2
    llm = LiteLlm(cfg.urls.litellm, secrets.litellm_api_key, cfg.explain.model)
    print(json.dumps(ExplainService(db, FeedbackStore(db), cfg, llm, web=web).retry_unknown()))
    return 0
