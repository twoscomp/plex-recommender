import sqlite3
import threading
import time

import pytest

from recommender import db as dbmod
from recommender.db import DB, SCHEMA

BASE = SCHEMA[:2]   # the T1 migration tests run a synthetic v3 on top of v1-v2

V3_TEST = """
    CREATE TABLE t3 (a INTEGER, note TEXT);   -- a comment; with a semicolon
    INSERT INTO t3 VALUES (1, 'x;y');
"""


def _make_v2_with_data(path):
    real = dbmod.SCHEMA
    dbmod.SCHEMA = BASE
    try:
        d = DB(path)
    finally:
        dbmod.SCHEMA = real
    d.conn.execute("INSERT INTO http_cache VALUES ('k', '1', 0)")
    d.conn.commit()
    d.conn.close()


def test_busy_timeout_set(tmp_path):
    d = DB(tmp_path / "e.db")
    assert d.conn.execute("PRAGMA busy_timeout").fetchone()[0] == dbmod.BUSY_TIMEOUT_S * 1000 == 30000
    assert d.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_connection_per_thread(tmp_path):
    d = DB(tmp_path / "e.db")
    main = d.conn
    seen = []
    t = threading.Thread(target=lambda: seen.append(d.conn))
    t.start(); t.join()
    assert seen[0] is not main
    assert d.conn is main  # stable within a thread


def test_memory_db_shared_across_threads():
    d = DB(":memory:")
    d.conn.execute("INSERT INTO http_cache VALUES ('k', '1', 0)")
    d.conn.commit()
    out = []
    t = threading.Thread(target=lambda: out.append(d.conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0]))
    t.start(); t.join()
    assert out == [1]


def test_fresh_db_gets_all_versions_and_no_copy(tmp_path):
    p = tmp_path / "e.db"
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)
    assert not list(tmp_path.glob("e.db.pre-v*"))


def test_premigration_copy(tmp_path, monkeypatch):
    p = tmp_path / "e.db"
    _make_v2_with_data(p)
    monkeypatch.setattr(dbmod, "SCHEMA", BASE + [V3_TEST])
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == 3
    assert d.conn.execute("SELECT note FROM t3").fetchone()[0] == "x;y"
    copy = tmp_path / "e.db.pre-v3"
    assert copy.exists()
    c = sqlite3.connect(copy)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 2
    assert c.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='t3'").fetchone()[0] == 0
    assert not list(tmp_path.glob("*.tmp"))


def test_premigration_copy_never_overwritten(tmp_path, monkeypatch):
    p = tmp_path / "e.db"
    _make_v2_with_data(p)
    (tmp_path / "e.db.pre-v3").write_bytes(b"older copy")
    monkeypatch.setattr(dbmod, "SCHEMA", BASE + [V3_TEST])
    DB(p)
    assert (tmp_path / "e.db.pre-v3").read_bytes() == b"older copy"


def test_failed_migration_rolls_back(tmp_path, monkeypatch):
    p = tmp_path / "e.db"
    _make_v2_with_data(p)
    monkeypatch.setattr(dbmod, "SCHEMA", BASE + ["CREATE TABLE ok3 (a); CREATE TABLE broken ("])
    with pytest.raises(Exception):
        DB(p)
    c = sqlite3.connect(p)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 2
    assert c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='ok3'").fetchone()[0] == 0


