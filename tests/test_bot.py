"""Discord bot core (T5): client settings, component dispatch, restarts, REST member search."""

import asyncio

import discord
import httpx
import pytest

from recommender.clients.base import ApiError
from recommender.console.bot import (NOT_ACTIVE, BotState, ConsoleBot, DigestChangeButton, DigestSelect,
                                     DiscordRest, DmButton, run_bot)


def test_allowed_mentions_none_default():
    b = ConsoleBot(BotState(enabled=True))
    m = b.allowed_mentions
    assert (m.everyone, m.users, m.roles, m.replied_user) == (False, False, False, False)
    i = b.intents
    assert i == discord.Intents.default()
    assert not (i.members or i.presences or i.message_content)       # no privileged intents


def test_dynamic_items_registered_for_dm_dg_dgc():
    b = ConsoleBot(BotState(enabled=True))
    asyncio.run(b.setup_hook())
    patterns = {p.pattern for p in b._connection._view_store._dynamic_items}
    from recommender.console.bot import DYNAMIC_ITEMS
    assert patterns == {cls.__discord_ui_compiled_template__.pattern for cls in DYNAMIC_ITEMS}
    assert {DmButton, DigestSelect, DigestChangeButton} <= set(DYNAMIC_ITEMS)     # discord-ask adds ak: items


@pytest.mark.parametrize("cls,custom_id,rest", [
    (DmButton, "dm:42:loved", "42:loved"), (DigestSelect, "dg:7:1234", "7:1234"),
    (DigestChangeButton, "dgc:7:1234:want", "7:1234:want"),
])
def test_templates_parse_their_prefix_only(cls, custom_id, rest):
    pat = cls.__discord_ui_compiled_template__
    assert pat.fullmatch(custom_id)["rest"] == rest
    others = {"dm:1", "dg:1", "dgc:1"} - {custom_id.split(":")[0] + ":1"}
    for other in others:
        assert not pat.fullmatch(other)
    assert len(cls(rest).item.custom_id) <= 100


class FakeResponse:
    def __init__(self):
        self.sent = []

    async def send_message(self, content, ephemeral=False):
        self.sent.append((content, ephemeral))


class FakeInteraction:
    def __init__(self, client):
        self.client = client
        self.response = FakeResponse()


def test_unregistered_prefix_answers_not_active_privately():
    b = ConsoleBot(BotState(enabled=True))
    it = FakeInteraction(b)
    asyncio.run(DmButton("42:loved").callback(it))
    assert it.response.sent == [(NOT_ACTIVE, True)]


def test_registered_handler_gets_the_state():
    seen = []

    async def handler(interaction, rest):
        seen.append(rest)

    b = ConsoleBot(BotState(enabled=True), handlers={"dgc": handler})
    asyncio.run(DigestChangeButton("7:1234:want").callback(FakeInteraction(b)))
    assert seen == ["7:1234:want"]


def test_gateway_events_drive_state():
    now = [0.0]
    st = BotState(enabled=True, clock=lambda: now[0])
    b = ConsoleBot(st)
    asyncio.run(b.on_ready())
    assert st.connected and st.down_since is None
    now[0] = 50.0
    asyncio.run(b.on_disconnect())
    assert not st.connected and st.down_since == 50.0
    now[0] = 60.0
    asyncio.run(b.on_disconnect())                       # repeated disconnects keep the first time
    assert st.down_since == 50.0
    asyncio.run(b.on_resumed())
    assert st.connected and st.down_since is None


# --- run_bot ------------------------------------------------------------------------------------------
class FakeClient:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.starts = self.closes = self.clears = 0

    async def start(self, token):
        self.starts += 1
        o = self.outcomes.pop(0)
        if isinstance(o, BaseException):
            raise o

    async def close(self):
        self.closes += 1

    def clear(self):
        self.clears += 1

    def __call__(self):           # stands in for the factory: run_bot builds a client per attempt
        return self


def _run(client, state):
    sleeps = []

    async def sleep(s):
        sleeps.append(s)

    asyncio.run(run_bot(client, "tok", state, sleep=sleep))
    return sleeps


def test_run_bot_restarts_after_errors_with_backoff():
    st = BotState(enabled=True)
    c = FakeClient([OSError("net"), RuntimeError("x"), None])
    assert _run(c, st) == [5.0, 10.0]
    assert c.starts == 3 and c.closes == 2 and st.fatal is None


