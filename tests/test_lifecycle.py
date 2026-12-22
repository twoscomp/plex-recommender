import json
import time

import pytest

from recommender.config import Config
from recommender.db import DB
from recommender.lifecycle import rotate

DAY = 86400


class FakeArr:
    def __init__(self, queue=(), grabs=()):
        self.calls = []
        self.queue, self.grabs = set(queue), set(grabs)

    def queue_for(self, i):
        return [{"status": "downloading"}] if i in self.queue else []

    def grabbed(self, i, since=None):
        return i in self.grabs

    def tag_id(self, label, create=True):
        return {"recommended": 1, "recommended-past": 2, "recommended-failed": 3}[label]

    def edit_tags(self, ids, tags, apply):
        self.calls.append((sorted(ids), tags, apply))

    def set_monitored(self, ids, monitored):
        self.calls.append((sorted(ids), "monitored", monitored))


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


# --- T16b: promotion retry and status events -----------------------------------------------------
def _show_row(db, imported):
    db.conn.execute("""INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources,
                       features, added_at, arr_id, imported_at, status)
                       VALUES (1,'tv','tv',500,'Show',0.5,'[]','{}',?,50,?,'imported')""", (imported, imported))
    db.conn.commit()


def _converted_show_snap(imported):
    plays = [{"media_type": "tv", "percent_complete": 100, "season": 1, "tmdb_id": 500, "user": "u",
              "episode_key": k, "date": imported + DAY} for k in ("e1", "e2")]
    return {"radarr": [], "sonarr": [{"id": 50, "tags": []}], "plays": plays}


class FlakySonarr(FakeArr):
    """Sonarr whose update fails with an API error until `ok` is set."""

    def __init__(self):
        super().__init__()
        self.ok = False
        self.updates = 0
        self.searches = 0

    def one(self, series_id):
        return {"seasons": [{"seasonNumber": 1, "monitored": True, "statistics": {"totalEpisodeCount": 2}},
                            {"seasonNumber": 2, "monitored": False}]}

    def update(self, s):
        from recommender.clients.base import ApiError
        self.updates += 1
        if not self.ok:
            raise ApiError("sonarr: PUT /api/v3/series/50: HTTP 500: boom", status=500)
        assert all(x["monitored"] for x in s["seasons"])

    def search_series(self, series_id):
        self.searches += 1


def test_promote_api_error_not_marked_converted(tmp_path):
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = time.time()
    _show_row(db, now - 10 * DAY)
    sonarr = FlakySonarr()
    stats = update(_cfg(), db, _converted_show_snap(now - 10 * DAY), FakeArr(), sonarr, dry_run=False, now=now)
    assert stats["promote_failed"] == 1 and stats.get("converted", 0) == 0 and stats.get("promoted", 0) == 0
    assert db.conn.execute("SELECT status FROM recommendation").fetchone()[0] == "imported"
    ev = db.conn.execute("SELECT status, detail FROM recommendation_event").fetchall()
    assert [tuple(e) for e in ev] == [("promotion_failed", "retried next run: Sonarr HTTP 500")]   # no body text


def test_promote_retried_next_run(tmp_path):
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = time.time()
    _show_row(db, now - 10 * DAY)
    sonarr = FlakySonarr()
    snap = _converted_show_snap(now - 10 * DAY)
    update(_cfg(), db, snap, FakeArr(), sonarr, dry_run=False, now=now)
    sonarr.ok = True                                              # Sonarr is back next week
    stats = update(_cfg(), db, snap, FakeArr(), sonarr, dry_run=False, now=now + 7 * DAY)
    assert stats["promoted"] == 1 and stats["converted"] == 1 and sonarr.searches == 1
    assert db.conn.execute("SELECT status FROM recommendation").fetchone()[0] == "converted"
    assert [r[0] for r in db.conn.execute("SELECT status FROM recommendation_event ORDER BY at, rowid")] == \
        ["promotion_failed", "converted"]
    stats = update(_cfg(), db, snap, FakeArr(), sonarr, dry_run=False, now=now + 14 * DAY)
    assert stats.get("promoted", 0) == 0 and sonarr.searches == 1    # converted: never promoted twice


