"""SQL helpers for the explainer (schema v6). Each takes a `conn` and never commits: they run inside
`FeedbackStore.write_now` (one BEGIN IMMEDIATE), so a claim counts and records in the same transaction.

- `claim_attempt`: the daily limit (E7.1). A unit = one generation for one pick. It first sweeps units left
  `started` for more than 10 minutes (a crash or restart mid-call) to `no_answer`, then counts today's units
  (America/Chicago day) and, if under the limit, records a `started` one. Returns its id, or None.
- `finish_attempt`, `save_explanation` (append-only: the current explanation is the latest row for the
  pick; unknown keys and invalid JSON are refused), `current_for`, `add_flag` (also marks that part shown,
  so a flag is never lost to a missed mark), `mark_shown` (per part, first render only), `rates`, `prune`.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from typing import Any

from ..feedback.schedule import TZ

STALE_S = 600
EXPLANATION_COLUMNS = ("run_id", "media_type", "tmdb_id", "facts_hash", "prompt_version", "origin", "created_at",
                       "why_status", "why_template", "why_text", "why_failures", "why_model", "why_label",
                       "about_status", "about_text", "about_model", "about_label", "based_on")


def day_start(now: float) -> float:
    d = dt.datetime.fromtimestamp(now, TZ).date()
    return dt.datetime.combine(d, dt.time(0), TZ).timestamp()


def sweep_stale(conn: sqlite3.Connection, now: float) -> int:
    return conn.execute("UPDATE explanation_attempt SET outcome = 'no_answer', detail = 'stale'"
                        " WHERE outcome = 'started' AND at < ?", (now - STALE_S,)).rowcount


def units_today(conn: sqlite3.Connection, now: float) -> int:
    return conn.execute("SELECT COUNT(*) FROM explanation_attempt WHERE at >= ?", (day_start(now),)).fetchone()[0]


def claim_attempt(conn: sqlite3.Connection, *, run_id: int, media_type: str, tmdb_id: int, origin: str,
                  now: float, limit: int) -> int | None:
    sweep_stale(conn, now)
    if units_today(conn, now) >= limit:
        return None
    return conn.execute("INSERT INTO explanation_attempt (at, run_id, media_type, tmdb_id, origin, outcome)"
                        " VALUES (?, ?, ?, ?, ?, 'started')", (now, run_id, media_type, tmdb_id, origin)).lastrowid


def finish_attempt(conn: sqlite3.Connection, attempt_id: int, outcome: str, calls: int, detail: str | None = None) -> None:
    conn.execute("UPDATE explanation_attempt SET outcome = ?, calls = ?, detail = ? WHERE id = ?",
                 (outcome, calls, detail, attempt_id))


JSON_COLUMNS = ("why_template", "why_failures", "based_on")


def save_explanation(conn: sqlite3.Connection, row: dict[str, Any]) -> int:
    """Append one explanation. JSON fields take Python values, or strings that must be valid JSON."""
    unknown = set(row) - set(EXPLANATION_COLUMNS)
    if unknown:
        raise ValueError(f"unknown explanation fields: {sorted(unknown)}")
    vals = []
    for c in EXPLANATION_COLUMNS:
        v = row.get(c)
        if c in JSON_COLUMNS and v is not None:
            if isinstance(v, str):
                json.loads(v)                 # raises on invalid JSON: never stored unparseable
            else:
                v = json.dumps(v, sort_keys=True)
        vals.append(v)
    return conn.execute(f"INSERT INTO explanation ({', '.join(EXPLANATION_COLUMNS)}) VALUES"
                        f" ({', '.join('?' * len(EXPLANATION_COLUMNS))})", vals).lastrowid


def current_for(conn: sqlite3.Connection, run_id: int, media_type: str, tmdb_id: int) -> dict[str, Any] | None:
    """The latest explanation for a pick (the caller compares its facts_hash and prompt_version)."""
    r = conn.execute("SELECT * FROM explanation WHERE run_id = ? AND media_type = ? AND tmdb_id = ?"
                     " ORDER BY id DESC LIMIT 1", (run_id, media_type, tmdb_id)).fetchone()
    return dict(r) if r else None


SHOWN_COLUMN = {"why": "first_shown_at", "about": "about_shown_at"}


def add_flag(conn: sqlite3.Connection, explanation_id: int, part: str, note: str | None, now: float) -> int:
    """A "wrong" flag; the flagged part was evidently shown, so it's marked shown too (same transaction)."""
    col = SHOWN_COLUMN[part]
    conn.execute(f"UPDATE explanation SET {col} = COALESCE({col}, ?) WHERE id = ?", (now, explanation_id))
    return conn.execute("INSERT INTO explanation_flag (explanation_id, part, note, created_at) VALUES (?, ?, ?, ?)",
                        (explanation_id, part, note, now)).lastrowid


