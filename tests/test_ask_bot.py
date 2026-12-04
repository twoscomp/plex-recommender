"""discord-ask T10: bot wiring, waiting and the command (plan §2.3, spec A1.1, A1.6, A2.1, A2.2, A7, A8.1, A9.4,
A10.4, K5). Fake Discord messages and interactions; real DB. No network."""

import asyncio
import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest
import yaml

from recommender.ask import render, texts
from recommender.ask import store as st
from recommender.ask.people import People
from recommender.ask.service import AskService
from recommender.config import Config, ConsoleSecrets
from recommender.console.bot import BotState, ConsoleBot, build_tree
from recommender.feedback.store import FeedbackStore

ROOT = Path(__file__).parent.parent
ASKER = "100000000000000001"
OTHER = "100000000000000002"
GUILD = "200000000000000001"
TODAY = dt.date(2026, 12, 9)


def cfg(**ask):
    ex = yaml.safe_load((ROOT / "config.example.yaml").read_text())
    ex["ask"] = {"enabled": True, "requests_enabled": True, **ask}
    ex["discord"]["guild_id"] = GUILD
    return Config.model_validate(ex)


class Sent:
    def __init__(self, channel, view=None, content=None):
        self.channel, self.id, self.views = channel, 900 + len(channel.sent), [view]
        self.content = content

    async def edit(self, view=None, **kw):
        self.channel.log.append("edit")
        self.views.append(view)


class Channel:
    def __init__(self, log):
        self.id, self.sent, self.log = 800, [], log

    async def send(self, content=None, view=None, **kw):
        self.log.append("send")
        m = Sent(self, view, content)
        self.sent.append(m)
        return m


def message(content, author=ASKER, log=None, bot=False, guild=None):
    log = log if log is not None else []
    return SimpleNamespace(content=content, guild=guild, channel=Channel(log),
                           author=SimpleNamespace(id=int(author), bot=bot, __str__=lambda self: "asker"))


class Response:
    def __init__(self, log):
        self.log, self.done, self.sent = log, False, []

    def is_done(self):
        return self.done

    async def send_message(self, content=None, view=None, ephemeral=False, **kw):
        self.log.append(("send", ephemeral))
        self.done = True
        self.sent.append((content, view, ephemeral))

    async def edit_message(self, view=None, **kw):
        self.log.append(("edit_message",))
        self.done = True
        self.sent.append((None, view, None))

    async def defer(self, ephemeral=False, **kw):
        self.log.append(("defer", ephemeral))
        self.done = True


class Interaction:
    def __init__(self, user=ASKER):
        self.log = []
        self.user = SimpleNamespace(id=int(user), __str__=lambda self: "asker")
        self.response = Response(self.log)
        self.edits = []
        self.followup = SimpleNamespace(send=self._follow)

    async def edit_original_response(self, view=None, **kw):
        self.log.append(("edit_original",))
        self.edits.append(view)

    async def _follow(self, content=None, view=None, ephemeral=False, **kw):
        self.log.append(("followup", ephemeral))


def text_of(view):
    return "\n".join(c.content for c in view.walk_children() if isinstance(c, discord.ui.TextDisplay))


class Recording(FeedbackStore):
    def __init__(self, db, log):
        super().__init__(db)
        self.calllog = log

    def write_now(self, fn, busy_ms=None):
        self.calllog.append("db")
        return super().write_now(fn, busy_ms)


def service(tmp_path, log=None, answers=(), model=True, member=True, users=None, **ask):
    from test_ask_answer import deps
    tmp_path.mkdir(parents=True, exist_ok=True)
    d, rec, _ = deps(tmp_path, answers=answers, model=model)
    db = d.db
    log = log if log is not None else []
    store = Recording(db, log)

    class Member:
        async def is_member(self, uid):
            log.append("member")
            return member
    people = People(db, lambda: users or [], [])
    svc = AskService(db=db, store=store, cfg=cfg(**ask), people=people, deps=d, membership=Member(),
                     model_on=model, names=lambda: ["Sam Viewer"], today=lambda: TODAY)
    return svc, db, rec, log


def asks(db):
    return [dict(r) for r in db.conn.execute("SELECT * FROM ask ORDER BY id")]


def run(coro):
    return asyncio.run(coro)


# --- acknowledgement first ------------------------------------------------------------------------------


def test_ack_is_first_call(tmp_path):
    svc, db, _, log = service(tmp_path)
    msg = message("help", log=log)
    run(svc.on_dm(msg))
    assert log[0] == "send" and log.index("send") < log.index("member") < log.index("db")
    assert text_of(msg.channel.sent[0].views[0]) == texts.ACK
    assert "**Ask me about films and shows" in text_of(msg.channel.sent[0].views[-1])
    assert len(msg.channel.sent) == 1                                   # one message, edited in place
    svc2, _, _, log2 = service(tmp_path / "s")
    it = Interaction()
    run(svc2.on_slash(it, "help"))
    assert it.log[0] == ("send", True) and "db" in log2 and log2.index("db") >= 0


def test_slash_every_reply_ephemeral(tmp_path):
    svc, db, _, _ = service(tmp_path)
    it = Interaction()
    run(svc.on_slash(it, "is Paper Lanterns on Plex?"))
    assert it.response.sent[0][2] is True and it.edits                   # ack ephemeral; the answer edits it
    off, _, _, _ = service(tmp_path / "o", enabled=False)
    it2 = Interaction()
    run(off.on_slash(it2, "help"))
    assert it2.response.sent[0][2] is True


