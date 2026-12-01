"""T14: `replay` reproduces a recorded run from snapshot + run_input + archive, offline (M2.3)."""

import json

import pytest
from cycle_fixture import TODAY, fixture_transport, llm_suggestions, recommended, snapshot

from recommender import archive, cli
from recommender.archive import Recorder
from recommender.clients.tmdb import Tmdb
from recommender.config import Config
from recommender.db import DB
from recommender.explain import ReplayUnavailable, replay
from recommender.lineage import persist_cycle, record_lineage
from recommender.pipeline import run_cycle

URLS = {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}


def cfg(**over):
    return Config.model_validate({"urls": URLS, **over})


def recorded_run(tmp_path, c=None, *, kind="run"):
    """A live-like run: snapshot stored, cycle through a real Tmdb over HTTP, lineage + archive saved."""
    c = c or cfg()
    d = DB(tmp_path / "engine.db")
    snap_run = d.start_run("collect")
    d.save_snapshot(snap_run, snapshot())
    run = d.start_run(kind)
    tmdb = Tmdb("secret-key", d, transport=fixture_transport([]), retries=0)
    rec = Recorder()
    tmdb.recorder = rec
    live = run_cycle(c, snapshot(), tmdb, d, None, today=TODAY, recommended=recommended(),
                     llm_suggestions=llm_suggestions())
    tmdb.recorder = None
    persist_cycle(d, run, live, cfg=c, snapshot_run_id=snap_run, trigger="manual" if kind == "run" else None)
    archive.save(d, run, rec)
    d.finish_run(run, "ok")
    return d, run, live


def test_replay_identical_after_cache_overwritten(tmp_path):
    d, run, live = recorded_run(tmp_path)
    d.conn.execute("UPDATE http_cache SET body = '{}'")           # the cache has moved on
    d.conn.commit()
    res = replay(d, run)
    assert res.identical, res.diff()
    assert {lane: v["replayed"] for lane, v in res.lanes.items()} == {r.lane: [p.c.tmdb_id for p in r.picks] for r in live}
    assert all(v["recorded"] for v in res.lanes.values())          # non-vacuous: every lane picked something


def test_replay_uses_the_runs_own_config_not_todays(tmp_path):
    weights = {"seed_affinity": 0.0, "taste": 0.0, "quality": 0.0, "breadth": 0.0, "freshness": 0.0,
               "discovery": 1.0, "saturation": 0.0}
    d, run, live = recorded_run(tmp_path, cfg(scoring={"weights": weights}, dry_run=False, data_dir="/data"))
    default_picks = {r.lane: [p.c.tmdb_id for p in r.picks] for r in
                     run_cycle(cfg(), snapshot(), Tmdb("k", d, transport=fixture_transport([]), retries=0), d, None,
                               today=TODAY, recommended=recommended(), llm_suggestions=llm_suggestions())}
    res = replay(d, run)
    assert res.identical
    assert {lane: v["replayed"] for lane, v in res.lanes.items()} != default_picks   # the weights mattered


def test_replay_diff_exit_1(tmp_path, monkeypatch, capsys):
    d, run, _ = recorded_run(tmp_path)
    lane, tid = d.conn.execute("SELECT lane, tmdb_id FROM candidate WHERE run_id = ? AND outcome = 'picked'"
                               " ORDER BY lane, pick_rank LIMIT 1", (run,)).fetchone()
    d.conn.execute("UPDATE candidate SET outcome = 'ranked', pick_rank = NULL WHERE run_id = ? AND lane = ?"
                   " AND tmdb_id = ?", (run, lane, tid))
    d.conn.commit()                                              # the recorded picks no longer match
    monkeypatch.setattr(cli, "load_config", lambda p: cfg(data_dir=str(tmp_path)))
    assert cli.main(["replay", str(run)]) == 1
    out = capsys.readouterr()
    assert f"{lane}: DIFFERENT" in out.out and "recorded" in out.err


