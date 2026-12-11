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


def make(tmp_path, channel=None, log_channel="300000000000000001", ready=True, enabled=True, owner=()):
    db = DB(tmp_path / "engine.db")
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                 "ask": {"enabled": enabled, "log_channel_id": log_channel,
                                         "owner_plex_ids": list(owner)}})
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


def request_row(db, ask_id, outcome="filed_approved", at=NOW - 30, seasons=None, title="Dune", year=2021, plex=501):
    cur = db.conn.execute(
        "INSERT INTO ask_request (ask_id, confirm_id, at, discord_user_id, plex_user_id, seerr_user_id, media_type, tmdb_id,"
        " title, year, seasons, source, outcome) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ask_id, ask_id, at, DISCORD_ID, plex, 12, "tv" if seasons else "movie", 438631, title, year,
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



# --- post-watch and digest answers (owner request 2026-12-04) -----------------------------------------------------
from recommender.ask.asklog import F_KEY, SETTLE_S, feedback_entry  # noqa: E402

S = SETTLE_S                      # answers are posted once settled: test rows are dated that much earlier


def fb_row(db, answer="loved", source="dm", plex=501, created=NOW - 20, updated=None, rec_id=None, media_type="movie",
           tmdb_id=603, season=0, ref_id=None, settled=True):
    if settled:
        created -= S
        updated = updated - S if updated is not None else None
    cur = db.conn.execute(
        "INSERT INTO feedback (source, ref_id, rec_id, media_type, tmdb_id, season, discord_user_id, plex_user_id, answer,"
        " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (source, ref_id if ref_id is not None else int(created), rec_id, media_type, tmdb_id, season, DISCORD_ID, plex,
         answer, created, updated if updated is not None else created))
    db.conn.commit()
    return cur.lastrowid


def seed_title(db, title="The Matrix", year=1999, tmdb_id=603, media_type="movie"):
    db.conn.execute("INSERT INTO seed (run_id, lane, media_type, tmdb_id, title, year) VALUES (1, 'movies', ?, ?, ?, ?)",
                    (media_type, tmdb_id, title, year))
    db.conn.commit()


