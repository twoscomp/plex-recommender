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

log = logging.getLogger(__name__)

PRIORITY = {"rewrite": 0, "on_demand": 0, "backfill": 1, "batch": 1}
ABOUT_KEY = "explain_about"
BUSY_MS = 5000
ABOUT_STATUS = {"ok": "ok", "unknown": "unknown_film", "withheld": "withheld", "no_answer": "no_answer"}
NO_ANSWER_HOLD_S = 600                              # a model failure isn't retried on opening for 10 minutes
OUR_SIDE = ("busy", "error", "not_saved")           # never block a retry
MAX_ERRORS = 3                                      # unit errors in a row before a pass gives up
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
                 monotonic: Callable[[], float] = time.monotonic):
        self.db, self.store, self.cfg, self.llm = db, store_, cfg, llm
        self.clock, self.monotonic = clock, monotonic
        self._lock = threading.Lock()
        self._worker = threading.Lock()               # one unit at a time, whoever calls work_pass
        self._jobs: dict[Key, Job] = {}
        self._errors = 0                              # unit errors in a row, across passes (a success resets it)
        self.save_busy_ms: int | None = None          # None: the connection's 30 s (tests shorten it)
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
        while (nxt := self._next()) is not None:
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
        if origin != "rewrite" and self._current(key, facts["facts_hash"]):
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
            af = prompt.about_facts(self.db, mt, tid, x["title"], x["year"] if isinstance(x["year"], int) else None)
            about = generate.write_about(self.llm, af, names, timeout_s=remaining)
        calls = why.calls + (1 if about is not None and about.kind != "no_time" else 0)
        row = {"run_id": run_id, "media_type": mt, "tmdb_id": tid, "facts_hash": facts["facts_hash"],
               "prompt_version": prompt.PROMPT_VERSION, "origin": origin, "created_at": self.clock(),
               "why_status": why.status, "why_template": why.fields if why.status == "ok" else None,
               "why_text": render.plain(why.segments) if why.status == "ok" else None,
               "why_failures": (why.codes + [f"retry:{c}" for c in why.retry_codes]) or None,
               "why_model": why.model, "why_label": why.label or None,
               "about_status": ABOUT_STATUS[about.status] if about else "off",
               "about_text": about.text if about and about.status in ("ok", "unknown") else None,
               "about_model": about.model if about else None, "about_label": (about.label or None) if about else None,
               "based_on": facts["payload"]}
        outcome = "ok" if why.status == "ok" else "withheld"
        detail = [] if outcome == "ok" else [",".join(why.codes)]
        if about and about.status in ("withheld", "no_answer"):   # nothing lost silently (X2b)
            detail.append("about:" + (",".join(about.codes) or about.kind or about.status))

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

    def is_pick(self, run_id: int, media_type: str, tmdb_id: int) -> bool:
        """A pick of its run: a recommendation row (live), or a picked or pinned candidate (any run kind)."""
        return bool(self.db.conn.execute(
            "SELECT 1 FROM recommendation WHERE run_id = ? AND media_type = ? AND tmdb_id = ? UNION ALL"
            " SELECT 1 FROM candidate WHERE run_id = ? AND media_type = ? AND tmdb_id = ? AND outcome IN ('picked', 'pinned')"
            " LIMIT 1", (run_id, media_type, tmdb_id) * 2).fetchone())

    def _current(self, key: Key, facts_hash: str) -> bool:
        r = store.current_for(self.db.conn, *key)
        return bool(r and r["facts_hash"] == facts_hash and r["prompt_version"] == prompt.PROMPT_VERSION)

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
            return bool(r and (r["facts_hash"] != facts_hash or r["prompt_version"] != prompt.PROMPT_VERSION))
        return {"row": row, "why_row": why_row, "stale": old(row), "why_stale": old(why_row),
                "job": self.job(run_id, media_type, tmdb_id)}

    def open_pick(self, run_id: int, media_type: str, tmdb_id: int, facts_hash: str) -> dict[str, Any]:
        """A why page opening: queue a unit when there is no current explanation, or it's stale (E4.2, E5.5)."""
        s = self.shown(run_id, media_type, tmdb_id, facts_hash)
        job = s["job"]
        now = self.clock()
        limited = job and job.state == "limit" and job.detail == str(store.day_start(now))
        # a model failure waits 10 minutes (or Try again); a failure on our side never blocks (E5.1)
        held = job and job.state == "no_answer" and job.detail not in OUR_SIDE \
            and job.finished_at is not None and now - job.finished_at < NO_ANSWER_HOLD_S
        if (s["row"] is None or s["stale"]) and not (job and job.state in ("queued", "writing")) \
                and not limited and not held:
            if not self._pruned(run_id):
                s["job"] = self.request(run_id, media_type, tmdb_id, "on_demand")
        return s

    # --- bulk and switches ------------------------------------------------------------------------------

    def write_missing(self, origin: str = "backfill") -> dict[str, int]:
        """Queue every live pick without an explanation (newest run first), at most today's remaining units."""
        left = max(0, self.cfg.explain.daily_limit - store.units_today(self.db.conn, self.clock()) - self.queued())
        missing = [tuple(r) for r in self.db.conn.execute(
            "SELECT rec.run_id, rec.media_type, rec.tmdb_id FROM recommendation rec JOIN run r ON r.id = rec.run_id"
            " WHERE r.kind = 'run' AND NOT EXISTS (SELECT 1 FROM explanation e WHERE e.run_id = rec.run_id"
            " AND e.media_type = rec.media_type AND e.tmdb_id = rec.tmdb_id)"
            " ORDER BY r.started_at DESC, rec.lane, rec.score DESC, rec.id")]
        todo = [k for k in missing if not ((j := self.job(*k)) and j.state in ("queued", "writing"))]
        for key in todo[:left]:
            self.request(*key, origin=origin)
        return {"missing": len(missing), "queued": min(left, len(todo)), "over_limit": max(0, len(todo) - left)}

    def about_on(self) -> bool:
        return kv_get(self.db.conn, ABOUT_KEY) != "off"

    def set_about(self, on: bool) -> None:
        self.store.write_now(lambda c: kv_set(c, ABOUT_KEY, "on" if on else "off"), busy_ms=BUSY_MS)