def test_replay_cli_same_exit_0(tmp_path, monkeypatch, capsys):
    d, run, _ = recorded_run(tmp_path)
    monkeypatch.setattr(cli, "load_config", lambda p: cfg(data_dir=str(tmp_path)))
    assert cli.main(["replay", str(run)]) == 0
    assert "DIFFERENT" not in capsys.readouterr().out


def test_replay_dry_run_works_too(tmp_path):
    d, run, _ = recorded_run(tmp_path, kind="dry-run")
    assert replay(d, run).identical


@pytest.mark.parametrize("break_it,message", [
    (lambda d, run: d.conn.execute("UPDATE run SET lineage = NULL WHERE id = ?", (run,)), "no lineage"),
    (lambda d, run: d.conn.execute("DELETE FROM run_response WHERE run_id = ?", (run,)), "no archive for run"),
    (lambda d, run: d.conn.execute("DELETE FROM run_input WHERE run_id = ?", (run,)), "no recorded inputs"),
    (lambda d, run: d.conn.execute("UPDATE run SET snapshot_run_id = NULL WHERE id = ?", (run,)), "no snapshot"),
])
def test_replay_unavailable_says_why(tmp_path, break_it, message):
    d, run, _ = recorded_run(tmp_path)
    break_it(d, run)
    d.conn.commit()
    with pytest.raises(ReplayUnavailable, match=message):
        replay(d, run)


def _edit_inputs(d, run, fn):
    inputs = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])
    fn(inputs)
    d.conn.execute("UPDATE run_input SET inputs = ? WHERE run_id = ?", (json.dumps(inputs), run))
    d.conn.commit()