def test_feedback_first_pass_no_backlog_then_new_answers(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    fb_row(db, created=NOW - 500)
    run(lg.post_pass())
    assert ch.sent == [] and kv_get(db.conn, F_KEY).endswith("|1")
    seed_title(db)
    f = fb_row(db)
    run(lg.post_pass())
    t = ch.sent[0]
    assert f"**#f{f}**" in t and "viewer one" in t and "post-watch DM" in t and "The Matrix (1999)" in t
    assert "**Loved it**" in t and "changed" not in t and DISCORD_ID not in t
    run(lg.post_pass())
    assert len(ch.sent) == 1                                   # posted once


def test_changed_answer_gets_its_own_line(tmp_path):
    lg, db, ch, clock = make(tmp_path)
    run(lg.post_pass())
    f = fb_row(db, answer="loved")
    run(lg.post_pass())
    db.conn.execute("UPDATE feedback SET answer = 'not_for_me', updated_at = ? WHERE id = ?", (NOW - 5 - S, f))
    db.conn.commit()
    run(lg.post_pass())
    assert len(ch.sent) == 2 and "changed to **Not for me**" in ch.sent[1] and f"**#f{f}**" in ch.sent[1]


def test_same_timestamp_ties_are_not_skipped(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    a = fb_row(db, created=NOW - 10)
    run(lg.post_pass())
    b = fb_row(db, created=NOW - 10, tmdb_id=604, ref_id=99)
    run(lg.post_pass())
    assert f"**#f{a}**" in ch.sent[0] and f"**#f{b}**" in ch.sent[1]


def test_digest_answers_are_posted_with_the_viewer_name_dm_pick_and_tv_season(tmp_path):
    """Owner 2026-12-04: "Viewer names in my admin area is fine": digest answers go to this owner-only log too."""
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    db.conn.execute("INSERT INTO run (id, started_at, kind, status) VALUES (1, ?, 'run', 'ok')", (NOW,))
    db.conn.execute("INSERT INTO recommendation (id, run_id, lane, media_type, tmdb_id, title, year, score, sources,"
                    " features, added_at, status) VALUES (7, 1, 'tv', 'tv', 1399, 'Show <@123456789012345678>', 2011, 1,"
                    " '[]', '{}', ?, 'added')", (NOW,))
    db.conn.commit()
    d = fb_row(db, source="digest", answer="want", rec_id=7, media_type="tv", tmdb_id=1399, season=2)
    fb_row(db, answer="loved", plex=None, rec_id=7, media_type="tv", tmdb_id=1399, season=2, ref_id=4)
    fb_row(db, answer="ok", tmdb_id=999, ref_id=5)                 # no title anywhere in the DB
    run(lg.post_pass())
    t = "\n".join(ch.sent)
    line = next(x for x in t.split("\n") if f"**#f{d}**" in x)
    assert "viewer one" in line and "digest" in line and "S2 · pick" in line and "**Want it**" in line
    assert "anonymous (not linked)" in t and "**Loved it**" in t and DISCORD_ID not in t
    assert "<@123456789012345678>" not in t and "movie tmdb 999" in t and "**It was OK**" in t


def test_title_from_cached_tmdb_details(tmp_path):
    from recommender.clients.tmdb import Tmdb
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    db.conn.execute("INSERT INTO http_cache (key, body, fetched_at) VALUES (?, ?, ?)",
                    (Tmdb.details_key("movie", 77), json.dumps({"title": "Cached *Film*", "release_date": "2004-05-01"}),
                     NOW))
    db.conn.commit()
    fb_row(db, tmdb_id=77)
    run(lg.post_pass())
    assert "Cached \\*Film\\* (2004)" in ch.sent[0]


def test_unsettled_answer_waits_and_a_late_commit_is_not_skipped(tmp_path):
    """updated_at is taken before a write that may wait on a busy DB: a row committed after a newer one, with the
    older time, must still be posted (finding 2 of the T23 review)."""
    lg, db, ch, clock = make(tmp_path)
    run(lg.post_pass())
    b = fb_row(db, created=NOW - 5, settled=False, tmdb_id=2, ref_id=2)   # B committed first, time T+0.2
    run(lg.post_pass())
    assert ch.sent == []                                                   # not settled yet
    a = fb_row(db, created=NOW - 6, settled=False, tmdb_id=1, ref_id=1)   # A commits late with the older time
    clock["now"] += S
    run(lg.post_pass())
    t = "\n".join(ch.sent)
    assert f"**#f{a}**" in t and f"**#f{b}**" in t and t.index(f"**#f{a}**") < t.index(f"**#f{b}**")


def test_a_queued_feedback_write_pauses_the_answer_lines(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    fb_row(db)
    lg.store.pending = lambda: 1
    run(lg.post_pass())
    assert ch.sent == []
    lg.store.pending = lambda: 0
    run(lg.post_pass())
    assert len(ch.sent) == 1


def test_existing_log_gains_feedback_cursor_without_backlog(tmp_path):
    """Live upgrade: q/r cursors already saved, no f cursor. Old answers are not posted; new ones are."""
    lg, db, ch, _ = make(tmp_path)
    db.conn.execute("INSERT INTO kv (key, value) VALUES (?, '0'), (?, '0')", (Q_KEY, R_KEY))
    db.conn.commit()
    fb_row(db, created=NOW - 900)
    run(lg.post_pass())
    assert ch.sent == []
    run(lg.post_pass())
    assert ch.sent == [] and kv_get(db.conn, F_KEY) is not None
    f = fb_row(db)
    run(lg.post_pass())
    assert len(ch.sent) == 1 and f"**#f{f}**" in ch.sent[0]


def test_feedback_line_is_prunable_log_entry():
    from recommender.ask.asklog import is_log_entry
    line = feedback_entry({"id": 3, "source": "dm", "answer": "loved", "media_type": "movie", "season": 0,
                           "rec_id": None, "created_at": NOW, "updated_at": NOW, "plex_user_id": 501}, "v", "T")
    assert is_log_entry(SimpleNamespace(author=SimpleNamespace(id=1), content=line, components=[], embeds=[]), 1)


# --- T23 edge cases ------------------------------------------------------------------------------------------------
import re  # noqa: E402

from recommender.ask.asklog import MAX_MESSAGES, _fcur, _fstr  # noqa: E402
from recommender.feedback.store import save_answer  # noqa: E402


def test_float_timestamp_round_trips_through_kv(tmp_path):
    ts = 1800000000.123456
    assert _fcur(_fstr((ts, 7))) == (ts, 7)
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    a = fb_row(db, created=ts, settled=False)
    lg.clock = lambda: ts + S
    run(lg.post_pass())
    assert len(ch.sent) == 1 and kv_get(db.conn, F_KEY) == f"{ts!r}|{a}"
    run(lg.post_pass())
    assert len(ch.sent) == 1                                   # exact float comparison: no repeat
    b = fb_row(db, created=ts, tmdb_id=1, ref_id=77, settled=False)   # same instant, next id
    run(lg.post_pass())
    assert len(ch.sent) == 2 and f"**#f{b}**" in ch.sent[1] and f"**#f{a}**" not in ch.sent[1]


def test_burst_larger_than_max_messages_catches_up_without_loss_or_duplication(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    n = 60
    for i in range(n):
        a = ask_row(db, question="q" * 280)
        request_row(db, a, title="T" * 150)
        fb_row(db, created=NOW - 100 + i * 0.5, tmdb_id=1000 + i, ref_id=1000 + i)
    for _ in range(20):
        before = len(ch.sent)
        run(lg.post_pass())
        assert len(ch.sent) - before <= MAX_MESSAGES
        if len(ch.sent) == before:
            break
    text = "\n".join(ch.sent)
    assert len(ch.sent) > MAX_MESSAGES                        # it really did take several passes
    assert all(len(m) <= 2000 for m in ch.sent)
    ids = re.findall(r"\*\*#(f?\d+)\*\*", text)
    qs = [i for i in ids if not i.startswith("f")]
    fs = [i for i in ids if i.startswith("f")]
    assert len(fs) == n and len(set(fs)) == n
    assert len(qs) == 2 * n                                    # n questions + n requests (same ask ids)
    assert sorted(set(qs), key=int) == [str(i) for i in range(1, n + 1)]
    assert all(qs.count(str(i)) == 2 for i in range(1, n + 1))
    assert kv_get(db.conn, Q_KEY) == str(n) and kv_get(db.conn, R_KEY) == "60" and kv_get(db.conn, F_KEY).endswith(f"|{n}")


def test_busy_db_on_cursor_save_does_not_repost_feedback(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    real = lg.store.write_now
    lg.store.write_now = lambda fn, busy_ms=None: (_ for _ in ()).throw(RuntimeError("database is locked"))
    f = fb_row(db)
    run(lg.post_pass())
    assert len(ch.sent) == 1 and f"**#f{f}**" in ch.sent[0]
    run(lg.post_pass())
    run(lg.post_pass())
    assert len(ch.sent) == 1                                   # memory cursor holds
    assert kv_get(db.conn, F_KEY).endswith("|0")               # kv still behind (the first-pass value)
    lg.store.write_now = real
    run(lg.post_pass())                                        # quiet pass catches kv up
    assert len(ch.sent) == 1 and kv_get(db.conn, F_KEY).endswith(f"|{f}")
    g = fb_row(db, tmdb_id=2, ref_id=2)
    run(lg.post_pass())
    assert len(ch.sent) == 2 and f"**#f{g}**" in ch.sent[1]


def test_restart_resumes_from_saved_feedback_cursor(tmp_path):
    lg, db, ch, clock = make(tmp_path)
    run(lg.post_pass())
    a = fb_row(db)
    run(lg.post_pass())
    assert len(ch.sent) == 1
    lg2 = AskLog(db=db, store=FeedbackStore(db), cfg=lg.cfg, holder=lg.holder, clock=lambda: clock["now"])
    run(lg2.post_pass())
    assert len(ch.sent) == 1                                   # nothing reposted after a restart
    b = fb_row(db, tmdb_id=2, ref_id=2, created=NOW - 3)
    run(lg2.post_pass())
    assert len(ch.sent) == 2 and f"**#f{b}**" in ch.sent[1] and f"**#f{a}**" not in ch.sent[1]


def test_reclicking_the_same_answer_via_save_answer(tmp_path):
    """An identical re-click keeps updated_at (save_answer), so the log posts nothing for it."""
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    kw = dict(source="dm", ref_id=9, rec_id=None, discord_user_id=DISCORD_ID, plex_user_id=501, answer="loved",
              media_type="movie", tmdb_id=603, season=0)
    save_answer(db.conn, now=NOW - 30 - S, **kw)
    db.conn.commit()
    run(lg.post_pass())
    assert len(ch.sent) == 1 and "changed" not in ch.sent[0]
    save_answer(db.conn, now=NOW - 20 - S, **kw)               # identical answer again
    db.conn.commit()
    assert db.conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] == 1
    assert db.conn.execute("SELECT updated_at FROM feedback").fetchone()[0] == NOW - 30 - S
    run(lg.post_pass())
    # an unchanged re-click must not log a misleading "changed to" line
    assert len(ch.sent) == 1, f"spurious line for an identical re-click: {ch.sent[1:]}"


def test_changed_answer_via_save_answer_is_one_changed_line(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    kw = dict(source="dm", ref_id=9, rec_id=None, discord_user_id=DISCORD_ID, plex_user_id=501,
              media_type="movie", tmdb_id=603, season=0)
    save_answer(db.conn, now=NOW - 30 - S, answer="loved", **kw)
    db.conn.commit()
    run(lg.post_pass())
    save_answer(db.conn, now=NOW - 20 - S, answer="ok", **kw)
    db.conn.commit()
    run(lg.post_pass())
    run(lg.post_pass())
    assert len(ch.sent) == 2 and "changed to **It was OK**" in ch.sent[1]


def test_unlinked_viewer_missing_title_and_no_discord_id(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    fb_row(db, plex=None, tmdb_id=424242, media_type=None)
    fb_row(db, plex=999, tmdb_id=4, ref_id=4)                  # plex id with no identity row
    run(lg.post_pass())
    t = ch.sent[0]
    assert t.count("anonymous (not linked)") == 2
    assert "title tmdb 424242" in t and "movie tmdb 4" in t
    assert DISCORD_ID not in t and all(DISCORD_ID not in str(kw) for kw in ch.kw)


def test_ask_disabled_posts_nothing_and_writes_no_cursor(tmp_path):
    lg, db, ch, _ = make(tmp_path, enabled=False)
    fb_row(db)
    run(lg.post_pass())
    fb_row(db, tmdb_id=2, ref_id=2)
    run(lg.post_pass())
    assert ch.sent == [] and kv_get(db.conn, F_KEY) is None


# --- T23b: digest answers are logged too (owner-only channel) -------------------------------------------------------
@pytest.mark.parametrize("key,label", [("seen", "Seen it"), ("want", "Want it"), ("not_for_me", "Not for me")])
def test_digest_answer_labels(tmp_path, key, label):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    f = fb_row(db, answer=key, source="digest")
    run(lg.post_pass())
    assert len(ch.sent) == 1 and f"**#f{f}**" in ch.sent[0]
    assert f"**{label}**" in ch.sent[0] and "digest" in ch.sent[0] and "post-watch DM" not in ch.sent[0]
    assert "viewer one" in ch.sent[0]


def test_digest_answer_changed_via_save_answer_one_line_identical_reclick_none(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    kw = dict(source="digest", ref_id=7, rec_id=None, discord_user_id=DISCORD_ID, plex_user_id=501,
              media_type="movie", tmdb_id=603, season=0)
    save_answer(db.conn, now=NOW - 40 - S, answer="want", **kw)
    db.conn.commit()
    run(lg.post_pass())
    assert len(ch.sent) == 1 and "**Want it**" in ch.sent[0] and "changed" not in ch.sent[0]
    save_answer(db.conn, now=NOW - 30 - S, answer="want", **kw)        # identical re-click
    db.conn.commit()
    run(lg.post_pass())
    assert len(ch.sent) == 1
    save_answer(db.conn, now=NOW - 20 - S, answer="seen", **kw)        # a real change
    db.conn.commit()
    run(lg.post_pass())
    run(lg.post_pass())
    assert len(ch.sent) == 2 and "changed to **Seen it**" in ch.sent[1] and ch.sent[1].count("changed to") == 1
    assert DISCORD_ID not in "\n".join(ch.sent)


def test_mixed_dm_and_digest_answers_post_in_updated_at_id_order_without_loss(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    a = fb_row(db, source="dm", created=NOW - 50, tmdb_id=1, ref_id=1)
    b = fb_row(db, source="digest", answer="want", created=NOW - 40, tmdb_id=2, ref_id=2)
    c = fb_row(db, source="digest", answer="seen", created=NOW - 40, tmdb_id=3, ref_id=3)   # same instant: id breaks the tie
    d = fb_row(db, source="dm", answer="ok", created=NOW - 45, tmdb_id=4, ref_id=4)
    e = fb_row(db, source="digest", answer="not_for_me", created=NOW - 30, tmdb_id=5, ref_id=5)
    run(lg.post_pass())
    run(lg.post_pass())
    ids = re.findall(r"\*\*#f(\d+)\*\*", "\n".join(ch.sent))
    assert ids == [str(x) for x in (a, d, b, c, e)]
    assert kv_get(db.conn, F_KEY).endswith(f"|{e}")


def test_first_pass_cursor_counts_digest_rows_no_backlog(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    fb_row(db, source="dm", created=NOW - 900, tmdb_id=1, ref_id=1)
    old = fb_row(db, source="digest", answer="want", created=NOW - 600, tmdb_id=2, ref_id=2)   # newest, and a digest row
    run(lg.post_pass())
    run(lg.post_pass())
    assert ch.sent == [] and kv_get(db.conn, F_KEY).endswith(f"|{old}")
    new = fb_row(db, source="digest", answer="seen", created=NOW - 5, tmdb_id=3, ref_id=3)
    run(lg.post_pass())
    assert len(ch.sent) == 1 and f"**#f{new}**" in ch.sent[0] and f"**#f{old}**" not in ch.sent[0]


def test_upgrade_with_existing_cursors_does_not_backlog_old_digest_answers(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    db.conn.execute("INSERT INTO kv (key, value) VALUES (?, '0'), (?, '0')", (Q_KEY, R_KEY))
    db.conn.commit()
    fb_row(db, source="digest", answer="want", created=NOW - 900, tmdb_id=1, ref_id=1)
    fb_row(db, source="digest", answer="seen", created=NOW - 800, tmdb_id=2, ref_id=2)
    run(lg.post_pass())
    run(lg.post_pass())
    assert ch.sent == [] and kv_get(db.conn, F_KEY) is not None
    f = fb_row(db, source="digest", answer="not_for_me", tmdb_id=3, ref_id=3)
    run(lg.post_pass())
    assert len(ch.sent) == 1 and f"**#f{f}**" in ch.sent[0] and "**Not for me**" in ch.sent[0]


def test_digest_unlinked_viewer_is_anonymous_and_no_discord_id(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    fb_row(db, source="digest", answer="want", plex=None, tmdb_id=8, ref_id=8)
    fb_row(db, source="digest", answer="seen", tmdb_id=9, ref_id=9)
    run(lg.post_pass())
    t = "\n".join(ch.sent)
    assert "anonymous (not linked)" in t and "viewer one" in t
    assert DISCORD_ID not in t and all(DISCORD_ID not in str(kw) for kw in ch.kw)
    assert all(kw.get("allowed_mentions") is not None for kw in ch.kw)


def test_asklog_show_answer_label():
    from recommender.ask.asklog import feedback_entry
    r = {"id": 4, "source": "dm", "answer": "loved", "media_type": "tv", "season": 0, "rec_id": None,
         "updated_at": 100.0, "created_at": 100.0}
    line = feedback_entry(r, "viewer", "The Capture")
    assert "**Loving it**" in line and "S0" not in line
    old = feedback_entry({**r, "season": 2}, "viewer", "The Capture")
    assert "**Loved it**" in old and "S2" in old


def test_feedback_stream_season0_show_answer_uses_show_label_no_s0(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    seed_title(db, title="The Capture", year=2019, tmdb_id=777, media_type="tv")
    fb_row(db, answer="loved", media_type="tv", tmdb_id=777, season=0)
    fb_row(db, answer="loved", media_type="tv", tmdb_id=777, season=2, plex=502, ref_id=99)
    run(lg.post_pass())
    t = "\n".join(ch.sent)
    assert "**Loving it**" in t and "**Loved it**" in t and "S0" not in t and "S2" in t


# --- the owner's own usage isn't posted (owner request 2026-12-10) ---------------------------------------------------
def test_owner_rows_not_posted_but_cursors_move(tmp_path):
    lg, db, ch, _ = make(tmp_path, owner=[777])
    run(lg.post_pass())
    mine = ask_row(db, plex=777, question="owner question")
    theirs = ask_row(db, question="viewer question")
    req = request_row(db, mine, plex=777, title="Owner Pick")
    run(lg.post_pass())
    assert len(ch.sent) == 1 and "viewer question" in ch.sent[0]
    assert "owner question" not in ch.sent[0] and "Owner Pick" not in ch.sent[0] and f"**#{mine}**" not in ch.sent[0]
    assert kv_get(db.conn, Q_KEY) == str(theirs) and kv_get(db.conn, R_KEY) == str(req)


def test_only_owner_rows_sends_nothing_and_moves_on(tmp_path):
    lg, db, ch, _ = make(tmp_path, owner=[777])
    run(lg.post_pass())
    last = [ask_row(db, plex=777) for _ in range(3)][-1]
    run(lg.post_pass())
    assert ch.sent == [] and kv_get(db.conn, Q_KEY) == str(last)
    run(lg.post_pass())
    assert ch.sent == []


def test_many_owner_rows_never_block_the_queue(tmp_path):
    lg, db, ch, _ = make(tmp_path, owner=[777])
    run(lg.post_pass())
    for _ in range(250):
        ask_row(db, plex=777)
    other = ask_row(db, question="viewer question")
    for _ in range(3):
        run(lg.post_pass())
    assert len(ch.sent) == 1 and f"**#{other}**" in ch.sent[0]


def test_owner_feedback_not_posted(tmp_path):
    lg, db, ch, _ = make(tmp_path, owner=[777])
    run(lg.post_pass())
    seed_title(db)
    fb_row(db, plex=777, ref_id=1)
    f = fb_row(db, plex=501, ref_id=2)
    run(lg.post_pass())
    assert len(ch.sent) == 1 and f"**#f{f}**" in ch.sent[0] and ch.sent[0].count("**#f") == 1
    run(lg.post_pass())
    assert len(ch.sent) == 1


def test_no_owner_configured_posts_everyone(tmp_path):
    lg, db, ch, _ = make(tmp_path)
    run(lg.post_pass())
    a = ask_row(db, plex=777, question="owner question")
    run(lg.post_pass())
    assert len(ch.sent) == 1 and f"**#{a}**" in ch.sent[0]
