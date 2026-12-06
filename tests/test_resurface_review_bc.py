"""resurface T5-T10 review fixes: withdrawal transactions and scope, rotation after failures and wraps, marking
edge cases, the real Arr client's editor body, kids by Plex key, cmd_dry_run, and the Kuma suffix."""

import json
from types import SimpleNamespace

import httpx
import pytest
from resurface_world import SECTIONS, DictTmdb, clone, ctx, world
from test_resurface_lifecycle import NOW, FakeArr, cfg, db, resurfaced, snap  # noqa: F401
from test_resurface_mark import MOVIE, outcome
from test_resurface_mark import FakeArr as MarkArr

from recommender import resurface_store as rs
from recommender.act import mark_resurfaced
from recommender.clients.arr import Radarr
from recommender.clients.base import ApiError
from recommender.db import DB
from recommender.feedback.store import FeedbackStore
from recommender.lifecycle import rotate, withdraw_resurfaced
from recommender.resurface import Choice, Outcome, eligible


class BadArr(FakeArr):
    def edit_tags(self, ids, tags, apply):
        raise ApiError("radarr: PUT editor: HTTP 503: body", status=503)


def test_withdrawal_failure_leaves_no_open_transaction(db):  # noqa: F811
    resurfaced(db, 101, 10, NOW - DAY if (DAY := 86400) else 0)
    resurfaced(db, 102, 11, NOW - 86400)                   # entry gone (no Arr call), and 101 is kids
    out = withdraw_resurfaced(cfg(), db, snap([(10, ["resurfaced"])]), BadArr(), FakeArr(), kids={("movie", 101)},
                              blocks=set(), dry_run=False, now=NOW)
    assert not db.conn.in_transaction and out["error"] == "radarr:503"
    by = {r["tmdb_id"]: r["unmarked_why"] for r in rs.resurfaced_rows(db.conn)}
    assert by == {101: None, 102: "entry_gone"}            # the failed app's move isn't recorded; the gone one is


def test_no_orphan_alarm_after_rotation(db):  # noqa: F811
    rid = resurfaced(db, 101, 10, NOW - 9 * 86400)
    rs.mark_unmarked(db.conn, rid, NOW, "rotation")
    db.conn.commit()
    r = FakeArr()
    out = withdraw_resurfaced(cfg(), db, snap([(10, ["resurfaced"])]), r, FakeArr(), kids=set(), blocks=set(),
                              dry_run=False, now=NOW)
    assert out["orphans"] == 0 and r.calls == []


def test_kids_by_plex_key_withdraws(db):  # noqa: F811
    rid = resurfaced(db, 101, 10, NOW - 86400)
    db.conn.execute("UPDATE resurface_pick SET plex_rating_key = '1001' WHERE rec_id = ?", (rid,))
    db.conn.commit()
    out = withdraw_resurfaced(cfg(), db, snap([(10, ["resurfaced"])]), FakeArr(), FakeArr(), kids=set(), blocks=set(),
                              dry_run=False, now=NOW, kids_rating_keys={"1001"})
    assert out["withdrawn_kids"] == 1


def test_rotate_resurfaced_swap_failure_does_not_raise_and_keeps_unmarked_open(db):  # noqa: F811
    rid = resurfaced(db, 3, 12, NOW - 9 * 86400)
    for i in range(2):
        db.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                        " added_at, arr_id, imported_at, status) VALUES (1, 'movie', 'movie', ?, 'n', 0.5, '[]', '{}', ?, ?, ?,"
                        " 'imported')", (50 + i, NOW, 10 + i, NOW - i * 86400))
    db.conn.commit()
    out = rotate(cfg(2), db, snap([(10, ["recommended"]), (11, ["recommended"]), (12, ["resurfaced"])]), BadArr(),
                 FakeArr(), dry_run=False, now=NOW)
    assert out["resurfaced_rotation_error"] == "radarr:503"
    assert rs.resurfaced_rows(db.conn)[0]["unmarked_at"] is None and not db.conn.in_transaction


def test_unresolved_kids_label_still_drops_by_plex_key():
    s = world()
    s["library"]["tv"][0]["tmdb_id"] = None                 # Plex knows the show by TVDB only; its label didn't resolve
    s["kids"] = {"keys": [], "unresolved": 1, "rating_keys": ["2001"]}
    p = eligible(s, ctx(), DictTmdb(), SECTIONS)
    assert dict(p.counts["tv"]["drops"]) == {"kids": 1}


