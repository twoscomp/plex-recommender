"""Persisting a cycle's lineage (T12). The cycle runs on the synthetic world from cycle_fixture."""

import json
from types import SimpleNamespace

import pytest
from cycle_fixture import TODAY, FakeTmdb, llm_suggestions, recommended, snapshot

from recommender import cli, lineage
from recommender.config import Config
from recommender.db import DB
from recommender.pipeline import run_cycle


def cfg():
    return Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})


def cycle(c=None):
    return run_cycle(c or cfg(), snapshot(), FakeTmdb(), None, None, today=TODAY,
                     recommended=recommended(), llm_suggestions=llm_suggestions())


def _db(tmp_path):
    d = DB(tmp_path / "engine.db")
    run = d.start_run("run")
    return d, run


def test_seed_edges_and_seed_users_persisted(tmp_path):
    d, run = _db(tmp_path)
    res = cycle()
    counts = lineage.persist_cycle(d, run, res, cfg=cfg(), snapshot_run_id=run, trigger="manual")
    q = lambda sql, *a: d.conn.execute(sql, a).fetchall()
    assert counts["candidate"] == sum(len(r.all_candidates) for r in res) == q("SELECT COUNT(*) FROM candidate")[0][0]
    assert counts["seed"] == sum(len(r.profile.seeds) for r in res)
    assert counts["seed_user"] == sum(len(s.viewers) for r in res for s in r.profile.seeds) > 0
    assert not q("SELECT 1 FROM seed_user WHERE user_name = '__owner_rating__'")
    directions = {row[0] for row in q("SELECT direction FROM candidate_seed")}
    assert directions == {"forward", "reverse"}
    for r in res:
        for cand, outcome, sc in r.outcomes():
            row = d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND lane = ? AND media_type = ? AND tmdb_id = ?",
                                 (run, r.lane, cand.media_type, cand.tmdb_id)).fetchone()
            assert row["outcome"] == outcome and row["drop_reason"] == cand.drop_reason
            assert json.loads(row["sources"]) == sorted(cand.sources)
            if outcome == "picked":
                assert row["pick_rank"] == sc.pick_rank and row["slot"] == sc.slot and row["mmr_penalty"] is not None
                assert row["reason"] == sc.reason and row["score"] == sc.score == row["base_score"]
            else:
                assert row["pick_rank"] is None and row["slot"] is None and row["mmr_penalty"] is None
            if sc:
                assert row["rank"] == sc.rank and row["main_genre"] == sc.main_genre
                assert json.loads(row["genres"]) == sc.genres and json.loads(row["features"]) == sc.features
            else:
                assert row["score"] is None and row["features"] is None
            edges = {(e["seed_tmdb_id"], e["direction"]): e["weight"] for e in d.conn.execute(
                "SELECT * FROM candidate_seed WHERE run_id = ? AND lane = ? AND cand_tmdb_id = ?",
                (run, r.lane, cand.tmdb_id))}
            assert edges == {**{(k, "forward"): v for k, v in cand.seeds_fwd.items()},
                             **{(k, "reverse"): v for k, v in cand.seeds_rev.items()}}
    shares = q("SELECT share FROM seed_user")
    assert all(s[0] is not None and s[0] >= 0 for s in shares)
    meta = d.conn.execute("SELECT run_trigger, snapshot_run_id, lineage, lineage_gaps FROM run WHERE id = ?", (run,)).fetchone()
    assert tuple(meta) == ("manual", run, "native", "[]")
    body = json.loads(q("SELECT body FROM profile WHERE lane = 'movie'")[0][0])
    assert body["lane"] == "movie" and body["seeds"]


def test_run_input_config_hash(tmp_path):
    d, run = _db(tmp_path)
    c = cfg()
    res = cycle(c)
    lineage.persist_cycle(d, run, res, cfg=c, snapshot_run_id=run, trigger="schedule")
    row = d.conn.execute("SELECT * FROM run_input WHERE run_id = ?", (run,)).fetchone()
    assert row["config_hash"] == lineage.config_hash(c) and json.loads(row["config"]) == c.model_dump(mode="json")
    inputs = json.loads(row["inputs"])
    assert inputs["today"] == TODAY.isoformat()
    assert sorted(tuple(k) for k in inputs["recommended"]) == sorted(recommended())
    assert inputs["lanes"] == [r.lane for r in res]
    for r in res:                                               # every lane, with the full suggestions
        assert inputs["llm"][r.lane]["suggestions"] == llm_suggestions()[r.lane]
        assert inputs["llm"][r.lane]["stats"]["resolved"] == len(llm_suggestions()[r.lane])
    c2 = cfg()
    c2.output.lanes["movie"].cap = 9                            # e.g. a topoff's raised cap
    assert lineage.config_hash(c2) != lineage.config_hash(c)
    assert lineage.config_hash(cfg()) == lineage.config_hash(c)  # stable for the same config