def test_concurrent_migrate_once(tmp_path, monkeypatch):
    p = tmp_path / "e.db"
    _make_v2_with_data(p)
    monkeypatch.setattr(dbmod, "SCHEMA", BASE + [V3_TEST])
    n = 6
    barrier = threading.Barrier(n)
    errors, dbs = [], []

    def open_db():
        try:
            barrier.wait()
            dbs.append(DB(p))
        except Exception as e:  # noqa: BLE001 - surfaced by the assert below
            errors.append(e)

    threads = [threading.Thread(target=open_db) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    c = sqlite3.connect(p)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 3
    assert c.execute("SELECT COUNT(*) FROM t3").fetchone()[0] == 1  # the INSERT ran exactly once
    assert (tmp_path / "e.db.pre-v3").exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_other_writer_waits_for_lock_instead_of_failing(tmp_path):
    p = tmp_path / "e.db"
    a = DB(p)
    a.conn.execute("BEGIN IMMEDIATE")
    a.conn.execute("INSERT INTO http_cache VALUES ('a', '1', 0)")
    done = []

    def write():
        b = DB(p)
        b.conn.execute("INSERT INTO http_cache VALUES ('b', '1', 0)")
        b.conn.commit()
        done.append(True)

    t = threading.Thread(target=write)
    t.start()
    t.join(0.3)
    assert done == []          # still waiting, not failed
    a.conn.commit()
    t.join(5)
    assert done == [True]


# --- added by tester (T1) -----------------------------------------------------------------------
def test_statement_splitter_matches_executescript_on_real_schema():
    """Splitting SCHEMA into statements must build exactly the schema executescript builds."""
    ref = sqlite3.connect(":memory:")
    for script in SCHEMA:
        ref.executescript(script)
    split = sqlite3.connect(":memory:")
    n = 0
    for script in SCHEMA:
        for stmt in dbmod._statements(script):
            split.execute(stmt)
            n += 1
    q = "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
    assert ref.execute(q).fetchall() == split.execute(q).fetchall()
    assert n > len(SCHEMA)


def test_splitter_keeps_semicolons_in_strings_and_comments_and_rejects_partial():
    stmts = dbmod._statements(V3_TEST)
    assert len(stmts) == 2 and "'x;y'" in stmts[1]
    with pytest.raises(ValueError):
        dbmod._statements("CREATE TABLE a (x); INSERT INTO a VALUES ('unterminated")


def test_memory_db_migrates_without_copy_and_is_current(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    d = DB(":memory:")
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)
    assert list(tmp_path.iterdir()) == []  # no file, no pre-v copy


def test_old_engine_5s_connection_coexists_with_newer_schema(tmp_path, monkeypatch):
    """Today's engine (plain connect, 5 s timeout, schema v2) must read and write a migrated DB."""
    p = tmp_path / "e.db"
    _make_v2_with_data(p)
    monkeypatch.setattr(dbmod, "SCHEMA", BASE + [V3_TEST])
    DB(p)
    old = sqlite3.connect(p)  # default timeout 5 s, like the pre-T1 DB class
    old.row_factory = sqlite3.Row
    old.execute("PRAGMA journal_mode=WAL")
    assert old.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0] == 1
    old.execute("INSERT INTO http_cache VALUES ('k2', '2', 0)")
    old.execute("INSERT INTO run (started_at, kind, status) VALUES (0, 'live', 'running')")
    old.commit()
    assert old.execute("PRAGMA user_version").fetchone()[0] == 3


def test_new_db_reopened_at_current_version_makes_no_copy(tmp_path):
    p = tmp_path / "e.db"
    DB(p)
    DB(p)
    assert not list(tmp_path.glob("e.db.pre-v*"))


def test_concurrent_migrate_once_across_processes(tmp_path):
    """Separate OS processes race to migrate the same v2 file; INSERT in v3 must run once."""
    import os
    import subprocess
    import sys
    import textwrap
    import time
    from pathlib import Path

    p = tmp_path / "e.db"
    _make_v2_with_data(p)
    src = str(Path(dbmod.__file__).resolve().parent.parent)
    go = tmp_path / "go"
    code = textwrap.dedent(f"""
        import os, sys, time
        sys.path.insert(0, {src!r})
        from recommender import db as m
        m.SCHEMA = m.SCHEMA[:2] + [{V3_TEST!r}]
        while not os.path.exists({str(go)!r}):
            time.sleep(0.005)
        m.DB({str(p)!r})
    """)
    procs = [subprocess.Popen([sys.executable, "-I", "-c", code], stderr=subprocess.PIPE) for _ in range(4)]
    time.sleep(1.0)  # let every child finish importing and start polling
    go.write_text("x")
    errs = []
    for pr in procs:
        _, err = pr.communicate(timeout=60)
        if pr.returncode != 0:
            errs.append(err.decode()[-400:])
    assert errs == []
    c = sqlite3.connect(p)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 3
    assert c.execute("SELECT COUNT(*) FROM t3").fetchone()[0] == 1
    assert (tmp_path / "e.db.pre-v3").exists()
    assert not list(tmp_path.glob("*.tmp"))
    cp = sqlite3.connect(tmp_path / "e.db.pre-v3")
    assert cp.execute("PRAGMA user_version").fetchone()[0] == 2


