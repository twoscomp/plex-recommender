"""The weekly digest (plan §2.6): posting (T19), answers, edits and closing (T20).

T20, answers (M6.8–M6.13): the select `dg:<digest>:<rec>` (and the private change buttons
`dgc:<digest>:<rec>:<answer>`) is deferred privately at once, then the answer is stored, one per
person per pick (the latest replaces the earlier one), with the Plex account if this Discord user is
linked (else anonymously), and the digest is marked dirty. The private confirmation shows the title,
the answer, change buttons and the closing date, never anyone else's answers. The `digest_edit` loop
applies dirty edits at most once per 60 s per digest (counts within 5 min), and at `closes_at` closes
the post: state `closed`, controls removed, counts frozen (answers after that aren't stored and get a
private "responses closed" note; the check is repeated inside the write). Answers on a digest still
`posting` (its post may already be live) are stored and shown once it's adopted. Edit errors: Unknown
Message → `deleted`; a refusal (403, a missing channel) is retried hourly, other failures a minute
later, and an edit failing for 15 min shows on /healthz; a malformed edit, or edits still failing 30
days after closing, stop with a recorded reason (run_followup, the report).

T19, posting: exactly one post per qualifying run (M6.1, M6.3, G1, G3).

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
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import aiohttp
import discord

from ..config import Config
from ..clients.plex import external_ids
from ..console.bot import BotHolder
from ..console.health import DIGEST_FAILED_KEY, clear_digest_failed, mark_digest_failed
from ..db import DB
from ..reasons import display_reason, pick_reason
from .digest_render import (ANSWER_LABEL, DigestContent, DigestPick, build_confirmation, build_digest,
                            closed_text, escaped_len)
from .schedule import TZ
from .identity import has_flag
from .store import FeedbackStore, kv_get, kv_set, save_answer

log = logging.getLogger(__name__)

LAUNCH_KEY = "digest_launch_at"
NONCE_WINDOW_S = 120          # well inside Discord's "past few minutes" for enforce_nonce
HISTORY_MARGIN_S = 120        # history is read from a little before the epoch's first send
REFUSAL_RETRY_S = 3600        # a fixable refusal (permission, channel, ban) is retried hourly
OVERDUE_S = 3600              # M6.1: posted within the hour of the run finishing
GIVE_UP_S = 24 * 3600         # a digest still `posting` a day after its claim is `failed`
UNKNOWN_CHANNEL = 10003
UNKNOWN_MESSAGE = 10008
MACHINE_KEY = "plex_machine_id"
FULL_CHECK_KEY = "digest_status_full_at"
FULL_CHECK_S = 86400           # the daily full listing: catches late finds and titles removed since
MASS_MISS_HOLD_S = 86400       # most links missing at once: removal waits a day (see status_check)
MOVIE_ROLES, SHOW_ROLES = ("movies", "anime_movies"), ("tv", "anime")
EDITS_GIVE_UP_S = 30 * 86400    # an edit failing continuously this long stops (status edits have no age limit)
EDIT_ALERT_S = 15 * 60         # an edit failing this long is visible on /healthz
EDIT_EVERY_S = 60             # at most one edit per digest per minute (M6.11: within 5 min)
UNSAVED = "Sorry, that didn't save. Please try again in a minute."
NOT_THIS = "That control isn't active any more."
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


# --- T20: answers, edits and closing --------------------------------------------------------------

class _Answers:
    """Mixed into DigestService (kept apart for reading)."""

    def _linked_plex(self, discord_id: str) -> int | None:
        """The Plex account of a linked Discord user, or None (unlinked, or flagged as "not me")."""
        row = self.db.conn.execute("SELECT plex_user_id, flagged FROM identity WHERE discord_user_id = ?",
                                   (discord_id,)).fetchone()
        return row["plex_user_id"] if row and not has_flag(row["flagged"], "not_me") else None

    def _pick(self, digest_id: int, rec_id: int) -> sqlite3.Row | None:
        return self.db.conn.execute(
            "SELECT d.state, d.closes_at, rec.title, rec.media_type, rec.tmdb_id FROM digest d"
            " JOIN digest_pick dp ON dp.digest_id = d.id JOIN recommendation rec ON rec.id = dp.rec_id"
            " WHERE d.id = ? AND dp.rec_id = ?", (digest_id, rec_id)).fetchone()

    async def handle_select(self, interaction: discord.Interaction, rest: str) -> None:
        """The post's "Your take…" select: a private confirmation, never a channel message."""
        await interaction.response.defer(ephemeral=True, thinking=True)   # first: within 3 s
        values = (interaction.data or {}).get("values") or []
        await self._answer(interaction, rest, values[0] if values else "", edit=False)

    async def handle_change(self, interaction: discord.Interaction, rest: str) -> None:
        """A change button on the private confirmation: edits that confirmation in place."""
        await interaction.response.defer()                                  # an update of the ephemeral message
        did, _, answer = rest.rpartition(":")
        await self._answer(interaction, did, answer, edit=True)

    async def _answer(self, interaction: discord.Interaction, rest: str, answer: str, *, edit: bool) -> None:
        m = re.fullmatch(r"([0-9]{1,18}):([0-9]{1,18})", rest)
        if not m or answer not in ANSWER_LABEL:
            await self._say(interaction, NOT_THIS, edit=edit)
            return
        digest_id, rec_id = int(m.group(1)), int(m.group(2))
        pick = await asyncio.to_thread(self._pick, digest_id, rec_id)
        if pick is None or pick["state"] not in ("posting", "posted", "closed"):
            if pick is not None:
                log.info("digest %s: an answer on a %s digest wasn't stored", digest_id, pick["state"])
            await self._say(interaction, NOT_THIS, edit=edit)
            return
        now = self.clock()
        closes_on = dt.datetime.fromtimestamp(pick["closes_at"], TZ).date()
        if pick["state"] == "closed" or now >= pick["closes_at"]:            # M6.12: not stored
            await self._say(interaction, closed_text(closes_on), edit=edit)
            return
        discord_id = str(interaction.user.id)
        plex = await asyncio.to_thread(self._linked_plex, discord_id)

        stored = {"ok": None}

        def write(c: sqlite3.Connection) -> None:          # idempotent: safe to replay from the retry queue
            # re-checked inside the transaction: the digest may have closed since the click was read,
            # and frozen counts must stay frozen (a replay after closing is skipped)
            open_ = c.execute("SELECT 1 FROM digest WHERE id = ? AND state IN ('posting', 'posted') AND closes_at > ?",
                              (digest_id, now)).fetchone()
            stored["ok"] = bool(open_)
            if not open_:
                self.late_answers_skipped += 1           # counted: the viewer may have been confirmed (queued)
                log.warning("digest %s: an answer arriving after closing wasn't stored", digest_id)
                return
            save_answer(c, source="digest", ref_id=digest_id, rec_id=rec_id, discord_user_id=discord_id,
                        plex_user_id=plex, answer=answer, now=now, media_type=pick["media_type"],
                        tmdb_id=pick["tmdb_id"])
            c.execute("UPDATE digest SET dirty = dirty + 1 WHERE id = ?", (digest_id,))
        res = await asyncio.to_thread(self.store.save_or_queue, f"digest answer {digest_id}:{rec_id}", write)
        if not res.saved:
            await interaction.followup.send(UNSAVED, ephemeral=True)
            return
        if res.written and stored["ok"] is False:            # it closed between the check and the write
            await self._say(interaction, closed_text(closes_on), edit=edit)
            return
        view = build_confirmation(digest_id, rec_id, pick["title"], answer, closes_on, linked=plex is not None)
        if edit:
            await interaction.edit_original_response(view=view)
        else:
            await interaction.followup.send(view=view, ephemeral=True)

    async def _say(self, interaction: discord.Interaction, text: str, *, edit: bool) -> None:
        if edit:
            await interaction.edit_original_response(view=_text_view(text))
        else:
            await interaction.followup.send(text, ephemeral=True)

    # --- the edit loop ------------------------------------------------------------------------------
    def _close_due(self, now: float) -> int:
        """Close digests whose time has come: state `closed` and dirty, so the edit removes the controls.
        Read first: no write lock unless something is due (the engine may hold it on a Monday)."""
        if not self.db.conn.execute("SELECT 1 FROM digest WHERE state = 'posted' AND closes_at <= ? LIMIT 1",
                                    (now,)).fetchone():
            return 0
        return self.store.write_now(lambda c: c.execute(
            "UPDATE digest SET state = 'closed', dirty = dirty + 1 WHERE state = 'posted' AND closes_at <= ?",
            (now,)).rowcount)

    def _due_edits(self, now: float) -> list[sqlite3.Row]:
        return self.db.conn.execute(
            "SELECT * FROM digest WHERE state IN ('posted', 'closed') AND dirty > 0 AND message_id IS NOT NULL"
            " AND (last_edit_at IS NULL OR last_edit_at <= ?) AND (retry_after IS NULL OR retry_after <= ?)"
            " AND (error IS NULL OR error NOT LIKE 'edits stopped:%')"      # stopped is terminal (T20 review)
            " ORDER BY id", (now - EDIT_EVERY_S, now)).fetchall()

    def _edited(self, digest_id: int, seen: int, now: float) -> None:
        """After a successful edit: clean only if nothing changed meanwhile (`dirty` counts changes, so an
        answer during the edit leaves it dirty, and a crash before this keeps it dirty)."""
        self.store.write_now(lambda c: c.execute(
            "UPDATE digest SET dirty = CASE WHEN dirty = ? THEN 0 ELSE dirty END, last_edit_at = ?,"
            " edit_failed_at = NULL, retry_after = NULL, error = NULL WHERE id = ?", (seen, now, digest_id)))

    def _edit_failed(self, d: sqlite3.Row, now: float, what: str, *, refused: bool) -> None:
        """Still owed: retried a minute later (unknown outcomes) or hourly (refusals). `edit_failed_at`
        makes a lasting failure visible on /healthz; after EDITS_GIVE_UP_S of *continuous* failure it
        stops (measured from the first failure, not from closing: old digests get status edits too)."""
        if d["edit_failed_at"] is not None and now - d["edit_failed_at"] > EDITS_GIVE_UP_S:
            self._edits_stopped(d, f"edits gave up after 30 days of failing ({what})")
            return
        self.store.write_now(lambda c: c.execute(
            "UPDATE digest SET last_edit_at = ?, edit_failed_at = COALESCE(edit_failed_at, ?), error = ?,"
            " retry_after = ? WHERE id = ?", (now, now, f"edit failed: {what}",
                                              now + REFUSAL_RETRY_S if refused else None, d["id"])))

    def _edits_stopped(self, d: sqlite3.Row, reason: str) -> None:
        """A terminal edit failure: recorded and reported once; the digest is never edited again (later
        answers or status changes don't retry it), and no alert lasts."""
        now = self.clock()
        reason = f"edits stopped: {reason}"

        def write(c: sqlite3.Connection) -> None:
            c.execute("UPDATE digest SET dirty = 0, edit_failed_at = NULL, retry_after = NULL, error = ? WHERE id = ?",
                      (reason, d["id"]))
            c.execute("INSERT INTO run_followup (run_id, kind, status, detail, at) VALUES (?, 'digest', 'edits_stopped',"
                      " ?, ?) ON CONFLICT (run_id, kind) DO UPDATE SET status = excluded.status, detail = excluded.detail,"
                      " at = excluded.at", (d["run_id"], reason, now))
        self.store.write_now(write)
        self._append_report(d["run_id"], f"Digest {reason}")      # "Digest edits stopped: <why>"

    async def edit_pass(self) -> int:
        """Apply due edits (counts, closing; T21 adds statuses). Returns how many were edited."""
        now = self.clock()
        await asyncio.to_thread(self._close_due, now)
        client = self.holder.ready_client()
        if client is None:
            return 0
        done = 0
        for d in await asyncio.to_thread(self._due_edits, now):
            seen = d["dirty"]                       # read before the content: later answers count as new
            try:
                content = await asyncio.to_thread(self.content, d["id"])
                view = build_digest(content)
                msg = client.get_partial_messageable(int(d["channel_id"])).get_partial_message(int(d["message_id"]))
                await msg.edit(view=view, allowed_mentions=discord.AllowedMentions.none())
            except Exception as e:  # noqa: BLE001 - classified; one digest never stalls the others
                what = f"{type(e).__name__}" + (f" {e.status}" if isinstance(e, discord.HTTPException) else "")
                if isinstance(e, discord.NotFound) and getattr(e, "code", None) == UNKNOWN_MESSAGE:
                    await asyncio.to_thread(self._mark_deleted, d["id"], d["run_id"])   # deleted: never repost
                    continue
                kind = _classify(e, repeat=False)
                if kind == "malformed":             # it won't get better by retrying
                    await asyncio.to_thread(self._edits_stopped, d, f"edit rejected ({what})")
                else:
                    await asyncio.to_thread(self._edit_failed, d, now, what, refused=kind == "refused")
                log.warning("digest %s edit failed (%s, %s)", d["id"], what, kind)
                continue
            await asyncio.to_thread(self._edited, d["id"], seen, now)
            done += 1
        return done

    def _mark_deleted(self, digest_id: int, run_id: int) -> None:
        now = self.clock()

        def write(c: sqlite3.Connection) -> bool:
            if c.execute("UPDATE digest SET state = 'deleted', dirty = 0, error = 'the post was deleted'"
                         " WHERE id = ? AND state IN ('posted', 'closed')", (digest_id,)).rowcount == 0:
                return False
            c.execute("INSERT INTO run_followup (run_id, kind, status, detail, at) VALUES (?, 'digest', 'deleted', ?, ?)"
                      " ON CONFLICT (run_id, kind) DO UPDATE SET status = excluded.status, detail = excluded.detail,"
                      " at = excluded.at", (run_id, "the post was deleted; not reposted", now))
            return True
        if self.store.write_now(write):
            self._append_report(run_id, "Digest deleted: the post was deleted; not reposted")


