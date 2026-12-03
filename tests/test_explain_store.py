"""Explainer T1: schema v6 and the store helpers."""

import datetime as dt
import json
import sqlite3
import threading
import time

import pytest

import recommender.db as dbmod
from recommender.db import DB, SCHEMA
from recommender.explainer.store import (add_flag, claim_attempt, current_for, day_start, finish_attempt, mark_shown,
                                         prune, rates, save_explanation, units_today)
from recommender.feedback.schedule import TZ
from recommender.feedback.store import FeedbackStore

NOW = dt.datetime(2026, 12, 7, 12, 0, tzinfo=TZ).timestamp()


def _v5_db(p, data=True):
    c = sqlite3.connect(p)
    for script in SCHEMA[:5]:
        c.executescript(script)
    c.execute("PRAGMA user_version = 5")
    if data:
        c.execute("INSERT INTO run (started_at, kind, status) VALUES (1, 'run', 'ok')")
        c.execute("INSERT INTO owner_rule (kind, genre_id, created_at) VALUES ('seed_genre', 27, 1)")
    c.commit()
    c.close()


def row(**kw):
    base = {"run_id": 1, "media_type": "movie", "tmdb_id": 5, "facts_hash": "h1", "prompt_version": 1,
            "origin": "on_demand", "created_at": NOW, "why_status": "ok", "why_text": "Because.",
            "about_status": "ok", "about_text": "A film.", "based_on": {"facts": 1}}
    return {**base, **kw}


def test_v5_to_v6_on_fixture_db(tmp_path):
    p = tmp_path / "e.db"
    _v5_db(p)
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA) >= 6
    tables = {r[0] for r in d.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"explanation", "explanation_flag", "explanation_attempt"} <= tables
    assert d.conn.execute("SELECT COUNT(*) FROM owner_rule").fetchone()[0] == 1       # v5 data kept
    assert sqlite3.connect(tmp_path / "e.db.pre-v6").execute("PRAGMA user_version").fetchone()[0] == 5
    cols = {r[1] for r in d.conn.execute("PRAGMA table_info(explanation)")}
    assert "trigger" not in cols and "origin" in cols


def test_v6_idempotent(tmp_path):
    p = tmp_path / "e.db"
    _v5_db(p)
    DB(p).conn.close()
    before = sorted(tuple(r) for r in sqlite3.connect(p).execute("SELECT type, name, sql FROM sqlite_master"))
    for _ in range(3):
        DB(p).conn.close()
    assert sorted(tuple(r) for r in sqlite3.connect(p).execute("SELECT type, name, sql FROM sqlite_master")) == before


def test_old_engine_v4_code_runs_on_v6(tmp_path, monkeypatch):
    p = tmp_path / "e.db"
    _v5_db(p)
    DB(p).conn.close()
    monkeypatch.setattr(dbmod, "SCHEMA", SCHEMA[:4])
    old = DB(p)                                                  # the 3418a24 engine (rollback image)
    assert old.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)
    rid = old.start_run("run")
    assert old.conn.execute("SELECT COUNT(*) FROM run WHERE id = ?", (rid,)).fetchone()[0] == 1


def test_key_columns_refuse_nulls(tmp_path):
    d = DB(tmp_path / "e.db")
    with pytest.raises(sqlite3.IntegrityError):
        d.conn.execute("INSERT INTO explanation (run_id, media_type, tmdb_id, facts_hash, prompt_version, origin,"
                       " created_at, why_status, about_status, based_on) VALUES (NULL, 'movie', 1, 'h', 1, 'x', 1, 'ok', 'ok', '{}')")
    with pytest.raises(sqlite3.IntegrityError):
        d.conn.execute("INSERT INTO explanation_attempt (at, run_id, media_type, tmdb_id, origin, outcome)"
                       " VALUES (1, 1, NULL, 1, 'x', 'started')")
    d.conn.rollback()


def test_claim_limit_atomic(tmp_path):
    """Two threads race for the last unit of the day: exactly one gets it."""
    p = tmp_path / "e.db"
    DB(p).conn.close()
    got, start = [], threading.Barrier(2)

    def worker():
        d = DB(p)
        start.wait()
        got.append(FeedbackStore(d).write_now(lambda c: claim_attempt(
            c, run_id=1, media_type="movie", tmdb_id=5, origin="on_demand", now=NOW, limit=1)))
    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(got) == 2 and got.count(None) == 1