def test_splitter_allows_trailing_comment():
    assert dbmod._statements("CREATE TABLE a (x);\n  -- a note at the end\n  /* and another */\n") == ["CREATE TABLE a (x);"]
    with pytest.raises(ValueError):
        dbmod._statements("CREATE TABLE a (x);\nCREATE TABLE b (y)  -- no terminator")


def test_vacuum_failure_aborts_migration_cleanly(tmp_path, monkeypatch):
    p = tmp_path / "e.db"
    _make_v2_with_data(p)
    monkeypatch.setattr(dbmod, "SCHEMA", BASE + [V3_TEST])

    class BadUUID:  # tmp path inside a directory that doesn't exist, so VACUUM INTO fails
        hex = "missing-dir/x"

    monkeypatch.setattr(dbmod.uuid, "uuid4", lambda: BadUUID())
    with pytest.raises(sqlite3.OperationalError):
        DB(p)
    c = sqlite3.connect(p)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 2
    assert not list(tmp_path.glob("e.db.pre-v*"))


def test_link_failure_removes_tmp_and_aborts(tmp_path, monkeypatch):
    p = tmp_path / "e.db"
    _make_v2_with_data(p)
    monkeypatch.setattr(dbmod, "SCHEMA", BASE + [V3_TEST])

    def no_link(src, dst):
        raise PermissionError("hard links not supported")

    monkeypatch.setattr(dbmod.os, "link", no_link)
    with pytest.raises(PermissionError):
        DB(p)
    assert not list(tmp_path.glob("*.tmp"))
    assert not (tmp_path / "e.db.pre-v3").exists()
    assert sqlite3.connect(p).execute("PRAGMA user_version").fetchone()[0] == 2


# --- T3: migration v3 (feedback) ------------------------------------------------------------------
V3_TABLES = {"identity", "discord_optout", "dm_event", "watch_event", "prompt", "feedback", "digest", "digest_pick", "kv"}


def _tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_v2_to_v3_on_fixture_db(tmp_path):
    p = tmp_path / "e.db"
    _make_v2_with_data(p)
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)
    assert V3_TABLES <= _tables(d.conn)
    assert d.conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0] == 1   # v2 data kept
    assert sqlite3.connect(tmp_path / "e.db.pre-v3").execute("PRAGMA user_version").fetchone()[0] == 2


def test_v3_constraints_unique_discord_id(tmp_path):
    d = DB(tmp_path / "e.db")
    c = d.conn
    c.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id) VALUES (1, 'alex', 'd1')")
    c.execute("INSERT INTO identity (plex_user_id, plex_name) VALUES (2, 'sam')")      # unlinked: NULL is fine
    c.execute("INSERT INTO identity (plex_user_id, plex_name) VALUES (3, 'kai')")      # ...more than once
    with pytest.raises(sqlite3.IntegrityError):    # one Plex account per Discord user (M4.4)
        c.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id) VALUES (4, 'jo', 'd1')")
    with pytest.raises(sqlite3.IntegrityError):    # one Discord user per Plex account
        c.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id) VALUES (1, 'alex', 'd2')")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO digest (run_id, state) VALUES (NULL, 'pending')")
    c.execute("INSERT INTO digest (run_id, state) VALUES (9, 'pending')")
    with pytest.raises(sqlite3.IntegrityError):    # one digest per run (M6.3)
        c.execute("INSERT INTO digest (run_id, state) VALUES (9, 'pending')")
    with pytest.raises(sqlite3.IntegrityError):    # one prompt per person per movie/season (M5.1)
        for _ in range(2):
            c.execute("INSERT INTO prompt (plex_user_id, discord_user_id, media_type, tmdb_id, season, status)"
                      " VALUES (1, 'd1', 'movie', 5, 0, 'queued')")
    c.rollback()


