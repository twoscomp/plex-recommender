"""tv-feedback T1: schema v8 and the show-progress / quiet-signal store. No network."""

import re
import sqlite3

import pytest

import recommender.db as dbmod
from recommender.db import DB, SCHEMA
from recommender.feedback import shows_store as ss
from recommender.feedback.shows_store import Episode
from recommender.feedback.store import FeedbackStore

ALTERED_LATER = {"recommendation", "ask"}   # tables a later version ALTERs (v9: kind; v10: ask-discuss)

V8_TABLES = {"episode_watch", "show_progress", "quiet_signal"}
U, W, SHOW = 11, 12, 500


def _v7_db(p):
    c = sqlite3.connect(p)
    for script in SCHEMA[:7]:
        c.executescript(script)
    c.execute("PRAGMA user_version = 7")
    c.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, rec_id, kids, state)"
              " VALUES (11, 'tv', 500, 1, 100.0, 9, 0, 'prompted'), (11, 'tv', 500, 2, 200.0, NULL, 1, 'dropped'),"
              " (12, 'movie', 7, 0, 50.0, NULL, 0, 'prompted'), (12, 'tv', 501, 0, 60.0, NULL, 0, 'new')")
    c.commit()
    c.close()


@pytest.fixture
def fs(tmp_path):
    return FeedbackStore(DB(tmp_path / "e.db"))


def w(fs, fn):
    return fs.write_now(fn)


def test_v7_to_v8_on_fixture_db(tmp_path):
    p = tmp_path / "e.db"
    _v7_db(p)
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA) >= 8
    tables = {r[0] for r in d.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert V8_TABLES <= tables
    idx = {r[0] for r in d.conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"show_progress_state", "quiet_signal_once", "quiet_signal_recorded"} <= idx
    assert d.conn.execute("SELECT COUNT(*) FROM watch_event").fetchone()[0] == 4
    assert sqlite3.connect(tmp_path / "e.db.pre-v8").execute("PRAGMA user_version").fetchone()[0] == 7


def test_v8_additive_and_no_checks(tmp_path):
    p = tmp_path / "e.db"
    _v7_db(p)
    before = dict(sqlite3.connect(p).execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
    DB(p).conn.close()
    after = dict(sqlite3.connect(p).execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
    assert all(after[k] == v for k, v in before.items() if k not in ALTERED_LATER)   # v9 ALTERs recommendation
    assert not any(re.search(r"\bCHECK\s*\(", dbmod._COMMENTS.sub("", after[t]), re.I) for t in V8_TABLES)


def test_v8_idempotent(tmp_path):
    p = tmp_path / "e.db"
    _v7_db(p)
    DB(p).conn.close()
    q = "SELECT type, name, sql FROM sqlite_master ORDER BY name"
    before = sqlite3.connect(p).execute(q).fetchall()
    mtime = (tmp_path / "e.db.pre-v8").stat().st_mtime
    for _ in range(3):
        DB(p).conn.close()
    assert sqlite3.connect(p).execute(q).fetchall() == before
    assert (tmp_path / "e.db.pre-v8").stat().st_mtime == mtime


@pytest.mark.parametrize("n", [6, 7])
def test_engine_v7_code_runs_on_v8(tmp_path, monkeypatch, n):
    p = tmp_path / "e.db"
    _v7_db(p)
    DB(p).conn.close()
    monkeypatch.setattr(dbmod, "SCHEMA", SCHEMA[:n])
    old = DB(p)                                   # 6: the deployed engine 65b652f; 7: rollback console 1458878
    assert old.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)
    rid = old.start_run("run")
    assert old.conn.execute("SELECT COUNT(*) FROM run WHERE id = ?", (rid,)).fetchone()[0] == 1


@pytest.mark.parametrize("table,cols", [
    ("episode_watch", ["plex_user_id", "tmdb_id", "season", "episode", "watched_at"]),
    ("show_progress", ["plex_user_id", "tmdb_id", "start_season", "threshold", "episodes", "state"]),
    ("quiet_signal", ["plex_user_id", "media_type", "tmdb_id", "kind", "season", "at", "origin"]),
])
def test_key_columns_not_null(fs, table, cols):
    info = {r[1]: r[3] for r in fs.db.conn.execute(f"PRAGMA table_info({table})")}
    assert all(info[c] == 1 for c in cols)


def test_add_episodes_rewatch_once_and_earliest_wins(fs):
    n = w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 1, 50.0, 1), Episode(1, 2, 60.0, 2),
                                                     Episode(0, 1, 10.0, 3)]))
    assert n == 2                                                       # season 0 (specials) ignored
    n = w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 1, 90.0, 4), Episode(1, 2, 40.0, 5)]))
    assert n == 0
    rows = fs.db.conn.execute("SELECT episode, watched_at, tautulli_row_id FROM episode_watch ORDER BY episode").fetchall()
    assert [tuple(r) for r in rows] == [(1, 50.0, 1), (2, 40.0, 5)]