def test_promote_retried_even_after_the_window_closes(tmp_path):
    """The finish happened inside the window, so a promotion that failed stays owed after it closes."""
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = time.time()
    imported = now - 10 * DAY
    _show_row(db, imported)
    sonarr = FlakySonarr()
    snap = _converted_show_snap(imported)
    update(_cfg(), db, snap, FakeArr(), sonarr, dry_run=False, now=now)
    sonarr.ok = True
    later = imported + (_cfg().lifecycle.conversion_window_days + 5) * DAY
    stats = update(_cfg(), db, snap, FakeArr(), sonarr, dry_run=False, now=later)
    assert stats["converted"] == 1 and stats.get("not_converted", 0) == 0


def test_each_status_change_writes_one_event_in_the_same_commit(tmp_path):
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    rows = [(1, 300, now - DAY, 30, "added"),                      # its file arrived: imported
            (2, 301, now - 40 * DAY, 31, "added"),                 # no file for 40 days: failed download
            (3, 302, now - 100 * DAY, 32, "imported")]             # imported long ago, never watched
    for rid, tmdb, added, arr, status in rows:
        db.conn.execute(
            "INSERT INTO recommendation (id, run_id, lane, media_type, tmdb_id, title, score, sources, features,"
            " added_at, arr_id, imported_at, status) VALUES (?, 1, 'movie', 'movie', ?, 't', 0.5, '[]', '{}', ?, ?, ?, ?)",
            (rid, tmdb, added, arr, added if status == "imported" else None, status))
    db.conn.commit()
    snap = {"radarr": [{"id": 30, "has_file": True, "file_added": None, "tags": []},
                       {"id": 31, "has_file": False, "file_added": None, "tags": []},
                       {"id": 32, "has_file": True, "file_added": None, "tags": []}],
            "sonarr": [], "plays": [{"media_type": "movie", "tmdb_id": 300, "percent_complete": 90, "date": now - 3600}]}
    update(_cfg(), db, snap, FakeRadarr(lambda n: None), FakeArr(), dry_run=False, now=now)
    status = dict(db.conn.execute("SELECT id, status FROM recommendation"))
    events = db.conn.execute("SELECT rec_id, status, at, detail FROM recommendation_event ORDER BY rec_id, rowid").fetchall()
    # every row's latest event is its current status; each has a reason; an import is stamped with
    # the import time, other transitions with the pass's time
    latest = {}
    for rid, st, at, detail in events:
        latest[rid] = st
        assert detail
        imported_at = db.conn.execute("SELECT imported_at FROM recommendation WHERE id = ?", (rid,)).fetchone()[0]
        assert at == (imported_at if st == "imported" else now), (rid, st)
    assert latest == {rid: st for rid, st in status.items() if rid in latest}
    assert {rid for rid, *_ in events} == {1, 2, 3}
    assert status[2] == "failed_download" and status[3] == "not_converted"


def test_status_change_and_event_commit_together(tmp_path, monkeypatch):
    """If the event insert fails, the status change isn't committed either (one commit per transition)."""
    import sqlite3

    import pytest

    from recommender.lifecycle import _transition
    db = DB(tmp_path / "e.db")
    db.conn.execute("INSERT INTO recommendation (id, run_id, lane, media_type, tmdb_id, title, score, sources,"
                    " features, added_at, status) VALUES (1, 1, 'movie', 'movie', 1, 't', 0.5, '[]', '{}', 0, 'added')")
    db.conn.commit()
    db.conn.execute("DROP TABLE recommendation_event")            # make the second statement fail
    with pytest.raises(sqlite3.OperationalError):
        _transition(db, 1, "failed_download", "UPDATE recommendation SET status='failed_download' WHERE id=?", (1,), at=0)
    db.conn.rollback()
    assert DB(tmp_path / "e.db").conn.execute("SELECT status FROM recommendation").fetchone()[0] == "added"


def test_dry_run_writes_no_events(tmp_path):
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = time.time()
    _show_row(db, now - 10 * DAY)
    update(_cfg(), db, _converted_show_snap(now - 10 * DAY), FakeArr(), FlakySonarr(), dry_run=True, now=now)
    assert db.conn.execute("SELECT COUNT(*) FROM recommendation_event").fetchone()[0] == 0


