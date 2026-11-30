import json
import time

from recommender.config import Config
from recommender.db import DB
from recommender.lifecycle import rotate

DAY = 86400


class FakeArr:
    def __init__(self):
        self.calls = []

    def tag_id(self, label):
        return {"recommended": 1, "recommended-past": 2}[label]

    def edit_tags(self, ids, tags, apply):
        self.calls.append((sorted(ids), tags, apply))


def test_rotation_keeps_newest_n_imported_per_library():
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                 "output": {"collection_size": 2}})
    db = DB(":memory:")
    now = time.time()
    for i in range(4):  # movies imported 4,3,2,1 days ago; arr ids 10..13
        db.conn.execute("""INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources,
                           features, added_at, arr_id, imported_at, status)
                           VALUES (1,'movie','movie',?,?,0.5,'[]','{}',?,?,?,'imported')""",
                        (100 + i, f"m{i}", now, 10 + i, now - (4 - i) * DAY))
    db.conn.execute("""INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources,
                       features, added_at, arr_id, status) VALUES (1,'movie','movie',999,'pending',0.5,'[]','{}',?,99,'added')""", (now,))
    snap = {"radarr": [{"id": i, "tags": ["recommended"]} for i in (10, 11, 12, 13, 99)], "sonarr": []}
    r, s = FakeArr(), FakeArr()
    out = rotate(cfg, db, snap, r, s, dry_run=False)
    assert out["rotated_out"] == 2
    assert r.calls == [([10, 11], [1], "remove"), ([10, 11], [2], "add")]   # two oldest out; pending one untouched
    r2 = FakeArr()
    rotate(cfg, db, snap, r2, s, dry_run=True)
    assert r2.calls == []


class FakeRadarr(FakeArr):
    """Radarr whose history call lets a second connection write, as the console would mid-run."""

    def __init__(self, on_history):
        super().__init__()
        self.on_history = on_history
        self.history_calls = 0

    def movie_history(self, movie_id):
        self.history_calls += 1
        self.on_history(self.history_calls)
        return [{"eventType": "downloadFolderImported", "date": "2026-11-20T00:00:00Z"}]


def test_writer_not_blocked_during_lifecycle(tmp_path):
    import sqlite3

    from recommender.lifecycle import update

    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    path = tmp_path / "e.db"
    db = DB(path)
    now = time.time()
    for i in range(2):
        db.conn.execute("""INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources,
                           features, added_at, arr_id, status) VALUES (1,'movie','movie',?,?,0.5,'[]','{}',?,?,'added')""",
                        (200 + i, f"m{i}", now - DAY, 20 + i))
    db.conn.commit()
    other_writes = []

    def other_process_writes(call_no):
        # second call happens after row 1 was marked imported; a held lock would make this raise
        other = sqlite3.connect(path, timeout=0.2)
        other.execute("INSERT INTO http_cache VALUES (?, '1', 0)", (f"console:{call_no}",))
        other.commit()
        other.close()
        other_writes.append(call_no)

    radarr = FakeRadarr(other_process_writes)
    snap = {"radarr": [{"id": 20 + i, "has_file": True, "file_added": None, "tags": []} for i in range(2)],
            "sonarr": [], "plays": []}
    stats = update(cfg, db, snap, radarr, FakeArr(), dry_run=False, now=now)
    assert other_writes == [1, 2]
    assert stats["newly_imported"] == 2
    statuses = [r[0] for r in db.conn.execute("SELECT status FROM recommendation ORDER BY id")]
    assert statuses == ["imported", "imported"]


def _cfg():
    return Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})


def test_failure_midway_keeps_progress_and_rerun_finishes(tmp_path):
    import pytest

    from recommender.lifecycle import update

    db = DB(tmp_path / "e.db")
    now = time.time()
    for i in range(2):
        db.conn.execute("""INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources,
                           features, added_at, arr_id, status) VALUES (1,'movie','movie',?,?,0.5,'[]','{}',?,?,'added')""",
                        (300 + i, f"m{i}", now - DAY, 40 + i))
    db.conn.commit()
    snap = {"radarr": [{"id": 40 + i, "has_file": True, "file_added": None, "tags": []} for i in range(2)],
            "sonarr": [], "plays": []}

    def boom_on_second(call_no):
        if call_no == 2:
            raise RuntimeError("Radarr went away")

    with pytest.raises(RuntimeError):
        update(_cfg(), db, snap, FakeRadarr(boom_on_second), FakeArr(), dry_run=False, now=now)
    fresh = DB(tmp_path / "e.db")  # what the next run sees
    assert [r[0] for r in fresh.conn.execute("SELECT status FROM recommendation ORDER BY id")] == ["imported", "added"]
    stats = update(_cfg(), fresh, snap, FakeRadarr(lambda n: None), FakeArr(), dry_run=False, now=now)
    assert stats["newly_imported"] == 1


