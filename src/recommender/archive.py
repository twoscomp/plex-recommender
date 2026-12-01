"""The response archive (M2.3): exactly the TMDB and LLM bodies a run read, so it can be replayed
without the network even after `http_cache` has moved on.

During a cycle, `Tmdb.cached` and `LlmSource.suggestions` tell a `Recorder` every key they read and
the body the run got (from the cache or the network). A 404 is recorded too, as a "not found" marker,
because some callers (e.g. `Tmdb.recommendations`) turn it into `[]` without caching it.

`record_run` stores them at the end of the run, deduplicated: `response_blob` holds each distinct
body once (zlib-compressed JSON, keyed by the SHA-256 of the JSON), `run_response` maps the run's
keys to them. Best effort, like lineage: a failure is reported, never raised.

`ArchiveTmdb` serves a replay from one run's archive only: a key the run didn't read raises
`ArchiveMiss` (it never fetches), and a 404 marker raises the same 404 the live client saw.
`prune(older_than_days)` drops old runs' mappings (and mappings whose run is gone) and the bodies no
longer referenced. Replays take LLM suggestions from `run_input` (T12), so there's no archive-mode LLM
client; the archived `llm:` answers are kept for inspection.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time
import zlib
from typing import Any

from .clients.base import ApiError
from .clients.tmdb import Tmdb
from .db import DB
from .feedback.store import FeedbackStore

log = logging.getLogger(__name__)

NOT_FOUND = {"__archive__": "not_found", "status": 404}


class ArchiveMiss(LookupError):
    """A replay asked for a response the recorded run never read."""


def _encode(body: Any) -> tuple[str, bytes]:
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest(), zlib.compress(raw, 6)


class Recorder:
    """Collects the responses one run reads. The first body seen for a key is the one kept.

    Each body is compressed the moment it's recorded and kept once per distinct content, so a run
    holds about the archive's size in memory (~10 MB), not every parsed response (several times the
    25 MB of JSON), and a later in-place change to a returned object can't alter the archive."""

    def __init__(self) -> None:
        self.keys: dict[str, str] = {}        # cache key -> content hash
        self.blobs: dict[str, bytes] = {}     # content hash -> zlib(JSON)

    def add(self, key: str, body: Any) -> None:
        if key in self.keys:
            return
        h, blob = _encode(body)
        self.keys[key] = h
        self.blobs.setdefault(h, blob)

    @property
    def bodies(self) -> dict[str, Any]:
        """Decoded view, for tests and debugging (decompresses everything)."""
        return {k: json.loads(zlib.decompress(self.blobs[h])) for k, h in self.keys.items()}


def write(c: sqlite3.Connection, run_id: int, recorder: Recorder, now: float | None = None) -> dict[str, int]:
    """Store a run's responses on an open transaction (replacing any earlier archive of the run)."""
    now = now if now is not None else time.time()
    rows = sorted(recorder.keys.items())
    new = 0
    c.execute("DELETE FROM run_response WHERE run_id = ?", (run_id,))
    for h, blob in recorder.blobs.items():
        new += c.execute("INSERT INTO response_blob (hash, body) VALUES (?, ?) ON CONFLICT (hash) DO NOTHING",
                         (h, blob)).rowcount
    c.executemany("INSERT INTO run_response (run_id, key, hash, archived_at) VALUES (?, ?, ?, ?)",
                  [(run_id, key, h, now) for key, h in rows])
    return {"keys": len(rows), "new_blobs": new}


def save(db: DB, run_id: int, recorder: Recorder, now: float | None = None) -> dict[str, int]:
    """Store the run's responses in one transaction. Returns counts (keys, new blobs)."""
    return FeedbackStore(db).write_now(lambda c: write(c, run_id, recorder, now))


def record_run(db: DB, run_id: int, recorder: Recorder | None) -> str | None:
    """`save`, but a failure is logged and returned (for the report), never raised."""
    if recorder is None:
        return None
    try:
        counts = save(db, run_id, recorder)
    except Exception as e:  # noqa: BLE001 - the run itself succeeded; the archive is best effort
        log.exception("response archive for run %s not recorded", run_id)
        return f"response archive not recorded: {type(e).__name__}: {e}"[:300]
    log.info("response archive for run %s: %s", run_id, counts)
    return None


def load(db: DB, run_id: int) -> dict[str, Any]:
    """The bodies a run read, by cache key."""
    return {r[0]: json.loads(zlib.decompress(r[1]))
            for r in db.conn.execute("SELECT rr.key, rb.body FROM run_response rr JOIN response_blob rb"
                                     " ON rb.hash = rr.hash WHERE rr.run_id = ?", (run_id,))}


class _NoWriteCache:
    """What ArchiveTmdb's cache-write paths (e.g. details' 404 branch) touch: writes go nowhere."""

    def cache_get(self, key: str, max_age_s: float | None) -> None:
        return None

    def cache_put(self, key: str, value: Any) -> None:
        pass


class ArchiveTmdb(Tmdb):
    """A TMDB client that answers only from one run's archive and never touches the network."""

    def __init__(self, bodies: dict[str, Any]):
        super().__init__("archive", _NoWriteCache(), url="http://archive.invalid")
        self.bodies = bodies

    def cached(self, path: str, max_age_s: float | None = None, **params) -> Any:
        key = Tmdb.cache_key(path, **params)
        if key not in self.bodies:
            raise ArchiveMiss(key)
        body = self.bodies[key]
        if body == NOT_FOUND:
            raise ApiError(f"archive: GET {path}: HTTP 404", status=404)
        return body

    def get(self, path: str, **params) -> Any:
        raise ArchiveMiss(f"network request in archive mode: {path}")


def prune(db: DB, older_than_days: float, now: float | None = None) -> dict[str, int]:
    """Drop archived responses of runs started more than `older_than_days` ago, then orphan bodies."""
    cutoff = (now if now is not None else time.time()) - older_than_days * 86400

    def write(c: sqlite3.Connection) -> dict[str, int]:
        gone = c.execute("DELETE FROM run_response WHERE run_id IN (SELECT id FROM run WHERE started_at < ?)"
                         " OR run_id NOT IN (SELECT id FROM run)", (cutoff,)).rowcount   # incl. orphans
        blobs = c.execute("DELETE FROM response_blob WHERE hash NOT IN (SELECT hash FROM run_response)").rowcount
        return {"responses": gone, "blobs": blobs}

    return FeedbackStore(db).write_now(write)
