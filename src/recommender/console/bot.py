"""The console's Discord side: gateway client, button/select dispatch, and REST member search.

- Off without a token: the console runs the same, `/healthz` says "discord: off".
- Default intents only (no privileged ones), and `allowed_mentions` none on the client, so no message
  the bot sends can ping anyone unless a later call explicitly allows it (M6.2).
- Components carry their state in `custom_id`: `dm:…` (DM buttons, T8), `dg:…` (digest selects,
  T20), `dgc:…` (digest change buttons, T20) and `ak:…` (discord-ask selects and buttons). They're registered as dynamic items, so they keep
  working across restarts; until a task registers a handler, they answer "not active" privately.
- Gateway state feeds `/healthz` (G3): down for more than 15 minutes is one 503 until it's back.
- discord-ask: DMs to the bot go to `handlers["ask_dm"]` (guild messages are never read; message content in DMs
  needs no privileged intent); `/ask` is a guild command built by `build_tree`, attached to every client when
  `handlers["ask_slash"]` exists. Commands are synced only by `recommender ask-commands --sync`, never at start.
- Member search uses REST `GET /guilds/{id}/members/search`, which needs no privileged intent
  (listing members would need GUILD_MEMBERS).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

import discord

from ..clients.base import BaseClient

log = logging.getLogger(__name__)

Handler = Callable[[discord.Interaction, str], Awaitable[None]]
NOT_ACTIVE = "This button isn't active right now."
FAILED = "Sorry, that didn't work. Please try again in a minute."
GATEWAY_GRACE_S = 15 * 60


@dataclass
class BotState:
    """What `/healthz` needs to know about the gateway."""
    enabled: bool
    clock: Callable[[], float] = time.time
    connected: bool = False
    down_since: float | None = None     # set from start: never connecting is an outage too
    fatal: str | None = None            # e.g. a bad token: retrying won't help

    def __post_init__(self) -> None:
        if self.enabled and self.down_since is None:
            self.down_since = self.clock()

    def up(self) -> None:
        if not self.connected:
            log.info("discord gateway connected")
        self.connected, self.down_since = True, None

    def down(self) -> None:
        if self.connected:
            log.warning("discord gateway disconnected")
        self.connected = False
        if self.down_since is None:
            self.down_since = self.clock()

    def problems(self) -> list[str]:
        if not self.enabled:
            return []
        if self.fatal:
            return [f"discord: {self.fatal}"]
        if self.down_since is not None and self.clock() - self.down_since > GATEWAY_GRACE_S:
            return [f"discord gateway down for {(self.clock() - self.down_since) / 60:.0f} min"]
        return []


async def dispatch(prefix: str, rest: str, interaction: discord.Interaction) -> None:
    handler: Handler | None = getattr(interaction.client, "handlers", {}).get(prefix)
    if handler is None:
        await interaction.response.send_message(NOT_ACTIVE, ephemeral=True)
        return
    try:
        await handler(interaction, rest)
    except Exception:  # noqa: BLE001 - the viewer gets a private answer, the log the traceback
        log.exception("%s handler failed", prefix)
        try:
            if interaction.response.is_done():
                await interaction.followup.send(FAILED, ephemeral=True)
            else:
                await interaction.response.send_message(FAILED, ephemeral=True)
        except Exception:  # noqa: BLE001 - the interaction may have expired
            log.warning("couldn't tell the viewer that the %s handler failed", prefix)


class DmButton(discord.ui.DynamicItem[discord.ui.Button], template=r"dm:(?P<rest>[\w:.-]{1,96})\Z"):
    def __init__(self, rest: str, label: str = "-", style: discord.ButtonStyle = discord.ButtonStyle.secondary):
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=f"dm:{rest}"))
        self.rest = rest

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):  # type: ignore[override]
        # this replaces the real button in the dispatched view, so keep its look
        return cls(match["rest"], label=item.label or "-", style=item.style)

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        await dispatch("dm", self.rest, interaction)


class DigestSelect(discord.ui.DynamicItem[discord.ui.Select], template=r"dg:(?P<rest>[\w:.-]{1,96})\Z"):
    def __init__(self, rest: str, options: list[discord.SelectOption] | None = None, placeholder: str | None = None):
        super().__init__(discord.ui.Select(custom_id=f"dg:{rest}", placeholder=placeholder,
                                           options=options or [discord.SelectOption(label="-")]))
        self.rest = rest

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):  # type: ignore[override]
        return cls(match["rest"], options=list(item.options) or None, placeholder=item.placeholder)

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        await dispatch("dg", self.rest, interaction)


class DigestChangeButton(discord.ui.DynamicItem[discord.ui.Button], template=r"dgc:(?P<rest>[\w:.-]{1,96})\Z"):
    def __init__(self, rest: str, label: str = "-", style: discord.ButtonStyle = discord.ButtonStyle.secondary):
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=f"dgc:{rest}"))
        self.rest = rest

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):  # type: ignore[override]
        return cls(match["rest"], label=item.label or "-", style=item.style)

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        await dispatch("dgc", self.rest, interaction)


class AskSelect(discord.ui.DynamicItem[discord.ui.Select], template=r"ak:(?P<rest>\d{1,19}:sel)\Z"):
    def __init__(self, rest: str, options: list[discord.SelectOption] | None = None, placeholder: str | None = None,
                 max_values: int = 1):
        super().__init__(discord.ui.Select(custom_id=f"ak:{rest}", placeholder=placeholder, max_values=max_values,
                                           options=options or [discord.SelectOption(label="-")]))
        self.rest = rest

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):  # type: ignore[override]
        return cls(match["rest"], options=list(item.options) or None, placeholder=item.placeholder,
                   max_values=item.max_values)

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        await dispatch("ak", self.rest, interaction)


class AskButton(discord.ui.DynamicItem[discord.ui.Button],
                template=r"ak:(?P<rest>\d{1,19}:(?:wrong|retry|share|ok:\d{1,19}|no:\d{1,19}))\Z"):
    def __init__(self, rest: str, label: str = "-", style: discord.ButtonStyle = discord.ButtonStyle.secondary):
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=f"ak:{rest}"))
        self.rest = rest

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):  # type: ignore[override]
        return cls(match["rest"], label=item.label or "-", style=item.style)

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        await dispatch("ak", self.rest, interaction)


DYNAMIC_ITEMS = (DmButton, DigestSelect, DigestChangeButton, AskSelect, AskButton)

SlashHandler = Callable[[discord.Interaction, str], Awaitable[None]]


def build_tree(client: discord.Client, guild_id: str, handler: SlashHandler) -> discord.app_commands.CommandTree:
    """The one definition of `/ask`: guild-scoped, guild-only contexts and installs (A1.1). The console attaches it
    to route interactions; `recommender ask-commands --sync` uses it to register the command with Discord."""
    tree = discord.app_commands.CommandTree(client)

    @discord.app_commands.command(name="ask", description="Ask the twosclub bot about films and shows")
    @discord.app_commands.describe(question="Your question, e.g. what do I need to watch before Avengers: Doomsday?")
    @discord.app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    @discord.app_commands.allowed_installs(guilds=True, users=False)
    async def ask(interaction: discord.Interaction,
                  question: discord.app_commands.Range[str, 1, 500]) -> None:
        try:
            await handler(interaction, question)
        except Exception:  # noqa: BLE001 - the asker gets a private line, the log the traceback
            log.exception("/ask handler failed")
            try:
                if interaction.response.is_done():
                    await interaction.followup.send(FAILED, ephemeral=True)
                else:
                    await interaction.response.send_message(FAILED, ephemeral=True)
            except Exception:  # noqa: BLE001
                log.warning("couldn't tell the asker that /ask failed")

    tree.add_command(ask, guild=discord.Object(id=int(guild_id)))
    return tree


class ConsoleBot(discord.Client):
    def __init__(self, state: BotState, handlers: dict[str, Handler] | None = None, guild_id: str = ""):
        discord.VoiceClient.warn_nacl = discord.VoiceClient.warn_dave = False   # no voice: not a warning
        super().__init__(intents=discord.Intents.default(), allowed_mentions=discord.AllowedMentions.none())
        self.state = state
        self.handlers: dict[str, Handler] = handlers if handlers is not None else {}   # shared, not copied
        self.guild_id = guild_id
        self.tree: discord.app_commands.CommandTree | None = None

    async def setup_hook(self) -> None:
        self.add_dynamic_items(*DYNAMIC_ITEMS)
        slash = self.handlers.get("ask_slash")
        if slash is not None and self.guild_id:
            self.tree = build_tree(self, self.guild_id, slash)          # routes /ask; never synced here

    async def on_message(self, message: discord.Message) -> None:
        """DMs only (guild messages are never read), not from bots or from the bot itself."""
        if message.guild is not None or message.author.bot or (self.user is not None and message.author.id == self.user.id):
            return
        if getattr(message, "type", discord.MessageType.default) not in (discord.MessageType.default,
                                                                          discord.MessageType.reply):
            return                                       # calls, pins and other system messages aren't questions
        handler = self.handlers.get("ask_dm")
        if handler is None:
            return
        try:
            await handler(message)                                         # type: ignore[arg-type]
        except Exception:  # noqa: BLE001 - logged; the asker may already have the acknowledgement
            log.exception("ask_dm handler failed")
            try:
                await message.channel.send(FAILED)
            except Exception:  # noqa: BLE001
                log.warning("couldn't tell the asker that the DM handler failed")

    async def on_ready(self) -> None:
        self.state.up()

    async def on_resumed(self) -> None:
        self.state.up()

    async def on_disconnect(self) -> None:
        self.state.down()


FATAL = (discord.LoginFailure, discord.PrivilegedIntentsRequired)


class BotHolder:
    """The current Discord client. A closed discord.py client can't log in again (`close()` leaves
    `client.loop` unset and `login()` won't restore it), so every (re)start builds a fresh one.
    Handlers live here and are shared by every client, so T8/T20 can register them once."""

    def __init__(self, state: BotState, handlers: dict[str, Handler] | None = None, guild_id: str = ""):
        self.state = state
        self.handlers: dict[str, Handler] = handlers if handlers is not None else {}
        self.guild_id = guild_id
        self.client: ConsoleBot | None = None

    def new(self) -> ConsoleBot:
        self.client = ConsoleBot(self.state, self.handlers, self.guild_id)
        return self.client

    def ready_client(self) -> ConsoleBot | None:
        """The client if it can send right now, else None (closed during backoff, not logged in
        yet, or stopped by a fatal error). Take it once per send, on the event loop."""
        c = self.client
        return c if c is not None and c.is_ready() and not c.is_closed() else None

    async def close(self) -> None:
        if self.client is not None:
            await self.client.close()


async def run_bot(factory: Callable[[], Any], token: str, state: BotState, *, backoff_min: float = 5.0,
                  backoff_max: float = 600.0, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
    """Keep the gateway connected until cancelled. discord.py reconnects by itself; after an error
    that escapes `start` (e.g. Discord unreachable at login), this starts a *new* client from
    `factory`, with backoff, and gives up only on errors retrying can't fix."""
    failures = 0
    while True:
        client = factory()
        try:
            await client.start(token)
            return                        # start() returned: the client was closed on purpose
        except asyncio.CancelledError:
            raise
        except FATAL as e:
            state.down()
            state.fatal = "login failed (check the bot token)" if isinstance(e, discord.LoginFailure) \
                else "the bot asks for a privileged intent it doesn't have"
            log.error("discord bot stopped: %s", state.fatal)
            return
        except Exception as e:  # noqa: BLE001 - logged; retried with backoff
            state.down()
            failures += 1
            wait = min(backoff_max, backoff_min * 2 ** min(failures - 1, 30))
            detail = str(e).replace(token, "***")[:200] if token else str(e)[:200]
            log.warning("discord bot error (%s: %s); restarting in %.0f s", type(e).__name__, detail, wait)
            try:
                await client.close()
            except Exception:  # noqa: BLE001
                pass
            await sleep(wait)


class DiscordRest(BaseClient):
    """Discord REST calls that don't need the gateway. Sync, with retries that sleep: call it from a
    worker thread (or a sync route), with `retries=0` or 1 for interactive use (T26)."""
    name = "discord"

    def __init__(self, token: str, **kw):
        super().__init__("https://discord.com/api/v10",
                         headers={"Authorization": f"Bot {token}",
                                  "User-Agent": "DiscordBot (https://discord.com, 1.0) plex-recommender"},
                         timeout=15, **kw)

    def search_members(self, guild_id: str, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Members whose username or nickname starts with `query` (M4.2), via the search endpoint."""
        if not query.strip():
            return []
        rows = self.get(f"/guilds/{int(guild_id)}/members/search", query=query.strip()[:100],
                        limit=max(1, min(int(limit), 100)))
        return [{"id": m["user"]["id"], "username": m["user"].get("username"),
                 "display": m.get("nick") or m["user"].get("global_name") or m["user"].get("username")}
                for m in rows if not m["user"].get("bot")]
