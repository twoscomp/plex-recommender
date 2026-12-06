"""resurface T8: marking. A fake Arr that allows only GET, tag creation and the editor PUT; no network."""

import pytest
from resurface_world import ctx

from recommender import resurface_store as rs
from recommender.act import mark_resurfaced
from recommender.clients.base import ApiError
from recommender.db import DB
from recommender.feedback.store import FeedbackStore
from recommender.resurface import Choice, Eligible, Outcome


class FakeArr:
    def __init__(self, entry, *, fail_on=None, mutate=None, tags=None):
        self.entry, self.fail_on, self.mutate = dict(entry), fail_on, mutate
        self.labels = dict(tags or {1: "pmm"})
        self.writes = []

    def tags(self):
        return dict(self.labels)

    def tag_id(self, label, create=True):
        if self.fail_on == "tag":
            raise ApiError("tag", status=500)
        for k, v in self.labels.items():
            if v == label:
                return k
        nid = max(self.labels, default=0) + 1
        self.labels[nid] = label
        self.writes.append(("POST", "/api/v3/tag", {"label": label}))
        return nid

    def _get(self, i):
        if self.fail_on == "get":
            raise ApiError("get", status=503)
        return dict(self.entry, tags=list(self.entry.get("tags", [])))

    movie = one = _get

    def edit_tags(self, ids, tag_ids, apply):
        self.writes.append(("PUT", "editor", {"ids": ids, "tags": tag_ids, "applyTags": apply}))
        self.entry["tags"] = sorted(set(self.entry.get("tags", [])) | set(tag_ids))
        if self.mutate:
            self.mutate(self.entry)

    def __getattr__(self, name):                      # add, update, search_series, ...: never allowed
        raise AssertionError(f"resurfacing must not call {name}")


MOVIE = {"id": 10, "tmdbId": 101, "hasFile": True, "monitored": False, "qualityProfileId": 4, "path": "/m/x", "tags": [1]}
SHOW = {"id": 20, "tmdbId": 201, "tvdbId": 9201, "monitored": True, "qualityProfileId": 6, "path": "/tv/x", "tags": [],
        "seasons": [{"seasonNumber": 1, "monitored": True, "statistics": {"episodeFileCount": 8, "totalEpisodeCount": 8}}]}


def outcome(mt="movie"):
    e = Eligible(lane="movie" if mt == "movie" else "tv", media_type=mt, tmdb_id=101 if mt == "movie" else 201,
                 title="Invented", year=2010, rating_keys=["1001", "4101"], added_at=5.0, arr_id=10 if mt == "movie" else 20,
                 source="request", requesters=[7001, 7002], maintainerr="kept_label", tvdb_id=9201 if mt == "tv" else None)
    s = type("S", (), {"score": 0.8, "reason": "Because someone watched X", "features": {"q": 1.0}})()
    return Outcome("chosen", 0, 1, choices=[Choice(e, s, lane_wanted="movie", cycle_pos=0)])


@pytest.fixture
def store(tmp_path):
    fs = FeedbackStore(DB(tmp_path / "e.db"))
    fs.run = fs.write_now(lambda c: c.execute("INSERT INTO run (started_at, kind, status, run_trigger) VALUES (1, 'run',"
                                              " 'running', 'schedule')").lastrowid)
    return fs


def mark(store, radarr=None, sonarr=None, mt="movie"):
    return mark_resurfaced(ctx().cfg, outcome(mt), radarr or FakeArr(MOVIE), sonarr or FakeArr(SHOW), store,
                           store.run, now=500.0)


def test_editor_put_tags_only(store):
    r = FakeArr(MOVIE)
    res, = mark(store, radarr=r)
    assert res["outcome"] == "marked"
    puts = [w for w in r.writes if w[0] == "PUT"]
    assert puts == [("PUT", "editor", {"ids": [10], "tags": [2], "applyTags": "add"})]
    assert r.labels[2] == "resurfaced"


def test_no_add_no_search_no_monitor(store):
    s = FakeArr(SHOW)
    res, = mark(store, sonarr=s, mt="tv")                       # __getattr__ fails on anything else
    assert res["outcome"] == "marked" and {w[0] for w in s.writes} <= {"POST", "PUT"}


@pytest.mark.parametrize("entry,reason", [({**MOVIE, "tmdbId": 999}, "entry_gone"), ({**MOVIE, "hasFile": False}, "no_file"),
                                          ({**MOVIE, "tags": [1, 5]}, "tagged")])
def test_recheck_entry_gone_or_no_file_or_tagged(store, entry, reason):
    r = FakeArr(entry, tags={1: "pmm", 5: "recommended-past"})
    res, = mark(store, radarr=r)
    assert (res["outcome"], res["reason"]) == ("mark_failed", reason) and r.writes == []
    assert store.db.conn.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0] == 0


def test_show_with_incomplete_season1_not_marked(store):
    show = {**SHOW, "seasons": [{"seasonNumber": 1, "statistics": {"episodeFileCount": 7, "totalEpisodeCount": 8}}]}
    res, = mark(store, sonarr=FakeArr(show), mt="tv")
    assert res["reason"] == "no_file"


def test_post_check_diff_reported(store, caplog):
    r = FakeArr(MOVIE, mutate=lambda e: e.update(monitored=True))
    res, = mark(store, radarr=r)
    assert res["outcome"] == "marked" and res["diff"] == ["monitored"]
    assert "changed more than its tags" in caplog.text


@pytest.mark.parametrize("fail_on", ["get", "tag"])
def test_mark_failure_not_recorded_stays_eligible(store, fail_on):
    res, = mark(store, radarr=FakeArr(MOVIE, fail_on=fail_on))
    assert res["outcome"] == "mark_failed" and res["reason"].startswith("api_error:")
    assert store.db.recommended_keys() == set()


def test_db_write_after_arr(store, monkeypatch):
    order = []
    r = FakeArr(MOVIE)
    real_edit, real_rec = r.edit_tags, rs.record_pick
    r.edit_tags = lambda *a: (order.append("arr"), real_edit(*a))[1]
    monkeypatch.setattr(rs, "record_pick", lambda c, p: (order.append("db"), real_rec(c, p))[1])
    mark(store, radarr=r)
    assert order == ["arr", "db"]


def test_db_failure_after_tag_is_reported(store, monkeypatch):
    def boom(c, p):
        raise RuntimeError("disk")
    monkeypatch.setattr(rs, "record_pick", boom)
    res, = mark(store)
    assert (res["outcome"], res["reason"]) == ("mark_failed", "db:RuntimeError")


def test_never_tagged_recommended(store):
    r = FakeArr(MOVIE)
    mark(store, radarr=r)
    assert "recommended" not in r.labels.values()


def test_recorded_row(store):
    res, = mark(store)
    row = rs.resurfaced_rows(store.db.conn)[0]
    assert (row["kind"], row["status"], row["imported_at"], row["arr_id"]) == ("resurfaced", "imported", 500.0, 10)
    assert (row["plex_rating_key"], row["maintainerr"], row["requested_by"]) == ("1001", "kept_label", "[7001, 7002]")
    assert res["rec_id"] == row["id"]