def _text_view(text: str) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.TextDisplay(text))
    return view


class _Status:
    """T21 (M6.7), every 15 min:
    - Picks not yet settled (`coming`, `removed`, `not_coming`) are matched by TMDB id against Plex's
      newest items (the full listing once a day), for as long as the engine can still change them
      (`follow_s`: past the download grace period and the digest's closing): found → `playable` with
      its ratingKey ("Watch on Plex"); a `coming` pick whose rec is `failed_download` → `not_coming`
      ("Not coming after all"). A re-added title or a late download turns playable again.
    - Playable picks are checked by ratingKey with no time limit (never a broken link): a key Plex
      no longer has on two passes in a row (a glitch can't remove links) → `removed` ("No longer on
      Plex"), unless the title is found again under a new key, which the link follows.
    - The server's machineIdentifier is re-read daily; if it changed (a reinstall), every digest with
      a playable pick is re-edited.
    Each change marks the digest dirty; the edit loop applies it (closed digests too: counts stay frozen)."""

    def follow_s(self) -> float:
        return max(self.cfg.discord.digest_close_days + 30, self.cfg.lifecycle.download_grace_days + 14) * 86400.0

    def _unsettled(self, now: float) -> list[sqlite3.Row]:
        return self.db.conn.execute(
            "SELECT dp.digest_id, dp.rec_id, dp.status, dp.rating_key, rec.media_type, rec.tmdb_id,"
            " rec.status AS rec_status FROM digest_pick dp JOIN digest d ON d.id = dp.digest_id"
            " JOIN recommendation rec ON rec.id = dp.rec_id WHERE d.state IN ('posted', 'closed')"
            " AND d.posted_at >= ? AND dp.status IN ('coming', 'removed', 'not_coming')",
            (now - self.follow_s(),)).fetchall()

    def _playable(self) -> list[sqlite3.Row]:
        return self.db.conn.execute(
            "SELECT dp.digest_id, dp.rec_id, dp.rating_key, dp.missing_since, rec.media_type, rec.tmdb_id"
            " FROM digest_pick dp JOIN digest d ON d.id = dp.digest_id JOIN recommendation rec ON rec.id = dp.rec_id"
            " WHERE d.state IN ('posted', 'closed') AND dp.status = 'playable'"
            " AND (d.error IS NULL OR d.error NOT LIKE 'edits stopped:%')").fetchall()

    def _listings(self, full: bool) -> dict[tuple[str, int], str]:
        """{(media_type, tmdb_id): ratingKey} from the movie and show sections; duplicates keep the newest."""
        found: dict[tuple[str, int], tuple[float, str]] = {}
        for section, role in self.cfg.plex_sections.items():
            mt = "movie" if role in MOVIE_ROLES else "tv" if role in SHOW_ROLES else None
            if mt is None:
                continue
            for it in (self.plex.section_items(section) if full else self.plex.recently_added(section)):
                tmdb = external_ids(it).get("tmdb")
                if tmdb and tmdb.isdigit() and it.get("ratingKey"):
                    added = float(it.get("addedAt") or 0)
                    key = (mt, int(tmdb))
                    if key not in found or added > found[key][0]:
                        found[key] = (added, str(it["ratingKey"]))
        return {k: v[1] for k, v in found.items()}

    def _machine(self, refresh: bool) -> tuple[str | None, list[int]]:
        """(a new machineIdentifier to store, digests to re-edit). Read when none is cached or `refresh`;
        the caller stores it in the same transaction as the re-edit marks, so a failure in between
        can't lose them."""
        current = kv_get(self.db.conn, MACHINE_KEY)
        if current is not None and not refresh:
            return None, []
        machine = self.plex.identity()
        if not (isinstance(machine, str) and re.fullmatch(r"[0-9a-f]{40}", machine)):
            log.warning("digest status: Plex /identity gave an unexpected machineIdentifier; links unchanged")
            return None, []
        if machine == current:
            return None, []
        redo = [] if current is None else [r[0] for r in self.db.conn.execute(
            "SELECT DISTINCT digest_id FROM digest_pick WHERE status = 'playable'")]
        return machine, redo

    def status_check(self, now: float) -> dict[str, int]:
        """One status pass (a worker thread: Plex calls are blocking). Returns counts of changes."""
        out = {"playable": 0, "not_coming": 0, "removed": 0}
        unsettled, playable = self._unsettled(now), self._playable()
        if self.plex is None or not (unsettled or playable):
            return out
        last_full = float(kv_get(self.db.conn, FULL_CHECK_KEY) or 0)
        full = now - last_full >= FULL_CHECK_S
        new_machine, redo = self._machine(refresh=full)
        found = self._listings(full) if unsettled or playable else {}
        keys = [p["rating_key"] for p in playable if p["rating_key"]]
        alive = self.plex.existing_keys(keys) if playable else set()
        gone = [p for p in playable if p["rating_key"] not in alive and (p["media_type"], p["tmdb_id"]) not in found]
        # most links "missing" at once may be a Plex failure, not a deletion spree: still recorded, but
        # removed only after MASS_MISS_HOLD_S (a glitch shorter than that removes nothing; a real mass
        # deletion clears within a day instead of holding dead links for weeks)
        suspicious = len(playable) >= 3 and len(gone) > len(playable) // 2
        if suspicious:
            log.warning("digest status: %d of %d playable titles look missing at once; removal held for 24 h",
                        len(gone), len(playable))
        changes: list[tuple[int, int, str, str | None]] = []
        missing: list[tuple[int, int, float | None]] = []           # (digest, rec, missing_since or None = clear)
        for p in unsettled:
            key = (p["media_type"], p["tmdb_id"])
            if key in found:
                changes.append((p["digest_id"], p["rec_id"], "playable", found[key]))
            elif p["status"] == "coming" and p["rec_status"] == "failed_download":
                changes.append((p["digest_id"], p["rec_id"], "not_coming", None))
        for p in playable:
            key = (p["media_type"], p["tmdb_id"])
            if key in found and found[key] != p["rating_key"]:      # re-added under a new key: follow it
                changes.append((p["digest_id"], p["rec_id"], "playable", found[key]))
            elif p["rating_key"] in alive or key in found:
                if p["missing_since"] is not None:
                    missing.append((p["digest_id"], p["rec_id"], None))
            elif p["missing_since"] is None:
                missing.append((p["digest_id"], p["rec_id"], now))   # first miss: confirm on the next pass
            elif not suspicious or now - p["missing_since"] >= MASS_MISS_HOLD_S:
                changes.append((p["digest_id"], p["rec_id"], "removed", None))

        def write(c: sqlite3.Connection) -> None:
            for did, rid, status, rk in changes:
                c.execute("UPDATE digest_pick SET status = ?, rating_key = ?, missing_since = NULL"
                          " WHERE digest_id = ? AND rec_id = ?", (status, rk, did, rid))
            for did, rid, since in missing:
                c.execute("UPDATE digest_pick SET missing_since = ? WHERE digest_id = ? AND rec_id = ?", (since, did, rid))
            for did in {ch[0] for ch in changes} | set(redo):
                c.execute("UPDATE digest SET dirty = dirty + 1 WHERE id = ? AND state IN ('posted', 'closed')", (did,))
            if full:
                kv_set(c, FULL_CHECK_KEY, str(now))
            if new_machine:
                kv_set(c, MACHINE_KEY, new_machine)
        if changes or missing or redo or full or new_machine:       # nothing new: no write transaction
            self.store.write_now(write)
        for _, _, status, _ in changes:
            out[status] = out.get(status, 0) + 1
        return out

    async def status_pass(self) -> dict[str, int]:
        out = await asyncio.to_thread(self.status_check, self.clock())
        if any(out.values()):
            log.info("digest status: %s", out)
        return out


