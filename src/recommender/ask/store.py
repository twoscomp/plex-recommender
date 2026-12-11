"""SQL helpers for discord-ask (schema v7; v10 adds the discuss fields). Each takes a `conn` and never commits: they run inside
`FeedbackStore.write_now` (one BEGIN IMMEDIATE), so a claim counts and records in the same transaction.

- `claim_question`: the per-person limits (A8.1) and the server-wide model-call cap (A8.2). It first sweeps
  questions left `started` for more than `STALE_S` (a crash or restart mid-answer) to `no_answer`, then counts
  and inserts the question's row (`started`, `limited` or `capped`) in the same transaction. A rejected
  question calls nothing.
- `finish_question`: compare-and-set `started` (or `capped`: a capped question still gets its no-model answer,
  A7.4) to a final outcome, so an answer that comes back after the deadline is discarded (A7.5). A capped
  question keeps `error = 'capped'` unless the caller sets another.
- `save_titles`, `link_hint_due`/`mark_link_hint`, `flag_wrong`, `open_confirm` (only titles that are
  requestable rows of that answer), `take_confirm`/`cancel_confirm` (compare-and-set, so a double click files
  once), `start_request`/`finish_request` (one row per confirm and title), `prune` (question text and the discuss
  paragraph after `question_days`).
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Iterable

from ..feedback.schedule import TZ

STALE_S = 600                 # longer than any question's deadline (ask.timeout_s is at most 180)
WINDOW_S = 600                # the short rate-limit window (A8.1: 5 per 10 minutes)
CALLS_PER_MODEL_QUESTION = 2  # parse + suggest: reserved until the question finishes
NOT_COUNTED = ("limited", "off", "not_allowed", "not_member")
FINAL_OUTCOMES = ("answered", "no_answer", "failed")
TITLE_COLUMNS = ("media_type", "tmdb_id", "pos", "title", "year", "source", "note", "status", "seasons",
                 "shown", "requestable")
REQUEST_OUTCOMES = ("filed_pending", "filed_approved", "refused", "skipped", "failed", "unknown")


@dataclass(frozen=True)
class Limits:
    per_10min: int = 5
    per_day: int = 20
    owner_per_day: int = 50
    model_calls_per_day: int = 200


@dataclass(frozen=True)
class Claim:
    ask_id: int
    outcome: str                  # started | limited | capped
    retry_at: float | None = None  # limited by the 10-minute window: when the oldest counted question leaves it
    daily: bool = False            # limited by the daily limit: try again tomorrow


def day_start(now: float) -> float:
    d = dt.datetime.fromtimestamp(now, TZ).date()
    return dt.datetime.combine(d, dt.time(0), TZ).timestamp()


def sweep_stale(conn: sqlite3.Connection, now: float) -> int:
    # the calls may still have been made (and billed): count what was reserved
    return conn.execute("UPDATE ask SET outcome = 'no_answer', error = 'stale',"
                        " model_calls = MAX(model_calls, reserved_calls), reserved_calls = 0"
                        " WHERE outcome = 'started' AND at < ?", (now - STALE_S,)).rowcount


def calls_today(conn: sqlite3.Connection, now: float) -> int:
    """Model calls used today, with unfinished questions counted at what they reserved."""
    return conn.execute("SELECT COALESCE(SUM(CASE outcome WHEN 'started' THEN reserved_calls ELSE model_calls END), 0)"
                        " FROM ask WHERE at >= ?", (day_start(now),)).fetchone()[0]


def _insert(conn: sqlite3.Connection, outcome: str, reserved: int, row: dict[str, Any]) -> int:
    return conn.execute(
        "INSERT INTO ask (at, discord_user_id, discord_name, plex_user_id, via, question, outcome, retry_of,"
        " reserved_calls) VALUES (:at, :discord_user_id, :discord_name, :plex_user_id, :via, :question, :outcome,"
        " :retry_of, :reserved)", {**row, "outcome": outcome, "reserved": reserved}).lastrowid


def record_refusal(conn: sqlite3.Connection, *, outcome: str, discord_user_id: str, via: str, now: float,
                   discord_name: str | None = None, plex_user_id: int | None = None) -> int:
    """A question refused before the claim (`off`, `not_allowed`, `not_member`): a row for the counts, no text."""
    if outcome not in NOT_COUNTED or outcome == "limited":
        raise ValueError(f"not a refusal outcome: {outcome}")
    return _insert(conn, outcome, 0, {"at": now, "discord_user_id": discord_user_id, "discord_name": discord_name,
                                      "plex_user_id": plex_user_id, "via": via, "question": None, "retry_of": None})


def claim_question(conn: sqlite3.Connection, *, discord_user_id: str, via: str, question: str, now: float,
                   limits: Limits, needs_model: bool, is_owner: bool = False, discord_name: str | None = None,
                   plex_user_id: int | None = None, retry_of: int | None = None) -> Claim:
    sweep_stale(conn, now)
    row = {"at": now, "discord_user_id": discord_user_id, "discord_name": discord_name, "plex_user_id": plex_user_id,
           "via": via, "question": question, "retry_of": retry_of}
    marks = ",".join("?" * len(NOT_COUNTED))
    # the daily limit first: someone over both is told "tomorrow", not a time that would refuse them again
    today = conn.execute(f"SELECT COUNT(*) FROM ask WHERE discord_user_id = ? AND at >= ? AND outcome NOT IN ({marks})",
                         (discord_user_id, day_start(now), *NOT_COUNTED)).fetchone()[0]
    if today >= (limits.owner_per_day if is_owner else limits.per_day):
        return Claim(_insert(conn, "limited", 0, row), "limited", daily=True)
    recent = [r[0] for r in conn.execute(
        f"SELECT at FROM ask WHERE discord_user_id = ? AND at > ? AND outcome NOT IN ({marks}) ORDER BY at",
        (discord_user_id, now - WINDOW_S, *NOT_COUNTED))]
    if len(recent) >= limits.per_10min:
        # the time when one fewer than the limit is left in the window (right even if the limit was lowered)
        return Claim(_insert(conn, "limited", 0, row), "limited",
                     retry_at=recent[len(recent) - limits.per_10min] + WINDOW_S)
    if needs_model:
        if calls_today(conn, now) + CALLS_PER_MODEL_QUESTION > limits.model_calls_per_day:
            return Claim(_insert(conn, "capped", 0, row), "capped")
        return Claim(_insert(conn, "started", CALLS_PER_MODEL_QUESTION, row), "started")
    return Claim(_insert(conn, "started", 0, row), "started")


_FINISH_FIELDS = ("kind", "model_calls", "model_ms", "answer_ms", "model_label", "target_type", "target_tmdb",
                  "resolved", "dropped", "dropped_names", "channel_id", "message_id", "expires_at", "error",
                  "answer_text", "rounds", "lookups", "used_viewing", "wrapped",   # these five: v10, discuss
                  "web_searches")                                                  # v11, web-search


def finish_question(conn: sqlite3.Connection, ask_id: int, outcome: str, **fields: Any) -> bool:
    """`started` → `outcome`, with the answer's numbers. False (and nothing written) if the question was
    already finished: a late answer is discarded. Unless the question was answered, the model calls counted
    are at least what was reserved: a timed-out worker can't be cancelled and its calls are still billed."""
    if outcome not in FINAL_OUTCOMES:
        raise ValueError(f"not a final outcome: {outcome}")
    unknown = set(fields) - set(_FINISH_FIELDS)
    if unknown:
        raise ValueError(f"unknown fields: {sorted(unknown)}")
    if "dropped_names" in fields and not isinstance(fields["dropped_names"], (str, type(None))):
        fields["dropped_names"] = json.dumps(fields["dropped_names"])
    calls = fields.pop("model_calls", None)
    sets = "".join(f", {k} = :{k}" for k in fields)
    if outcome == "answered":
        sets += ", model_calls = :calls" if calls is not None else ""
    else:
        sets += ", model_calls = MAX(COALESCE(:calls, 0), reserved_calls)"
    if "error" not in fields:
        sets += ", error = CASE outcome WHEN 'capped' THEN 'capped' ELSE error END"
    return conn.execute(f"UPDATE ask SET outcome = :outcome{sets}, reserved_calls = 0"
                        " WHERE id = :id AND outcome IN ('started', 'capped')",
                        {**fields, "outcome": outcome, "id": ask_id, "calls": calls}).rowcount > 0