def test_lanes_without_suggestions_are_still_written(tmp_path):
    d, run = _db(tmp_path)
    res = run_cycle(cfg(), snapshot(), FakeTmdb(), None, None, today=TODAY, recommended=recommended(),
                    llm_suggestions={})
    lineage.persist_cycle(d, run, res, cfg=cfg(), snapshot_run_id=run, trigger="manual")
    inputs = json.loads(d.conn.execute("SELECT inputs FROM run_input").fetchone()[0])
    assert set(inputs["llm"]) == {r.lane for r in res} and all(v["suggestions"] == [] for v in inputs["llm"].values())


def test_persist_is_one_transaction(tmp_path, monkeypatch):
    d, run = _db(tmp_path)
    res = cycle()
    real = res[1].outcomes

    def broken():
        out = real()
        out[0][0].tmdb_id = None                               # a NOT NULL key: fails mid-way
        return out

    monkeypatch.setattr(res[1], "outcomes", broken)
    with pytest.raises(Exception):
        lineage.persist_cycle(d, run, res, cfg=cfg(), snapshot_run_id=run, trigger="manual")
    for t in ("run_input", "profile", "seed", "seed_user", "candidate", "candidate_seed"):
        assert d.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0
    assert d.conn.execute("SELECT lineage FROM run WHERE id = ?", (run,)).fetchone()[0] is None


# --- run_once / CLI wiring ----------------------------------------------------------------------
def _fake_run_once_env(tmp_path, monkeypatch, *, persist_error=None):
    from recommender import act, lifecycle
    c = cfg()
    c.data_dir = tmp_path
    d = DB(tmp_path / "engine.db")
    monkeypatch.setattr(cli, "collect", lambda cfg_, clients, db, **kw: snapshot())
    monkeypatch.setattr(act, "preflight", lambda *a: {})
    monkeypatch.setattr(act, "add_picks", lambda *a: [])
    monkeypatch.setattr(lifecycle, "update", lambda *a, **k: {})
    monkeypatch.setattr(cli, "run_cycle", lambda *a, **k: cycle())
    if persist_error:
        def boom(*a, **k):
            raise persist_error
        monkeypatch.setattr(lineage, "persist_cycle", boom)
    return c, d, SimpleNamespace(radarr=None, sonarr=None, tmdb=SimpleNamespace(recorder=None)), SimpleNamespace(litellm_api_key="")


def test_persist_failure_does_not_fail_run(tmp_path, monkeypatch):
    c, d, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch, persist_error=RuntimeError("disk full"))
    s = cli.run_once(c, d, clients, secrets, dry_run=False, no_llm=True, trigger="manual")
    assert s["lineage"].startswith("lineage not recorded: RuntimeError: disk full")
    run = d.conn.execute("SELECT * FROM run ORDER BY id DESC LIMIT 1").fetchone()
    assert run["status"] == "ok" and run["lineage"] == "none"
    assert json.loads(run["lineage_gaps"]) == ["lineage not recorded"] and run["run_trigger"] == "manual"
    assert "lineage not recorded" in open(s["report"]).read()


@pytest.mark.parametrize("dry_run,trigger,expected", [(False, "manual", "manual"), (False, "schedule", "schedule"),
                                                       (False, "topoff", "topoff"), (True, "schedule", None)])
def test_trigger_recorded_schedule_manual_topoff(tmp_path, monkeypatch, dry_run, trigger, expected):
    c, d, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    s = cli.run_once(c, d, clients, secrets, dry_run=dry_run, no_llm=True, trigger=trigger)
    assert s["lineage"] == "recorded"
    run = d.conn.execute("SELECT * FROM run ORDER BY id DESC LIMIT 1").fetchone()
    assert run["run_trigger"] == expected and run["kind"] == ("dry-run" if dry_run else "run")
    assert run["snapshot_run_id"] == run["id"] and run["lineage"] == "native"