def test_limit_counts_the_chicago_day(tmp_path):
    d = DB(tmp_path / "e.db")
    yesterday = day_start(NOW) - 60
    claim_attempt(d.conn, run_id=1, media_type="movie", tmdb_id=1, origin="batch", now=yesterday, limit=1)
    assert claim_attempt(d.conn, run_id=1, media_type="movie", tmdb_id=2, origin="batch", now=NOW, limit=1)
    assert claim_attempt(d.conn, run_id=1, media_type="movie", tmdb_id=3, origin="batch", now=NOW, limit=1) is None
    assert units_today(d.conn, NOW) == 1


def test_started_swept_to_no_answer_after_10min(tmp_path):
    d = DB(tmp_path / "e.db")
    aid = claim_attempt(d.conn, run_id=1, media_type="movie", tmdb_id=1, origin="batch", now=NOW, limit=5)
    claim_attempt(d.conn, run_id=1, media_type="movie", tmdb_id=2, origin="batch", now=NOW + 599, limit=5)
    assert d.conn.execute("SELECT outcome FROM explanation_attempt WHERE id = ?", (aid,)).fetchone()[0] == "started"
    claim_attempt(d.conn, run_id=1, media_type="movie", tmdb_id=3, origin="batch", now=NOW + 601, limit=5)
    assert tuple(d.conn.execute("SELECT outcome, detail FROM explanation_attempt WHERE id = ?", (aid,)).fetchone()) == \
        ("no_answer", "stale")


def test_latest_row_is_current_append_only(tmp_path):
    d = DB(tmp_path / "e.db")
    a = save_explanation(d.conn, row(why_text="First."))
    b = save_explanation(d.conn, row(why_text="Second.", origin="rewrite"))
    cur = current_for(d.conn, 1, "movie", 5)
    assert cur["id"] == b and cur["why_text"] == "Second." and cur["based_on"] == '{"facts": 1}'
    assert d.conn.execute("SELECT COUNT(*) FROM explanation").fetchone()[0] == 2 and a != b
    assert current_for(d.conn, 1, "movie", 6) is None


def test_finish_flag_shown_rates_prune(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    aid = claim_attempt(d.conn, run_id=run, media_type="movie", tmdb_id=5, origin="batch", now=NOW, limit=5)
    finish_attempt(d.conn, aid, "ok", 2, None)
    eid = save_explanation(d.conn, row(run_id=run))
    assert mark_shown(d.conn, eid, NOW) and not mark_shown(d.conn, eid, NOW + 5)     # first render only (both parts)
    add_flag(d.conn, eid, "about", "wrong director", NOW)
    r = rates(d.conn, NOW - 86400)
    assert r["units"] == {"ok": 1} and (r["why_shown"], r["about_shown"], r["about_flagged"], r["why_flagged"]) == (1, 1, 1, 0)
    save_explanation(d.conn, row(run_id=999))                     # a run that no longer exists
    out = prune(d.conn, NOW + 401 * 86400)
    assert out == {"explanations": 1, "attempts": 1}
    assert current_for(d.conn, run, "movie", 5) is not None


# ---- first-pass probes (tester) -------------------------------------------------------------------------------

def _claim(c, n=1, now=NOW, limit=1, origin="batch"):
    return claim_attempt(c, run_id=1, media_type="movie", tmdb_id=n, origin=origin, now=now, limit=limit)


def _tables(conn):
    return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY 1")]
            for t in ("explanation", "explanation_flag", "explanation_attempt")}