def set_message(conn: sqlite3.Connection, ask_id: int, channel_id: str, message_id: str) -> None:
    conn.execute("UPDATE ask SET channel_id = ?, message_id = ? WHERE id = ?", (channel_id, message_id, ask_id))


def save_titles(conn: sqlite3.Connection, ask_id: int, rows: Iterable[dict[str, Any]]) -> int:
    n = 0
    for r in rows:
        unknown = set(r) - set(TITLE_COLUMNS)
        if unknown:
            raise ValueError(f"unknown title fields: {sorted(unknown)}")
        v = {k: r.get(k) for k in TITLE_COLUMNS}
        if v["seasons"] is not None and not isinstance(v["seasons"], str):
            v["seasons"] = json.dumps(list(v["seasons"]))
        v["shown"], v["requestable"] = int(bool(v["shown"])), int(bool(v["requestable"]))
        conn.execute(f"INSERT INTO ask_title (ask_id, {', '.join(TITLE_COLUMNS)}) VALUES (:ask_id, "
                     + ", ".join(f":{k}" for k in TITLE_COLUMNS) + ")", {**v, "ask_id": ask_id})
        n += 1
    return n


WEB_STATUSES = {"ok", "empty", "error", "cached", "limit", "invalid", "refused"}


def save_web(conn: sqlite3.Connection, ask_id: int, at: float, records: Iterable[dict[str, Any]]) -> int:
    """web-search W7: one `ask_web` row per web_search call, in order."""
    n = 0
    for pos, r in enumerate(records):
        status = r.get("status") if r.get("status") in WEB_STATUSES else "error"
        urls = [u for u in (r.get("urls") or []) if isinstance(u, str)]
        conn.execute("INSERT INTO ask_web (ask_id, pos, at, query, urls, status, ms, cached) VALUES (?,?,?,?,?,?,?,?)",
                     (ask_id, pos, at, r.get("query"), json.dumps(urls) if urls else None, status,
                      int(r.get("ms") or 0), int(bool(r.get("cached")))))
        n += 1
    return n


