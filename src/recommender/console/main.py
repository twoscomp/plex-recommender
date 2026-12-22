"""`recommender console`: one asyncio loop running the web server and the supervised background loops.

The Discord client runs on this loop too (off without a token). Background loops:
feedback_retry (T3), identity_sync (T4), tautulli_poll and kids_refresh (T6), show_quiet (tv-feedback), dm_send and
dm_expire (T8), digest_post (T19), digest_edit (T20) and digest_status (T21), with a bot token;
explain_work, explain_batch and explain_prune (pick-explainer T9), only when `explain.enabled`, `urls.litellm`
and LITELLM_API_KEY are all set; ask_prune, ask_warm, ask_followup, ask_log and ask_log_prune (discord-ask) when the ask handlers are wired (a bot token
and a guild: `ask.enabled` is checked per question, so a switched-off feature still answers that it's off).
Stopping: SIGTERM (Swarm) or SIGINT stops uvicorn, then the loops are cancelled; exit code 0.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import time

import discord
import uvicorn

from ..config import Config, ConsoleSecrets
from ..db import DB
from ..clients.plex import Plex, PlexProvider
from ..clients.seerr import Seerr
from ..clients.tautulli import Tautulli
from ..clients.tmdb import ConsoleCacheView, Tmdb
from ..feedback.identity import sync_from_seerr
from ..feedback.store import FeedbackStore
from ..feedback.digest import DigestService
from ..feedback.dm import DmService
from ..feedback.watch import WatchPoller
from ..feedback.quiet import QuietPass
from ..explainer import store as explain_store
from ..explainer.client import LiteLlm, explainer_active
from ..explainer.service import ExplainService
from ..config import ask_model_on, ask_wired
from .bot import DiscordRest, BotHolder, BotState, run_bot
from .health import Health
from .supervisor import Supervisor
from .web import create_app

log = logging.getLogger(__name__)


class _Server(uvicorn.Server):
    """uvicorn re-raises SIGTERM after shutting down, which kills the process before the loops
    and the Discord client are closed. `serve` installs its own handlers instead."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


