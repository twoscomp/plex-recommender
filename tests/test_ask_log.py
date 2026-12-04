"""discord-ask T22: the owner-only #ask-log. Fake Discord; real DB. No network."""

import asyncio
import datetime as dt
import json
from types import SimpleNamespace

import pytest

from recommender.ask.asklog import HOLD_S, MAX_LEN, Q_KEY, R_KEY, AskLog, question_entry, request_entry
from recommender.config import Config
from recommender.db import DB
from recommender.feedback.store import FeedbackStore, kv_get

NOW = 1_800_000_000.0
DISCORD_ID = "100000000000000777"


class Msg:
    def __init__(self, author_id, created, content="**#1** a log line", components=(), embeds=(), fail=False):
        self.author = SimpleNamespace(id=author_id)
        self.created_at = created
        self.content, self.components, self.embeds, self.fail = content, list(components), list(embeds), fail
        self.deleted = False

    async def delete(self):
        if self.fail:
            raise RuntimeError("discord down")
        self.deleted = True


class Channel:
    def __init__(self, fail=False, history=()):
        self.sent, self.kw, self.fail, self._history = [], [], fail, list(history)

    async def send(self, text, **kw):
        if self.fail:
            raise RuntimeError("discord down")
        self.sent.append(text)
        self.kw.append(kw)

    def history(self, limit=None, before=None, oldest_first=True):
        async def gen():
            for m in self._history:
                if before is None or m.created_at < before:
                    yield m
        return gen()


class Client:
    def __init__(self, channel):
        self.channel, self.user = channel, SimpleNamespace(id=1)

    def get_channel(self, cid):
        return self.channel


def make(tmp_path, channel=None, log_channel="300000000000000001", ready=True, enabled=True):
    db = DB(tmp_path / "engine.db")
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                 "ask": {"enabled": enabled, "log_channel_id": log_channel}})
    ch = channel or Channel()
    holder = SimpleNamespace(ready_client=lambda: Client(ch) if ready else None)
    clock = {"now": NOW}
    lg = AskLog(db=db, store=FeedbackStore(db), cfg=cfg, holder=holder, clock=lambda: clock["now"])
    db.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (501, 'viewer one', ?, 'seerr')",
                    (DISCORD_ID,))
    db.conn.commit()
    return lg, db, ch, clock


def ask_row(db, at=NOW - 60, outcome="answered", question="what should I watch tonight?", via="slash", plex=501,
            name="alex", kind="recommend", resolved=4, dropped=1, answer_ms=12000):
    cur = db.conn.execute(
        "INSERT INTO ask (at, discord_user_id, discord_name, plex_user_id, via, question, kind, outcome, resolved, dropped,"
        " answer_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (at, DISCORD_ID, name, plex, via, question, kind, outcome, resolved, dropped, answer_ms))
    db.conn.commit()
    return cur.lastrowid


def request_row(db, ask_id, outcome="filed_approved", at=NOW - 30, seasons=None, title="Dune", year=2021):
    cur = db.conn.execute(
        "INSERT INTO ask_request (ask_id, confirm_id, at, discord_user_id, plex_user_id, seerr_user_id, media_type, tmdb_id,"
        " title, year, seasons, source, outcome) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ask_id, ask_id, at, DISCORD_ID, 501, 12, "tv" if seasons else "movie", 438631, title, year,
         json.dumps(seasons) if seasons else None, "model", outcome))
    db.conn.commit()
    return cur.lastrowid


def run(c):
    return asyncio.run(c)


