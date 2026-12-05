"""Storage for resurfacing (schema v9): the weekly evaluation, the pool and the resurfaced picks.

Write helpers take a connection and never commit: call them inside `FeedbackStore.write_now`, after any
network call (network first, then one write).

- `resurface_run`: one row per run that evaluated resurfacing (live, dry run, preview). Its `cycle_next` is
  where the next live run starts in the 7-week library rotation; only live runs (`run.kind = 'run'`,
  trigger `schedule` or `manual`) whose outcome is `chosen` or `none` move it (`cycle_start`).
- `resurface_candidate`: the eligible pool per run and library (the why page's runners-up, the concurrent
  baseline).
- A resurfaced title is a normal `recommendation` row with `kind = 'resurfaced'` (so the digest, answers
  and conversion work unchanged) plus a `resurface_pick` row. `db.recommended_keys()` reads both kinds, so
  "never an engine pick" and "at most once" are the same check.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Iterable

LIVE_TRIGGERS = ("schedule", "manual")
ADVANCING = ("chosen", "none")


def cycle_start(conn: sqlite3.Connection) -> int:
    """Where this run starts in the rotation: the latest live run's `cycle_next` whose outcome moves it
    (chosen or none). Dry runs, previews, shadow, failed and mark_failed runs don't count. Default 0."""
    row = conn.execute(
        "SELECT rr.cycle_next FROM resurface_run rr JOIN run r ON r.id = rr.run_id"
        " WHERE r.kind = 'run' AND r.run_trigger IN (?, ?) AND rr.enabled = 1 AND rr.outcome IN (?, ?)"
        " ORDER BY rr.run_id DESC LIMIT 1", (*LIVE_TRIGGERS, *ADVANCING)).fetchone()
    return int(row[0]) if row else 0


def record_run(conn: sqlite3.Connection, *, run_id: int, enabled: bool, per_week: int, cycle_start: int,
               cycle_next: int, outcome: str, pool: dict[str, Any], inputs: dict[str, Any] | None = None,
               detail: str | None = None) -> None:
    """Insert or replace the run's evaluation. A live run records `marking` (which never moves the rotation)
    before it calls Radarr/Sonarr; `chosen` is written only after the mark succeeds (`set_outcome`), so a run
    that dies mid-mark leaves the library's turn in place."""
    conn.execute(
        "INSERT INTO resurface_run (run_id, enabled, per_week, cycle_start, cycle_next, outcome, pool, inputs, detail)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (run_id) DO UPDATE SET enabled = excluded.enabled,"
        " per_week = excluded.per_week, cycle_start = excluded.cycle_start, cycle_next = excluded.cycle_next,"
        " outcome = excluded.outcome, pool = excluded.pool, inputs = excluded.inputs, detail = excluded.detail",
        (run_id, int(enabled), per_week, cycle_start, cycle_next, outcome, json.dumps(pool, sort_keys=True),
         json.dumps(inputs, sort_keys=True) if inputs is not None else None, detail))


def set_outcome(conn: sqlite3.Connection, run_id: int, outcome: str, *, cycle_next: int | None = None,
                detail: str | None = None) -> None:
    conn.execute("UPDATE resurface_run SET outcome = ?, cycle_next = COALESCE(?, cycle_next),"
                 " detail = COALESCE(?, detail) WHERE run_id = ?", (outcome, cycle_next, detail, run_id))


@dataclass
class CandidateRow:
    lane: str
    media_type: str
    tmdb_id: int
    outcome: str                         # chosen | eligible
    source: str                          # request | pmm | other
    title: str | None = None
    year: int | None = None
    score: float | None = None
    rank: int | None = None
    plex_added_at: float | None = None
    features: dict[str, float] = field(default_factory=dict)
    reason: str | None = None
    main_genre: str | None = None
    genres: list[str] = field(default_factory=list)
    seeds: list[dict[str, Any]] = field(default_factory=list)