def test_show_promoted_before_marked_converted(tmp_path):
    from recommender.lifecycle import update

    db = DB(tmp_path / "e.db")
    now = time.time()
    imported = now - 10 * DAY
    db.conn.execute("""INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources,
                       features, added_at, arr_id, imported_at, status)
                       VALUES (1,'tv','tv',500,'Show',0.5,'[]','{}',?,50,?,'imported')""", (imported, imported))
    db.conn.commit()
    status_during_promote = []

    class FakeSonarr(FakeArr):
        def one(self, series_id):
            return {"seasons": [{"seasonNumber": 1, "monitored": True, "statistics": {"totalEpisodeCount": 2}},
                                {"seasonNumber": 2, "monitored": False}]}

        def update(self, s):
            status_during_promote.append(db.conn.execute("SELECT status FROM recommendation").fetchone()[0])

        def search_series(self, series_id):
            pass

    plays = [{"media_type": "tv", "percent_complete": 100, "season": 1, "tmdb_id": 500, "user": "u",
              "episode_key": k, "date": imported + DAY} for k in ("e1", "e2")]
    snap = {"radarr": [], "sonarr": [{"id": 50, "tags": []}], "plays": plays}
    stats = update(_cfg(), db, snap, FakeArr(), FakeSonarr(), dry_run=False, now=now)
    assert stats["promoted"] == 1 and stats["converted"] == 1
    assert status_during_promote == ["imported"]  # not yet recorded when Sonarr was changed
    assert db.conn.execute("SELECT status FROM recommendation").fetchone()[0] == "converted"


def test_failed_promote_leaves_status_for_retry(tmp_path):
    """If Sonarr fails, the row must not be marked converted, so the next run retries the promotion."""
    import pytest

    from recommender.lifecycle import update

    db = DB(tmp_path / "e.db")
    now = time.time()
    imported = now - 10 * DAY
    db.conn.execute("""INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources,
                       features, added_at, arr_id, imported_at, status)
                       VALUES (1,'tv','tv',500,'Show',0.5,'[]','{}',?,50,?,'imported')""", (imported, imported))
    db.conn.commit()

    class BrokenSonarr(FakeArr):
        def one(self, series_id):
            raise RuntimeError("Sonarr down")

    plays = [{"media_type": "tv", "percent_complete": 100, "season": 1, "tmdb_id": 500, "user": "u",
              "episode_key": k, "date": imported + DAY} for k in ("e1", "e2")]
    snap = {"radarr": [], "sonarr": [{"id": 50, "tags": []}], "plays": plays}
    with pytest.raises(RuntimeError):
        update(_cfg(), db, snap, FakeArr(), BrokenSonarr(), dry_run=False, now=now)
    assert DB(tmp_path / "e.db").conn.execute("SELECT status FROM recommendation").fetchone()[0] == "imported"


def test_dry_run_writes_no_lifecycle_status(tmp_path):
    """A dry run reports what would change (imports, failures, conversions) but writes none of it."""
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    db.conn.execute("INSERT INTO run (id, started_at, kind, status) VALUES (1, 0, 'run', 'ok')")
    rows = [(1, "movie", 300, "imp", now - DAY, 30),                    # its file arrived: would be imported
            (2, "movie", 301, "stale", now - 40 * DAY, 31)]              # no file for 40 days: failed download
    for rid, mt, tmdb, title, added, arr in rows:
        db.conn.execute(
            "INSERT INTO recommendation (id, run_id, lane, media_type, tmdb_id, title, score, sources, features,"
            " added_at, arr_id, status) VALUES (?, 1, 'movie', ?, ?, ?, 0.5, '[]', '{}', ?, ?, 'added')",
            (rid, mt, tmdb, title, added, arr))
    db.conn.commit()
    snap = {"radarr": [{"id": 30, "has_file": True, "file_added": None, "tags": []},
                       {"id": 31, "has_file": False, "file_added": None, "tags": []}],
            "sonarr": [], "plays": [{"media_type": "movie", "tmdb_id": 300, "percent_complete": 90,
                                     "date": now - 3600}]}
    before = [tuple(r) for r in db.conn.execute("SELECT id, status, imported_at FROM recommendation ORDER BY id")]
    stats = update(_cfg(), db, snap, FakeRadarr(lambda n: None), FakeArr(), dry_run=True, now=now)
    assert stats["newly_imported"] == 1 and stats["failed_download"] == 1
    assert stats["converted"] == 1                     # carried locally: a just-imported title still converts
    after = [tuple(r) for r in db.conn.execute("SELECT id, status, imported_at FROM recommendation ORDER BY id")]
    assert after == before


def test_dry_run_rotation_counts_imports_found_this_pass(tmp_path):
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    db.conn.execute("INSERT INTO run (id, started_at, kind, status) VALUES (1, 0, 'run', 'ok')")
    cfg = _cfg()
    cfg.output.collection_size = 1
    # one already imported and tagged; a second one's file arrives now (a dry run won't write it)
    db.conn.execute("INSERT INTO recommendation (id, run_id, lane, media_type, tmdb_id, title, score, sources,"
                    " features, added_at, arr_id, status, imported_at) VALUES"
                    " (1, 1, 'movie', 'movie', 300, 'old', 0.5, '[]', '{}', ?, 30, 'imported', ?)",
                    (now - 90 * DAY, now - 80 * DAY))
    db.conn.execute("INSERT INTO recommendation (id, run_id, lane, media_type, tmdb_id, title, score, sources,"
                    " features, added_at, arr_id, status) VALUES (2, 1, 'movie', 'movie', 301, 'new', 0.5, '[]',"
                    " '{}', ?, 31, 'added')", (now - DAY,))
    db.conn.commit()
    snap = {"radarr": [{"id": 30, "has_file": True, "file_added": None, "tags": ["recommended"]},
                       {"id": 31, "has_file": True, "file_added": None, "tags": []}],
            "sonarr": [], "plays": []}
    stats = update(cfg, db, snap, FakeRadarr(lambda n: None), FakeArr(), dry_run=True, now=now)
    assert stats["newly_imported"] == 1 and stats["rotated_out"] == 1    # what a live run would rotate
