"""web-search W-T3: schema v11, the ask_web rows written at finish, prune, #ask-log and the console (W7, W10).
Fake Discord, TMDB, Seerr, Brave and model; real DB. No network."""

import sqlite3

import pytest
from test_ask_bot import Interaction, asks, run
from test_ask_log import ask_row, make
from test_ask_requests import capture_followups  # noqa: F401 - autouse: records follow-up views
from test_discuss_loop import HAPPY, PARSE, Q
from test_discuss_service import discuss_service
from test_discuss_store import NOW, claim, fs  # noqa: F401 - fixture
from test_explain_client import chat
from test_web_ask import NOW as WNOW
from test_web_ask import env, page  # noqa: F401 - the console fixture
from test_web_tool import WEB_TURN, web

import recommender.db as dbmod
from recommender.ask import store as st
from recommender.ask.asklog import question_entry
from recommender.console.views_ask import weekly
from recommender.db import DB, SCHEMA


def _v10_db(p):
    c = sqlite3.connect(p)
    for script in SCHEMA[:10]:
        c.executescript(script)
    c.execute("PRAGMA user_version = 10")
    c.execute("INSERT INTO ask (at, discord_user_id, via, question, kind, outcome, rounds) VALUES (1, '1', 'dm', 'hi',"
              " 'discuss', 'answered', 3)")
    c.commit()
    c.close()


