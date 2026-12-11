"""resurface T1: schema v9 and the resurface store. No network."""

import re
import sqlite3

import pytest

import recommender.db as dbmod
from recommender import resurface_store as rs
from recommender.db import DB, SCHEMA
from recommender.feedback.store import FeedbackStore

V9_TABLES = {"resurface_run", "resurface_candidate", "resurface_pick"}


def _v8_db(p):
    c = sqlite3.connect(p)
    for script in SCHEMA[:8]:
        c.executescript(script)
    c.execute("PRAGMA user_version = 8")
    c.execute("INSERT INTO run (id, started_at, kind, status) VALUES (1, 1, 'run', 'ok')")
    c.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
              " added_at, status) VALUES (1, 'movie', 'movie', 5, 'Old Pick', 0.5, '[]', '{}', 1, 'imported')")
    c.commit()
    c.close()


@pytest.fixture
def fs(tmp_path):
    return FeedbackStore(DB(tmp_path / "e.db"))


def run(fs, kind="run", trigger="schedule", at=1.0):
    return fs.write_now(lambda c: c.execute("INSERT INTO run (started_at, kind, status, run_trigger) VALUES"
                                            " (?, ?, 'ok', ?)", (at, kind, trigger)).lastrowid)


def rrun(fs, run_id, outcome, nxt, start=0):
    fs.write_now(lambda c: rs.record_run(c, run_id=run_id, enabled=True, per_week=1, cycle_start=start,
                                         cycle_next=nxt, outcome=outcome, pool={"movie": {"eligible": 3}}))


def pick(run_id, tmdb=900, **kw):
    base = dict(run_id=run_id, lane="movie", media_type="movie", tmdb_id=tmdb, title="Invented Movie", score=0.7,
                reason="Because someone finished X", features={"sim": 0.5}, arr_id=42, cycle_pos=0, lane_wanted="movie",
                source="request", marked_at=100.0, requested_by=[3, 1], plex_rating_key="5555", plex_added_at=50.0,
                maintainerr="unprotected")
    return rs.Pick(**{**base, **kw})


