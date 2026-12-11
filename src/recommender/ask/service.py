"""The ask service: questions by DM and `/ask`, answers, and the answer's buttons (plan §2.3, spec A1, A2, A7, A9.4).

- `on_dm(message)` / `on_slash(interaction, question)`: the first call is always the reply (`ask.enabled` off or a
  question over 500 characters get their one line and no row; everything else gets the acknowledgement first, K5).
  Then, off the event loop: guild membership (DMs), the access list, the asker's link, the rate limits and the
  model-call cap in one claim (`claim_question`), the answer (`build_answer`) under the question's deadline, and one
  transaction that finishes the question (compare-and-set: a late answer is discarded, A7.5) with its title set.
  The acknowledgement is always edited into the outcome, also when the DB is busy or a step fails: a DM stays one
  message, and `/ask` replies are all ephemeral.
- The model's concurrency slots are taken around each model call (`AskModel`), so a lookup never waits behind
  model questions (A7.4). Past the daily cap a question still gets its no-model answer, finished and saved like any
  other (its row keeps `error = 'capped'`).
- `on_component(interaction, rest)`: `ak:<ask_id>:<action>[:<arg>]`. Every click is answered within 3 s and checked:
  only the asker (A6.4), switches read at click time (A9.4), expiry (A6.10; Wrong? stays open 7 days). Try again is
  a new question through the same claim (it counts toward the limits). Select/Confirm/Cancel are the request flow
  (T11).
- Replies never go through the post-watch DM service: no allowlist, quiet hours or cap apply (A1.6).
- Logs carry kinds, ask ids and status codes only: never question text or Discord/Plex/Seerr ids.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import time
from typing import Any, Awaitable, Callable

import discord

from . import render, texts
from . import store as st
from .answer import SEERR_MIN_S, Answer, Deps, Row, _Meter, build_answer
from .people import Asker, Membership, People, allowed
from .router import MAX_CHARS, Routed, clean, route
from .status import Quota, TitleStatus, title_status

log = logging.getLogger(__name__)

WRONG_DAYS = 7
CLICK_BUSY_MS = 1000                  # a click's write waits at most this long for the DB (the reply came first)
QUESTION_KINDS = {"help", "off_topic", "other_person", "recommend", "list", "status", "request", "my_requests",
                  "pointer", "discuss"}
Edit = Callable[[discord.ui.LayoutView], Awaitable[Any]]


SELECT_AGAIN = "Nothing was requested; select the titles again in a minute."
LINK_CHANGED = "Couldn't request: your account link changed since the answer. Ask again."


def _picks(values: list[str]) -> list[tuple[str, int]]:
    """Select values "m<tmdb>" / "t<tmdb>"; anything else is dropped (a forged value can't name a title)."""
    out: list[tuple[str, int]] = []
    for v in values:
        if isinstance(v, str) and re.fullmatch(r"[mt][0-9]{1,19}", v):
            k = ("movie" if v[0] == "m" else "tv", int(v[1:]))
            if k not in out:
                out.append(k)
    return out


def chicago_today() -> dt.date:
    from ..feedback.schedule import TZ
    return dt.datetime.now(TZ).date()


def _hhmm(ts: float) -> str:
    from ..feedback.schedule import TZ
    return dt.datetime.fromtimestamp(ts, TZ).strftime("%H:%M")


class AskService:
    def __init__(self, *, db: Any, store: Any, cfg: Any, people: People, deps: Deps,
                 membership: Membership | None, model_on: bool, names: Callable[[], list[str]],
                 clock: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic,
                 today: Callable[[], dt.date] = chicago_today):
        self.db, self.store, self.cfg = db, store, cfg
        self.people, self.deps, self.membership = people, deps, membership
        self.model_on, self.names = model_on, names
        self.clock, self.mono, self.today = clock, mono, today

    @property
    def ask(self):
        return self.cfg.ask

    def limits(self) -> st.Limits:
        a = self.ask
        return st.Limits(a.per_10min, a.per_day, a.owner_per_day, a.model_calls_per_day)

    # --- entry points -------------------------------------------------------------------------------------
    async def on_dm(self, message: discord.Message) -> None:
        text = clean(message.content or "")
        if not self.ask.enabled:
            await message.channel.send(view=render.text_view(texts.OFF))
            return
        if len(text) > MAX_CHARS:
            await message.channel.send(view=render.text_view(texts.TOO_LONG))
            return
        ack = await message.channel.send(view=render.ack_view())        # the first network call after the checks

        async def edit(view: discord.ui.LayoutView) -> None:
            await ack.edit(view=view)

        async def extra(view: discord.ui.LayoutView) -> None:
            await message.channel.send(view=view)
        await self.question(str(message.author.id), str(message.author), "dm", text, edit, member_check=True,
                            channel_id=str(ack.channel.id), message_id=str(ack.id), extra=extra)

    async def on_slash(self, interaction: discord.Interaction, question: str) -> None:
        text = clean(question or "")
        if not self.ask.enabled:
            await interaction.response.send_message(view=render.text_view(texts.OFF), ephemeral=True)
            return
        if len(text) > MAX_CHARS:
            await interaction.response.send_message(view=render.text_view(texts.TOO_LONG), ephemeral=True)
            return
        await interaction.response.send_message(view=render.ack_view(), ephemeral=True)

        async def edit(view: discord.ui.LayoutView) -> None:
            await interaction.edit_original_response(view=view)

        async def extra(view: discord.ui.LayoutView) -> None:
            await interaction.followup.send(view=view, ephemeral=True)
        await self.question(str(interaction.user.id), str(interaction.user), "slash", text, edit, member_check=False,
                            extra=extra)

    # --- one question -------------------------------------------------------------------------------------
    async def question(self, uid: str, name: str | None, via: str, text: str, edit: Edit, *, member_check: bool,
                       channel_id: str | None = None, message_id: str | None = None,
                       retry_of: int | None = None, extra: Edit | None = None) -> int | None:
        """Never raises after the acknowledgement: any failure is edited into it (FAILED, with Try again once a
        question row exists)."""
        state: dict[str, Any] = {"ask_id": None}
        try:
            return await self._question(uid, name, via, text, edit, member_check, channel_id, message_id, retry_of,
                                        state, extra)
        except Exception as e:                         # noqa: BLE001 - DB busy, Seerr/Discord errors: one line
            log.warning("ask %s: question failed (%s)", state["ask_id"] or "-", type(e).__name__)
            try:
                await edit(render.text_view(texts.FAILED, state["ask_id"], retry=state["ask_id"] is not None))
            except Exception as e2:                    # noqa: BLE001 - e.g. the interaction token expired
                log.warning("ask: couldn't show the failure (%s)", type(e2).__name__)
            return state["ask_id"]

    async def _question(self, uid: str, name: str | None, via: str, text: str, edit: Edit, member_check: bool,
                        channel_id: str | None, message_id: str | None, retry_of: int | None,
                        state: dict[str, Any], extra: Edit | None = None) -> int | None:
        started = self.mono()
        deadline = started + float(self.ask.timeout_s)
        now = self.clock()
        if member_check and self.membership is not None and not await self.membership.is_member(uid):
            await asyncio.to_thread(self.store.write_now, lambda c: st.record_refusal(
                c, outcome="not_member", discord_user_id=uid, via=via, now=now))
            await edit(render.text_view(texts.NOT_MEMBER))
            return None
        if not allowed(self.ask.allow_discord_ids, uid):
            await asyncio.to_thread(self.store.write_now, lambda c: st.record_refusal(
                c, outcome="not_allowed", discord_user_id=uid, via=via, now=now))
            await edit(render.text_view(texts.NOT_AVAILABLE))
            return None
        asker = await asyncio.to_thread(self.people.asker, uid, name)
        names = await asyncio.to_thread(self.names)    # may read SQLite: never on the event loop
        routed = route(text, names)
        # a router lookup can fall through to the model: reserve for it too (T8 review)
        needs_model = self.model_on and (routed is None or routed.kind in ("status", "request"))
        claim = await asyncio.to_thread(self.store.write_now, lambda c: st.claim_question(
            c, discord_user_id=uid, via=via, question=text, now=now, limits=self.limits(), needs_model=needs_model,
            is_owner=asker.is_owner, discord_name=name, plex_user_id=asker.plex_user_id, retry_of=retry_of))
        state["ask_id"] = claim.ask_id
        if claim.outcome == "limited":
            line = texts.LIMITED_TOMORROW if claim.daily else texts.LIMITED_AT.format(at=_hhmm(claim.retry_at or now))
            # a limited Try again keeps the original question's button, so it can be retried later
            await edit(render.text_view(line, retry_of, retry=retry_of is not None))
            return claim.ask_id
        model_state = "capped" if claim.outcome == "capped" else ("ok" if self.model_on else "off")
        hint_due = asker.state in ("unlinked", "flagged") and await asyncio.to_thread(
            lambda: st.link_hint_due(self.db.conn, uid, now))         # the worker thread's own connection
        ans = await self._answer(text, routed, asker, deadline, model_state, hint_due)
        answer_ms = int((self.mono() - started) * 1000)
        if ans.kind == "discuss" or (ans.kind in QUESTION_KINDS and (routed is None or routed.open)):
            kind = ans.kind                            # the model read it; any discuss answer is recorded as one
                                                       # (its share guard and KD numbers go by kind)
        else:
            kind = routed.kind if routed is not None else None
        if not ans.wrong and kind in ("list", "recommend", "status", "request", "discuss"):
            kind = ans.kind                            # no Wrong? button (not found, no answer, …): not in K4's base
        finished = await asyncio.to_thread(self.store.write_now, lambda c: self._finish(
            c, claim.ask_id, ans, kind, answer_ms, channel_id, message_id, hint_due))
        if not finished:                               # finished elsewhere (a stale sweep): this answer is too late
            log.info("ask %d: answer came after the question was closed; discarded", claim.ask_id)
            await edit(render.text_view(texts.NO_MODEL, claim.ask_id, retry=True))
            return claim.ask_id
        await edit(render.answer_view(ans, claim.ask_id, self.today(), share=via == "slash"))
        if ans.preselect is not None and extra is not None:
            try:
                await self.preselected(claim.ask_id, asker, ans, extra)
            except Exception as e:                     # noqa: BLE001 - the answer stays; its select still works
                log.warning("ask %d: straight-to-confirm failed (%s)", claim.ask_id, type(e).__name__)
        return claim.ask_id

    async def _answer(self, text: str, routed: Routed | None, asker: Asker, deadline: float, model_state: str,
                      hint_due: bool) -> Answer:
        meter = _Meter()                               # outside the try: calls made before a failure still count
        try:
            # the builder gives Seerr a few seconds past the deadline (answer.SEERR_MIN_S): allow them here too
            async with asyncio.timeout(max(0.1, deadline - self.mono()) + SEERR_MIN_S + 1):
                return await asyncio.to_thread(build_answer, text, routed, asker, self.deps, deadline=deadline,
                                               model_state=model_state, link_hint_due=hint_due, meter=meter)
        except TimeoutError:
            return meter.stamp(Answer("no_model", outcome="no_answer", text=texts.NO_MODEL, retry=True, wrong=False,
                                      error="timeout"))
        except Exception as e:                         # noqa: BLE001 - the asker gets a line, the log the type
            log.warning("ask: answer failed (%s)", type(e).__name__)
            return meter.stamp(Answer("failed", outcome="failed", text=texts.FAILED, retry=True, wrong=False,
                                      error=type(e).__name__))

    def _finish(self, c: Any, ask_id: int, ans: Answer, kind: str | None, answer_ms: int, channel_id: str | None,
                message_id: str | None, hint_due: bool) -> bool:
        """One transaction: finish (compare-and-set) and, only if it took, the title set and the link-hint mark.
        The controls expire `answer_minutes` after the answer is shown, not after the question arrived."""
        fields = dict(kind=kind, model_calls=ans.model_calls, model_ms=ans.model_ms or None, answer_ms=answer_ms,
                      model_label=ans.model_name, target_type=ans.target_key[0] if ans.target_key else None,
                      target_tmdb=ans.target_key[1] if ans.target_key else None, resolved=ans.model_resolved,
                      dropped=len(ans.dropped), dropped_names=ans.dropped or None, channel_id=channel_id,
                      message_id=message_id, expires_at=self.clock() + self.ask.answer_minutes * 60)
        if ans.rounds is not None:                     # ask-discuss (B6.2): the paragraph and the loop's counts
            fields.update(answer_text=ans.paragraph, rounds=ans.rounds, lookups=ans.lookups,
                          used_viewing=int(ans.used_viewing), wrapped=int(ans.wrapped), web_searches=len(ans.web))
        elif ans.web:                                  # a timeout or failure after web searches (the meter's records)
            fields["web_searches"] = len(ans.web)
        if ans.error:
            fields["error"] = ans.error
        if not st.finish_question(c, ask_id, ans.outcome, **fields):
            return False
        if ans.rows:
            st.save_titles(c, ask_id, ans.title_rows())
        if ans.web:
            st.save_web(c, ask_id, self.clock(), ans.web)
        if hint_due and texts.LINK_HINT in ans.lines:
            st.mark_link_hint(c, ask_id)
        return True

    async def preselected(self, ask_id: int, asker: Asker, ans: Answer, send: Edit) -> None:
        """"request X" with one requestable match: straight to the confirm step (A6.11), never filed from the
        message."""
        mt, tid = ans.preselect
        view = await asyncio.to_thread(self._confirm_view, ask_id, [(mt, tid)], asker.discord_user_id,
                                       asker.plex_user_id)
        await send(view)

    # --- the answer's buttons -------------------------------------------------------------------------------
    async def on_component(self, interaction: discord.Interaction, rest: str) -> None:
        parts = rest.split(":")
        try:
            ask_id = int(parts[0])
            action = parts[1]
        except (ValueError, IndexError):
            await interaction.response.send_message(texts.EXPIRED, ephemeral=True)
            return
        row = await asyncio.to_thread(self._question_row, ask_id)
        if row is None:
            await interaction.response.send_message(texts.EXPIRED, ephemeral=True)
            return
        if str(interaction.user.id) != row["discord_user_id"]:
            await interaction.response.send_message(texts.NOT_YOURS, ephemeral=True)
            return
        if not self.ask.enabled:
            await interaction.response.send_message(texts.OFF, ephemeral=True)
            return
        now = self.clock()
        if action == "wrong":
            await self._wrong(interaction, row, now)
            return
        # a question closed without an answer (finish failed, swept) has no expires_at: count from when it was asked
        expires = row["expires_at"] if row["expires_at"] is not None else row["at"] + self.ask.answer_minutes * 60
        if now > expires:
            await interaction.response.send_message(texts.EXPIRED, ephemeral=True)
            return
        if action == "retry":
            await self._retry(interaction, row)
            return
        if action == "share":
            await self._share(interaction, row)
            return
        await self.request_action(interaction, row, action, parts[2:])

    async def _share(self, interaction: discord.Interaction, row: dict) -> None:
        """Share to channel (A2.2b): a public copy of a `/ask` answer, once, posted with no mentions possible."""
        if row["via"] != "slash" or getattr(interaction, "channel", None) is None:
            await interaction.response.send_message(texts.SHARE_NO_CHANNEL, ephemeral=True)
            return
        if row["kind"] not in render.SHARE_KINDS:      # e.g. "my requests": never public, even from a forged click
            await interaction.response.send_message(texts.SHARE_NOT_THIS, ephemeral=True)
            return
        if row["kind"] == "discuss" and (row.get("used_viewing") or not row.get("answer_text")):
            # B6.4: a paragraph built on the asker's own viewing stays private (checked on the stored row, not the
            # button: a forged click gets the same answer); a pruned paragraph has nothing to share
            await interaction.response.send_message(texts.NOT_SHAREABLE_VIEWING if row.get("used_viewing")
                                                    else texts.SHARE_NOT_THIS, ephemeral=True)
            return
        perms = getattr(interaction, "app_permissions", None)
        if perms is not None and not (perms.send_messages_in_threads if isinstance(interaction.channel, discord.Thread)
                                      else perms.send_messages):
            await interaction.response.send_message(texts.SHARE_FORBIDDEN, ephemeral=True)
            return
        await interaction.response.defer()               # T21: a deferred update: the answer itself shows the result
        key = f"ask_shared:{row['id']}"

        def mark(c: Any) -> bool:
            if c.execute("SELECT 1 FROM kv WHERE key = ?", (key,)).fetchone():
                return False
            c.execute("INSERT INTO kv (key, value) VALUES (?, ?)", (key, str(self.clock())))
            return True
        try:
            first = await asyncio.to_thread(self.store.write_now, mark, CLICK_BUSY_MS)
        except Exception as e:                         # noqa: BLE001
            log.warning("ask %d: share not recorded (%s)", row["id"], type(e).__name__)
            await interaction.followup.send(texts.SHARE_FAILED, ephemeral=True)
            return
        if not first:
            if not await self._mark(interaction, row["id"], "share", texts.SHARED_LABEL):
                await interaction.followup.send(texts.SHARE_AGAIN, ephemeral=True)
            return
        rows = await asyncio.to_thread(lambda: st.titles(self.db.conn, row["id"]))
        name = getattr(interaction.user, "display_name", None) or str(interaction.user)
        view = render.share_view(name, row["question"], rows, kind=row["kind"], as_of=_hhmm(row["at"]),
                                 paragraph=row.get("answer_text"))
        try:
            await interaction.channel.send(view=view)    # the client's allowed_mentions is none: nobody is pinged
        except discord.Forbidden:
            await self._unshare(key, row["id"])
            await interaction.followup.send(texts.SHARE_FORBIDDEN, ephemeral=True)
            return
        except discord.HTTPException as e:             # Discord answered with an error: nothing was posted
            log.warning("ask %d: share not posted (HTTP %s)", row["id"], getattr(e, "status", "-"))
            await self._unshare(key, row["id"])
            await interaction.followup.send(texts.SHARE_FAILED, ephemeral=True)
            return
        except Exception as e:                         # noqa: BLE001 - e.g. a timeout: it may have been posted; keep the mark
            log.warning("ask %d: share outcome unknown (%s)", row["id"], type(e).__name__)
            await interaction.followup.send(texts.SHARE_UNSURE, ephemeral=True)
            return
        if not await self._mark(interaction, row["id"], "share", texts.SHARED_LABEL):
            await interaction.followup.send(texts.SHARE_DONE, ephemeral=True)

    async def _mark(self, interaction: discord.Interaction, ask_id: int, action: str, label: str) -> bool:
        """T21: turn the clicked button on the answer into a disabled `label`, editing the message in place. False
        (the caller then sends its old follow-up line) when the message can't be rebuilt or edited."""
        msg = getattr(interaction, "message", None)
        if msg is None:
            return False
        try:
            view = discord.ui.LayoutView.from_message(msg, timeout=None)
            if not render.restyle(view, f"ak:{ask_id}:{action}", label):
                return False
            # discord.py keeps the rebuilt view in its view store (one small view per click, never dispatched: the
            # ak: DynamicItems answer first). Accepted: clicks are rare and the console restarts with each deploy.
            await interaction.edit_original_response(view=view)
            return True
        except Exception as e:                         # noqa: BLE001 - the follow-up line still tells the asker
            log.warning("ask %d: %s button not updated (%s)", ask_id, action, type(e).__name__)
            return False

    async def _in_place(self, interaction: discord.Interaction, ask_id: int, view: discord.ui.LayoutView,
                        private: bool) -> None:
        """T21: the confirm message becomes `view` (results, or the cancel note); a follow-up if that edit fails."""
        try:
            await interaction.edit_original_response(view=view)
        except Exception as e:                         # noqa: BLE001 - never lose a result: send it as a message
            log.warning("ask %d: confirm message not edited (%s)", ask_id, type(e).__name__)
            await interaction.followup.send(view=view, ephemeral=private)

    async def _unshare(self, key: str, ask_id: int) -> None:
        try:
            await asyncio.to_thread(self.store.write_now,
                                    lambda c: c.execute("DELETE FROM kv WHERE key = ?", (key,)), CLICK_BUSY_MS)
        except Exception as e:                         # noqa: BLE001 - the asker still gets their line
            log.warning("ask %d: share mark not undone (%s)", ask_id, type(e).__name__)

    async def _wrong(self, interaction: discord.Interaction, row: dict, now: float) -> None:
        if now > row["at"] + WRONG_DAYS * 86400:
            await interaction.response.send_message(texts.EXPIRED, ephemeral=True)
            return
        await interaction.response.defer()               # answered first (the write may wait); T21: in place
        try:
            await asyncio.to_thread(self.store.write_now, lambda c: st.flag_wrong(c, row["id"], now), CLICK_BUSY_MS)
        except Exception as e:                         # noqa: BLE001 - DB busy: say so, the asker can try later
            log.warning("ask %d: Wrong? not saved (%s)", row["id"], type(e).__name__)
            await interaction.followup.send("Couldn't save that right now. Please try again in a few minutes.",
                                            ephemeral=True)
            return
        if not await self._mark(interaction, row["id"], "wrong", texts.FLAGGED_LABEL):
            await interaction.followup.send("Thanks: marked as wrong for the server owner to look at.", ephemeral=True)

    async def request_action(self, interaction: discord.Interaction, row: dict, action: str, args: list[str]) -> None:
        """Select → the confirm step; Confirm → re-check and file; Cancel. Each click is answered first (defer)."""
        if not self.ask.requests_enabled:
            await interaction.response.send_message(texts.REQUESTS_OFF, ephemeral=True)
            return
        private = row["via"] != "dm"                    # in DMs the confirm and results stay as messages (plan §2.3)
        if action == "sel":
            values = list((getattr(interaction, "data", None) or {}).get("values") or [])
            await interaction.response.defer(ephemeral=private, thinking=True)
            view = await asyncio.to_thread(self._confirm_view, row["id"], _picks(values), row["discord_user_id"],
                                           row["plex_user_id"])
            await interaction.followup.send(view=view, ephemeral=private)
            return
        try:
            confirm_id = int(args[0])
        except (IndexError, ValueError):
            await interaction.response.send_message(texts.EXPIRED, ephemeral=True)
            return
        if action == "no":
            await interaction.response.defer()           # answered first (the write may wait); T21: in place
            try:
                ok = await asyncio.to_thread(self.store.write_now,
                                             lambda c: st.cancel_confirm(c, confirm_id, row["id"]), CLICK_BUSY_MS)
                note = "Cancelled: nothing was requested." if ok else "That was already confirmed or cancelled."
            except Exception as e:                     # noqa: BLE001 - nothing is filed without Confirm anyway
                log.warning("ask %d: cancel not saved (%s)", row["id"], type(e).__name__)
                note = "Nothing was requested. (Couldn't save the cancel; the request expires on its own.)"
            await self._in_place(interaction, row["id"], render.text_view(note), private)
            return
        if action == "ok":
            await interaction.response.defer()           # T21: the confirm message becomes the results
            view = await asyncio.to_thread(self._confirm_and_file, row, confirm_id)
            await self._in_place(interaction, row["id"], view, private)
            return
        await interaction.response.send_message(texts.EXPIRED, ephemeral=True)

    # --- the request flow, in worker threads (plan §2.6) ------------------------------------------------------
    def _rows(self, ask_id: int, picks: list[tuple[str, int]]) -> list[Row]:
        stored = {(t["media_type"], t["tmdb_id"]): t for t in st.titles(self.db.conn, ask_id)}
        out = []
        for k in picks:
            t = stored.get(k)
            if t is None:
                continue
            seasons = tuple(json.loads(t["seasons"])) if t["seasons"] else ()
            out.append(Row(k[0], k[1], t["title"], t["year"], None, t["source"],
                           status=TitleStatus(t["status"], seasons=seasons, media_type=k[0]), shown=True,
                           requestable=bool(t["requestable"])))
        return out

    def _confirm_view(self, ask_id: int, picks: list[tuple[str, int]], uid: str,
                      answer_plex_id: int | None) -> discord.ui.LayoutView:
        """Open the confirm (only requestable titles of this answer, A3.8), with the quota read now (A6.7)."""
        asker = self.people.asker(uid, fresh=True)
        if asker.can_request and asker.plex_user_id != answer_plex_id:
            return render.text_view(LINK_CHANGED)
        if not asker.can_request:
            return render.text_view(texts.NO_SEERR if asker.state in ("no_seerr", "ambiguous_seerr")
                                    else texts.REQUESTS_UNAVAILABLE if asker.state == "seerr_unknown"
                                    else texts.LINK_HINT)
        cid = self.store.write_now(lambda c: st.open_confirm(c, ask_id, picks, self.clock()), CLICK_BUSY_MS)
        if cid is None:
            return render.text_view("Those titles can't be requested from this answer.")
        rows = self._rows(ask_id, picks)
        try:
            quota = Quota.from_seerr(self.deps.seerr.quota(asker.seerr_user_id))
        except Exception as e:                         # noqa: BLE001 - fail closed: no Confirm
            log.warning("ask %d: quota unreadable at select (%s)", ask_id, type(e).__name__)
            quota = None
        return render.confirm_view(ask_id, cid, rows, asker.seerr_name, quota)

    def _confirm_and_file(self, row: dict, confirm_id: int) -> discord.ui.LayoutView:
        """Confirm (A6.5): claim the confirm once, re-check switches, link, quota and every status, then file title
        by title as the asker, each with its audit row written before anything is sent."""
        ask_id = row["id"]
        if not self.store.write_now(lambda c: st.take_confirm(c, confirm_id, ask_id), CLICK_BUSY_MS):
            return render.text_view("That was already confirmed or cancelled.")
        conf = st.get_confirm(self.db.conn, confirm_id)
        if not (self.ask.enabled and self.ask.requests_enabled):
            return render.text_view(texts.REQUESTS_OFF)
        asker = self.people.asker(row["discord_user_id"], fresh=True)
        if not asker.can_request or asker.plex_user_id != row["plex_user_id"]:
            return render.text_view(texts.REQUESTS_UNAVAILABLE if asker.state == "seerr_unknown" else LINK_CHANGED)
        try:
            quota = Quota.from_seerr(self.deps.seerr.quota(asker.seerr_user_id))
        except Exception as e:                         # noqa: BLE001
            log.warning("ask %d: quota unreadable at confirm (%s)", ask_id, type(e).__name__)
            return render.text_view(f"{texts.QUOTA_DOWN} {SELECT_AGAIN}")
        rows = self._rows(ask_id, conf["titles"])
        today = self.today()
        results: list[tuple[Row, str, str | None]] = []
        to_file: list[Row] = []
        for r in rows:                                 # each title's status again: never requested twice
            confirmed = set(r.status.seasons) if r.status else set()
            try:
                fresh = title_status(self.deps.seerr.media(r.media_type, r.tmdb_id), r.media_type, today)
            except Exception as e:                     # noqa: BLE001 - unchecked: not filed
                log.warning("ask %d: status unreadable at confirm (%s)", ask_id, type(e).__name__)
                return render.text_view(f"{texts.SEERR_DOWN} {SELECT_AGAIN}")
            if r.media_type == "tv":
                # never more seasons than the asker confirmed: a season that aired, or was freed, since the confirm
                # step showed its count isn't added (A6.2, A6.9b)
                fresh = TitleStatus(fresh.status, fresh.available_seasons, fresh.aired_seasons,
                                    tuple(sorted(set(fresh.seasons) & confirmed)), fresh.rating_key, "tv")
            r.status = fresh
            if fresh.requestable:
                to_file.append(r)
            elif fresh.status == "blocked":
                results.append((r, "refused", "blocked"))
            elif fresh.status == "unknown":
                results.append((r, "skipped", "unchecked"))
            else:
                results.append((r, "skipped", "already_here"))
        movies = sum(r.cost[0] for r in to_file)
        seasons = sum(r.cost[1] for r in to_file)
        if not quota.fits(movies, seasons):
            return render.text_view("Your Seerr quota no longer covers that selection, so nothing was requested. "
                                    "Ask again to choose.")
        now = self.clock()
        for r, outcome, reason in list(results):       # skipped titles get their audit rows too
            self._audit(row, confirm_id, asker, r, now, outcome, reason)
        for r in to_file:
            results.append(self._file(row, confirm_id, asker, r, now))
        try:
            after = Quota.from_seerr(self.deps.seerr.quota(asker.seerr_user_id))
        except Exception:                              # noqa: BLE001 - the results matter more than the line
            after = None
        order = {r.key: i for i, r in enumerate(rows)}
        results.sort(key=lambda x: order.get(x[0].key, 0))
        return render.results_view(results, after)

    def _audit(self, row: dict, confirm_id: int, asker: Asker, r: Row, now: float, outcome: str,
               reason: str | None) -> None:
        def write(c: Any) -> None:
            rid = st.start_request(c, ask_id=row["id"], confirm_id=confirm_id, now=now,
                                   discord_user_id=asker.discord_user_id, plex_user_id=asker.plex_user_id,
                                   seerr_user_id=asker.seerr_user_id, media_type=r.media_type, tmdb_id=r.tmdb_id,
                                   title=r.title, year=r.year, seasons=None, source=r.source)
            if rid is not None:
                st.finish_request(c, rid, outcome, reason)
        try:
            self.store.write_now(write, CLICK_BUSY_MS)
        except Exception as e:                         # noqa: BLE001 - nothing was sent for a skipped title
            log.warning("ask %d: audit row for a skipped title not written (%s)", row["id"], type(e).__name__)

    def _file(self, row: dict, confirm_id: int, asker: Asker, r: Row, now: float) -> tuple[Row, str, str | None]:
        seasons = list(r.status.seasons) if r.media_type == "tv" else None
        try:
            rid = self.store.write_now(lambda c: st.start_request(
                c, ask_id=row["id"], confirm_id=confirm_id, now=now, discord_user_id=asker.discord_user_id,
                plex_user_id=asker.plex_user_id, seerr_user_id=asker.seerr_user_id, media_type=r.media_type,
                tmdb_id=r.tmdb_id, title=r.title, year=r.year, seasons=seasons, source=r.source), CLICK_BUSY_MS)
        except Exception as e:                         # noqa: BLE001 - no audit row: nothing is sent
            log.warning("ask %d: request not started (%s)", row["id"], type(e).__name__)
            return r, "failed", "db"
        if rid is None:
            return r, "skipped", "already_requested"
        out = self.deps.seerr.create_request(asker.seerr_user_id, r.media_type, r.tmdb_id, seasons)
        log.info("ask %d: request %s %s (HTTP %s)", row["id"], r.media_type, out.outcome, out.status or "-")
        res = self.store.save_or_queue(f"ask request {rid}", lambda c: st.finish_request(
            c, rid, out.outcome, out.reason, out.request_id))
        if res.queued:
            log.warning("ask %d: request outcome queued (the DB is busy)", row["id"])
        elif not res.written:
            log.error("ask %d: request outcome NOT saved (the row stays 'filing')", row["id"])
        if out.reason in ("user_unusable", "wrong_user", "permission"):
            self.seerr_problem(out.reason, asker.seerr_user_id)
        elif out.outcome in ("filed_approved", "filed_pending"):
            self.seerr_ok(asker.seerr_user_id)
        return r, out.outcome, out.reason

    def seerr_problem(self, reason: str, seerr_user_id: int) -> None:
        """A request couldn't be filed as the asker (401, a different requester, a permission refusal): the owner is
        told through /healthz, held 24 h from the last failure, or until that user files a request again at least 15
        minutes later (plan §2.9; G3: one alert per episode). Never raises: the confirm goes on."""
        from ..console.health import mark_ask_seerr
        now = self.clock()
        try:
            res = self.store.save_or_queue("ask seerr sticky", lambda c: mark_ask_seerr(c, reason, now, seerr_user_id))
            if not res.saved:
                log.error("ask: the Seerr problem couldn't be recorded for /healthz")
        except Exception as e:                         # noqa: BLE001
            log.error("ask: the Seerr problem couldn't be recorded for /healthz (%s)", type(e).__name__)

    def seerr_ok(self, seerr_user_id: int) -> None:
        """A request filed by this user. Queued like the mark, so the two apply in order; never raises."""
        from ..console.health import clear_ask_seerr
        now = self.clock()
        try:
            self.store.save_or_queue("ask seerr sticky clear", lambda c: clear_ask_seerr(c, seerr_user_id, now))
        except Exception as e:                         # noqa: BLE001
            log.warning("ask: the Seerr problem clear wasn't recorded (%s)", type(e).__name__)

    async def _retry(self, interaction: discord.Interaction, row: dict) -> None:
        text = row["question"]
        if not text:                                    # text pruned after 30 days
            await interaction.response.send_message(texts.EXPIRED, ephemeral=True)
            return
        await interaction.response.edit_message(view=render.ack_view())
        msg = getattr(interaction, "message", None) if row["via"] == "dm" else None   # /ask rows keep NULL ids

        async def edit(view: discord.ui.LayoutView) -> None:
            await interaction.edit_original_response(view=view)

        async def extra(view: discord.ui.LayoutView) -> None:
            await interaction.followup.send(view=view, ephemeral=row["via"] != "dm")   # a DM keeps its messages
        await self.question(row["discord_user_id"], row["discord_name"], row["via"], text, edit, extra=extra,
                            member_check=row["via"] == "dm", retry_of=row["id"],
                            channel_id=row["channel_id"] or (str(msg.channel.id) if msg is not None else None),
                            message_id=row["message_id"] or (str(msg.id) if msg is not None else None))

    def _question_row(self, ask_id: int) -> dict | None:
        return st.get_question(self.db.conn, ask_id)