def test_upsert_progress_recomputes_counts_and_fixes_first_sight(fs):
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(2, 1, 100.0), Episode(2, 2, 110.0)]))
    r = w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=2, threshold=3,
                                           plex_key="k1", title="Show", rec_id=None, live_at=None))
    assert (r["episodes"], r["start_episodes"], r["first_at"], r["last_at"], r["state"]) == (2, 2, 100.0, 110.0, "watching")
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(3, 1, 120.0), Episode(1, 1, 90.0)]))
    r = w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=2,
                                           plex_key="k2", title="Other", rec_id=9, live_at=115.0, state="reached"))
    assert (r["start_season"], r["threshold"], r["state"], r["title"]) == (2, 3, "watching", "Show")  # fixed
    assert (r["episodes"], r["start_episodes"], r["first_at"], r["last_at"]) == (4, 2, 90.0, 120.0)
    assert (r["plex_key"], r["rec_id"], r["live_at"]) == ("k2", 9, 115.0)
    r = w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=2, threshold=3, live_at=200.0))
    assert r["live_at"] == 115.0 and r["plex_key"] == "k2" and r["rec_id"] == 9


def test_upsert_progress_needs_episodes(fs):
    with pytest.raises(ValueError):
        w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=3))


def test_set_state_keeps_reached_at(fs):
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 1, 1.0)]))
    w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=3))
    assert w(fs, lambda c: ss.set_state(c, U, SHOW, "reached", expect="watching", reached_at=5.0))
    assert not w(fs, lambda c: ss.set_state(c, U, SHOW, "abandoned", expect="watching"))   # CAS: state moved
    assert w(fs, lambda c: ss.set_state(c, U, SHOW, "abandoned", expect="reached"))
    r = ss.get_progress(fs.db.conn, U, SHOW)
    assert (r["state"], r["reached_at"]) == ("abandoned", 5.0)