# --- migration -------------------------------------------------------------------------------------------
def test_v8_to_v9_on_fixture_db(tmp_path):
    p = tmp_path / "e.db"
    _v8_db(p)
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA) >= 9
    tables = {r[0] for r in d.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert V9_TABLES <= tables
    assert d.conn.execute("SELECT kind FROM recommendation").fetchone()[0] == "new"     # old rows default to new
    assert sqlite3.connect(tmp_path / "e.db.pre-v9").execute("PRAGMA user_version").fetchone()[0] == 8


def test_v9_additive_no_checks(tmp_path):
    p = tmp_path / "e.db"
    _v8_db(p)
    before = dict(sqlite3.connect(p).execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
    DB(p).conn.close()
    after = dict(sqlite3.connect(p).execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
    assert all(after[k] == v for k, v in before.items() if k not in ("recommendation", "ask"))   # v10 ALTERs ask
    assert "kind TEXT NOT NULL DEFAULT 'new'" in after["recommendation"]
    assert not any(re.search(r"\bCHECK\s*\(", dbmod._COMMENTS.sub("", after[t]), re.I) for t in V9_TABLES)


def test_v9_idempotent(tmp_path):
    p = tmp_path / "e.db"
    _v8_db(p)
    DB(p).conn.close()
    q = "SELECT type, name, sql FROM sqlite_master ORDER BY name"
    before = sqlite3.connect(p).execute(q).fetchall()
    for _ in range(3):
        DB(p).conn.close()
    assert sqlite3.connect(p).execute(q).fetchall() == before


@pytest.mark.parametrize("n", [6, 8])
def test_engine_v8_code_runs_on_v9(tmp_path, monkeypatch, n):
    """6: the deployed engine 65b652f; 8: the deployed console afdcfeb. Their inserts get kind = 'new'."""
    p = tmp_path / "e.db"
    _v8_db(p)
    DB(p).conn.close()
    monkeypatch.setattr(dbmod, "SCHEMA", SCHEMA[:n])
    old = DB(p)
    assert old.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)   # not downgraded
    rid = old.start_run("run")
    old.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                     " added_at, status) VALUES (?, 'tv', 'tv', 6, 'New Pick', 0.5, '[]', '{}', 1, 'added')", (rid,))
    old.conn.commit()
    assert old.conn.execute("SELECT kind FROM recommendation WHERE tmdb_id = 6").fetchone()[0] == "new"


@pytest.mark.parametrize("table,cols", [
    ("resurface_run", ["run_id", "enabled", "per_week", "cycle_start", "cycle_next", "outcome", "pool"]),
    ("resurface_candidate", ["run_id", "lane", "media_type", "tmdb_id", "outcome", "source"]),
    ("resurface_pick", ["rec_id", "run_id", "cycle_pos", "lane_wanted", "source", "marked_at"]),
])
def test_key_columns_not_null(fs, table, cols):
    info = {r[1]: r[3] for r in fs.db.conn.execute(f"PRAGMA table_info({table})")}
    assert all(info[c] == 1 for c in cols)


# --- helpers ---------------------------------------------------------------------------------------------
def test_recommended_keys_include_resurfaced(fs):
    r = run(fs)
    fs.write_now(lambda c: rs.record_pick(c, pick(r)))
    assert ("movie", 900) in fs.db.recommended_keys()


def test_record_pick_and_rec_one_transaction(fs):
    r = run(fs)
    rid = fs.write_now(lambda c: rs.record_pick(c, pick(r)))
    rec = fs.db.conn.execute("SELECT * FROM recommendation WHERE id = ?", (rid,)).fetchone()
    assert (rec["kind"], rec["status"], rec["imported_at"], rec["added_at"], rec["arr_id"], rec["sources"]) == \
        ("resurfaced", "imported", 100.0, 100.0, 42, '["resurface"]')
    rows = rs.resurfaced_rows(fs.db.conn)
    assert len(rows) == 1 and rows[0]["requested_by"] == "[3, 1]" and rows[0]["plex_rating_key"] == "5555"

    def boom(c):
        rs.record_pick(c, pick(r, tmdb=901))
        raise RuntimeError("x")
    with pytest.raises(RuntimeError):
        fs.write_now(boom)
    assert fs.db.conn.execute("SELECT COUNT(*) FROM recommendation WHERE tmdb_id = 901").fetchone()[0] == 0
    assert fs.db.conn.execute("SELECT COUNT(*) FROM resurface_pick").fetchone()[0] == 1


def test_record_pick_refuses_a_title_already_recommended(fs):
    r = run(fs)
    fs.write_now(lambda c: rs.record_pick(c, pick(r)))
    with pytest.raises(sqlite3.IntegrityError):
        fs.write_now(lambda c: rs.record_pick(c, pick(r)))       # UNIQUE (media_type, tmdb_id): at most once


def test_cycle_start_from_latest_live_run(fs):
    assert fs.write_now(rs.cycle_start) == 0
    a = run(fs, at=1)
    rrun(fs, a, "chosen", 3)
    for kind, trig, outcome, nxt in (("dry-run", None, "chosen", 5), ("preview", None, "chosen", 6),
                                     ("run", "schedule", "shadow", 6), ("run", "manual", "mark_failed", 6),
                                     ("run", "schedule", "failed", 6), ("run", "topoff", "topoff", 6)):
        rrun(fs, run(fs, kind=kind, trigger=trig), outcome, nxt)
    assert rs.cycle_start(fs.db.conn) == 3
    rrun(fs, run(fs, trigger="manual"), "none", 3)
    b = run(fs)
    rrun(fs, b, "chosen", 4)
    assert rs.cycle_start(fs.db.conn) == 4


def test_record_run_upsert_and_set_outcome(fs):
    r = run(fs)
    rrun(fs, r, "chosen", 2)
    fs.write_now(lambda c: rs.set_outcome(c, r, "mark_failed", cycle_next=0, detail="entry_gone"))
    row = fs.db.conn.execute("SELECT outcome, cycle_next, detail, pool FROM resurface_run").fetchone()
    assert tuple(row)[:3] == ("mark_failed", 0, "entry_gone") and '"eligible": 3' in row[3]
    rrun(fs, r, "shadow", 1)
    assert fs.db.conn.execute("SELECT outcome, cycle_next FROM resurface_run").fetchone()[:] == ("shadow", 1)


def test_mark_unmarked_once(fs):
    r = run(fs)
    rid = fs.write_now(lambda c: rs.record_pick(c, pick(r)))
    assert fs.write_now(lambda c: rs.mark_unmarked(c, rid, 200.0, "rotation"))
    assert not fs.write_now(lambda c: rs.mark_unmarked(c, rid, 300.0, "kids"))
    assert rs.resurfaced_rows(fs.db.conn, current_only=True) == []
    row = rs.resurfaced_rows(fs.db.conn)[0]
    assert (row["unmarked_at"], row["unmarked_why"]) == (200.0, "rotation")


def test_eligible_history_first_eligible_run(fs):
    a, b = run(fs, at=10), run(fs, at=20)
    d = run(fs, kind="dry-run", trigger=None, at=5)
    cand = lambda tmdb, outcome="eligible": rs.CandidateRow(lane="movie", media_type="movie", tmdb_id=tmdb,
                                                            outcome=outcome, source="pmm")
    fs.write_now(lambda c: rs.record_candidates(c, d, [cand(1), cand(9)]))       # a dry run doesn't count
    fs.write_now(lambda c: rs.record_candidates(c, a, [cand(1), cand(2, "chosen")]))
    fs.write_now(lambda c: rs.record_candidates(c, b, [cand(1), cand(3)]))
    hist = [(r["tmdb_id"], r["first_at"]) for r in rs.eligible_history(fs.db.conn)]
    assert hist == [(1, 10.0), (3, 20.0)]


# --- edge cases (tester) ----------------------------------------------------------------------------------
def test_cycle_start_several_live_runs_same_day_latest_id_wins(fs):
    a, b, c = run(fs, at=100.0), run(fs, trigger="manual", at=100.0), run(fs, at=100.0)   # same started_at
    rrun(fs, a, "chosen", 1)
    rrun(fs, c, "chosen", 3)
    rrun(fs, b, "chosen", 2)                      # written last but its run id is lower than c's
    assert fs.write_now(rs.cycle_start) == 3
    d = run(fs, at=100.0)                         # same day, newer id, but shadow: ignored
    rrun(fs, d, "shadow", 6)
    assert fs.write_now(rs.cycle_start) == 3


def test_record_candidates_replace_same_key_not_duplicate(fs):
    r = run(fs)
    cand = lambda **kw: rs.CandidateRow(**{**dict(lane="movie", media_type="movie", tmdb_id=1, outcome="eligible",
                                                  source="pmm", score=0.1), **kw})
    assert fs.write_now(lambda c: rs.record_candidates(c, r, [cand()])) == 1
    assert fs.write_now(lambda c: rs.record_candidates(c, r, [cand(outcome="chosen", score=0.9, rank=1)])) == 1
    rows = fs.db.conn.execute("SELECT outcome, score, rank FROM resurface_candidate").fetchall()
    assert [tuple(x) for x in rows] == [("chosen", 0.9, 1)]
    # the same title in another lane is a different row (the key includes the lane)
    fs.write_now(lambda c: rs.record_candidates(c, r, [cand(lane="anime_movie")]))
    assert fs.db.conn.execute("SELECT COUNT(*) FROM resurface_candidate").fetchone()[0] == 2


def test_record_candidates_empty_and_does_not_delete_other_runs(fs):
    a, b = run(fs), run(fs)
    cand = rs.CandidateRow(lane="movie", media_type="movie", tmdb_id=1, outcome="eligible", source="pmm")
    fs.write_now(lambda c: rs.record_candidates(c, a, [cand]))
    assert fs.write_now(lambda c: rs.record_candidates(c, b, [])) == 0
    assert fs.db.conn.execute("SELECT COUNT(*) FROM resurface_candidate").fetchone()[0] == 1


def test_cycle_start_ignores_disabled_runs_even_if_chosen(fs):
    a = run(fs)
    rrun(fs, a, "chosen", 3)
    b = run(fs)
    fs.write_now(lambda c: rs.record_run(c, run_id=b, enabled=False, per_week=1, cycle_start=3, cycle_next=5,
                                         outcome="chosen", pool={}))            # a bug writing chosen for a shadow run
    assert rs.cycle_start(fs.db.conn) == 3


def test_marking_outcome_never_moves_rotation(fs):
    a = run(fs)
    rrun(fs, a, "chosen", 2)
    rrun(fs, run(fs), "marking", 4)                                             # the run died mid-mark
    assert rs.cycle_start(fs.db.conn) == 2


def test_v9_adds_exactly_one_column_to_recommendation(tmp_path):
    p = tmp_path / "e.db"
    _v8_db(p)
    before = [tuple(r) for r in sqlite3.connect(p).execute("PRAGMA table_info(recommendation)")]
    DB(p).conn.close()
    after = [tuple(r) for r in sqlite3.connect(p).execute("PRAGMA table_info(recommendation)")]
    assert after[:len(before)] == before and len(after) == len(before) + 1
    assert after[-1][1:5] == ("kind", "TEXT", 1, "'new'")


def test_record_candidates_round_trip_and_set_outcome_keeps_detail(fs):
    r = run(fs)
    row = rs.CandidateRow(lane="movie", media_type="movie", tmdb_id=5, outcome="eligible", source="pmm", features={"a": 1.0},
                          genres=["Drama"], seeds=[{"seed_tmdb_id": 9, "direction": "fwd", "weight": 0.1}])
    fs.write_now(lambda c: rs.record_candidates(c, r, [row]))
    got = fs.db.conn.execute("SELECT features, genres, seeds FROM resurface_candidate").fetchone()
    assert tuple(got) == ('{"a": 1.0}', '["Drama"]', '[{"direction": "fwd", "seed_tmdb_id": 9, "weight": 0.1}]')
    rrun(fs, r, "marking", 1)
    fs.write_now(lambda c: rs.set_outcome(c, r, "mark_failed", detail="entry_gone"))
    fs.write_now(lambda c: rs.set_outcome(c, r, "mark_failed", detail=None))
    assert fs.db.conn.execute("SELECT detail FROM resurface_run").fetchone()[0] == "entry_gone"
