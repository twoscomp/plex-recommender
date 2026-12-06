"""resurface T9: lifecycle per kind (rotation, conversion without promotion) and withdrawal. No network."""

import time

import pytest

from recommender import resurface_store as rs
from recommender.config import Config
from recommender.db import DB
from recommender.lifecycle import rotate, update, withdraw_resurfaced

DAY = 86400
NOW = 1_800_000_000.0
TAGS = {"recommended": 1, "recommended-past": 2, "resurfaced": 3, "resurfaced-past": 4}


class FakeArr:
    def __init__(self):
        self.calls = []

    def tag_id(self, label, create=True):
        return TAGS[label]

    def edit_tags(self, ids, tags, apply):
        self.calls.append((sorted(ids), tags, apply))

    def one(self, sid):
        return {"seasons": [{"seasonNumber": 1, "statistics": {"totalEpisodeCount": 4}}]}

    def __getattr__(self, name):
        raise AssertionError(f"lifecycle must not call {name} for resurfaced titles")


def cfg(size=2):
    return Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                  "output": {"collection_size": size}})


def new_pick(db, tid, arr, imported, lane="movie", mt="movie"):
    db.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                    " added_at, arr_id, imported_at, status) VALUES (1, ?, ?, ?, ?, 0.5, '[]', '{}', ?, ?, ?, 'imported')",
                    (lane, mt, tid, f"new {tid}", imported, arr, imported))


def resurfaced(db, tid, arr, marked, lane="movie", mt="movie"):
    rid = rs.record_pick(db.conn, rs.Pick(run_id=1, lane=lane, media_type=mt, tmdb_id=tid, title=f"old {tid}", score=0.5,
                                          reason="r", features={}, arr_id=arr, cycle_pos=0, lane_wanted=lane,
                                          source="other", marked_at=marked))
    db.conn.commit()
    return rid


@pytest.fixture
def db():
    d = DB(":memory:")
    d.conn.execute("INSERT INTO run (id, started_at, kind, status) VALUES (1, 1, 'run', 'ok')")
    return d


def snap(radarr=(), sonarr=()):
    return {"radarr": [{"id": i, "tags": t, "has_file": True, "file_added": None} for i, t in radarr],
            "sonarr": [{"id": i, "tags": t} for i, t in sonarr], "plays": []}


def test_resurfaced_counts_toward_newest_10(db):
    new_pick(db, 1, 10, NOW - 5 * DAY)
    new_pick(db, 2, 11, NOW - 4 * DAY)
    resurfaced(db, 3, 12, NOW - 1 * DAY)
    r = FakeArr()
    out = rotate(cfg(2), db, snap([(10, ["recommended"]), (11, ["recommended"]), (12, ["resurfaced"])]), r, FakeArr(),
                 dry_run=False, now=NOW)
    assert out["rotated_out"] == 1 and r.calls == [([10], [1], "remove"), ([10], [2], "add")]


def test_rotation_tags_per_kind_and_unmarked_at(db):
    rid = resurfaced(db, 3, 12, NOW - 9 * DAY)
    new_pick(db, 1, 10, NOW - 2 * DAY)
    new_pick(db, 2, 11, NOW - 1 * DAY)
    r = FakeArr()
    out = rotate(cfg(2), db, snap([(10, ["recommended"]), (11, ["recommended"]), (12, ["resurfaced"])]), r, FakeArr(),
                 dry_run=False, now=NOW)
    assert out == {"rotated_out": 1, "resurfaced_rotated_out": 1}
    assert r.calls == [([12], [3], "remove"), ([12], [4], "add")]
    row = rs.resurfaced_rows(db.conn)[0]
    assert (row["id"], row["unmarked_at"], row["unmarked_why"]) == (rid, NOW, "rotation")


def test_nothing_deleted_and_dry_run_writes_nothing(db):
    resurfaced(db, 3, 12, NOW - 9 * DAY)
    for i in range(2):
        new_pick(db, i, 10 + i, NOW - i * DAY)
    r = FakeArr()
    out = rotate(cfg(2), db, snap([(10, ["recommended"]), (11, ["recommended"]), (12, ["resurfaced"])]), r, FakeArr(),
                 dry_run=True, now=NOW)
    assert out["rotated_out"] == 1 and r.calls == []
    assert rs.resurfaced_rows(db.conn, current_only=True)
    assert db.conn.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0] == 3


