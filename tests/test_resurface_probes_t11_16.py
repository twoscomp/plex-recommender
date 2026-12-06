"""resurface T11-T16 edge probes from the done-gate first pass. No network; the golden fixture is untouched."""

import json
import time

import pytest
from fastapi.testclient import TestClient
from test_digest import env  # noqa: F401 - fixture
from test_resurface_console import NOW, client, db_with_rows
from test_resurface_replay_explain import _resurfaced_rec, recorded

from recommender import explain
from recommender import resurface_store as rs
from recommender.db import DB
from recommender.reasons import pick_reason, requester_names, resurfaced_display_reason


# --- digest worst case with the real reason builder ------------------------------------------------------------
def test_digest_worst_case_real_reasons_two_resurfaced():
    from test_digest_render import MACHINE, MON, CLOSE, pick
    from recommender.feedback.digest_render import DigestContent, DigestPick, build_digest, text_length
    seeds = [{"title": "T" * 120, "weight": 1, "finished_by": ["P" * 40, "Q" * 40]}]
    reason = resurfaced_display_reason(["*_`~|<@1234567890>" * 8, "b", "c"], seeds, None)
    assert len(reason) <= 80
    lanes = ["movie", "movie", "movie", "tv", "tv", "anime_tv"]
    picks = [DigestPick(rec_id=10 ** 9 + i, lane=lanes[i], title="*" * 200, year=2026, score=1 - i / 10, reason=reason,
                        status="playable", plex=(MACHINE, "9" * 12), counts={"seen": 99, "want": 99, "not_for_me": 99})
             for i in range(6)]
    picks += [DigestPick(rec_id=10 ** 9 + 10 + i, lane=ln, title="*" * 200, year=2026, score=0, reason=reason,
                         status="playable", plex=(MACHINE, "9" * 12), counts={"seen": 99, "want": 99, "not_for_me": 99},
                         resurfaced=True) for i, ln in enumerate(("tv", "anime_movie"))]
    v = build_digest(DigestContent(digest_id=12, run_date=MON, scheduled=True, picks=picks, closes_on=CLOSE))
    assert v.total_children_count <= 27 and text_length(v) < 4000


# --- a resurfaced show through the digest and the why page --------------------------------------------------------
def tv_rows(tmp_path):
    d = DB(tmp_path / "engine.db")
    run = d.conn.execute("INSERT INTO run (started_at, finished_at, kind, status, run_trigger) VALUES (?, ?, 'run', 'ok',"
                         " 'schedule')", (NOW - 3600, NOW - 3000)).lastrowid
    rid = rs.record_pick(d.conn, rs.Pick(run_id=run, lane="tv", media_type="tv", tmdb_id=90, title="Old Show", score=0.5,
                                         reason="Highly rated Drama", features={}, arr_id=1, cycle_pos=0, lane_wanted="tv",
                                         source="request", marked_at=NOW - 10 * 86400, requested_by=[1, 2],
                                         plex_rating_key="88", plex_added_at=NOW - 300 * 86400))
    rs.record_run(d.conn, run_id=run, enabled=True, per_week=1, cycle_start=0, cycle_next=1, outcome="chosen", pool={})
    d.conn.commit()
    return d, run, rid


def test_tv_resurfaced_why_page(tmp_path):
    d, run, rid = tv_rows(tmp_path)
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, source) VALUES (1, 'Sam', 'seerr')")
    d.conn.commit()
    r = client(tmp_path, d).get(f"/picks/{rid}")
    assert r.status_code == 200 and "Already on Plex" in r.text and "Old Show" in r.text
    assert "requested by Sam" in r.text



def test_tv_resurfaced_through_digest_service(env_tv):
    env, rid = env_tv
    from test_digest import digest_rows, run_pass
    from recommender.feedback.digest_render import build_digest
    run_pass(env.service())
    c = env.service().content(digest_rows(env.d)[0]["id"])
    tv = [p for p in c.picks if p.resurfaced]
    assert len(tv) == 1 and tv[0].lane == "tv"
    build_digest(c)