def test_duplicate_requests_name_the_person_once():
    s = world()
    s["requests"].append({"tmdb_id": 101, "media_type": "movie", "status": 2, "created_at": "2026-03-01", "plex_id": 7001})
    e = next(x for x in eligible(s, ctx(), DictTmdb(), SECTIONS).by_lane["movie"] if x.tmdb_id == 101)
    assert e.requesters == [7001, 7002]


# --- rotation after marking ---------------------------------------------------------------------------------
def _two(slots):
    base = outcome().choices[0]
    chs = [Choice(SimpleNamespace(**{**base.eligible.__dict__, "tmdb_id": t, "key": ("movie", t)}), base.scored,
                  lane_wanted="movie", cycle_pos=pos) for t, pos in slots]
    return chs


@pytest.mark.parametrize("marked,want_next", [({1, 2}, 1), ({1}, 0), ({2}, 6), (set(), 6)])
def test_cycle_next_after_wrap_and_failures(tmp_path, monkeypatch, marked, want_next):
    """start 6, per_week 2: choices at positions 6 then 0; rotation said next = 1."""
    from recommender import resurface_run as rzr
    store = FeedbackStore(DB(tmp_path / "e.db"))
    run = store.write_now(lambda c: c.execute("INSERT INTO run (started_at, kind, status, run_trigger) VALUES"
                                              " (1, 'run', 'running', 'schedule')").lastrowid)
    o = Outcome("chosen", 6, 1, choices=_two([(1, 6), (2, 0)]))
    monkeypatch.setattr("recommender.act.mark_resurfaced", lambda cfg_, o_, r, s, st, rid, now=None: [
        {"key": ch.key, "title": "t", "outcome": "marked" if ch.key[1] in marked else "mark_failed",
         "reason": None if ch.key[1] in marked else "entry_gone", "diff": None, "rec_id": None} for ch in o_.choices])
    c = ctx(cfg=__import__("resurface_world").cfg(enabled=True, per_week=2)).cfg
    rzr.finish(c, store.db, store, run, rzr.Result("chosen", selected=o), live=True)
    assert rs.cycle_start(store.db.conn) == (want_next if marked else 0)   # all failed: nothing advances


def test_dry_run_never_advances_rotation(tmp_path):
    store = FeedbackStore(DB(tmp_path / "e.db"))
    run = store.write_now(lambda c: c.execute("INSERT INTO run (started_at, kind, status) VALUES (1, 'dry-run', 'ok')").lastrowid)
    store.write_now(lambda c: rs.record_run(c, run_id=run, enabled=True, per_week=1, cycle_start=0, cycle_next=3,
                                            outcome="chosen", pool={}))
    assert rs.cycle_start(store.db.conn) == 0


# --- marking edge cases ------------------------------------------------------------------------------------
@pytest.fixture
def store(tmp_path):
    fs = FeedbackStore(DB(tmp_path / "e.db"))
    fs.run = fs.write_now(lambda c: c.execute("INSERT INTO run (started_at, kind, status, run_trigger) VALUES (1, 'run',"
                                              " 'running', 'schedule')").lastrowid)
    return fs


def test_first_get_404_is_entry_gone(store):
    r = MarkArr(MOVIE)
    r._get = None

    def gone(i):
        raise ApiError("x", status=404)
    r.movie = gone
    res, = mark_resurfaced(ctx().cfg, outcome(), r, MarkArr(MOVIE), store, store.run, now=1.0)
    assert res["reason"] == "entry_gone"


def test_readback_failure_after_tag_is_recorded_with_note(store):
    r = MarkArr(MOVIE)
    calls = {"n": 0}
    real = r._get

    def flaky(i):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ApiError("x", status=503)
        return real(i)
    r.movie = flaky
    res, = mark_resurfaced(ctx().cfg, outcome(), r, MarkArr(MOVIE), store, store.run, now=1.0)
    assert (res["outcome"], res["diff"]) == ("marked", ["post_check_unavailable"])


def test_unexpected_shape_isolated_per_title(store):
    r = MarkArr(MOVIE)
    r.movie = lambda i: ["not", "a", "dict"]
    res, = mark_resurfaced(ctx().cfg, outcome(), r, MarkArr(MOVIE), store, store.run, now=1.0)
    assert res["outcome"] == "mark_failed" and res["reason"].startswith("shape:")