def test_enabled_off_reply(tmp_path):
    svc, db, _, log = service(tmp_path, enabled=False)
    msg = message("help", log=log)
    run(svc.on_dm(msg))
    assert text_of(msg.channel.sent[0].views[0]) == texts.OFF and asks(db) == [] and "db" not in log
    long = message("x" * 501, log=log)
    run(service(tmp_path / "l")[0].on_dm(long))
    assert text_of(long.channel.sent[0].views[0]) == texts.TOO_LONG


def test_not_member_dm_one_message(tmp_path):
    svc, db, _, log = service(tmp_path, member=False)
    msg = message("help", log=log)
    run(svc.on_dm(msg))
    assert len(msg.channel.sent) == 1 and text_of(msg.channel.sent[0].views[-1]) == texts.NOT_MEMBER
    assert [a["outcome"] for a in asks(db)] == ["not_member"] and asks(db)[0]["question"] is None


def test_access_list(tmp_path):
    svc, db, _, _ = service(tmp_path, allow_discord_ids=[OTHER])
    msg = message("help")
    run(svc.on_dm(msg))
    assert text_of(msg.channel.sent[0].views[-1]) == texts.NOT_AVAILABLE
    assert [a["outcome"] for a in asks(db)] == ["not_allowed"]


def test_rate_limited_reply_time(tmp_path):
    svc, db, _, _ = service(tmp_path, per_10min=1)
    run(svc.on_dm(message("help")))
    m2 = message("help")
    run(svc.on_dm(m2))
    t = text_of(m2.channel.sent[0].views[-1])
    assert t.startswith("You've hit the question limit; try again at ") and t[-6:-1].count(":") == 1
    assert [a["outcome"] for a in asks(db)] == ["answered", "limited"]


def test_answer_saved_with_titles_and_finished(tmp_path):
    svc, db, _, _ = service(tmp_path)
    run(svc.on_dm(message("is Paper Lanterns on Plex?")))
    a = asks(db)[0]
    assert a["outcome"] == "answered" and a["kind"] == "status" and a["resolved"] == 1 and a["expires_at"]
    assert a["channel_id"] == "800" and a["message_id"]
    assert db.conn.execute("SELECT COUNT(*) FROM ask_title WHERE ask_id = ?", (a["id"],)).fetchone()[0] == 1


def test_model_calls_recorded_and_reserved(tmp_path):
    from test_ask_answer import LIST_PARSE, SUGGEST
    svc, db, rec, _ = service(tmp_path, answers=[LIST_PARSE, SUGGEST])
    run(svc.on_dm(message("what do I need to watch before Reckoning?")))
    a = asks(db)[0]
    assert a["model_calls"] == 2 and a["reserved_calls"] == 0 and a["model_label"]


# --- waiting, late answers, Try again ---------------------------------------------------------------------


def test_timeout_message_try_again(tmp_path, monkeypatch):
    svc, db, _, _ = service(tmp_path, timeout_s=1)
    import recommender.ask.service as S
    monkeypatch.setattr(S, "SEERR_MIN_S", 0)                              # deadline 1 s + 1 s grace

    def slow(*a, **k):
        import time
        time.sleep(2.5)
        raise AssertionError("never used")
    monkeypatch.setattr(S, "build_answer", slow)
    msg = message("something cosy for tonight")
    run(svc.on_dm(msg))
    view = msg.channel.sent[0].views[-1]
    assert texts.NO_MODEL in text_of(view)
    assert any(getattr(c, "custom_id", "") .endswith(":retry") for c in view.walk_children())
    a = asks(db)[0]
    assert a["outcome"] == "no_answer" and a["error"] == "timeout" and a["model_calls"] == 2   # reserved, counted


def test_late_answer_not_posted(tmp_path, monkeypatch):
    svc, db, _, _ = service(tmp_path)
    import recommender.ask.service as S
    real = S.build_answer

    def finish_first(*a, **k):
        db2 = svc.db
        db2.conn.execute("UPDATE ask SET outcome = 'no_answer' WHERE outcome = 'started'")   # someone finished it
        db2.conn.commit()
        return real(*a, **k)
    monkeypatch.setattr(S, "build_answer", finish_first)
    msg = message("is Paper Lanterns on Plex?")
    run(svc.on_dm(msg))
    views = msg.channel.sent[0].views
    assert len(views) == 2 and texts.NO_MODEL in text_of(views[-1])     # the late answer dropped; no stuck ack
    assert db.conn.execute("SELECT COUNT(*) FROM ask_title").fetchone()[0] == 0


def test_try_again_counts_rate_limit(tmp_path, monkeypatch):
    svc, db, _, _ = service(tmp_path, per_10min=2, model=False)
    run(svc.on_dm(message("something cosy for tonight")))             # no model: no answer, Try again
    first = asks(db)[0]
    assert first["outcome"] == "no_answer"
    it = Interaction()
    run(svc.on_component(it, f"{first['id']}:retry"))
    rows = asks(db)
    assert len(rows) == 2 and rows[1]["retry_of"] == first["id"]
    it2 = Interaction()
    run(svc.on_component(it2, f"{first['id']}:retry"))
    assert asks(db)[-1]["outcome"] == "limited"                         # Try again counts toward the limit


