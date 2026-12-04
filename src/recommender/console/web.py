"""The console web app: FastAPI + Jinja2, LAN only, no login (D3 (b), accepted risk R17).

Because anyone on the LAN can open it, the protections are about *other web pages*, not users:

- Host allowlist (`console.allowed_hosts`): stops DNS rebinding, where a hostile page re-points its
  own name at the console and becomes "same origin".
- CSRF on every request other than GET/HEAD/OPTIONS, enforced by middleware so a new POST route can't forget it:
  Origin (or, failing that, Referer) must match Host, and a token issued by this process must be
  present (`X-CSRF-Token` header for htmx, `csrf_token` field for urlencoded forms).
- Security headers: no framing (clickjacking), same-origin referrers, scripts and styles from self.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..config import Config
from ..db import DB
from .health import Health

log = logging.getLogger(__name__)

HERE = Path(__file__).parent
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}   # everything else needs the CSRF checks
SECURITY_HEADERS = {
    "content-security-policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
}


class CsrfTokens:
    """Signed, expiring tokens. The key lives only in this process, so a restart means reloading the page.

    Tokens aren't tied to a user (there are no users); what they prove is that the form came from a
    page this console served, which a page on another origin can't read.
    """

    def __init__(self, key: bytes | None = None, max_age_s: float = 7 * 86400,
                 clock: Callable[[], float] = time.time):
        self._key = key or secrets.token_bytes(32)
        self.max_age_s = max_age_s
        self._clock = clock

    def _sig(self, issued: str) -> str:
        return hmac.new(self._key, issued.encode(), hashlib.sha256).hexdigest()

    def issue(self) -> str:
        issued = str(int(self._clock()))
        return f"{issued}.{self._sig(issued)}"

    def valid(self, token: str | None) -> bool:
        if not token or "." not in token:
            return False
        issued, sig = token.split(".", 1)
        if not issued.isdigit() or not hmac.compare_digest(sig.encode("utf-8", "replace"), self._sig(issued).encode()):
            return False
        age = self._clock() - int(issued)
        return -60 <= age <= self.max_age_s


def _netloc(url: str) -> str:
    try:
        return urlsplit(url).netloc.lower()
    except ValueError:
        return ""


class CsrfMiddleware:
    def __init__(self, app: ASGIApp, tokens: CsrfTokens, max_body: int = 1 << 20):
        self.app = app
        self.tokens = tokens
        self.max_body = max_body

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in SAFE_METHODS:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if problem := self._origin_problem(headers):
            await self._refuse(scope, receive, send, problem)
            return
        token = headers.get("x-csrf-token")
        if token is None:
            ctype = headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype != "application/x-www-form-urlencoded":
                await self._refuse(scope, receive, send, "missing CSRF token")
                return
            try:
                body = await self._read_body(receive)
            except _Disconnected:
                return   # never hand a route a truncated form
            if body is None:
                await PlainTextResponse("request body too large", status_code=413)(scope, receive, send)
                return
            token = parse_qs(body.decode("utf-8", "replace")).get("csrf_token", [None])[0]
            receive = _replay(body, receive)
        if not self.tokens.valid(token):
            await self._refuse(scope, receive, send, "invalid or expired CSRF token: reload the page")
            return
        await self.app(scope, receive, send)

    @staticmethod
    def _origin_problem(headers: Headers) -> str | None:
        host = headers.get("host", "").lower()
        origin = headers.get("origin")
        if origin is not None:
            return None if origin != "null" and _netloc(origin) == host else "cross-origin request"
        referer = headers.get("referer")
        if referer is not None:
            return None if _netloc(referer) == host else "cross-origin referer"
        return "missing Origin and Referer"

    async def _read_body(self, receive: Receive) -> bytes | None:
        chunks, size = [], 0
        while True:
            msg = await receive()
            if msg["type"] != "http.request":
                raise _Disconnected
            chunk = msg.get("body", b"")
            size += len(chunk)
            if size > self.max_body:
                return None
            chunks.append(chunk)
            if not msg.get("more_body"):
                break
        return b"".join(chunks)

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send, reason: str) -> None:
        log.warning("refused %s %s: %s", scope["method"], scope["path"], reason)
        await PlainTextResponse(f"forbidden: {reason}", status_code=403)(scope, receive, send)


class _Disconnected(Exception):
    pass


def _replay(body: bytes, receive: Receive) -> Receive:
    sent = False

    async def replay() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replay


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(msg: Message) -> None:
            if msg["type"] == "http.response.start":
                h = MutableHeaders(scope=msg)
                for k, v in SECURITY_HEADERS.items():
                    h.setdefault(k, v)
            await send(msg)

        await self.app(scope, receive, with_headers)


def create_app(cfg: Config, db: DB, health: Health, tokens: CsrfTokens | None = None) -> FastAPI:
    tokens = tokens or CsrfTokens()
    app = FastAPI(title="Plex recommender console", docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals["csrf_token"] = tokens.issue
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.api_route("/healthz", methods=["GET", "HEAD"])  # HEAD for probes like `wget --spider`
    def healthz() -> JSONResponse:
        ok, body = health.check()
        return JSONResponse(body, status_code=200 if ok else 503)

    @app.get("/")
    def home(request: Request) -> Any:
        rows = db.conn.execute(
            "SELECT id, kind, status, started_at, finished_at FROM run WHERE kind != 'preview'"   # previews: /rules
            " ORDER BY id DESC LIMIT 5").fetchall()
        runs = [{**dict(r), "started": time.strftime("%a %d %b %Y %H:%M", time.localtime(r["started_at"]))}
                for r in rows]
        return templates.TemplateResponse(request, "home.html", {"runs": runs, "discord": health.discord_enabled})

    from .views_picks import register as register_picks
    register_picks(app, templates, db, time.time)
    from .graph import register as register_graph
    register_graph(app, templates, db)
    from .metrics import register as register_metrics
    register_metrics(app, templates, db, cfg, time.time)
    from .views_feedback import register as register_feedback
    register_feedback(app, templates, db, cfg, time.time)
    from .views_identity import register as register_identity
    register_identity(app, templates, db, time.time)
    from .views_rules import register as register_rules
    register_rules(app, templates, db, cfg)
    from .views_explain import register as register_explain
    register_explain(app, templates, db, time.time)
    from .views_ask import register as register_ask
    register_ask(app, templates, db, cfg, time.time)

    # Starlette: the last middleware added runs first. Host check, then headers, then CSRF.
    app.add_middleware(CsrfMiddleware, tokens=tokens)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=cfg.console.allowed_hosts)
    app.state.csrf = tokens
    return app
