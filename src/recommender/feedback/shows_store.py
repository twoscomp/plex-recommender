"""Storage for TV/anime episode progress and quiet signals (tv-feedback, schema v8).

Write helpers take a connection and never commit: call them inside `FeedbackStore.write_now`, with
the rest of the pass's writes, so a busy database can't leave half a pass behind.

- `episode_watch`: one row per person, show, season and episode; a rewatch or a rescanned Tautulli
  row is ignored (`add_episodes`).
- `show_progress`: one row per person per show. The starting season and the threshold are fixed when
  the row is created; the counts are always recomputed from `episode_watch` (`upsert_progress`), so
  retries and rescans can't drift.
- `quiet_signal`: owner-only "finished a season" and "abandoned" rows. Never shown in Discord, Plex or
  reason text. One per person, show, kind and season (`quiet_signal_once`).
- A show-level DM prompt is a `watch_event` / `prompt` row with media_type 'tv' and season 0;
  `show_prompt_blocked` says whether a person may still get one for a show (once per show, ever,
  including any prompt or event left from the old per-season rule).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Iterable

FINISHED = "finished_season"
ABANDONED = "abandoned"


@dataclass(frozen=True)
class Episode:
    season: int
    episode: int
    watched_at: float
    tautulli_row_id: int | None = None


def add_episodes(conn: sqlite3.Connection, plex_user_id: int, tmdb_id: int, episodes: Iterable[Episode]) -> int:
    """Insert counted episodes; the earliest play of an episode wins. Returns how many were new."""
    n = 0
    for e in episodes:
        if not e.season or e.season <= 0 or not e.episode or e.episode <= 0:   # specials, unmatched items
            continue
        key = (plex_user_id, tmdb_id, e.season, e.episode)
        if conn.execute("INSERT INTO episode_watch (plex_user_id, tmdb_id, season, episode, watched_at,"
                        " tautulli_row_id) VALUES (?, ?, ?, ?, ?, ?)"
                        " ON CONFLICT (plex_user_id, tmdb_id, season, episode) DO NOTHING",
                        (*key, e.watched_at, e.tautulli_row_id)).rowcount == 1:
            n += 1
        else:
            conn.execute("UPDATE episode_watch SET watched_at = ?, tautulli_row_id = ? WHERE plex_user_id = ?"
                         " AND tmdb_id = ? AND season = ? AND episode = ? AND watched_at > ?",
                         (e.watched_at, e.tautulli_row_id, *key, e.watched_at))
    return n


def watched_episodes(conn: sqlite3.Connection, plex_user_id: int, tmdb_id: int, season: int) -> set[int]:
    return {r[0] for r in conn.execute(
        "SELECT episode FROM episode_watch WHERE plex_user_id = ? AND tmdb_id = ? AND season = ?",
        (plex_user_id, tmdb_id, season))}


def get_progress(conn: sqlite3.Connection, plex_user_id: int, tmdb_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM show_progress WHERE plex_user_id = ? AND tmdb_id = ?",
                        (plex_user_id, tmdb_id)).fetchone()


def upsert_progress(conn: sqlite3.Connection, *, plex_user_id: int, tmdb_id: int, start_season: int, threshold: int,
                    state: str = "watching", plex_key: str | None = None, title: str | None = None,
                    rec_id: int | None = None, kids: bool = False, live_at: float | None = None) -> sqlite3.Row:
    """Create the pair's row if it's new (start_season, threshold and state are only used then), then
    recompute its counts from `episode_watch`. `plex_key` and `rec_id` are refreshed when given; `live_at`
    keeps the earliest live play seen. Returns the row. The pair must have at least one episode."""
    agg = conn.execute(
        "SELECT COUNT(*), MIN(watched_at), MAX(watched_at) FROM episode_watch WHERE plex_user_id = ? AND tmdb_id = ?",
        (plex_user_id, tmdb_id)).fetchone()
    if not agg[0]:
        raise ValueError("upsert_progress: the pair has no counted episodes")
    conn.execute(
        "INSERT INTO show_progress (plex_user_id, tmdb_id, plex_key, title, start_season, threshold, episodes,"
        " start_episodes, first_at, last_at, live_at, state, rec_id, kids)"
        " VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (plex_user_id, tmdb_id) DO UPDATE SET"
        " plex_key = COALESCE(excluded.plex_key, show_progress.plex_key),"
        " title = COALESCE(show_progress.title, excluded.title),"
        " rec_id = COALESCE(excluded.rec_id, show_progress.rec_id),"
        " live_at = MIN(COALESCE(show_progress.live_at, excluded.live_at),"
        "               COALESCE(excluded.live_at, show_progress.live_at))",
        (plex_user_id, tmdb_id, plex_key, title, start_season, threshold, agg[1], agg[2], live_at, state, rec_id,
         int(kids)))
    conn.execute(
        "UPDATE show_progress SET episodes = ?, first_at = ?, last_at = ?,"
        " start_episodes = (SELECT COUNT(*) FROM episode_watch e WHERE e.plex_user_id = show_progress.plex_user_id"
        "   AND e.tmdb_id = show_progress.tmdb_id AND e.season = show_progress.start_season)"
        " WHERE plex_user_id = ? AND tmdb_id = ?",
        (agg[0], agg[1], agg[2], plex_user_id, tmdb_id))
    return get_progress(conn, plex_user_id, tmdb_id)


def set_state(conn: sqlite3.Connection, plex_user_id: int, tmdb_id: int, state: str, *, expect: str,
              reached_at: float | None = None) -> bool:
    """Compare-and-set: move the pair from `expect` to `state`. False if its state had changed meanwhile."""
    return conn.execute("UPDATE show_progress SET state = ?, reached_at = COALESCE(?, reached_at)"
                        " WHERE plex_user_id = ? AND tmdb_id = ? AND state = ?",
                        (state, reached_at, plex_user_id, tmdb_id, expect)).rowcount == 1


def mark_reached(conn: sqlite3.Connection, plex_user_id: int, tmdb_id: int, at: float) -> str | None:
    """The pair reached its threshold at `at` (poller). Accepts `watching` or `abandoned`, whatever the
    abandoned pass did meanwhile, and withdraws an abandoned signal. Returns the state it moved from
    (so the caller applies the comeback rule to the state actually found), or None if it didn't move."""
    row = conn.execute("SELECT state FROM show_progress WHERE plex_user_id = ? AND tmdb_id = ?"
                       " AND state IN ('watching', 'abandoned')", (plex_user_id, tmdb_id)).fetchone()
    if row is None:
        return None
    conn.execute("UPDATE show_progress SET state = 'reached', reached_at = ? WHERE plex_user_id = ? AND tmdb_id = ?",
                 (at, plex_user_id, tmdb_id))
    withdraw_abandoned(conn, plex_user_id, tmdb_id, at)
    return row["state"]


