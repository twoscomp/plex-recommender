"""Console writes to the shared engine.db, and what happens when the database is busy.

Until the engine is redeployed (T17), Monday's run uses today's engine image, which can hold the
write lock for its whole lifecycle loop (tens of seconds). Two kinds of write, two behaviours:

- `write_now(fn)`: one short `BEGIN IMMEDIATE` transaction that waits up to the busy timeout
  (30 s, `db.BUSY_TIMEOUT_S`) and then raises. It never queues. Use it for anything someone
  reads back or acts on: digest rows (M6.3 "row first"), claiming or marking a DM sent (the cap
  in M5.3 counts those rows), opt-out state, cursors, identity links.
- `save_or_queue(label, fn)`: for viewer input that must not be lost and that nothing reads back
  straight away: answers (idempotent upserts). A Stop or Not me is not one of these: its
  `dm_event` row is written together with the opt-out state in one `write_now`, so it can never
  be counted without taking effect (M5.7); if that raises, the viewer is told it didn't save. If the DB stays busy,
  the write joins an in-memory queue, retried in order by the console's `feedback_retry` loop.
  While anything is queued, new ones go straight behind it without touching the DB, so a later
  answer can't overtake an earlier one and nobody waits twice.

Nothing is dropped silently: a full queue refuses (the caller tells the viewer), a queued write
that later fails for a non-lock reason is logged and counted, `/healthz` turns 503 when the queue
is stuck or a write was lost, and pending writes are logged by label before shutdown tries once more.

Reads don't need this module: WAL readers never block, so use `db.conn` directly.

Both calls can block for the busy timeout: call them from a worker thread (`asyncio.to_thread`),
after the Discord interaction has been deferred. Labels name the kind of write and prompt or digest
ids, never Discord or Plex user IDs: they go to the logs.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from ..db import DB

log = logging.getLogger(__name__)

WriteFn = Callable[[sqlite3.Connection], Any]
BUSY_CODES = {5, 6}          # SQLITE_BUSY, SQLITE_LOCKED
STUCK_AFTER_S = 600          # /healthz: oldest queued write older than this is a problem
LOSS_ALERT_S = 3600          # /healthz: a refused or failed write keeps it 503 for this long


class OpenTransaction(RuntimeError):
    """The calling thread's connection already has an uncommitted transaction (a bug elsewhere)."""


class SplitTransaction(RuntimeError):
    """A write function committed or rolled back by itself, so its writes weren't atomic."""


def is_busy(e: BaseException) -> bool:
    if not isinstance(e, sqlite3.OperationalError):
        return False
    code = getattr(e, "sqlite_errorcode", None)
    if code is not None:
        return (code & 0xFF) in BUSY_CODES
    msg = str(e).lower()
    return "locked" in msg or "busy" in msg


@dataclass
class WriteResult:
    written: bool          # committed now
    queued: bool = False   # will be retried; counts as saved for the viewer

    @property
    def saved(self) -> bool:
        return self.written or self.queued


@dataclass
class _Pending:
    label: str
    fn: WriteFn
    first_at: float
    attempts: int = 1


