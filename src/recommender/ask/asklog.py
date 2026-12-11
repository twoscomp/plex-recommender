"""discord-ask T22: the owner-only #ask-log (owner decision 2026-12-04: "/ask and DMs, 30 days").

`post_pass` (every 60 s) posts one compact entry per finished question (DM or /ask, any outcome) and one line per
finished request to `ask.log_channel_id`, in id order, batched under Discord's 2,000 characters. Two kv cursors
(`ask_log:q`, `ask_log:r`) hold the last id posted, so each row is posted once and nothing is skipped across
restarts; a row still `started` / `filing` holds the queue for up to HOLD_S (then it is posted as it stands). The
first pass starts at the newest rows: no backlog. Nobody is ever pinged (escaped text, allowed_mentions none) and no
Discord id is ever written: people are shown by their Discord name and linked Plex viewer, as on the console's /ask
page. Viewers' answers (the `feedback` table: post-watch DMs and the digest's buttons) are logged too (owner
requests 2026-12-04: "post watch feedback"; then "Viewer names in my admin area is fine": digest answers with names
in this owner-only channel, an exception to console-feedback M6.11 for it alone; never in a public one): one line per answer
and one per changed answer, in (updated_at, id) order behind a third cursor (`ask_log:f`, "ts|id"). An answer is
posted once it has settled (SETTLE_S old, and no feedback write queued), because `updated_at` is taken before a write
that can wait on a busy DB or sit in the retry queue; a later commit with an earlier time would otherwise fall behind
the cursor. A viewer is shown by their linked Plex name, or as anonymous. `prune_pass` (daily) deletes the bot's own log messages older than `ask.question_days`, so the log keeps
question text no longer than the database does. No channel configured → both passes do nothing.
The owner's own questions, requests and answers (`ask.owner_plex_ids`) aren't posted (owner request 2026-12-10: "stop
notifying me of my own usage"); their rows still move the cursors.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable

import discord

from ..clients.tmdb import cached_details
from ..feedback.digest_render import ANSWER_LABEL as DIGEST_LABEL
from ..feedback.dm import labels_for
from ..feedback.schedule import TZ
from .render import safe
from ..feedback.store import kv_get, kv_set

log = logging.getLogger(__name__)

Q_KEY, R_KEY, F_KEY = "ask_log:q", "ask_log:r", "ask_log:f"
HOLD_S = 900                      # a question still `started`/`capped` (or a request `filing`) waits this long
HELD = ("started", "capped")      # capped: past the daily model cap, finished later with its no-model answer
MAX_LEN = 1900                    # per message, under Discord's 2,000
MAX_MESSAGES = 5                  # per pass: a burst catches up over a few minutes instead of flooding
QUESTION_MAX = 300
ANSWER_MAX = 600                  # ask-discuss B6.2: the discuss paragraph under its question
PRUNE_MAX = 200                   # deletions per daily pass
VIA = {"dm": "DM", "slash": "/ask"}
SETTLE_S = 120                    # an answer's write can wait 30 s on a busy DB after its time was taken
F_MAX = 50                        # answers rendered per pass (each looks up a title)


def _safe(text: str) -> str:
    return safe(text)                             # escaped, no mentions, every "://" broken (checklist, T9)


def _cut(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _hhmm(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, TZ).strftime("%a %H:%M")


def question_entry(r: dict, viewer: str | None) -> str:
    who = _safe(r["discord_name"] or "someone")
    parts = [f"**#{r['id']}** {_hhmm(r['at'])}", f"{who} ({_safe(viewer) if viewer else 'not linked'})",
             VIA.get(r["via"], r["via"]), r["kind"] or "-", r["outcome"]]
    if r["resolved"] is not None:
        parts.append(f"{r['resolved']} matched, {r['dropped'] or 0} dropped")
    if r["answer_ms"] is not None:
        parts.append(f"{r['answer_ms'] / 1000:.0f} s")
    if r["error"]:
        parts.append(f"error {r['error']}")
    if r.get("rounds") is not None:                    # ask-discuss: the loop's size (KD5)
        parts.append(f"{r['rounds']} rounds, {r['lookups'] or 0} lookups"
                     + (f", {r['web_searches']} web" if r.get("web_searches") else "")
                     + (", forced to wrap up" if r.get("wrapped") else "")
                     + (", used their viewing" if r.get("used_viewing") else ""))
    line = " · ".join(parts)
    if r["question"]:
        line += "\n> " + _cut(_safe(r["question"]), QUESTION_MAX)
    if r.get("answer_text"):
        line += "\n> ↳ " + _cut(_safe(r["answer_text"]), ANSWER_MAX)
    return line


def request_entry(r: dict, viewer: str | None) -> str:
    seasons = json.loads(r["seasons"]) if r["seasons"] else []
    what = _safe(r["title"]) + (f" ({r['year']})" if r["year"] else "")
    if seasons:
        what += " S" + (f"{seasons[0]}" if len(seasons) == 1 else f"{min(seasons)}–{max(seasons)}")
    out = f"**#{r['ask_id']}** ↳ request {what} as {_safe(viewer) if viewer else 'their Seerr user'}: {r['outcome']}"
    return out + (f" ({_safe(r['reason'])})" if r["reason"] else "")


def _title_of(c: Any, media_type: str | None, tmdb_id: int | None, rec_id: int | None) -> str:
    """The best title the database has (a pick, TMDB details the DM already cached, a seed, an ask answer); TMDB is
    never called here."""
    if rec_id is not None:
        row = c.execute("SELECT title, year FROM recommendation WHERE id = ?", (rec_id,)).fetchone()
        if row:
            return _safe(row[0]) + (f" ({row[1]})" if row[1] else "")
    if media_type and tmdb_id is not None:
        try:
            d = cached_details(SimpleNamespace(conn=c), media_type, tmdb_id) or {}
        except Exception:                               # noqa: BLE001 - a bad cache row: try the tables below
            d = {}
        name = d.get("title") or d.get("name")
        if name:
            year = str(d.get("release_date") or d.get("first_air_date") or "")[:4]
            return _safe(name) + (f" ({year})" if year.isdigit() else "")
    for sql in ("SELECT title, year FROM seed WHERE media_type = ? AND tmdb_id = ? AND title IS NOT NULL"
                " ORDER BY run_id DESC LIMIT 1",
                "SELECT title, year FROM ask_title WHERE media_type = ? AND tmdb_id = ? ORDER BY rowid DESC LIMIT 1"):
        row = c.execute(sql, (media_type, tmdb_id)).fetchone()
        if row:
            return _safe(row[0]) + (f" ({row[1]})" if row[1] else "")
    return f"{media_type or 'title'} tmdb {tmdb_id}"


def feedback_entry(r: dict, viewer: str | None, title: str) -> str:
    what = title + (f" S{r['season']}" if r["media_type"] == "tv" and r["season"] else "")
    labels = labels_for(r["media_type"], r["season"]) if r["source"] == "dm" else DIGEST_LABEL
    answer = _safe(labels.get(r["answer"], r["answer"]))
    changed = r["updated_at"] > r["created_at"]
    parts = [f"**#f{r['id']}** {_hhmm(r['updated_at'])}", _safe(viewer) if viewer else "anonymous (not linked)",
             "post-watch DM" if r["source"] == "dm" else "digest", what + (" · pick" if r["rec_id"] else ""),
             ("changed to " if changed else "") + f"**{answer}**"]
    return " · ".join(parts)


def _fcur(v: str | None) -> tuple[float, int] | None:
    if not v:
        return None
    ts, _, i = v.partition("|")
    return float(ts), int(i or 0)


def _later(a: Any, b: Any) -> bool:
    return b is None or a > b


def _fstr(v: tuple[float, int]) -> str:
    return f"{v[0]!r}|{v[1]}"


def is_log_entry(m: Any, bot_id: int) -> bool:
    """A message this log wrote: the bot's own, plain text starting with an entry marker, no components or
    embeds. Anything else in the channel (a digest, an announcement, a person's message) is never pruned."""
    return (getattr(m.author, "id", None) == bot_id and str(getattr(m, "content", "") or "").startswith("**#")
            and not getattr(m, "components", None) and not getattr(m, "embeds", None))


@dataclass
class AskLog:
    db: Any
    store: Any
    cfg: Any
    holder: Any
    clock: Callable[[], float] = time.time
    # the cursors move here the moment a send succeeds; kv catches up when the DB allows (a busy DB must never make
    # the log post the same lines again: at most one repeat, after a restart with an unsaved cursor)
    _mem: dict[str, int] = field(default_factory=dict)
    _saved: dict[str, int] = field(default_factory=dict)   # what kv is known to hold: quiet passes skip the write

    def _channel_id(self) -> int | None:
        cid = str(getattr(self.cfg.ask, "log_channel_id", "") or "").strip()
        return int(cid) if cid.isdigit() else None

    # --- what to post (worker thread) ------------------------------------------------------------------------
    def pending(self) -> tuple[list[tuple[str, str, int]], int | None, int | None]:
        """[(kind, entry, id)] in order, plus the cursors to start from (None on the very first pass)."""
        c = self.db.conn
        q0, r0 = kv_get(c, Q_KEY), kv_get(c, R_KEY)
        if (q0 is None or r0 is None) and not self._mem:   # first pass: start at the newest rows, no backlog
            return [], None, None
        q0 = max(int(q0 or 0), self._mem.get(Q_KEY, 0))
        r0 = max(int(r0 or 0), self._mem.get(R_KEY, 0))
        now = self.clock()
        viewers = {r[0]: r[1] for r in c.execute("SELECT plex_user_id, plex_name FROM identity")}
        own = set(getattr(self.cfg.ask, "owner_plex_ids", None) or ())   # "" entry: not posted, cursor still moves
        out: list[tuple[str, str, Any]] = []
        for r in c.execute("SELECT * FROM ask WHERE id > ? ORDER BY id LIMIT 200", (q0,)):
            r = dict(r)
            if r["outcome"] in HELD and now - r["at"] < HOLD_S:
                break                                   # wait for it: never skip past an unfinished question
            out.append(("q", "" if r["plex_user_id"] in own else question_entry(r, viewers.get(r["plex_user_id"])),
                        r["id"]))
        for r in c.execute("SELECT * FROM ask_request WHERE id > ? ORDER BY id LIMIT 200", (r0,)):
            r = dict(r)
            if r["outcome"] == "filing" and now - r["at"] < HOLD_S:
                break
            out.append(("r", "" if r["plex_user_id"] in own else request_entry(r, viewers.get(r["plex_user_id"])),
                        r["id"]))
        saved = _fcur(kv_get(c, F_KEY))
        if self._mem.get(F_KEY) is None and saved is not None:
            self._mem[F_KEY] = saved                    # restart: kv's cursor, read once
        f0 = self._mem.get(F_KEY)
        if f0 is not None and saved is not None and saved > f0:
            f0 = saved
        # None: started by post_pass from the newest answer. A queued feedback write: wait (its time is older).
        if f0 is not None and self.store.pending() == 0:
            for r in c.execute("SELECT * FROM feedback WHERE updated_at <= ?"
                               " AND (updated_at > ? OR (updated_at = ? AND id > ?))"
                               " ORDER BY updated_at, id LIMIT ?", (now - SETTLE_S, f0[0], f0[0], f0[1], F_MAX)):
                r = dict(r)
                if r["plex_user_id"] in own:
                    out.append(("f", "", (r["updated_at"], r["id"])))
                    continue
                title = _title_of(c, r["media_type"], r["tmdb_id"], r["rec_id"])
                out.append(("f", feedback_entry(r, viewers.get(r["plex_user_id"]), title), (r["updated_at"], r["id"])))
        return out, q0, r0

    def _newest_feedback(self) -> tuple[float, int]:
        row = self.db.conn.execute("SELECT updated_at, id FROM feedback"
                                   " ORDER BY updated_at DESC, id DESC LIMIT 1").fetchone()
        return (float(row[0]), int(row[1])) if row else (0.0, 0)

    def _start_cursors(self) -> None:
        c = self.db.conn
        q = c.execute("SELECT COALESCE(MAX(id), 0) FROM ask").fetchone()[0]
        r = c.execute("SELECT COALESCE(MAX(id), 0) FROM ask_request").fetchone()[0]
        f = self._newest_feedback()
        self._mem.update({Q_KEY: q, R_KEY: r, F_KEY: f})
        self.store.write_now(lambda w: (kv_set(w, Q_KEY, str(q)), kv_set(w, R_KEY, str(r)),
                                        kv_set(w, F_KEY, _fstr(f))), 5000)
        self._saved = dict(self._mem)

    def _start_feedback_cursor(self) -> None:
        """A log that predates feedback lines: its question and request cursors stand; answers start from now."""
        if self._mem.get(F_KEY) is not None or _fcur(kv_get(self.db.conn, F_KEY)) is not None:
            return
        self._mem[F_KEY] = self._newest_feedback()      # saved by the next _save

    async def _channel(self, client: Any, cid: int) -> Any:
        return client.get_channel(cid) or await client.fetch_channel(cid)

    # --- the passes -----------------------------------------------------------------------------------------------
    async def post_pass(self) -> int:
        cid = self._channel_id()
        if cid is None or not self.cfg.ask.enabled:
            return 0
        items, q0, r0 = await asyncio.to_thread(self.pending)
        if q0 is None:
            await asyncio.to_thread(self._start_cursors)
            return 0
        if self._mem.get(F_KEY) is None:
            await asyncio.to_thread(self._start_feedback_cursor)
        if not any(e for _, e, _ in items):             # nothing to post (or only the owner's own rows)
            self._advance(items)
            await self._save()                          # an unsaved memory cursor catches up on a quiet pass
            return 0
        client = self.holder.ready_client()
        if client is None:
            return 0
        channel = await self._channel(client, cid)
        # entries are batched in order; a batch's last ids become the cursors once it is sent
        sent = 0
        group: list[tuple[str, str, Any]] = []
        groups: list[list[tuple[str, str, Any]]] = []
        for it in items:
            if group and it[1] and len("\n".join(e for _, e, _ in group if e)) + 1 + len(it[1]) > MAX_LEN:
                groups.append(group)
                group = []
            group.append(it)
        if group:
            groups.append(group)
        for g in groups[:MAX_MESSAGES]:
            text = "\n".join(_cut(e, MAX_LEN) for _, e, _ in g if e)
            if text:
                # a failed send raises: not advanced, the supervisor backs off and /healthz sees the loop's age
                await channel.send(text, allowed_mentions=discord.AllowedMentions.none(), suppress_embeds=True)
                sent += 1
            self._advance(g)
        await self._save()
        return sent

    def _advance(self, g: list[tuple[str, str, Any]]) -> None:
        for k, key in (("q", Q_KEY), ("r", R_KEY), ("f", F_KEY)):
            top = max([i for kk, _, i in g if kk == k], default=None)
            if top is not None and _later(top, self._mem.get(key)):
                self._mem[key] = top

    async def _save(self) -> None:
        mem = dict(self._mem)
        if not mem or mem == self._saved:
            return

        def save(w: Any) -> None:
            for key, v in mem.items():
                if key == F_KEY:
                    if _later(v, _fcur(kv_get(w, F_KEY))):
                        kv_set(w, key, _fstr(v))
                elif int(kv_get(w, key) or 0) < v:
                    kv_set(w, key, str(v))
        try:
            await asyncio.to_thread(self.store.write_now, save, 5000)
            self._saved = mem
        except Exception as e:                          # noqa: BLE001 - the memory cursors hold; saved next pass
            log.warning("ask log: cursor not saved yet (%s)", type(e).__name__)

    async def prune_pass(self) -> int:
        """Delete the bot's own log messages older than `ask.question_days` (at most PRUNE_MAX per pass)."""
        cid = self._channel_id()
        client = self.holder.ready_client()
        if cid is None or client is None:
            return 0
        channel = await self._channel(client, cid)
        cutoff = dt.datetime.fromtimestamp(self.clock() - self.cfg.ask.question_days * 86400, dt.timezone.utc)
        n = 0
        async for m in channel.history(limit=None, before=cutoff, oldest_first=True):
            if n >= PRUNE_MAX:
                break
            if not is_log_entry(m, client.user.id):
                continue                                # never anything but the log's own lines
            try:
                await m.delete()
                n += 1
            except Exception as e:                      # noqa: BLE001 - next pass
                log.warning("ask log: delete failed (%s)", type(e).__name__)
                break
            await asyncio.sleep(1)
        if n:
            log.info("ask log: %d messages older than %d days deleted", n, self.cfg.ask.question_days)
        return n