def test_wrong_flag_only_asker(tmp_path):
    svc, db, _, _ = service(tmp_path)
    run(svc.on_dm(message("is Paper Lanterns on Plex?")))
    aid = asks(db)[0]["id"]
    other = Interaction(OTHER)
    run(svc.on_component(other, f"{aid}:wrong"))
    assert other.response.sent[0][0] == texts.NOT_YOURS and asks(db)[0]["wrong_at"] is None
    me = Interaction()
    run(svc.on_component(me, f"{aid}:wrong"))
    assert me.log[0] == ("defer", True) and ("followup", True) in me.log and asks(db)[0]["wrong_at"] is not None


def test_component_checks(tmp_path):
    svc, db, _, _ = service(tmp_path)
    for rest in ("x:wrong", "999:wrong", ""):
        it = Interaction()
        run(svc.on_component(it, rest))
        assert it.response.sent[0][0] == texts.EXPIRED
    run(svc.on_dm(message("is Paper Lanterns on Plex?")))
    aid = asks(db)[0]["id"]
    db.conn.execute("UPDATE ask SET expires_at = 1 WHERE id = ?", (aid,))
    db.conn.commit()
    it = Interaction()
    run(svc.on_component(it, f"{aid}:sel"))
    assert it.response.sent[0][0] == texts.EXPIRED
    svc.cfg.ask.enabled = False
    it = Interaction()
    run(svc.on_component(it, f"{aid}:wrong"))
    assert it.response.sent[0][0] == texts.OFF                          # switches read at click time


def test_replies_ignore_optout_quiet_hours_cap(tmp_path):
    svc, db, _, _ = service(tmp_path)
    db.conn.execute("INSERT INTO discord_optout (discord_user_id, reason, at) VALUES (?, 'stop', 1)", (ASKER,))
    db.conn.commit()
    msg = message("help")
    run(svc.on_dm(msg))
    assert "**Ask me about films" in text_of(msg.channel.sent[0].views[-1])
    assert db.conn.execute("SELECT COUNT(*) FROM prompt").fetchone()[0] == 0     # never a post-watch DM


def test_handler_failure_answers_privately(tmp_path, monkeypatch):
    svc, db, _, _ = service(tmp_path)
    import recommender.ask.service as S
    monkeypatch.setattr(S, "build_answer", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    it = Interaction()
    run(svc.on_slash(it, "is Paper Lanterns on Plex?"))
    assert texts.FAILED in text_of(it.edits[-1]) and asks(db)[0]["outcome"] == "failed"


def test_outage_paths_touch_only_v7_and_kv(tmp_path, monkeypatch):
    svc, db, _, _ = service(tmp_path, model=False)
    s = svc.deps.seerr
    import httpx
    svc.deps.seerr = type(s)("http://seerr.test", "k", transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    before = {t: db.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for (t,) in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'") if not t.startswith("ask")}
    run(svc.on_dm(message("is Paper Lanterns on Plex?")))
    run(svc.on_dm(message("something cosy")))
    after = {t: db.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in before}
    assert before == after


# --- the bot ----------------------------------------------------------------------------------------------


def test_guild_messages_never_handled():
    seen = []

    async def h(m):
        seen.append(m)
    b = ConsoleBot(BotState(enabled=True), {"ask_dm": h}, GUILD)
    run(b.on_message(message("hi", guild=object())))
    assert seen == []
    run(b.on_message(message("hi")))
    assert len(seen) == 1


def test_bots_and_self_ignored():
    seen = []

    async def h(m):
        seen.append(m)
    b = ConsoleBot(BotState(enabled=True), {"ask_dm": h}, GUILD)
    run(b.on_message(message("hi", bot=True)))
    b._connection.user = SimpleNamespace(id=int(ASKER))                 # the bot itself
    run(b.on_message(message("hi")))
    assert seen == []


def test_intents_default_allowed_mentions_none_unchanged():
    b = ConsoleBot(BotState(enabled=True), {}, GUILD)
    assert b.intents.value == discord.Intents.default().value and not b.intents.message_content
    am = b.allowed_mentions
    assert not am.everyone and not am.users and not am.roles


def test_command_guild_scoped_contexts_installs():
    b = ConsoleBot(BotState(enabled=True), {}, GUILD)

    async def h(i, q):
        return None
    tree = build_tree(b, GUILD, h)
    assert tree.get_commands() == []                                    # nothing global
    cmd = tree.get_command("ask", guild=discord.Object(id=int(GUILD)))
    assert cmd is not None and cmd.allowed_contexts.guild and not cmd.allowed_contexts.dm_channel
    assert not cmd.allowed_contexts.private_channel and cmd.allowed_installs.guild and not cmd.allowed_installs.user
    p = cmd.parameters[0]
    assert p.name == "question" and p.max_value == 500 and p.required          # string Range: max length


def test_setup_hook_builds_tree_only_with_ask_handler():
    async def h(i, q):
        return None
    with_ask = ConsoleBot(BotState(enabled=True), {"ask_slash": h}, GUILD)
    run(with_ask.setup_hook())
    assert with_ask.tree is not None
    without = ConsoleBot(BotState(enabled=True), {}, GUILD)
    run(without.setup_hook())
    assert without.tree is None


def test_dm_and_digest_handlers_unchanged(tmp_path):
    from recommender.console.main import build
    c = cfg()
    c.data_dir = tmp_path
    secrets = ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="a", plex_token="p", seerr_api_key="s",
                             discord_bot_token="b")
    app, sup, _ = build(c, secrets)
    h = app.state.bot.handlers
    assert {"dm", "dg", "dgc", "ak", "ask_dm", "ask_slash"} <= set(h)
    assert h["dm"].__name__ == "handle" and h["dg"].__name__ == "handle_select"
    assert {"ask_prune", "ask_warm"} <= set(sup.states())


def test_service_built_when_wired_even_if_disabled(tmp_path):
    from recommender.console.main import build
    c = cfg(enabled=False)
    c.data_dir = tmp_path
    secrets = ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="a", plex_token="p", seerr_api_key="s",
                             discord_bot_token="b")
    app, _, _ = build(c, secrets)
    assert app.state.ask is not None and app.state.ask.deps.model is None   # no LiteLLM key: no model
    c2 = cfg()
    c2.data_dir = tmp_path / "x"
    c2.data_dir.mkdir()
    app2, _, _ = build(c2, ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="a", plex_token="p", seerr_api_key="s"))
    assert app2.state.ask is None                                        # no bot token