def build(cfg: Config, secrets: ConsoleSecrets, db: DB | None = None):
    """Wire the parts without starting anything (used by `run` and by tests)."""
    db = db or DB(cfg.db_path)
    supervisor = Supervisor()
    store = FeedbackStore(db)
    # short busy wait: nobody waits on a retry pass, but answers arriving meanwhile wait for its lock
    supervisor.every("feedback_retry", 15, lambda: store.flush(busy_ms=1000))
    seerr = Seerr(cfg.urls.seerr, secrets.seerr_api_key)
    supervisor.every("identity_sync", 3600, lambda: sync_from_seerr(seerr, store), initial_delay=60)
    tmdb = Tmdb(secrets.tmdb_api_key, ConsoleCacheView(db))
    poller = WatchPoller(db=db, store=store, tautulli=Tautulli(cfg.urls.tautulli, secrets.tautulli_api_key),
                         plex=Plex(cfg.urls.plex, secrets.plex_token), provider=PlexProvider(secrets.plex_token),
                         tmdb=tmdb, sections=dict(cfg.plex_sections))
    supervisor.every("tautulli_poll", 600, poller.poll, initial_delay=30)
    supervisor.every("kids_refresh", 6 * 3600, poller.refresh, initial_delay=6 * 3600)
    quiet = QuietPass(db=db, store=store, tmdb=tmdb, plex=poller.plex)
    supervisor.every("show_quiet", 6 * 3600, quiet.run, initial_delay=20 * 60)   # tv-feedback: abandoned shows
    token = secrets.discord_bot_token
    bot_state = BotState(enabled=bool(token)) if token else None
    health = Health(db=db, supervisor=supervisor, store=store, discord_enabled=bool(token), bot=bot_state)
    app = create_app(cfg, db, health)
    app.state.store = store
    # the rules pages' search, details and previews: someone is waiting, so fail fast (no retries, 5 s), unlike
    # the poller's client; the same console: cache keys
    app.state.tmdb = Tmdb(secrets.tmdb_api_key, ConsoleCacheView(db), retries=0, timeout=5)
    from ..preview import prune_previews
    supervisor.every("preview_prune", 86400, lambda: prune_previews(db), initial_delay=3600)
    holder = BotHolder(bot_state, guild_id=cfg.discord.guild_id) if bot_state else None
    app.state.bot = holder
    if token and cfg.discord.guild_id:          # the identity page's member search (M4.2): REST, no gateway
        rest = DiscordRest(token, retries=0)    # interactive: no retry (a retry sleeps the whole Retry-After)
        app.state.member_search = lambda q: rest.search_members(cfg.discord.guild_id, q, limit=10)
    if holder is not None:                      # DMs need the bot; dm_enabled gates every send
        dms = DmService(db=db, store=store, cfg=cfg, holder=holder, tmdb=tmdb, kids=lambda: poller.kids)
        holder.handlers["dm"] = dms.handle
        supervisor.every("dm_send", 60, dms.send_pass, initial_delay=90)
        supervisor.every("dm_expire", 3600, dms.expire_pass, initial_delay=300)
        app.state.dms = dms
        # digest_enabled and digest_channel_id gate every post (a no-op pass otherwise)
        digests = DigestService(db=db, store=store, cfg=cfg, holder=holder,
                                plex=Plex(cfg.urls.plex, secrets.plex_token))
        supervisor.every("digest_post", 60, digests.post_pass, initial_delay=120)
        supervisor.every("digest_edit", 30, digests.edit_pass, initial_delay=150)
        supervisor.every("digest_status", 900, digests.status_pass, initial_delay=180)
        holder.handlers["dg"] = digests.handle_select
        holder.handlers["dgc"] = digests.handle_change
        app.state.digests = digests
    app.state.ask = None
    if holder is not None and ask_wired(cfg, secrets):
        app.state.ask = build_ask(cfg, secrets, db, store, holder, supervisor)
    app.state.explainer = None
    if explainer_active(cfg, secrets.litellm_api_key):
        llm = LiteLlm(cfg.urls.litellm, secrets.litellm_api_key, cfg.explain.model)
        from ..explainer.web import about_web_from
        explainer = ExplainService(db, store, cfg, llm, web=about_web_from(cfg, secrets.brave_search_api_key, db, store))
        # the single worker: a pass drains the queue; its RuntimeError (repeated failures) makes the supervisor
        # back off. Health: explain_batch by age, explain_work by repeated failures (both ours, never the model's).
        supervisor.every("explain_work", 2, explainer.work_pass, initial_delay=20)
        supervisor.every("explain_batch", 60, explainer.batch_pass, initial_delay=60)
        supervisor.every("explain_prune", 86400, lambda: store.write_now(
            lambda c: explain_store.prune(c, time.time()), busy_ms=5000), initial_delay=4000)
        app.state.explainer = explainer
    else:
        log.info("explainer off (explain.enabled, urls.litellm or LITELLM_API_KEY not set)")
    return app, supervisor, health


