"""`recommender console`: one asyncio loop running the web server and the supervised background loops.

The Discord client joins this loop in T5 (bot off without a token). Background loops:
feedback_retry (T3), identity_sync (T4); later the Tautulli poller, DM sender, digest follow-up.
Stopping: SIGTERM (Swarm) or SIGINT stops uvicorn, then the loops are cancelled; exit code 0.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal

import uvicorn

from ..config import Config, ConsoleSecrets
from ..db import DB
from ..clients.seerr import Seerr
from ..feedback.identity import sync_from_seerr
from ..feedback.store import FeedbackStore
from .health import Health
from .supervisor import Supervisor
from .web import create_app

log = logging.getLogger(__name__)


class _Server(uvicorn.Server):
    """uvicorn re-raises SIGTERM after shutting down, which kills the process before the loops
    (and, from T5, the Discord client) are closed. `serve` installs its own handlers instead."""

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
    health = Health(db=db, supervisor=supervisor, store=store, discord_enabled=bool(secrets.discord_bot_token))
    app = create_app(cfg, db, health)
    app.state.store = store
    return app, supervisor, health


async def serve(cfg: Config, secrets: ConsoleSecrets) -> int:
    """Serve until a stop signal (exit code 0). If the background loops ever stop, which the
    supervisor should never allow, stop too and return 1, so Swarm restarts the service
    instead of leaving a web server up with no feedback work behind it."""
    app, supervisor, health = build(cfg, secrets)
    if not health.discord_enabled:
        log.info("DISCORD_BOT_TOKEN not set: Discord bot off")
    host, port = cfg.console.host_port
    server = _Server(uvicorn.Config(app, host=host, port=port, log_config=None,
                            access_log=False, proxy_headers=False))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _stop, server, sig)
    loops = asyncio.create_task(supervisor.run(), name="supervisor")
    web = asyncio.create_task(server.serve(), name="web")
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
    finally:
        for t in (loops, web):
            t.cancel()
        await asyncio.gather(loops, web, return_exceptions=True)
        await asyncio.to_thread(health.store.shutdown)
        log.info("console stopped")
    return code


def _stop(server: uvicorn.Server, sig: signal.Signals) -> None:
    log.info("%s received: stopping", sig.name)
    if server.should_exit:          # second signal: don't wait for open connections
        server.force_exit = True
    server.should_exit = True


def run(cfg: Config, secrets: ConsoleSecrets) -> int:
    return asyncio.run(serve(cfg, secrets))