def _load_engine_v2_db():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("engine_v2_db", Path(__file__).parent / "fixtures" / "engine_v2_db.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_old_engine_schema_v2_code_runs_on_v3(tmp_path):
    """The engine image in prod (db.py at accc5a7) must run unchanged on a v3 DB until T17."""
    old = _load_engine_v2_db()
    assert len(old.SCHEMA) == 2
    p = tmp_path / "e.db"
    DB(p).conn.execute("INSERT INTO kv VALUES ('console', 'was here')").connection.commit()
    e = old.DB(p)                                       # its _migrate slices SCHEMA[3:]: nothing to do
    assert e.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)   # and it doesn't downgrade
    run = e.start_run("run")
    e.put_id("plex:1", 603, "movie", "tmdb")
    assert e.get_id("plex:1")["tmdb_id"] == 603
    e.cache_put("tmdb:/movie/603", {"title": "The Matrix"})
    assert e.cache_get("tmdb:/movie/603", None) == {"title": "The Matrix"}
    e.save_snapshot(run, {"plays": []})
    assert e.load_snapshot(run) == {"plays": []}
    # act.py's insert and lifecycle's update, verbatim shapes
    e.conn.execute(
        """INSERT OR IGNORE INTO recommendation
           (run_id, lane, media_type, tmdb_id, tvdb_id, title, year, score, sources, reason, features,
            added_at, arr_id, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'added')""",
        (run, "movie", "movie", 603, None, "The Matrix", 1999, 0.9, "[]", "r", "{}", time.time(), 1))
    e.conn.execute("UPDATE recommendation SET status='converted' WHERE id=1")
    e.conn.commit()
    assert e.recommended_keys() == {("movie", 603)}
    e.finish_run(run, "ok", {"added": 1})
    # and the console still sees its own data and the engine's
    n = DB(p)
    assert n.conn.execute("SELECT value FROM kv WHERE key='console'").fetchone()[0] == "was here"
    assert n.conn.execute("SELECT status FROM recommendation").fetchone()[0] == "converted"


# --- T10: migration v4 (lineage) ------------------------------------------------------------------
V4_TABLES = {"run_input", "profile", "seed", "seed_user", "candidate", "candidate_seed", "recommendation_event",
             "response_blob", "run_response", "run_followup"}


def _make_v3_with_feedback(path):
    real = dbmod.SCHEMA
    dbmod.SCHEMA = SCHEMA[:3]
    try:
        d = DB(path)
    finally:
        dbmod.SCHEMA = real
    run = d.start_run("run")
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id) VALUES (7, 'alex', '1')")
    d.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, state)"
                   " VALUES (7, 'movie', 603, 0, 1.0, 'new')")
    d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, answer, created_at, updated_at)"
                   " VALUES ('dm', 1, NULL, '1', 'loved', 1.0, 1.0)")
    d.conn.commit()
    d.finish_run(run, "ok", {"added": 0})
    d.conn.close()
    return run


def test_v3_to_v4_on_fixture_db(tmp_path):
    p = tmp_path / "e.db"
    run = _make_v3_with_feedback(p)
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)
    assert V4_TABLES <= _tables(d.conn)
    cols = {r[1] for r in d.conn.execute("PRAGMA table_info(run)")}
    assert {"run_trigger", "snapshot_run_id", "lineage", "lineage_gaps"} <= cols
    row = d.conn.execute("SELECT kind, status, run_trigger, lineage FROM run WHERE id = ?", (run,)).fetchone()
    assert tuple(row) == ("run", "ok", None, None)                      # existing runs: no lineage, no trigger
    assert d.conn.execute("SELECT answer FROM feedback").fetchone()[0] == "loved"   # v3 data kept
    assert d.conn.execute("SELECT COUNT(*) FROM watch_event").fetchone()[0] == 1
    pre = sqlite3.connect(tmp_path / "e.db.pre-v4")
    assert pre.execute("PRAGMA user_version").fetchone()[0] == 3
    idx = {r[0] for r in d.conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"candidate_outcome", "seed_title", "seed_user_viewer", "run_followup_one"} <= idx