class FeedbackStore:
    def __init__(self, db: DB, max_queue: int = 10_000, clock: Callable[[], float] = time.time):
        self.db = db
        self.max_queue = max_queue
        self.clock = clock
        self._queue: deque[_Pending] = deque()
        self._lock = threading.Lock()
        self.refused = 0     # queue full
        self.failed = 0      # queued write that later failed for a non-lock reason
        self.last_loss_at: float | None = None

    # --- state ---------------------------------------------------------------------------------
    def pending(self) -> int:
        return len(self._queue)

    def oldest_pending_age(self) -> float | None:
        try:
            head = self._queue[0]      # the retry thread may empty the queue at any moment
        except IndexError:
            return None
        return self.clock() - head.first_at

    def problems(self) -> list[str]:
        out = []
        age = self.oldest_pending_age()
        if age is not None and age > STUCK_AFTER_S:
            out.append(f"feedback queue stuck: {len(self._queue)} pending, oldest {age / 60:.0f} min")
        if self.last_loss_at is not None and self.clock() - self.last_loss_at < LOSS_ALERT_S:
            out.append(f"feedback writes lost: {self.refused} refused, {self.failed} failed")
        return out

    # --- writes --------------------------------------------------------------------------------
    def _conn(self) -> sqlite3.Connection:
        conn = self.db.conn
        if conn.in_transaction:
            raise OpenTransaction("console write started while this thread has an uncommitted transaction")
        return conn

    def _run(self, fn: WriteFn, busy_ms: int | None = None) -> Any:
        conn = self._conn()
        previous_ms = None
        if busy_ms is not None:
            previous_ms = conn.execute("PRAGMA busy_timeout").fetchone()[0]
            conn.execute(f"PRAGMA busy_timeout = {int(busy_ms)}")
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("SAVEPOINT console_write")   # a commit inside fn destroys it
                value = fn(conn)
                try:
                    conn.execute("RELEASE console_write")
                except sqlite3.OperationalError:
                    raise SplitTransaction("write function committed or rolled back by itself") from None
                if not conn.in_transaction:
                    raise SplitTransaction("write function committed or rolled back by itself")
                conn.commit()
                return value
            except BaseException:
                if conn.in_transaction:
                    conn.rollback()
                raise
        finally:
            if previous_ms is not None:
                conn.execute(f"PRAGMA busy_timeout = {int(previous_ms)}")

    def write_now(self, fn: WriteFn, busy_ms: int | None = None) -> Any:
        """Run `fn(conn)` in one transaction and return its value. Raises on busy (after `busy_ms`, or
        the connection's 30 s); never queues."""
        return self._run(fn, busy_ms)

    def save_or_queue(self, label: str, fn: WriteFn) -> WriteResult:
        """Write viewer input now, or queue it if the DB stays busy. `fn` must be safe to run later
        (an idempotent upsert or an append) and its return value is discarded."""
        with self._lock:
            self._conn()                      # a caller bug must not touch the queue
            if not self._queue:
                try:
                    self._run(fn)
                    return WriteResult(written=True)
                except sqlite3.OperationalError as e:
                    if not is_busy(e):
                        raise
                    log.warning("feedback write %s: database busy, queued for retry", label)
            if len(self._queue) >= self.max_queue:
                self.refused += 1
                self.last_loss_at = self.clock()
                log.error("feedback write %s refused: retry queue full (%d pending)", label, len(self._queue))
                return WriteResult(written=False)
            self._queue.append(_Pending(label, fn, self.clock()))
            return WriteResult(written=False, queued=True)

    def flush(self, busy_ms: int | None = None) -> int:
        """Retry queued writes in order; stop at the first that still finds the DB busy. Returns writes done."""
        with self._lock:
            return self._flush_locked(busy_ms)

    def _flush_locked(self, busy_ms: int | None = None) -> int:
        if self._queue:
            self._conn()
        done = 0
        while self._queue:
            p = self._queue[0]
            try:
                self._run(p.fn, busy_ms)
            except OpenTransaction:
                raise                         # leave the queue as it is
            except sqlite3.OperationalError as e:
                if is_busy(e):
                    p.attempts += 1
                    return done
                self._fail(p, e)
            except Exception as e:  # noqa: BLE001 - logged loudly and counted, never silent
                self._fail(p, e)
            else:
                done += 1
                log.info("feedback write %s done after %d attempts (%.0f s late)",
                         p.label, p.attempts, self.clock() - p.first_at)
            self._queue.popleft()
        return done

    def _fail(self, p: _Pending, e: BaseException) -> None:
        self.failed += 1
        self.last_loss_at = self.clock()
        log.error("feedback write %s failed on retry and was discarded: %s: %s", p.label, type(e).__name__, e)

    def shutdown(self, timeout_s: float = 3.0) -> None:
        """On stop: log what's pending first (Swarm kills after 10 s), then one bounded last try."""
        if not self._queue:
            return
        log.warning("stopping with %d feedback writes pending (%s): trying once more",
                    len(self._queue), ", ".join(p.label for p in self._queue))
        if not self._lock.acquire(timeout=timeout_s):
            log.error("feedback writes not saved (retry in progress): %d", len(self._queue))
            return
        try:
            self._flush_locked(busy_ms=int(timeout_s * 1000))
        except Exception:  # noqa: BLE001 - shutting down; report below
            log.exception("last feedback flush failed")
        finally:
            self._lock.release()
        if self._queue:
            log.error("stopping with %d feedback writes not saved: %s", len(self._queue),
                      ", ".join(p.label for p in self._queue))
        else:
            log.info("all pending feedback writes saved before stopping")