def test_first_pass_starts_at_now_no_backlog(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    ask_row(db)
    run(lg.post_pass())
    assert ch.sent == [] and kv_get(db.conn, Q_KEY) == "1" and kv_get(db.conn, R_KEY) == "0"
    a = ask_row(db)
    request_row(db, a)
    run(lg.post_pass())
    assert len(ch.sent) == 1 and f"**#{a}**" in ch.sent[0] and "request Dune (2021)" in ch.sent[0]


def test_entry_contents_and_no_discord_id(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    ask_row(db, name="al_ex @everyone", question="is <@123> *bold* on Plex?")
    ask_row(db, via="dm", plex=None, kind="status", resolved=None, answer_ms=None)
    run(lg.post_pass())
    t = ch.sent[0]
    assert "viewer one" in t and "/ask" in t and "recommend" in t and "4 matched, 1 dropped" in t and "12 s" in t
    assert "not linked" in t and "DM" in t
    assert DISCORD_ID not in t and "@everyone" not in t.replace("@​everyone", "")
    assert "\\*bold\\*" in t
    kw = ch.kw[0]
    am = kw["allowed_mentions"]
    assert (am.everyone, am.users, am.roles) == (False, False, False) and kw["suppress_embeds"] is True


def test_started_question_holds_the_queue_then_posts(tmp_path):
    lg, db, ch, clock = make(tmp_path)
    run(lg.post_pass())
    a1 = ask_row(db, outcome="started", at=NOW - 10)
    a2 = ask_row(db)
    run(lg.post_pass())
    assert ch.sent == []                                         # never skip past an unfinished question
    db.conn.execute("UPDATE ask SET outcome = 'answered' WHERE id = ?", (a1,))
    db.conn.commit()
    run(lg.post_pass())
    assert f"**#{a1}**" in ch.sent[0] and f"**#{a2}**" in ch.sent[0]
    a3 = ask_row(db, outcome="started", at=NOW - 10)
    clock["now"] = NOW + HOLD_S + 1                              # stuck: posted as it stands after the hold
    run(lg.post_pass())
    assert f"**#{a3}**" in ch.sent[-1] and "started" in ch.sent[-1]


def test_filing_request_holds_and_seasons_shown(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    a = ask_row(db)
    request_row(db, a, outcome="filing", seasons=[1, 2, 3], title="Severance")
    run(lg.post_pass())
    assert "request" not in "".join(ch.sent)
    db.conn.execute("UPDATE ask_request SET outcome = 'filed_approved'")
    db.conn.commit()
    run(lg.post_pass())
    assert "request Severance (2021) S1–3 as viewer one: filed_approved" in ch.sent[-1]


def test_failed_send_does_not_advance_and_retries(tmp_path):
    ch = Channel(fail=True)
    lg, db, _, _ = make(tmp_path, channel=ch)
    run(lg.post_pass())
    ask_row(db)
    with pytest.raises(RuntimeError):                            # raised: the supervisor backs off, /healthz ages it
        run(lg.post_pass())
    assert kv_get(db.conn, Q_KEY) == "0"
    ch.fail = False
    run(lg.post_pass())
    assert len(ch.sent) == 1 and kv_get(db.conn, Q_KEY) == "1"


def test_batched_under_the_limit_and_capped_per_pass(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    for i in range(80):
        ask_row(db, question="q" * 280)
    run(lg.post_pass())
    assert len(ch.sent) == 5 and all(len(m) <= MAX_LEN for m in ch.sent)
    while True:
        before = len(ch.sent)
        run(lg.post_pass())
        if len(ch.sent) == before:
            break
    joined = "\n".join(ch.sent)
    assert all(joined.count(f"**#{i}** ") == 1 for i in range(1, 81))                        # each exactly once


@pytest.mark.parametrize("kw", [{"log_channel": ""}, {"ready": False}, {"enabled": False}])
def test_nothing_without_channel_client_or_feature(tmp_path, kw):
    lg, db, ch, _ = make(tmp_path, **kw)
    run(lg.post_pass())
    ask_row(db)
    run(lg.post_pass())
    assert ch.sent == []


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    import recommender.ask.asklog as mod

    async def fast(s):
        return None
    monkeypatch.setattr(mod.asyncio, "sleep", fast)


def test_prune_deletes_only_own_old_messages(tmp_path):
    old = dt.datetime.fromtimestamp(NOW - 31 * 86400, dt.timezone.utc)
    new = dt.datetime.fromtimestamp(NOW - 5 * 86400, dt.timezone.utc)
    msgs = [Msg(1, old), Msg(2, old), Msg(1, new)]
    lg, db, ch, _ = make(tmp_path, channel=Channel(history=msgs))
    n = run(lg.prune_pass())
    assert n == 1 and msgs[0].deleted and not msgs[1].deleted and not msgs[2].deleted


def test_request_entry_without_viewer():
    r = {"ask_id": 3, "title": "Up", "year": None, "seasons": None, "outcome": "refused", "reason": "quota reached"}
    assert request_entry(r, None) == "**#3** ↳ request Up as their Seerr user: refused (quota reached)"


def test_question_text_cut():
    r = {"id": 1, "at": NOW, "discord_name": "a", "via": "dm", "kind": None, "outcome": "answered", "resolved": None,
         "dropped": None, "answer_ms": None, "error": None, "question": "x" * 1000}
    assert len(question_entry(r, None)) < 450


# --- extra edge cases (tester, T22) ---------------------------------------------------------------------------


def test_question_with_null_text_still_logs_a_line(tmp_path):
    """After 30 days the question text is pruned to NULL; the row (who, kind, outcome) is still logged."""
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    a = ask_row(db, question=None)
    run(lg.post_pass())
    assert len(ch.sent) == 1 and f"**#{a}**" in ch.sent[0] and "answered" in ch.sent[0] and "\n>" not in ch.sent[0]


def test_unknown_request_outcome_is_posted(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    a = ask_row(db)
    request_row(db, a, outcome="unknown")
    run(lg.post_pass())
    assert "request Dune (2021) as viewer one: unknown" in "\n".join(ch.sent)


def test_interleaved_rows_post_in_id_order_per_table(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    a1 = ask_row(db, at=NOW - 50)
    r1 = request_row(db, a1, at=NOW - 45, title="First")
    a2 = ask_row(db, at=NOW - 40)
    r2 = request_row(db, a2, at=NOW - 35, title="Second")
    run(lg.post_pass())
    text = "\n".join(ch.sent)
    qpos = [text.index(f"**#{i}** ") for i in (a1, a2)]
    rpos = [text.index(t) for t in ("request First", "request Second")]
    assert qpos == sorted(qpos) and rpos == sorted(rpos)
    assert kv_get(db.conn, Q_KEY) == str(a2) and kv_get(db.conn, R_KEY) == str(r2)


def test_fetch_channel_failure_does_not_advance_cursors(tmp_path):
    class Gone:
        user = SimpleNamespace(id=1)

        def get_channel(self, cid):
            return None

        async def fetch_channel(self, cid):
            raise RuntimeError("unknown channel")
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    a = ask_row(db)
    request_row(db, a)
    lg.holder = SimpleNamespace(ready_client=lambda: Gone())
    try:
        run(lg.post_pass())
    except RuntimeError:
        pass                                                      # raising is acceptable; losing rows is not
    assert kv_get(db.conn, Q_KEY) == "0" and kv_get(db.conn, R_KEY) == "0"
    lg.holder = SimpleNamespace(ready_client=lambda: Client(ch))
    run(lg.post_pass())
    assert len(ch.sent) == 1 and f"**#{a}**" in ch.sent[0]


def test_no_discord_id_even_without_a_discord_name(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    ask_row(db, name=None)
    ask_row(db, name=None, plex=None, via="dm")
    a = ask_row(db, name=None)
    request_row(db, a)
    run(lg.post_pass())
    text = "\n".join(ch.sent)
    assert "someone" in text and DISCORD_ID not in text and "\n".join(map(str, ch.kw)).find(DISCORD_ID) < 0


def test_cursor_save_failing_never_reposts(tmp_path):
    """The send succeeded but the DB is busy: the memory cursor moves, so the next pass doesn't send it again."""
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    ask_row(db)
    real = lg.store.write_now
    lg.store.write_now = lambda fn, busy_ms=None: (_ for _ in ()).throw(RuntimeError("database is locked"))
    run(lg.post_pass())
    run(lg.post_pass())
    assert len(ch.sent) == 1                                     # sent once, not once per pass
    lg.store.write_now = real
    run(lg.post_pass())
    assert kv_get(db.conn, Q_KEY) == "1" and len(ch.sent) == 1   # kv caught up, still once


def test_capped_question_held_then_posted_finished(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    a = ask_row(db, outcome="capped", at=NOW - 10, resolved=None, answer_ms=None)
    run(lg.post_pass())
    assert ch.sent == []
    db.conn.execute("UPDATE ask SET outcome = 'answered', answer_ms = 4000 WHERE id = ?", (a,))
    db.conn.commit()
    run(lg.post_pass())
    assert f"**#{a}**" in ch.sent[0] and "answered" in ch.sent[0] and "4 s" in ch.sent[0]


class GoneClient(Client):
    def __init__(self, channel, err):
        super().__init__(channel)
        self.err = err

    def get_channel(self, cid):
        return None

    async def fetch_channel(self, cid):
        raise self.err


@pytest.mark.parametrize("err", ["notfound", "forbidden"])
def test_unusable_channel_fails_the_pass_and_keeps_cursors(tmp_path, err):
    import discord
    resp = SimpleNamespace(status=404 if err == "notfound" else 403, reason="x")
    e = discord.NotFound(resp, "unknown channel") if err == "notfound" else discord.Forbidden(resp, "missing access")
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    ask_row(db)
    lg.holder = SimpleNamespace(ready_client=lambda: GoneClient(ch, e))
    with pytest.raises(type(e)):
        run(lg.post_pass())
    assert kv_get(db.conn, Q_KEY) == "0" and ch.sent == []


def test_prune_never_touches_other_bot_messages_and_stops(tmp_path):
    old = dt.datetime.fromtimestamp(NOW - 40 * 86400, dt.timezone.utc)
    digest = Msg(1, old, content="", components=["layout"])          # a Components V2 post (digest): never pruned
    pinned = Msg(1, old, content="🎬 **Meet twospicks**")             # an announcement: never pruned
    msgs = [digest, pinned] + [Msg(1, old) for _ in range(250)]
    lg, db, ch, _ = make(tmp_path, channel=Channel(history=msgs))
    assert run(lg.prune_pass()) == 200                                # PRUNE_MAX per pass
    assert not digest.deleted and not pinned.deleted
    bad = [Msg(1, old, fail=True), Msg(1, old)]
    (tmp_path / "b").mkdir()
    lg2, _, _, _ = make(tmp_path / "b", channel=Channel(history=bad))
    assert run(lg2.prune_pass()) == 0 and not bad[1].deleted          # a failed delete stops the pass


def test_log_channel_must_be_digits_and_not_the_digest():
    from recommender.config import Config
    base = {"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}}
    with pytest.raises(ValueError):
        Config.model_validate({**base, "ask": {"log_channel_id": "general"}})
    with pytest.raises(ValueError):
        Config.model_validate({**base, "ask": {"log_channel_id": "5"}, "discord": {"digest_channel_id": "5"}})
    assert Config.model_validate({**base, "ask": {"log_channel_id": " 7 "}}).ask.log_channel_id == "7"


def test_urls_in_questions_never_link(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    ask_row(db, question="is https://evil.example/x on Plex?")
    run(lg.post_pass())
    assert "https://" not in ch.sent[0] and "https:\u200b//" in ch.sent[0]


def test_loop_age_watched():
    from recommender.console.health import LOOP_MAX_AGE
    assert LOOP_MAX_AGE["ask_log"] == 30 * 60


def test_quiet_passes_write_nothing(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    ask_row(db)
    run(lg.post_pass())                                          # sends and saves
    calls = []
    real = lg.store.write_now
    lg.store.write_now = lambda fn, busy_ms=None: (calls.append(1), real(fn, busy_ms))[1]
    run(lg.post_pass())
    run(lg.post_pass())
    assert calls == [] and len(ch.sent) == 1                     # no write-lock traffic while nothing happens


def test_digest_check_ignores_stray_spaces():
    from recommender.config import Config
    base = {"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}}
    with pytest.raises(ValueError):
        Config.model_validate({**base, "ask": {"log_channel_id": "5"}, "discord": {"digest_channel_id": " 5 "}})