def test_v4_idempotent(tmp_path):
    p = tmp_path / "e.db"
    _make_v3_with_feedback(p)
    DB(p)
    schema_before = sorted(tuple(r) for r in sqlite3.connect(p).execute("SELECT type, name, sql FROM sqlite_master"))
    copy_mtime = (tmp_path / "e.db.pre-v4").stat().st_mtime
    for _ in range(3):
        d = DB(p)
        assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)
    assert sorted(tuple(r) for r in sqlite3.connect(p).execute("SELECT type, name, sql FROM sqlite_master")) == schema_before
    assert (tmp_path / "e.db.pre-v4").stat().st_mtime == copy_mtime
    assert not list(tmp_path.glob("e.db.pre-v5"))


def test_v4_key_columns_refuse_nulls(tmp_path):
    d = DB(tmp_path / "e.db")
    for sql in ("INSERT INTO run_input (run_id, config, config_hash, inputs) VALUES (NULL, '{}', 'h', '{}')",
                "INSERT INTO seed (run_id, lane, media_type, tmdb_id) VALUES (1, 'movie', 'movie', NULL)",
                "INSERT INTO candidate (run_id, lane, media_type, tmdb_id, outcome) VALUES (1, 'movie', 'movie', 1, NULL)",
                "INSERT INTO seed_user (run_id, lane, media_type, tmdb_id, user_name) VALUES (1, 'tv', 'tv', 1, NULL)",
                "INSERT INTO candidate_seed (run_id, lane, media_type, cand_tmdb_id, seed_tmdb_id, direction)"
                " VALUES (1, 'movie', 'movie', 1, 2, NULL)",
                "INSERT INTO candidate_seed (run_id, lane, media_type, cand_tmdb_id, seed_tmdb_id, direction)"
                " VALUES (1, 'movie', 'movie', 1, NULL, 'forward')",
                "INSERT INTO profile (run_id, lane, body) VALUES (1, 'movie', NULL)",
                "INSERT INTO run_response (run_id, key, hash) VALUES (1, 'k', NULL)",
                "INSERT INTO recommendation_event (rec_id, at, status) VALUES (NULL, 1, 'imported')",
                "INSERT INTO run_followup (run_id, kind, status, at) VALUES (1, NULL, 'ok', 1)",
                "INSERT INTO response_blob (hash, body) VALUES (NULL, x'00')"):
        with pytest.raises(sqlite3.IntegrityError):
            d.conn.execute(sql)
    d.conn.rollback()


def test_old_queries_still_work(tmp_path):
    """The prod engine (db.py at accc5a7) and the T8 console code paths on a v4 DB."""
    from recommender.feedback import store as st
    from recommender.feedback.identity import SeerrUser, apply_sync
    from recommender.feedback.store import FeedbackStore
    p = tmp_path / "e.db"
    _make_v3_with_feedback(p)
    DB(p)                                                   # migrate to v4
    old = _load_engine_v2_db()
    e = old.DB(p)
    assert e.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)   # opened, not downgraded
    run = e.start_run("run")                                # INSERT with the old column list
    e.conn.execute(
        """INSERT OR IGNORE INTO recommendation
           (run_id, lane, media_type, tmdb_id, tvdb_id, title, year, score, sources, reason, features,
            added_at, arr_id, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'added')""",
        (run, "movie", "movie", 27205, None, "Inception", 2010, 0.9, "[]", "r", "{}", time.time(), 2))
    e.conn.commit()
    e.finish_run(run, "ok", {"added": 1})
    assert ("movie", 27205) in e.recommended_keys()
    n = DB(p)
    s = FeedbackStore(n)
    assert s.write_now(lambda c: st.record_watch(c, plex_user_id=8, media_type="tv", tmdb_id=1, season=1,
                                                 finished_at=2.0, tautulli_row_id=5, rec_id=None, kids=False))
    s.save_or_queue("dm answer", lambda c: st.save_answer(c, source="dm", ref_id=2, rec_id=None,
                                                          discord_user_id="1", plex_user_id=7, answer="ok", now=3.0))
    s.write_now(lambda c: apply_sync(c, [SeerrUser(7, "alex", ["111111111111111111"])], 4.0))
    assert n.conn.execute("SELECT run_trigger FROM run WHERE id = ?", (run,)).fetchone()[0] is None
    assert n.conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] == 2


