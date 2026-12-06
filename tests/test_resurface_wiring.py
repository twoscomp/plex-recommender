"""resurface T10: wiring into run_once (switch, shadow, dry runs, failures, top-off). Every service is faked."""

import json
from types import SimpleNamespace

import pytest
from resurface_world import SECTIONS, DictTmdb, world
from test_lineage import cycle
from test_resurface_mark import MOVIE, SHOW, FakeArr

from recommender import act, cli, lifecycle
from recommender import resurface_run as rzr
from recommender.config import Config
from recommender.db import DB


def config(tmp_path, **resurface):
    c = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                               "plex_sections": SECTIONS, "resurface": resurface})
    c.data_dir = tmp_path
    return c


def env(tmp_path, monkeypatch, snap=None, radarr_entry=None, **resurface):
    c = config(tmp_path, **resurface)
    d = DB(tmp_path / "engine.db")
    s = snap or world()
    s.setdefault("collected_at", "2026-12-07T16:00:00+00:00")
    s.setdefault("exclusions", {"movie": [], "tv_tvdb": []})
    monkeypatch.setattr(cli, "collect", lambda cfg_, clients, db, **kw: s)
    monkeypatch.setattr(act, "preflight", lambda *a: {})
    monkeypatch.setattr(act, "add_picks", lambda *a: [])
    monkeypatch.setattr(lifecycle, "update", lambda *a, **k: {})
    monkeypatch.setattr(cli, "run_cycle", lambda *a, **k: cycle())
    tm = DictTmdb()
    tm.recorder = None
    radarr = FakeArr({**MOVIE, "id": 10, "tmdbId": 101, "tags": []} if radarr_entry is None else radarr_entry)
    clients = SimpleNamespace(radarr=radarr, sonarr=FakeArr(SHOW), tmdb=tm)
    return c, d, clients, SimpleNamespace(litellm_api_key="")


def rrow(d):
    return d.conn.execute("SELECT * FROM resurface_run ORDER BY run_id DESC LIMIT 1").fetchone()


def test_dry_run_records_choice_writes_nothing_else(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=True)
    s = cli.run_once(c, d, cl, sec, dry_run=True, no_llm=True, trigger="schedule")
    assert s["resurface"]["outcome"] == "chosen" and rrow(d)["outcome"] == "chosen"
    assert cl.radarr.writes == [] and d.recommended_keys() == set()
    assert d.conn.execute("SELECT COUNT(*) FROM resurface_candidate").fetchone()[0] == 8
    assert "## Resurfaced" in open(s["report"]).read() and "(dry run: nothing marked)" in open(s["report"]).read()


def test_switch_off_is_shadow_and_never_moves_rotation(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=False)
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert s["resurface"]["outcome"] == "shadow" and cl.radarr.writes == []
    assert "switch off: would have resurfaced" in open(s["report"]).read()
    from recommender import resurface_store as rs
    assert rs.cycle_start(d.conn) == 0


def test_switch_on_marks_and_advances(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=True)
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert s["resurface"]["outcome"] == "chosen" and s["resurface"]["marks"][0]["outcome"] == "marked"
    row = d.conn.execute("SELECT kind, tmdb_id FROM recommendation").fetchone()
    assert tuple(row) == ("resurfaced", 101)
    from recommender import resurface_store as rs
    assert rrow(d)["outcome"] == "chosen" and rs.cycle_start(d.conn) == 1


def test_mark_failure_reported_run_ok(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, radarr_entry={**MOVIE, "tmdbId": 999}, enabled=True)
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="manual")
    assert s["resurface"]["outcome"] == "mark_failed" and rrow(d)["detail"] == "entry_gone"
    assert d.conn.execute("SELECT status FROM run ORDER BY id DESC LIMIT 1").fetchone()[0] == "ok"
    assert cli._rules_suffix(s).endswith("; resurfacing failed")
    from recommender import resurface_store as rs
    assert rs.cycle_start(d.conn) == 0                       # a failed week keeps its library's turn


def test_selection_exception_is_an_outcome(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=True)

    def boom(*a, **k):
        raise RuntimeError("bad")
    monkeypatch.setattr(rzr.rz, "select", boom)
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert (s["resurface"]["outcome"], s["resurface"]["detail"]) == ("failed", "RuntimeError")
    assert cli._rules_suffix(s) == "; resurfacing failed"


def test_topoff_never_resurfaces(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=True)
    seen = {}
    monkeypatch.setattr(cli, "collect", lambda cfg_, clients, db, **kw: seen.update(kw) or world() | {
        "collected_at": "2026-12-07T16:00:00+00:00", "exclusions": {"movie": [], "tv_tvdb": []}})
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="topoff")
    assert s["resurface"] is None and seen == {"resurface": False} and rrow(d) is None


def test_per_week_0_computes_nothing(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, per_week=0)
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert s["resurface"] is None and rrow(d) is None


def test_blocks_unknown_resurfaces_nothing(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=True)

    def bad_rules(*a, **k):
        raise RuntimeError("rules")
    monkeypatch.setattr(cli, "load_pick_rules", bad_rules)
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert s["resurface"]["outcome"] == "blocks_unknown" and cl.radarr.writes == []


def test_inputs_missing_reported(tmp_path, monkeypatch):
    snap = world()
    snap.pop("collections")
    c, d, cl, sec = env(tmp_path, monkeypatch, snap=snap, enabled=True)
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert s["resurface"]["outcome"] == "inputs_missing"
    assert "inputs missing" in open(s["report"]).read()


def test_failure_detail_never_carries_the_message(tmp_path, monkeypatch):
    from recommender.clients.base import ApiError
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=True)

    def fail(i):
        raise ApiError("radarr: GET /x: HTTP 500: SECRET BODY", status=500)
    cl.radarr.movie = fail
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert "SECRET" not in json.dumps(s["resurface"]) and "SECRET" not in open(s["report"]).read()
    assert rrow(d)["detail"] == "api_error:500"


def test_withdraw_runs_whatever_the_switch_when_titles_are_resurfaced(tmp_path, monkeypatch):
    """R1.6/R7.3 (review): "off" only stops new resurfaced titles; withdrawal still runs on every run."""
    calls = []
    monkeypatch.setattr(lifecycle, "withdraw_resurfaced", lambda *a, **k: calls.append(k) or {"orphans": 0})
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=False)
    cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert calls == []                                   # nothing resurfaced, no tag anywhere: nothing to do
    from recommender import resurface_store as rs
    rs.record_pick(d.conn, rs.Pick(run_id=1, lane="movie", media_type="movie", tmdb_id=900, title="x", score=0.1,
                                   reason=None, features={}, arr_id=99, cycle_pos=0, lane_wanted="movie", source="other",
                                   marked_at=1.0))
    d.conn.commit()
    for trig in ("schedule", "topoff"):
        cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger=trig)
    (tmp_path / "p").mkdir()
    c2, d2, cl2, sec2 = env(tmp_path / "p", monkeypatch, per_week=0)
    rs.record_pick(d2.conn, rs.Pick(run_id=1, lane="movie", media_type="movie", tmdb_id=901, title="y", score=0.1,
                                    reason=None, features={}, arr_id=98, cycle_pos=0, lane_wanted="movie",
                                    source="other", marked_at=1.0))
    d2.conn.commit()
    cli.run_once(c2, d2, cl2, sec2, dry_run=False, no_llm=True, trigger="schedule")
    assert len(calls) == 3 and calls[0]["kids"] == set() and calls[0]["blocks"] == set()
    assert calls[0]["kids_rating_keys"] == set()