# --- write functions (pass to write_now or save_or_queue) -------------------------------------

def record_watch(conn: sqlite3.Connection, *, plex_user_id: int, media_type: str, tmdb_id: int, season: int,
                 finished_at: float, tautulli_row_id: int | None, rec_id: int | None, kids: bool,
                 state: str = "new") -> bool:
    """A finished movie or season (`write_now`). True if new; False if this person already had one
    (M5.1: once ever). Missing values raise rather than being skipped."""
    cur = conn.execute(
        "INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at,"
        " tautulli_row_id, rec_id, kids, state) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (plex_user_id, media_type, tmdb_id, season) DO NOTHING",
        (plex_user_id, media_type, tmdb_id, season, finished_at, tautulli_row_id, rec_id, int(kids), state))
    return cur.rowcount == 1


def create_digest(conn: sqlite3.Connection, *, run_id: int, channel_id: str, nonce: str) -> tuple[int, bool]:
    """The digest row for a run, created before posting (M6.3; `write_now`). Returns (id, created)."""
    cur = conn.execute(
        "INSERT INTO digest (run_id, channel_id, nonce, state) VALUES (?, ?, ?, 'posting')"
        " ON CONFLICT (run_id) DO NOTHING", (run_id, channel_id, nonce))
    row = conn.execute("SELECT id FROM digest WHERE run_id = ?", (run_id,)).fetchone()
    return row[0], cur.rowcount == 1


def save_answer(conn: sqlite3.Connection, *, source: str, ref_id: int, rec_id: int | None,
                discord_user_id: str, plex_user_id: int | None, answer: str, now: float,
                media_type: str | None = None, tmdb_id: int | None = None, season: int | None = None) -> None:
    """One answer per person per pick (M6.9): the latest replaces the earlier one (`save_or_queue`)."""
    conn.execute(
        "INSERT INTO feedback (source, ref_id, rec_id, media_type, tmdb_id, season, discord_user_id,"
        " plex_user_id, answer, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (source, ref_id, IFNULL(rec_id, 0), discord_user_id)"
        " DO UPDATE SET answer = excluded.answer, plex_user_id = excluded.plex_user_id,"
        # the same answer clicked again is no change: its time stays (the owner log's "changed to", explain's "at")
        " updated_at = CASE WHEN feedback.answer = excluded.answer THEN feedback.updated_at"
        " ELSE excluded.updated_at END",
        (source, ref_id, rec_id, media_type, tmdb_id, season, discord_user_id, plex_user_id, answer, now, now))


def record_dm_event(conn: sqlite3.Connection, *, discord_user_id: str, plex_user_id: int | None,
                    prompt_id: int | None, kind: str, at: float) -> None:
    """Append-only history of stop / not_me / resume (M1.9 weekly stops). Call it inside the same
    `write_now` as the opt-out change it records."""
    conn.execute("INSERT INTO dm_event (discord_user_id, plex_user_id, prompt_id, kind, at) VALUES (?, ?, ?, ?, ?)",
                 (discord_user_id, plex_user_id, prompt_id, kind, at))


def kv_get(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def kv_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                 (key, value))