# --- T10 (tester additions) -----------------------------------------------------------------------
V4_COLUMNS = {
    "run": {"run_trigger", "snapshot_run_id", "lineage", "lineage_gaps"},
    "run_input": ["run_id", "config", "config_hash", "inputs"],
    "profile": ["run_id", "lane", "body"],
    "seed": ["run_id", "lane", "media_type", "tmdb_id", "title", "year", "rank", "strength", "rank_score",
             "finishers", "engagers", "genres", "excluded_by"],
    "seed_user": ["run_id", "lane", "media_type", "tmdb_id", "plex_user_id", "user_name", "engagement", "finished",
                  "share", "display_name"],
    "candidate": ["run_id", "lane", "media_type", "tmdb_id", "title", "year", "sources", "outcome", "drop_reason",
                  "score", "base_score", "rank", "features", "multipliers", "mmr_penalty", "new_release", "reason",
                  "pick_rank", "slot", "main_genre", "genres"],
    "candidate_seed": ["run_id", "lane", "media_type", "cand_tmdb_id", "seed_tmdb_id", "direction", "weight"],
    "recommendation_event": ["rec_id", "at", "status", "detail"],
    "response_blob": ["hash", "body"],
    "run_response": ["run_id", "key", "hash", "archived_at"],
    "run_followup": ["run_id", "kind", "status", "detail", "at"],
}
V4_PKS = {
    "run_input": ["run_id"], "profile": ["run_id", "lane"],
    "seed": ["run_id", "lane", "media_type", "tmdb_id"],
    "seed_user": ["run_id", "lane", "media_type", "tmdb_id", "user_name"],
    "candidate": ["run_id", "lane", "media_type", "tmdb_id"],
    "candidate_seed": ["run_id", "lane", "media_type", "cand_tmdb_id", "seed_tmdb_id", "direction"],
    "response_blob": ["hash"], "run_response": ["run_id", "key"],
}
V4_INDEXES = {"candidate_outcome": ("candidate", ["run_id", "lane", "outcome"]),
              "seed_title": ("seed", ["media_type", "tmdb_id"]),
              "seed_user_viewer": ("seed_user", ["plex_user_id"]),
              "recommendation_event_rec": ("recommendation_event", ["rec_id", "at"]),
              "run_followup_one": ("run_followup", ["run_id", "kind"])}


def test_v4_has_every_planned_table_column_index_and_pk(tmp_path):
    d = DB(tmp_path / "e.db")
    for table, cols in V4_COLUMNS.items():
        have = [r[1] for r in d.conn.execute(f"PRAGMA table_info({table})")]
        if isinstance(cols, set):
            assert cols <= set(have)
        else:
            assert have == cols, table
    for table, pk in V4_PKS.items():
        got = [r[1] for r in sorted((r for r in d.conn.execute(f"PRAGMA table_info({table})") if r[5]),
                                    key=lambda r: r[5])]
        assert got == pk, table
    for name, (table, cols) in V4_INDEXES.items():
        assert [r[2] for r in d.conn.execute(f"PRAGMA index_info({name})")] == cols, name
        assert d.conn.execute("SELECT tbl_name FROM sqlite_master WHERE name = ?", (name,)).fetchone()[0] == table


def test_v4_every_composite_pk_column_refuses_null(tmp_path):
    d = DB(tmp_path / "e.db")
    notnull_by_table = {}
    for table, pk in V4_PKS.items():
        info = {r[1]: r for r in d.conn.execute(f"PRAGMA table_info({table})")}
        for col in pk:
            assert info[col][3] == 1, f"{table}.{col} is nullable"
        notnull_by_table[table] = {c for c, r in info.items() if r[3]}
    # actually insert: all NOT NULL columns filled, one key column NULL at a time
    for table, pk in V4_PKS.items():
        required = notnull_by_table[table] | set(pk)
        for nullcol in pk:
            cols = sorted(required)
            vals = [None if c == nullcol else (b"x" if c == "body" else 1 if c.endswith("id") else "v") for c in cols]
            with pytest.raises(sqlite3.IntegrityError):
                d.conn.execute(f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", vals)
    d.conn.rollback()


def test_v4_duplicate_pk_refused(tmp_path):
    d = DB(tmp_path / "e.db")
    ins = "INSERT INTO candidate (run_id, lane, media_type, tmdb_id, outcome) VALUES (1, 'movie', 'movie', 1, 'picked')"
    d.conn.execute(ins)
    with pytest.raises(sqlite3.IntegrityError):
        d.conn.execute(ins)
    d.conn.rollback()


def test_v2_to_v4_in_one_go(tmp_path):
    p = tmp_path / "e.db"
    _make_v2_with_data(p)
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)
    assert V3_TABLES <= _tables(d.conn) and V4_TABLES <= _tables(d.conn)
    assert d.conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0] == 1
    assert d.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert sqlite3.connect(tmp_path / "e.db.pre-v3").execute("PRAGMA user_version").fetchone()[0] == 2
    assert not (tmp_path / "e.db.pre-v4").exists()      # one copy, taken before the first step