@pytest.fixture
def env_tv(env):
    from test_digest import add_run
    run = add_run(env.d, picks=1)
    rid = rs.record_pick(env.d.conn, rs.Pick(run_id=run, lane="tv", media_type="tv", tmdb_id=779, title="Old Show", score=0.1,
                                             reason="r", features={}, arr_id=1, cycle_pos=0, lane_wanted="tv",
                                             source="other", marked_at=1.0, plex_rating_key="55"))
    env.d.conn.commit()
    return env, rid


# --- requester_names with unknown ids ---------------------------------------------------------------------------------
def test_requester_names_unknown_ids(tmp_path):
    d, run, rid = db_with_rows(tmp_path)                     # requested_by = [424242], no identity row
    assert requester_names(d, rid) == []
    assert requester_names(d, 999999) == []                  # no pick row
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, source) VALUES (1, 'Sam', 'seerr')")
    d.conn.execute("UPDATE resurface_pick SET requested_by = ? WHERE rec_id = ?", (json.dumps([555, 1, 556]), rid))
    d.conn.commit()
    assert requester_names(d, rid) == ["Sam"]
    d.conn.execute("UPDATE resurface_pick SET requested_by = NULL WHERE rec_id = ?", (rid,))
    d.conn.commit()
    assert requester_names(d, rid) == []
    assert not pick_reason(d, rid).startswith("Requested by")


# --- record_resurface_baseline: TV and the S1 half rule --------------------------------------------------------------
def _tv_baseline(tmp_path, s1_total, eps, users=("u",)):
    from recommender.console.metrics import RESURFACE_BASELINE_KEY
    from recommender.lineage import record_resurface_baseline
    d = DB(tmp_path / "e.db")
    t0 = NOW - 200 * 86400
    r1 = d.conn.execute("INSERT INTO run (started_at, kind, status, run_trigger) VALUES (?, 'run', 'ok', 'schedule')",
                        (t0,)).lastrowid
    rs.record_candidates(d.conn, r1, [rs.CandidateRow(lane="tv", media_type="tv", tmdb_id=7, outcome="eligible", source="pmm")])
    d.conn.commit()
    plays = [{"media_type": "tv", "tmdb_id": 7, "season": 1, "user": u, "episode_key": f"e{i}", "percent_complete": 90,
              "date": t0 + 86400 * 3} for u in users for i in range(eps)]
    snap = {"plays": plays, "sonarr": [{"tmdb_id": 7, "s1_total": s1_total}]}
    assert record_resurface_baseline(d, snap, window_days=60, now=NOW) is None
    return json.loads(d.conn.execute("SELECT value FROM kv WHERE key = ?", (RESURFACE_BASELINE_KEY,)).fetchone()[0])


@pytest.mark.parametrize("total,eps,hit", [(8, 4, 1), (8, 3, 0), (7, 3, 1), (7, 2, 0), (None, 1, 1), (1, 1, 1)])
def test_baseline_tv_s1_half_rule(tmp_path, total, eps, hit):
    v = _tv_baseline(tmp_path, total, eps)
    assert (v["resolved"], v["converted"]) == (1, hit) and v["movies_resolved"] == 0 and v["movies_pct"] is None


def test_baseline_tv_half_rule_is_per_viewer(tmp_path):
    # two viewers with 2 episodes each do not add up to half of 8
    assert _tv_baseline(tmp_path, 8, 2, users=("a", "b"))["converted"] == 0


def test_baseline_tv_low_percent_and_other_season_ignored(tmp_path):
    from recommender.console.metrics import RESURFACE_BASELINE_KEY
    from recommender.lineage import record_resurface_baseline
    d = DB(tmp_path / "e.db")
    t0 = NOW - 200 * 86400
    r1 = d.conn.execute("INSERT INTO run (started_at, kind, status, run_trigger) VALUES (?, 'run', 'ok', 'schedule')",
                        (t0,)).lastrowid
    rs.record_candidates(d.conn, r1, [rs.CandidateRow(lane="tv", media_type="tv", tmdb_id=7, outcome="eligible", source="pmm")])
    d.conn.commit()
    plays = [{"media_type": "tv", "tmdb_id": 7, "season": 1, "user": "u", "episode_key": f"e{i}", "percent_complete": 20,
              "date": t0 + 86400} for i in range(4)]
    plays += [{"media_type": "tv", "tmdb_id": 7, "season": 2, "user": "u", "episode_key": f"s{i}", "percent_complete": 90,
               "date": t0 + 86400} for i in range(4)]
    record_resurface_baseline(d, {"plays": plays, "sonarr": [{"tmdb_id": 7, "s1_total": 8}]}, window_days=60, now=NOW)
    v = json.loads(d.conn.execute("SELECT value FROM kv WHERE key = ?", (RESURFACE_BASELINE_KEY,)).fetchone()[0])
    assert (v["resolved"], v["converted"]) == (1, 0)