def record_candidates(conn: sqlite3.Connection, run_id: int, rows: Iterable[CandidateRow]) -> int:
    n = 0
    for c in rows:
        conn.execute(
            "INSERT OR REPLACE INTO resurface_candidate (run_id, lane, media_type, tmdb_id, title, year, score, rank,"
            " outcome, source, plex_added_at, features, reason, main_genre, genres, seeds)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, c.lane, c.media_type, c.tmdb_id, c.title, c.year, c.score, c.rank, c.outcome, c.source,
             c.plex_added_at, json.dumps(c.features, sort_keys=True), c.reason, c.main_genre, json.dumps(c.genres),
             json.dumps(c.seeds, sort_keys=True)))
        n += 1
    return n


@dataclass
class Pick:
    """A resurfaced title as marked: what `record_pick` writes."""
    run_id: int
    lane: str
    media_type: str
    tmdb_id: int
    title: str
    score: float
    reason: str | None
    features: dict[str, float]
    arr_id: int
    cycle_pos: int
    lane_wanted: str
    source: str
    marked_at: float
    tvdb_id: int | None = None
    year: int | None = None
    requested_by: list[int] = field(default_factory=list)
    plex_rating_key: str | None = None
    plex_added_at: float | None = None
    maintainerr: str | None = None


def record_pick(conn: sqlite3.Connection, p: Pick) -> int:
    """The `recommendation` row (`kind = 'resurfaced'`, status imported at the mark time) and its
    `resurface_pick` row, in the caller's transaction. Returns the recommendation id."""
    rid = conn.execute(
        "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, tvdb_id, title, year, score, sources, reason,"
        " features, added_at, arr_id, imported_at, status, kind)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'imported', 'resurfaced')",
        (p.run_id, p.lane, p.media_type, p.tmdb_id, p.tvdb_id, p.title, p.year, p.score, json.dumps(["resurface"]),
         p.reason, json.dumps(p.features, sort_keys=True), p.marked_at, p.arr_id, p.marked_at)).lastrowid
    conn.execute(
        "INSERT INTO resurface_pick (rec_id, run_id, cycle_pos, lane_wanted, source, requested_by, plex_rating_key,"
        " plex_added_at, maintainerr, marked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (rid, p.run_id, p.cycle_pos, p.lane_wanted, p.source, json.dumps(p.requested_by), p.plex_rating_key,
         p.plex_added_at, p.maintainerr, p.marked_at))
    return int(rid)


def mark_unmarked(conn: sqlite3.Connection, rec_id: int, at: float, why: str) -> bool:
    """The title moved to the past tag (rotation, kids, block) or its Arr entry is gone. True if changed."""
    return conn.execute("UPDATE resurface_pick SET unmarked_at = ?, unmarked_why = ? WHERE rec_id = ?"
                        " AND unmarked_at IS NULL", (at, why, rec_id)).rowcount == 1


def resurfaced_rows(conn: sqlite3.Connection, *, current_only: bool = False) -> list[sqlite3.Row]:
    """Resurfaced recommendations with their pick details, oldest first."""
    return conn.execute(
        "SELECT r.*, p.cycle_pos, p.lane_wanted, p.source AS resurface_source, p.requested_by, p.plex_rating_key,"
        " p.plex_added_at, p.maintainerr, p.marked_at, p.unmarked_at, p.unmarked_why"
        " FROM recommendation r JOIN resurface_pick p ON p.rec_id = r.id WHERE r.kind = 'resurfaced'"
        + (" AND p.unmarked_at IS NULL" if current_only else "") + " ORDER BY p.marked_at, r.id").fetchall()


def eligible_history(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """The concurrent baseline's population: each title's first live run where it was eligible (not chosen),
    with that run's start time. Titles later resurfaced are included; the caller excludes them in their window."""
    return conn.execute(
        "SELECT c.media_type, c.tmdb_id, c.lane, r.started_at AS first_at, c.run_id FROM resurface_candidate c"
        " JOIN run r ON r.id = c.run_id JOIN (SELECT c2.media_type, c2.tmdb_id, MIN(c2.run_id) AS run_id"
        "   FROM resurface_candidate c2 JOIN run r2 ON r2.id = c2.run_id WHERE c2.outcome = 'eligible'"
        "   AND r2.kind = 'run' AND r2.run_trigger IN (?, ?) GROUP BY c2.media_type, c2.tmdb_id) f"
        " ON f.media_type = c.media_type AND f.tmdb_id = c.tmdb_id AND f.run_id = c.run_id"
        " ORDER BY first_at, c.tmdb_id", LIVE_TRIGGERS).fetchall()
