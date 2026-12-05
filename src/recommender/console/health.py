"""`/healthz`: 200 when the console is doing its job, 503 with the reasons when the owner should look.

Kuma's push monitor alerts once per change of state, so every condition here is one that holds
for the length of an outage and clears by itself when it's over (G3: one alert per outage):

- the DB doesn't answer;
- the Discord gateway has been down for more than 15 minutes, or the bot can't log in;
- the Tautulli poller (T6) hasn't completed a pass for 30 minutes, or the kids list hasn't
  reloaded for 13 hours, or the DM sender has failed for 30 minutes;
- the digest isn't posted when due, is stuck on a refusal, its edits have failed for 15+ min, or the
  latest one failed (a kv sticky the digest loop recomputes every pass, T19/T20);
- the identity sync hasn't succeeded for 3 hours, holds links for users missing from Seerr, or
  can't read some users' Seerr settings;
- feedback writes are stuck or were lost (`FeedbackStore.problems`).
- the explainer (only when it's on): its batch pass hasn't completed for 30 minutes, or its worker failed 3
  passes in a row (both failures on our side; a model being down is never a condition, pick-explainer G2).
- discord-ask: a request couldn't be filed as the asker's Seerr user (401, a different requester, a permission
  refusal): held until each affected Seerr user files one again at least 15 min after the last failure, or 24 h
  after the last failure (a kv sticky); the follow-up loop hasn't
  completed for 26 hours. Seerr being down and the model not answering are never conditions (Seerr has its own
  monitor; owner decision 2026-12-03).

Without a bot token Discord is "off", which is healthy. Problem texts carry counts, never IDs.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..db import DB
from ..feedback.store import FeedbackStore, kv_set
from .bot import BotState
from .supervisor import Supervisor

IDENTITY_STALE_S = 3 * 3600
DIGEST_FAILED_KEY = "health_digest_failed"
ASK_SEERR_KEY = "health_ask_seerr"
ASK_SEERR_HOLD_S = 24 * 3600
ASK_SEERR_MIN_HOLD_S = 15 * 60       # a success clears only after this, so the 60 s heartbeat sees the 503
LOOP_MAX_AGE = {"tautulli_poll": 30 * 60,    # loops whose silence is itself a problem
                "kids_refresh": 13 * 3600,   # two 6-hourly refreshes missed: the kids list is going stale
                "show_quiet": 13 * 3600,     # tv-feedback: two 6-hourly abandoned checks missed
                "dm_send": 30 * 60,          # DMs stuck (only when the bot token is set)
                "digest_post": 30 * 60,      # a digest pass failing every time (only with the bot token)
                "digest_edit": 30 * 60,      # the edit pass itself failing (DB-level); Discord errors use the sticky
                "digest_status": 3 * 3600,   # Plex unreachable for hours: statuses and links go stale
                # the explainer's batch never calls the model, so a lasting failure is ours, not a model being down
                "explain_batch": 30 * 60,
                "ask_followup": 26 * 3600,  # discord-ask: reconciling requests whose outcome isn't known
                "ask_log": 30 * 60}         # T22: log lines stuck (a pass with nothing to post is a success)
EXPLAIN_WORK_MAX_FAILURES = 3   # explain_work raises only after units fail on our side; an age can't work (one
                                # pass may drain for hours), so its repeated failures are the signal


def _ask_seerr(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (ASK_SEERR_KEY,)).fetchone()
    try:
        v = json.loads(row[0]) if row else {}
    except ValueError:
        v = {}
    return v if isinstance(v, dict) else {}


def mark_ask_seerr(conn: sqlite3.Connection, reason: str, at: float, seerr_user_id: int) -> None:
    """discord-ask: a request couldn't be filed as the asker (inside a write). Held 24 h from the last failure. The
    Seerr users it happened to are kept in kv (never in the /healthz text) so only their own success clears it."""
    v = _ask_seerr(conn)
    users = sorted({int(u) for u in v.get("users") or [] if isinstance(u, int)} | {int(seerr_user_id)})
    kv_set(conn, ASK_SEERR_KEY, json.dumps({"at": at, "reason": reason[:40], "users": users}))


def clear_ask_seerr(conn: sqlite3.Connection, seerr_user_id: int, now: float) -> bool:
    """A request filed by `seerr_user_id`: clears the condition when every affected user has since filed one and the
    last failure is at least ASK_SEERR_MIN_HOLD_S old (plan §2.9, T12 review). Runs inside a write, so a queued mark
    and this clear apply in order."""
    v = _ask_seerr(conn)
    if not v:
        return False
    users = [u for u in v.get("users") or [] if u != seerr_user_id]
    if users:
        kv_set(conn, ASK_SEERR_KEY, json.dumps({**v, "users": users}))
        return False
    try:
        at = float(v.get("at") or 0)
    except (TypeError, ValueError):
        at = 0.0
    if now - at < ASK_SEERR_MIN_HOLD_S:
        kv_set(conn, ASK_SEERR_KEY, json.dumps({**v, "users": []}))   # cleared by the next pass after the hold
        return False
    conn.execute("DELETE FROM kv WHERE key = ?", (ASK_SEERR_KEY,))
    return True


def mark_digest_failed(conn: sqlite3.Connection, detail: str, at: float) -> None:
    """Called (inside `write_now`) when a digest post fails; `/healthz` stays 503 until cleared."""
    kv_set(conn, DIGEST_FAILED_KEY, json.dumps({"at": at, "detail": detail[:200]}))


def clear_digest_failed(conn: sqlite3.Connection) -> None:
    """Called (inside `write_now`) after a digest post succeeds."""
    conn.execute("DELETE FROM kv WHERE key = ?", (DIGEST_FAILED_KEY,))


@dataclass
class Health:
    db: DB
    supervisor: Supervisor
    store: FeedbackStore | None = None
    discord_enabled: bool = False
    bot: BotState | None = None
    clock: Callable[[], float] = time.time
    started_at: float = field(default_factory=time.time)
    loop_max_age: dict[str, float] = field(default_factory=lambda: dict(LOOP_MAX_AGE))

    def _kv(self, key: str) -> dict[str, Any] | None:
        try:
            row = self.db.conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
            value = json.loads(row[0]) if row else None
        except Exception:  # noqa: BLE001 - the DB check reports DB trouble; a corrupt value isn't an outage
            return None
        return value if isinstance(value, dict) else None

    def _identity_problems(self) -> list[str]:
        last = self._kv("identity_sync_last") or {}
        out = []
        since = last.get("at") or self.started_at
        if self.clock() - since > IDENTITY_STALE_S:
            out.append(f"identity sync: no successful pass for {(self.clock() - since) / 3600:.0f} h")
        if last.get("held"):
            out.append(f"identity sync: {last['held']} links kept for users missing from Seerr (check Seerr)")
        if last.get("unreadable"):
            out.append(f"identity sync: {last['unreadable']} users' Seerr settings couldn't be read")
        return out

    def _loop_problems(self) -> list[str]:
        out = []
        states = self.supervisor.states()
        for name, max_age in self.loop_max_age.items():
            st = states.get(name)
            if st is None:
                continue
            since = st.last_ok_at or self.started_at
            if self.clock() - since > max_age:
                out.append(f"{name}: no successful pass for {(self.clock() - since) / 60:.0f} min")
        st = states.get("explain_work")
        if st is not None and st.failures >= EXPLAIN_WORK_MAX_FAILURES:
            out.append(f"explain_work: {st.failures} failed passes in a row ({st.last_error})")
        return out

    def check(self) -> tuple[bool, dict[str, Any]]:
        problems: list[str] = []
        try:
            schema = self.db.conn.execute("PRAGMA user_version").fetchone()[0]
        except Exception as e:  # noqa: BLE001 - reported, not raised
            schema = None
            problems.append(f"db: {type(e).__name__}")
        if self.bot is not None:
            problems += self.bot.problems()
        ask = self._kv(ASK_SEERR_KEY)
        try:
            age = self.clock() - float((ask or {}).get("at") or 0)
        except (TypeError, ValueError):                 # a corrupt value: report it rather than break /healthz
            age = 0.0
        users_left = (ask or {}).get("users")
        resolved = isinstance(users_left, list) and not users_left and age >= ASK_SEERR_MIN_HOLD_S
        if ask and age < ASK_SEERR_HOLD_S and not resolved:
            problems.append("ask: a request couldn't be filed as the asker's Seerr user (check the Seerr key and "
                            "that user's account; see /ask)")
        if self._kv(DIGEST_FAILED_KEY):                    # details stay in run_followup and the report:
            problems.append("digest: not posted, failed, or edits failing (see the console)")   # no ids here
        problems += self._loop_problems()
        problems += self._identity_problems()
        if self.store is not None:
            problems += self.store.problems()
        if not self.discord_enabled:
            discord = "off"
        elif self.bot is None:
            discord = "on"
        else:
            discord = "connected" if self.bot.connected else "disconnected"
        body = {
            "status": "ok" if not problems else "unhealthy",
            "problems": problems,
            "schema": schema,
            "discord": discord,
            "loops": {n: s.as_dict() for n, s in self.supervisor.states().items()},
            "feedback_queue": ({"pending": self.store.pending(), "refused": self.store.refused,
                                "failed": self.store.failed} if self.store else None),
        }
        return not problems, body