def test_ask_commands_cli_syncs_one_guild():
    from recommender.cli import ask_commands
    calls = []

    class FakeClient(discord.Client):
        def __init__(self):
            super().__init__(intents=discord.Intents.default())

        async def login(self, token):
            calls.append(("login", token))
            self._connection.application_id = 1

        async def close(self):
            calls.append(("close",))

    synced = []

    async def fake_sync(self, *, guild=None):
        synced.append(guild.id if guild else None)
        return [SimpleNamespace(name=c.name) for c in self.get_commands(guild=guild)]
    orig = discord.app_commands.CommandTree.sync
    discord.app_commands.CommandTree.sync = fake_sync
    try:
        assert run(ask_commands("tok", GUILD, "sync", client_factory=FakeClient)) == 0
        assert run(ask_commands("tok", GUILD, "remove", client_factory=FakeClient)) == 0
    finally:
        discord.app_commands.CommandTree.sync = orig
    assert synced == [int(GUILD), int(GUILD)] and None not in synced          # never global
    assert ("login", "tok") in calls and calls.count(("close",)) == 2


# --- T10 first-pass additions (tester) --------------------------------------------------------------------


def _final(msg):
    return text_of(msg.channel.sent[0].views[-1])


def test_dm_ack_edited_for_every_refusal_kind(tmp_path):
    """One message, edited in place, for each refusal that comes after the acknowledgement."""
    cases = {}
    # not_member
    svc, db, _, _ = service(tmp_path / "a", member=False)
    m = message("help")
    run(svc.on_dm(m))
    cases["not_member"] = (m, texts.NOT_MEMBER, ["not_member"], db)
    # not_allowed
    svc, db, _, _ = service(tmp_path / "b", allow_discord_ids=[OTHER])
    m = message("help")
    run(svc.on_dm(m))
    cases["not_allowed"] = (m, texts.NOT_AVAILABLE, ["not_allowed"], db)
    # limited at a time
    svc, db, _, _ = service(tmp_path / "c", per_10min=1)
    run(svc.on_dm(message("help")))
    m = message("help")
    run(svc.on_dm(m))
    cases["limited"] = (m, "You've hit the question limit; try again at ", ["answered", "limited"], db)
    # limited for the day
    svc, db, _, _ = service(tmp_path / "d", per_day=1, per_10min=5)
    run(svc.on_dm(message("help")))
    m = message("help")
    run(svc.on_dm(m))
    cases["daily"] = (m, texts.LIMITED_TOMORROW, ["answered", "limited"], db)
    for name, (m, expect, outcomes, db) in cases.items():
        assert len(m.channel.sent) == 1, name                                  # no second message
        assert text_of(m.channel.sent[0].views[0]) == texts.ACK, name          # first the acknowledgement
        assert len(m.channel.sent[0].views) == 2, name                         # edited exactly once
        assert text_of(m.channel.sent[0].views[-1]).startswith(expect), name
        assert [a["outcome"] for a in asks(db)] == outcomes, name


def test_capped_answer_finished_with_error_capped(tmp_path):
    from test_ask_answer import LIST_PARSE, SUGGEST
    svc, db, rec, _ = service(tmp_path, answers=[LIST_PARSE, SUGGEST], model_calls_per_day=2, per_10min=5)
    run(svc.on_dm(message("what do I need to watch before Reckoning?")))
    assert asks(db)[0]["outcome"] == "answered" and asks(db)[0]["model_calls"] == 2
    n = len(rec.requests)
    m = message("something cosy for tonight")
    run(svc.on_dm(m))
    row = asks(db)[1]
    assert row["outcome"] == "answered" and row["error"] == "capped" and row["model_calls"] == 0
    assert len(m.channel.sent) == 1 and texts.CAPPED in _final(m) and len(rec.requests) == n


def test_capped_lookup_saved_and_expires(tmp_path):
    svc, db, _, _ = service(tmp_path, model_calls_per_day=2, per_10min=5)
    db.conn.execute("INSERT INTO ask (at, discord_user_id, via, outcome, model_calls) VALUES (?, ?, 'dm', 'answered', 2)",
                    (svc.clock(), OTHER))
    db.conn.commit()
    run(svc.on_dm(message("is Paper Lanterns on Plex?")))
    row = asks(db)[-1]
    assert row["outcome"] == "answered" and row["error"] == "capped" and row["expires_at"] and row["kind"] == "status"
    assert db.conn.execute("SELECT COUNT(*) FROM ask_title WHERE ask_id = ?", (row["id"],)).fetchone()[0] == 1


