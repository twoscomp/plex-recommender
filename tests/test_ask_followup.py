"""discord-ask T12: alerts, the follow-up reconcile and pruning (plan §2.9, §2.10, spec G3, A6.3, A9.2). No network."""

import json
import re

import httpx
import pytest
from ask_seerr_fake import SHAPES, FakeSeerr
from test_ask_bot import ASKER, Interaction, asks, message, run, service
from test_ask_requests import capture_followups  # noqa: F401 - autouse: records follow-up views
from test_ask_requests import SEERR_USER, Seerr, confirm, confirm_id_of, it_view, posts, requests_rows, select, setup

from recommender.ask import followup as fu
from recommender.ask import store as st
from recommender.console.health import ASK_SEERR_KEY, LOOP_MAX_AGE, Health
from recommender.console.supervisor import Supervisor
from recommender.db import DB
from recommender.feedback.store import FeedbackStore

T0 = 1_766_000_000.0
FAR = T0 + 10**7                     # a Seerr request made after every attempt here (T12 review: only those match)


def health(db, clock):
    return Health(db=db, supervisor=Supervisor(), store=None, discord_enabled=False, bot=None, clock=clock)


def problems(db, clock):
    return health(db, clock).check()[1]["problems"]


def file_once(tmp_path, post):
    s = Seerr(post=post)
    svc, db, _ = setup(tmp_path, seerr=s)
    a = asks_answer(svc, db)
    confirm(svc, a["id"], confirm_id_of(select(svc, a["id"], ["m9001"])))
    return svc, db, s


def asks_answer(svc, db):
    run(svc.on_dm(message("is Paper Lanterns on Plex?")))
    return asks(db)[-1]


# --- the /healthz sticky ----------------------------------------------------------------------------------


@pytest.mark.parametrize("post", [lambda r, b: httpx.Response(503, json={}),
                                  lambda r, b: (_ for _ in ()).throw(httpx.ConnectError("x", request=r))])
def test_seerr_outage_no_sticky(tmp_path, post):
    svc, db, _ = file_once(tmp_path, post)
    assert db.conn.execute("SELECT COUNT(*) FROM kv WHERE key = ?", (ASK_SEERR_KEY,)).fetchone()[0] == 0
    assert not any(p.startswith("ask:") for p in problems(db, svc.clock))


def test_user_attach_failure_one_sticky_clears_on_success_or_24h(tmp_path):
    svc, db, s = file_once(tmp_path, lambda r, b: httpx.Response(401, json={"message": "You must be logged in"}))
    now = svc.clock()
    ask_lines = [p for p in problems(db, lambda: now) if p.startswith("ask:")]
    assert len(ask_lines) == 1
    assert not any(p.startswith("ask:") for p in problems(db, lambda: now + 24 * 3600 + 1))   # time-bounded
    s.post = lambda r, b: httpx.Response(201, json={"id": 9, "status": 2, "requestedBy": {"id": 12}})
    a = asks_answer(svc, db)
    db.conn.execute("DELETE FROM ask_request")                        # let the same title be filed again
    db.conn.commit()
    old = svc.clock
    svc.clock = lambda: old() + 16 * 60                               # after the 15-minute minimum hold
    confirm(svc, a["id"], confirm_id_of(select(svc, a["id"], ["m9001"])))
    assert not any(p.startswith("ask:") for p in problems(db, lambda: now + 16 * 60))       # cleared by their filing


@pytest.mark.parametrize("post", [
    lambda r, b: httpx.Response(201, json={"id": 1, "status": 2, "requestedBy": {"id": 1}}),          # wrong user
    lambda r, b: httpx.Response(403, json={"message": "You do not have permission to make movie requests."})])
def test_wrong_user_and_permission_raise_the_sticky(tmp_path, post):
    svc, db, _ = file_once(tmp_path, post)
    assert any(p.startswith("ask:") for p in problems(db, svc.clock))


def test_model_down_no_health_condition(tmp_path):
    svc, db, rec, _ = service(tmp_path, answers=[])                    # the model answers nothing (500s)
    run(svc.on_dm(message("something cosy for tonight")))
    assert asks(db)[0]["outcome"] == "no_answer"
    assert not any(p.startswith("ask") for p in problems(db, svc.clock))