# --- T16b tester additions -----------------------------------------------------------------------
def test_search_fails_after_update_is_retried_idempotently(tmp_path):
    """update() succeeded but search_series raised ApiError: still 'imported', retried; second pass converts."""
    from recommender.clients.base import ApiError
    from recommender.lifecycle import update

    class SearchFails(FlakySonarr):
        def update(self, s):
            self.updates += 1

        def search_series(self, series_id):
            self.searches += 1
            if not self.ok:
                raise ApiError("sonarr: POST /api/v3/command: HTTP 503", status=503)

    db = DB(tmp_path / "e.db")
    now = time.time()
    _show_row(db, now - 10 * DAY)
    sonarr = SearchFails()
    snap = _converted_show_snap(now - 10 * DAY)
    stats = update(_cfg(), db, snap, FakeArr(), sonarr, dry_run=False, now=now)
    assert stats["promote_failed"] == 1 and stats.get("converted", 0) == 0
    assert db.conn.execute("SELECT status FROM recommendation").fetchone()[0] == "imported"
    sonarr.ok = True
    stats = update(_cfg(), db, snap, FakeArr(), sonarr, dry_run=False, now=now + DAY)
    assert stats["converted"] == 1 and sonarr.updates == 2 and sonarr.searches == 2
    assert db.conn.execute("SELECT status FROM recommendation").fetchone()[0] == "converted"


def test_wrong_shaped_sonarr_response_is_permanent_not_a_crash(tmp_path):
    """A KeyError/TypeError from Sonarr's response no longer fails the whole run (G1): the pick is
    converted, not promoted, and that's said in its event."""
    from recommender.lifecycle import update

    class Bug(FlakySonarr):
        def one(self, series_id):
            return {"no_seasons": []}

    db = DB(tmp_path / "e.db")
    now = time.time()
    _show_row(db, now - 10 * DAY)
    stats = update(_cfg(), db, _converted_show_snap(now - 10 * DAY), FakeArr(), Bug(), dry_run=False, now=now)
    assert stats["promote_skipped"] == 1 and stats["converted"] == 1
    detail = db.conn.execute("SELECT detail FROM recommendation_event WHERE status = 'converted'").fetchone()[0]
    assert detail.endswith("not promoted: unexpected Sonarr response")


def test_failed_promotion_event_uses_pass_time_and_a_short_reason(tmp_path):
    from recommender.clients.base import ApiError
    from recommender.lifecycle import update

    class LongError(FlakySonarr):
        def update(self, s):
            raise ApiError("sonarr: " + "x" * 1000, status=500)

    db = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    _show_row(db, now - 10 * DAY)
    update(_cfg(), db, _converted_show_snap(now - 10 * DAY), FakeArr(), LongError(), dry_run=False, now=now)
    at, detail = db.conn.execute("SELECT at, detail FROM recommendation_event").fetchone()
    assert at == now and detail == "retried next run: Sonarr HTTP 500"   # no body text


def test_movie_conversion_writes_converted_event_with_pass_time(tmp_path):
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    imported = now - 10 * DAY
    db.conn.execute("""INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources,
                       features, added_at, arr_id, imported_at, status)
                       VALUES (1,'movie','movie',700,'Film',0.5,'[]','{}',?,70,?,'imported')""", (imported, imported))
    db.conn.commit()
    snap = {"radarr": [{"id": 70, "has_file": True, "file_added": None, "tags": []}], "sonarr": [],
            "plays": [{"media_type": "movie", "tmdb_id": 700, "percent_complete": 95, "date": imported + DAY}]}
    stats = update(_cfg(), db, snap, FakeArr(), FakeArr(), dry_run=False, now=now)
    assert stats["converted"] == 1 and stats.get("promoted", 0) == 0
    assert db.conn.execute("SELECT status FROM recommendation").fetchone()[0] == "converted"
    ev = db.conn.execute("SELECT status, at, detail FROM recommendation_event").fetchall()
    assert len(ev) == 1 and ev[0][0] == "converted" and ev[0][1] == now and "finished within" in ev[0][2]



# --- T16b review fixes ----------------------------------------------------------------------------
class StatusSonarr(FlakySonarr):
    """Sonarr whose update fails with a given HTTP status (None = not reachable)."""

    def __init__(self, status):
        super().__init__()
        self.status = status

    def update(self, s):
        from recommender.clients.base import ApiError
        self.updates += 1
        raise ApiError(f"sonarr: PUT /api/v3/series/50: HTTP {self.status}: <html>stack trace</html>", status=self.status)


def _passes(db, sonarr, n, start, snap=None, imported=None):
    from recommender.lifecycle import update
    out = []
    for i in range(n):
        out.append(update(_cfg(), db, snap or _converted_show_snap(imported), FakeArr(), sonarr, dry_run=False,
                          now=start + i * 7 * DAY))
    return out


