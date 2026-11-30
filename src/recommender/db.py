"""SQLite state: ID mappings, API cache, runs and snapshots (recommendations come in phase 4)."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# Seconds a connection waits for another writer's lock before raising "database is locked".
# The engine and the console share this file, so waits must outlast the other side's short transactions.
BUSY_TIMEOUT_S = 30

SCHEMA = [
    # v1
    """
    CREATE TABLE id_map (
        key         TEXT PRIMARY KEY,   -- e.g. 'plexguid:plex://movie/abc', 'plexshow:plex://show/x'
        tmdb_id     INTEGER,            -- NULL = looked up, not resolvable
        media_type  TEXT,               -- 'movie' | 'tv'
        source      TEXT NOT NULL,      -- how it was resolved
        resolved_at REAL NOT NULL
    );
    CREATE TABLE http_cache (
        key        TEXT PRIMARY KEY,
        body       TEXT NOT NULL,
        fetched_at REAL NOT NULL
    );
    CREATE TABLE run (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at  REAL NOT NULL,
        finished_at REAL,
        kind        TEXT NOT NULL,      -- collect | run | dry-run | baseline
        status      TEXT NOT NULL,      -- running | ok | failed
        summary     TEXT                -- JSON
    );
    CREATE TABLE snapshot (
        run_id INTEGER PRIMARY KEY REFERENCES run(id),
        body   TEXT NOT NULL            -- JSON of the collected inputs, for replay
    );
    """,
    # v2: picks the engine actually added (live runs only; dry runs never write here)
    """
    CREATE TABLE recommendation (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id       INTEGER NOT NULL REFERENCES run(id),
        lane         TEXT NOT NULL,
        media_type   TEXT NOT NULL,
        tmdb_id      INTEGER NOT NULL,
        tvdb_id      INTEGER,
        title        TEXT NOT NULL,
        year         INTEGER,
        score        REAL NOT NULL,
        sources      TEXT NOT NULL,     -- JSON list
        reason       TEXT,
        features     TEXT NOT NULL,     -- JSON
        added_at     REAL NOT NULL,
        arr_id       INTEGER,
        imported_at  REAL,
        status       TEXT NOT NULL,     -- added | imported | converted | not_converted | failed_download
        UNIQUE (media_type, tmdb_id)
    );
    """,
]


_COMMENTS = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)


def _has_sql(text: str) -> bool:
    return bool(_COMMENTS.sub("", text).strip(" \t\n;"))


def _statements(script: str) -> list[str]:
    """Split a schema script into single statements (executescript would COMMIT our open transaction).

    Comment-only remainders, e.g. a note after the last statement, are dropped.
    """
    out, buf = [], ""
    for piece in script.split(";"):
        buf += piece + ";"
        if sqlite3.complete_statement(buf):
            if _has_sql(buf):
                out.append(buf.strip())
            buf = ""
    if _has_sql(buf):
        raise ValueError(f"incomplete SQL statement in schema: {buf.strip()[:80]}")
    return out


class DB:
    """One connection per thread on a shared SQLite file (WAL, 30 s busy timeout).

    The weekly engine and the console process both open this file, so every write transaction must
    stay short: commit before any network call.
    """

    def __init__(self, path: str | Path):
        self.path = str(path)
        self._memory = self.path == ":memory:"
        self._local = threading.local()
        self._shared: sqlite3.Connection | None = None
        if self._memory:  # separate connections would be separate databases
            self._shared = self._connect(check_same_thread=False)
        self._migrate()

    def _connect(self, check_same_thread: bool = True) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_S, check_same_thread=check_same_thread)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    @property
    def conn(self) -> sqlite3.Connection:
        if self._shared is not None:
            return self._shared
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._local.conn = self._connect()
        return conn

    def _migrate(self) -> None:
        conn = self.conn
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version >= len(SCHEMA):
            return
        if version > 0 and not self._memory:
            self._premigration_copy(version + 1)
        conn.execute("BEGIN IMMEDIATE")  # one migrator at a time, across processes
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]  # someone may have migrated meanwhile
            for i, script in enumerate(SCHEMA[version:], start=version + 1):
                for stmt in _statements(script):
                    conn.execute(stmt)
                conn.execute(f"PRAGMA user_version = {i}")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise

    def _premigration_copy(self, next_version: int) -> None:
        """Copy the DB to <path>.pre-v<next_version> before changing its schema. Never overwrites a copy."""
        target = f"{self.path}.pre-v{next_version}"
        if os.path.exists(target):
            log.info("pre-migration copy %s already exists, keeping it", target)
            return
        tmp = f"{target}.{uuid.uuid4().hex}.tmp"  # unique even across containers that are all PID 1
        try:
            self.conn.execute("VACUUM INTO ?", (tmp,))
            try:
                os.link(tmp, target)  # atomic, and fails instead of replacing if another process got there first
                log.info("pre-migration copy written: %s", target)
            except FileExistsError:
                log.info("pre-migration copy %s written by another process, keeping it", target)
        finally:  # never leave a partial copy behind, e.g. after ENOSPC
            if os.path.exists(tmp):
                os.remove(tmp)

    # --- id_map -------------------------------------------------------------
    def get_id(self, key: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM id_map WHERE key = ?", (key,)).fetchone()

    def put_id(self, key: str, tmdb_id: int | None, media_type: str | None, source: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO id_map VALUES (?, ?, ?, ?, ?)",
            (key, tmdb_id, media_type, source, time.time()),
        )
        self.conn.commit()

    # --- http cache -----------------------------------------------------------
    def cache_get(self, key: str, max_age_s: float | None) -> Any | None:
        row = self.conn.execute("SELECT body, fetched_at FROM http_cache WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        if max_age_s is not None and time.time() - row["fetched_at"] > max_age_s:
            return None
        return json.loads(row["body"])

    def cache_put(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO http_cache VALUES (?, ?, ?)", (key, json.dumps(value), time.time())
        )
        self.conn.commit()

    # --- recommendations ------------------------------------------------------------
    def recommended_keys(self) -> set[tuple[str, int]]:
        return {(r["media_type"], r["tmdb_id"]) for r in self.conn.execute("SELECT media_type, tmdb_id FROM recommendation")}

    # --- runs -----------------------------------------------------------------
    def start_run(self, kind: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO run (started_at, kind, status) VALUES (?, ?, 'running')", (time.time(), kind)
        )
        self.conn.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, status: str, summary: dict | None = None) -> None:
        self.conn.execute(
            "UPDATE run SET finished_at = ?, status = ?, summary = ? WHERE id = ?",
            (time.time(), status, json.dumps(summary or {}), run_id),
        )
        self.conn.commit()

    def save_snapshot(self, run_id: int, body: dict) -> None:
        self.conn.execute("INSERT OR REPLACE INTO snapshot VALUES (?, ?)", (run_id, json.dumps(body)))
        self.conn.commit()

    def load_snapshot(self, run_id: int) -> dict:
        row = self.conn.execute("SELECT body FROM snapshot WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(f"no snapshot for run {run_id}")
        return json.loads(row["body"])