def test_healthz_text_has_no_ids(tmp_path):
    svc, db, _ = file_once(tmp_path, lambda r, b: httpx.Response(401, json={"message": "x"}))
    text = json.dumps(problems(db, svc.clock))
    assert ASKER not in text and "12" not in re.findall(r"\d+", text) and "501" not in text


# --- follow-up ------------------------------------------------------------------------------------------


def _row(db, fs, *, at, outcome="unknown", tmdb=9001, uid=12):
    def w(c):
        rid = st.start_request(c, ask_id=1, confirm_id=int(at), now=at, discord_user_id=ASKER, plex_user_id=501,
                               seerr_user_id=uid, media_type="movie", tmdb_id=tmdb, title="t", year=None, seasons=None,
                               source="model")
        if outcome != "filing":
            st.finish_request(c, rid, outcome, "timeout")
        return rid
    return fs.write_now(w)


class Requests:
    def __init__(self, rows=None, down=False):
        self.rows, self.down, self.calls = rows or [], down, []

    def user_requests(self, uid, take=10):
        self.calls.append(uid)
        if self.down:
            raise RuntimeError("seerr down")
        return self.rows


def test_unknown_filing_reconciled_or_failed_after_24h(tmp_path):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    found = _row(db, fs, at=T0, tmdb=9001)
    missing_young = _row(db, fs, at=T0 + 3600, tmdb=9002)
    missing_old = _row(db, fs, at=T0 - 25 * 3600, tmdb=9003)
    stale_filing = _row(db, fs, at=T0 - 3600, tmdb=9004, outcome="filing")
    seerr = Requests([{"id": 77, "status": 2, "media_type": "movie", "tmdb_id": 9001, "created_at": FAR},
                      {"id": 78, "status": 1, "media_type": "movie", "tmdb_id": 9004, "created_at": FAR}])
    rep = fu.reconcile(db, fs, seerr, now=T0 + 7200)
    got = {r["id"]: (r["outcome"], r["seerr_request_id"]) for r in db.conn.execute("SELECT * FROM ask_request")}
    assert got[found] == ("filed_approved", 77) and got[stale_filing] == ("filed_pending", 78)
    assert got[missing_young][0] == "unknown" and got[missing_old][0] == "failed"
    assert (rep.checked, rep.filed, rep.failed) == (4, 2, 1) and seerr.calls == [12]       # one read per user
    assert fu.reconcile(db, fs, seerr, now=T0 + 7200).checked == 1                         # only the young one left


def test_fresh_filing_rows_left_alone_and_seerr_down_waits(tmp_path):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    _row(db, fs, at=T0, outcome="filing")                                                # 1 minute old
    assert fu.reconcile(db, fs, Requests(), now=T0 + 60).checked == 0
    old = _row(db, fs, at=T0 - 30 * 3600, tmdb=9005)
    rep = fu.reconcile(db, fs, Requests(down=True), now=T0)
    assert rep.unreadable == 1 and db.conn.execute("SELECT outcome FROM ask_request WHERE id = ?", (old,)).fetchone()[0] == "unknown"


def test_followup_bounded_120_days(tmp_path):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    _row(db, fs, at=T0 - 121 * 86400)
    seerr = Requests()
    assert fu.reconcile(db, fs, seerr, now=T0).checked == 0 and seerr.calls == []


def test_reconciled_row_never_overwritten(tmp_path):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    rid = _row(db, fs, at=T0 - 25 * 3600)
    fu.reconcile(db, fs, Requests([{"id": 5, "status": 2, "media_type": "movie", "tmdb_id": 9001, "created_at": FAR}]), now=T0)
    fs.write_now(lambda c: st.finish_request(c, rid, "failed", "late"))
    assert db.conn.execute("SELECT outcome FROM ask_request WHERE id = ?", (rid,)).fetchone()[0] == "filed_approved"


def test_followup_loop_age_condition(tmp_path):
    assert LOOP_MAX_AGE["ask_followup"] == 26 * 3600
    from test_ask_bot import cfg
    from recommender.config import ConsoleSecrets
    from recommender.console.main import build
    c = cfg()
    c.data_dir = tmp_path
    app, sup, h = build(c, ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="a", plex_token="p", seerr_api_key="s",
                                          discord_bot_token="b"))
    st_ = sup.states()
    assert st_["ask_followup"].every == 6 * 3600 and st_["ask_prune"].every == 86400
    h.clock = lambda: h.started_at + 27 * 3600
    assert any(p.startswith("ask_followup: no successful pass") for p in h.check()[1]["problems"])


