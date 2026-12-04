import importlib.util
import logging
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from recommender import db as dbmod
from recommender.db import DB
from recommender.feedback import store as st
from recommender.feedback.store import FeedbackStore, OpenTransaction, SplitTransaction, WriteResult


@pytest.fixture
def short_timeout(monkeypatch):
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_S", 0.2)


def _answer(rec_id, who, answer, now, ref_id=1, source="digest", plex=None):
    return lambda c: st.save_answer(c, source=source, ref_id=ref_id, rec_id=rec_id, discord_user_id=who,
                                    plex_user_id=plex, answer=answer, now=now)


def _answers(d):
    return [tuple(r) for r in d.conn.execute(
        "SELECT source, ref_id, rec_id, discord_user_id, answer, created_at, updated_at FROM feedback ORDER BY id")]


def _lock(path):
    """Another connection holding the write lock, like the old engine mid-lifecycle."""
    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    return other


WATCH = dict(plex_user_id=7, media_type="tv", tmdb_id=100, tautulli_row_id=1, rec_id=None, kids=False)


# --- constraints and write functions ----------------------------------------------------------------
def test_watch_event_once_per_season(tmp_path):
    d = DB(tmp_path / "e.db")
    s = FeedbackStore(d)

    def watch(season, finished_at):
        return s.write_now(lambda c: st.record_watch(c, **{**WATCH, "season": season, "finished_at": finished_at}))

    assert watch(1, 1000.0) is True
    assert watch(1, 2000.0) is False        # rewatch of the same season: no second event, ever
    assert watch(2, 3000.0) is True         # the next season is a new one
    rows = d.conn.execute("SELECT season, finished_at FROM watch_event ORDER BY season").fetchall()
    assert [tuple(r) for r in rows] == [(1, 1000.0), (2, 3000.0)]


def test_record_watch_missing_values_raise_not_skip(tmp_path):
    """An unresolvable title (tmdb_id None) must fail loudly, not look like 'already prompted'."""
    s = FeedbackStore(DB(tmp_path / "e.db"))
    for bad in ({"tmdb_id": None}, {"finished_at": None}, {"plex_user_id": None}, {"season": None}):
        kw = {**WATCH, "season": 1, "finished_at": 1.0, **bad}
        with pytest.raises(sqlite3.IntegrityError):
            s.write_now(lambda c, kw=kw: st.record_watch(c, **kw))
    assert s.db.conn.execute("SELECT COUNT(*) FROM watch_event").fetchone()[0] == 0


def test_one_digest_per_run(tmp_path):
    d = DB(tmp_path / "e.db")
    s = FeedbackStore(d)
    first = s.write_now(lambda c: st.create_digest(c, run_id=5, channel_id="c", nonce="n1"))
    again = s.write_now(lambda c: st.create_digest(c, run_id=5, channel_id="c", nonce="n2"))
    assert first[1] is True and again == (first[0], False)
    assert tuple(d.conn.execute("SELECT COUNT(*), nonce, state FROM digest").fetchone()) == (1, "n1", "posting")
    with pytest.raises(sqlite3.IntegrityError):
        s.write_now(lambda c: st.create_digest(c, run_id=None, channel_id="c", nonce="n3"))


def test_one_answer_per_person_per_pick(tmp_path):
    d = DB(tmp_path / "e.db")
    s = FeedbackStore(d)
    s.save_or_queue("digest answer", _answer(10, "u1", "want", 100.0))
    s.save_or_queue("digest answer", _answer(10, "u1", "seen", 200.0))         # changes their mind: replaces
    s.save_or_queue("digest answer", _answer(11, "u1", "not_for_me", 150.0))   # another pick
    s.save_or_queue("digest answer", _answer(10, "u2", "want", 160.0))         # another person
    assert _answers(d) == [
        ("digest", 1, 10, "u1", "seen", 100.0, 200.0),
        ("digest", 1, 11, "u1", "not_for_me", 150.0, 150.0),
        ("digest", 1, 10, "u2", "want", 160.0, 160.0),
    ]