def build_ask(cfg: Config, secrets: ConsoleSecrets, db: DB, store: FeedbackStore, holder: BotHolder,
              supervisor: Supervisor):
    """discord-ask's service and loops. Interactive clients only (no retries, short timeouts); the model only when
    the LiteLLM key and URL are set (otherwise the no-model kinds still work)."""
    from ..ask import history as ask_history
    from ..ask import store as ask_store
    from ..ask.answer import Deps
    from ..ask.model import AskModel
    from ..ask.people import Membership, People
    from ..ask.resolve import Resolver, TtlCache
    from ..ask.service import AskService, chicago_today
    from ..ask.web import web_from
    from ..clients.seerr import SeerrAsk
    from ..clients.tmdb import cached_details, interactive_tmdb
    from ..lineage import display_names

    seerr = SeerrAsk(cfg.urls.seerr, secrets.seerr_api_key)
    resolver = Resolver(interactive_tmdb(secrets.tmdb_api_key, ConsoleCacheView(db)), TtlCache(),
                        new_title_days=cfg.ask.new_title_days, today=chicago_today)
    warm: dict = {}

    def details(mt: str, tid: int):
        hit = warm.get((mt, tid))
        return hit if hit is not None else cached_details(db, mt, tid)

    names_cache: dict = {"at": 0.0, "names": []}

    def names() -> list[str]:
        if time.monotonic() - names_cache["at"] > 600:
            try:
                got = set(display_names(db).values())
                got |= {r[0] for r in db.conn.execute("SELECT plex_name FROM identity WHERE plex_name IS NOT NULL")}
                names_cache.update(at=time.monotonic(), names=sorted(n for n in got if n))
            except Exception as e:  # noqa: BLE001 - keep the last list
                log.warning("ask: viewer names unreadable (%s)", type(e).__name__)
        return names_cache["names"]

    model = None
    if ask_model_on(cfg, secrets):
        import threading
        model = AskModel(LiteLlm(cfg.urls.litellm, secrets.litellm_api_key, cfg.ask.model, label="ask"), names=names,
                         slots=threading.BoundedSemaphore(cfg.ask.concurrency))
    else:
        log.info("ask: no LiteLLM key or URL: list and recommendation questions get 'no answer'")
    deps = Deps(resolver=resolver, seerr=seerr, model=model, db=db, details=details, machine_id=None,
                today=chicago_today, max_titles=cfg.ask.max_titles, requests_enabled=cfg.ask.requests_enabled,
                per_10min=cfg.ask.per_10min, per_day=cfg.ask.per_day, question_days=cfg.ask.question_days,
                discuss_enabled=cfg.ask.discuss_enabled, discuss_rounds=cfg.ask.discuss_rounds,
                web=web_from(cfg, secrets.brave_search_api_key, db))
    if deps.web is None and cfg.ask.web_search_enabled:
        log.info("ask: web search switched on but no BRAVE_SEARCH_API_KEY: not offered")

    def machine_id():
        from ..feedback.digest import MACHINE_KEY
        from ..feedback.store import kv_get
        try:
            deps.machine_id = kv_get(db.conn, MACHINE_KEY)
        except Exception:  # noqa: BLE001
            pass
    machine_id()
    people = People(db, seerr.users_list, cfg.ask.owner_plex_ids)

    async def is_member(uid: str) -> bool:
        client = holder.ready_client()
        if client is None:
            raise RuntimeError("discord client not ready")
        guild = client.get_guild(int(cfg.discord.guild_id)) or await client.fetch_guild(int(cfg.discord.guild_id))
        try:
            await guild.fetch_member(int(uid))
        except discord.NotFound:
            return False
        return True

    svc = AskService(db=db, store=store, cfg=cfg, people=people, deps=deps, membership=Membership(is_member),
                     model_on=model is not None, names=names)
    holder.handlers["ask_dm"] = svc.on_dm
    holder.handlers["ask_slash"] = svc.on_slash
    holder.handlers["ak"] = svc.on_component
    supervisor.every("ask_prune", 86400, lambda: store.write_now(
        lambda c: ask_store.prune(c, time.time(), cfg.ask.question_days), busy_ms=5000), initial_delay=4500)
    warmed: dict = {"run": None}

    def warm_pass() -> None:
        """Once per snapshot: the library's missing TMDB details into memory, then the finisher counts (T5)."""
        machine_id()
        names_cache["at"] = 0.0                            # refresh the viewer names here, off the event loop
        names()
        if not cfg.ask.enabled:
            return                                          # switched off: no TMDB traffic
        idx = ask_history.snapshot_index(db)
        if idx is None or warmed["run"] == idx.run_id:
            return
        w = ask_history.warm_details(idx, details, lambda mt, tid: resolver.tmdb.fetch(f"/{mt}/{tid}"))
        warm.update(w.details)
        ask_history.finish(idx, details)
        log.info("ask: warmed %d titles (%d failed)%s", len(w.details), w.failed, "; giving up for now" if w.gave_up else "")
        if not w.gave_up:
            warmed["run"] = idx.run_id
    supervisor.every("ask_warm", 3600, warm_pass, initial_delay=240)
    from ..ask.followup import reconcile
    supervisor.every("ask_followup", 6 * 3600, lambda: reconcile(db, store, seerr), initial_delay=900)
    from ..ask.asklog import AskLog
    asklog = AskLog(db=db, store=store, cfg=cfg, holder=holder)   # T22: no log_channel_id → both passes are no-ops
    supervisor.every("ask_log", 60, asklog.post_pass, initial_delay=100)
    supervisor.every("ask_log_prune", 86400, asklog.prune_pass, initial_delay=5400)
    return svc


