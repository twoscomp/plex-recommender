"""discord-ask T22: the owner-only #ask-log (owner decision 2026-12-04: "/ask and DMs, 30 days").

`post_pass` (every 60 s) posts one compact entry per finished question (DM or /ask, any outcome) and one line per
finished request to `ask.log_channel_id`, in id order, batched under Discord's 2,000 characters. Two kv cursors
(`ask_log:q`, `ask_log:r`) hold the last id posted, so each row is posted once and nothing is skipped across
restarts; a row still `started` / `filing` holds the queue for up to HOLD_S (then it is posted as it stands). The
first pass starts at the newest rows: no backlog. Nobody is ever pinged (escaped text, allowed_mentions none) and no
Discord id is ever written: people are shown by their Discord name and linked Plex viewer, as on the console's /ask
page. `prune_pass` (daily) deletes the bot's own log messages older than `ask.question_days`, so the log keeps
question text no longer than the database does. No channel configured → both passes do nothing.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import discord

from ..feedback.schedule import TZ
from .render import safe
from ..feedback.store import kv_get, kv_set

log = logging.getLogger(__name__)

Q_KEY, R_KEY = "ask_log:q", "ask_log:r"
HOLD_S = 900                      # a question still `started`/`capped` (or a request `filing`) waits this long
HELD = ("started", "capped")      # capped: past the daily model cap, finished later with its no-model answer
MAX_LEN = 1900                    # per message, under Discord's 2,000
MAX_MESSAGES = 5                  # per pass: a burst catches up over a few minutes instead of flooding
QUESTION_MAX = 300
PRUNE_MAX = 200                   # deletions per daily pass
VIA = {"dm": "DM", "slash": "/ask"}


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
    line = " · ".join(parts)
    if r["question"]:
        line += "\n> " + _cut(_safe(r["question"]), QUESTION_MAX)
    return line


def request_entry(r: dict, viewer: str | None) -> str:
    seasons = json.loads(r["seasons"]) if r["seasons"] else []
    what = _safe(r["title"]) + (f" ({r['year']})" if r["year"] else "")
    if seasons:
        what += " S" + (f"{seasons[0]}" if len(seasons) == 1 else f"{min(seasons)}–{max(seasons)}")
    out = f"**#{r['ask_id']}** ↳ request {what} as {_safe(viewer) if viewer else 'their Seerr user'}: {r['outcome']}"
    return out + (f" ({_safe(r['reason'])})" if r["reason"] else "")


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
        out: list[tuple[str, str, int]] = []
        for r in c.execute("SELECT * FROM ask WHERE id > ? ORDER BY id LIMIT 200", (q0,)):
            r = dict(r)
            if r["outcome"] in HELD and now - r["at"] < HOLD_S:
                break                                   # wait for it: never skip past an unfinished question
            out.append(("q", question_entry(r, viewers.get(r["plex_user_id"])), r["id"]))
        for r in c.execute("SELECT * FROM ask_request WHERE id > ? ORDER BY id LIMIT 200", (r0,)):
            r = dict(r)
            if r["outcome"] == "filing" and now - r["at"] < HOLD_S:
                break
            out.append(("r", request_entry(r, viewers.get(r["plex_user_id"])), r["id"]))
        return out, q0, r0

    def _start_cursors(self) -> None:
        c = self.db.conn
        q = c.execute("SELECT COALESCE(MAX(id), 0) FROM ask").fetchone()[0]
        r = c.execute("SELECT COALESCE(MAX(id), 0) FROM ask_request").fetchone()[0]
        self._mem.update({Q_KEY: q, R_KEY: r})
        self.store.write_now(lambda w: (kv_set(w, Q_KEY, str(q)), kv_set(w, R_KEY, str(r))), 5000)
        self._saved = dict(self._mem)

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
        if not items:
            await self._save()                          # an unsaved memory cursor catches up on a quiet pass
            return 0
        client = self.holder.ready_client()
        if client is None:
            return 0
        channel = await self._channel(client, cid)
        # entries are batched in order; a batch's last ids become the cursors once it is sent
        sent = 0
        group: list[tuple[str, str, int]] = []
        groups: list[list[tuple[str, str, int]]] = []
        for it in items:
            if group and len("\n".join(e for _, e, _ in group)) + 1 + len(it[1]) > MAX_LEN:
                groups.append(group)
                group = []
            group.append(it)
        if group:
            groups.append(group)
        for g in groups[:MAX_MESSAGES]:
            text = "\n".join(_cut(e, MAX_LEN) for _, e, _ in g)
            # a failed send raises: not advanced, the supervisor backs off and /healthz sees the loop's age
            await channel.send(text, allowed_mentions=discord.AllowedMentions.none(), suppress_embeds=True)
            for k, key in (("q", Q_KEY), ("r", R_KEY)):
                top = max([i for kk, _, i in g if kk == k], default=None)
                if top is not None:
                    self._mem[key] = max(self._mem.get(key, 0), top)
            sent += 1
        await self._save()
        return sent

    async def _save(self) -> None:
        mem = dict(self._mem)
        if not mem or mem == self._saved:
            return

        def save(w: Any) -> None:
            for key, v in mem.items():
                if int(kv_get(w, key) or 0) < v:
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