def test_v4_db_migrates_straight_to_v6_with_one_premigration_copy(tmp_path):
    p = tmp_path / "e.db"
    c = sqlite3.connect(p)
    for script in SCHEMA[:4]:
        c.executescript(script)
    c.execute("PRAGMA user_version = 4")
    c.execute("INSERT INTO run (started_at, kind, status) VALUES (1, 'run', 'ok')")
    c.commit()
    c.close()
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)
    assert d.conn.execute("SELECT COUNT(*) FROM run").fetchone()[0] == 1
    assert {"explanation", "explanation_flag", "explanation_attempt", "owner_rule"} <= {
        r[0] for r in d.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    # one copy, taken before the first step (v5); no pre-v6 copy because v6 was never applied alone
    assert sqlite3.connect(tmp_path / "e.db.pre-v5").execute("PRAGMA user_version").fetchone()[0] == 4
    assert not (tmp_path / "e.db.pre-v6").exists()


def test_pre_v6_copy_is_not_overwritten_and_has_no_v6_tables(tmp_path):
    p = tmp_path / "e.db"
    _v5_db(p)
    DB(p).conn.close()
    pre = tmp_path / "e.db.pre-v6"
    names = {r[0] for r in sqlite3.connect(pre).execute("SELECT name FROM sqlite_master")}
    assert "owner_rule" in names and "explanation" not in names
    stamp = pre.stat().st_mtime_ns
    DB(p).conn.close()
    assert pre.stat().st_mtime_ns == stamp


def test_fresh_db_has_no_premigration_copy(tmp_path):
    DB(tmp_path / "e.db").conn.close()
    assert not list(tmp_path.glob("e.db.pre-*"))


def test_claim_at_limit_boundaries(tmp_path):
    d = DB(tmp_path / "e.db")
    assert _claim(d.conn, 1, limit=0) is None                      # limit 0: nothing is ever claimed
    assert units_today(d.conn, NOW) == 0
    ids = [_claim(d.conn, n, limit=3) for n in (1, 2, 3)]          # exactly up to the limit
    assert all(ids) and len(set(ids)) == 3
    assert _claim(d.conn, 4, limit=3) is None                      # limit reached: refused
    assert units_today(d.conn, NOW) == 3
    assert _claim(d.conn, 5, limit=4)                              # raising the limit frees a unit


def test_finished_and_failed_units_still_count_against_the_limit(tmp_path):
    d = DB(tmp_path / "e.db")
    a = _claim(d.conn, 1, limit=2)
    finish_attempt(d.conn, a, "no_answer", 1, "timeout")
    assert _claim(d.conn, 2, limit=2)
    assert _claim(d.conn, 3, limit=2) is None


def test_chicago_midnight_boundary(tmp_path):
    d = DB(tmp_path / "e.db")
    midnight = dt.datetime(2026, 12, 8, 0, 0, tzinfo=TZ).timestamp()
    assert day_start(midnight) == midnight and day_start(midnight - 1) == midnight - 86400
    assert _claim(d.conn, 1, now=midnight - 1)                     # 23:59:59 on the 7th
    assert _claim(d.conn, 2, now=midnight - 1) is None
    assert _claim(d.conn, 3, now=midnight)                         # 00:00:00 on the 8th: a new day
    assert _claim(d.conn, 4, now=midnight + 1) is None
    # UTC midnight (18:00 Chicago in December) is not the boundary
    utc_midnight = dt.datetime(2026, 12, 7, 0, 0, tzinfo=dt.timezone.utc).timestamp()
    assert day_start(utc_midnight) == dt.datetime(2026, 12, 6, 0, 0, tzinfo=TZ).timestamp()


@pytest.mark.parametrize("day, hours", [((2026, 3, 8), 23), ((2026, 11, 1), 25)])
def test_chicago_dst_days(tmp_path, day, hours):
    d = DB(tmp_path / "e.db")
    start = dt.datetime(*day, 0, 0, tzinfo=TZ).timestamp()
    nxt = dt.datetime(*day, 0, 0, tzinfo=TZ) + dt.timedelta(days=1)
    nxt = dt.datetime(nxt.year, nxt.month, nxt.day, 0, 0, tzinfo=TZ).timestamp()
    assert (nxt - start) / 3600 == hours                           # the day really is 23 or 25 hours long
    assert day_start(start + 60) == start and day_start(nxt - 1) == start and day_start(nxt) == nxt
    assert _claim(d.conn, 1, now=start + 60)
    assert _claim(d.conn, 2, now=nxt - 1) is None                  # last second of the DST day: same day
    assert _claim(d.conn, 3, now=nxt)                              # next local midnight: new day


def test_sweep_boundary_exactly_600s(tmp_path):
    d = DB(tmp_path / "e.db")
    aid = _claim(d.conn, 1, limit=9)
    _claim(d.conn, 2, now=NOW + 600, limit=9)                      # exactly 600 s old: not stale yet
    assert d.conn.execute("SELECT outcome FROM explanation_attempt WHERE id = ?", (aid,)).fetchone()[0] == "started"
    _claim(d.conn, 3, now=NOW + 600.001, limit=9)
    assert d.conn.execute("SELECT outcome FROM explanation_attempt WHERE id = ?", (aid,)).fetchone()[0] == "no_answer"


def test_sweep_only_touches_started_and_swept_units_still_count(tmp_path):
    d = DB(tmp_path / "e.db")
    done = _claim(d.conn, 1, limit=9)
    finish_attempt(d.conn, done, "ok", 2)
    stale = _claim(d.conn, 2, limit=9)
    _claim(d.conn, 3, now=NOW + 3600, limit=9)
    assert d.conn.execute("SELECT outcome, detail FROM explanation_attempt WHERE id = ?", (done,)).fetchone()[:] == ("ok", None)
    assert d.conn.execute("SELECT outcome FROM explanation_attempt WHERE id = ?", (stale,)).fetchone()[0] == "no_answer"
    assert units_today(d.conn, NOW + 3600) == 3                    # swept units stay counted (calls were made)


def test_busy_second_connection_during_claim(tmp_path):
    p = tmp_path / "e.db"
    d = DB(p)
    _claim(d.conn, 1, limit=9)
    d.conn.commit()
    before = _tables(d.conn)
    other = sqlite3.connect(p, timeout=0.1)
    other.execute("BEGIN IMMEDIATE")                               # a writer holds the lock
    try:
        t0 = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked|busy"):
            FeedbackStore(d).write_now(lambda c: _claim(c, 2, limit=9), busy_ms=300)
        assert 0.25 <= time.monotonic() - t0 < 5               # it waited, then raised
        assert not d.conn.in_transaction
    finally:
        other.rollback()
        other.close()
    assert _tables(d.conn) == before                               # nothing half-written
    assert FeedbackStore(d).write_now(lambda c: _claim(c, 2, limit=9))   # and it works once the lock is gone


def test_busy_error_mid_claim_rolls_back_the_sweep(tmp_path):
    """If the INSERT fails after the sweep ran, the sweep is rolled back with it."""
    d = DB(tmp_path / "e.db")
    aid = _claim(d.conn, 1, limit=9)
    d.conn.commit()

    def boom(c):
        _claim(c, 2, now=NOW + 3600, limit=9)
        raise RuntimeError("after claim")
    with pytest.raises(RuntimeError):
        FeedbackStore(d).write_now(boom)
    assert d.conn.execute("SELECT outcome FROM explanation_attempt WHERE id = ?", (aid,)).fetchone()[0] == "started"
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_attempt").fetchone()[0] == 1


def test_save_explanation_json_fields_dict_list_string_none(tmp_path):
    d = DB(tmp_path / "e.db")
    a = save_explanation(d.conn, row(why_template={"b": 1, "a": [1, 2]}, why_failures=["number", "name"],
                                     based_on={"z": 1, "a": 2}))
    r = d.conn.execute("SELECT why_template, why_failures, based_on FROM explanation WHERE id = ?", (a,)).fetchone()
    assert tuple(r) == ('{"a": [1, 2], "b": 1}', '["number", "name"]', '{"a": 2, "z": 1}')    # sorted keys
    pre = '{"already":  "json"}'
    b = save_explanation(d.conn, row(why_template=pre, why_failures="[]", based_on=pre))
    r = d.conn.execute("SELECT why_template, why_failures, based_on FROM explanation WHERE id = ?", (b,)).fetchone()
    assert tuple(r) == (pre, "[]", pre)                            # strings stored verbatim, not double-encoded
    c = save_explanation(d.conn, row(why_template=None, why_failures=None))
    r = d.conn.execute("SELECT why_template, why_failures FROM explanation WHERE id = ?", (c,)).fetchone()
    assert tuple(r) == (None, None)                                # NULL stays NULL, not the string 'null'
    assert json.loads(current_for(d.conn, 1, "movie", 5)["based_on"]) == {"facts": 1}
    assert current_for(d.conn, 1, "movie", 5)["first_shown_at"] is None


def test_save_explanation_missing_required_field_raises(tmp_path):
    d = DB(tmp_path / "e.db")
    bad = row()
    del bad["facts_hash"]
    with pytest.raises(sqlite3.IntegrityError):
        save_explanation(d.conn, bad)
    bad = row()
    del bad["based_on"]
    with pytest.raises(sqlite3.IntegrityError):
        save_explanation(d.conn, bad)
    assert d.conn.execute("SELECT COUNT(*) FROM explanation").fetchone()[0] == 0


def test_current_for_after_saves_for_different_picks(tmp_path):
    d = DB(tmp_path / "e.db")
    a1 = save_explanation(d.conn, row(tmdb_id=5, why_text="a1"))
    b1 = save_explanation(d.conn, row(tmdb_id=6, why_text="b1"))
    a2 = save_explanation(d.conn, row(tmdb_id=5, why_text="a2"))
    c1 = save_explanation(d.conn, row(tmdb_id=5, media_type="tv", why_text="tv5"))
    r2 = save_explanation(d.conn, row(run_id=2, tmdb_id=5, why_text="run2"))
    b2 = save_explanation(d.conn, row(tmdb_id=6, why_text="b2"))
    assert current_for(d.conn, 1, "movie", 5)["id"] == a2
    assert current_for(d.conn, 1, "movie", 6)["id"] == b2
    assert current_for(d.conn, 1, "tv", 5)["id"] == c1
    assert current_for(d.conn, 2, "movie", 5)["id"] == r2
    assert current_for(d.conn, 3, "movie", 5) is None
    assert d.conn.execute("SELECT COUNT(*) FROM explanation").fetchone()[0] == 6 and a1 != a2 and b1 != b2


def test_mark_shown_only_once_and_unknown_id(tmp_path):
    d = DB(tmp_path / "e.db")
    e = save_explanation(d.conn, row())
    assert mark_shown(d.conn, e, 100.0) is True
    assert mark_shown(d.conn, e, 200.0) is False
    assert d.conn.execute("SELECT first_shown_at FROM explanation WHERE id = ?", (e,)).fetchone()[0] == 100.0
    assert mark_shown(d.conn, 9999, 1.0) is False
    # a newer explanation for the same pick has its own first_shown_at
    e2 = save_explanation(d.conn, row(why_text="new"))
    assert mark_shown(d.conn, e2, 300.0) is True


def test_rates_count_only_first_shown_since_cutoff_and_flags_once_per_explanation(tmp_path):
    d = DB(tmp_path / "e.db")
    cutoff = NOW - 1000
    old = save_explanation(d.conn, row(tmdb_id=1))
    new = save_explanation(d.conn, row(tmdb_id=2))
    save_explanation(d.conn, row(tmdb_id=3))                        # never shown, never flagged: not counted
    bad_why = save_explanation(d.conn, row(tmdb_id=4, why_status="withheld", about_status="off"))
    edge = save_explanation(d.conn, row(tmdb_id=5))
    mark_shown(d.conn, old, cutoff - 1)
    mark_shown(d.conn, new, cutoff + 1)
    mark_shown(d.conn, bad_why, cutoff + 1)
    mark_shown(d.conn, edge, cutoff)                                # exactly the cutoff counts (>=)
    mark_shown(d.conn, old, cutoff + 500)                           # a re-show must not move it into the window
    for part in ("about", "about", "about", "why"):                 # repeated flags: one per explanation and part
        add_flag(d.conn, new, part, None, NOW)
    add_flag(d.conn, old, "about", "stale flag", NOW)               # flag on an explanation first shown before
    r = rates(d.conn, cutoff)
    assert r["why_shown"] == 2 and r["about_shown"] == 2            # why: new, edge; about: new, edge (bad_why is withheld/off)
    assert r["about_flagged"] == 1 and r["why_flagged"] == 1
    # attempts are windowed by `at`
    a = _claim(d.conn, 1, now=cutoff - 5, limit=9)
    finish_attempt(d.conn, a, "ok", 1)
    b = _claim(d.conn, 2, now=cutoff + 5, limit=9)
    finish_attempt(d.conn, b, "withheld", 1)
    assert rates(d.conn, cutoff)["units"] == {"withheld": 1}
    assert rates(d.conn, 0)["units"] == {"ok": 1, "withheld": 1}


def test_rates_empty(tmp_path):
    d = DB(tmp_path / "e.db")
    assert rates(d.conn, 0) == {"units": {}, "why_shown": 0, "why_flagged": 0, "about_shown": 0, "about_flagged": 0}


def test_prune_keeps_explanations_of_existing_runs_including_pruned_previews(tmp_path):
    d = DB(tmp_path / "e.db")
    live = d.start_run("run")
    preview = d.start_run("preview")
    # a preview whose details were pruned keeps its run row (and its candidates are gone)
    d.conn.execute("DELETE FROM candidate WHERE run_id = ?", (preview,))
    d.conn.commit()
    keep1 = save_explanation(d.conn, row(run_id=live))
    keep2 = save_explanation(d.conn, row(run_id=preview))
    gone = save_explanation(d.conn, row(run_id=4242))
    add_flag(d.conn, keep1, "why", None, NOW)
    add_flag(d.conn, keep2, "about", None, NOW)
    add_flag(d.conn, gone, "why", None, NOW)
    out = prune(d.conn, NOW)
    assert out == {"explanations": 1, "attempts": 0}
    ids = {r[0] for r in d.conn.execute("SELECT id FROM explanation")}
    assert ids == {keep1, keep2}
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_flag").fetchone()[0] == 2     # orphan flag removed only
    assert prune(d.conn, NOW) == {"explanations": 0, "attempts": 0}                          # idempotent


def test_prune_attempt_age_boundary(tmp_path):
    d = DB(tmp_path / "e.db")
    keep = _claim(d.conn, 1, now=NOW - 400 * 86400, limit=99)       # exactly 400 days old: kept
    _claim(d.conn, 2, now=NOW - 400 * 86400 - 1, limit=99)
    out = prune(d.conn, NOW)
    assert out["attempts"] == 1
    assert [r[0] for r in d.conn.execute("SELECT id FROM explanation_attempt")] == [keep]


def test_helpers_never_commit_rollback_leaves_nothing(tmp_path):
    p = tmp_path / "e.db"
    d = DB(p)
    run = d.start_run("run")
    d.conn.commit()
    before = _tables(d.conn)

    class Abort(Exception):
        pass

    def everything(c):
        aid = claim_attempt(c, run_id=run, media_type="movie", tmdb_id=5, origin="batch", now=NOW, limit=5)
        finish_attempt(c, aid, "ok", 2, "x")
        eid = save_explanation(c, row(run_id=run))
        mark_shown(c, eid, NOW)
        add_flag(c, eid, "why", "n", NOW)
        current_for(c, run, "movie", 5)
        rates(c, 0)
        prune(c, NOW + 999 * 86400)
        assert c.in_transaction
        raise Abort
    with pytest.raises(Abort):
        FeedbackStore(d).write_now(everything)
    assert _tables(d.conn) == before
    assert _tables(sqlite3.connect(p)) == before                    # another connection sees nothing either


def test_helpers_run_cleanly_under_write_now_without_split_transaction(tmp_path):
    """write_now raises SplitTransaction if a helper commits or rolls back by itself."""
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")

    def go(c):
        aid = claim_attempt(c, run_id=run, media_type="movie", tmdb_id=5, origin="batch", now=NOW, limit=5)
        eid = save_explanation(c, row(run_id=run))
        mark_shown(c, eid, NOW)
        add_flag(c, eid, "about", None, NOW)
        finish_attempt(c, aid, "ok", 1)
        prune(c, NOW)
        return aid, eid
    aid, eid = FeedbackStore(d).write_now(go)
    assert sqlite3.connect(tmp_path / "e.db").execute("SELECT COUNT(*) FROM explanation WHERE id = ?", (eid,)).fetchone()[0] == 1



# --- T1 review fixes ---------------------------------------------------------------------------------
def test_day_start_is_chicago_midnight_incl_dst_days():
    assert day_start(NOW) == dt.datetime(2026, 12, 7, 0, 0, tzinfo=TZ).timestamp()
    for y, m, d, hours in ((2026, 3, 8, 23), (2026, 11, 1, 25)):
        noon = dt.datetime(y, m, d, 12, 0, tzinfo=TZ).timestamp()
        nxt = dt.datetime(y, m, d, 12, 0, tzinfo=TZ).timestamp() + 86400 * 2
        assert day_start(noon) == dt.datetime(y, m, d, 0, 0, tzinfo=TZ).timestamp()
        assert (day_start(dt.datetime(y, m, d + 1, 12, 0, tzinfo=TZ).timestamp()) - day_start(noon)) / 3600 == hours
    late = dt.datetime(2026, 12, 7, 23, 30, tzinfo=TZ).timestamp()       # already 8 Dec in UTC
    assert day_start(late) == day_start(NOW)


def test_claim_waits_for_a_held_write_lock_deterministically(tmp_path):
    p = tmp_path / "e.db"
    DB(p).conn.close()
    a = sqlite3.connect(p, timeout=0)
    a.execute("BEGIN IMMEDIATE")
    claim_attempt(a, run_id=1, media_type="movie", tmdb_id=5, origin="on_demand", now=NOW, limit=1)
    with pytest.raises(sqlite3.OperationalError):                     # B can't even start until A finishes
        FeedbackStore(DB(p)).write_now(lambda c: claim_attempt(c, run_id=1, media_type="movie", tmdb_id=6,
                                                               origin="on_demand", now=NOW, limit=1), busy_ms=200)
    a.commit()
    assert FeedbackStore(DB(p)).write_now(lambda c: claim_attempt(c, run_id=1, media_type="movie", tmdb_id=6,
                                                                  origin="on_demand", now=NOW, limit=1)) is None


def test_about_shown_separately_and_flag_marks_shown(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    eid = save_explanation(d.conn, row(run_id=run))
    mark_shown(d.conn, eid, NOW, parts=("why",))                      # About switched off: not rendered
    r = rates(d.conn, NOW - 1)
    assert (r["why_shown"], r["about_shown"]) == (1, 0)
    other = save_explanation(d.conn, row(run_id=run, tmdb_id=6))      # never marked (a missed best-effort mark)
    add_flag(d.conn, other, "why", "wrong viewer", NOW)
    r = rates(d.conn, NOW - 1)
    assert (r["why_shown"], r["why_flagged"]) == (2, 1)


def test_save_refuses_unknown_keys_and_bad_json(tmp_path):
    d = DB(tmp_path / "e.db")
    with pytest.raises(ValueError, match="about_txt"):
        save_explanation(d.conn, row(about_txt="typo"))
    with pytest.raises(ValueError):
        save_explanation(d.conn, row(why_template="not json {"))
    eid = save_explanation(d.conn, row(why_template='{"a": 1}', why_failures=["vh"]))
    r = current_for(d.conn, 1, "movie", 5)
    assert r["id"] == eid and r["why_template"] == '{"a": 1}' and r["why_failures"] == '["vh"]'


def test_prune_flags_previews_and_the_400_day_boundary(tmp_path):
    d = DB(tmp_path / "e.db")
    pv = d.start_run("preview")
    d.conn.execute("UPDATE run SET started_at = ? WHERE id = ?", (NOW - 31 * 86400, pv))
    young = d.start_run("preview")
    d.conn.execute("UPDATE run SET started_at = ? WHERE id = ?", (NOW - 29 * 86400, young))
    young_e = save_explanation(d.conn, row(run_id=young))
    live = d.start_run("run")
    old_pv = save_explanation(d.conn, row(run_id=pv))
    add_flag(d.conn, old_pv, "why", None, NOW)
    keep = save_explanation(d.conn, row(run_id=live))
    for age in (400 * 86400 - 1, 400 * 86400 + 1):
        d.conn.execute("INSERT INTO explanation_attempt (at, run_id, media_type, tmdb_id, origin, outcome)"
                       " VALUES (?, 1, 'movie', 1, 'batch', 'ok')", (NOW - age,))
    out = prune(d.conn, NOW)
    assert out == {"explanations": 1, "attempts": 1}
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_flag").fetchone()[0] == 0
    assert current_for(d.conn, live, "movie", 5)["id"] == keep
    assert current_for(d.conn, young, "movie", 5)["id"] == young_e               # a 29-day-old preview stays


def test_v6_is_purely_additive(tmp_path):
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    _v5_db(a, data=False)
    c = sqlite3.connect(b)
    for script in SCHEMA[:6]:                                    # v6 as deployed, whatever comes after it
        c.executescript(script)
    c.close()
    q = "SELECT name, sql FROM sqlite_master WHERE type IN ('table', 'index') AND name NOT LIKE 'sqlite_%'"
    v5 = dict(sqlite3.connect(a).execute(q).fetchall())
    v6 = dict(sqlite3.connect(b).execute(q).fetchall())
    assert set(v6) - set(v5) == {"explanation", "explanation_pick", "explanation_flag", "explanation_flag_expl",
                                 "explanation_attempt", "explanation_attempt_at"}
    assert all(v6[k] == v5[k] for k in v5)


def test_console_rollback_code_v5_runs_on_v6(tmp_path, monkeypatch):
    p = tmp_path / "e.db"
    _v5_db(p)
    DB(p).conn.close()
    monkeypatch.setattr(dbmod, "SCHEMA", SCHEMA[:5])
    old = DB(p)                                                  # the 796daa1 console (rollback image)
    assert old.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)
    assert old.conn.execute("SELECT COUNT(*) FROM owner_rule").fetchone()[0] == 1
