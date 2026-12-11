"""discord-ask T1: schema v7 and the ask store helpers. No network."""

import datetime as dt
import sqlite3
import threading

import pytest

import recommender.db as dbmod
from recommender.ask import store as st
from recommender.ask.store import Limits
from recommender.db import DB, SCHEMA
from recommender.feedback.schedule import TZ
from recommender.feedback.store import FeedbackStore

ALTERED_LATER = {"recommendation", "ask"}   # tables a later version ALTERs (v9: kind; v10: ask-discuss)

NOW = dt.datetime(2026, 12, 9, 12, 0, tzinfo=TZ).timestamp()
U = "100000000000000001"          # synthetic Discord ids
V = "100000000000000002"
V7_TABLES = {"ask", "ask_title", "ask_confirm", "ask_request"}


def _v6_db(p):
    c = sqlite3.connect(p)
    for script in SCHEMA[:6]:
        c.executescript(script)
    c.execute("PRAGMA user_version = 6")
    c.execute("INSERT INTO run (started_at, kind, status) VALUES (1, 'run', 'ok')")
    c.execute("INSERT INTO explanation_attempt (at, run_id, media_type, tmdb_id, origin, outcome)"
              " VALUES (1, 1, 'movie', 5, 'batch', 'ok')")
    c.commit()
    c.close()


@pytest.fixture
def fs(tmp_path):
    return FeedbackStore(DB(tmp_path / "e.db"))


def claim(fs, who=U, now=NOW, needs_model=False, limits=Limits(), **kw):
    return fs.write_now(lambda c: st.claim_question(c, discord_user_id=who, via="dm", question="q?", now=now,
                                                    limits=limits, needs_model=needs_model, **kw))


def finish(fs, ask_id, outcome="answered", **kw):
    return fs.write_now(lambda c: st.finish_question(c, ask_id, outcome, **kw))


# --- migration ---------------------------------------------------------------------------------------