def test_quiet_signal_unique_and_withdraw(fs):
    kw = dict(plex_user_id=U, tmdb_id=SHOW, season=1, at=10.0, recorded_at=11.0)
    assert w(fs, lambda c: ss.record_quiet(c, kind=ss.FINISHED, **kw)) is True
    assert w(fs, lambda c: ss.record_quiet(c, kind=ss.FINISHED, **kw)) is False
    assert w(fs, lambda c: ss.record_quiet(c, kind=ss.FINISHED, **{**kw, "season": 2})) is True
    assert w(fs, lambda c: ss.record_quiet(c, kind=ss.ABANDONED, episodes=1, threshold=3, **kw)) is True
    assert w(fs, lambda c: ss.withdraw_abandoned(c, U, SHOW, 50.0)) == 1
    assert w(fs, lambda c: ss.withdraw_abandoned(c, U, SHOW, 60.0)) == 0          # already withdrawn
    rows = fs.db.conn.execute("SELECT kind, withdrawn_at FROM quiet_signal ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [(ss.FINISHED, None), (ss.FINISHED, None), (ss.ABANDONED, 50.0)]


def test_switchover_copies_tv_watch_events_once(tmp_path):
    p = tmp_path / "e.db"
    _v7_db(p)
    fs = FeedbackStore(DB(p))
    assert w(fs, lambda c: ss.switchover_copy(c, 300.0)) == 2
    assert w(fs, lambda c: ss.switchover_copy(c, 400.0)) == 0
    rows = fs.db.conn.execute("SELECT plex_user_id, tmdb_id, kind, season, at, recorded_at, rec_id, kids, origin"
                              " FROM quiet_signal ORDER BY season").fetchall()
    assert [tuple(r) for r in rows] == [(11, 500, ss.FINISHED, 1, 100.0, 300.0, 9, 0, "switchover"),
                                        (11, 500, ss.FINISHED, 2, 200.0, 300.0, None, 1, "switchover")]


def test_show_prompt_blocked_any_prompt_or_event(tmp_path):
    p = tmp_path / "e.db"
    _v7_db(p)
    d = DB(p)
    c = d.conn
    assert ss.show_prompt_blocked(c, 11, 500)                # old season events (prompted, dropped)
    assert ss.show_prompt_blocked(c, 12, 501)                # a season-0 show event already exists
    assert not ss.show_prompt_blocked(c, 12, 500)            # someone else's events don't block
    assert not ss.show_prompt_blocked(c, 12, 7)              # a movie isn't a show
    c.execute("INSERT INTO prompt (plex_user_id, discord_user_id, media_type, tmdb_id, season, status)"
              " VALUES (13, '100000000000000003', 'tv', 600, 3, 'undeliverable')")
    assert ss.show_prompt_blocked(c, 13, 600)


# --- Phase A probes (tester) -------------------------------------------------------------------------

def _eps(fs):
    return [tuple(r) for r in fs.db.conn.execute(
        "SELECT season, episode, watched_at, tautulli_row_id FROM episode_watch ORDER BY season, episode")]


def test_add_episodes_tie_keeps_first_row_id(fs):
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 1, 50.0, 1)]))
    assert w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 1, 50.0, 2)])) == 0
    assert _eps(fs) == [(1, 1, 50.0, 1)]                  # equal time: the first stays


def test_add_episodes_duplicates_within_one_batch_earliest_wins(fs):
    n = w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 1, 90.0, 1), Episode(1, 1, 40.0, 2),
                                                     Episode(1, 1, 40.0, 3), Episode(1, 1, 70.0, 4)]))
    assert n == 1
    assert _eps(fs) == [(1, 1, 40.0, 2)]


def test_add_episodes_earlier_play_with_no_row_id_clears_row_id(fs):
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 1, 50.0, 7)]))
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 1, 10.0, None)]))
    assert _eps(fs) == [(1, 1, 10.0, None)]               # row id travels with the winning play


def test_add_episodes_people_and_shows_independent(fs):
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 1, 5.0)]))
    assert w(fs, lambda c: ss.add_episodes(c, W, SHOW, [Episode(1, 1, 5.0)])) == 1
    assert w(fs, lambda c: ss.add_episodes(c, U, SHOW + 1, [Episode(1, 1, 5.0)])) == 1


def test_add_episodes_negative_season_and_empty_ignored(fs):
    assert w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(-1, 1, 5.0)])) == 0
    assert w(fs, lambda c: ss.add_episodes(c, U, SHOW, [])) == 0
    assert _eps(fs) == []


def test_watched_episodes_scoped_to_season_and_pair(fs):
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 1, 1.0), Episode(1, 3, 2.0), Episode(2, 1, 3.0)]))
    w(fs, lambda c: ss.add_episodes(c, W, SHOW, [Episode(1, 9, 1.0)]))
    assert ss.watched_episodes(fs.db.conn, U, SHOW, 1) == {1, 3}
    assert ss.watched_episodes(fs.db.conn, U, SHOW, 5) == set()


def test_upsert_progress_concurrent_writes_in_write_now(tmp_path):
    """Two threads each add episodes and upsert inside write_now: the counts match the rows, one progress row."""
    import threading
    fs = FeedbackStore(DB(tmp_path / "e.db"))
    errs = []

    def worker(base):
        try:
            for i in range(10):
                def fn(c, i=i):
                    ss.add_episodes(c, U, SHOW, [Episode(1, base + i + 1, 100.0 + base + i)])
                    ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=3)
                fs.write_now(fn)
        except Exception as e:                            # noqa: BLE001
            errs.append(e)

    ts_ = [threading.Thread(target=worker, args=(b,)) for b in (0, 100)]
    [t.start() for t in ts_]
    [t.join() for t in ts_]
    assert not errs
    r = ss.get_progress(fs.db.conn, U, SHOW)
    assert (r["episodes"], r["start_episodes"]) == (20, 20)
    assert fs.db.conn.execute("SELECT COUNT(*) FROM show_progress").fetchone()[0] == 1


