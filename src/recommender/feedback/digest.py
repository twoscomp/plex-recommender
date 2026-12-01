"""The weekly digest: exactly one post per qualifying run (M6.1, M6.3, G1, G3; plan §2.6). T19: posting.

Qualifying run: `kind='run'`, `status='ok'`, `run_trigger IN ('schedule','manual')` (never
`!= 'topoff'`: a run whose lineage failed twice has NULL), at least one pick added, finished after
the digest launch (kv `digest_launch_at`, set on the first enabled pass: no retroactive digests).
The `digest_post` loop runs every 60 s, so a post lands within the hour.

Exactly one post (M6.3). Each digest row moves through "epochs" of sends that share its nonce:
- The row is claimed first, in one transaction (`run_id` is UNIQUE), with each pick's display reason
  fixed then (`digest_pick.reason`); `claimed_at` and `attempted_at` (the start of this epoch: the
  earliest send that may have created a message) are set to now, and the channel id is stored.
- The post carries the nonce `dg<run_id>`; discord.py sends `enforce_nonce`, so a send with the same
  nonce within Discord's window (measured from when *that message* was created) returns it instead of
  making a second one. So the same nonce is re-sent only within NONCE_WINDOW_S of `attempted_at`,
  which a retry never moves (a moving window was the T19 review's blocker).
- Past the window, the stored channel's history since `attempted_at` (all of it: the channel may be
  busy) is searched for the bot's message carrying this digest's id (its selects are
  `dg:<digest>:<rec>`), and that message is adopted. Only if there's none does a new epoch start
  (`attempted_at` = now) with a fresh send. If the history can't be read, nothing is sent: it's read
  again later (`retry_after`), never a blind send.
- Outcomes of a send: unknown (timeout, connection, 5xx, a closed session) → checked next pass; a
  refusal that a fix can cure (401/403, an unknown or forbidden channel, discord.py's 429 = a
  Cloudflare ban) → retried hourly; a malformed post (other 4xx) → `failed`; NotFound on a send
  that repeats an earlier attempt (not Unknown Channel) → the message was deleted: `deleted`, never
  reposted. A digest still `posting` 24 h after its claim → `failed`.
- Accepted residual: an unknown outcome, then a deletion of that message before the window passes,
  then a retry past it finds nothing and posts once more (a deleted digest coming back once).
Visibility (G3): every outcome is upserted into `run_followup` (kind 'digest'); a failure or deletion
is appended to the run report. The `/healthz` sticky is recomputed after each pass: it's set while the
latest digest outcome is `failed`, or a digest has been `posting` for more than an hour after its run
finished (M6.1) or has a refusal pending, and cleared otherwise. The bot sends nothing else there.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import aiohttp
import discord

from ..config import Config
from ..console.bot import BotHolder
from ..console.health import DIGEST_FAILED_KEY, clear_digest_failed, mark_digest_failed
from ..db import DB
from ..reasons import display_reason, pick_reason
from .digest_render import DigestContent, DigestPick, build_digest, escaped_len
from .schedule import TZ
from .store import FeedbackStore, kv_get, kv_set

log = logging.getLogger(__name__)

LAUNCH_KEY = "digest_launch_at"
NONCE_WINDOW_S = 120          # well inside Discord's "past few minutes" for enforce_nonce
HISTORY_MARGIN_S = 120        # history is read from a little before the epoch's first send
REFUSAL_RETRY_S = 3600        # a fixable refusal (permission, channel, ban) is retried hourly
OVERDUE_S = 3600              # M6.1: posted within the hour of the run finishing
GIVE_UP_S = 24 * 3600         # a digest still `posting` a day after its claim is `failed`
UNKNOWN_CHANNEL = 10003
STATUS_FROM_REC = {"failed_download": "not_coming"}


@dataclass
class PostReport:
    qualifying: int = 0
    posted: int = 0
    adopted: int = 0
    retried: int = 0
    failed: int = 0
    deleted: int = 0
    waiting: int = 0

    def __str__(self) -> str:
        return (f"{self.qualifying} qualifying, {self.posted} posted, {self.adopted} adopted, {self.retried} "
                f"retried, {self.failed} failed, {self.deleted} deleted, {self.waiting} waiting")


def _classify(e: BaseException, *, repeat: bool) -> str:
    """'deleted' | 'refused' (fixable: retry hourly) | 'malformed' (terminal) | 'unknown' (may have posted).
    `repeat`: this send repeats an earlier attempt with the same nonce."""
    if isinstance(e, discord.NotFound):
        if repeat and getattr(e, "code", None) != UNKNOWN_CHANNEL:
            return "deleted"                      # "the same nonce as a message explicitly deleted"
        return "refused"                          # a first send can't hit a deleted message: the channel
    if isinstance(e, discord.Forbidden) or (isinstance(e, discord.HTTPException) and e.status in (401, 403, 429)):
        return "refused"                          # nothing was created; a fix (or the ban ending) cures it
    if isinstance(e, discord.HTTPException) and 400 <= e.status < 500:
        return "malformed"
    if isinstance(e, ValueError):                 # the renderer refused (over the text limit)
        return "malformed"
    return "unknown"                              # timeouts, connection errors, 5xx, a closed session, ...


def _custom_ids(components) -> list[str]:
    """Every custom_id in a received message's components, at any depth."""
    out = []
    for c in components or []:
        cid = getattr(c, "custom_id", None)
        if cid:
            out.append(cid)
        out += _custom_ids(getattr(c, "children", None) or getattr(c, "components", None))
    return out