def test_dm_answer_about_non_pick_is_still_one_per_person():
    """rec_id is NULL for a DM about a title that wasn't a pick; a plain UNIQUE would allow duplicates."""
    d = DB(":memory:")
    s = FeedbackStore(d)
    s.save_or_queue("dm answer", _answer(None, "u1", "liked", 100.0, source="dm", ref_id=3))
    s.save_or_queue("dm answer", _answer(None, "u1", "loved", 200.0, source="dm", ref_id=3))
    s.save_or_queue("dm answer", _answer(None, "u1", "meh", 300.0, source="dm", ref_id=4))    # another prompt
    assert [(r[1], r[4]) for r in _answers(d)] == [(3, "loved"), (4, "meh")]


def test_save_answer_updates_plex_user_id_when_linked_later_and_keeps_created_at(tmp_path):
    d = DB(tmp_path / "e.db")
    s = FeedbackStore(d)
    s.save_or_queue("a", _answer(10, "u1", "want", 100.0, plex=None))
    s.save_or_queue("a", _answer(10, "u1", "seen", 500.0, plex=42))
    rows = d.conn.execute("SELECT plex_user_id, answer, created_at, updated_at FROM feedback").fetchall()
    assert [tuple(r) for r in rows] == [(42, "seen", 100.0, 500.0)]
    s.save_or_queue("a", _answer(11, "u1", "want", 600.0, plex=42))
    assert d.conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] == 2
    s.save_or_queue("a", _answer(12, "u9", "want", 1.0))                       # unlinked: anonymous
    assert d.conn.execute("SELECT plex_user_id FROM feedback WHERE discord_user_id='u9'").fetchone()[0] is None


def test_identity_null_plex_id_refused_not_invented(tmp_path):
    """A Seerr user with plexId null must not get a made-up account id linked to their Discord ID."""
    d = DB(tmp_path / "e.db")
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name) VALUES (5, 'alex')")
    with pytest.raises(sqlite3.IntegrityError):
        d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id) VALUES (NULL, 'x', 'd9')")
    d.conn.rollback()
    assert d.conn.execute("SELECT COUNT(*) FROM identity").fetchone()[0] == 0  # rolled back with it


def test_identity_upsert_race_for_one_discord_id_conflicts(tmp_path):
    """T4's conflict path: two Plex accounts claiming one Discord user hit the UNIQUE (M4.4)."""
    s = FeedbackStore(DB(tmp_path / "e.db"))
    upsert = ("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (?, ?, ?, 'seerr')"
              " ON CONFLICT (plex_user_id) DO UPDATE SET discord_user_id = excluded.discord_user_id")
    s.write_now(lambda c: c.execute(upsert, (1, "alex", "d1")))
    s.write_now(lambda c: c.execute(upsert, (2, "sam", None)))
    with pytest.raises(sqlite3.IntegrityError):
        s.write_now(lambda c: c.execute(upsert, (2, "sam", "d1")))
    assert s.db.conn.execute("SELECT discord_user_id FROM identity WHERE plex_user_id = 2").fetchone()[0] is None


def test_dm_events_are_history_not_state(tmp_path):
    d = DB(tmp_path / "e.db")
    s = FeedbackStore(d)
    for kind, at in (("stop", 1.0), ("resume", 2.0), ("stop", 3.0)):
        s.write_now(lambda c, kind=kind, at=at: st.record_dm_event(    # with its opt-out change, in T8
            c, discord_user_id="d1", plex_user_id=7, prompt_id=None, kind=kind, at=at))
    assert [tuple(r) for r in d.conn.execute("SELECT kind, at FROM dm_event ORDER BY id")] == \
        [("stop", 1.0), ("resume", 2.0), ("stop", 3.0)]