def test_prune_daily(tmp_path):
    from test_ask_bot import cfg
    from recommender.config import ConsoleSecrets
    from recommender.console.main import build
    import asyncio
    c = cfg(question_days=30)
    c.data_dir = tmp_path
    app, sup, _ = build(c, ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="a", plex_token="p", seerr_api_key="s",
                                          discord_bot_token="b"))
    db = app.state.ask.db
    import time
    db.conn.execute("INSERT INTO ask (at, discord_user_id, via, question, outcome) VALUES (?, ?, 'dm', 'old q', 'answered')",
                    (time.time() - 31 * 86400, ASKER))
    db.conn.commit()
    assert asyncio.run(sup.run_pass("ask_prune"))
    assert db.conn.execute("SELECT question FROM ask").fetchone()[0] is None


# --- T12 tester additions ---------------------------------------------------------------------------------


def _ask_problems(db, now):
    return [p for p in problems(db, lambda: now) if p.startswith("ask:")]


def test_sticky_held_24h_from_the_last_failure(tmp_path):
    from recommender.console.health import mark_ask_seerr
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    fs.write_now(lambda c: mark_ask_seerr(c, "user_unusable", T0, 12))
    fs.write_now(lambda c: mark_ask_seerr(c, "permission", T0 + 20 * 3600, 12))      # a later failure moves the clock
    assert len(_ask_problems(db, T0 + 23 * 3600)) == 1
    assert len(_ask_problems(db, T0 + 20 * 3600 + 24 * 3600 - 1)) == 1           # still held: 24 h from the LAST
    assert _ask_problems(db, T0 + 20 * 3600 + 24 * 3600 + 1) == []


def test_several_failures_in_one_confirm_make_one_condition(tmp_path):
    from recommender.console.health import mark_ask_seerr
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    for i in range(5):
        fs.write_now(lambda c, i=i: mark_ask_seerr(c, "wrong_user", T0 + i, 12))
    assert db.conn.execute("SELECT COUNT(*) FROM kv WHERE key = ?", (ASK_SEERR_KEY,)).fetchone()[0] == 1
    assert len(_ask_problems(db, T0 + 10)) == 1


def test_two_titles_failing_in_one_confirm_one_problem_line(tmp_path):
    s = Seerr(post=lambda r, b: httpx.Response(401, json={"message": "x"}))
    svc, db, _ = setup(tmp_path, seerr=s)
    svc.deps.model = None
    run(svc.on_dm(message("is Harbour Lights on Plex?")))
    a = asks(db)[-1]
    confirm(svc, a["id"], confirm_id_of(select(svc, a["id"], ["m9003", "m9002"])))
    assert len(requests_rows(db)) == 2
    assert db.conn.execute("SELECT COUNT(*) FROM kv WHERE key = ?", (ASK_SEERR_KEY,)).fetchone()[0] == 1
    assert len(_ask_problems(db, svc.clock())) == 1


@pytest.mark.parametrize("value", [
    "not json", "[1, 2]", "null", '"x"', '{"at": null}', '{}',
    '{"at": "soon"}'])
def test_corrupt_sticky_value_does_not_break_healthz(tmp_path, value):
    db = DB(tmp_path / "e.db")
    FeedbackStore(db).write_now(lambda c: c.execute("INSERT INTO kv (key, value) VALUES (?, ?)", (ASK_SEERR_KEY, value)))
    h = health(db, lambda: T0)
    status, body = h.check()                                           # must not raise
    assert isinstance(body["problems"], list)                          # (the point: no exception)


def test_sticky_text_has_no_reason_or_ids(tmp_path):
    from recommender.console.health import mark_ask_seerr
    db = DB(tmp_path / "e.db")
    FeedbackStore(db).write_now(lambda c: mark_ask_seerr(c, "wrong_user 501 secret-key", T0, 12))
    text = json.dumps(_ask_problems(db, T0 + 1))
    assert "501" not in text and "secret" not in text and "wrong_user" not in text


@pytest.mark.parametrize("status,outcome,reason", [(1, "filed_pending", None), (2, "filed_approved", None),
                                                   (3, "refused", "refused"), (4, "failed", "seerr_failed"),
                                                   (5, "filed_approved", None), (None, "filed_pending", None)])