def test_v6_to_v7_on_fixture_db(tmp_path):
    p = tmp_path / "e.db"
    _v6_db(p)
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA) >= 7
    tables = {r[0] for r in d.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert V7_TABLES <= tables
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_attempt").fetchone()[0] == 1     # v6 data kept
    assert sqlite3.connect(tmp_path / "e.db.pre-v7").execute("PRAGMA user_version").fetchone()[0] == 6
    idx = {r[0] for r in d.conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"ask_user_at", "ask_at", "ask_request_once", "ask_request_at", "ask_confirm_ask"} <= idx
    for t in V7_TABLES:
        assert "trigger" not in {r[1] for r in d.conn.execute(f"PRAGMA table_info({t})")}


def test_v7_is_additive_v6_definitions_unchanged(tmp_path):
    p = tmp_path / "e.db"
    _v6_db(p)
    before = dict(sqlite3.connect(p).execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
    DB(p).conn.close()
    after = dict(sqlite3.connect(p).execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
    assert all(after[k] == v for k, v in before.items() if k not in ALTERED_LATER)   # v9 ALTERs recommendation
    assert not any("CHECK" in (sql or "").upper() for k, sql in after.items() if k.startswith("ask"))


def test_v7_idempotent(tmp_path):
    p = tmp_path / "e.db"
    _v6_db(p)
    DB(p).conn.close()
    before = sorted(tuple(r) for r in sqlite3.connect(p).execute("SELECT type, name, sql FROM sqlite_master"))
    mtime = (tmp_path / "e.db.pre-v7").stat().st_mtime
    for _ in range(3):
        DB(p).conn.close()
    assert sorted(tuple(r) for r in sqlite3.connect(p).execute("SELECT type, name, sql FROM sqlite_master")) == before
    assert (tmp_path / "e.db.pre-v7").stat().st_mtime == mtime


def test_engine_v6_code_runs_on_v7(tmp_path, monkeypatch):
    p = tmp_path / "e.db"
    _v6_db(p)
    DB(p).conn.close()
    monkeypatch.setattr(dbmod, "SCHEMA", SCHEMA[:6])
    old = DB(p)                                                   # the deployed 65b652f engine
    assert old.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)
    rid = old.start_run("run")
    assert old.conn.execute("SELECT COUNT(*) FROM run WHERE id = ?", (rid,)).fetchone()[0] == 1


def test_key_columns_refuse_nulls(tmp_path):
    d = DB(tmp_path / "e.db")
    bad = ["INSERT INTO ask (at, discord_user_id, via, outcome) VALUES (1, NULL, 'dm', 'started')",
           "INSERT INTO ask (at, discord_user_id, via, outcome) VALUES (1, 'u', 'dm', NULL)",
           "INSERT INTO ask_title (ask_id, media_type, tmdb_id, pos, title, source, status, shown, requestable)"
           " VALUES (1, 'movie', NULL, 0, 't', 'model', 'not_here', 1, 1)",
           "INSERT INTO ask_confirm (ask_id, at, titles, state) VALUES (1, 1, '[]', NULL)",
           "INSERT INTO ask_request (ask_id, confirm_id, at, discord_user_id, plex_user_id, seerr_user_id, media_type,"
           " tmdb_id, title, source, outcome) VALUES (1, 1, 1, 'u', 1, NULL, 'movie', 1, 't', 'model', 'filing')"]
    for sql in bad:
        with pytest.raises(sqlite3.IntegrityError):
            d.conn.execute(sql)
    d.conn.rollback()


# --- claims and limits -------------------------------------------------------------------------------


def test_claim_records_started_and_reserves_model_calls(fs):
    c = claim(fs, needs_model=True)
    assert c.outcome == "started"
    q = fs.db.conn.execute("SELECT * FROM ask WHERE id = ?", (c.ask_id,)).fetchone()
    assert q["reserved_calls"] == 2 and q["question"] == "q?" and q["via"] == "dm"
    assert claim(fs, now=NOW + 1).outcome == "started"
    assert fs.db.conn.execute("SELECT reserved_calls FROM ask ORDER BY id DESC").fetchone()[0] == 0


def test_short_window_limit_and_retry_time(fs):
    for i in range(5):
        assert claim(fs, now=NOW + i).outcome == "started"
    c = claim(fs, now=NOW + 10)
    assert c.outcome == "limited" and c.retry_at == NOW + 600 and not c.daily
    assert claim(fs, who=V, now=NOW + 10).outcome == "started"           # per person
    assert claim(fs, now=NOW + 601).outcome == "started"                 # the oldest left the window


def test_rejected_calls_nothing(fs):
    for i in range(5):
        claim(fs, now=NOW + i)
    c = claim(fs, now=NOW + 10, needs_model=True)
    q = fs.db.conn.execute("SELECT outcome, reserved_calls FROM ask WHERE id = ?", (c.ask_id,)).fetchone()
    assert tuple(q) == ("limited", 0)
    # limited rows don't count toward the next window
    assert claim(fs, now=NOW + 601).outcome == "started"


def test_refusals_dont_count(fs):
    for outcome in ("off", "not_allowed", "not_member"):
        for i in range(6):
            fs.write_now(lambda c: st.record_refusal(c, outcome=outcome, discord_user_id=U, via="dm", now=NOW + i))
    assert claim(fs, now=NOW + 10).outcome == "started"
    assert fs.db.conn.execute("SELECT COUNT(*) FROM ask WHERE question IS NOT NULL AND outcome = 'off'").fetchone()[0] == 0
    with pytest.raises(ValueError):
        fs.write_now(lambda c: st.record_refusal(c, outcome="limited", discord_user_id=U, via="dm", now=NOW))


def test_daily_limit_and_owner_daily_limit(fs):
    lim = Limits(per_10min=100, per_day=3, owner_per_day=5)
    for i in range(3):
        assert claim(fs, now=NOW + i * 700, limits=lim).outcome == "started"
    c = claim(fs, now=NOW + 3000, limits=lim)
    assert c.outcome == "limited" and c.daily
    assert claim(fs, now=NOW + 3000, limits=lim, is_owner=True).outcome == "started"     # owner: 5
    assert claim(fs, now=NOW + 3100, limits=lim, is_owner=True).outcome == "started"     # 5 counted
    assert claim(fs, now=NOW + 3200, limits=lim, is_owner=True).outcome == "limited"
    tomorrow = dt.datetime(2026, 12, 10, 0, 1, tzinfo=TZ).timestamp()
    assert claim(fs, now=tomorrow, limits=lim).outcome == "started"


def test_claim_chicago_day_dst(fs):
    """The day boundary is Chicago midnight, also across the March DST change."""
    lim = Limits(per_10min=100, per_day=1)
    before = dt.datetime(2027, 3, 13, 23, 30, tzinfo=TZ).timestamp()     # the night before DST starts
    after = dt.datetime(2027, 3, 14, 0, 30, tzinfo=TZ).timestamp()
    assert claim(fs, now=before, limits=lim).outcome == "started"
    assert claim(fs, now=after, limits=lim).outcome == "started"
    late = dt.datetime(2027, 3, 14, 23, 50, tzinfo=TZ).timestamp()
    assert claim(fs, now=late, limits=lim).outcome == "limited"
    assert st.day_start(late) == after - 1800


def test_model_call_reservation_cap(fs):
    lim = Limits(per_10min=100, per_day=100, model_calls_per_day=5)
    a = claim(fs, needs_model=True, limits=lim)
    b = claim(fs, who=V, needs_model=True, limits=lim, now=NOW + 1)
    assert (a.outcome, b.outcome) == ("started", "started")
    assert claim(fs, needs_model=True, limits=lim, now=NOW + 2).outcome == "capped"     # 4 reserved + 2 > 5
    assert claim(fs, needs_model=False, limits=lim, now=NOW + 3).outcome == "started"   # no-model kinds still work
    finish(fs, a.ask_id, model_calls=1)                                                # actual count replaces 2
    assert st.calls_today(fs.db.conn, NOW + 4) == 3
    assert claim(fs, needs_model=True, limits=lim, now=NOW + 5).outcome == "started"


def test_stale_started_swept_keeps_calls_counted(fs):
    """A swept question's calls may still have been made and billed: its reservation becomes actual calls."""
    lim = Limits(model_calls_per_day=4)
    a = claim(fs, needs_model=True, limits=lim)
    b = claim(fs, who=V, needs_model=True, limits=lim, now=NOW + 60)
    assert b.outcome == "started"                                             # 2 + 2 <= 4
    c = claim(fs, who=V, needs_model=True, limits=lim, now=NOW + st.STALE_S + 1)
    assert c.outcome == "capped"                                              # a swept (2 kept) + b reserved 2
    q = fs.db.conn.execute("SELECT outcome, error, reserved_calls, model_calls FROM ask WHERE id = ?",
                           (a.ask_id,)).fetchone()
    assert tuple(q) == ("no_answer", "stale", 0, 2)
    assert st.calls_today(fs.db.conn, NOW + st.STALE_S + 1) == 4


def test_claim_rate_limits_atomic(tmp_path):
    """Two threads claiming at once with a limit of 1: exactly one gets through."""
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    lim = Limits(per_10min=1)
    barrier, out = threading.Barrier(2), []

    def go():
        barrier.wait()
        out.append(claim(fs, limits=lim).outcome)
    ts = [threading.Thread(target=go) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(out) == ["limited", "started"]


# --- finishing, late answers ----------------------------------------------------------------------------


def test_late_answer_cas_discarded(fs):
    c = claim(fs, needs_model=True)
    assert finish(fs, c.ask_id, "no_answer", error="timeout")
    assert not finish(fs, c.ask_id, "answered", resolved=5)                  # the late worker
    q = fs.db.conn.execute("SELECT outcome, resolved, reserved_calls FROM ask WHERE id = ?", (c.ask_id,)).fetchone()
    assert tuple(q) == ("no_answer", None, 0)


def test_finish_validates(fs):
    c = claim(fs)
    with pytest.raises(ValueError):
        finish(fs, c.ask_id, "started")
    with pytest.raises(ValueError):
        finish(fs, c.ask_id, "answered", question="sneaky")
    assert finish(fs, c.ask_id, dropped_names=["Not A Film"], dropped=1)
    assert fs.db.conn.execute("SELECT dropped_names FROM ask").fetchone()[0] == '["Not A Film"]'


# --- titles, confirms, requests ----------------------------------------------------------------------


def _titles(fs, ask_id):
    rows = [{"media_type": "movie", "tmdb_id": 10, "pos": 0, "title": "Paper Lanterns", "year": 2019,
             "source": "collection", "status": "not_here", "shown": True, "requestable": True},
            {"media_type": "tv", "tmdb_id": 20, "pos": 1, "title": "Salt and Ember", "year": 2021, "source": "model",
             "note": "quiet", "status": "not_here", "seasons": [1, 2], "shown": True, "requestable": True},
            {"media_type": "movie", "tmdb_id": 30, "pos": 2, "title": "Harbour Lights", "year": 2020,
             "source": "model", "status": "available", "shown": True, "requestable": False}]
    fs.write_now(lambda c: st.save_titles(c, ask_id, rows))


def test_save_titles_and_read_back(fs):
    a = claim(fs).ask_id
    _titles(fs, a)
    got = st.titles(fs.db.conn, a)
    assert [t["tmdb_id"] for t in got] == [10, 20, 30]
    assert got[1]["seasons"] == "[1, 2]" and got[2]["requestable"] == 0
    with pytest.raises(ValueError):
        fs.write_now(lambda c: st.save_titles(c, a, [{"media_type": "movie", "tmdb_id": 1, "evil": 1}]))


def test_open_confirm_refuses_forged_or_unrequestable(fs):
    a = claim(fs).ask_id
    b = claim(fs, who=V).ask_id
    _titles(fs, a)
    oc = lambda ask, chosen: fs.write_now(lambda c: st.open_confirm(c, ask, chosen, NOW))
    assert oc(a, [("movie", 999)]) is None                     # not in the answer
    assert oc(a, [("movie", 30)]) is None                      # in the answer, not requestable
    assert oc(b, [("movie", 10)]) is None                      # another answer's title
    assert oc(a, []) is None
    cid = oc(a, [("movie", 10), ("tv", 20), ("movie", 10)])
    assert st.get_confirm(fs.db.conn, cid)["titles"] == [("movie", 10), ("tv", 20)]
    assert fs.db.conn.execute("SELECT COUNT(*) FROM ask_confirm").fetchone()[0] == 1


def test_confirm_cas_once(tmp_path):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    a = claim(fs).ask_id
    _titles(fs, a)
    cid = fs.write_now(lambda c: st.open_confirm(c, a, [("movie", 10)], NOW))
    barrier, out = threading.Barrier(2), []

    def go():
        barrier.wait()
        out.append(fs.write_now(lambda c: st.take_confirm(c, cid, a)))
    ts = [threading.Thread(target=go) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(out) == [False, True]
    assert not fs.write_now(lambda c: st.cancel_confirm(c, cid, a))           # confirmed can't be cancelled


def test_confirm_belongs_to_its_answer(fs):
    a = claim(fs).ask_id
    _titles(fs, a)
    cid = fs.write_now(lambda c: st.open_confirm(c, a, [("movie", 10)], NOW))
    assert not fs.write_now(lambda c: st.take_confirm(c, cid, a + 1))
    assert fs.write_now(lambda c: st.cancel_confirm(c, cid, a))
    assert not fs.write_now(lambda c: st.take_confirm(c, cid, a))


def test_request_row_once_per_confirm_title(fs):
    a = claim(fs).ask_id
    _titles(fs, a)
    cid = fs.write_now(lambda c: st.open_confirm(c, a, [("tv", 20)], NOW))
    kw = dict(ask_id=a, confirm_id=cid, now=NOW, discord_user_id=U, plex_user_id=7, seerr_user_id=12,
              media_type="tv", tmdb_id=20, title="Salt and Ember", year=2021, seasons=[1, 2], source="model")
    rid = fs.write_now(lambda c: st.start_request(c, **kw))
    assert rid and fs.write_now(lambda c: st.start_request(c, **kw)) is None
    fs.write_now(lambda c: st.finish_request(c, rid, "filed_approved", seerr_request_id=501))
    fs.write_now(lambda c: st.finish_request(c, rid, "filed_approved", seerr_request_id=501))   # idempotent
    r = fs.db.conn.execute("SELECT outcome, seerr_request_id, seasons FROM ask_request").fetchone()
    assert tuple(r) == ("filed_approved", 501, "[1, 2]")
    with pytest.raises(ValueError):
        fs.write_now(lambda c: st.finish_request(c, rid, "filing"))


# --- link hint, wrong, prune -------------------------------------------------------------------------


def test_link_hint_once_per_day(fs):
    a = claim(fs).ask_id
    assert st.link_hint_due(fs.db.conn, U, NOW)
    fs.write_now(lambda c: st.mark_link_hint(c, a))
    assert not st.link_hint_due(fs.db.conn, U, NOW + 3600)
    assert st.link_hint_due(fs.db.conn, V, NOW + 3600)
    assert st.link_hint_due(fs.db.conn, U, dt.datetime(2026, 12, 10, 0, 5, tzinfo=TZ).timestamp())


def test_flag_wrong_once(fs):
    a = claim(fs).ask_id
    assert fs.write_now(lambda c: st.flag_wrong(c, a, NOW))
    assert not fs.write_now(lambda c: st.flag_wrong(c, a, NOW + 5))


def test_prune_text_30d_keeps_counts(fs):
    old = claim(fs, now=NOW - 31 * 86400).ask_id
    finish(fs, old, dropped_names=["X"], dropped=1)
    new = claim(fs, now=NOW).ask_id
    _titles(fs, old)
    _titles(fs, new)
    cid = fs.write_now(lambda c: st.open_confirm(c, old, [("movie", 10)], NOW - 31 * 86400))
    rid = fs.write_now(lambda c: st.start_request(c, ask_id=old, confirm_id=cid, now=NOW - 31 * 86400,
                                                  discord_user_id=U, plex_user_id=7, seerr_user_id=12,
                                                  media_type="movie", tmdb_id=10, title="Paper Lanterns", year=2019,
                                                  seasons=None, source="collection"))
    out = fs.write_now(lambda c: st.prune(c, NOW))
    assert out == {"questions": 1, "titles": 3, "confirms": 1}
    q = fs.db.conn.execute("SELECT question, dropped_names, dropped FROM ask WHERE id = ?", (old,)).fetchone()
    assert tuple(q) == (None, None, 1)
    assert fs.db.conn.execute("SELECT question FROM ask WHERE id = ?", (new,)).fetchone()[0] == "q?"
    assert fs.db.conn.execute("SELECT COUNT(*) FROM ask_title WHERE ask_id = ?", (new,)).fetchone()[0] == 3
    assert fs.db.conn.execute("SELECT COUNT(*) FROM ask_request WHERE id = ?", (rid,)).fetchone()[0] == 1
    assert fs.write_now(lambda c: st.prune(c, NOW)) == {"questions": 0, "titles": 0, "confirms": 0}


def test_start_request_null_key_raises_not_swallowed(fs):
    with pytest.raises(sqlite3.IntegrityError):
        fs.write_now(lambda c: st.start_request(c, ask_id=1, confirm_id=1, now=NOW, discord_user_id=U, plex_user_id=7,
                                                seerr_user_id=None, media_type="movie", tmdb_id=10, title="t",
                                                year=None, seasons=None, source="model"))


# --- extra edges (tester) ----------------------------------------------------------------------------


def test_helpers_never_commit_failure_rolls_back_claim(fs):
    """A claim inside write_now that later raises leaves no row: the helpers don't commit on their own."""
    def boom(c):
        st.claim_question(c, discord_user_id=U, via="dm", question="q?", now=NOW, limits=Limits(), needs_model=True)
        raise RuntimeError("after the claim")
    with pytest.raises(RuntimeError):
        fs.write_now(boom)
    assert fs.db.conn.execute("SELECT COUNT(*) FROM ask").fetchone()[0] == 0
    assert claim(fs).outcome == "started"


def test_capped_row_counts_toward_person_limit_and_reserves_nothing(fs):
    lim = Limits(per_10min=2, model_calls_per_day=0)
    c = claim(fs, needs_model=True, limits=lim)
    q = fs.db.conn.execute("SELECT outcome, reserved_calls FROM ask WHERE id = ?", (c.ask_id,)).fetchone()
    assert tuple(q) == ("capped", 0)
    assert claim(fs, now=NOW + 1, limits=lim).outcome == "started"
    assert claim(fs, now=NOW + 2, limits=lim).outcome == "limited"          # plan 2.7: only limited/refusals are uncounted


def test_recent_started_not_swept_and_retry_of_stored(fs):
    a = claim(fs, needs_model=True).ask_id
    b = claim(fs, now=NOW + st.STALE_S - 1, retry_of=a, discord_name="someone", plex_user_id=3).ask_id
    assert st.get_question(fs.db.conn, a)["outcome"] == "started"           # exactly STALE_S old: not yet swept
    row = st.get_question(fs.db.conn, b)
    assert row["retry_of"] == a and row["plex_user_id"] == 3 and row["discord_name"] == "someone"


def test_swept_question_late_answer_discarded(fs):
    a = claim(fs, needs_model=True).ask_id
    claim(fs, who=V, now=NOW + st.STALE_S + 5)                               # sweeps a
    assert not finish(fs, a, "answered", resolved=3)
    assert st.get_question(fs.db.conn, a)["outcome"] == "no_answer"


def test_prune_question_days_override_and_boundary(fs):
    a = claim(fs, now=NOW - 5 * 86400).ask_id
    assert fs.write_now(lambda c: st.prune(c, NOW, question_days=7))["questions"] == 0
    assert fs.write_now(lambda c: st.prune(c, NOW, question_days=3))["questions"] == 1
    assert st.get_question(fs.db.conn, a)["question"] is None


def test_refusal_rows_carry_no_text(fs):
    r = fs.write_now(lambda c: st.record_refusal(c, outcome="not_member", discord_user_id=U, via="slash", now=NOW))
    row = st.get_question(fs.db.conn, r)
    assert row["question"] is None and row["outcome"] == "not_member"


def test_finish_failed_or_no_answer_keeps_reserved_calls_answered_uses_actual(fs):
    a = claim(fs, needs_model=True).ask_id
    b = claim(fs, who=V, needs_model=True).ask_id
    c = claim(fs, who="100000000000000003", needs_model=True).ask_id
    finish(fs, a, "no_answer", error="timeout")                              # nothing reported: reservation kept
    finish(fs, b, "failed", model_calls=1)                                   # less than reserved: still 2
    finish(fs, c, "answered", model_calls=1)                                 # answered: the actual count
    got = [st.get_question(fs.db.conn, i)["model_calls"] for i in (a, b, c)]
    assert got == [2, 2, 1]
    assert st.calls_today(fs.db.conn, NOW) == 5


def test_finish_answered_without_calls_for_no_model_question(fs):
    a = claim(fs).ask_id
    assert finish(fs, a, "answered", kind="help")
    row = st.get_question(fs.db.conn, a)
    assert row["model_calls"] == 0 and row["reserved_calls"] == 0 and row["kind"] == "help"


# --- review fixes (T1 first pass) ---------------------------------------------------------------------


@pytest.mark.parametrize("outcome", ["no_answer", "failed"])
def test_unanswered_finish_counts_reserved_calls(fs, outcome):
    c = claim(fs, needs_model=True)
    assert finish(fs, c.ask_id, outcome, error="timeout")
    assert st.calls_today(fs.db.conn, NOW + 1) == 2                      # the worker's calls may still be billed
    d = claim(fs, who=V, needs_model=True, now=NOW + 2)
    assert finish(fs, d.ask_id, outcome, model_calls=1)
    assert st.calls_today(fs.db.conn, NOW + 3) == 4                      # never fewer than reserved


def test_answered_finish_counts_actual_calls(fs):
    c = claim(fs, needs_model=True)
    assert finish(fs, c.ask_id, "answered", model_calls=1)
    assert st.calls_today(fs.db.conn, NOW + 1) == 1


def test_both_limits_hit_says_tomorrow(fs):
    lim = Limits(per_10min=2, per_day=2)
    claim(fs, limits=lim)
    claim(fs, now=NOW + 1, limits=lim)
    c = claim(fs, now=NOW + 2, limits=lim)
    assert c.outcome == "limited" and c.daily and c.retry_at is None


def test_window_limit_lowered_gives_true_retry_time(fs):
    for i in range(5):
        claim(fs, now=NOW + i * 10)
    c = claim(fs, now=NOW + 100, limits=Limits(per_10min=3))
    assert c.retry_at == NOW + 20 + 600                                  # then only 2 of the 5 are left


def test_finish_on_limited_or_capped_row_writes_nothing(fs):
    for i in range(5):
        claim(fs, now=NOW + i)
    lim_row = claim(fs, now=NOW + 10)
    capped = claim(fs, who=V, needs_model=True, limits=Limits(model_calls_per_day=1), now=NOW + 11)
    assert not finish(fs, lim_row.ask_id, "answered", resolved=3)
    r = fs.db.conn.execute("SELECT outcome, resolved FROM ask WHERE id = ?", (lim_row.ask_id,)).fetchone()
    assert r["resolved"] is None and r["outcome"] == "limited"
    # a capped question still gets its no-model answer: finishable, and it keeps error = 'capped' (T10 review)
    assert finish(fs, capped.ask_id, "answered", resolved=3)
    r = fs.db.conn.execute("SELECT outcome, error, model_calls FROM ask WHERE id = ?", (capped.ask_id,)).fetchone()
    assert tuple(r) == ("answered", "capped", 0)