def test_kv_set_now_read_directly(tmp_path):
    d = DB(tmp_path / "e.db")
    s = FeedbackStore(d)
    s.write_now(lambda c: st.kv_set(c, "tautulli_cursor", "10"))
    s.write_now(lambda c: st.kv_set(c, "tautulli_cursor", "12"))
    assert st.kv_get(d.conn, "tautulli_cursor") == "12"
    assert st.kv_get(d.conn, "missing") is None


def test_reads_never_wait_for_the_write_lock(tmp_path):
    p = tmp_path / "e.db"
    d = DB(p)
    FeedbackStore(d).write_now(lambda c: st.kv_set(c, "k", "v"))
    other = _lock(p)
    try:
        t0 = time.time()
        assert st.kv_get(d.conn, "k") == "v"
        assert time.time() - t0 < 0.5
    finally:
        other.execute("COMMIT")


# --- write_now never queues -------------------------------------------------------------------------
def test_write_now_raises_on_busy_and_never_queues(tmp_path, short_timeout):
    p = tmp_path / "e.db"
    s = FeedbackStore(DB(p))
    other = _lock(p)
    try:
        with pytest.raises(sqlite3.OperationalError) as e:
            s.write_now(lambda c: st.create_digest(c, run_id=1, channel_id="c", nonce="n"))
        assert st.is_busy(e.value)
        assert s.pending() == 0
    finally:
        other.execute("COMMIT")
    assert s.db.conn.execute("SELECT COUNT(*) FROM digest").fetchone()[0] == 0


def test_write_now_returns_value_and_rolls_back_on_error(tmp_path):
    d = DB(tmp_path / "e.db")
    s = FeedbackStore(d)

    def bad(c):
        st.kv_set(c, "half", "written")
        c.execute("INSERT INTO identity (plex_user_id, discord_user_id) VALUES (1, 'd1')")
        c.execute("INSERT INTO identity (plex_user_id, discord_user_id) VALUES (2, 'd1')")  # M4.4

    with pytest.raises(sqlite3.IntegrityError):
        s.write_now(bad)
    assert d.conn.execute("SELECT COUNT(*) FROM kv").fetchone()[0] == 0
    assert not d.conn.in_transaction
    assert s.write_now(lambda c: c.execute("SELECT 41 + 1").fetchone()[0]) == 42


def test_crash_mid_write_leaves_no_partial_rows(tmp_path):
    d = DB(tmp_path / "e.db")
    s = FeedbackStore(d)

    def half(c):
        c.execute("INSERT INTO kv VALUES ('a', '1')")
        st.save_answer(c, source="digest", ref_id=1, rec_id=10, discord_user_id="u1", plex_user_id=None,
                       answer="want", now=1.0)
        raise KeyboardInterrupt            # not an Exception: still rolled back

    with pytest.raises(KeyboardInterrupt):
        s.write_now(half)
    assert not d.conn.in_transaction
    assert d.conn.execute("SELECT COUNT(*) FROM kv").fetchone()[0] == 0
    assert sqlite3.connect(tmp_path / "e.db").execute("SELECT COUNT(*) FROM feedback").fetchone()[0] == 0
    s.write_now(lambda c: st.kv_set(c, "ok", "1"))                          # connection still usable


def test_write_fn_that_commits_itself_is_refused(tmp_path):
    d = DB(tmp_path / "e.db")
    s = FeedbackStore(d)
    with pytest.raises(SplitTransaction):
        s.write_now(lambda c: (st.kv_set(c, "a", "1"), c.commit(), st.kv_set(c, "b", "2")))
    assert not d.conn.in_transaction


