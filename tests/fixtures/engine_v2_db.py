# Verbatim copy of src/recommender/db.py at accc5a7: the DB layer of the engine image running in prod
# until T17. Used by test_old_engine_schema_v2_code_runs_on_v3. Do not edit.
"""SQLite state: ID mappings, API cache, runs and snapshots (recommendations come in phase 4)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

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


class DB:
    def __init__(self, path: str | Path):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self._migrate()

    def _migrate(self) -> None:
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        for i, script in enumerate(SCHEMA[version:], start=version + 1):
            self.conn.executescript(script)
            self.conn.execute(f"PRAGMA user_version = {i}")
        self.conn.commit()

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