class DigestService:
    def __init__(self, *, db: DB, store: FeedbackStore, cfg: Config, holder: BotHolder,
                 clock: Callable[[], float] = time.time):
        self.db, self.store, self.cfg, self.holder, self.clock = db, store, cfg, holder, clock

    # --- reads (worker threads) -------------------------------------------------------------------
    def _launch(self, now: float) -> float:
        raw = kv_get(self.db.conn, LAUNCH_KEY)
        if raw is not None:
            return float(raw)
        self.store.write_now(lambda c: kv_get(c, LAUNCH_KEY) or kv_set(c, LAUNCH_KEY, str(now)))
        return float(kv_get(self.db.conn, LAUNCH_KEY))

    def qualifying_runs(self, launch: float) -> list[sqlite3.Row]:
        """Runs that should have a digest and don't have a finished one yet (none, or `posting`)."""
        return self.db.conn.execute(
            "SELECT r.*, d.id AS digest_id, d.state AS digest_state, d.attempted_at, d.claimed_at, d.retry_after,"
            " d.nonce, d.channel_id AS digest_channel, d.error AS digest_error"
            " FROM run r LEFT JOIN digest d ON d.run_id = r.id"
            " WHERE r.kind = 'run' AND r.status = 'ok' AND r.run_trigger IN ('schedule', 'manual')"
            " AND r.finished_at >= ? AND EXISTS (SELECT 1 FROM recommendation WHERE run_id = r.id)"
            " AND (d.id IS NULL OR d.state = 'posting') ORDER BY r.id", (launch,)).fetchall()

    def content(self, digest_id: int) -> DigestContent:
        """The digest as it should look now (posting and, from T20, every edit)."""
        d = self.db.conn.execute("SELECT d.*, r.started_at, r.run_trigger FROM digest d JOIN run r ON r.id = d.run_id"
                                 " WHERE d.id = ?", (digest_id,)).fetchone()
        picks = []
        for p in self.db.conn.execute(
                "SELECT dp.*, rec.lane, rec.title, rec.year, rec.score, rec.status AS rec_status"
                " FROM digest_pick dp JOIN recommendation rec ON rec.id = dp.rec_id WHERE dp.digest_id = ?"
                " ORDER BY dp.position", (digest_id,)):
            counts = {r[0]: r[1] for r in self.db.conn.execute(
                "SELECT answer, COUNT(*) FROM feedback WHERE source = 'digest' AND ref_id = ? AND rec_id = ?"
                " GROUP BY answer", (digest_id, p["rec_id"]))}
            status = {"coming": "on_its_way", "playable": "playable", "not_coming": "not_coming"}.get(p["status"], "on_its_way")
            picks.append(DigestPick(rec_id=p["rec_id"], lane=p["lane"], title=p["title"] or "?", year=p["year"],
                                    score=p["score"], reason=p["reason"] or "", status=status, counts=counts))
        return DigestContent(digest_id=digest_id,
                             run_date=dt.datetime.fromtimestamp(d["started_at"], TZ).date(),
                             scheduled=d["run_trigger"] == "schedule", picks=picks,
                             closes_on=dt.datetime.fromtimestamp(d["closes_at"], TZ).date(),
                             closed=d["state"] == "closed")

    def _reason(self, rec: sqlite3.Row) -> str:
        """The display reason, fixed at the claim; a pick whose lineage can't be read uses its stored reason."""
        try:
            return pick_reason(self.db, rec["id"], measure=escaped_len)
        except Exception:  # noqa: BLE001 - one bad row must not block this digest or later ones
            log.warning("digest: reason for rec %s from its stored text (lineage unreadable)", rec["id"], exc_info=True)
            return display_reason(None, rec["reason"], measure=escaped_len)

    # --- writes (worker threads) ------------------------------------------------------------------
    def _claim(self, run: sqlite3.Row, now: float) -> int | None:
        """Insert the digest and its picks in one transaction; None if another poster got there first."""
        recs = self.db.conn.execute("SELECT id, status, reason FROM recommendation WHERE run_id = ?"
                                    " ORDER BY score DESC, id", (run["id"],)).fetchall()
        reasons = {r["id"]: self._reason(r) for r in recs}
        closes = now + self.cfg.discord.digest_close_days * 86400

        def write(c: sqlite3.Connection) -> int | None:
            cur = c.execute("INSERT INTO digest (run_id, channel_id, nonce, state, closes_at, attempted_at, claimed_at)"
                            " VALUES (?, ?, ?, 'posting', ?, ?, ?) ON CONFLICT (run_id) DO NOTHING",
                            (run["id"], self.cfg.discord.digest_channel_id, f"dg{run['id']}", closes, now, now))
            if cur.rowcount == 0:
                return None
            did = cur.lastrowid
            for pos, r in enumerate(recs):
                c.execute("INSERT INTO digest_pick (digest_id, rec_id, position, status, reason) VALUES (?, ?, ?, ?, ?)",
                          (did, r["id"], pos, STATUS_FROM_REC.get(r["status"], "coming"), reasons[r["id"]]))
            return did
        return self.store.write_now(write)

    def _update(self, digest_id: int, **cols) -> None:
        """Change columns of a digest that's still `posting` (never resurrects a finished one)."""
        sets = ", ".join(f"{k} = ?" for k in cols)
        self.store.write_now(lambda c: c.execute(f"UPDATE digest SET {sets} WHERE id = ? AND state = 'posting'",
                                                 (*cols.values(), digest_id)))

    def _finish(self, digest_id: int, run_id: int, state: str, now: float, *, message_id: str | None = None,
                error: str | None = None) -> None:
        def write(c: sqlite3.Connection) -> bool:
            if state == "posted":
                cur = c.execute("UPDATE digest SET state = 'posted', message_id = ?, posted_at = ?, error = NULL,"
                                " retry_after = NULL WHERE id = ? AND state = 'posting'", (message_id, now, digest_id))
            else:
                cur = c.execute("UPDATE digest SET state = ?, error = ? WHERE id = ? AND state = 'posting'",
                                (state, error, digest_id))
            if cur.rowcount == 0:
                return False                      # already finished elsewhere: leave it
            c.execute("INSERT INTO run_followup (run_id, kind, status, detail, at) VALUES (?, 'digest', ?, ?, ?)"
                      " ON CONFLICT (run_id, kind) DO UPDATE SET status = excluded.status, detail = excluded.detail,"
                      " at = excluded.at", (run_id, state, error or (f"message {message_id}" if message_id else None), now))
            return True
        if self.store.write_now(write) and state in ("failed", "deleted"):
            self._append_report(run_id, f"Digest {state}: {error}")

    def _append_report(self, run_id: int, line: str) -> None:
        """Best effort: add a line to the run's markdown report (inside data_dir/reports only)."""
        try:
            row = self.db.conn.execute("SELECT summary FROM run WHERE id = ?", (run_id,)).fetchone()
            path = (json.loads(row["summary"]) if row and row["summary"] else {}).get("report")
            if not path:
                return
            p, reports = Path(path).resolve(), (Path(self.cfg.data_dir) / "reports").resolve()
            if reports not in p.parents or not p.is_file():
                log.warning("digest: run %s report %s isn't a file under %s; not appended", run_id, path, reports)
                return
            with p.open("a", encoding="utf-8") as f:
                f.write(f"\n- {line}\n")
        except Exception:  # noqa: BLE001 - the followup row and /healthz already carry it
            log.warning("couldn't append to the report of run %s", run_id, exc_info=True)

    def _clear_sticky(self) -> None:
        if kv_get(self.db.conn, DIGEST_FAILED_KEY) is not None:
            self.store.write_now(clear_digest_failed)

    def health_detail(self, now: float) -> str | None:
        """Why the digest needs attention now, or None (read-only; see the module doc)."""
        c = self.db.conn
        pending = c.execute(
            "SELECT d.run_id, d.error FROM digest d JOIN run r ON r.id = d.run_id"
            " WHERE d.state = 'posting' AND (r.finished_at < ? OR d.retry_after IS NOT NULL) ORDER BY d.run_id",
            (now - OVERDUE_S,)).fetchone()
        if pending:
            return f"run {pending[0]}: not posted yet ({pending[1] or 'still trying'})"
        unclaimed = c.execute(
            "SELECT r.id FROM run r LEFT JOIN digest d ON d.run_id = r.id WHERE d.id IS NULL AND r.kind = 'run'"
            " AND r.status = 'ok' AND r.run_trigger IN ('schedule', 'manual') AND r.finished_at < ?"
            " AND r.finished_at >= COALESCE((SELECT CAST(value AS REAL) FROM kv WHERE key = ?), 1e18)"
            " AND EXISTS (SELECT 1 FROM recommendation WHERE run_id = r.id) LIMIT 1",
            (now - OVERDUE_S, LAUNCH_KEY)).fetchone()
        if unclaimed:
            return f"run {unclaimed[0]}: not posted within the hour"
        # `deleted` isn't an outcome here: a posted-then-deleted digest neither raises nor clears the alert
        latest = c.execute("SELECT state, run_id, error FROM digest WHERE state IN ('posted', 'failed', 'closed')"
                           " ORDER BY run_id DESC LIMIT 1").fetchone()
        if latest and latest[0] == "failed":
            return f"run {latest[1]}: {latest[2]}"
        return None

    def refresh_health(self, now: float) -> None:
        """Recompute the /healthz digest sticky; a write only when it changes (not every minute)."""
        detail = self.health_detail(now)
        raw = kv_get(self.db.conn, DIGEST_FAILED_KEY)
        try:
            current = json.loads(raw).get("detail") if raw else None
        except (ValueError, AttributeError):
            current = raw                         # unreadable: rewrite it
        if detail is None and raw is not None:
            self.store.write_now(clear_digest_failed)
        elif detail is not None and current != detail[:200]:
            self.store.write_now(lambda c: mark_digest_failed(c, detail, now))

    # --- the pass ---------------------------------------------------------------------------------
    async def post_pass(self) -> PostReport:
        rep = PostReport()
        dc = self.cfg.discord
        if not (dc.digest_enabled and dc.digest_channel_id):
            # switched off (e.g. to stop a bad test post): nothing is expected, so no alert stays up
            await asyncio.to_thread(self._clear_sticky)
            return rep
        now = self.clock()
        if self.holder.ready_client() is not None:
            launch = await asyncio.to_thread(self._launch, now)
            runs = await asyncio.to_thread(self.qualifying_runs, launch)
            rep.qualifying = len(runs)
            for run in runs:
                await self._post_one(run, rep)
            if runs:
                log.info("digest: %s", rep)
        await asyncio.to_thread(self.refresh_health, self.clock())   # also while the bot is down: overdue counts
        return rep

    async def _channel(self, channel_id: str):
        client = self.holder.ready_client()       # taken again before each use: it may have been replaced
        if client is None:
            raise ConnectionError("the Discord client isn't ready")
        cid = int(channel_id)
        return client, (client.get_channel(cid) or await client.fetch_channel(cid))

    async def _post_one(self, run: sqlite3.Row, rep: PostReport) -> None:
        now = self.clock()
        digest_id = run["digest_id"]
        channel_id = run["digest_channel"] or self.cfg.discord.digest_channel_id
        if digest_id is None:
            digest_id = await asyncio.to_thread(self._claim, run, now)
            if digest_id is None:
                return                                   # another poster claimed it
            channel_id = self.cfg.discord.digest_channel_id
            await self._send(digest_id, run, channel_id, rep, repeat=False)
            return
        if run["retry_after"] and now < run["retry_after"]:
            rep.waiting += 1
            return
        if now - (run["claimed_at"] or now) > GIVE_UP_S:
            # a last look first: after a long outage the post may well be there, with live selects
            found = await self._find_posted(digest_id, run, channel_id, rep, give_up=True)
            if found:
                await asyncio.to_thread(self._finish, digest_id, run["id"], "posted", now, message_id=str(found.id))
                rep.adopted += 1
                return
            await asyncio.to_thread(self._finish, digest_id, run["id"], "failed", now,
                                    error=f"not posted after 24 h ({run['digest_error'] or 'outcome unknown'})")
            rep.failed += 1
            return
        if now - run["attempted_at"] < NONCE_WINDOW_S:
            rep.retried += 1                             # same epoch, inside the window: the nonce dedups
            await self._send(digest_id, run, channel_id, rep, repeat=True)
            return
        found = await self._find_posted(digest_id, run, channel_id, rep)
        if found is False:
            return                                       # history unreadable: read again later, never send blind
        if found is not None:
            await asyncio.to_thread(self._finish, digest_id, run["id"], "posted", now, message_id=str(found.id))
            rep.adopted += 1
            return
        rep.retried += 1                                 # nothing was posted: a new epoch starts with this send
        await asyncio.to_thread(self._update, digest_id, attempted_at=now)
        await self._send(digest_id, run, channel_id, rep, repeat=True)

    async def _find_posted(self, digest_id: int, run: sqlite3.Row, channel_id: str, rep: PostReport,
                           give_up: bool = False):
        """The bot's message for this digest, None if there is none, False if history can't be read
        (`give_up`: the caller fails the digest anyway, so nothing is scheduled)."""
        marker = f"dg:{digest_id}:"
        after = dt.datetime.fromtimestamp(run["attempted_at"] - HISTORY_MARGIN_S, dt.timezone.utc)
        try:
            client, channel = await self._channel(channel_id)
            async for m in channel.history(limit=None, after=after):    # all of it: the channel may be busy
                if m.author.id == client.user.id and any(c.startswith(marker) for c in _custom_ids(m.components)):
                    return m
        except Exception as e:  # noqa: BLE001 - can't tell whether it posted: read again later, never send blind
            if give_up:
                return False
            await asyncio.to_thread(self._update, digest_id, retry_after=self.clock() + REFUSAL_RETRY_S,
                                    error=f"outcome unknown and channel history unreadable ({type(e).__name__});"
                                          " read again hourly")
            rep.waiting += 1
            return False
        return None

    async def _send(self, digest_id: int, run: sqlite3.Row, channel_id: str, rep: PostReport, *, repeat: bool) -> None:
        content = await asyncio.to_thread(self.content, digest_id)
        try:
            view = build_digest(content)
            _, channel = await self._channel(channel_id)
            msg = await channel.send(view=view, nonce=run["nonce"] or f"dg{run['id']}",
                                     allowed_mentions=discord.AllowedMentions.none())
        except Exception as e:  # noqa: BLE001 - classified
            kind = _classify(e, repeat=repeat)
            what = f"{type(e).__name__}" + (f" {e.status}" if isinstance(e, discord.HTTPException) else "")
            if kind == "deleted":
                await asyncio.to_thread(self._finish, digest_id, run["id"], "deleted", self.clock(),
                                        error="the digest was deleted; not reposted")
                rep.deleted += 1
            elif kind == "refused":
                await asyncio.to_thread(self._update, digest_id, retry_after=self.clock() + REFUSAL_RETRY_S,
                                        error=f"post refused ({what}); retried hourly")
                log.warning("digest for run %s refused (%s); retried hourly", run["id"], what)
                rep.waiting += 1
            elif kind == "malformed":
                await asyncio.to_thread(self._finish, digest_id, run["id"], "failed", self.clock(),
                                        error=f"post rejected as malformed ({what})")
                rep.failed += 1
            else:
                log.warning("digest for run %s: outcome unknown (%s); checked again next pass", run["id"], what)
                rep.waiting += 1
            return
        await asyncio.to_thread(self._finish, digest_id, run["id"], "posted", self.clock(), message_id=str(msg.id))
        rep.posted += 1