def test_router_lookup_reserves_model_calls_and_caps(tmp_path):
    """A status question the router answers can fall through to the model: it reserves too (T8 carry)."""
    svc, db, _, _ = service(tmp_path, model_calls_per_day=2, per_10min=5)
    run(svc.on_dm(message("is Paper Lanterns on Plex?")))
    assert asks(db)[0]["reserved_calls"] == 0 and asks(db)[0]["outcome"] == "answered"
    svc2, db2, _, _ = service(tmp_path / "m", model=False)
    run(svc2.on_dm(message("is Paper Lanterns on Plex?")))
    assert asks(db2)[0]["model_calls"] == 0                                        # no model: nothing reserved


def test_concurrency_slots_limit_model_calls():
    import threading
    import time
    from recommender.ask.model import AskModel
    from recommender.explainer.client import Answer
    state = {"now": 0, "max": 0}
    lock = threading.Lock()

    class Slow:
        def ask(self, messages, *, timeout_s):
            with lock:
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
            time.sleep(0.2)
            with lock:
                state["now"] -= 1
            return Answer("ok", data={"kind": "help"}, label="x")
    m = AskModel(Slow(), slots=threading.BoundedSemaphore(2))
    ts = [threading.Thread(target=lambda: m.parse("q", time.monotonic() + 30)) for _ in range(5)]
    for x in ts:
        x.start()
    for x in ts:
        x.join()
    assert state["max"] == 2


def test_lookup_never_waits_behind_model_questions(tmp_path):
    """The slots are held only around model calls: a lookup answers while every slot is taken (A7.4)."""
    import threading
    svc, db, _, _ = service(tmp_path, concurrency=1)
    slots = threading.BoundedSemaphore(1)
    svc.deps.model.slots = slots
    slots.acquire()                                                          # the model stage is full
    try:
        m = message("is Paper Lanterns on Plex?")
        run(asyncio.wait_for(svc.on_dm(m), 10))
    finally:
        slots.release()
    assert "Paper Lanterns" in _final(m)


def test_slash_retry_stays_slash_and_ephemeral(tmp_path):
    svc, db, _, log = service(tmp_path, model=False, per_10min=5)
    it = Interaction()
    run(svc.on_slash(it, "something cosy for tonight"))
    first = asks(db)[0]
    assert first["via"] == "slash" and first["outcome"] == "no_answer"
    assert not any(c == "member" for c in log)
    it2 = Interaction()
    run(svc.on_component(it2, f"{first['id']}:retry"))
    rows = asks(db)
    assert len(rows) == 2 and rows[1]["via"] == "slash" and rows[1]["retry_of"] == first["id"]
    assert it2.log[0] == ("edit_message",)                                         # the click edits the answer message
    assert it2.edits and not any(c[0] == "send" and c[1] is False for c in it2.log if len(c) > 1)
    assert "member" not in log                                                     # slash: no guild-member check
    assert text_of(it2.edits[-1])                                                  # final answer is posted


def test_dm_retry_checks_membership_again(tmp_path):
    svc, db, _, log = service(tmp_path, model=False, per_10min=5)
    run(svc.on_dm(message("something cosy for tonight", log=log)))
    first = asks(db)[0]
    n = log.count("member")
    run(svc.on_component(Interaction(), f"{first['id']}:retry"))
    assert log.count("member") == n + 1 and asks(db)[1]["via"] == "dm"


def test_retry_with_pruned_text_is_expired(tmp_path):
    svc, db, _, _ = service(tmp_path, model=False)
    run(svc.on_dm(message("something cosy for tonight")))
    aid = asks(db)[0]["id"]
    db.conn.execute("UPDATE ask SET question = NULL WHERE id = ?", (aid,))
    db.conn.commit()
    it = Interaction()
    run(svc.on_component(it, f"{aid}:retry"))
    assert it.response.sent[0][0] == texts.EXPIRED and len(asks(db)) == 1


def test_wrong_stays_open_seven_days_but_not_longer(tmp_path):
    svc, db, _, _ = service(tmp_path)
    run(svc.on_dm(message("is Paper Lanterns on Plex?")))
    aid = asks(db)[0]["id"]
    db.conn.execute("UPDATE ask SET expires_at = 1 WHERE id = ?", (aid,))        # answer's buttons expired
    db.conn.commit()
    it = Interaction()
    run(svc.on_component(it, f"{aid}:wrong"))
    assert asks(db)[0]["wrong_at"] is not None                                    # Wrong? still works
    db.conn.execute("UPDATE ask SET at = at - 8 * 86400, wrong_at = NULL WHERE id = ?", (aid,))
    db.conn.commit()
    it = Interaction()
    run(svc.on_component(it, f"{aid}:wrong"))
    assert it.response.sent[0][0] == texts.EXPIRED and asks(db)[0]["wrong_at"] is None


def test_select_confirm_cancel_are_stubbed_private(tmp_path):
    svc, db, _, _ = service(tmp_path)
    run(svc.on_dm(message("is Paper Lanterns on Plex?")))
    aid = asks(db)[0]["id"]
    for act in ("sel", "ok:5", "no:5"):
        it = Interaction()
        run(svc.on_component(it, f"{aid}:{act}"))
        assert it.response.sent[0][0] == texts.REQUESTS_UNAVAILABLE and it.response.sent[0][2] is True