def test_new_picks_rotation_unchanged(db):
    for i in range(4):
        new_pick(db, 100 + i, 10 + i, NOW - (4 - i) * DAY)
    r = FakeArr()
    rotate(cfg(2), db, snap([(i, ["recommended"]) for i in (10, 11, 12, 13)]), r, FakeArr(), dry_run=False, now=NOW)
    assert r.calls == [([10, 11], [1], "remove"), ([10, 11], [2], "add")]


def test_resurfaced_show_converted_not_promoted(db):
    rid = resurfaced(db, 201, 20, NOW - 10 * DAY, lane="tv", mt="tv")
    s = snap(sonarr=[(20, ["resurfaced"])])
    s["plays"] = [{"media_type": "tv", "tmdb_id": 201, "percent_complete": 90, "season": 1, "user": "u",
                   "episode_key": f"e{i}", "date": NOW - 5 * DAY} for i in range(2)]
    out = update(cfg(10), db, s, FakeArr(), FakeArr(), dry_run=False, now=NOW)   # FakeArr fails on update/search
    assert out["converted"] == 1 and out.get("promoted", 0) == 0
    ev = db.conn.execute("SELECT detail FROM recommendation_event WHERE rec_id = ?", (rid,)).fetchone()[0]
    assert "not promoted: resurfaced titles are never promoted" in ev


def test_resurfaced_conversion_window(db):
    resurfaced(db, 101, 10, NOW - 70 * DAY)
    s = snap([(10, ["resurfaced"])])
    s["plays"] = [{"media_type": "movie", "tmdb_id": 101, "percent_complete": 80, "date": NOW - 5 * DAY}]   # too late
    out = update(cfg(10), db, s, FakeArr(), FakeArr(), dry_run=False, now=NOW)
    assert out["not_converted"] == 1


def test_kids_label_gained_withdraws(db):
    rid = resurfaced(db, 101, 10, NOW - DAY)
    r = FakeArr()
    out = withdraw_resurfaced(cfg(), db, snap([(10, ["resurfaced"])]), r, FakeArr(), kids={("movie", 101)}, blocks=set(),
                              dry_run=False, now=NOW)
    assert out["withdrawn_kids"] == 1 and r.calls == [([10], [3], "remove"), ([10], [4], "add")]
    assert rs.resurfaced_rows(db.conn)[0]["unmarked_why"] == "kids"


def test_block_added_withdraws(db):
    resurfaced(db, 101, 10, NOW - DAY)
    out = withdraw_resurfaced(cfg(), db, snap([(10, ["resurfaced"])]), FakeArr(), FakeArr(), kids=set(),
                              blocks={("movie", 101)}, dry_run=False, now=NOW)
    assert out["withdrawn_block"] == 1 and rs.resurfaced_rows(db.conn)[0]["unmarked_why"] == "block"


def test_unknown_kids_or_blocks_withdraw_nothing(db):
    resurfaced(db, 101, 10, NOW - DAY)
    r = FakeArr()
    out = withdraw_resurfaced(cfg(), db, snap([(10, ["resurfaced"])]), r, FakeArr(), kids=None, blocks=None,
                              dry_run=False, now=NOW)
    assert out == {"withdrawn_kids": 0, "withdrawn_block": 0, "entry_gone": 0, "orphans": 0} and r.calls == []


def test_orphan_tag_swept(db):
    r = FakeArr()
    out = withdraw_resurfaced(cfg(), db, snap([(10, ["resurfaced"]), (11, ["pmm"])]), r, FakeArr(), kids=set(),
                              blocks=set(), dry_run=False, now=NOW)
    assert out["orphans"] == 1 and r.calls == [([10], [3], "remove")]


def test_entry_gone_marked_no_arr_call(db):
    resurfaced(db, 101, 10, NOW - DAY)
    r = FakeArr()
    out = withdraw_resurfaced(cfg(), db, snap([]), r, FakeArr(), kids={("movie", 101)}, blocks=set(), dry_run=False, now=NOW)
    assert out["entry_gone"] == 1 and r.calls == [] and rs.resurfaced_rows(db.conn)[0]["unmarked_why"] == "entry_gone"


def test_dry_run_reports_without_writes(db):
    resurfaced(db, 101, 10, NOW - DAY)
    r = FakeArr()
    out = withdraw_resurfaced(cfg(), db, snap([(10, ["resurfaced"]), (12, ["resurfaced"])]), r, FakeArr(),
                              kids={("movie", 101)}, blocks=set(), dry_run=True, now=NOW)
    assert (out["withdrawn_kids"], out["orphans"]) == (1, 1) and r.calls == []
    assert rs.resurfaced_rows(db.conn, current_only=True)