def mark_abandoned(conn: sqlite3.Connection, plex_user_id: int, tmdb_id: int, *, expect_last_at: float,
                   expect_episodes: int, recorded_at: float) -> bool:
    """The abandoned pass's write: only if the pair is still `watching` with the same last episode and
    count it checked (no episode arrived during its network calls). Records the abandoned signal in the
    same transaction. True if recorded."""
    row = conn.execute("SELECT * FROM show_progress WHERE plex_user_id = ? AND tmdb_id = ? AND state = 'watching'"
                       " AND last_at = ? AND episodes = ?",
                       (plex_user_id, tmdb_id, expect_last_at, expect_episodes)).fetchone()
    if row is None:
        return False
    conn.execute("UPDATE show_progress SET state = 'abandoned' WHERE plex_user_id = ? AND tmdb_id = ?",
                 (plex_user_id, tmdb_id))
    record_quiet(conn, plex_user_id=plex_user_id, tmdb_id=tmdb_id, kind=ABANDONED, season=row["start_season"],
                 at=row["last_at"], recorded_at=recorded_at, episodes=row["episodes"], threshold=row["threshold"],
                 rec_id=row["rec_id"], kids=bool(row["kids"]))
    return True


def record_quiet(conn: sqlite3.Connection, *, plex_user_id: int, tmdb_id: int, kind: str, season: int, at: float,
                 recorded_at: float, origin: str = "live", episodes: int | None = None,
                 threshold: int | None = None, rec_id: int | None = None, kids: bool = False,
                 media_type: str = "tv") -> bool:
    """Insert one quiet signal; True if new, False if that person/show/kind/season already has one."""
    cur = conn.execute(
        "INSERT INTO quiet_signal (plex_user_id, media_type, tmdb_id, kind, season, at, recorded_at, episodes,"
        " threshold, rec_id, kids, origin) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (plex_user_id, media_type, tmdb_id, kind, season) DO NOTHING",
        (plex_user_id, media_type, tmdb_id, kind, season, at, recorded_at, episodes, threshold, rec_id, int(kids),
         origin))
    return cur.rowcount == 1