# --- save_or_queue under a busy database ------------------------------------------------------------
def _hold_lock_in_process(path, seconds, ready):
    """Another OS process (like the old engine mid-lifecycle) holding the write lock."""
    code = textwrap.dedent(f"""
        import sqlite3, time, pathlib
        c = sqlite3.connect({str(path)!r}, isolation_level=None)
        c.execute("BEGIN IMMEDIATE")
        c.execute("INSERT INTO kv VALUES ('engine', 'busy')")
        pathlib.Path({str(ready)!r}).write_text("x")
        time.sleep({seconds})
        c.execute("COMMIT")
    """)
    return subprocess.Popen([sys.executable, "-I", "-c", code])


def _wait_for(path, timeout=10.0):
    end = time.time() + timeout
    while not path.exists():
        if time.time() > end:
            raise AssertionError("lock holder didn't start")
        time.sleep(0.01)


def test_write_retried_while_other_process_holds_lock(tmp_path, short_timeout, caplog):
    p = tmp_path / "e.db"
    d = DB(p)
    s = FeedbackStore(d)
    ready = tmp_path / "ready"
    holder = _hold_lock_in_process(p, 1.5, ready)
    try:
        _wait_for(ready)
        t0 = time.time()
        r = s.save_or_queue("digest answer d1", _answer(10, "u1", "want", 100.0))
        waited = time.time() - t0
        assert r == WriteResult(written=False, queued=True) and r.saved
        assert waited >= 0.15                    # it waited for the busy timeout before queueing
        assert s.pending() == 1 and s.flush() == 0 and s.pending() == 1   # still locked: kept
        assert "database busy, queued" in caplog.text
    finally:
        holder.wait(timeout=30)
    assert s.flush() == 1 and s.pending() == 0
    assert _answers(d) == [("digest", 1, 10, "u1", "want", 100.0, 100.0)]  # original time kept
    assert d.conn.execute("SELECT value FROM kv WHERE key='engine'").fetchone()[0] == "busy"


def test_waits_out_a_short_lock_without_queueing(tmp_path):
    """The normal case on Monday: the lock is released within the 30 s busy timeout."""
    p = tmp_path / "e.db"
    s = FeedbackStore(DB(p))
    ready = tmp_path / "ready"
    holder = _hold_lock_in_process(p, 0.5, ready)
    try:
        _wait_for(ready)
        r = s.save_or_queue("digest answer", _answer(10, "u1", "want", 100.0))
    finally:
        holder.wait(timeout=30)
    assert r.written and s.pending() == 0


def test_while_queued_new_writes_go_behind_without_waiting(tmp_path, short_timeout):
    p = tmp_path / "e.db"
    d = DB(p)
    s = FeedbackStore(d)
    other = _lock(p)
    assert s.save_or_queue("1", _answer(10, "u1", "want", 100.0)).queued
    other.execute("COMMIT")                 # DB free again, but the queue isn't empty...
    t0 = time.time()
    assert s.save_or_queue("2", _answer(10, "u1", "seen", 200.0)).queued   # ...so it goes behind, at once
    assert time.time() - t0 < 0.1
    assert _answers(d) == []
    assert s.flush() == 2
    assert _answers(d) == [("digest", 1, 10, "u1", "seen", 100.0, 200.0)]  # the latest answer wins


def test_queue_order_across_threads_is_fifo_by_arrival(tmp_path, short_timeout):
    p = tmp_path / "e.db"
    d = DB(p)
    s = FeedbackStore(d)
    other = _lock(p)
    order = []

    def worker(i):
        s.save_or_queue(f"w{i}", lambda c, i=i: (order.append(i), st.kv_set(c, f"k{i}", str(i))))

    for i in range(5):                 # sequenced starts: arrival order is well defined
        t = threading.Thread(target=worker, args=(i,))
        t.start()
        t.join()
    assert s.pending() == 5
    other.execute("COMMIT")
    assert s.flush() == 5
    assert order[-5:] == [0, 1, 2, 3, 4]
    assert d.conn.execute("SELECT COUNT(*) FROM kv").fetchone()[0] == 5


