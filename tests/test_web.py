import pytest
from fastapi.testclient import TestClient

from recommender.config import Config, ConsoleSecrets, Secrets
from recommender.console.main import build
from recommender.console.web import CsrfTokens
from recommender.db import DB

HOST = "recommender.swarm.localdomain"
BASE = f"http://{HOST}"


def _cfg(tmp_path, **console):
    console.setdefault("allowed_hosts", [HOST, "media_plex-recommender-console", "localhost"])
    return Config.model_validate({
        "data_dir": str(tmp_path),
        "urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
        "console": console,
    })


def _secrets(token=""):
    return ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="t", plex_token="t", seerr_api_key="t",
                          discord_bot_token=token)


@pytest.fixture
def app(tmp_path):
    app, _sup, _health = build(_cfg(tmp_path), _secrets())

    @app.post("/test/echo")  # stands in for the rules/identity POST routes of later tasks
    async def echo():
        return {"ok": True}

    return app


@pytest.fixture
def client(app):
    return TestClient(app, base_url=BASE)


def test_healthz_ok_without_discord(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["discord"] == "off" and body["problems"] == []
    assert body["schema"] >= 2


def test_healthz_503_when_db_fails(tmp_path):
    app, _sup, health = build(_cfg(tmp_path), _secrets())

    class Broken:
        @property
        def conn(self):
            raise OSError("disk gone")

    health.db = Broken()
    r = TestClient(app, base_url=BASE).get("/healthz")
    assert r.status_code == 503
    assert r.json()["problems"] == ["db: OSError"]


def test_healthz_reports_discord_on_with_token(tmp_path):
    app, _sup, _health = build(_cfg(tmp_path), _secrets(token="x"))
    assert TestClient(app, base_url=BASE).get("/healthz").json()["discord"] == "disconnected"  # not started


def test_base_page_renders_runs_and_token(tmp_path):
    db = DB(tmp_path / "engine.db")
    db.start_run("run")
    app, _sup, _health = build(_cfg(tmp_path), _secrets(), db=db)
    r = TestClient(app, base_url=BASE).get("/")
    assert r.status_code == 200
    assert "Latest runs" in r.text and "<td>run</td>" in r.text
    assert 'name="csrf-token"' in r.text and "X-CSRF-Token" in r.text
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert TestClient(app, base_url=BASE).get("/static/console.css").status_code == 200


def test_post_requires_csrf(app, client):
    tok = app.state.csrf.issue()
    same = {"Origin": BASE}
    # no Origin and no Referer
    assert client.post("/test/echo", headers={"X-CSRF-Token": tok}).status_code == 403
    # another site's page posting with a stolen-looking token
    assert client.post("/test/echo", headers={"Origin": "http://evil.example", "X-CSRF-Token": tok}).status_code == 403
    assert client.post("/test/echo", headers={"Origin": "null", "X-CSRF-Token": tok}).status_code == 403
    assert client.post("/test/echo", headers={"Referer": "http://evil.example/x", "X-CSRF-Token": tok}).status_code == 403
    # same origin, but no token / a bad token
    assert client.post("/test/echo", headers=same).status_code == 403
    assert client.post("/test/echo", headers={**same, "X-CSRF-Token": "123.abc"}).status_code == 403
    assert client.post("/test/echo", headers=same, data={"csrf_token": "nope"}).status_code == 403
    # JSON or multipart bodies must carry the header; a body field isn't read
    assert client.post("/test/echo", headers=same, json={"csrf_token": tok}).status_code == 403
    # accepted: htmx header, urlencoded form field, Referer fallback
    assert client.post("/test/echo", headers={**same, "X-CSRF-Token": tok}).json() == {"ok": True}
    assert client.post("/test/echo", headers=same, data={"csrf_token": tok, "x": "1"}).json() == {"ok": True}
    assert client.post("/test/echo", headers={"Referer": f"{BASE}/rules", "X-CSRF-Token": tok}).status_code == 200
    # other unsafe methods are covered too, even on routes that don't exist
    assert client.delete("/test/echo", headers=same).status_code == 403
    assert client.put("/anything", headers=same).status_code == 403


def test_form_body_still_reaches_route_after_csrf_check(tmp_path):
    from fastapi import Request
    app, _sup, _health = build(_cfg(tmp_path), _secrets())

    @app.post("/test/form")
    async def form(request: Request):
        return dict(await request.form())

    tok = app.state.csrf.issue()
    r = TestClient(app, base_url=BASE).post("/test/form", headers={"Origin": BASE},
                                            data={"csrf_token": tok, "title": "Knives Out"})
    assert r.json() == {"csrf_token": tok, "title": "Knives Out"}


def test_oversized_form_refused(app, client):
    tok = app.state.csrf.issue()
    r = client.post("/test/echo", headers={"Origin": BASE}, data={"csrf_token": tok, "x": "a" * (2 << 20)})
    assert r.status_code == 413


def test_csrf_token_expiry_and_forgery():
    now = [1_000_000.0]
    a = CsrfTokens(key=b"k" * 32, max_age_s=100, clock=lambda: now[0])
    tok = a.issue()
    assert a.valid(tok)
    assert not CsrfTokens(key=b"j" * 32, clock=lambda: now[0]).valid(tok)  # other process / restart
    issued, sig = tok.split(".")
    assert not a.valid(f"{int(issued) + 50}.{sig}")                      # tampered timestamp
    now[0] += 101
    assert not a.valid(tok)
    assert not a.valid(None) and not a.valid("") and not a.valid("x.y")


def test_unknown_host_refused(app):
    """DNS rebinding: a hostile name pointed at the console must not be served."""
    r = TestClient(app, base_url="http://evil.example").get("/")
    assert r.status_code == 400
    tok = app.state.csrf.issue()
    r = TestClient(app, base_url="http://evil.example").post(
        "/test/echo", headers={"Origin": "http://evil.example", "X-CSRF-Token": tok})
    assert r.status_code == 400


def test_healthcheck_hostname_and_port_allowed(app):
    assert TestClient(app, base_url="http://media_plex-recommender-console:8080").get("/healthz").status_code == 200


def test_no_api_docs_exposed(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_console_secrets_need_no_arr_keys(monkeypatch):
    for name in ("RADARR_API_KEY", "SONARR_API_KEY", "LITELLM_API_KEY", "KUMA_PUSH_URL", "DISCORD_BOT_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    for name in ("TMDB_API_KEY", "TAUTULLI_API_KEY", "PLEX_TOKEN", "SEERR_API_KEY"):
        monkeypatch.setenv(name, "x")
    s = ConsoleSecrets.from_env()
    assert s.discord_bot_token == "" and s.litellm_api_key == ""   # both optional: bot and explainer stay off
    assert not {"radarr_api_key", "sonarr_api_key", "kuma_push_url"} & set(ConsoleSecrets.model_fields)
    # the LiteLLM key is the shared home-ai key (owner decision 2026-12-01): optional, never required
    assert not ConsoleSecrets.model_fields["litellm_api_key"].is_required()
    with pytest.raises(SystemExit):   # the engine's Secrets still needs them
        Secrets.from_env()


def test_console_secrets_missing_names_only(monkeypatch, capsys):
    monkeypatch.setenv("TMDB_API_KEY", "secret-value-123")
    for name in ("TAUTULLI_API_KEY", "PLEX_TOKEN", "SEERR_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit) as e:
        ConsoleSecrets.from_env()
    assert "TAUTULLI_API_KEY" in str(e.value) and "secret-value-123" not in str(e.value)


def test_console_config_defaults_and_listen():
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    assert cfg.console.host_port == ("0.0.0.0", 8080)
    assert cfg.discord.dm_enabled is False and cfg.discord.digest_enabled is False
    assert cfg.summaries.enabled is False
    assert cfg.discord.dm_cap_per_7d == 2 and cfg.discord.quiet_hours == ["22:00", "09:00"]


def test_example_config_loads():
    import pathlib

    import yaml
    raw = yaml.safe_load((pathlib.Path(__file__).parent.parent / "config.example.yaml").read_text())
    cfg = Config.model_validate(raw)
    assert cfg.console.listen == "0.0.0.0:8080"


def test_engine_import_does_not_load_web_deps():
    """Engine commands shouldn't pay for FastAPI/discord.py imports (256 MB service)."""
    import subprocess
    import sys
    code = "import sys, recommender.cli; print(any(m in sys.modules for m in ('fastapi', 'discord', 'uvicorn')))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
    assert out == "False"


# ---- extra CSRF / host / method probes (T2 tester) ----

def test_token_after_large_field_still_accepted(app, client):
    tok = app.state.csrf.issue()
    r = client.post("/test/echo", headers={"Origin": BASE}, data={"big": "a" * 500_000, "csrf_token": tok})
    assert r.status_code == 200


def test_origin_port_or_host_mismatch_refused(app, client):
    tok = app.state.csrf.issue()
    for origin in (f"{BASE}:8080", f"http://{HOST}.evil.example", f"http://evil.example/{HOST}",
                   f"http://{HOST}@evil.example"):
        r = client.post("/test/echo", headers={"Origin": origin, "X-CSRF-Token": tok})
        assert r.status_code == 403, origin


def test_origin_and_host_case_insensitive(app):
    tok = app.state.csrf.issue()
    c = TestClient(app, base_url="http://Recommender.Swarm.LocalDomain")
    r = c.post("/test/echo", headers={"Origin": f"http://{HOST.upper()}", "X-CSRF-Token": tok})
    assert r.status_code == 200


def test_origin_scheme_behind_tls_proxy_accepted(app, client):
    """The proxy may terminate TLS, so Origin is https while the console sees http. Same host is OK."""
    tok = app.state.csrf.issue()
    r = client.post("/test/echo", headers={"Origin": f"https://{HOST}", "X-CSRF-Token": tok})
    assert r.status_code == 200


def test_head_healthz_allowed(client):
    """HEAD-based probes (busybox `wget --spider`, some Kuma setups) must not get 405."""
    assert client.head("/healthz").status_code == 200


def test_safe_methods_not_blocked(app, client):
    assert client.get("/healthz").status_code == 200
    # OPTIONS passes the CSRF layer (it's the route layer's 405, not 403)
    assert client.options("/test/echo").status_code != 403


def test_csrf_failure_blocks_route_side_effects(tmp_path):
    hits = []
    app, _sup, _health = build(_cfg(tmp_path), _secrets())

    @app.post("/test/side")
    async def side():
        hits.append(1)
        return {}

    c = TestClient(app, base_url=BASE)
    c.post("/test/side", headers={"Origin": BASE})
    c.post("/test/side", headers={"Origin": "http://evil.example", "X-CSRF-Token": app.state.csrf.issue()})
    assert hits == []


def _asgi_post(app, messages, headers):
    """Drive the ASGI app directly with a multi-message (chunked) request body."""
    import asyncio
    sent = []
    queue = list(messages)

    async def receive():
        return queue.pop(0) if queue else {"type": "http.disconnect"}

    async def send(msg):
        sent.append(msg)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
             "scheme": "http", "path": "/test/form", "raw_path": b"/test/form", "query_string": b"",
             "root_path": "", "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
             "client": ("127.0.0.1", 1), "server": (HOST, 80)}
    asyncio.run(app(scope, receive, send))
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, body


def test_multi_message_body_token_in_last_chunk_and_replayed(tmp_path):
    import json

    from fastapi import Request
    app, _sup, _health = build(_cfg(tmp_path), _secrets())

    @app.post("/test/form")
    async def form(request: Request):
        return dict(await request.form())

    tok = app.state.csrf.issue()
    parts = [f"title=Knives+Out&csrf_".encode(), f"token={tok}&z=".encode(), b"1"]
    msgs = [{"type": "http.request", "body": p, "more_body": i < len(parts) - 1} for i, p in enumerate(parts)]
    hdrs = {"host": HOST, "origin": BASE, "content-type": "application/x-www-form-urlencoded"}
    status, body = _asgi_post(app, msgs, hdrs)
    assert status == 200
    assert json.loads(body) == {"title": "Knives Out", "csrf_token": tok, "z": "1"}


def test_multi_message_body_without_token_refused_and_oversize_413(tmp_path):
    app, _sup, _health = build(_cfg(tmp_path), _secrets())

    @app.post("/test/form")
    async def form():
        return {}

    hdrs = {"host": HOST, "origin": BASE, "content-type": "application/x-www-form-urlencoded"}
    msgs = [{"type": "http.request", "body": b"a=1&", "more_body": True},
            {"type": "http.request", "body": b"b=2", "more_body": False}]
    assert _asgi_post(app, msgs, hdrs)[0] == 403
    big = [{"type": "http.request", "body": b"x" * 600_000, "more_body": True} for _ in range(2)]
    big.append({"type": "http.request", "body": b"", "more_body": False})
    assert _asgi_post(app, big, hdrs)[0] == 413


def test_crashing_loop_does_not_stop_web_app(tmp_path):
    """The web app keeps serving (/healthz 200, loop failure visible) while a supervised loop crashes."""
    import asyncio

    import httpx
    app, sup, _health = build(_cfg(tmp_path), _secrets())

    async def crashing():
        raise RuntimeError("boom")

    sup.every("crashing", 0.01, crashing)
    sup.backoff_min = sup.backoff_max = 0.01

    async def go():
        task = asyncio.create_task(sup.run())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as c:
            for _ in range(100):
                await asyncio.sleep(0.01)
                if sup.states()["crashing"].failures >= 3:
                    break
            r = await c.get("/healthz")
            home = await c.get("/")
        alive = not task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return r, home, alive

    r, home, alive = asyncio.run(go())
    assert alive and home.status_code == 200
    assert r.status_code == 200   # T5 decides whether loop failures turn /healthz 503
    assert r.json()["loops"]["crashing"]["failures"] >= 3


# --- T2 review fixes -------------------------------------------------------------------------------
def test_non_ascii_csrf_token_is_403_not_500(app, client):
    same = {"Origin": BASE}
    assert client.post("/test/echo", headers={**same, "X-CSRF-Token": "1.é".encode()}).status_code == 403
    assert client.post("/test/echo", headers=same, data={"csrf_token": "1.é"}).status_code == 403
    assert not CsrfTokens().valid("1.é")


def test_disconnect_mid_body_never_reaches_route(tmp_path):
    import asyncio

    from recommender.console.web import CsrfMiddleware
    tokens = CsrfTokens()
    called = []

    async def inner(scope, receive, send):
        called.append(1)

    mw = CsrfMiddleware(inner, tokens)
    msgs = [{"type": "http.request", "body": f"csrf_token={tokens.issue()}&tmdb_id=12".encode(), "more_body": True},
            {"type": "http.disconnect"}]
    sent = []

    async def receive():
        return msgs.pop(0)

    async def send(msg):
        sent.append(msg)

    scope = {"type": "http", "method": "POST", "path": "/rules",
             "headers": [(b"host", HOST.encode()), (b"origin", BASE.encode()),
                         (b"content-type", b"application/x-www-form-urlencoded")]}
    asyncio.run(mw(scope, receive, send))
    assert called == [] and sent == []


def test_custom_methods_need_csrf(client):
    r = client.request("PROPFIND", "/test/echo", headers={"Origin": BASE})
    assert r.status_code == 403


def test_allowed_hosts_from_config(tmp_path):
    app, _sup, _h = build(_cfg(tmp_path, allowed_hosts=["console.lan"]), _secrets())
    assert TestClient(app, base_url="http://console.lan").get("/healthz").status_code == 200
    assert TestClient(app, base_url=BASE).get("/healthz").status_code == 400


def test_default_allowed_hosts_are_local_only():
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    assert cfg.console.allowed_hosts == ["localhost", "127.0.0.1"]


def test_example_config_allows_deployment_hosts():
    import pathlib

    import yaml
    raw = yaml.safe_load((pathlib.Path(__file__).parent.parent / "config.example.yaml").read_text())
    hosts = Config.model_validate(raw).console.allowed_hosts
    assert {"recommender.swarm.localdomain", "media_plex-recommender-console"} <= set(hosts)


@pytest.mark.parametrize("listen,expected", [
    ("0.0.0.0:8080", ("0.0.0.0", 8080)), ("8080", ("0.0.0.0", 8080)), (":8080", ("0.0.0.0", 8080)),
    ("127.0.0.1:9000", ("127.0.0.1", 9000)), ("[::]:8080", ("::", 8080)),
])
def test_listen_parsing(listen, expected):
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                 "console": {"listen": listen}})
    assert cfg.console.host_port == expected


def test_cli_console_uses_console_secrets(tmp_path, monkeypatch):
    from recommender import cli
    from recommender.console import main as cmain
    (tmp_path / "config.yaml").write_text(
        f"data_dir: {tmp_path}\nurls: {{tautulli: '', plex: '', seerr: '', radarr: '', sonarr: ''}}\n")
    monkeypatch.chdir(tmp_path)   # no .env here
    for name in ("RADARR_API_KEY", "SONARR_API_KEY", "LITELLM_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    for name in ("TMDB_API_KEY", "TAUTULLI_API_KEY", "PLEX_TOKEN", "SEERR_API_KEY"):
        monkeypatch.setenv(name, "x")
    seen = []
    monkeypatch.setattr(cmain, "run", lambda cfg, secrets: seen.append(secrets) or 7)
    assert cli.main(["-c", str(tmp_path / "config.yaml"), "console"]) == 7
    assert isinstance(seen[0], ConsoleSecrets)


def _free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_serve_exits_1_when_loops_die(tmp_path, monkeypatch):
    import asyncio

    from recommender.console import main as cmain

    class DeadSupervisor(cmain.Supervisor):
        async def run(self):
            raise RuntimeError("supervisor bug")

    monkeypatch.setattr(cmain, "Supervisor", DeadSupervisor)
    cfg = _cfg(tmp_path, listen=f"127.0.0.1:{_free_port()}")
    assert asyncio.run(asyncio.wait_for(cmain.serve(cfg, _secrets()), 10)) == 1


def test_real_process_sigterm_exits_0(tmp_path):
    """The real command: serves /healthz, and SIGTERM (Swarm stop) gives a clean exit 0."""
    import os
    import signal
    import subprocess
    import sys
    import time

    import httpx
    port = _free_port()
    (tmp_path / "config.yaml").write_text(
        f"data_dir: {tmp_path}\nurls: {{tautulli: '', plex: '', seerr: '', radarr: '', sonarr: ''}}\n"
        f"console: {{listen: '127.0.0.1:{port}'}}\n")
    env = {"PATH": os.environ.get("PATH", ""), "TMDB_API_KEY": "x", "TAUTULLI_API_KEY": "x",
           "PLEX_TOKEN": "x", "SEERR_API_KEY": "x"}
    p = subprocess.Popen([sys.executable, "-m", "recommender.cli", "-c", str(tmp_path / "config.yaml"), "console"],
                         cwd=tmp_path, env=env, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(100):
            try:
                if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=0.5).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        else:
            raise AssertionError("console didn't come up")
        p.send_signal(signal.SIGTERM)
        _, err = p.communicate(timeout=15)
    finally:
        if p.poll() is None:
            p.kill()
    assert p.returncode == 0, err[-500:]
    assert "console stopped" in err