def withdraw_abandoned(conn: sqlite3.Connection, plex_user_id: int, tmdb_id: int, at: float) -> int:
    """Mark the pair's abandoned signal withdrawn (the viewer came back). Returns rows changed."""
    return conn.execute(
        "UPDATE quiet_signal SET withdrawn_at = ? WHERE plex_user_id = ? AND media_type = 'tv' AND tmdb_id = ?"
        " AND kind = ? AND withdrawn_at IS NULL", (at, plex_user_id, tmdb_id, ABANDONED)).rowcount


def switchover_copy(conn: sqlite3.Connection, recorded_at: float) -> int:
    """Copy the old per-season finishes (TV `watch_event` rows, season > 0) into `quiet_signal` as
    finished-a-season signals (TF7.3). Idempotent. Returns rows copied."""
    return conn.execute(
        "INSERT INTO quiet_signal (plex_user_id, media_type, tmdb_id, kind, season, at, recorded_at, rec_id, kids,"
        " origin) SELECT plex_user_id, media_type, tmdb_id, ?, season, finished_at, ?, rec_id, kids, 'switchover'"
        " FROM watch_event WHERE media_type = 'tv' AND season > 0"
        " ON CONFLICT (plex_user_id, media_type, tmdb_id, kind, season) DO NOTHING",
        (FINISHED, recorded_at)).rowcount


def show_prompt_blocked(conn: sqlite3.Connection, plex_user_id: int, tmdb_id: int) -> bool:
    """True if this person already has any prompt or watch event for this TV show, in any season or
    state: the show's one prompt is used (TF2.1, TF7.1, TF7.2)."""
    q = "SELECT 1 FROM {} WHERE plex_user_id = ? AND media_type = 'tv' AND tmdb_id = ? LIMIT 1"
    return any(conn.execute(q.format(t), (plex_user_id, tmdb_id)).fetchone() for t in ("prompt", "watch_event"))


# --- reading quiet signals for scoring (plan §2.7; consumed by console-feedback T35) ------------------------

@dataclass(frozen=True)
class QuietInput:
    plex_user_id: int
    media_type: str
    tmdb_id: int
    kind: str           # finished_season | abandoned
    value: float        # 1.0 finished a season, 0.0 abandoned (T35 applies the weight, TF5.1)