def test_cli_commands_pass_their_trigger(tmp_path, monkeypatch):
    seen = []

    def fake_run_once(cfg_, db, c, secrets, dry_run, no_llm=False, trigger="manual"):
        seen.append(trigger)
        if trigger == "schedule":
            raise SystemExit                                   # leave serve's endless loop
        return {"added": [], "lanes": {}}

    c = cfg()
    c.dry_run = False
    d = DB(tmp_path / "engine.db")
    monkeypatch.setattr(cli, "_setup", lambda args: (c, d, None))
    monkeypatch.setattr(cli, "run_once", fake_run_once)
    monkeypatch.setattr(cli.Secrets, "from_env", classmethod(lambda cls: SimpleNamespace(kuma_push_url="")))
    monkeypatch.setattr(cli, "_next_run", lambda cfg_, now=None: __import__("datetime").datetime(2000, 1, 1).astimezone())
    args = SimpleNamespace(dry_run=False, no_llm=True, to=["movie=3"])
    cli.cmd_run(args)
    cli.cmd_topoff(args)
    with pytest.raises(SystemExit):
        cli.cmd_serve(args)
    assert seen == ["manual", "topoff", "schedule"]


# --- T12 (tester additions) -----------------------------------------------------------------------
def test_persist_twice_same_run_is_clean(tmp_path):
    """A retry for the same run must either be idempotent or fail leaving the first write intact."""
    d, run = _db(tmp_path)
    res = cycle()
    lineage.persist_cycle(d, run, res, cfg=cfg(), snapshot_run_id=run, trigger="manual")
    count = lambda: [d.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                     for t in ("run_input", "profile", "seed", "seed_user", "candidate", "candidate_seed")]
    first = count()
    try:
        lineage.persist_cycle(d, run, res, cfg=cfg(), snapshot_run_id=run, trigger="manual")
    except Exception:
        pass
    assert count() == first
    assert d.conn.execute("SELECT lineage FROM run WHERE id = ?", (run,)).fetchone()[0] == "native"


def test_record_lineage_retry_does_not_mark_good_lineage_none(tmp_path):
    """record_lineage on a run that already has native lineage must not downgrade it to 'none'."""
    d, run = _db(tmp_path)
    res = cycle()
    assert lineage.record_lineage(d, run, res, cfg=cfg(), snapshot_run_id=run, trigger="manual") is None
    lineage.record_lineage(d, run, res, cfg=cfg(), snapshot_run_id=run, trigger="manual")
    assert d.conn.execute("SELECT lineage FROM run WHERE id = ?", (run,)).fetchone()[0] == "native"


