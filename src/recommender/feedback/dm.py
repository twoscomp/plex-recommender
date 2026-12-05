"""Post-watch DMs: sending them, and the viewer's answers (M5.5–M5.9, M4.6).

Every minute, if `discord.dm_enabled` and the bot can send right now:

1. load the `new` watch events, the links (minus links the identity sync only holds), opt-outs and
   recent prompts, and let `schedule.decide` choose (the allowlist is passed explicitly);
2. write its drops (`watch_event.state = 'dropped'`, counted in the log);
3. for each send: re-check the poller's in-memory kids list; **claim** it in one transaction (compare-
   and-set the event `new → prompted`; drop a TV event if the person already has a prompt for another
   season of that show (once per show, tv-feedback TF2.1); re-count the viewer's prompts in the 7-day
   window so two deciders can't both send; upsert the prompt row as `sending`); fetch the user and open the DM
   (a failure here reverts the claim: nothing was sent); then `send`, the point of no return:
   Forbidden/NotFound → `undeliverable`, never retried (M5.9); any other failure → stays `sending`
   (unknown outcome: counted, never retried); success → `sent`, answerable for 7 days.

The DM (M5.5/M5.6) is a Components V2 message: a section with the text and the TMDB poster, and one
row of buttons (Loved it, It was OK, Not for me, Stop these, plus Not me on the first DM to that
Discord user for that Plex account). A show-level prompt (TV, season 0: asked a few episodes in,
tv-feedback) says "You've started *X*... How is it so far?" and labels the same buttons Loving it /
It's OK / Not for me (`labels_for`); the stored answers are the same. Handlers defer, write, then edit the message:
- answers go through `save_or_queue` (the latest replaces the earlier one, M5.8);
- Stop / Not me / turning DMs back on write their opt-out state and `dm_event` together in one
  `write_now`, and are confirmed only if that saved (M5.7). "Turn back on" only undoes a Stop:
  after "Not me" the link is wrong, and only the owner can fix it.
Answers close after `dm_answer_days` (for a prompt never recorded as sent, counted from its claim);
an hourly pass removes the buttons (best effort). Recording a delivered DM as sent may wait in the
store's retry queue: it's idempotent, and its interim state already counts toward the cap.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable

import discord

from ..clients.base import ApiError
from ..clients.tmdb import Tmdb
from ..config import Config
from ..console.bot import NOT_ACTIVE, BotHolder, DmButton
from ..db import DB
from . import identity
from .schedule import COUNTED_STATUSES, TZ, WINDOW_S, Event, Rules, SentPrompt, decide
from .store import FeedbackStore, record_dm_event, save_answer
from .watch import ROW_SPECIFIC_STATUS

log = logging.getLogger(__name__)

ANSWERS = {"loved": "Loved it", "ok": "It was OK", "not_for_me": "Not for me"}
# tv-feedback TF6.3: a show-level prompt (tv, season 0) is asked mid-show, so its labels are present
# tense. The button ids and stored answers are the same (open question 2's switch is `labels_for`).
SHOW_ANSWERS = {"loved": "Loving it", "ok": "It's OK", "not_for_me": "Not for me"}


def show_level(media_type: str | None, season: int | None) -> bool:
    """A tv-feedback show prompt: TV with season 0 (season 0 is never a real TV key: specials don't count)."""
    return media_type == "tv" and season == 0


def labels_for(media_type: str | None, season: int | None) -> dict[str, str]:
    return SHOW_ANSWERS if show_level(media_type, season) else ANSWERS


ASK_HINT = "-# You can also ask me about films and shows: DM me `help`, or use `/ask` in the server."
ASK_HINT_KEY = "ask_dm_hint:"          # + Discord id: the hint was shown to this person
POSTER_BASE = "https://image.tmdb.org/t/p/w342"
NOT_YOURS = "This message isn't for you."


class NoTitle(Exception):
    """TMDB has nothing to say about this title (a 404, or a request it refuses for this title)."""
UNSAVED = "Sorry, that didn't save. Please try again in a minute."


# --- content and layout (pure) ----------------------------------------------------------------

@dataclass
class Content:
    prompt_id: int
    title: str
    media_type: str
    season: int
    is_pick: bool
    plex_name: str | None
    first_contact: bool
    poster_url: str | None = None
    ask_hint: bool = False             # discord-ask T19: a one-line pointer to the ask bot, once per person


def _safe(text: str) -> str:
    return discord.utils.escape_mentions(discord.utils.escape_markdown(text))


def prompt_text(c: Content) -> str:
    if show_level(c.media_type, c.season):           # TF6.1: asked a few episodes in
        line = f"You've started *{_safe(c.title)}* on twosclub. How is it so far?"
    else:                                            # movies, and season prompts left from the old rule
        what = f"*{_safe(c.title)}*" + (f" S{c.season}" if c.media_type == "tv" else "")
        line = f"You finished {what} on twosclub. How was it?"
    if c.is_pick:
        line += " (a twosclub Collection pick)"
    if c.first_contact:
        intro = (f"Hi! This is the twosclub server's recommender. This message is about the Plex account "
                 f"**{_safe(c.plex_name or '?')}**. If that isn't you, tap **Not me** and we'll stop.")
        line = intro + "\n\n" + line
    if c.ask_hint:
        line += "\n\n" + ASK_HINT
    return line


def _until(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, TZ).strftime("%a %d %b")


def build_view(c: Content, *, note: str | None = None, buttons: bool = True, resume: bool = False) -> discord.ui.LayoutView:
    """The DM. `note` is appended (an answer, a confirmation); `resume` shows only "Turn DMs back on"."""
    text = prompt_text(c) + (f"\n\n{note}" if note else "")
    view = discord.ui.LayoutView(timeout=None)
    body = discord.ui.TextDisplay(text)
    if c.poster_url:
        view.add_item(discord.ui.Section(body, accessory=discord.ui.Thumbnail(c.poster_url)))
    else:
        view.add_item(body)
    pid = c.prompt_id
    row: list[discord.ui.Item] = []
    if resume:
        row = [DmButton(f"{pid}:resume", label="Turn DMs back on", style=discord.ButtonStyle.primary)]
    elif buttons:
        labels = labels_for(c.media_type, c.season)
        row = [DmButton(f"{pid}:loved", label=labels["loved"], style=discord.ButtonStyle.success),
               DmButton(f"{pid}:ok", label=labels["ok"]),
               DmButton(f"{pid}:not_for_me", label=labels["not_for_me"]),
               DmButton(f"{pid}:stop", label="Stop these")]
        if c.first_contact:
            row.append(DmButton(f"{pid}:not_me", label="Not me", style=discord.ButtonStyle.danger))
    if row:
        view.add_item(discord.ui.ActionRow(*row))
    return view


# --- the service ------------------------------------------------------------------------------

@dataclass
class SendReport:
    decided: int = 0
    sent: int = 0
    undeliverable: int = 0
    unknown: int = 0
    reverted: int = 0
    skipped: int = 0
    failed: int = 0                  # couldn't prepare (TMDB) or open the DM: service trouble, retried
    drops: Counter = field(default_factory=Counter)


@dataclass
class DmService:
    db: DB
    store: FeedbackStore
    cfg: Config
    holder: BotHolder
    tmdb: Tmdb                       # over a ConsoleCacheView
    kids: Callable[[], set[tuple[str, int]] | None] = lambda: None   # the poller's in-memory kids list
    clock: Callable[[], float] = time.time

    @property
    def rules(self) -> Rules:
        d = self.cfg.discord
        return Rules.from_config(d.quiet_hours, d.dm_cap_per_7d)

    # --- sending ------------------------------------------------------------------------------
    async def send_pass(self) -> SendReport:
        rep = SendReport()
        if not self.cfg.discord.dm_enabled:
            return rep
        if self.holder.ready_client() is None:       # decide only when we can send at once
            return rep
        if self.kids() is None:                      # kids list not loaded yet: fail closed
            return rep
        now = self.clock()
        events, links, optouts, sent = await asyncio.to_thread(self._inputs, now)
        d = decide(events, links, optouts, sent, now, allowlist=set(self.cfg.discord.dm_allowlist), rules=self.rules)
        rep.decided = len(d.sends)
        if d.drops:
            await asyncio.to_thread(self.store.write_now, lambda c: self._drop(c, [e for e, _ in d.drops]))
            rep.drops.update(r for _, r in d.drops)
            log.info("dm: dropped %s", dict(rep.drops))
        rules = self.rules
        for ev, discord_id in d.sends:
            if rules.quiet(self.clock()):             # the pass ran into quiet hours: the rest wait for 09:00
                break
            await self._send_one(ev, discord_id, self.clock(), rep)
        if d.sends:
            log.info("dm: %d decided, %d sent, %d undeliverable, %d unknown, %d reverted, %d skipped",
                     rep.decided, rep.sent, rep.undeliverable, rep.unknown, rep.reverted, rep.skipped)
        if rep.failed and rep.failed == rep.decided:  # every send hit TMDB/Discord trouble: make it visible
            raise RuntimeError(f"dm: all {rep.failed} decided DMs failed to prepare or open (see the log)")
        return rep

    def _inputs(self, now: float) -> tuple[list[Event], dict[int, str], set[str], list[SentPrompt]]:
        conn = self.db.conn
        events = [Event(r["plex_user_id"], r["media_type"], r["tmdb_id"], r["season"], r["finished_at"],
                        r["rec_id"], bool(r["kids"]))
                  for r in conn.execute("SELECT * FROM watch_event WHERE state = 'new'")]
        links = {r["plex_user_id"]: r["discord_user_id"]
                 for r in conn.execute("SELECT plex_user_id, discord_user_id, flagged FROM identity"
                                       " WHERE discord_user_id IS NOT NULL")
                 if not identity.has_flag(r["flagged"], identity.HELD)}
        optouts = {r[0] for r in conn.execute("SELECT discord_user_id FROM discord_optout")}
        statuses = sorted(COUNTED_STATUSES)
        sent = [SentPrompt(r[0], r[1], r[2]) for r in conn.execute(
            f"SELECT discord_user_id, COALESCE(sent_at, due_at), status FROM prompt WHERE status IN"
            f" ({','.join('?' * len(statuses))}) AND COALESCE(sent_at, due_at) > ?", (*statuses, now - WINDOW_S))]
        return events, links, optouts, sent

    @staticmethod
    def _drop(c: sqlite3.Connection, events: list[Event]) -> None:
        c.executemany("UPDATE watch_event SET state = 'dropped' WHERE plex_user_id = ? AND media_type = ?"
                      " AND tmdb_id = ? AND season = ? AND state = 'new'", [e.key for e in events])

    async def _send_one(self, ev: Event, discord_id: str, now: float, rep: SendReport) -> None:
        kids = self.kids()
        if kids is not None and (ev.media_type, ev.tmdb_id) in kids:   # labelled since the last re-flag
            await asyncio.to_thread(self.store.write_now, lambda c: c.execute(
                "UPDATE watch_event SET kids = 1, state = 'ineligible' WHERE plex_user_id = ? AND media_type = ?"
                " AND tmdb_id = ? AND season = ? AND state = 'new'", ev.key))
            rep.skipped += 1
            return
        try:
            content = await asyncio.to_thread(self._content, ev, 0, False)
        except (NoTitle, ApiError) as e:
            if isinstance(e, ApiError) and e.status not in ROW_SPECIFIC_STATUS:
                log.warning("dm: couldn't prepare a DM (%s); retrying next pass", type(e).__name__)
                rep.failed += 1
                return
            # TMDB doesn't know or refuses this one title: nothing to say about it, ever
            await asyncio.to_thread(self.store.write_now, lambda c: self._drop(c, [ev]))
            rep.drops["no_title"] += 1
            return
        except Exception as e:  # noqa: BLE001 - TMDB down: nothing claimed, decided again next pass
            log.warning("dm: couldn't prepare a DM (%s); retrying next pass", type(e).__name__)
            rep.failed += 1
            return
        claim = await asyncio.to_thread(self.store.write_now, lambda c: self._claim(
            c, ev, discord_id, now, has_name=bool(content.plex_name)))
        if claim == "no_name":                       # M5.6: a first DM must name the account
            log.warning("dm: a first-contact DM skipped: the Plex account has no name")
            rep.drops["no_name"] += 1
            return
        if claim == "once_per_show":                 # tv-feedback TF2.1: the show's one prompt is used
            log.info("dm: a TV event dropped: the person already had a prompt for this show")
            rep.drops["once_per_show"] += 1
            return
        if claim is None:
            rep.skipped += 1
            return
        prompt_id, first = claim
        content.prompt_id, content.first_contact = prompt_id, first
        content.ask_hint = await asyncio.to_thread(self._ask_hint_due, discord_id)
        client = self.holder.ready_client()
        try:
            if client is None:
                raise ConnectionError("bot not ready")
            user = await client.fetch_user(int(discord_id))
            channel = await user.create_dm()
        except discord.NotFound:
            await asyncio.to_thread(self.store.write_now, lambda c: self._mark(c, prompt_id, "undeliverable"))
            rep.undeliverable += 1
            return
        except Exception as e:  # noqa: BLE001 - nothing was sent yet: give the finish back
            log.warning("dm: couldn't open the DM (%s); claim reverted", type(e).__name__)
            await asyncio.to_thread(self.store.write_now, lambda c: self._revert(c, prompt_id, ev))
            rep.reverted += 1
            rep.failed += 1
            return
        try:                                         # the point of no return
            msg = await channel.send(view=build_view(content), allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.NotFound):
            await asyncio.to_thread(self.store.write_now, lambda c: self._mark(c, prompt_id, "undeliverable"))
            rep.undeliverable += 1
            return
        except Exception as e:  # noqa: BLE001 - unknown outcome: stays 'sending' (counted), never retried
            log.warning("dm: send of prompt %d failed with unknown outcome (%s)", prompt_id, type(e).__name__)
            rep.unknown += 1
            return
        sent_at = self.clock()
        expires = sent_at + self.cfg.discord.dm_answer_days * 86400
        # Delivered: recording it must not be lost to a busy DB, and it's an idempotent update whose
        # interim state ('sending') already counts toward the cap, so it may wait in the retry queue.
        res = await asyncio.to_thread(self.store.save_or_queue, f"dm sent {prompt_id}", lambda c: c.execute(
            "UPDATE prompt SET status = 'sent', sent_at = ?, channel_id = ?, message_id = ?, expires_at = ?"
            " WHERE id = ? AND status = 'sending'", (sent_at, str(msg.channel.id), str(msg.id), expires, prompt_id)))
        if not res.saved:
            log.error("dm: prompt %d was delivered but couldn't be recorded as sent (stays 'sending')", prompt_id)
        if content.ask_hint:                         # read back on the next DM: written now, never queued
            try:
                await asyncio.to_thread(self.store.write_now, lambda c: c.execute(
                    "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING",
                    (ASK_HINT_KEY + str(discord_id), str(sent_at))), 1000)
            except Exception as e:                   # noqa: BLE001 - a hint may show twice; a DM pass never fails for it
                log.warning("dm: prompt %d's ask hint not recorded (%s)", prompt_id, type(e).__name__)
        rep.sent += 1

    def _ask_hint_due(self, discord_id: str) -> bool:
        """`ask.dm_hint` is on, the ask bot is on and open to everyone (an empty access list), and this person hasn't
        seen the hint. Off by default, so the bot can open silently before it's announced."""
        ask = getattr(self.cfg, "ask", None)
        if ask is None or not ask.enabled or not ask.dm_hint or ask.allow_discord_ids or not self.cfg.discord.guild_id:
            return False
        try:
            return self.db.conn.execute("SELECT 1 FROM kv WHERE key = ?",
                                        (ASK_HINT_KEY + str(discord_id),)).fetchone() is None
        except Exception:                      # noqa: BLE001 - a hint isn't worth a failed DM
            return False

    def _claim(self, c: sqlite3.Connection, ev: Event, discord_id: str, now: float,
               has_name: bool = True) -> tuple[int, bool] | str | None:
        """Claim an event for sending: (prompt id, first contact), "no_name", "once_per_show", or None."""
        cur = c.execute("UPDATE watch_event SET state = 'prompted' WHERE plex_user_id = ? AND media_type = ?"
                        " AND tmdb_id = ? AND season = ? AND state = 'new' AND kids = 0", ev.key)
        if cur.rowcount != 1:
            return None                              # another decider, a re-flag or a drop got there first
        link = c.execute("SELECT discord_user_id, flagged FROM identity WHERE plex_user_id = ?",
                         (ev.plex_user_id,)).fetchone()
        if link is None or link[0] != discord_id or identity.has_flag(link[1], identity.HELD):
            c.execute("UPDATE watch_event SET state = 'new' WHERE plex_user_id = ? AND media_type = ?"
                      " AND tmdb_id = ? AND season = ?", ev.key)
            return None                              # relinked, unlinked or held since the decision: decide again
        if c.execute("SELECT 1 FROM discord_optout WHERE discord_user_id = ?", (discord_id,)).fetchone():
            c.execute("UPDATE watch_event SET state = 'dropped' WHERE plex_user_id = ? AND media_type = ?"
                      " AND tmdb_id = ? AND season = ?", ev.key)
            return None                              # a Stop or Not me since the decision
        if ev.media_type == "tv" and c.execute(   # TF2.1/TF7.2: one prompt per person per show, any season
                "SELECT 1 FROM prompt WHERE plex_user_id = ? AND media_type = 'tv' AND tmdb_id = ? AND season != ?",
                (ev.plex_user_id, ev.tmdb_id, ev.season)).fetchone():
            c.execute("UPDATE watch_event SET state = 'dropped' WHERE plex_user_id = ? AND media_type = ?"
                      " AND tmdb_id = ? AND season = ?", ev.key)
            return "once_per_show"
        statuses = sorted(COUNTED_STATUSES)
        n = c.execute(f"SELECT COUNT(*) FROM prompt WHERE discord_user_id = ? AND status IN"
                      f" ({','.join('?' * len(statuses))}) AND COALESCE(sent_at, due_at) > ?",
                      (discord_id, *statuses, now - WINDOW_S)).fetchone()[0]
        if n >= self.cfg.discord.dm_cap_per_7d:
            c.execute("UPDATE watch_event SET state = 'dropped' WHERE plex_user_id = ? AND media_type = ?"
                      " AND tmdb_id = ? AND season = ?", ev.key)
            return None
        # first contact unless a DM to this pair was recorded as delivered (an unknown-outcome one that
        # later expired doesn't count: introducing twice is the safe direction). DMs from before the owner
        # relinked this Discord user after a "Not me" (dm_event 'relink', T26) don't count either: the
        # relink re-introduces, with "Not me" on it again.
        first = c.execute("SELECT 1 FROM prompt WHERE plex_user_id = ? AND discord_user_id = ? AND status IN"
                          " ('sent', 'expired') AND sent_at IS NOT NULL AND sent_at > COALESCE((SELECT MAX(at)"
                          " FROM dm_event WHERE discord_user_id = ? AND kind = 'relink'), 0)",
                          (ev.plex_user_id, discord_id, discord_id)).fetchone() is None
        if first and not has_name:               # decided in the same transaction: no slot used
            c.execute("UPDATE watch_event SET state = 'dropped' WHERE plex_user_id = ? AND media_type = ?"
                      " AND tmdb_id = ? AND season = ?", ev.key)
            return "no_name"
        row = c.execute(
            "INSERT INTO prompt (plex_user_id, discord_user_id, media_type, tmdb_id, season, rec_id, first_contact,"
            " due_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'sending')"
            " ON CONFLICT (plex_user_id, media_type, tmdb_id, season) DO UPDATE SET"
            " discord_user_id = excluded.discord_user_id, rec_id = excluded.rec_id,"
            " first_contact = excluded.first_contact, due_at = excluded.due_at, status = 'sending', sent_at = NULL"
            " WHERE prompt.status = 'dropped' RETURNING id",
            (ev.plex_user_id, discord_id, ev.media_type, ev.tmdb_id, ev.season, ev.rec_id, int(first), now)).fetchone()
        if row is None:                              # a prompt that isn't reusable already exists
            c.execute("UPDATE watch_event SET state = 'dropped' WHERE plex_user_id = ? AND media_type = ?"
                      " AND tmdb_id = ? AND season = ?", ev.key)
            return None
        return int(row[0]), first

    @staticmethod
    def _revert(c: sqlite3.Connection, prompt_id: int, ev: Event) -> None:
        c.execute("UPDATE prompt SET status = 'dropped' WHERE id = ? AND status = 'sending'", (prompt_id,))
        c.execute("UPDATE watch_event SET state = 'new' WHERE plex_user_id = ? AND media_type = ? AND tmdb_id = ?"
                  " AND season = ? AND state = 'prompted'", ev.key)

    @staticmethod
    def _mark(c: sqlite3.Connection, prompt_id: int, status: str) -> None:
        c.execute("UPDATE prompt SET status = ? WHERE id = ?", (status, prompt_id))

    def _content(self, ev: Event | sqlite3.Row, prompt_id: int, first_contact: bool) -> Content:
        get = (lambda k: getattr(ev, k)) if isinstance(ev, Event) else (lambda k: ev[k])
        media_type, tmdb_id = get("media_type"), get("tmdb_id")
        details = self.tmdb.details(media_type, tmdb_id)
        title = details.get("title") or details.get("name")
        if not title and get("rec_id"):
            row = self.db.conn.execute("SELECT title FROM recommendation WHERE id = ?", (get("rec_id"),)).fetchone()
            title = row[0] if row else None
        if not title:
            raise NoTitle("no title")
        name = self.db.conn.execute("SELECT plex_name FROM identity WHERE plex_user_id = ?",
                                    (get("plex_user_id"),)).fetchone()
        poster = details.get("poster_path")
        return Content(prompt_id=prompt_id, title=title, media_type=media_type, season=get("season"),
                       is_pick=get("rec_id") is not None, plex_name=(name[0] if name else None) or None,
                       first_contact=first_contact, poster_url=f"{POSTER_BASE}{poster}" if poster else None)

    # --- answers --------------------------------------------------------------------------------
    async def handle(self, interaction: discord.Interaction, rest: str) -> None:
        await interaction.response.defer()           # first: within 3 s, before any DB work
        m = re.fullmatch(r"([0-9]{1,18}):([a-z_]{1,20})", rest)
        pid_s, action = (m.group(1), m.group(2)) if m else ("", "")
        prompt = await asyncio.to_thread(self._prompt, int(pid_s)) if pid_s else None
        if prompt is None or str(interaction.user.id) != prompt["discord_user_id"]:
            await interaction.followup.send(NOT_YOURS, ephemeral=True)
            return
        if action not in (*ANSWERS, "stop", "not_me", "resume"):
            await interaction.followup.send(NOT_ACTIVE, ephemeral=True)
            return
        now = self.clock()
        closed = self._closed(prompt, now)
        if action in ANSWERS and closed:
            await self._reply(interaction, prompt, "Answers have closed.", buttons=False)
            return
        if action in ANSWERS:                        # saved first: the message edit needs TMDB, the answer doesn't
            res = await asyncio.to_thread(self.store.save_or_queue, f"dm answer {prompt['id']}",
                                          lambda c: save_answer(
                                              c, source="dm", ref_id=prompt["id"], rec_id=prompt["rec_id"],
                                              discord_user_id=prompt["discord_user_id"],
                                              plex_user_id=prompt["plex_user_id"], answer=action, now=now,
                                              media_type=prompt["media_type"], tmdb_id=prompt["tmdb_id"],
                                              season=prompt["season"]))
            if not res.saved:
                await interaction.followup.send(UNSAVED, ephemeral=True)
                return
            deadline = self._deadline(prompt)
            until = f" You can change it until {_until(deadline)}." if deadline else ""
            label = labels_for(prompt["media_type"], prompt["season"])[action]
            await self._reply(interaction, prompt, f"Your answer: **{label}**.{until} Thanks!")
            return
        try:
            outcome = await asyncio.to_thread(self.store.write_now, lambda c: self._optout(c, prompt, action, now))
        except sqlite3.OperationalError:            # never confirm a Stop that didn't save
            await interaction.followup.send(UNSAVED, ephemeral=True)
            return
        if outcome == "not_me":                       # after a Not me, only the owner can turn DMs back on
            await self._reply(interaction, prompt, "DMs stay off: the server owner is checking which account "
                                                   "this is.", buttons=False)
        elif action == "stop":
            await self._reply(interaction, prompt, "Okay, no more of these. You can turn them back on any time.",
                              resume=True)
        elif action == "not_me":
            await self._reply(interaction, prompt, "Thanks for telling us. You won't get these again, and the server "
                                                   "owner will fix the link.", buttons=False)
        elif outcome == "resumed":
            await self._reply(interaction, prompt, "DMs are back on. Thanks!", buttons=not closed)
        else:
            await self._reply(interaction, prompt, "DMs are on.", buttons=not closed)

    async def _reply(self, interaction: discord.Interaction, prompt: sqlite3.Row, note: str, **kw: Any) -> None:
        """Edit the DM with the note; if it can't be rebuilt (TMDB down), confirm privately instead."""
        try:
            content = await asyncio.to_thread(self._content, prompt, prompt["id"], bool(prompt["first_contact"]))
        except Exception as e:  # noqa: BLE001 - what was saved is saved; only the message edit is skipped
            log.info("dm: couldn't rebuild prompt %d for an edit (%s)", prompt["id"], type(e).__name__)
            await interaction.followup.send(note.replace("**", ""), ephemeral=True)
            return
        await interaction.edit_original_response(view=build_view(content, note=note, **kw))

    def _deadline(self, prompt: sqlite3.Row) -> float | None:
        """When answers close: `expires_at`, or for a prompt never marked sent (unknown outcome), its claim
        time plus the answer window."""
        if prompt["expires_at"]:
            return float(prompt["expires_at"])
        if prompt["due_at"]:
            return float(prompt["due_at"]) + self.cfg.discord.dm_answer_days * 86400
        return None

    def _closed(self, prompt: sqlite3.Row, now: float) -> bool:
        deadline = self._deadline(prompt)
        return deadline is not None and now > deadline

    def _prompt(self, prompt_id: int) -> sqlite3.Row | None:
        return self.db.conn.execute("SELECT * FROM prompt WHERE id = ?", (prompt_id,)).fetchone()

    @staticmethod
    def _optout(c: sqlite3.Connection, prompt: sqlite3.Row, action: str, now: float) -> str:
        """Opt-out state and its history row, together (one `write_now`). History is recorded only for
        real changes (M1.9 counts stops). Returns what happened: resumed | not_me | on | stopped."""
        did, pid = prompt["discord_user_id"], prompt["plex_user_id"]
        current = c.execute("SELECT reason FROM discord_optout WHERE discord_user_id = ?", (did,)).fetchone()
        current = current[0] if current else None
        if action == "resume":
            if current != "stop":
                return current or "on"            # not_me: only the owner can lift it
            c.execute("DELETE FROM discord_optout WHERE discord_user_id = ?", (did,))
            record_dm_event(c, discord_user_id=did, plex_user_id=pid, prompt_id=prompt["id"], kind="resume", at=now)
            return "resumed"
        if current == "not_me":
            return "not_me"                       # already off for a stronger reason: nothing new
        if current == action:
            return "stopped"                      # already stopped: nothing new
        c.execute("INSERT INTO discord_optout (discord_user_id, reason, at) VALUES (?, ?, ?)"
                  " ON CONFLICT (discord_user_id) DO UPDATE SET reason = excluded.reason, at = excluded.at",
                  (did, action, now))
        record_dm_event(c, discord_user_id=did, plex_user_id=pid, prompt_id=prompt["id"], kind=action, at=now)
        if action == "not_me":                  # flag the link only if it's still this Discord user's
            row = c.execute("SELECT flagged FROM identity WHERE plex_user_id = ? AND discord_user_id = ?",
                            (pid, did)).fetchone()
            if row is not None:
                c.execute("UPDATE identity SET flagged = ?, updated_at = ? WHERE plex_user_id = ?",
                          (identity.add_flag(row[0], "not_me"), now, pid))
        return "stopped"

    # --- closing answers ------------------------------------------------------------------------
    def _closing_note(self, p: sqlite3.Row) -> tuple[str, bool]:
        """The note for a closed DM (with the saved answer), and whether to keep "Turn DMs back on"
        (the viewer stopped DMs: M5.7 says they can turn them back on themselves)."""
        conn = self.db.conn
        ans = conn.execute("SELECT answer FROM feedback WHERE source = 'dm' AND ref_id = ?", (p["id"],)).fetchone()
        stop = conn.execute("SELECT reason FROM discord_optout WHERE discord_user_id = ?",
                            (p["discord_user_id"],)).fetchone()
        labels = labels_for(p["media_type"], p["season"])
        note = (f"Your answer: **{labels.get(ans[0], ans[0])}**. " if ans else "") + "Answers have closed."
        if stop and stop[0] == "stop":
            note += " DMs are off; you can turn them back on any time."
        return note, bool(stop and stop[0] == "stop")

    async def expire_pass(self) -> int:
        """Mark prompts past their answer window `expired` and remove their buttons (best effort)."""
        now = self.clock()
        window = self.cfg.discord.dm_answer_days * 86400
        rows = await asyncio.to_thread(lambda: self.db.conn.execute(
            "SELECT * FROM prompt WHERE status IN ('sent', 'sending')"
            " AND COALESCE(expires_at, due_at + ?) < ?", (window, now)).fetchall())
        client = self.holder.ready_client()
        done = 0
        for p in rows:
            if client is not None and p["channel_id"] and p["message_id"]:
                try:
                    content = await asyncio.to_thread(self._content, p, p["id"], bool(p["first_contact"]))
                    note, stopped = await asyncio.to_thread(self._closing_note, p)
                    msg = client.get_partial_messageable(int(p["channel_id"])).get_partial_message(int(p["message_id"]))
                    await msg.edit(view=build_view(content, note=note, buttons=False, resume=stopped))
                except Exception as e:  # noqa: BLE001 - best effort; the buttons already refuse late answers
                    log.info("dm: couldn't remove buttons from prompt %d (%s)", p["id"], type(e).__name__)
            await asyncio.to_thread(self.store.write_now, lambda c, pid=p["id"]: c.execute(
                "UPDATE prompt SET status = 'expired' WHERE id = ? AND status IN ('sent', 'sending')", (pid,)))
            done += 1
        return done


__all__ = ["ANSWERS", "SHOW_ANSWERS", "Content", "DmService", "build_view", "labels_for", "prompt_text", "show_level"]