class DigestService(_Answers, _Status):
    def __init__(self, *, db: DB, store: FeedbackStore, cfg: Config, holder: BotHolder,
                 clock: Callable[[], float] = time.time, plex=None):
        self.db, self.store, self.cfg, self.holder, self.clock = db, store, cfg, holder, clock
        self.plex = plex                          # clients.plex.Plex, for the playable status (T21)
        self.late_answers_skipped = 0             # answers replayed after closing (the counts stay frozen)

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
        machine = kv_get(self.db.conn, MACHINE_KEY)
        picks = []
        for p in self.db.conn.execute(
                "SELECT dp.*, rec.lane, rec.title, rec.year, rec.score, rec.status AS rec_status, rec.kind"
                " FROM digest_pick dp JOIN recommendation rec ON rec.id = dp.rec_id WHERE dp.digest_id = ?"
                " ORDER BY dp.position", (digest_id,)):
            counts = {r[0]: r[1] for r in self.db.conn.execute(
                "SELECT answer, COUNT(*) FROM feedback WHERE source = 'digest' AND ref_id = ? AND rec_id = ?"
                " GROUP BY answer", (digest_id, p["rec_id"]))}
            status = {"coming": "on_its_way", "playable": "playable", "not_coming": "not_coming",
                      "removed": "removed"}.get(p["status"], "on_its_way")
            plex = (machine, p["rating_key"]) if status == "playable" and machine and p["rating_key"] else None
            picks.append(DigestPick(rec_id=p["rec_id"], lane=p["lane"], title=p["title"] or "?", year=p["year"],
                                    score=p["score"], reason=p["reason"] or "", status=status, plex=plex,
                                    counts=counts, resurfaced=p["kind"] == "resurfaced"))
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
        """Insert the digest and its picks in one transaction; None if another poster got there first.
        A pick swapped in its own run (no release found when added) was never coming: left out."""
        from ..swap import swapped_sql
        recs = self.db.conn.execute(
            "SELECT r.id, r.status, r.reason, r.kind, p.plex_rating_key FROM recommendation r"
            f" LEFT JOIN resurface_pick p ON p.rec_id = r.id WHERE r.run_id = ? AND NOT {swapped_sql('r')}"
            " ORDER BY r.score DESC, r.id",
            (run["id"],)).fetchall()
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
                if r["kind"] == "resurfaced" and r["plex_rating_key"]:   # R5.4: Watch on Plex from the first post
                    c.execute("INSERT INTO digest_pick (digest_id, rec_id, position, status, reason, rating_key)"
                              " VALUES (?, ?, ?, 'playable', ?, ?)", (did, r["id"], pos, reasons[r["id"]],
                                                                      r["plex_rating_key"]))
                    continue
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
                # dirty is kept: answers stored while it was `posting` (its post already live) get an edit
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
        stuck = c.execute("SELECT run_id, error FROM digest WHERE state IN ('posted', 'closed') AND dirty > 0"
                          " AND edit_failed_at IS NOT NULL AND edit_failed_at < ? ORDER BY run_id LIMIT 1",
                          (now - EDIT_ALERT_S,)).fetchone()
        if stuck:
            return f"run {stuck[0]}: {stuck[1]}"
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