def test_busy_db_fails_safe_without_raising(tmp_path, monkeypatch):
    """Another writer holds the lock: record_lineage reports instead of raising, leaving no partial rows."""
    import sqlite3

    from recommender import db as dbmod
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_S", 0.2)      # the real 30 s would make this test take a minute
    d, run = _db(tmp_path)
    res = cycle()
    other = sqlite3.connect(tmp_path / "engine.db", timeout=0.1, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        msg = lineage.record_lineage(d, run, res, cfg=cfg(), snapshot_run_id=run, trigger="manual")
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert msg and msg.startswith("lineage not recorded")
    assert not d.conn.in_transaction                         # the engine connection is clean...
    d.finish_run(run, "ok", {})                              # ...so run_once can finish the run
    assert d.conn.execute("SELECT COUNT(*) FROM candidate").fetchone()[0] == 0


def test_lineage_message_is_bounded(tmp_path):
    d, run = _db(tmp_path)
    res = cycle()
    res[0].outcomes = lambda: (_ for _ in ()).throw(RuntimeError("x" * 5000))
    msg = lineage.record_lineage(d, run, res, cfg=cfg(), snapshot_run_id=run, trigger="manual")
    assert msg.startswith("lineage not recorded: RuntimeError") and len(msg) <= 300


def test_config_json_holds_no_secret_fields():
    blob = lineage.config_json(cfg()).lower()
    for word in ("api_key", "apikey", "token", "password", "secret"):
        assert word not in blob


def test_topoff_raised_caps_in_run_input_config(tmp_path, monkeypatch):
    c, d, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    c.output.lanes["movie"].cap = 17
    cli.run_once(c, d, clients, secrets, dry_run=False, no_llm=True, trigger="topoff")
    row = d.conn.execute("SELECT config, config_hash FROM run_input ORDER BY run_id DESC LIMIT 1").fetchone()
    assert json.loads(row["config"])["output"]["lanes"]["movie"]["cap"] == 17
    assert row["config_hash"] == lineage.config_hash(c)


def test_cmd_topoff_records_raised_caps(tmp_path, monkeypatch):
    c = cfg()
    c.data_dir = tmp_path
    d = DB(tmp_path / "engine.db")
    monkeypatch.setattr(cli, "_setup", lambda args: (c, d, None))
    monkeypatch.setattr(cli.Secrets, "from_env", classmethod(lambda cls: SimpleNamespace(kuma_push_url="")))
    seen = {}

    def fake_run_once(cfg_, db, cl, secrets, dry_run, no_llm=False, trigger="manual"):
        seen["caps"] = {k: v.cap for k, v in cfg_.output.lanes.items()}
        seen["hash"] = lineage.config_hash(cfg_)
        return {"added": [], "lanes": {}}

    monkeypatch.setattr(cli, "run_once", fake_run_once)
    cli.cmd_topoff(SimpleNamespace(dry_run=False, to=["movie=40"]))
    assert seen["caps"]["movie"] == 40                          # nothing recommended yet: cap = target
    assert seen["hash"] != lineage.config_hash(cfg())


@pytest.mark.parametrize("age_days,runs", [(0.0, False), (5.0, True)])
def test_serve_four_day_guard_counts_a_topoff_run(tmp_path, monkeypatch, age_days, runs):
    """A topoff is a kind='run' row, so a Monday slot less than 4 days after it is skipped, as before
    T12; one more than 4 days after it runs. The slot is "now", so the guard compares a real age."""
    import datetime as dt
    import time
    c, d, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    cli.run_once(c, d, clients, secrets, dry_run=False, no_llm=True, trigger="topoff")
    assert d.conn.execute("SELECT run_trigger FROM run WHERE kind = 'run'").fetchone()[0] == "topoff"
    d.conn.execute("UPDATE run SET started_at = started_at - ? WHERE kind = 'run'", (age_days * 86400,))
    d.conn.commit()
    c.dry_run = False
    monkeypatch.setattr(cli, "_setup", lambda args: (c, d, None))
    monkeypatch.setattr(cli.Secrets, "from_env", classmethod(lambda cls: SimpleNamespace(kuma_push_url="")))
    monkeypatch.setattr(cli, "_next_run", lambda cfg_, now=None: dt.datetime.now().astimezone())  # the slot is now
    monkeypatch.setattr(cli, "_kuma", lambda *a: None)
    ran = []

    def fake_run_once(*a, **k):
        ran.append(1)
        raise SystemExit

    def stop(_):
        raise SystemExit
    monkeypatch.setattr(cli, "run_once", fake_run_once)
    monkeypatch.setattr(time, "sleep", stop)
    with pytest.raises(SystemExit):
        cli.cmd_serve(SimpleNamespace())
    assert ran == ([1] if runs else [])                         # skipped when recent, run when not


def test_dry_run_command_records_replayed_snapshot_and_no_trigger(tmp_path, monkeypatch):
    d = DB(tmp_path / "engine.db")
    snap_run = d.start_run("collect")
    d.save_snapshot(snap_run, snapshot())
    c = cfg()
    c.data_dir = tmp_path
    monkeypatch.setattr(cli, "_setup", lambda args: (c, d, SimpleNamespace(tmdb=FakeTmdb())))
    monkeypatch.setattr(cli.Secrets, "from_env", classmethod(lambda cls: SimpleNamespace(litellm_api_key="")))
    cli.cmd_dry_run(SimpleNamespace(snapshot=snap_run, fresh=False, no_llm=True))
    row = d.conn.execute("SELECT * FROM run WHERE kind = 'dry-run'").fetchone()
    assert row["snapshot_run_id"] == snap_run and row["run_trigger"] is None and row["lineage"] == "native"
    assert d.conn.execute("SELECT COUNT(*) FROM run_input WHERE run_id = ?", (row["id"],)).fetchone()[0] == 1


def test_dry_run_summary_and_report_on_lineage_failure(tmp_path, monkeypatch):
    c, d, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch, persist_error=RuntimeError("boom"))
    s = cli.run_once(c, d, clients, secrets, dry_run=True, no_llm=True, trigger="manual")
    assert s["lineage"].startswith("lineage not recorded")
    run = d.conn.execute("SELECT status, run_trigger, lineage FROM run WHERE kind = 'dry-run'").fetchone()
    assert tuple(run) == ("ok", None, "none")
    json.dumps(s["lineage"])