def test_logs_carry_no_question_text(tmp_path, monkeypatch, caplog):
    import logging
    import recommender.ask.service as S
    svc, db, _, _ = service(tmp_path)
    monkeypatch.setattr(S, "build_answer", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("secret-question-xyz")))
    with caplog.at_level(logging.DEBUG):
        run(svc.on_dm(message("is Paper Lanterns on Plex?")))
    assert "Paper Lanterns" not in caplog.text and ASKER not in caplog.text


# --- membership --------------------------------------------------------------------------------------------


def test_membership_error_fails_closed_and_is_cached():
    from recommender.ask.people import Membership
    n = {"c": 0}

    async def boom(uid):
        n["c"] += 1
        raise RuntimeError(f"token abc for {uid}")
    m = Membership(boom)
    assert run(m.is_member(ASKER)) is False and run(m.is_member(ASKER)) is False
    assert n["c"] == 1                                                             # the failure is cached briefly


def test_membership_error_dm_gets_not_member_line(tmp_path):
    from recommender.ask.people import Membership
    svc, db, _, _ = service(tmp_path)

    async def boom(uid):
        raise ConnectionError("down")
    svc.membership = Membership(boom)
    m = message("help")
    run(svc.on_dm(m))
    assert _final(m) == texts.NOT_MEMBER and [a["outcome"] for a in asks(db)] == ["not_member"]


def _built(tmp_path, **ask):
    from recommender.console.main import build
    c = cfg(**ask)
    c.data_dir = tmp_path
    secrets = ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="a", plex_token="p", seerr_api_key="s",
                             discord_bot_token="b")
    return build(c, secrets)


def test_build_ask_membership_not_ready_notfound_and_other_errors(tmp_path):
    app, sup, _ = _built(tmp_path)
    ms = app.state.ask.membership
    # gateway client not ready: raises inside, so the answer is "not a member" (fail closed)
    assert run(ms.is_member("1")) is False
    holder = app.state.bot

    def fake_client(exc):
        async def fetch_member(uid):
            if exc is not None:
                raise exc
            return object()
        guild = SimpleNamespace(fetch_member=fetch_member)
        return SimpleNamespace(get_guild=lambda gid: guild, fetch_guild=None)
    holder.ready_client = lambda: fake_client(None)
    assert run(ms.is_member("2")) is True
    resp = SimpleNamespace(status=404, reason="Not Found")
    holder.ready_client = lambda: fake_client(discord.NotFound(resp, "unknown member"))
    assert run(ms.is_member("3")) is False
    resp5 = SimpleNamespace(status=500, reason="err")
    holder.ready_client = lambda: fake_client(discord.HTTPException(resp5, "boom"))
    assert run(ms.is_member("4")) is False                                         # other errors fail closed too


def test_build_ask_membership_uses_fetch_guild_when_not_cached(tmp_path):
    app, _, _ = _built(tmp_path)
    ms = app.state.ask.membership
    seen = []

    async def fetch_member(uid):
        seen.append(uid)

    async def fetch_guild(gid):
        return SimpleNamespace(fetch_member=fetch_member)
    app.state.bot.ready_client = lambda: SimpleNamespace(get_guild=lambda gid: None, fetch_guild=fetch_guild)
    assert run(ms.is_member("7")) is True and seen == [7]


# --- build_ask: wiring and the warm pass ------------------------------------------------------------------


def test_build_ask_wires_no_retry_seerr_and_handlers(tmp_path):
    from recommender.clients.seerr import SeerrAsk
    app, sup, _ = _built(tmp_path)
    svc = app.state.ask
    assert isinstance(svc.deps.seerr, SeerrAsk)
    assert svc.people._fetch.__self__ is svc.deps.seerr                           # the no-retry client, not the background one
    assert svc.deps.seerr.http.timeout is not None
    h = app.state.bot.handlers
    assert h["ask_dm"] == svc.on_dm and h["ask_slash"] == svc.on_slash and h["ak"] == svc.on_component
    assert svc.deps.model is None or svc.deps.model.slots._value == svc.cfg.ask.concurrency


def test_build_ask_warm_pass_gives_up_then_retries(tmp_path, monkeypatch):
    from test_ask_answer import snapshot_db
    from recommender.clients.base import ApiError
    import recommender.clients.tmdb as T
    from recommender.console.main import build
    fetched = []
    mode = {"fail": True}

    class FakeTmdb:
        def fetch(self, path, **kw):
            fetched.append(path)
            if mode["fail"]:
                raise ApiError("tmdb: HTTP 503", status=503)
            mt, tid = path.strip("/").split("/")
            return {"id": int(tid), "genres": [{"id": 18}], "vote_average": 7, "vote_count": 500, "title": f"m{tid}"}
    monkeypatch.setattr(T, "interactive_tmdb", lambda *a, **k: FakeTmdb())
    c = cfg()
    c.data_dir = tmp_path
    (tmp_path / "snap").mkdir()
    db = snapshot_db(tmp_path / "snap")
    secrets = ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="a", plex_token="p", seerr_api_key="s",
                             discord_bot_token="b")
    app, sup, _ = build(c, secrets, db=db)
    warm = sup._loops["ask_warm"].fn
    warm()
    assert len(fetched) == 3                                                       # gave up after 3 failures in a row
    n = len(fetched)
    warm()
    assert len(fetched) == n + 3                                                   # not marked done: tried again
    mode["fail"] = False
    warm()
    done = len(fetched)
    assert done > n + 3
    warm()
    assert len(fetched) == done                                                    # this snapshot is warmed: no refetch


