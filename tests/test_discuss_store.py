"""ask-discuss T1: schema v10 (the discuss fields on `ask`) and the store helpers that use them. No network."""

import datetime as dt
import re
import sqlite3

import pytest

import recommender.db as dbmod
from recommender.ask import store as st
from recommender.ask.store import Limits
from recommender.db import DB, SCHEMA
from recommender.feedback.schedule import TZ
from recommender.feedback.store import FeedbackStore

NOW = dt.datetime(2026, 12, 10, 12, 0, tzinfo=TZ).timestamp()
U = "100000000000000001"          # synthetic Discord id
V10_COLUMNS = {"answer_text", "rounds", "lookups", "used_viewing"}


def _v9_db(p):
    c = sqlite3.connect(p)
    for script in SCHEMA[:9]:
        c.executescript(script)
    c.execute("PRAGMA user_version = 9")
    c.execute("INSERT INTO ask (at, discord_user_id, via, question, kind, outcome) VALUES (1, ?, 'dm', 'hi', 'help',"
              " 'answered')", (U,))
    c.commit()
    c.close()


@pytest.fixture
def fs(tmp_path):
    return FeedbackStore(DB(tmp_path / "e.db"))


def claim(fs, now=NOW):
    return fs.write_now(lambda c: st.claim_question(c, discord_user_id=U, via="dm", question="tell me about X",
                                                    now=now, limits=Limits(), needs_model=True)).ask_id


def test_v9_to_v10(tmp_path):
    p = tmp_path / "e.db"
    _v9_db(p)
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA) >= 10
    cols = {r[1] for r in d.conn.execute("PRAGMA table_info(ask)")}
    assert V10_COLUMNS <= cols
    row = d.conn.execute("SELECT question, answer_text, rounds, lookups, used_viewing FROM ask").fetchone()
    assert tuple(row) == ("hi", None, None, None, None)                  # v9 rows kept, new columns NULL
    assert sqlite3.connect(tmp_path / "e.db.pre-v10").execute("PRAGMA user_version").fetchone()[0] == 9


def test_v10_additive_no_checks(tmp_path):
    p = tmp_path / "e.db"
    _v9_db(p)
    before = dict(sqlite3.connect(p).execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
    DB(p).conn.close()
    after = dict(sqlite3.connect(p).execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
    assert all(after[k] == v for k, v in before.items() if k != "ask")
    assert not re.search(r"\bCHECK\s*\(", dbmod._COMMENTS.sub("", SCHEMA[9]), re.I)
    assert not re.search(r"\bNOT NULL\b", dbmod._COMMENTS.sub("", SCHEMA[9]))   # ALTER ADD COLUMN NOT NULL needs a default


def test_v10_idempotent(tmp_path):
    p = tmp_path / "e.db"
    _v9_db(p)
    DB(p).conn.close()
    q = "SELECT type, name, sql FROM sqlite_master ORDER BY name"
    before = sqlite3.connect(p).execute(q).fetchall()
    for _ in range(3):
        DB(p).conn.close()
    assert sqlite3.connect(p).execute(q).fetchall() == before


@pytest.mark.parametrize("n", [9])
def test_engine_v9_code_runs_on_v10(tmp_path, monkeypatch, n):
    """9: the deployed engine and console 2e01b45. Their ask writes don't name the v10 columns."""
    p = tmp_path / "e.db"
    _v9_db(p)
    DB(p).conn.close()
    monkeypatch.setattr(dbmod, "SCHEMA", SCHEMA[:n])
    old = DB(p)
    assert old.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)        # not downgraded
    fs = FeedbackStore(old)
    a = claim(fs)
    assert fs.write_now(lambda c: st.finish_question(c, a, "answered", kind="recommend", model_calls=2))
    assert old.conn.execute("SELECT kind, answer_text FROM ask WHERE id = ?", (a,)).fetchone()[:] == ("recommend", None)


def test_finish_records_discuss_fields(fs):
    a = claim(fs)
    assert fs.write_now(lambda c: st.finish_question(
        c, a, "answered", kind="discuss", model_calls=4, answer_text="A paragraph.", rounds=4, lookups=3,
        used_viewing=1, dropped=1, dropped_names=["movie:99"]))
    row = st.get_question(fs.db.conn, a)
    assert (row["kind"], row["model_calls"], row["answer_text"], row["rounds"], row["lookups"], row["used_viewing"]) \
        == ("discuss", 4, "A paragraph.", 4, 3, 1)
    assert row["dropped_names"] == '["movie:99"]'


def test_finish_rejects_unknown_field(fs):
    a = claim(fs)
    with pytest.raises(ValueError):
        fs.write_now(lambda c: st.finish_question(c, a, "answered", paragraph="x"))


def test_prune_nulls_answer_text(fs):
    old = claim(fs, now=NOW - 31 * 86400)
    fs.write_now(lambda c: st.finish_question(c, old, "answered", kind="discuss", answer_text="Old.", rounds=2))
    new = claim(fs)
    fs.write_now(lambda c: st.finish_question(c, new, "answered", kind="discuss", answer_text="New.", rounds=2))
    assert fs.write_now(lambda c: st.prune(c, NOW))["questions"] == 1
    o, n = st.get_question(fs.db.conn, old), st.get_question(fs.db.conn, new)
    assert (o["question"], o["answer_text"], o["rounds"]) == (None, None, 2)          # counts kept
    assert n["answer_text"] == "New."
    assert fs.write_now(lambda c: st.prune(c, NOW))["questions"] == 0


def test_prune_paragraph_only_row(fs):
    """A row whose question was already cleared but still holds a paragraph is pruned too."""
    a = claim(fs, now=NOW - 31 * 86400)
    fs.write_now(lambda c: st.finish_question(c, a, "answered", kind="discuss", answer_text="Left over."))
    fs.db.conn.execute("UPDATE ask SET question = NULL WHERE id = ?", (a,))
    fs.db.conn.commit()
    assert fs.write_now(lambda c: st.prune(c, NOW))["questions"] == 1
    assert st.get_question(fs.db.conn, a)["answer_text"] is None