async def serve(cfg: Config, secrets: ConsoleSecrets) -> int:
    """Serve until a stop signal (exit code 0). If the background loops or the web server stop by
    themselves, stop and return 1, so Swarm restarts the service. A Discord bot that can't stay
    connected doesn't stop the console: `/healthz` reports it."""
    app, supervisor, health = build(cfg, secrets)
    bot: BotHolder | None = app.state.bot
    if bot is None:
        log.info("DISCORD_BOT_TOKEN not set: Discord bot off")
    host, port = cfg.console.host_port
    # 5 s for open requests on stop: with the bot and feedback flush, it fits Swarm's grace period
    server = _Server(uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False,
                                    proxy_headers=False, timeout_graceful_shutdown=5))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _stop, server, sig)
    loops = asyncio.create_task(supervisor.run(), name="supervisor")
    web = asyncio.create_task(server.serve(), name="web")
    discord_task = (asyncio.create_task(run_bot(bot.new, secrets.discord_bot_token, bot.state), name="discord")
                    if bot else None)
    code = 0
    try:
        await asyncio.wait({loops, web}, return_when=asyncio.FIRST_COMPLETED)
        if loops.done():
            exc = None if loops.cancelled() else loops.exception()
            log.error("background loops stopped unexpectedly (%s): stopping the console",
                      type(exc).__name__ if exc else "returned", exc_info=exc)
            code = 1
            server.should_exit = True
        await web
        if code == 0 and not getattr(server, "stop_signal", False):
            log.error("web server stopped by itself: stopping the console")
            code = 1
    finally:
        if app.state.explainer is not None:   # the worker finishes its unit and takes no more
            left, busy = app.state.explainer.stop()
            if left or busy:
                log.warning("explainer: %d queued explanation(s)%s dropped at shutdown (re-queued on opening"
                            " or by the next batch)", left, " plus 1 in progress" if busy else "")
        for t in (loops, web):
            t.cancel()
        await asyncio.gather(loops, web, return_exceptions=True)
        try:
            if discord_task is not None:  # first, so it can't start a new client mid-close
                discord_task.cancel()
                await asyncio.gather(discord_task, return_exceptions=True)
            if bot is not None:
                await asyncio.wait_for(bot.close(), 5)
        except BaseException:  # noqa: BLE001 - incl. a close task cancelled mid-way; stopping anyway
            log.warning("discord client didn't close cleanly")
        finally:                          # held answers get their last chance whatever happened above
            await asyncio.to_thread(health.store.shutdown)
        log.info("console stopped")
    return code


def _stop(server: uvicorn.Server, sig: signal.Signals) -> None:
    log.info("%s received: stopping", sig.name)
    server.stop_signal = True       # type: ignore[attr-defined]
    if server.should_exit:          # second signal: don't wait for open connections
        server.force_exit = True
    server.should_exit = True


def run(cfg: Config, secrets: ConsoleSecrets) -> int:
    return asyncio.run(serve(cfg, secrets))