def test_reconcile_status_mapping(tmp_path, status, outcome, reason):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    rid = _row(db, fs, at=T0)
    fu.reconcile(db, fs, Requests([{"id": 31, "status": status, "media_type": "movie", "tmdb_id": 9001, "created_at": FAR}]), now=T0 + 60)
    r = db.conn.execute("SELECT outcome, reason, seerr_request_id FROM ask_request WHERE id = ?", (rid,)).fetchone()
    assert (r[0], r[1], r[2]) == (outcome, reason, 31)


def test_same_tmdb_different_media_type_not_matched(tmp_path):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    rid = _row(db, fs, at=T0, tmdb=9001)                                  # a movie
    rep = fu.reconcile(db, fs, Requests([{"id": 9, "status": 2, "media_type": "tv", "tmdb_id": 9001, "created_at": FAR}]), now=T0 + 60)
    assert rep.filed == 0
    assert db.conn.execute("SELECT outcome FROM ask_request WHERE id = ?", (rid,)).fetchone()[0] == "unknown"
    old = _row(db, fs, at=T0 - 25 * 3600, tmdb=9001)                      # past 24 h it fails, not "filed"
    fu.reconcile(db, fs, Requests([{"id": 9, "status": 2, "media_type": "tv", "tmdb_id": 9001, "created_at": FAR}]), now=T0)
    assert db.conn.execute("SELECT outcome FROM ask_request WHERE id = ?", (old,)).fetchone()[0] == "failed"


def test_reconcile_with_db_busy_leaves_rows_and_next_pass_finishes(tmp_path):
    import sqlite3
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    rid = _row(db, fs, at=T0)
    seerr = Requests([{"id": 4, "status": 2, "media_type": "movie", "tmdb_id": 9001, "created_at": FAR}])
    real = fs.write_now

    def busy(fn, busy_ms=None):
        raise sqlite3.OperationalError("database is locked")
    fs.write_now = busy
    try:
        fu.reconcile(db, fs, seerr, now=T0 + 60)        # raising is fine (the supervisor records a failed pass)
    except sqlite3.OperationalError:
        pass
    assert db.conn.execute("SELECT outcome FROM ask_request WHERE id = ?", (rid,)).fetchone()[0] == "unknown"
    fs.write_now = real
    assert fu.reconcile(db, fs, seerr, now=T0 + 120).filed == 1
    assert db.conn.execute("SELECT outcome FROM ask_request WHERE id = ?", (rid,)).fetchone()[0] == "filed_approved"