@pytest.mark.parametrize("status,reason", [(404, "Sonarr HTTP 404"), (410, "Sonarr HTTP 410"),
                                           (422, "Sonarr HTTP 422"), (400, "Sonarr HTTP 400")])
def test_permanent_promotion_failure_is_terminal(tmp_path, status, reason):
    db = DB(tmp_path / "e.db")
    now = time.time()
    _show_row(db, now - 10 * DAY)
    sonarr = StatusSonarr(status)
    stats = _passes(db, sonarr, 3, now, imported=now - 10 * DAY)
    assert stats[0]["promote_skipped"] == 1 and stats[0]["converted"] == 1
    assert sonarr.updates == 1                                    # not retried on later passes
    assert db.conn.execute("SELECT status FROM recommendation").fetchone()[0] == "converted"
    ev = db.conn.execute("SELECT status, detail FROM recommendation_event").fetchall()
    assert len(ev) == 1 and ev[0][1].endswith(f"not promoted: {reason}") and "stack" not in ev[0][1]


def test_series_gone_from_sonarr_is_terminal_without_calling_it(tmp_path):
    db = DB(tmp_path / "e.db")
    now = time.time()
    _show_row(db, now - 10 * DAY)
    snap = _converted_show_snap(now - 10 * DAY)
    snap["sonarr"] = []                                           # deleted (owner or Maintainerr)
    sonarr = FlakySonarr()
    stats = _passes(db, sonarr, 3, now, snap=snap)
    assert stats[0]["promote_skipped"] == 1 and sonarr.updates == 0
    ev = db.conn.execute("SELECT status, detail FROM recommendation_event").fetchall()
    assert len(ev) == 1 and ev[0][1].endswith("not promoted: series no longer in Sonarr")


@pytest.mark.parametrize("status", [None, 401, 403, 429, 500, 503])
def test_transient_failure_retried_each_pass_with_one_event(tmp_path, status):
    db = DB(tmp_path / "e.db")
    now = time.time()
    _show_row(db, now - 10 * DAY)
    sonarr = StatusSonarr(status)
    stats = _passes(db, sonarr, 3, now, imported=now - 10 * DAY)
    assert [x["promote_failed"] for x in stats] == [1, 1, 1] and sonarr.updates == 3   # retried every pass
    assert db.conn.execute("SELECT status FROM recommendation").fetchone()[0] == "imported"
    assert db.conn.execute("SELECT COUNT(*) FROM recommendation_event").fetchone()[0] == 1   # said once


def test_changed_transient_error_is_a_new_event(tmp_path):
    db = DB(tmp_path / "e.db")
    now = time.time()
    _show_row(db, now - 10 * DAY)
    _passes(db, StatusSonarr(500), 2, now, imported=now - 10 * DAY)
    _passes(db, StatusSonarr(None), 1, now + 14 * DAY, imported=now - 10 * DAY)
    assert [r[0] for r in db.conn.execute("SELECT detail FROM recommendation_event ORDER BY at, rowid")] == \
        ["retried next run: Sonarr HTTP 500", "retried next run: Sonarr not reachable"]


def test_failed_transition_releases_the_write_lock(tmp_path, monkeypatch):
    """A failed event insert rolls the status change back and leaves no transaction holding the lock."""
    import sqlite3

    from recommender.lifecycle import _transition
    db = DB(tmp_path / "e.db")
    db.conn.execute("INSERT INTO recommendation (id, run_id, lane, media_type, tmdb_id, title, score, sources,"
                    " features, added_at, status) VALUES (1, 1, 'movie', 'movie', 1, 't', 0.5, '[]', '{}', 0, 'added')")
    db.conn.commit()
    db.conn.execute("DROP TABLE recommendation_event")
    with pytest.raises(sqlite3.OperationalError):
        _transition(db, 1, "failed_download", "UPDATE recommendation SET status='failed_download' WHERE id=?", (1,), at=0)
    assert not db.conn.in_transaction
    other = sqlite3.connect(tmp_path / "e.db", timeout=0.1)       # the console writing right after
    other.execute("UPDATE recommendation SET title = 'u' WHERE id = 1")
    other.commit()
    assert other.execute("SELECT status FROM recommendation").fetchone()[0] == "added"


# --- usage tuning 2a: the backstop unmonitors, retags and owes the lane a replacement ----------------------