def test_real_radarr_client_editor_body_only(store):
    """Through the real client: the only write is PUT /api/v3/movie/editor with exactly the three fields."""
    writes = []
    entry = {**MOVIE, "tags": []}

    def handler(req):
        p = req.url.path
        if req.method == "GET" and p == "/api/v3/movie/10":
            return httpx.Response(200, json=entry)
        if req.method == "GET" and p == "/api/v3/tag":
            return httpx.Response(200, json=[{"id": 7, "label": "resurfaced"}])
        if req.method == "PUT" and p == "/api/v3/movie/editor":
            body = json.loads(req.content)
            writes.append(body)
            entry["tags"] = sorted(set(entry["tags"]) | set(body["tags"]))
            return httpx.Response(202, json={})
        raise AssertionError(f"unexpected {req.method} {p}")
    radarr = Radarr("http://r", "k", transport=httpx.MockTransport(handler), retries=0)
    res, = mark_resurfaced(ctx().cfg, outcome(), radarr, None, store, store.run, now=1.0)
    assert res["outcome"] == "marked" and writes == [{"movieIds": [10], "tags": [7], "applyTags": "add"}]


# --- cmd_dry_run --------------------------------------------------------------------------------------------
def test_cmd_dry_run_shows_and_records_resurfaced(tmp_path, monkeypatch):
    from test_lineage import cycle
    from recommender import cli
    from resurface_world import cfg as rcfg
    c = rcfg(enabled=True)
    c.data_dir = tmp_path
    d = DB(tmp_path / "engine.db")
    s = world() | {"collected_at": "2026-12-07T16:00:00+00:00", "exclusions": {"movie": [], "tv_tvdb": []}}
    snap_run = d.start_run("collect")
    d.save_snapshot(snap_run, s)
    tm = DictTmdb()
    tm.recorder = None
    monkeypatch.setattr(cli, "_setup", lambda args: (c, d, SimpleNamespace(tmdb=tm, radarr=None, sonarr=None)))
    monkeypatch.setattr(cli, "run_cycle", lambda *a, **k: cycle())
    monkeypatch.setattr(cli.Secrets, "from_env", classmethod(lambda cls: SimpleNamespace(litellm_api_key="")))
    cli.cmd_dry_run(SimpleNamespace(snapshot=snap_run, fresh=False, no_llm=True))
    row = d.conn.execute("SELECT outcome FROM resurface_run").fetchone()
    assert row[0] == "chosen" and d.recommended_keys() == set()
    report = sorted((tmp_path / "reports").glob("dry-run-*.md"))[-1].read_text()
    assert "## Resurfaced" in report and "Movies: 5 eligible of 5" in report


# --- re-check minors -----------------------------------------------------------------------------------------
def test_kuma_suffix_on_resurfaced_rotation_error():
    from recommender import cli
    assert cli._rules_suffix({"lifecycle": {"resurfaced_rotation_error": "radarr:503"}}) == "; resurfacing failed"


def test_readback_unavailable_report_wording():
    from recommender import resurface_run as rzr
    res = rzr.Result("chosen", selected=outcome(), marks=[{"title": "T", "diff": ["post_check_unavailable"]}])
    text = "\n".join(rzr.report_lines(res, enabled=True, live=True, now=1.0))
    assert "the check that nothing else changed couldn't run" in text and "changed more than its tags" not in text


def test_shape_error_after_tag_is_recorded(store):
    r = MarkArr(MOVIE)
    calls = {"n": 0}
    real = r._get

    def odd(i):
        calls["n"] += 1
        return real(i) if calls["n"] == 1 else ["not", "a", "dict"]
    r.movie = odd
    res, = mark_resurfaced(ctx().cfg, outcome(), r, MarkArr(MOVIE), store, store.run, now=1.0)
    assert (res["outcome"], res["diff"]) == ("marked", ["post_check_unavailable"])


def test_kids_label_in_other_section_withdraws(db):  # noqa: F811
    resurfaced(db, 101, 10, NOW - 86400)
    s = snap([(10, ["resurfaced"])])
    s["library"] = {"anime_movies": [{"rating_key": "4101", "tmdb_id": 101}]}
    out = withdraw_resurfaced(cfg(), db, s, FakeArr(), FakeArr(), kids=set(), blocks=set(), dry_run=False, now=NOW,
                              kids_rating_keys={"4101"})
    assert out["withdrawn_kids"] == 1
