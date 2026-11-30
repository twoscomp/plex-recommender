"""T14 (tester pass): replay inputs that matter, and explain/render robustness across every shape."""

import json
import time

import pytest
from cycle_fixture import TODAY
from test_replay import cfg, recorded_run, _edit_inputs

from recommender.db import DB
from recommender.explain import explain, render, replay, replay_inputs
from recommender.lineage import ENGINE_SECTIONS


def _picks(d, run):
    return d.conn.execute("SELECT lane, media_type, tmdb_id FROM candidate WHERE run_id = ? AND outcome = 'picked'",
                          (run,)).fetchall()


def test_recommended_set_matters_in_replay(tmp_path):
    """Replay must use the recorded `recommended`, not an empty or fresh one: dropping it changes the picks."""
    d, run, _ = recorded_run(tmp_path)
    keys = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])["recommended"]
    assert keys, "fixture has a non-empty recommended set"
    assert replay(d, run).identical
    # a title that was excluded as already recommended is a recorded drop; forgetting the set must change something
    _edit_inputs(d, run, lambda i: i.update(recommended=[]))
    try:
        res = replay(d, run)
    except Exception as e:  # an archive miss is also a change (a new candidate needing a fetch)
        assert "archive" in str(e)
    else:
        assert not res.identical


def test_today_is_taken_from_the_run_input(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    _edit_inputs(d, run, lambda i: i.update(today="2031-01-01"))
    try:
        res = replay(d, run)
    except Exception as e:
        assert "archive" in str(e)
    else:
        assert not res.identical, "today didn't influence the replay"


def test_stored_non_engine_sections_are_ignored(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    row = d.conn.execute("SELECT config FROM run_input WHERE run_id = ?", (run,)).fetchone()
    stored = json.loads(row[0])
    stored.update(discord={"token_env": "X", "dm_allowlist": ["123"]}, console={"port": 1}, dry_run=False,
                  data_dir="/elsewhere", bogus_section={"a": 1})
    d.conn.execute("UPDATE run_input SET config = ? WHERE run_id = ?", (json.dumps(stored), run))
    d.conn.commit()
    c, *_ = replay_inputs(d, run)
    assert c.dry_run is True and str(c.data_dir) == str(tmp_path)
    assert c.discord.model_dump() == cfg().discord.model_dump()
    assert c.console.model_dump() == cfg().console.model_dump()
    assert replay(d, run).identical


def test_replay_with_some_lanes_missing_from_inputs(tmp_path):
    """A run recorded with only some lanes: replay compares just those (no spurious diff, no crash)."""
    d, run, _ = recorded_run(tmp_path)
    lanes = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])["lanes"]
    assert len(lanes) > 1
    assert set(replay(d, run).lanes) == set(lanes)


def test_explain_by_rec_id_when_rec_from_other_run(tmp_path):
    """explain(rec_id) uses the recommendation's own run, not whichever run holds candidate rows."""
    d, run, _ = recorded_run(tmp_path)
    p = d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = 'picked' LIMIT 1", (run,)).fetchone()
    later = d.start_run("run")
    rec = d.conn.execute(
        "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources, reason, features,"
        " added_at, status) VALUES (?, ?, ?, ?, ?, ?, 0.5, '[\"discover\"]', 'r', '{\"quality\": 0.5}', ?, 'added')",
        (later, p["lane"], p["media_type"], p["tmdb_id"], p["title"], p["year"], time.time())).lastrowid
    out = explain(d, rec_id=rec)
    assert out["run_id"] == later and out["rec_id"] == rec
    assert out["outcome"] == "picked" and isinstance(out["features"], list)
    json.dumps(out)
    assert "None" not in render(out)


def test_render_and_json_every_shape_no_none(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    shapes = []
    for outcome in ("picked", "ranked", "dropped"):
        c = d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = ? LIMIT 1", (run, outcome)).fetchone()
        if c:
            shapes.append(explain(d, run_id=run, media_type=c["media_type"], tmdb_id=c["tmdb_id"]))
    assert len(shapes) >= 2
    # unknown title, in a native run and in an unrecorded one
    shapes.append(explain(d, run_id=run, media_type="movie", tmdb_id=999999))
    d2 = DB(tmp_path / "other.db")
    r2 = d2.start_run("run")
    shapes.append(explain(d2, run_id=r2, media_type="movie", tmdb_id=5))
    for s in shapes:
        json.dumps(s)
        text = render(s)
        assert "None" not in text and text.strip(), (s.get("outcome"), text)


def test_explain_no_blank_fields_for_native_shapes(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    for c in d.conn.execute("SELECT * FROM candidate WHERE run_id = ?", (run,)).fetchall()[:60]:
        out = explain(d, run_id=run, media_type=c["media_type"], tmdb_id=c["tmdb_id"])
        for k in ("features", "seeds", "rank", "runners_up", "added", "rules", "multipliers"):
            assert out[k] not in ("", None, [], {}), (c["outcome"], k)


def test_engine_sections_all_fields_of_config_classified():
    from recommender.config import Config
    from recommender.lineage import NON_ENGINE_SECTIONS
    assert set(Config.model_fields) == set(ENGINE_SECTIONS) | set(NON_ENGINE_SECTIONS)