def mark_shown(conn: sqlite3.Connection, explanation_id: int, now: float, parts=("why", "about")) -> bool:
    """Record the first render of each part actually rendered (About isn't, while it's switched off)."""
    n = 0
    for part in parts:
        col = SHOWN_COLUMN[part]
        n += conn.execute(f"UPDATE explanation SET {col} = ? WHERE id = ? AND {col} IS NULL",
                          (now, explanation_id)).rowcount
    return n > 0


def rates(conn: sqlite3.Connection, since: float) -> dict[str, Any]:
    """Counts behind /explanations: units by outcome, why parts shown and flagged, About parts shown and flagged."""
    by = {r[0]: r[1] for r in conn.execute("SELECT outcome, COUNT(*) FROM explanation_attempt WHERE at >= ?"
                                           " GROUP BY outcome", (since,))}
    shown_why = conn.execute("SELECT COUNT(*) FROM explanation WHERE why_status = 'ok' AND first_shown_at >= ?",
                             (since,)).fetchone()[0]
    # About parts shown include "the model has no description" (unknown_film): the page shows and flags those too
    shown_about = conn.execute("SELECT COUNT(*) FROM explanation WHERE about_status IN ('ok', 'unknown_film')"
                               " AND about_shown_at >= ?", (since,)).fetchone()[0]
    # the same population as "shown": a part's flags count only for parts shown since the cutoff, once each
    why_flagged = conn.execute(
        "SELECT COUNT(DISTINCT f.explanation_id) FROM explanation_flag f JOIN explanation e ON e.id = f.explanation_id"
        " WHERE f.part = 'why' AND e.why_status = 'ok' AND e.first_shown_at >= ?", (since,)).fetchone()[0]
    about_flagged = conn.execute(
        "SELECT COUNT(DISTINCT f.explanation_id) FROM explanation_flag f JOIN explanation e ON e.id = f.explanation_id"
        " WHERE f.part = 'about' AND e.about_status IN ('ok', 'unknown_film') AND e.about_shown_at >= ?",
        (since,)).fetchone()[0]
    return {"units": by, "why_shown": shown_why, "why_flagged": why_flagged,
            "about_shown": shown_about, "about_flagged": about_flagged}


def prune(conn: sqlite3.Connection, now: float, attempt_days: int = 400, preview_days: int = 30) -> dict[str, int]:
    """Explanations of runs that no longer exist, and of previews older than `preview_days` (pruned with the
    previews' details), their flags, and attempts older than `attempt_days`."""
    gone = conn.execute(
        "DELETE FROM explanation WHERE run_id NOT IN (SELECT id FROM run) OR run_id IN"
        " (SELECT id FROM run WHERE kind = 'preview' AND started_at < ?)", (now - preview_days * 86400,)).rowcount
    conn.execute("DELETE FROM explanation_flag WHERE explanation_id NOT IN (SELECT id FROM explanation)")
    old = conn.execute("DELETE FROM explanation_attempt WHERE at < ?", (now - attempt_days * 86400,)).rowcount
    return {"explanations": gone, "attempts": old}