def test_write_now_rolls_back_all_helper_writes_on_error(fs):
    def fn(c):
        ss.add_episodes(c, U, SHOW, [Episode(1, 1, 1.0)])
        ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=3)
        ss.record_quiet(c, plex_user_id=U, tmdb_id=SHOW, kind=ss.FINISHED, season=1, at=1.0, recorded_at=2.0)
        raise RuntimeError("boom")
    with pytest.raises(RuntimeError):
        w(fs, fn)
    for t in V8_TABLES:
        assert fs.db.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0


def test_write_now_busy_raises_and_leaves_nothing(tmp_path):
    p = tmp_path / "e.db"
    fs = FeedbackStore(DB(p))
    blocker = sqlite3.connect(p, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(sqlite3.OperationalError):
            fs.write_now(lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 1, 1.0)]), busy_ms=50)
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert fs.db.conn.execute("SELECT COUNT(*) FROM episode_watch").fetchone()[0] == 0


def test_upsert_progress_title_not_overwritten_and_kids_fixed_at_creation(fs):
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 1, 1.0)]))
    w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=3, kids=True))
    r = w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=3, kids=False))
    assert r["kids"] == 1                                 # reflag is a separate path (T5), not upsert


def test_upsert_progress_isolated_per_person(fs):
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 1, 1.0), Episode(1, 2, 2.0)]))
    w(fs, lambda c: ss.add_episodes(c, W, SHOW, [Episode(2, 1, 9.0)]))
    w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=3))
    r = w(fs, lambda c: ss.upsert_progress(c, plex_user_id=W, tmdb_id=SHOW, start_season=2, threshold=2))
    assert (r["episodes"], r["start_episodes"]) == (1, 1)
    assert ss.get_progress(fs.db.conn, U, SHOW)["episodes"] == 2


def test_record_quiet_kind_and_season_distinct_and_withdraw_scoped(fs):
    kw = dict(plex_user_id=U, tmdb_id=SHOW, at=1.0, recorded_at=2.0)
    w(fs, lambda c: ss.record_quiet(c, kind=ss.ABANDONED, season=1, **kw))
    w(fs, lambda c: ss.record_quiet(c, kind=ss.FINISHED, season=1, **kw))
    w(fs, lambda c: ss.record_quiet(c, kind=ss.ABANDONED, season=1, **{**kw, "plex_user_id": W}))
    assert w(fs, lambda c: ss.withdraw_abandoned(c, U, SHOW, 9.0)) == 1       # not the finish, not W's
    rows = fs.db.conn.execute("SELECT plex_user_id, kind, withdrawn_at FROM quiet_signal ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [(U, ss.ABANDONED, 9.0), (U, ss.FINISHED, None), (W, ss.ABANDONED, None)]


def test_switchover_does_not_clobber_existing_signal(tmp_path):
    p = tmp_path / "e.db"
    _v7_db(p)
    fs = FeedbackStore(DB(p))
    w(fs, lambda c: ss.record_quiet(c, plex_user_id=11, tmdb_id=500, kind=ss.FINISHED, season=1, at=1.0,
                                    recorded_at=2.0, origin="live"))
    assert w(fs, lambda c: ss.switchover_copy(c, 300.0)) == 1                 # season 1 already has a live row
    origin = fs.db.conn.execute("SELECT origin FROM quiet_signal WHERE season = 1").fetchone()[0]
    assert origin == "live"


def _pair(fs, eps=((1, 1, 10.0), (1, 2, 20.0)), threshold=3):
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(*e) for e in eps]))
    return w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=threshold,
                                              live_at=10.0))


def test_add_episodes_skips_unmatched_episode_numbers(fs):
    assert w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, None, 1.0), Episode(None, 2, 1.0),
                                                         Episode(1, 0, 1.0), Episode(1, 3, 1.0)])) == 1


def test_live_at_keeps_earliest_live_play(fs):
    _pair(fs)
    r = w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=3, live_at=5.0))
    assert r["live_at"] == 5.0
    r = w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=3, live_at=None))
    assert r["live_at"] == 5.0