def quiet_inputs(conn: sqlite3.Connection, *, scope: str = "all") -> list[QuietInput]:
    """Quiet signals ready for T35's genre multipliers, with the rules that need only these tables:

    - finishing seasons counts once per person per show (TF4.2), value 1;
    - abandoned has value 0; a withdrawn one (the viewer came back) is left out (TF3.4), and so is one for a
      show the person also finished a season of (they were waiting, not dropping it);
    - a person's signals for a title they answered in a DM are left out: the answer wins (TF5.5);
    - `scope` (open question 1): "all" (default, every Plex account) or "linked" (only accounts with a
      link that isn't held, whose Discord user hasn't opted out of DMs).

    T35 owns the weight, buckets, minimums, caps and the kids rule from the run's labels (TF5.1-TF5.7).
    Nothing in scoring calls this yet."""
    if scope not in ("all", "linked"):
        raise ValueError(f"quiet_inputs: unknown scope {scope!r}")
    rows = conn.execute(
        "SELECT q.plex_user_id, q.media_type, q.tmdb_id, q.kind FROM quiet_signal q"
        " WHERE NOT (q.kind = ? AND q.withdrawn_at IS NOT NULL)"
        " AND NOT (q.kind = ? AND EXISTS (SELECT 1 FROM quiet_signal f WHERE f.plex_user_id = q.plex_user_id"
        "   AND f.media_type = q.media_type AND f.tmdb_id = q.tmdb_id AND f.kind = ?))"
        " AND NOT EXISTS (SELECT 1 FROM feedback f WHERE f.source = 'dm' AND f.plex_user_id = q.plex_user_id"
        "   AND f.media_type = q.media_type AND f.tmdb_id = q.tmdb_id)"
        " GROUP BY q.plex_user_id, q.media_type, q.tmdb_id, q.kind"
        " ORDER BY q.plex_user_id, q.media_type, q.tmdb_id, q.kind", (ABANDONED, ABANDONED, FINISHED)).fetchall()
    allowed: set[int] | None = None
    if scope == "linked":
        from . import identity
        allowed = set()
        for r in conn.execute("SELECT i.plex_user_id, i.flagged FROM identity i WHERE i.discord_user_id IS NOT NULL"
                              " AND NOT EXISTS (SELECT 1 FROM discord_optout o"
                              "   WHERE o.discord_user_id = i.discord_user_id)"):
            if not identity.has_flag(r[1], identity.HELD):
                allowed.add(int(r[0]))
    return [QuietInput(int(r[0]), r[1], int(r[2]), r[3], 1.0 if r[3] == FINISHED else 0.0)
            for r in rows if allowed is None or int(r[0]) in allowed]


def quiet_rows(conn: sqlite3.Connection, *, since: float | None = None, media_type: str | None = None,
               tmdb_id: int | None = None, live_only: bool = False, limit: int = 200) -> list[sqlite3.Row]:
    """Quiet signals for the owner console (TF8.2), newest first, with the show title from `show_progress`
    (the viewer's own row first). `live_only` leaves out the switch-over copies of old season finishes.
    Returns up to `limit` + 1 rows, so the caller can tell the list was cut. Never for Discord, Plex or
    reason text."""
    where, args = [], []
    if since is not None:
        where.append("q.recorded_at >= ?")
        args.append(since)
    if live_only:
        where.append("q.origin = 'live'")
    if media_type is not None:
        where.append("q.media_type = ? AND q.tmdb_id = ?")
        args += [media_type, tmdb_id]
    # outer columns only in the subqueries' WHERE: production's SQLite 3.46.1 rejects them in a correlated
    # subquery's ORDER BY ("no such column"); dev's 3.54.1 accepts them
    sql = ("SELECT q.*, COALESCE((SELECT p.title FROM show_progress p WHERE p.plex_user_id = q.plex_user_id"
           " AND p.tmdb_id = q.tmdb_id), (SELECT p.title FROM show_progress p WHERE p.tmdb_id = q.tmdb_id"
           " AND p.title IS NOT NULL ORDER BY p.plex_user_id LIMIT 1)) AS title FROM quiet_signal q"
           + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY q.recorded_at DESC, q.id DESC LIMIT ?")
    return conn.execute(sql, (*args, limit + 1)).fetchall()