# --- custom_id templates match what render builds ---------------------------------------------------------


def test_custom_id_templates_match_render_ids():
    from recommender.ask.answer import Answer
    from test_ask_render import mockup_answer, row
    from recommender.console.bot import AskButton, AskSelect
    ask_id = 10 ** 18 + 7                                                          # a large 19-digit id
    views = [render.answer_view(mockup_answer(), ask_id, TODAY),
             render.answer_view(Answer("no_model", text=texts.NO_MODEL, retry=True, wrong=True), ask_id, TODAY),
             render.text_view("x", ask_id, retry=True)]
    from recommender.ask.status import Quota
    r = row(1, "A", 2020, requestable=True)
    q = Quota(movie=None, tv=None) if False else None
    views.append(render.confirm_view(ask_id, 10 ** 18 + 9, [r], "me", None))
    ids = [c.custom_id for v in views for c in v.walk_children() if getattr(c, "custom_id", None)]
    assert any(i.endswith(":sel") for i in ids) and any(i.endswith(":retry") for i in ids)
    assert any(i.endswith(":wrong") for i in ids) and any(":no:" in i for i in ids)
    for i in ids:
        sel = AskSelect.__discord_ui_compiled_template__.fullmatch(i)
        btn = AskButton.__discord_ui_compiled_template__.fullmatch(i)
        assert (sel is None) != (btn is None), i                                   # exactly one template owns each id
        assert len(i) <= 100
        assert (sel or btn)["rest"] == i[len("ak:"):]


def test_custom_id_templates_reject_foreign_and_malformed():
    from recommender.console.bot import AskButton, AskSelect
    bt, st_ = AskButton.__discord_ui_compiled_template__, AskSelect.__discord_ui_compiled_template__
    for bad in ("ak:x:wrong", "ak:1:wrong\n", "ak:1:ok", "ak:1:ok:x", "ak:1:sel:9", "dm:1:wrong", "ak:1:wrong:extra",
                "ak:" + "9" * 20 + ":retry", "xak:1:retry"):
        assert bt.fullmatch(bad) is None, bad
    for bad in ("ak:1:retry", "ak:1:sel\n", "ak:x:sel", "ak:1:sel:2"):
        assert st_.fullmatch(bad) is None, bad


def test_dispatch_routes_ak_and_stays_private_without_handler():
    from recommender.console.bot import dispatch
    it = Interaction()
    it.client = SimpleNamespace(handlers={})
    run(dispatch("ak", "1:wrong", it))
    assert it.response.sent[0][2] is True                                         # "not active", private
    got = []

    async def h(i, rest):
        got.append(rest)
    it2 = Interaction()
    it2.client = SimpleNamespace(handlers={"ak": h})
    run(dispatch("ak", "1:wrong", it2))
    assert got == ["1:wrong"]


# --- T10 review fixes ---------------------------------------------------------------------------------------


class Busy(Recording):
    """write_now raises "database is locked" for the n-th call."""

    def __init__(self, db, log, fail_at):
        super().__init__(db, log)
        self.n, self.fail_at = 0, fail_at

    def write_now(self, fn, busy_ms=None):
        self.n += 1
        if self.n == self.fail_at:
            import sqlite3
            raise sqlite3.OperationalError("database is locked")
        return super().write_now(fn, busy_ms)


@pytest.mark.parametrize("fail_at,retry", [(1, False), (2, True)])        # 1: the claim, 2: the finish
def test_db_busy_edits_the_ack_once(tmp_path, fail_at, retry):
    svc, db, _, log = service(tmp_path)
    svc.store = Busy(db, log, fail_at)
    msg = message("is Paper Lanterns on Plex?")
    run(svc.on_dm(msg))
    assert len(msg.channel.sent) == 1                                    # one message, edited in place
    last = msg.channel.sent[0].views[-1]
    assert texts.FAILED in text_of(last)
    has_retry = any(getattr(c, "custom_id", "").endswith(":retry") for c in last.walk_children())
    assert has_retry is retry


def test_slash_ack_before_any_db(tmp_path):
    shared = []
    svc, db, _, _ = service(tmp_path, log=shared)
    it = Interaction()
    it.log = shared
    it.response.log = shared
    run(svc.on_slash(it, "is Paper Lanterns on Plex?"))
    assert shared[0] == ("send", True) and shared.index(("send", True)) < shared.index("db")


def test_wrong_answered_first_even_when_db_busy_and_expires_after_7_days(tmp_path):
    svc, db, _, log = service(tmp_path)
    run(svc.on_dm(message("is Paper Lanterns on Plex?")))
    aid = asks(db)[0]["id"]

    class AlwaysBusy(Recording):
        def write_now(self, fn, busy_ms=None):
            import sqlite3
            assert busy_ms is not None and busy_ms <= 1000
            raise sqlite3.OperationalError("database is locked")
    svc.store = AlwaysBusy(db, log)
    it = Interaction()
    run(svc.on_component(it, f"{aid}:wrong"))
    assert it.log[0] == ("defer", True) and ("followup", True) in it.log and asks(db)[0]["wrong_at"] is None
    old = svc.clock
    svc.clock = lambda: old() + 8 * 86400
    it2 = Interaction()
    run(svc.on_component(it2, f"{aid}:wrong"))
    assert it2.response.sent[0][0] == texts.EXPIRED