def test_v10_to_v11_additive(tmp_path):
    p = tmp_path / "e.db"
    _v10_db(p)
    before = dict(sqlite3.connect(p).execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA) == 11
    assert "web_searches" in {r[1] for r in d.conn.execute("PRAGMA table_info(ask)")}
    assert tuple(d.conn.execute("SELECT question, rounds, web_searches FROM ask").fetchone()) == ("hi", 3, None)
    after = dict(d.conn.execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
    assert all(after[k] == v for k, v in before.items() if k != "ask")
    assert {"ask_web", "ask_web_ask", "ask_web_at"} <= set(after)
    assert sqlite3.connect(tmp_path / "e.db.pre-v11").execute("PRAGMA user_version").fetchone()[0] == 10


def test_v10_code_runs_on_v11(tmp_path, monkeypatch):
    """The deployed console 46f7de8 (v10) on a v11 file: no downgrade, its writes don't name v11 columns."""
    p = tmp_path / "e.db"
    DB(p).conn.close()
    monkeypatch.setattr(dbmod, "SCHEMA", SCHEMA[:10])
    old = DB(p)
    assert old.conn.execute("PRAGMA user_version").fetchone()[0] == 11


def test_save_web_and_prune(fs):                                             # noqa: F811
    old = claim(fs, now=NOW - 31 * 86400)
    new = claim(fs)
    recs = [{"query": "dune reception", "urls": ["https://a.example/1"], "status": "ok", "ms": 900, "cached": 0},
            {"query": None, "urls": [], "status": "refused", "ms": 0, "cached": 0},
            {"query": "x", "urls": None, "status": "weird", "ms": None, "cached": 1}]
    fs.write_now(lambda c: st.save_web(c, old, NOW - 31 * 86400, recs[:1]))
    fs.write_now(lambda c: st.save_web(c, new, NOW, recs))
    rows = st.web_of(fs.db.conn, new)
    assert [(r["pos"], r["query"], r["urls"], r["status"], r["ms"], r["cached"]) for r in rows] == [
        (0, "dune reception", '["https://a.example/1"]', "ok", 900, 0), (1, None, None, "refused", 0, 0),
        (2, "x", None, "error", 0, 1)]
    fs.write_now(lambda c: st.prune(c, NOW))
    o = st.web_of(fs.db.conn, old)[0]
    assert (o["query"], o["urls"], o["status"], o["ms"]) == (None, None, "ok", 900)     # counts kept
    assert st.web_of(fs.db.conn, new)[0]["query"] == "dune reception"


def test_service_records_web_searches(tmp_path):
    svc, db = discuss_service(tmp_path, [chat(PARSE), WEB_TURN] + HAPPY[1:])
    svc.deps.web, _ = web()
    run(svc.on_slash(Interaction(), Q))
    a = asks(db)[-1]
    assert (a["outcome"], a["web_searches"], a["lookups"]) == ("answered", 1, 3)
    w = st.web_of(db.conn, a["id"])
    assert len(w) == 1 and w[0]["query"] == "Broken Eyes 2024 documentary reviews" and w[0]["status"] == "ok"


def test_service_without_web_records_zero(tmp_path):
    svc, db = discuss_service(tmp_path, HAPPY)
    run(svc.on_slash(Interaction(), Q))
    a = asks(db)[-1]
    assert a["web_searches"] == 0 and st.web_of(db.conn, a["id"]) == []


def test_asklog_shows_web_count(tmp_path):
    lg, db, _, _ = make(tmp_path)
    aid = ask_row(db, kind="discuss")
    db.conn.execute("UPDATE ask SET rounds = 4, lookups = 5, web_searches = 2 WHERE id = ?", (aid,))
    e = question_entry(dict(db.conn.execute("SELECT * FROM ask WHERE id = ?", (aid,)).fetchone()), None)
    assert "4 rounds, 5 lookups, 2 web" in e
    db.conn.execute("UPDATE ask SET web_searches = 0 WHERE id = ?", (aid,))
    e = question_entry(dict(db.conn.execute("SELECT * FROM ask WHERE id = ?", (aid,)).fetchone()), None)
    assert "web" not in e


def test_console_weekly_and_row(env):                                        # noqa: F811
    app, db = env
    aid = db.conn.execute(
        "INSERT INTO ask (at, discord_user_id, discord_name, plex_user_id, via, question, kind, outcome, answer_ms,"
        " model_calls, answer_text, rounds, lookups, web_searches) VALUES (?, '1', 'd', 502, 'dm', 'was dune good',"
        " 'discuss', 'answered', 9000, 4, 'Yes.', 3, 4, 3)", (WNOW - 3600,)).lastrowid
    st.save_web(db.conn, aid, WNOW - 3600, [
        {"query": "dune 2021 reviews", "urls": ["https://www.rogerebert.com/r/dune", "https://en.wikipedia.org/w"],
         "status": "ok", "ms": 1200},
        {"query": "dune <script>", "urls": [], "status": "error", "ms": 8000},
        {"query": None, "urls": [], "status": "refused"}])
    db.conn.commit()
    w = weekly(db, WNOW, {501})[0]
    assert (w["web"], w["web_failed"], w["web_refused"]) == (3, 1, 1)
    html = page(app).text
    assert "web: “dune 2021 reviews” → rogerebert.com, en.wikipedia.org" in html
    assert "&lt;script&gt;" in html and "<strong>error</strong>" in html and "(query not kept)" in html
    assert "web 3 (1 failed) (1 refused)" in html


def test_console_survives_a_malformed_stored_url(env):                       # noqa: F811
    app, db = env
    aid = db.conn.execute(
        "INSERT INTO ask (at, discord_user_id, via, question, kind, outcome, rounds, lookups, web_searches)"
        " VALUES (?, '1', 'dm', 'q', 'discuss', 'answered', 2, 2, 1)", (WNOW - 3600,)).lastrowid
    db.conn.execute("INSERT INTO ask_web (ask_id, pos, at, query, urls, status) VALUES (?, 0, ?, 'q', ?, 'ok')",
                    (aid, WNOW - 3600, '["http://[bad/x", "https://www.ok.example/a"]'))
    db.conn.execute("INSERT INTO ask_web (ask_id, pos, at, query, urls, status) VALUES (?, 1, ?, 'q2', 'not json', 'ok')",
                    (aid, WNOW - 3600))
    db.conn.commit()
    r = page(app)
    assert r.status_code == 200 and "→ ?, ok.example" in r.text


def test_timeout_after_web_searches_records_them(tmp_path):
    svc, db = discuss_service(tmp_path, HAPPY)
    a = svc.store.write_now(lambda c: st.claim_question(c, discord_user_id="1", via="dm", question="q",
                                                         now=svc.clock(), limits=st.Limits(), needs_model=True)).ask_id
    meter = __import__("recommender.ask.answer", fromlist=["_Meter"])._Meter()
    meter.web.append({"query": "dune reviews", "urls": ["https://a.example/1"], "status": "ok", "ms": 700, "cached": 0})
    ans = meter.stamp(__import__("recommender.ask.answer", fromlist=["Answer"]).Answer(
        "no_model", outcome="no_answer", error="timeout"))
    assert svc.store.write_now(lambda c: svc._finish(c, a, ans, None, 1000, None, None, False))
    row = st.get_question(db.conn, a)
    assert row["web_searches"] == 1 and st.web_of(db.conn, a)[0]["query"] == "dune reviews"