def test_reconcile_busy_read_connection_second_writer(tmp_path):
    """A real lock held by another connection: the write gives up after its short wait and the row is untouched."""
    import sqlite3
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    rid = _row(db, fs, at=T0)
    blocker = sqlite3.connect(tmp_path / "e.db", timeout=0.1, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(sqlite3.OperationalError):
            fu.reconcile(db, fs, Requests([{"id": 4, "status": 2, "media_type": "movie", "tmdb_id": 9001, "created_at": FAR}]), now=T0 + 60)
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert db.conn.execute("SELECT outcome FROM ask_request WHERE id = ?", (rid,)).fetchone()[0] == "unknown"


def test_reconcile_several_seerr_users_each_read_once_and_not_crossed(tmp_path):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    a = _row(db, fs, at=T0, tmdb=9001, uid=12)
    b = _row(db, fs, at=T0 + 1, tmdb=9001, uid=13)
    c = _row(db, fs, at=T0 + 2, tmdb=9002, uid=12)

    class PerUser:
        calls: list = []

        def user_requests(self, uid, take=10):
            self.calls.append(uid)
            return {12: [{"id": 100, "status": 2, "media_type": "movie", "tmdb_id": 9001, "created_at": FAR}],
                    13: []}[uid]
    seerr = PerUser()
    seerr.calls = []
    rep = fu.reconcile(db, fs, seerr, now=T0 + 60)
    got = {r["id"]: (r["outcome"], r["seerr_request_id"]) for r in db.conn.execute("SELECT * FROM ask_request")}
    assert got[a] == ("filed_approved", 100)
    assert got[b] == ("unknown", None)               # user 13 didn't request it: user 12's request doesn't count
    assert got[c] == ("unknown", None)
    assert sorted(seerr.calls) == [12, 13] and rep.checked == 3


def test_one_users_seerr_read_failing_does_not_block_other_users(tmp_path):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    _row(db, fs, at=T0, uid=12)
    ok = _row(db, fs, at=T0 + 1, uid=13)

    class Flaky:
        def user_requests(self, uid, take=10):
            if uid == 12:
                raise RuntimeError("boom")
            return [{"id": 8, "status": 2, "media_type": "movie", "tmdb_id": 9001, "created_at": FAR}]
    rep = fu.reconcile(db, fs, Flaky(), now=T0 + 60)
    assert rep.unreadable == 1 and rep.filed == 1
    assert db.conn.execute("SELECT outcome FROM ask_request WHERE id = ?", (ok,)).fetchone()[0] == "filed_approved"


def test_reconcile_ignores_other_outcomes(tmp_path):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    for o in ("filed_approved", "filed_pending", "failed", "refused", "skipped"):
        try:
            _row(db, fs, at=T0, outcome=o)
        except ValueError:
            pass
    seerr = Requests()
    assert fu.reconcile(db, fs, seerr, now=T0 + 100000).checked == 0 and seerr.calls == []


def test_malformed_seerr_request_id_is_stored_as_null(tmp_path):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    rid = _row(db, fs, at=T0)
    fu.reconcile(db, fs, Requests([{"id": "7; DROP", "status": 2, "media_type": "movie", "tmdb_id": 9001, "created_at": FAR}]), now=T0 + 60)
    r = db.conn.execute("SELECT outcome, seerr_request_id FROM ask_request WHERE id = ?", (rid,)).fetchone()
    assert (r[0], r[1]) == ("filed_approved", None)



# --- T12 review fixes ---------------------------------------------------------------------------------------


def test_older_request_for_the_same_title_never_matches(tmp_path):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    movie = _row(db, fs, at=T0 - 25 * 3600, tmdb=9001)
    old = [{"id": 1, "status": 5, "media_type": "movie", "tmdb_id": 9001, "created_at": T0 - 90 * 86400},
           {"id": 2, "status": 3, "media_type": "movie", "tmdb_id": 9001, "created_at": T0 - 60 * 86400}]
    fu.reconcile(db, fs, Requests(old), now=T0)
    assert db.conn.execute("SELECT outcome, reason FROM ask_request WHERE id = ?", (movie,)).fetchone()[:] == ("failed", "unconfirmed")


def test_tv_request_must_cover_the_seasons_sent(tmp_path):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    rid = fs.write_now(lambda c: st.start_request(c, ask_id=1, confirm_id=9, now=T0, discord_user_id=ASKER, plex_user_id=501,
                                                  seerr_user_id=12, media_type="tv", tmdb_id=8001, title="t", year=None,
                                                  seasons=[3, 4], source="model"))
    fs.write_now(lambda c: st.finish_request(c, rid, "unknown", "timeout"))
    other = [{"id": 5, "status": 2, "media_type": "tv", "tmdb_id": 8001, "seasons": [1, 2], "created_at": FAR}]
    fu.reconcile(db, fs, Requests(other), now=T0 + 60)
    assert db.conn.execute("SELECT outcome FROM ask_request WHERE id = ?", (rid,)).fetchone()[0] == "unknown"
    mine = other + [{"id": 6, "status": 2, "media_type": "tv", "tmdb_id": 8001, "seasons": [3, 4], "created_at": FAR}]
    fu.reconcile(db, fs, Requests(mine), now=T0 + 60)
    assert db.conn.execute("SELECT outcome, seerr_request_id FROM ask_request WHERE id = ?", (rid,)).fetchone()[:] == ("filed_approved", 6)


def test_each_seerr_id_assigned_once(tmp_path):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    a = _row(db, fs, at=T0, tmdb=9001)
    b = _row(db, fs, at=T0 + 1, tmdb=9001)
    fu.reconcile(db, fs, Requests([{"id": 70, "status": 2, "media_type": "movie", "tmdb_id": 9001, "created_at": FAR}]),
                 now=T0 + 60)
    ids = [r[0] for r in db.conn.execute("SELECT seerr_request_id FROM ask_request WHERE id IN (?, ?)", (a, b))]
    assert sorted(ids, key=lambda x: (x is None, x)) == [70, None]


def test_changed_request_list_shape_raises_not_empty():
    from ask_seerr_fake import FakeSeerr as FS
    from recommender.clients.base import ApiError
    f = FS(lambda req: httpx.Response(200, json={"requests": []}))
    with pytest.raises(ApiError):
        f.client().user_requests(12)


def test_success_by_another_user_or_too_soon_does_not_clear(tmp_path):
    from recommender.console.health import clear_ask_seerr, mark_ask_seerr
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    fs.write_now(lambda c: mark_ask_seerr(c, "permission", T0, 12))
    assert not fs.write_now(lambda c: clear_ask_seerr(c, 13, T0 + 3600))          # another user's success
    assert len(_ask_problems(db, T0 + 3600)) == 1
    assert not fs.write_now(lambda c: clear_ask_seerr(c, 12, T0 + 60))            # the same user, within 15 min
    assert len(_ask_problems(db, T0 + 120)) == 1                                  # still 503 for the heartbeat
    assert _ask_problems(db, T0 + 16 * 60) == []                                  # the hold passed: resolved


def test_permission_refusal_then_quick_success_still_alerts(tmp_path):
    def post(req, body):
        if body["mediaType"] == "movie":
            return httpx.Response(403, json={"message": "You do not have permission to make movie requests."})
        return httpx.Response(201, json={"id": 3, "status": 2, "requestedBy": {"id": 12}})
    from test_ask_requests import tv_page
    s = Seerr({("tv", 8002): tv_page()}, post=post)
    svc, db, _ = setup(tmp_path, seerr=s)
    svc.deps.model = None
    run(svc.on_dm(message("is Paper Lanterns on Plex?")))
    a1 = asks(db)[-1]
    run(svc.on_dm(message("is Lantern Street on Plex?")))
    a2 = asks(db)[-1]
    confirm(svc, a1["id"], confirm_id_of(select(svc, a1["id"], ["m9001"])))
    confirm(svc, a2["id"], confirm_id_of(select(svc, a2["id"], ["t8002"])))
    assert len(_ask_problems(db, svc.clock())) == 1                               # the success came seconds later


@pytest.mark.parametrize("post", [lambda r, b: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=r)),
                                  lambda r, b: httpx.Response(504, json={})])