def web_of(conn: sqlite3.Connection, ask_id: int) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM ask_web WHERE ask_id = ? ORDER BY pos", (ask_id,))]


def titles(conn: sqlite3.Connection, ask_id: int) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM ask_title WHERE ask_id = ? ORDER BY pos", (ask_id,))]


def get_question(conn: sqlite3.Connection, ask_id: int) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM ask WHERE id = ?", (ask_id,)).fetchone()
    return dict(r) if r else None


def link_hint_due(conn: sqlite3.Connection, discord_user_id: str, now: float) -> bool:
    """True when this person hasn't been shown the link line yet today (America/Chicago)."""
    return conn.execute("SELECT 1 FROM ask WHERE discord_user_id = ? AND at >= ? AND link_hint = 1 LIMIT 1",
                        (discord_user_id, day_start(now))).fetchone() is None


def mark_link_hint(conn: sqlite3.Connection, ask_id: int) -> None:
    conn.execute("UPDATE ask SET link_hint = 1 WHERE id = ?", (ask_id,))


def flag_wrong(conn: sqlite3.Connection, ask_id: int, now: float) -> bool:
    """Once per answer."""
    return conn.execute("UPDATE ask SET wrong_at = ? WHERE id = ? AND wrong_at IS NULL", (now, ask_id)).rowcount > 0


def open_confirm(conn: sqlite3.Connection, ask_id: int, chosen: Iterable[tuple[str, int]], now: float) -> int | None:
    """A selection waiting for Confirm. None (nothing written) unless every chosen title is a requestable row of
    this answer: a forged or stale select value is refused (A3.8)."""
    picked = list(dict.fromkeys((str(m), int(t)) for m, t in chosen))
    if not picked:
        return None
    ok = {(r[0], r[1]) for r in conn.execute(
        "SELECT media_type, tmdb_id FROM ask_title WHERE ask_id = ? AND requestable = 1", (ask_id,))}
    if any(p not in ok for p in picked):
        return None
    return conn.execute("INSERT INTO ask_confirm (ask_id, at, titles, state) VALUES (?, ?, ?, 'open')",
                        (ask_id, now, json.dumps([list(p) for p in picked]))).lastrowid