def test_failed_v4_rolls_back_to_v3_and_keeps_copy(tmp_path, monkeypatch):
    p = tmp_path / "e.db"
    run = _make_v3_with_feedback(p)
    monkeypatch.setattr(dbmod, "SCHEMA", SCHEMA[:3] + [SCHEMA[3].replace("CREATE TABLE run_followup (",
                                                                           "CREATE TABLE run_followup (a, a) BAD (")])
    with pytest.raises(Exception):
        DB(p)
    c = sqlite3.connect(p)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 3
    assert not (V4_TABLES & {r[0] for r in c.execute("SELECT name FROM sqlite_master")})   # nothing half-applied
    assert "run_trigger" not in {r[1] for r in c.execute("PRAGMA table_info(run)")}        # ALTERs rolled back too
    assert c.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] == 1
    assert c.execute("SELECT id FROM run").fetchone()[0] == run
    assert sqlite3.connect(tmp_path / "e.db.pre-v4").execute("PRAGMA user_version").fetchone()[0] == 3
    monkeypatch.undo()
    assert DB(p).conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)     # and a retry succeeds


def test_old_engine_open_while_console_migrates(tmp_path):
    """Old engine connects first (v3), console migrates to v4, old engine keeps writing runs on its open connection."""
    p = tmp_path / "e.db"
    _make_v3_with_feedback(p)
    old = _load_engine_v2_db()
    e = old.DB(p)
    r1 = e.start_run("run")
    DB(p)                                                   # migrate under it
    r2 = e.start_run("run")                                 # old column list, same connection
    e.finish_run(r2, "ok", {"added": 0})
    e.finish_run(r1, "ok", {"added": 0})
    n = DB(p)
    assert n.conn.execute("SELECT COUNT(*) FROM run WHERE status='ok'").fetchone()[0] == 3
    assert n.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)
    assert n.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"



def test_v4_key_shapes_later_tasks_rely_on(tmp_path):
    d = DB(tmp_path / "e.db")
    c = d.conn
    for lane in ("movie", "anime_movie"):                       # one title in two lanes of one run
        c.execute("INSERT INTO candidate (run_id, lane, media_type, tmdb_id, outcome) VALUES (1, ?, 'movie', 5, 'ranked')", (lane,))
        c.execute("INSERT INTO seed (run_id, lane, media_type, tmdb_id) VALUES (1, ?, 'movie', 5)", (lane,))
    for direction in ("forward", "reverse"):                    # both directions for one pair
        c.execute("INSERT INTO candidate_seed (run_id, lane, media_type, cand_tmdb_id, seed_tmdb_id, direction, weight)"
                  " VALUES (1, 'movie', 'movie', 5, 6, ?, 0.5)", (direction,))
    c.execute("INSERT INTO run_response (run_id, key, hash) VALUES (1, 'tmdb:/movie/5?{}', 'h1')")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO run_response (run_id, key, hash) VALUES (1, 'tmdb:/movie/5?{}', 'h2')")
    c.execute("INSERT INTO run_followup (run_id, kind, status, at) VALUES (1, 'digest', 'posting', 1)")
    c.execute("INSERT INTO run_followup (run_id, kind, status, at) VALUES (1, 'digest', 'posted', 2)"
              " ON CONFLICT (run_id, kind) DO UPDATE SET status = excluded.status, at = excluded.at")
    assert c.execute("SELECT COUNT(*), status FROM run_followup").fetchone()[:] == (1, "posted")
    c.rollback()