def _pending(db, rows, now):
    """rows: (id, media_type, arr_id, days since added, kind)."""
    db.conn.execute("INSERT OR IGNORE INTO run (id, started_at, kind, status) VALUES (1, 0, 'run', 'ok')")
    for rid, mt, arr, days, kind in rows:
        db.conn.execute(
            "INSERT INTO recommendation (id, run_id, lane, media_type, tmdb_id, title, score, sources, features,"
            " added_at, arr_id, status, kind) VALUES (?, 1, ?, ?, ?, ?, 0.5, '[]', '{}', ?, ?, 'added', ?)",
            (rid, "movie" if mt == "movie" else "tv", mt, 500 + rid, f"t{rid}", now - days * DAY, arr, kind))
    db.conn.commit()


def test_backstop_unmonitors_retags_and_counts_the_lane(tmp_path):
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    _pending(db, [(1, "movie", 31, 8, "new"), (2, "movie", 32, 6, "new"), (3, "tv", 41, 8, "new")], now)
    snap = {"radarr": [{"id": 31, "has_file": False, "file_added": None, "tags": ["recommended"], "available": True},
                       {"id": 32, "has_file": False, "file_added": None, "tags": ["recommended"], "available": True}],
            "sonarr": [{"id": 41, "tags": ["recommended"], "s1_aired": 4}], "plays": []}
    r, s = FakeArr(), FakeArr()
    s.episode_files = lambda i: []
    stats = update(_cfg(), db, snap, r, s, dry_run=False, now=now)
    assert stats["failed_download"] == 2 and stats["failed_by_lane"] == {"movie": 1, "tv": 1}
    assert r.calls == [([31], "monitored", False), ([31], [1], "remove"), ([31], [3], "add")]
    assert s.calls == [([41], "monitored", False), ([41], [1], "remove"), ([41], [3], "add")]
    st = dict(db.conn.execute("SELECT id, status FROM recommendation"))
    assert st == {1: "failed_download", 2: "added", 3: "failed_download"}
    detail = db.conn.execute("SELECT detail FROM recommendation_event WHERE rec_id = 1").fetchone()[0]
    assert detail == "no file after 7 days; unmonitored, tagged recommended-failed"


def test_backstop_waits_for_release_and_first_episode(tmp_path):
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    _pending(db, [(1, "movie", 31, 30, "new"), (2, "movie", 32, 30, "new"), (3, "tv", 41, 30, "new")], now)
    import datetime as dt
    three_days_ago = dt.datetime.fromtimestamp(now - 3 * DAY, dt.timezone.utc).isoformat()
    snap = {"radarr": [{"id": 31, "has_file": False, "file_added": None, "tags": [], "available": False},
                       {"id": 32, "has_file": False, "file_added": None, "tags": [], "available": True,
                        "released": three_days_ago}],
            "sonarr": [{"id": 41, "tags": [], "s1_aired": 0}], "plays": []}
    s = FakeArr()
    s.episode_files = lambda i: []
    stats = update(_cfg(), db, snap, FakeArr(), s, dry_run=False, now=now)
    assert stats.get("failed_download", 0) == 0 and "failed_by_lane" not in stats


def test_backstop_arr_error_keeps_the_row_for_next_run(tmp_path):
    from recommender.clients.base import ApiError
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    _pending(db, [(1, "movie", 31, 8, "new")], now)
    snap = {"radarr": [{"id": 31, "has_file": False, "file_added": None, "tags": [], "available": True}],
            "sonarr": [], "plays": []}
    r = FakeArr()

    def down(ids, monitored):
        raise ApiError("down", status=503)
    r.set_monitored = down
    stats = update(_cfg(), db, snap, r, FakeArr(), dry_run=False, now=now)
    assert stats["failed_retire_error"] == 1 and stats.get("failed_download", 0) == 0
    assert db.conn.execute("SELECT status FROM recommendation").fetchone()[0] == "added"


def test_backstop_never_touches_resurfaced_or_gone_entries(tmp_path):
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    _pending(db, [(1, "movie", 31, 8, "resurfaced"), (2, "movie", 99, 8, "new")], now)
    snap = {"radarr": [{"id": 31, "has_file": False, "file_added": None, "tags": [], "available": True}],
            "sonarr": [], "plays": []}
    r = FakeArr()
    stats = update(_cfg(), db, snap, r, FakeArr(), dry_run=False, now=now)
    assert r.calls == [] and stats["failed_download"] == 2 and "failed_by_lane" not in stats