def get_confirm(conn: sqlite3.Connection, confirm_id: int) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM ask_confirm WHERE id = ?", (confirm_id,)).fetchone()
    if r is None:
        return None
    out = dict(r)
    out["titles"] = [(m, int(t)) for m, t in json.loads(out["titles"])]
    return out


def take_confirm(conn: sqlite3.Connection, confirm_id: int, ask_id: int) -> bool:
    """`open` → `confirmed`, once; the confirm must belong to that answer."""
    return conn.execute("UPDATE ask_confirm SET state = 'confirmed' WHERE id = ? AND ask_id = ? AND state = 'open'",
                        (confirm_id, ask_id)).rowcount > 0


def cancel_confirm(conn: sqlite3.Connection, confirm_id: int, ask_id: int) -> bool:
    return conn.execute("UPDATE ask_confirm SET state = 'cancelled' WHERE id = ? AND ask_id = ? AND state = 'open'",
                        (confirm_id, ask_id)).rowcount > 0


def start_request(conn: sqlite3.Connection, *, ask_id: int, confirm_id: int, now: float, discord_user_id: str,
                  plex_user_id: int, seerr_user_id: int, media_type: str, tmdb_id: int, title: str,
                  year: int | None, seasons: list[int] | None, source: str) -> int | None:
    """The `filing` row, written before anything is sent. None if this confirm already has a row for the title."""
    cur = conn.execute(
        "INSERT INTO ask_request (ask_id, confirm_id, at, discord_user_id, plex_user_id, seerr_user_id, media_type,"
        " tmdb_id, title, year, seasons, source, outcome) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'filing')"
        " ON CONFLICT (confirm_id, media_type, tmdb_id) DO NOTHING",
        (ask_id, confirm_id, now, discord_user_id, plex_user_id, seerr_user_id, media_type, tmdb_id, title, year,
         json.dumps(seasons) if seasons is not None else None, source))
    return cur.lastrowid if cur.rowcount else None


def finish_request(conn: sqlite3.Connection, request_id: int, outcome: str, reason: str | None = None,
                   seerr_request_id: int | None = None) -> None:
    """Idempotent by id: safe through `save_or_queue`. Only a `filing` or `unknown` row changes, so a replayed write
    can't overwrite an outcome already reconciled (T1 review)."""
    if outcome not in REQUEST_OUTCOMES:
        raise ValueError(f"not a request outcome: {outcome}")
    conn.execute("UPDATE ask_request SET outcome = ?, reason = ?, seerr_request_id = ? WHERE id = ?"
                 " AND outcome IN ('filing', 'unknown')", (outcome, reason, seerr_request_id, request_id))


def prune(conn: sqlite3.Connection, now: float, question_days: int = 30) -> dict[str, int]:
    """Question text, the discuss paragraph, dropped names and web queries/URLs after `question_days`; answers' title sets and
    confirms after 30 days. Question rows (counts) and request rows are kept."""
    cut = now - question_days * 86400
    text = conn.execute("UPDATE ask SET question = NULL, dropped_names = NULL, answer_text = NULL WHERE at < ?"
                        " AND (question IS NOT NULL OR dropped_names IS NOT NULL OR answer_text IS NOT NULL)",
                        (cut,)).rowcount
    conn.execute("UPDATE ask_web SET query = NULL, urls = NULL WHERE at < ? AND (query IS NOT NULL OR urls IS NOT NULL)",
                 (cut,))                       # web-search W7: queries and URLs kept as long as question text
    old = now - 30 * 86400
    gone = "SELECT id FROM ask WHERE at < ?"
    t = conn.execute(f"DELETE FROM ask_title WHERE ask_id IN ({gone})", (old,)).rowcount
    c = conn.execute(f"DELETE FROM ask_confirm WHERE ask_id IN ({gone})", (old,)).rowcount
    conn.execute(f"DELETE FROM kv WHERE key LIKE 'ask_shared:%' AND CAST(substr(key, 12) AS INT) IN ({gone})", (old,))
    return {"questions": text, "titles": t, "confirms": c}