def test_mark_abandoned_then_poller_reaches_withdraws(fs):
    """Interleaving B: the abandoned pass commits first; the poller's later reach withdraws the signal."""
    _pair(fs)
    assert w(fs, lambda c: ss.mark_abandoned(c, U, SHOW, expect_last_at=20.0, expect_episodes=2, recorded_at=99.0))
    r = fs.db.conn.execute("SELECT kind, season, at, episodes, threshold, withdrawn_at FROM quiet_signal").fetchone()
    assert tuple(r) == (ss.ABANDONED, 1, 20.0, 2, 3, None)
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 3, 30.0)]))
    w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=3))
    assert w(fs, lambda c: ss.mark_reached(c, U, SHOW, 30.0))
    assert ss.get_progress(fs.db.conn, U, SHOW)["state"] == "reached"
    assert fs.db.conn.execute("SELECT withdrawn_at FROM quiet_signal").fetchone()[0] == 30.0


def test_mark_abandoned_refused_when_an_episode_arrived_meanwhile(fs):
    """Interleaving A: the poller writes episode 3 and reaches during the pass's network calls."""
    _pair(fs)
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 3, 30.0)]))
    w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=3))
    w(fs, lambda c: ss.mark_reached(c, U, SHOW, 30.0))
    assert not w(fs, lambda c: ss.mark_abandoned(c, U, SHOW, expect_last_at=20.0, expect_episodes=2, recorded_at=99.0))
    assert fs.db.conn.execute("SELECT COUNT(*) FROM quiet_signal").fetchone()[0] == 0
    assert ss.get_progress(fs.db.conn, U, SHOW)["state"] == "reached"


def test_mark_abandoned_refused_on_new_episode_still_below_threshold(fs):
    _pair(fs, eps=((1, 1, 10.0),))
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 2, 40.0)]))
    w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=3))
    assert not w(fs, lambda c: ss.mark_abandoned(c, U, SHOW, expect_last_at=10.0, expect_episodes=1, recorded_at=99.0))


def test_mark_reached_not_from_past_at_launch_or_reached(fs):
    _pair(fs)
    w(fs, lambda c: ss.set_state(c, U, SHOW, "past_at_launch", expect="watching"))
    assert not w(fs, lambda c: ss.mark_reached(c, U, SHOW, 30.0))
    assert ss.get_progress(fs.db.conn, U, SHOW)["reached_at"] is None


def test_counting_s1e1_s2e1_s2e2_reaches_3(fs):
    from recommender.feedback import shows as sh
    eps = [(1, 1, 1.0), (2, 1, 2.0), (2, 2, 3.0)]
    w(fs, lambda c: ss.add_episodes(c, U, SHOW, [Episode(*e) for e in eps]))
    start = sh.start_season_of(eps)
    r = w(fs, lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=start, threshold=3))
    assert (r["start_season"], r["episodes"], r["start_episodes"]) == (1, 3, 1)
    assert sh.progress_step(state="watching", episodes=r["episodes"], threshold=r["threshold"], live=True).prompt


# --- T8: quiet_inputs, the reader for console-feedback T35 ------------------------------------------------
def _sig(fs, user, show, kind, season=1, withdrawn=None):
    w(fs, lambda c: ss.record_quiet(c, plex_user_id=user, tmdb_id=show, kind=kind, season=season, at=1.0,
                                    recorded_at=2.0))
    if withdrawn:
        w(fs, lambda c: ss.withdraw_abandoned(c, user, show, withdrawn))


def test_quiet_inputs_one_finish_per_show(fs):
    for season in (1, 2, 3):
        _sig(fs, U, SHOW, ss.FINISHED, season)
    got = ss.quiet_inputs(fs.db.conn)
    assert got == [ss.QuietInput(U, "tv", SHOW, ss.FINISHED, 1.0)]


def test_quiet_inputs_withdrawn_excluded_and_abandoned_zero(fs):
    _sig(fs, U, SHOW, ss.ABANDONED, withdrawn=5.0)
    _sig(fs, U, 501, ss.ABANDONED)
    assert ss.quiet_inputs(fs.db.conn) == [ss.QuietInput(U, "tv", 501, ss.ABANDONED, 0.0)]