def test_backstop_dry_run_counts_but_never_calls_the_arr(tmp_path):
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    _pending(db, [(1, "movie", 31, 8, "new")], now)
    snap = {"radarr": [{"id": 31, "has_file": False, "file_added": None, "tags": [], "available": True}],
            "sonarr": [], "plays": []}
    r = FakeArr()
    stats = update(_cfg(), db, snap, r, FakeArr(), dry_run=True, now=now)
    assert r.calls == [] and stats["failed_by_lane"] == {"movie": 1}
    assert db.conn.execute("SELECT status FROM recommendation").fetchone()[0] == "added"


def test_backstop_refused_unmonitor_is_terminal_and_still_replaced(tmp_path):
    from recommender.clients.base import ApiError
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    _pending(db, [(1, "movie", 31, 8, "new")], now)
    snap = {"radarr": [{"id": 31, "has_file": False, "file_added": None, "tags": [], "available": True}],
            "sonarr": [], "plays": []}
    r = FakeArr()

    def gone(ids, monitored):
        raise ApiError("gone", status=404)
    r.set_monitored = gone
    stats = update(_cfg(), db, snap, r, FakeArr(), dry_run=False, now=now)
    assert stats["failed_download"] == 1 and stats["failed_by_lane"] == {"movie": 1}
    detail = db.conn.execute("SELECT detail FROM recommendation_event").fetchone()[0]
    assert detail == "no file after 7 days; not unmonitored (Radarr/Sonarr HTTP 404)"


def test_backstop_holds_a_download_in_progress_and_a_recent_grab(tmp_path):
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    _pending(db, [(1, "movie", 31, 8, "new"), (2, "movie", 32, 8, "new")], now)
    snap = {"radarr": [{"id": 31, "has_file": False, "file_added": None, "tags": [], "available": True},
                       {"id": 32, "has_file": False, "file_added": None, "tags": [], "available": True}],
            "sonarr": [], "plays": []}
    r = FakeArr(queue={31}, grabs={32})
    stats = update(_cfg(), db, snap, r, FakeArr(), dry_run=False, now=now)
    assert r.calls == [] and stats["failed_download_held"] == 2 and stats.get("failed_download", 0) == 0


def test_backstop_pin_keeps_30_days_and_monitoring(tmp_path):
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    _pending(db, [(1, "movie", 31, 8, "new"), (2, "movie", 32, 31, "new")], now)
    for tmdb in (501, 502):
        db.conn.execute("INSERT INTO candidate (run_id, lane, media_type, tmdb_id, title, sources, outcome)"
                        " VALUES (1, 'movie', 'movie', ?, 't', '[]', 'pinned')", (tmdb,))
    db.conn.commit()
    snap = {"radarr": [{"id": 31, "has_file": False, "file_added": None, "tags": [], "available": True},
                       {"id": 32, "has_file": False, "file_added": None, "tags": [], "available": True}],
            "sonarr": [], "plays": []}
    r = FakeArr()
    stats = update(_cfg(), db, snap, r, FakeArr(), dry_run=False, now=now)
    assert r.calls == [] and stats["failed_download"] == 1 and "failed_by_lane" not in stats
    st = dict(db.conn.execute("SELECT id, status FROM recommendation"))
    assert st == {1: "added", 2: "failed_download"}
    assert db.conn.execute("SELECT detail FROM recommendation_event").fetchone()[0] == \
        "no file after 30 days; pinned: left monitored"


def test_backstop_hold_ends_after_30_days(tmp_path):
    """A stalled torrent (queue item forever) or repeated grabs hold a pick at most 30 days."""
    from recommender.lifecycle import update
    db = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    _pending(db, [(1, "movie", 31, 31, "new"), (2, "movie", 32, 20, "new")], now)
    snap = {"radarr": [{"id": 31, "has_file": False, "file_added": None, "tags": [], "available": True},
                       {"id": 32, "has_file": False, "file_added": None, "tags": [], "available": True}],
            "sonarr": [], "plays": []}
    r = FakeArr(queue={31, 32})
    stats = update(_cfg(), db, snap, r, FakeArr(), dry_run=False, now=now)
    assert stats["failed_download"] == 1 and stats["failed_download_held"] == 1
    assert r.calls[0] == ([31], "monitored", False)
    assert db.conn.execute("SELECT detail FROM recommendation_event WHERE rec_id = 1").fetchone()[0] == \
        "no file after 30 days; unmonitored, tagged recommended-failed"
