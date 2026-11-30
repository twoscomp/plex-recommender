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
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == 3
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
    assert e.conn.execute("PRAGMA user_version").fetchone()[0] == 3     # and it doesn't downgrade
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