def test_replay_raises_if_a_lanes_llm_suggestions_are_missing(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    _edit_inputs(d, run, lambda i: i["llm"].pop("movie"))
    with pytest.raises(ReplayUnavailable, match="no recorded LLM suggestions for lane"):
        replay(d, run)


def test_replay_missing_input_key_is_a_bug_and_newer_version_refused(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    _edit_inputs(d, run, lambda i: i.pop("today"))
    with pytest.raises(ReplayUnavailable, match="lack 'today'"):
        replay(d, run)
    _edit_inputs(d, run, lambda i: i.update(v=4, today=TODAY.isoformat()))
    with pytest.raises(ReplayUnavailable, match="format 4 not understood"):
        replay(d, run)
    _edit_inputs(d, run, lambda i: i.update(v=3))                  # v3 must carry its owner rules
    with pytest.raises(ReplayUnavailable, match="without its owner rules"):
        replay(d, run)
    _edit_inputs(d, run, lambda i: i.update(v=2))                  # v2 must carry its seed exclusions
    with pytest.raises(ReplayUnavailable, match="without its seed exclusions"):
        replay(d, run)


def test_replay_archive_miss_is_reported(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    d.conn.execute("DELETE FROM run_response WHERE run_id = ? AND key LIKE 'tmdb:/movie/%' AND rowid IN"
                   " (SELECT rowid FROM run_response WHERE run_id = ? AND key LIKE 'tmdb:/movie/%' LIMIT 1)", (run, run))
    d.conn.commit()
    with pytest.raises(ReplayUnavailable, match="archive lacks a response"):
        replay(d, run)


def test_replay_missing_run_and_cli_exit_2(tmp_path, monkeypatch, capsys):
    DB(tmp_path / "engine.db")
    monkeypatch.setattr(cli, "load_config", lambda p: cfg(data_dir=str(tmp_path)))
    assert cli.main(["replay", "42"]) == 2
    assert "run 42 doesn't exist" in capsys.readouterr().err


def test_replay_never_touches_the_network_or_writes_cache(tmp_path, monkeypatch):
    d, run, _ = recorded_run(tmp_path)
    import httpx
    monkeypatch.setattr(httpx.Client, "send", lambda *a, **k: pytest.fail("network used in replay"))
    before = d.conn.execute("SELECT COUNT(*), SUM(LENGTH(body)) FROM http_cache").fetchone()
    assert replay(d, run).identical
    assert d.conn.execute("SELECT COUNT(*), SUM(LENGTH(body)) FROM http_cache").fetchone() == before


def test_record_lineage_then_replay_roundtrip(tmp_path):
    """The best-effort path (`record_lineage`) records what replay needs, too."""
    d, run, live = recorded_run(tmp_path)
    assert record_lineage(d, run, live, cfg=cfg(), snapshot_run_id=1, trigger="manual") is None
    assert replay(d, run).identical


def test_replay_passes_the_recorded_inputs_to_the_cycle(tmp_path, monkeypatch):
    """recommended (as tuples), today and per-lane suggestions reach run_cycle exactly as recorded."""
    import datetime as dt

    from recommender import explain as ex
    d, run, _ = recorded_run(tmp_path)
    seen = {}
    real = ex.run_cycle

    def spy(*a, **k):
        seen.update(k)
        return real(*a, **k)

    monkeypatch.setattr(ex, "run_cycle", spy)
    assert replay(d, run).identical
    assert seen["recommended"] == recommended() and all(isinstance(k, tuple) for k in seen["recommended"])
    assert seen["today"] == TODAY and isinstance(seen["today"], dt.date)
    assert seen["llm_suggestions"] == llm_suggestions()



def test_replay_overrides_dry_run_data_dir_and_drops_non_engine_sections(tmp_path):
    from recommender.explain import replay_inputs
    stored = cfg(dry_run=False, data_dir="/data", discord={"dm_allowlist": [123]})
    d, run, _ = recorded_run(tmp_path, stored)
    c, inputs, _, _ = replay_inputs(d, run)
    assert c.dry_run is True and c.data_dir == tmp_path
    assert c.discord.dm_allowlist == []                          # non-engine: back to the default


def test_replay_lane_missing_from_inputs_but_enabled_in_config(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    _edit_inputs(d, run, lambda i: (i["llm"].pop("tv"), i["lanes"].remove("tv")))   # a writer that skipped a lane
    with pytest.raises(ReplayUnavailable, match="no recorded LLM suggestions for lane"):
        replay(d, run)


@pytest.mark.parametrize("break_it,message", [
    (lambda d, run: d.conn.execute("DELETE FROM snapshot"), "snapshot .* is gone"),
    (lambda d, run: d.conn.execute("UPDATE run_input SET config = json_set(config, '$.scoring.weights', 'x')"),
     "stored config or date no longer loads"),
    (lambda d, run: d.conn.execute("UPDATE run_input SET inputs = json_set(inputs, '$.today', 'not-a-date')"),
     "stored config or date no longer loads"),
    (lambda d, run: d.conn.execute("UPDATE run_input SET inputs = json_set(inputs, '$.today', json('null'))"),
     "lack 'today'"),
])
def test_replay_broken_stored_data_is_unavailable_not_a_crash(tmp_path, monkeypatch, capsys, break_it, message):
    d, run, _ = recorded_run(tmp_path)
    break_it(d, run)
    d.conn.commit()
    with pytest.raises(ReplayUnavailable, match=message):
        replay(d, run)
    monkeypatch.setattr(cli, "load_config", lambda p: cfg(data_dir=str(tmp_path)))
    assert cli.main(["replay", str(run)]) == 2                   # never 1 ("differs") from a traceback


def test_replay_lane_with_zero_recorded_picks(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    lane = d.conn.execute("SELECT lane FROM candidate WHERE run_id = ? AND outcome = 'picked' LIMIT 1", (run,)).fetchone()[0]
    d.conn.execute("UPDATE candidate SET outcome = 'ranked', pick_rank = NULL WHERE run_id = ? AND lane = ? AND outcome = 'picked'",
                   (run, lane))
    d.conn.commit()
    res = replay(d, run)
    assert not res.identical and res.lanes[lane]["recorded"] == [] and res.lanes[lane]["replayed"]