def test_run_bot_gives_up_on_bad_token():
    st = BotState(enabled=True)
    c = FakeClient([discord.LoginFailure("bad")])
    assert _run(c, st) == []
    assert st.fatal and "token" in st.fatal and st.problems() == [f"discord: {st.fatal}"]


def test_run_bot_gives_up_on_privileged_intents():
    st = BotState(enabled=True)
    c = FakeClient([discord.PrivilegedIntentsRequired(None)])
    _run(c, st)
    assert "privileged" in st.fatal


# --- REST member search -------------------------------------------------------------------------------
def test_member_search_uses_search_endpoint():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json=[
            {"user": {"id": "111111111111111111", "username": "alex", "global_name": "Alex"}, "nick": None},
            {"user": {"id": "222222222222222222", "username": "sam", "global_name": None}, "nick": "Sammy"},
            {"user": {"id": "999999999999999999", "username": "somebot", "bot": True}, "nick": None},
        ])

    rest = DiscordRest("tok", transport=httpx.MockTransport(handler))
    out = rest.search_members("123456789012345678", "a", limit=500)
    req = seen[0]
    assert req.url.path == "/api/v10/guilds/123456789012345678/members/search"
    assert req.url.params["query"] == "a" and req.url.params["limit"] == "100"
    assert req.headers["Authorization"] == "Bot tok"
    assert out == [{"id": "111111111111111111", "username": "alex", "display": "Alex"},
                   {"id": "222222222222222222", "username": "sam", "display": "Sammy"}]
    assert rest.search_members("123456789012345678", "  ") == [] and len(seen) == 1


def test_member_search_error_carries_no_token():
    rest = DiscordRest("secret-token-xyz", retries=0,
                       transport=httpx.MockTransport(lambda r: httpx.Response(403, json={"message": "Missing Access"})))
    with pytest.raises(ApiError) as e:
        rest.search_members("123", "a")
    assert "secret-token-xyz" not in str(e.value) and e.value.status == 403


def test_member_search_rejects_non_numeric_guild():
    rest = DiscordRest("tok", transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[])))
    with pytest.raises(ValueError):
        rest.search_members("../users/@me", "a")