def test_lock_taken_inside_fn_rolls_back_and_retries_whole_write(tmp_path):
    d = DB(tmp_path / "e.db")
    s = FeedbackStore(d)
    calls = {"n": 0}

    def fn(c):
        calls["n"] += 1
        c.execute("INSERT INTO kv VALUES ('first', '1')")
        if calls["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        c.execute("INSERT INTO kv VALUES ('second', '1')")

    assert s.save_or_queue("mid", fn).queued
    assert d.conn.execute("SELECT COUNT(*) FROM kv").fetchone()[0] == 0     # first attempt rolled back
    assert s.flush() == 1
    assert {r[0] for r in d.conn.execute("SELECT key FROM kv")} == {"first", "second"}


def test_full_queue_refuses_loudly_and_health_reports_loss(tmp_path, short_timeout, caplog):
    p = tmp_path / "e.db"
    now = [1000.0]
    s = FeedbackStore(DB(p), max_queue=1, clock=lambda: now[0])
    other = _lock(p)
    try:
        assert s.save_or_queue("1", _answer(10, "u1", "want", 1.0)).queued
        r = s.save_or_queue("2", _answer(10, "u2", "want", 1.0))
        assert not r.saved and s.refused == 1
        assert "refused: retry queue full" in caplog.text
        assert any("lost" in p for p in s.problems())
        now[0] += st.LOSS_ALERT_S + 1
        assert not any("lost" in p for p in s.problems())   # one alert, then it clears
    finally:
        other.execute("COMMIT")


def test_stuck_queue_reported(tmp_path, short_timeout):
    p = tmp_path / "e.db"
    now = [1000.0]
    s = FeedbackStore(DB(p), clock=lambda: now[0])
    other = _lock(p)
    try:
        s.save_or_queue("1", _answer(10, "u1", "want", 1.0))
        assert s.problems() == []
        now[0] += st.STUCK_AFTER_S + 1
        assert s.problems() and "stuck" in s.problems()[0]
    finally:
        other.execute("COMMIT")
    s.flush()
    assert s.problems() == []


def test_non_lock_errors_raise_and_are_not_queued(tmp_path):
    s = FeedbackStore(DB(tmp_path / "e.db"))
    with pytest.raises(sqlite3.OperationalError):
        s.save_or_queue("bad", lambda c: c.execute("INSERT INTO nope VALUES (1)"))
    assert s.pending() == 0


def test_queued_write_failing_later_is_logged_and_counted(tmp_path, short_timeout, caplog):
    p = tmp_path / "e.db"
    d = DB(p)
    s = FeedbackStore(d)
    other = _lock(p)

    def bad(c):
        c.execute("INSERT INTO kv VALUES ('partial', '1')")
        raise ValueError("boom")

    assert s.save_or_queue("doomed", bad).queued
    assert s.save_or_queue("fine", lambda c: st.kv_set(c, "good", "1")).queued
    other.execute("COMMIT")
    caplog.set_level(logging.ERROR)
    assert s.flush() == 1 and s.failed == 1 and s.pending() == 0
    assert "feedback write doomed failed on retry" in caplog.text
    assert {r[0] for r in d.conn.execute("SELECT key FROM kv")} == {"good"}


def test_open_transaction_on_caller_thread_never_touches_the_queue(tmp_path, short_timeout):
    """A stray uncommitted write on the caller's thread is a bug; it must not discard queued answers."""
    p = tmp_path / "e.db"
    d = DB(p)
    s = FeedbackStore(d)
    other = _lock(p)
    for i in range(3):
        assert s.save_or_queue(f"answer {i}", _answer(10 + i, "u1", "want", 1.0)).queued
    other.execute("COMMIT")
    d.conn.execute("INSERT INTO kv VALUES ('stray', '1')")      # implicit transaction left open
    with pytest.raises(OpenTransaction):
        s.save_or_queue("poller", lambda c: st.kv_set(c, "x", "1"))
    with pytest.raises(OpenTransaction):
        s.flush()
    with pytest.raises(OpenTransaction):
        s.write_now(lambda c: st.kv_set(c, "x", "1"))
    assert s.pending() == 3 and s.failed == 0
    d.conn.rollback()
    assert s.flush() == 3


def test_shutdown_logs_pending_first_and_is_bounded(tmp_path, monkeypatch, caplog):
    p = tmp_path / "e.db"
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_S", 30)       # the real timeout: shutdown must not wait for it
    s = FeedbackStore(DB(p))
    other = _lock(p)
    try:
        monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_S", 0.2)
        s.db.conn.execute("PRAGMA busy_timeout = 200")
        s.save_or_queue("digest answer d1", _answer(10, "u1", "want", 1.0))
        s.db.conn.execute("PRAGMA busy_timeout = 30000")
        t0 = time.time()
        s.shutdown(timeout_s=0.5)
        assert time.time() - t0 < 3
    finally:
        other.execute("COMMIT")
    pending = caplog.text.index("stopping with 1 feedback writes pending (digest answer d1)")
    lost = caplog.text.index("stopping with 1 feedback writes not saved: digest answer d1")
    assert pending < lost


def test_shutdown_saves_when_db_is_free(tmp_path, short_timeout, caplog):
    p = tmp_path / "e.db"
    d = DB(p)
    s = FeedbackStore(d)
    other = _lock(p)
    s.save_or_queue("digest answer d1", _answer(10, "u1", "want", 1.0))
    other.execute("COMMIT")
    caplog.set_level(logging.INFO)
    s.shutdown()
    assert s.pending() == 0 and len(_answers(d)) == 1
    assert "all pending feedback writes saved" in caplog.text


def test_shutdown_gives_up_if_a_retry_holds_the_lock(tmp_path, caplog):
    s = FeedbackStore(DB(tmp_path / "e.db"))
    s._queue.append(st._Pending("digest answer d1", lambda c: None, 0.0))
    s._lock.acquire()                       # an in-flight feedback_retry pass
    try:
        t0 = time.time()
        s.shutdown(timeout_s=0.2)
        assert time.time() - t0 < 1
    finally:
        s._lock.release()
    assert "not saved (retry in progress): 1" in caplog.text


def test_concurrent_writers_from_threads(tmp_path):
    d = DB(tmp_path / "e.db")
    s = FeedbackStore(d)
    errors = []

    def answer(i):
        try:
            assert s.save_or_queue(f"a{i}", _answer(i, f"u{i}", "want", float(i))).written
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=answer, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and len(_answers(d)) == 20


def test_is_busy_classification():
    assert st.is_busy(sqlite3.OperationalError("database is locked"))
    assert not st.is_busy(sqlite3.OperationalError("no such table: nope"))
    assert not st.is_busy(sqlite3.IntegrityError("UNIQUE constraint failed"))


# --- console wiring ---------------------------------------------------------------------------------
def _console(tmp_path):
    from recommender.config import Config, ConsoleSecrets
    from recommender.console.main import build
    cfg = Config.model_validate({"data_dir": str(tmp_path),
                                 "urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    secrets = ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="t", plex_token="t", seerr_api_key="t")
    return build(cfg, secrets)


def test_console_registers_retry_loop_and_reports_queue(tmp_path):
    from fastapi.testclient import TestClient
    app, sup, _health = _console(tmp_path)
    assert "feedback_retry" in sup.states()
    body = TestClient(app, base_url="http://localhost").get("/healthz").json()
    assert body["feedback_queue"] == {"pending": 0, "refused": 0, "failed": 0}
    assert body["schema"] == len(dbmod.SCHEMA)


def test_healthz_503_when_feedback_lost(tmp_path):
    from fastapi.testclient import TestClient
    app, _sup, health = _console(tmp_path)
    health.store.refused, health.store.last_loss_at = 1, time.time()
    r = TestClient(app, base_url="http://localhost").get("/healthz")
    assert r.status_code == 503 and "feedback writes lost" in r.json()["problems"][0]


# --- the old engine alongside -----------------------------------------------------------------------
def _load_engine_v2_db():
    spec = importlib.util.spec_from_file_location("engine_v2_db_t3", Path(__file__).parent / "fixtures" / "engine_v2_db.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_old_engine_opens_and_writes_while_console_holds_a_write(tmp_path):
    """Plan 2.10: the old engine (5 s timeout) opens a v3 DB while a console write is in flight."""
    p = tmp_path / "e.db"
    d = DB(p)
    gate, started = threading.Event(), threading.Event()

    def slow(c):
        c.execute("INSERT INTO kv VALUES ('console', 'x')")
        started.set()
        gate.wait(10)

    s = FeedbackStore(d)
    t = threading.Thread(target=lambda: s.write_now(slow))
    t.start()
    assert started.wait(10)
    old = _load_engine_v2_db()
    results = {}

    def engine():
        e = old.DB(p)                          # open (migrate is a no-op) while the lock is held
        run = e.start_run("run")               # a write: must wait, not fail
        e.finish_run(run, "ok", {})
        results["run"] = run

    et = threading.Thread(target=engine)
    et.start()
    time.sleep(0.3)
    assert et.is_alive() and "run" not in results   # waiting on the console's lock
    gate.set()
    t.join(10)
    et.join(10)
    assert results["run"] == 1
    assert DB(p).conn.execute("SELECT value FROM kv WHERE key='console'").fetchone()[0] == "x"


# --- T3 re-review fixes -----------------------------------------------------------------------------
def test_oldest_pending_age_survives_queue_emptied_concurrently(tmp_path):
    s = FeedbackStore(DB(tmp_path / "e.db"))

    class Vanishing:                     # truthy when checked, empty when indexed: the race
        def __bool__(self):
            return True

        def __getitem__(self, i):
            raise IndexError

    s._queue = Vanishing()
    assert s.oldest_pending_age() is None


def test_busy_override_restores_the_connections_own_timeout(tmp_path):
    d = DB(tmp_path / "e.db")
    s = FeedbackStore(d)
    d.conn.execute("PRAGMA busy_timeout = 1234")
    s._queue.append(st._Pending("x", lambda c: st.kv_set(c, "k", "v"), 0.0))
    assert s.flush(busy_ms=50) == 1
    assert d.conn.execute("PRAGMA busy_timeout").fetchone()[0] == 1234


def test_retry_loop_uses_short_busy_wait(tmp_path, monkeypatch):
    app, sup, health = _console(tmp_path)
    seen = []
    monkeypatch.setattr(health.store, "flush", lambda busy_ms=None: seen.append(busy_ms))
    import asyncio
    assert asyncio.run(sup.run_pass("feedback_retry")) is True
    assert seen == [1000]


def test_save_answer_identical_reclick_keeps_time_change_moves_it(tmp_path):
    """T23: the same answer again is no change (updated_at stays, plex_user_id still updates); a different answer
    moves updated_at and keeps created_at."""
    d = DB(tmp_path / "e.db")
    kw = dict(source="dm", ref_id=1, rec_id=None, discord_user_id="100000000000000001", media_type="movie",
              tmdb_id=603, season=0)
    st.save_answer(d.conn, plex_user_id=None, answer="loved", now=100.0, **kw)
    st.save_answer(d.conn, plex_user_id=501, answer="loved", now=200.0, **kw)
    assert tuple(d.conn.execute("SELECT answer, plex_user_id, created_at, updated_at FROM feedback").fetchone()) == (
        "loved", 501, 100.0, 100.0)
    st.save_answer(d.conn, plex_user_id=501, answer="ok", now=300.0, **kw)
    assert tuple(d.conn.execute("SELECT answer, created_at, updated_at FROM feedback").fetchone()) == ("ok", 100.0, 300.0)
    assert d.conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] == 1