def test_old_engine_runs_on_db_with_lineage_rows(tmp_path):
    """The prod engine's db.py (accc5a7) keeps working on a v4 DB that holds lineage rows."""
    from test_db import _load_engine_v2_db
    d, run = _db(tmp_path)
    lineage.persist_cycle(d, run, cycle(), cfg=cfg(), snapshot_run_id=run, trigger="schedule")
    d.conn.commit()
    old = _load_engine_v2_db().DB(tmp_path / "engine.db")
    nxt = old.start_run("run")
    old.finish_run(nxt, "ok", {"added": 0})
    old.save_snapshot(nxt, {"x": 1})
    assert old.load_snapshot(nxt) == {"x": 1}
    assert old.conn.execute("SELECT COUNT(*) FROM candidate").fetchone()[0] > 0
    assert d.conn.execute("SELECT run_trigger FROM run WHERE id = ?", (nxt,)).fetchone()[0] is None


# --- T12 review fixes -----------------------------------------------------------------------------
def test_config_hash_ignores_console_settings_but_not_engine_ones():
    base = lineage.config_hash(cfg())
    c = cfg()
    c.discord.dm_allowlist = [123]                       # the T9 staging change
    c.console.allowed_hosts = ["x"]
    c.dry_run = not c.dry_run
    assert lineage.config_hash(c) == base
    c.scoring.diversity_lambda = 0.31
    assert lineage.config_hash(c) != base


def test_run_inputs_versioned_and_empty_cycle():
    assert lineage.run_inputs([]) == {"v": 1, "today": None, "recommended": [], "lanes": [], "llm": {}}
    assert lineage.run_inputs(cycle())["v"] == 1


def test_persist_backfill_lineage_and_gaps(tmp_path):
    d, run = _db(tmp_path)
    lineage.persist_cycle(d, run, cycle(), cfg=cfg(), snapshot_run_id=run, trigger="manual",
                          lineage="backfill", gaps=["seed weights not recorded"])
    row = d.conn.execute("SELECT lineage, lineage_gaps FROM run WHERE id = ?", (run,)).fetchone()
    assert row[0] == "backfill" and json.loads(row[1]) == ["seed weights not recorded"]


def test_topoff_honours_config_dry_run(tmp_path, monkeypatch):
    seen = []
    c = cfg()
    c.dry_run = True
    d = DB(tmp_path / "engine.db")
    monkeypatch.setattr(cli, "_setup", lambda args: (c, d, None))
    monkeypatch.setattr(cli, "run_once", lambda cfg_, db, cl, secrets, dry_run, no_llm=False, trigger="manual":
                        seen.append(dry_run) or {"added": [], "lanes": {}})
    monkeypatch.setattr(cli.Secrets, "from_env", classmethod(lambda cls: SimpleNamespace(kuma_push_url="")))
    cli.cmd_topoff(SimpleNamespace(dry_run=False, to=["movie=3"]))
    assert seen == [True]                                # adds nothing while config says dry_run



def test_every_config_section_is_classified_for_the_hash():
    """A new pick-deciding config section (multipliers T35) must be added to ENGINE_SECTIONS. (T28 added none: rules live in the DB.)"""
    fields = set(Config.model_fields)
    assert fields == set(lineage.ENGINE_SECTIONS) | set(lineage.NON_ENGINE_SECTIONS)
    assert not set(lineage.ENGINE_SECTIONS) & set(lineage.NON_ENGINE_SECTIONS)


def test_gap_mark_never_downgrades_a_backfilled_run(tmp_path, monkeypatch):
    d, run = _db(tmp_path)
    lineage.persist_cycle(d, run, cycle(), cfg=cfg(), snapshot_run_id=run, trigger="manual", lineage="backfill")

    def boom(*a, **k):
        raise RuntimeError("retry failed")

    monkeypatch.setattr(lineage, "persist_cycle", boom)
    assert lineage.record_lineage(d, run, cycle(), cfg=cfg(), snapshot_run_id=run, trigger="manual")
    assert d.conn.execute("SELECT lineage FROM run WHERE id = ?", (run,)).fetchone()[0] == "backfill"