# --- scoreboard with only resurfaced rows -----------------------------------------------------------------------------
def test_scoreboard_only_resurfaced_rows(tmp_path):
    from recommender.console.metrics import scoreboard_context
    d, run, rid = db_with_rows(tmp_path)
    d.conn.execute("DELETE FROM recommendation WHERE kind = 'new'")
    d.conn.commit()
    ctx = scoreboard_context(d, now=NOW, window_days=60, disk_alert_tb=10)
    rows = {(r["kind"], r["name"]): r for r in ctx["rows"]}
    ov = rows.get(("overall", "All picks"))
    assert ov is None or (ov["converted"] == 0 and ov["pending"] + ov["not_converted"] + ov["seen"] == 0)
    assert rows[("resurfaced", "Already on Plex (resurfaced)")]["converted"] == 1
    r = client(tmp_path, d).get("/scoreboard")
    assert r.status_code == 200 and "Already on Plex (resurfaced)" in r.text


# --- picks filter with a bad kind -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("bad", ["bogus", "NEW", "", "new' OR 1=1 --", "resurfaced%00", "a" * 500])
def test_picks_bad_kind_value(tmp_path, bad):
    d, run, rid = db_with_rows(tmp_path)
    r = client(tmp_path, d).get("/picks", params={"kind": bad})
    assert r.status_code == 200 and "Old Film" in r.text and "New Film" in r.text


# --- replay: archive lacks a TMDB body for an on-server title ---------------------------------------------------------------
def test_replay_archive_missing_tmdb_body_is_unavailable(tmp_path):
    d, run, res = recorded(tmp_path)
    e = res.selected.choices[0].eligible
    keys = [k for (k,) in d.conn.execute("SELECT key FROM run_response WHERE run_id = ?", (run,))]
    hit = [k for k in keys if f"/{e.media_type}/{e.tmdb_id}" in k or f"/movie/{e.tmdb_id}" in k or f"/tv/{e.tmdb_id}" in k]
    assert hit, "the archive should hold a body for the chosen title"
    d.conn.execute("DELETE FROM run_response WHERE run_id = ? AND key IN (%s)" % ",".join("?" * len(hit)), (run, *hit))
    d.conn.commit()
    with pytest.raises(explain.ReplayUnavailable):
        explain.replay(d, run)


def test_replay_archive_empty_is_unavailable(tmp_path):
    d, run, res = recorded(tmp_path)
    d.conn.execute("DELETE FROM run_response WHERE run_id = ?", (run,))
    d.conn.commit()
    with pytest.raises(explain.ReplayUnavailable):
        explain.replay(d, run)


# --- explain: resurfaced title with no resurface_pick row ---------------------------------------------------------------
def test_explain_resurfaced_missing_pick_row(tmp_path):
    d, run, res = recorded(tmp_path)
    rid = _resurfaced_rec(d, run, res)
    d.conn.execute("DELETE FROM resurface_pick WHERE rec_id = ?", (rid,))
    d.conn.commit()
    x = explain.explain(d, rec_id=rid)
    assert set(x) == set(explain.KEYS) and x["outcome"] == "resurfaced"
    r = x["resurface"]
    assert r["source"] == "not recorded" and r["requested_by"] == [] and r["days_on_server"] == "not recorded"
    assert r["maintainerr"] == "not recorded" and r["library_wanted"] == "not recorded"


def test_why_page_resurfaced_missing_pick_row(tmp_path):
    d, run, rid = db_with_rows(tmp_path)
    d.conn.execute("DELETE FROM resurface_pick WHERE rec_id = ?", (rid,))
    d.conn.commit()
    r = client(tmp_path, d).get(f"/picks/{rid}")
    assert r.status_code == 200 and "Already on Plex" in r.text
