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
import logging
import time
from typing import Any, Awaitable, Callable

import discord

from . import render, texts
from . import store as st
from .answer import SEERR_MIN_S, Answer, Deps, build_answer
from .people import Asker, Membership, People, allowed
from .router import MAX_CHARS, Routed, clean, route

log = logging.getLogger(__name__)

WRONG_DAYS = 7
CLICK_BUSY_MS = 1000                  # a click's write waits at most this long for the DB (the reply came first)
QUESTION_KINDS = {"help", "off_topic", "other_person", "recommend", "list", "status", "request", "my_requests",
                  "pointer"}
Edit = Callable[[discord.ui.LayoutView], Awaitable[Any]]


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
        await self.question(str(message.author.id), str(message.author), "dm", text, edit, member_check=True,
                            channel_id=str(ack.channel.id), message_id=str(ack.id))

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
        await self.question(str(interaction.user.id), str(interaction.user), "slash", text, edit, member_check=False)

    # --- one question -------------------------------------------------------------------------------------
    async def question(self, uid: str, name: str | None, via: str, text: str, edit: Edit, *, member_check: bool,
                       channel_id: str | None = None, message_id: str | None = None,
                       retry_of: int | None = None) -> int | None:
        """Never raises after the acknowledgement: any failure is edited into it (FAILED, with Try again once a
        question row exists)."""
        state: dict[str, Any] = {"ask_id": None}
        try:
            return await self._question(uid, name, via, text, edit, member_check, channel_id, message_id, retry_of,
                                        state)
        except Exception as e:                         # noqa: BLE001 - DB busy, Seerr/Discord errors: one line
            log.warning("ask %s: question failed (%s)", state["ask_id"] or "-", type(e).__name__)
            try:
                await edit(render.text_view(texts.FAILED, state["ask_id"], retry=state["ask_id"] is not None))
            except Exception as e2:                    # noqa: BLE001 - e.g. the interaction token expired
                log.warning("ask: couldn't show the failure (%s)", type(e2).__name__)
            return state["ask_id"]

    async def _question(self, uid: str, name: str | None, via: str, text: str, edit: Edit, member_check: bool,
                        channel_id: str | None, message_id: str | None, retry_of: int | None,
                        state: dict[str, Any]) -> int | None:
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
        kind = routed.kind if routed is not None else (ans.kind if ans.kind in QUESTION_KINDS else None)
        finished = await asyncio.to_thread(self.store.write_now, lambda c: self._finish(
            c, claim.ask_id, ans, kind, answer_ms, channel_id, message_id, hint_due))
        if not finished:                               # finished elsewhere (a stale sweep): this answer is too late
            log.info("ask %d: answer came after the question was closed; discarded", claim.ask_id)
            await edit(render.text_view(texts.NO_MODEL, claim.ask_id, retry=True))
            return claim.ask_id
        await edit(render.answer_view(ans, claim.ask_id, self.today()))
        if ans.preselect is not None:
            await self.preselected(claim.ask_id, asker, ans, edit)
        return claim.ask_id

    async def _answer(self, text: str, routed: Routed | None, asker: Asker, deadline: float, model_state: str,
                      hint_due: bool) -> Answer:
        try:
            # the builder gives Seerr a few seconds past the deadline (answer.SEERR_MIN_S): allow them here too
            async with asyncio.timeout(max(0.1, deadline - self.mono()) + SEERR_MIN_S + 1):
                return await asyncio.to_thread(build_answer, text, routed, asker, self.deps, deadline=deadline,
                                               model_state=model_state, link_hint_due=hint_due)
        except TimeoutError:
            return Answer("no_model", outcome="no_answer", text=texts.NO_MODEL, retry=True, wrong=False, error="timeout")
        except Exception as e:                         # noqa: BLE001 - the asker gets a line, the log the type
            log.warning("ask: answer failed (%s)", type(e).__name__)
            return Answer("failed", outcome="failed", text=texts.FAILED, retry=True, wrong=False, error=type(e).__name__)

    def _finish(self, c: Any, ask_id: int, ans: Answer, kind: str | None, answer_ms: int, channel_id: str | None,
                message_id: str | None, hint_due: bool) -> bool:
        """One transaction: finish (compare-and-set) and, only if it took, the title set and the link-hint mark.
        The controls expire `answer_minutes` after the answer is shown, not after the question arrived."""
        fields = dict(kind=kind, model_calls=ans.model_calls, model_ms=ans.model_ms or None, answer_ms=answer_ms,
                      model_label=ans.model_name, target_type=ans.target_key[0] if ans.target_key else None,
                      target_tmdb=ans.target_key[1] if ans.target_key else None, resolved=len(ans.rows),
                      dropped=len(ans.dropped), dropped_names=ans.dropped or None, channel_id=channel_id,
                      message_id=message_id, expires_at=self.clock() + self.ask.answer_minutes * 60)
        if ans.error:
            fields["error"] = ans.error
        if not st.finish_question(c, ask_id, ans.outcome, **fields):
            return False
        if ans.rows:
            st.save_titles(c, ask_id, ans.title_rows())
        if hint_due and texts.LINK_HINT in ans.lines:
            st.mark_link_hint(c, ask_id)
        return True

    async def preselected(self, ask_id: int, asker: Asker, ans: Answer, edit: Edit) -> None:
        """"request X" with one requestable match: straight to the confirm step (A6.11). The request flow (T11)."""
        return None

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
        await self.request_action(interaction, row, action, parts[2:])

    async def _wrong(self, interaction: discord.Interaction, row: dict, now: float) -> None:
        if now > row["at"] + WRONG_DAYS * 86400:
            await interaction.response.send_message(texts.EXPIRED, ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)   # answered first: the write may wait
        try:
            await asyncio.to_thread(self.store.write_now, lambda c: st.flag_wrong(c, row["id"], now), CLICK_BUSY_MS)
            note = "Thanks: marked as wrong for the server owner to look at."
        except Exception as e:                         # noqa: BLE001 - DB busy: say so, the asker can try later
            log.warning("ask %d: Wrong? not saved (%s)", row["id"], type(e).__name__)
            note = "Couldn't save that right now. Please try again in a few minutes."
        await interaction.followup.send(note, ephemeral=True)

    async def request_action(self, interaction: discord.Interaction, row: dict, action: str, args: list[str]) -> None:
        """Select, Confirm and Cancel: the request flow (T11)."""
        await interaction.response.send_message(texts.REQUESTS_UNAVAILABLE, ephemeral=True)

    async def _retry(self, interaction: discord.Interaction, row: dict) -> None:
        text = row["question"]
        if not text:                                    # text pruned after 30 days
            await interaction.response.send_message(texts.EXPIRED, ephemeral=True)
            return
        await interaction.response.edit_message(view=render.ack_view())
        msg = getattr(interaction, "message", None) if row["via"] == "dm" else None   # /ask rows keep NULL ids

        async def edit(view: discord.ui.LayoutView) -> None:
            await interaction.edit_original_response(view=view)
        await self.question(row["discord_user_id"], row["discord_name"], row["via"], text, edit,
                            member_check=row["via"] == "dm", retry_of=row["id"],
                            channel_id=row["channel_id"] or (str(msg.channel.id) if msg is not None else None),
                            message_id=row["message_id"] or (str(msg.id) if msg is not None else None))

    def _question_row(self, ask_id: int) -> dict | None:
        return st.get_question(self.db.conn, ask_id)