def test_post_timeout_raises_no_sticky(tmp_path, post):
    svc, db, _ = file_once(tmp_path, post)
    assert _ask_problems(db, svc.clock()) == []


def test_busy_write_in_reconcile_raises_seerr_down_does_not(tmp_path):
    import sqlite3
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    _row(db, fs, at=T0)

    class BusyStore:
        def write_now(self, fn, busy_ms=None):
            raise sqlite3.OperationalError("database is locked")
    with pytest.raises(sqlite3.OperationalError):
        fu.reconcile(db, BusyStore(), Requests([{"id": 1, "status": 2, "media_type": "movie", "tmdb_id": 9001,
                                                 "created_at": FAR}]), now=T0 + 60)
    assert fu.reconcile(db, fs, Requests(down=True), now=T0 + 60).unreadable == 1



def test_epoch_parses_seerr_dates():
    from recommender.clients.seerr import _epoch
    for v in ("2026-12-04T15:00:00.000Z", "2026-12-04T15:00:00+00:00", "2026-12-04T15:00:00"):
        assert _epoch(v) == 1796396400.0, v
    assert _epoch("garbage") is None and _epoch(None) is None and _epoch(5) is None


def test_user_requests_reads_created_at_from_seerr_shape():
    from ask_seerr_fake import FakeSeerr as FS
    row = {**SHAPES["created_approved"], "createdAt": "2026-12-04T15:00:00.000Z"}
    got = FS(lambda req: httpx.Response(200, json={"results": [row]})).client().user_requests(12)
    assert got[0]["created_at"] == 1796396400.0


def test_missing_dates_stall_instead_of_giving_up(tmp_path):
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    rid = _row(db, fs, at=T0 - 30 * 3600)
    rep = fu.reconcile(db, fs, Requests([{"id": 1, "status": 2, "media_type": "movie", "tmdb_id": 9001}]), now=T0)
    assert rep.unreadable == 1 and db.conn.execute("SELECT outcome FROM ask_request WHERE id = ?", (rid,)).fetchone()[0] == "unknown"