def test_retry_after_expiry_refused_and_dm_retry_keeps_message(tmp_path):
    svc, db, _, log = service(tmp_path, model=False)
    run(svc.on_dm(message("something cosy for tonight")))
    first = asks(db)[0]
    it = Interaction()
    it.message = SimpleNamespace(id=4242, channel=SimpleNamespace(id=800))
    run(svc.on_component(it, f"{first['id']}:retry"))
    second = asks(db)[1]
    assert second["channel_id"] == "800" and second["message_id"] == first["message_id"]
    assert log.count("member") == 2                                        # the DM retry checks membership again
    old = svc.clock
    svc.clock = lambda: old() + 3600
    it2 = Interaction()
    run(svc.on_component(it2, f"{second['id']}:retry"))
    assert it2.response.sent[0][0] == texts.EXPIRED


def test_limited_retry_keeps_the_try_again_button(tmp_path):
    svc, db, _, _ = service(tmp_path, per_10min=1, model=False)
    run(svc.on_dm(message("something cosy for tonight")))
    first = asks(db)[0]
    it = Interaction()
    run(svc.on_component(it, f"{first['id']}:retry"))
    view = it.edits[-1]
    assert "question limit" in text_of(view)
    assert any(getattr(c, "custom_id", "") == f"ak:{first['id']}:retry" for c in view.walk_children())


def test_system_dm_messages_ignored():
    seen = []

    async def h(m):
        seen.append(m)
    b = ConsoleBot(BotState(enabled=True), {"ask_dm": h}, GUILD)
    m = message("")
    m.type = discord.MessageType.call
    run(b.on_message(m))
    m2 = message("hi")
    m2.type = discord.MessageType.reply
    run(b.on_message(m2))
    assert seen == [m2]


def test_on_message_handler_failure_answers_once():
    async def boom(m):
        raise RuntimeError("x")
    b = ConsoleBot(BotState(enabled=True), {"ask_dm": boom}, GUILD)
    m = message("hi")
    run(b.on_message(m))
    assert len(m.channel.sent) == 1 and m.channel.sent[0].content


def test_tree_wrapper_failure_after_ack_follows_up():
    b = ConsoleBot(BotState(enabled=True), {}, GUILD)

    async def boom(i, q):
        await i.response.send_message("ack", ephemeral=True)
        raise RuntimeError("x")
    tree = build_tree(b, GUILD, boom)
    cmd = tree.get_command("ask", guild=discord.Object(id=int(GUILD)))
    it = Interaction()
    run(cmd.callback(it, "q"))
    assert ("followup", True) in it.log


def test_ask_commands_list_and_403():
    from recommender.cli import ask_commands

    class C(discord.Client):
        def __init__(self):
            super().__init__(intents=discord.Intents.default())

        async def login(self, token):
            self._connection.application_id = 1

        async def close(self):
            pass

    async def fetch(self, *, guild=None):
        return [SimpleNamespace(name="ask")]

    async def forbidden(self, *, guild=None):
        raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "missing access")
    o_fetch, o_sync = discord.app_commands.CommandTree.fetch_commands, discord.app_commands.CommandTree.sync
    discord.app_commands.CommandTree.fetch_commands, discord.app_commands.CommandTree.sync = fetch, forbidden
    try:
        assert run(ask_commands("tok", GUILD, "list", client_factory=C)) == 0
        assert run(ask_commands("tok", GUILD, "sync", client_factory=C)) == 1
    finally:
        discord.app_commands.CommandTree.fetch_commands, discord.app_commands.CommandTree.sync = o_fetch, o_sync


def test_question_kind_recorded_not_answer_shape(tmp_path):
    svc, db, _, _ = service(tmp_path, model=False)
    run(svc.on_dm(message("something cosy for tonight")))
    assert asks(db)[0]["kind"] is None                                   # no model: the kind isn't known
    run(svc.on_dm(message("is There Will Be Blood on Plex?")))
    assert asks(db)[1]["kind"] == "status"                              # not "not_found"



def test_try_again_works_after_a_failed_finish(tmp_path):
    svc, db, _, log = service(tmp_path)
    svc.store = Busy(db, log, 2)                                          # the finish write fails
    msg = message("is Paper Lanterns on Plex?")
    run(svc.on_dm(msg))
    aid = asks(db)[0]["id"]
    assert asks(db)[0]["expires_at"] is None
    svc.store = Recording(db, log)
    it = Interaction()
    run(svc.on_component(it, f"{aid}:retry"))
    assert it.log[0] == ("edit_message",) and asks(db)[-1]["retry_of"] == aid


def test_slash_retry_keeps_null_message_ids(tmp_path):
    svc, db, _, _ = service(tmp_path, model=False)
    run(svc.on_slash(Interaction(), "something cosy for tonight"))
    first = asks(db)[0]
    it = Interaction()
    it.message = SimpleNamespace(id=4242, channel=SimpleNamespace(id=800))
    run(svc.on_component(it, f"{first['id']}:retry"))
    second = asks(db)[1]
    assert second["via"] == "slash" and second["channel_id"] is None and second["message_id"] is None
