"""ask-discuss T9: a discuss question through the service, #ask-log and the console (spec B6.2-B6.4, B6.6). Fake
Discord, TMDB, Seerr and model; real DB. No network."""

import json

import pytest
from test_ask_bot import Interaction, asks, run, service
from test_ask_log import NOW, ask_row, make
from test_ask_requests import capture_followups  # noqa: F401 - autouse: records follow-up views
from test_ask_share import Channel, share
from test_discuss_client import turn
from test_discuss_loop import HAPPY, PARSE, Q, call, deps, final
from test_explain_client import chat
from test_web_ask import NOW as WNOW
from test_web_ask import env, page  # noqa: F401 - the console fixture

from recommender.ask import texts
from recommender.ask.asklog import question_entry
from recommender.console.views_ask import weekly


def discuss_service(tmp_path, bodies):
    svc, db, _, _ = service(tmp_path)
    svc.deps, _, _ = deps(tmp_path, bodies, db=db)
    return svc, db


def test_service_finishes_discuss(tmp_path):
    svc, db = discuss_service(tmp_path, HAPPY)
    it = Interaction()
    run(svc.on_slash(it, Q))
    a = asks(db)[-1]
    assert (a["kind"], a["outcome"], a["rounds"], a["lookups"], a["used_viewing"], a["model_calls"]) == \
        ("discuss", "answered", 3, 2, 0, 4)
    assert a["answer_text"].startswith("Broken Eyes (2024) is a 78-minute documentary")
    rows = [dict(r) for r in db.conn.execute("SELECT source, tmdb_id FROM ask_title WHERE ask_id = ?", (a["id"],))]
    assert rows == [{"source": "card", "tmdb_id": 1268062}]
    t = "\n".join(c.content for c in it.edits[-1].walk_children() if hasattr(c, "content"))
    assert texts.DISCUSS_LABEL in t and "From TMDB:" in t


def test_routed_open_capture_recorded_as_discuss(tmp_path):
    svc, db = discuss_service(tmp_path, HAPPY)
    run(svc.on_slash(Interaction(), "do we have broken eyes and is it any good"))
    assert asks(db)[-1]["kind"] == "discuss"


def test_no_answer_records_rounds_no_paragraph(tmp_path):
    svc, db = discuss_service(tmp_path, [chat(PARSE), turn(None, [])])
    run(svc.on_slash(Interaction(), Q))
    a = asks(db)[-1]
    assert a["outcome"] == "no_answer" and a["answer_text"] is None and a["rounds"] == 1 and a["kind"] is None


def test_share_discuss_posts_cards_and_paragraph(tmp_path):
    svc, db = discuss_service(tmp_path, HAPPY)
    run(svc.on_slash(Interaction(), Q))
    ch = Channel()
    share(svc, asks(db)[-1]["id"], ch)
    assert len(ch.sent) == 1
    t = "\n".join(c.content for c in ch.sent[0].walk_children() if hasattr(c, "content"))
    assert "**Broken Eyes (2024)** · Movie" in t and texts.DISCUSS_LABEL in t and "78-minute documentary" in t


def test_share_refused_when_paragraph_used_viewing(tmp_path):
    svc, db = discuss_service(tmp_path, HAPPY)
    run(svc.on_slash(Interaction(), Q))
    aid = asks(db)[-1]["id"]
    db.conn.execute("UPDATE ask SET used_viewing = 1 WHERE id = ?", (aid,))   # as if my_viewing was called
    db.conn.commit()
    ch = Channel()
    it = share(svc, aid, ch)                                                 # a forged click: refused on the row
    assert ch.sent == [] and it.response.sent[0][0] == texts.NOT_SHAREABLE_VIEWING


# --- #ask-log ------------------------------------------------------------------------------------------------
def test_asklog_discuss_paragraph(tmp_path):
    lg, db, ch, clock = make(tmp_path)
    aid = ask_row(db, kind="discuss", question="tell me about broken eyes")
    db.conn.execute("UPDATE ask SET answer_text = ?, rounds = 3, lookups = 2, used_viewing = 1 WHERE id = ?",
                    ("A short **doc** about Lasik.\n\nWorth it.", aid))
    db.conn.commit()
    e = question_entry(dict(db.conn.execute("SELECT * FROM ask WHERE id = ?", (aid,)).fetchone()), "viewer one")
    assert "3 rounds, 2 lookups, used their viewing" in e
    assert "\n> tell me about broken eyes\n> ↳ A short \\*\\*doc\\*\\* about Lasik. Worth it." in e


def test_asklog_other_kinds_unchanged(tmp_path):
    lg, db, ch, clock = make(tmp_path)
    aid = ask_row(db)
    e = question_entry(dict(db.conn.execute("SELECT * FROM ask WHERE id = ?", (aid,)).fetchone()), None)
    assert "rounds" not in e and "↳" not in e


# --- console ---------------------------------------------------------------------------------------------------
def _discuss_row(db, *, wrong=None, dropped=0, rounds=3, error=None, outcome="answered", kind="discuss"):
    return db.conn.execute(
        "INSERT INTO ask (at, discord_user_id, discord_name, plex_user_id, via, question, kind, outcome, resolved,"
        " dropped, wrong_at, answer_ms, model_calls, answer_text, rounds, lookups, error) VALUES (?, '1', 'd', 502,"
        " 'dm', 'tell me about X', ?, ?, 1, ?, ?, 4000, 4, 'A paragraph.', ?, 2, ?)",
        (WNOW - 3600, kind, outcome, dropped, wrong, rounds, error)).lastrowid


def test_console_kd_numbers(env):                                            # noqa: F811
    app, db = env
    _discuss_row(db, wrong=WNOW - 100, dropped=2)
    _discuss_row(db, rounds=5)
    _discuss_row(db, outcome="no_answer", kind=None, error="rounds", rounds=7)
    db.conn.execute("INSERT INTO ask (at, discord_user_id, via, kind, outcome, resolved, dropped, model_calls) VALUES"
                    " (?, '2', 'dm', 'list', 'answered', 8, 2, 2)", (WNOW - 3600,))
    db.conn.commit()
    w = weekly(db, WNOW, {501})[0]
    assert w["discuss"] == 2 and w["kd1"] == 50.0 and w["kd2"] == 2 and w["kd5"] == 4 and w["kd5_limit"] == 1
    assert w["k2"] == 80.0                                                   # discuss ids never count in K2


def test_console_question_shows_paragraph(env):                              # noqa: F811
    app, db = env
    _discuss_row(db)
    db.conn.commit()
    html = page(app).text
    assert "↳ A paragraph." in html and "3 rounds, 2 lookups" in html and "Discuss" in html