def test_quiet_inputs_answer_wins(fs):
    _sig(fs, U, SHOW, ss.FINISHED)
    _sig(fs, W, SHOW, ss.FINISHED)
    fs.db.conn.execute("INSERT INTO feedback (source, ref_id, discord_user_id, plex_user_id, media_type, tmdb_id, season,"
                       " answer, created_at, updated_at) VALUES ('dm', 1, '100000000000000001', ?, 'tv', ?, 0,"
                       " 'loved', 1, 1)", (U, SHOW))
    fs.db.conn.execute("INSERT INTO feedback (source, ref_id, discord_user_id, plex_user_id, media_type, tmdb_id,"
                       " answer, created_at, updated_at) VALUES ('digest', 1, '100000000000000002', ?, 'tv', ?,"
                       " 'seen', 1, 1)", (W, SHOW))                     # a digest answer doesn't replace it
    fs.db.conn.commit()
    assert [q.plex_user_id for q in ss.quiet_inputs(fs.db.conn)] == [W]


def test_quiet_inputs_scope_linked(fs):
    from recommender.feedback import identity
    for user in (11, 12, 13, 14):
        _sig(fs, user, SHOW, ss.FINISHED)
    c = fs.db.conn
    c.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source, flagged) VALUES"
              " (11, 'a', '100000000000000011', 'seerr', NULL), (12, 'b', '100000000000000012', 'seerr', ?),"
              " (13, 'c', '100000000000000013', 'seerr', NULL)", (identity.HELD,))
    c.execute("INSERT INTO discord_optout (discord_user_id, reason, at) VALUES ('100000000000000013', 'stop', 1)")
    c.commit()
    assert [q.plex_user_id for q in ss.quiet_inputs(c)] == [11, 12, 13, 14]
    assert [q.plex_user_id for q in ss.quiet_inputs(c, scope="linked")] == [11]
    with pytest.raises(ValueError):
        ss.quiet_inputs(c, scope="nobody")


def test_quiet_inputs_withdrawn_abandoned_plus_finish_same_show(fs):
    _sig(fs, U, SHOW, ss.ABANDONED, withdrawn=5.0)
    _sig(fs, U, SHOW, ss.FINISHED, season=1)
    assert ss.quiet_inputs(fs.db.conn) == [ss.QuietInput(U, "tv", SHOW, ss.FINISHED, 1.0)]


def test_quiet_inputs_abandoned_dropped_when_a_season_was_finished(fs):
    _sig(fs, U, SHOW, ss.ABANDONED)
    _sig(fs, U, SHOW, ss.FINISHED, season=2)
    _sig(fs, W, SHOW, ss.ABANDONED)                                   # someone else's stays
    assert ss.quiet_inputs(fs.db.conn) == [ss.QuietInput(U, "tv", SHOW, ss.FINISHED, 1.0),
                                           ss.QuietInput(W, "tv", SHOW, ss.ABANDONED, 0.0)]


def test_quiet_signals_never_reach_discord():
    """Spec §5: quiet signals are owner-only. Nothing that renders for Discord (DMs, the digest, the #ask-log,
    the ask bot), the explainer's facts, reason text or the engine's scoring may read the table, its helpers,
    or the console views that carry them. (A static tripwire; the pick-page test also checks that `explain()`
    is identical with and without quiet rows.)"""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "src" / "recommender"
    groups = [list(root.glob("ask/*.py")), list(root.glob("explainer/*.py")), list(root.glob("feedback/digest*.py"))]
    assert all(groups), "a glob matched nothing: the guard would check nothing"
    singles = [root / n for n in ("feedback/dm.py", "reasons.py", "explain.py", "console/bot.py", "lineage.py",
                                  "score.py", "pipeline.py", "profile.py")]
    assert all(f.exists() for f in singles)
    banned = ("quiet_signal", "quiet_rows", "quiet_inputs", "pick_quiet", "quiet_list", "show_weeks",
              "views_picks", "views_feedback", "why_context")
    for f in [*sum(groups, []), *singles]:
        text = f.read_text()
        hits = [b for b in banned if b in text]
        assert not hits, (f.name, hits)