# --- serve(): bot lifecycle and exit codes (T2 review notes) ------------------------------------------
def _cfg_secrets(tmp_path, token=""):
    import socket

    from recommender.config import Config, ConsoleSecrets
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cfg = Config.model_validate({"data_dir": str(tmp_path), "console": {"listen": f"127.0.0.1:{port}"},
                                 "urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    return cfg, ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="t", plex_token="t", seerr_api_key="t",
                               discord_bot_token=token)


def test_serve_returns_1_when_web_server_stops_by_itself(tmp_path, monkeypatch):
    from recommender.console import main as cmain

    async def quits(self, sockets=None):
        return None

    monkeypatch.setattr(cmain._Server, "serve", quits)
    cfg, secrets = _cfg_secrets(tmp_path)
    assert asyncio.run(asyncio.wait_for(cmain.serve(cfg, secrets), 10)) == 1


def test_serve_closes_bot_on_shutdown(tmp_path, monkeypatch):
    from recommender.console import main as cmain
    events = []

    async def fake_run_bot(factory, token, state, **kw):
        factory()                                     # builds the client the holder will close
        events.append(("start", token))
        await asyncio.Event().wait()

    async def fake_close(self):
        events.append(("close",))

    async def stops_soon(self, sockets=None):
        await asyncio.sleep(0.05)
        self.stop_signal = True                       # as if SIGTERM arrived

    monkeypatch.setattr(cmain, "run_bot", fake_run_bot)
    monkeypatch.setattr(ConsoleBot, "close", fake_close)
    monkeypatch.setattr(cmain._Server, "serve", stops_soon)
    cfg, secrets = _cfg_secrets(tmp_path, token="tok")
    assert asyncio.run(asyncio.wait_for(cmain.serve(cfg, secrets), 10)) == 0
    assert events == [("start", "tok"), ("close",)]


def test_uvicorn_graceful_timeout_set(tmp_path, monkeypatch):
    from recommender.console import main as cmain
    seen = {}

    async def capture(self, sockets=None):
        seen["timeout"] = self.config.timeout_graceful_shutdown
        self.stop_signal = True

    monkeypatch.setattr(cmain._Server, "serve", capture)
    cfg, secrets = _cfg_secrets(tmp_path)
    asyncio.run(asyncio.wait_for(cmain.serve(cfg, secrets), 10))
    assert seen["timeout"] == 5


# --- extra probes (tester, T5) ------------------------------------------------------------------------
def test_gateway_blips_reset_the_15min_clock():
    now = [0.0]
    st = BotState(enabled=True, clock=lambda: now[0])
    st.up()
    for _ in range(5):                                   # 5 blips of 14 min each: never an alert
        st.down()
        now[0] += 14 * 60
        assert st.problems() == []
        st.up()
        now[0] += 60
    st.down()
    now[0] += 15 * 60
    assert st.problems() == []                           # exactly 15 min: not yet
    now[0] += 1
    assert len(st.problems()) == 1


def test_fatal_persists_and_wins_over_connected():
    st = BotState(enabled=True)
    st.fatal = "login failed (check the bot token)"
    st.up()
    assert st.problems() == ["discord: login failed (check the bot token)"]


def test_disabled_state_never_reports():
    st = BotState(enabled=False)
    st.fatal = "x"
    assert st.problems() == []


def test_template_length_limits_fit_custom_id_100():
    for cls, prefix in ((DmButton, "dm"), (DigestSelect, "dg"), (DigestChangeButton, "dgc")):
        pat = cls.__discord_ui_compiled_template__
        assert pat.fullmatch(f"{prefix}:" + "a" * 96)
        assert not pat.fullmatch(f"{prefix}:" + "a" * 97)
        assert len(cls("a" * 96).item.custom_id) <= 100


def test_run_bot_backoff_is_capped():
    st = BotState(enabled=True)
    c = FakeClient([OSError("n")] * 12 + [None])
    sleeps = _run(c, st)
    assert max(sleeps) == 600.0 and sleeps[:4] == [5.0, 10.0, 20.0, 40.0]


def test_run_bot_cancelled_during_backoff_sleep():
    st = BotState(enabled=True)
    c = FakeClient([OSError("n"), None])

    async def main():
        started = asyncio.Event()

        async def slow(_s):
            started.set()
            await asyncio.Event().wait()

        t = asyncio.create_task(run_bot(c, "tok", st, sleep=slow))
        await started.wait()
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t

    asyncio.run(main())
    assert c.starts == 1


def test_run_bot_cancelled_inside_start_propagates():
    class Hang(FakeClient):
        async def start(self, token):
            await asyncio.Event().wait()

    async def main():
        t = asyncio.create_task(run_bot(Hang([]), "tok", BotState(enabled=True)))
        await asyncio.sleep(0.01)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t

    asyncio.run(main())


def test_run_bot_close_failure_is_swallowed():
    class BadClose(FakeClient):
        async def close(self):
            raise RuntimeError("close failed")

    st = BotState(enabled=True)
    c = BadClose([OSError("n"), None])
    _run(c, st)
    assert c.starts == 2


def test_token_not_in_logs_on_errors(caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    st = BotState(enabled=True)
    _run(FakeClient([OSError("connect with tok-SECRET failed"), discord.LoginFailure("tok-SECRET")]), st)
    assert "tok-SECRET" not in caplog.text
    assert "tok-SECRET" not in repr(st.problems())


def test_serve_exit_code_0_when_bot_gives_up_but_web_runs(tmp_path, monkeypatch):
    from recommender.console import main as cmain

    async def fatal_run_bot(client, token, state, **kw):
        state.fatal = "login failed (check the bot token)"      # task ends at once

    async def fake_close(self):
        pass

    async def stops_later(self, sockets=None):
        await asyncio.sleep(0.2)
        self.stop_signal = True

    monkeypatch.setattr(cmain, "run_bot", fatal_run_bot)
    monkeypatch.setattr(ConsoleBot, "close", fake_close)
    monkeypatch.setattr(cmain._Server, "serve", stops_later)
    cfg, secrets = _cfg_secrets(tmp_path, token="tok")
    assert asyncio.run(asyncio.wait_for(cmain.serve(cfg, secrets), 10)) == 0


def test_serve_bot_crash_with_exception_doesnt_stop_console(tmp_path, monkeypatch):
    from recommender.console import main as cmain

    async def crashing(client, token, state, **kw):
        raise RuntimeError("unexpected")

    async def fake_close(self):
        pass

    async def stops_later(self, sockets=None):
        await asyncio.sleep(0.2)
        self.stop_signal = True

    monkeypatch.setattr(cmain, "run_bot", crashing)
    monkeypatch.setattr(ConsoleBot, "close", fake_close)
    monkeypatch.setattr(cmain._Server, "serve", stops_later)
    cfg, secrets = _cfg_secrets(tmp_path, token="tok")
    assert asyncio.run(asyncio.wait_for(cmain.serve(cfg, secrets), 10)) == 0


def test_serve_close_timeout_doesnt_hang(tmp_path, monkeypatch):
    from recommender.console import main as cmain

    async def idle(client, token, state, **kw):
        await asyncio.Event().wait()

    async def hang_close(self):
        await asyncio.Event().wait()

    async def stops(self, sockets=None):
        self.stop_signal = True

    real_wait_for = asyncio.wait_for

    async def fast_wait_for(aw, timeout):
        return await real_wait_for(aw, 0.1 if timeout == 5 else timeout)

    monkeypatch.setattr(cmain, "run_bot", idle)
    monkeypatch.setattr(ConsoleBot, "close", hang_close)
    monkeypatch.setattr(cmain._Server, "serve", stops)
    monkeypatch.setattr(cmain.asyncio, "wait_for", fast_wait_for)
    cfg, secrets = _cfg_secrets(tmp_path, token="tok")
    assert asyncio.run(real_wait_for(cmain.serve(cfg, secrets), 10)) == 0


# --- a handler that raises still answers the viewer privately ----------------------------------------
class FakeResponse2:
    def __init__(self, done):
        self.done, self.sent = done, []

    def is_done(self):
        return self.done

    async def send_message(self, content, ephemeral=False):
        self.sent.append(("response", content, ephemeral))


class FakeFollowup:
    def __init__(self):
        self.sent = []

    async def send(self, content, ephemeral=False):
        self.sent.append(("followup", content, ephemeral))


@pytest.mark.parametrize("deferred", [False, True])
def test_raising_handler_answers_privately(deferred, caplog):
    from recommender.console.bot import FAILED

    async def boom(interaction, rest):
        raise RuntimeError("db busy")

    b = ConsoleBot(BotState(enabled=True), handlers={"dm": boom})
    it = FakeInteraction(b)
    it.response, it.followup = FakeResponse2(deferred), FakeFollowup()
    asyncio.run(DmButton("1:loved").callback(it))
    sent = it.followup.sent if deferred else it.response.sent
    assert sent == [("followup" if deferred else "response", FAILED, True)]
    assert "dm handler failed" in caplog.text and "db busy" in caplog.text


# --- T5 review: real discord.py objects ---------------------------------------------------------------
def test_restart_uses_a_fresh_client_with_a_working_loop(monkeypatch):
    """A closed discord.py client can't log in again (loop left MISSING): each attempt needs a new one."""
    import aiohttp

    from recommender.console.bot import BotHolder
    holder = BotHolder(BotState(enabled=True))
    seen = []

    async def static_login(self, token):
        seen.append((holder.client, holder.client.loop is asyncio.get_running_loop()))
        if len(seen) == 1:
            raise aiohttp.ClientConnectionError("discord unreachable")
        raise discord.LoginFailure("stop here")

    monkeypatch.setattr(discord.http.HTTPClient, "static_login", static_login)

    async def no_sleep(s):
        pass

    asyncio.run(run_bot(holder.new, "tok", holder.state, sleep=no_sleep))
    (c1, loop_ok1), (c2, loop_ok2) = seen
    assert c1 is not c2 and loop_ok1 and loop_ok2
    assert c2.handlers is holder.handlers                    # handlers registered once, shared by all


def test_repeated_restarts_keep_the_first_down_time():
    now = [100.0]
    st = BotState(enabled=True, clock=lambda: now[0])
    st.up()
    outcomes = [OSError("a"), OSError("b"), OSError("c"), None]
    c = FakeClient(outcomes)

    async def tick(s):
        now[0] += s

    st.down()                                                # gateway lost at t=100
    asyncio.run(run_bot(c, "tok", st, sleep=tick))
    assert st.down_since == 100.0                            # not reset by each restart: no flapping


def _message(components, v2=False):
    from types import SimpleNamespace
    comps = [discord.components._component_factory(c) for c in components]
    return SimpleNamespace(id=1, flags=discord.MessageFlags._from_value(1 << 15 if v2 else 0),
                           components=comps, interaction_metadata=None)


def _interaction(bot, message, custom_id, component_type, values=None):
    from types import SimpleNamespace
    data = {"custom_id": custom_id, "component_type": component_type}
    if values is not None:
        data["values"] = values
    return SimpleNamespace(client=bot, message=message, data=data, response=FakeResponse(), user=None)


@pytest.mark.parametrize("v2", [False, True])
def test_dispatch_through_discord_view_store(v2):
    """A message sent earlier (before a restart) reaches our handler via discord.py's own dispatch."""
    got = []

    async def on_dm(interaction, rest):
        got.append(("dm", rest))

    async def on_dg(interaction, rest):
        got.append(("dg", rest, interaction.data.get("values")))

    b = ConsoleBot(BotState(enabled=True), handlers={"dm": on_dm, "dg": on_dg})
    asyncio.run(b.setup_hook())
    store = b._connection._view_store
    buttons = {"type": 1, "components": [
        {"type": 2, "style": 1, "label": "Loved it", "custom_id": "dm:42:loved"},
        {"type": 2, "style": 4, "label": "Stop these", "custom_id": "dm:42:stop"}]}
    select = {"type": 1, "components": [{"type": 3, "custom_id": "dg:7:1234", "placeholder": "Your answer",
                                         "options": [{"label": "Want it", "value": "want"},
                                                     {"label": "Seen it", "value": "seen"}]}]}

    async def go():
        store.dispatch_view(2, "dm:42:stop", _interaction(b, _message([buttons], v2), "dm:42:stop", 2))
        store.dispatch_view(3, "dg:7:1234", _interaction(b, _message([select], v2), "dg:7:1234", 3, ["seen"]))
        for _ in range(50):
            await asyncio.sleep(0.01)
            if len(got) == 2:
                break

    asyncio.run(go())
    assert ("dm", "42:stop") in got and ("dg", "7:1234", ["seen"]) in got


def test_dispatched_items_keep_the_real_look():
    from types import SimpleNamespace
    btn = discord.ui.Button(label="Loved it", style=discord.ButtonStyle.success, custom_id="dm:1:loved")
    item = asyncio.run(DmButton.from_custom_id(None, btn, DmButton.__discord_ui_compiled_template__.fullmatch("dm:1:loved")))
    assert item.item.label == "Loved it" and item.item.style == discord.ButtonStyle.success
    sel = discord.ui.Select(custom_id="dg:7:1", placeholder="Your answer",
                            options=[discord.SelectOption(label="Want it", value="want")])
    d = asyncio.run(DigestSelect.from_custom_id(None, sel, DigestSelect.__discord_ui_compiled_template__.fullmatch("dg:7:1")))
    assert [o.value for o in d.item.options] == ["want"] and d.item.placeholder == "Your answer"


def test_bad_custom_ids_fail_at_build_time():
    with pytest.raises(ValueError):
        DmButton("x" * 97)                                   # would exceed Discord's 100 characters
    with pytest.raises(ValueError):
        DmButton("has space")


# --- T5 re-review --------------------------------------------------------------------------------------
def test_store_shutdown_runs_even_if_bot_close_is_cancelled(tmp_path, monkeypatch):
    from recommender.console import main as cmain
    from recommender.feedback.store import FeedbackStore
    flushed = []

    async def fake_run_bot(factory, token, state, **kw):
        factory()
        await asyncio.Event().wait()

    async def cancelled_close(self):
        raise asyncio.CancelledError()                # the close task was cancelled under us

    async def stops_soon(self, sockets=None):
        await asyncio.sleep(0.05)
        self.stop_signal = True

    monkeypatch.setattr(cmain, "run_bot", fake_run_bot)
    monkeypatch.setattr(ConsoleBot, "close", cancelled_close)
    monkeypatch.setattr(cmain._Server, "serve", stops_soon)
    monkeypatch.setattr(FeedbackStore, "shutdown", lambda self, timeout_s=3.0: flushed.append(True))
    cfg, secrets = _cfg_secrets(tmp_path, token="tok")
    assert asyncio.run(asyncio.wait_for(cmain.serve(cfg, secrets), 10)) == 0
    assert flushed == [True]


def test_ready_client_only_when_usable():
    from recommender.console.bot import BotHolder
    h = BotHolder(BotState(enabled=True))
    assert h.ready_client() is None                   # nothing built yet
    c = h.new()
    assert h.ready_client() is None                   # built, not logged in / not READY
    async def ready_then_closed():
        c._ready = asyncio.Event()
        c._ready.set()
        assert h.ready_client() is c
        await c.close()                               # e.g. run_bot's backoff after an error
        assert h.ready_client() is None

    asyncio.run(ready_then_closed())
