"""T16: `backfill-lineage` replays pre-lineage runs cache-only from a backup and writes their lineage (M2.4)."""

import datetime as dt
import hashlib
import json
import sqlite3
import time

import pytest
from types import SimpleNamespace
from cycle_fixture import fixture_transport, snapshot

from recommender import cli
from recommender.backfill import BackfillError, SourceDB, backfill_run, parse_runs
from recommender.clients.tmdb import Tmdb
from recommender.config import Config
from recommender.db import DB
from recommender.explain import explain, replay
from recommender.llm import LlmSource
from recommender.pipeline import run_cycle

URLS = {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}
CST = dt.timezone(dt.timedelta(hours=-6))
NOV29 = dt.datetime(2026, 11, 29, 13, 25, tzinfo=CST)
DEC7 = dt.datetime(2026, 12, 7, 10, 0, tzinfo=CST)
TOPOFF_CAPS = {"movie": 6, "tv": 5, "anime_movie": 3, "anime_tv": 3}


def cfg(**over):
    return Config.model_validate({"urls": URLS, **over})


def _live_run(d: DB, c: Config, when: dt.datetime, *, llm=None, transport_calls=None) -> tuple[int, list]:
    """What the old engine did, on a simulated clock (`when`): start a run, collect a snapshot, run
    the cycle against the live cache (re-fetching what's past its max age at `when`), add every pick
    to `recommendation`, and finish with a summary listing the picks and each lane's LLM stats."""
    from unittest import mock

    from recommender import db as dbmod
    t0 = time.time()
    clock = SimpleNamespace(time=lambda: when.timestamp() + (time.time() - t0), sleep=time.sleep)
    with mock.patch.object(dbmod, "time", clock):
        return _live_run_inner(d, c, when, llm, transport_calls)


def _live_run_inner(d, c, when, llm, transport_calls):
    run = d.start_run("run")
    snap = snapshot()
    snap["collected_at"] = when.astimezone(dt.timezone.utc).isoformat()   # the old engine's `today` source
    d.save_snapshot(run, snap)
    tmdb = Tmdb("k", d, transport=fixture_transport(transport_calls if transport_calls is not None else []), retries=0)
    llm_src = LlmSource(c, "key", d, tmdb) if llm else None
    if llm_src:
        llm_src._chat = llm
    results = run_cycle(c, snap, tmdb, d, llm_src)            # no `today`: as run_once called it
    for r in results:
        for p in r.picks:
            d.conn.execute(
                "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources, reason,"
                " features, added_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'added')",
                (run, r.lane, p.c.media_type, p.c.tmdb_id, p.c.title, p.c.year, p.score,
                 json.dumps(sorted(p.c.sources)), p.reason, json.dumps(p.features), when.timestamp()))
    d.finish_run(run, "ok", {"lanes": {r.lane: {"picks": [{"tmdb_id": p.c.tmdb_id, "title": p.c.title}
                                                           for p in r.picks], "llm": r.llm} for r in results}})
    return run, results


def _copy(d: DB, path) -> None:
    """`sqlite3 engine.db ".backup PATH"`: a standalone copy, no WAL file."""
    dst = sqlite3.connect(path)
    d.conn.backup(dst)
    dst.close()


def world(tmp_path, *, llm=None, tamper=None):
    """The prod DB's history: run 1 (manual, 29 Nov), run 2 (collect), run 3 (topoff, raised caps),
    backup B29; then run 4 (7 Dec) after some cache rows changed, backup B7; the target is a copy of
    B7 whose cache has moved on again. Returns (target, b29, b7, picks per run)."""
    c = cfg(**({"urls": {**URLS, "litellm": "http://llm"}} if llm else {}))
    live = DB(tmp_path / "live.db")
    r1, res1 = _live_run(live, c, NOV29, llm=llm)
    live.start_run("collect")
    topoff = c.model_copy(deep=True)
    for lane, cap in TOPOFF_CAPS.items():
        topoff.output.lanes[lane].cap = cap
    r3, res3 = _live_run(live, topoff, NOV29 + dt.timedelta(minutes=30), llm=llm)
    if tamper:
        tamper(live, r1, res1)
    _copy(live, tmp_path / "b29.db")
    # between the backups the trending lists changed (refreshed on the morning of 7 Dec): the 7 Dec
    # run reads those, so only the 7 Dec backup holds its inputs
    for key, body in live.conn.execute("SELECT key, body FROM http_cache WHERE key LIKE 'tmdb:/trending/%'").fetchall():
        b = json.loads(body)
        b["results"] = list(reversed(b.get("results", [])))
        live.conn.execute("UPDATE http_cache SET body = ?, fetched_at = ? WHERE key = ?",
                          (json.dumps(b), (DEC7 - dt.timedelta(hours=2)).timestamp(), key))
    live.conn.commit()
    r4, res4 = _live_run(live, c, DEC7, llm=llm)
    _copy(live, tmp_path / "b7.db")
    _copy(live, tmp_path / "engine.db")
    target = DB(tmp_path / "engine.db")
    target.conn.execute("UPDATE http_cache SET body = '{}'")       # the cache keeps moving after the backups
    target.conn.commit()
    picks = {run: {r.lane: [p.c.tmdb_id for p in r.picks] for r in res}
             for run, res in ((r1, res1), (r3, res3), (r4, res4))}
    return target, tmp_path / "b29.db", tmp_path / "b7.db", picks, c


def test_two_source_backups_7dec_and_29nov(tmp_path):
    target, b29, b7, picks, c = world(tmp_path)
    reports = [backfill_run(SourceDB(b29), target, 1, "manual", c),
               backfill_run(SourceDB(b29), target, 3, "topoff", c),
               backfill_run(SourceDB(b7), target, 4, "schedule", c)]
    for rep in reports:
        assert rep["matched_all"] and rep["written"], rep
        assert all(v["same_order"] for v in rep["lanes"].values())
    for run, trig in ((1, "manual"), (3, "topoff"), (4, "schedule")):
        row = target.conn.execute("SELECT lineage, run_trigger, snapshot_run_id FROM run WHERE id = ?", (run,)).fetchone()
        assert tuple(row) == ("backfill", trig, run)
        res = replay(target, run)                                  # exactly replayable from the archive
        assert res.identical, res.diff()
        assert {lane: v["replayed"] for lane, v in res.lanes.items() if v["replayed"]} == \
            {lane: ids for lane, ids in picks[run].items() if ids}
    assert sum(len(v) for v in picks[1].values()) == 7 and sum(len(v) for v in picks[3].values()) == sum(TOPOFF_CAPS.values())


def test_the_7dec_run_needs_its_own_backup(tmp_path):
    """The 29 Nov backup predates the 7 Dec run (and its changed lists), so run 4 can only come from
    the 7 Dec backup; asking B29 for it is refused, not guessed."""
    target, b29, b7, picks, c = world(tmp_path)
    t29 = SourceDB(b29)
    with pytest.raises(BackfillError, match="isn't a live run in the backup"):
        backfill_run(t29, target, 4, "schedule", c, dry_run=True)   # B29 predates run 4


def test_topoff_caps_from_recorded_picks(tmp_path):
    target, b29, _, picks, c = world(tmp_path)
    rep = backfill_run(SourceDB(b29), target, 3, "topoff", c)
    assert {lane: v["recorded"] for lane, v in rep["lanes"].items()} == TOPOFF_CAPS
    stored = json.loads(target.conn.execute("SELECT config FROM run_input WHERE run_id = 3").fetchone()[0])
    assert {lane: v["cap"] for lane, v in stored["output"]["lanes"].items()} == TOPOFF_CAPS
    assert not [g for g in rep["gaps"] if "cap" in g]               # a topoff's raised caps aren't a gap
    run1 = backfill_run(SourceDB(b29), target, 1, "manual", c)
    stored1 = json.loads(target.conn.execute("SELECT config FROM run_input WHERE run_id = 1").fetchone()[0])
    assert {lane: v["cap"] for lane, v in stored1["output"]["lanes"].items()} == \
        {lane: len(ids) for lane, ids in picks[1].items()} and run1["matched_all"]


def test_recommended_as_of_run(tmp_path):
    target, b29, b7, picks, c = world(tmp_path)
    backfill_run(SourceDB(b29), target, 1, "manual", c)
    backfill_run(SourceDB(b29), target, 3, "topoff", c)
    backfill_run(SourceDB(b7), target, 4, "schedule", c)

    def rec(run):
        return {tuple(k) for k in json.loads(target.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?",
                                                                  (run,)).fetchone()[0])["recommended"]}
    mt = {"movie": "movie", "anime_movie": "movie", "tv": "tv", "anime_tv": "tv"}
    keys = {run: {(mt[lane], t) for lane, ids in picks[run].items() for t in ids} for run in picks}
    assert rec(1) == set()
    assert rec(3) == keys[1]
    assert rec(4) == keys[1] | keys[3]                              # the 7 Dec run: every earlier pick
    assert len(rec(4)) == 7 + sum(TOPOFF_CAPS.values())


def _swap_first_pick(live, run, results):
    """The recorded run picked a different title than this code would: replace its first movie pick."""
    lane = next(r for r in results if r.lane == "movie")
    first = lane.picks[0]
    taken = {t for (t,) in live.conn.execute("SELECT tmdb_id FROM recommendation WHERE media_type = 'movie'")}
    other = next(c for c in lane.ranked if c.c.tmdb_id not in taken)   # a title no run recorded
    live.conn.execute("UPDATE recommendation SET tmdb_id = ?, title = ? WHERE run_id = ? AND tmdb_id = ?",
                      (other.c.tmdb_id, other.c.title, run, first.c.tmdb_id))
    summary = json.loads(live.conn.execute("SELECT summary FROM run WHERE id = ?", (run,)).fetchone()[0])
    for p in summary["lanes"]["movie"]["picks"]:
        if p["tmdb_id"] == first.c.tmdb_id:
            p.update(tmdb_id=other.c.tmdb_id, title=other.c.title)
    live.conn.execute("UPDATE run SET summary = ? WHERE id = ?", (json.dumps(summary), run))
    live.conn.commit()
    live.swapped = (first.c.tmdb_id, other.c.tmdb_id, other.c.title)


def test_unmatched_pick_marked_gap(tmp_path, monkeypatch, capsys):
    holder = {}

    def tamper(live, run, results):
        _swap_first_pick(live, run, results)
        holder["swap"] = live.swapped
    target, b29, _, _, c = world(tmp_path, tamper=tamper)
    replayed_id, recorded_id, recorded_title = holder["swap"]
    rep = backfill_run(SourceDB(b29), target, 1, "manual", c)
    assert not rep["matched_all"]
    assert rep["lanes"]["movie"]["unmatched"] == [recorded_id] and rep["lanes"]["movie"]["extra"] == [replayed_id]
    gaps = json.loads(target.conn.execute("SELECT lineage_gaps FROM run WHERE id = 1").fetchone()[0])
    assert any(g.startswith(f"pick {recorded_title} (movie) not reproduced") for g in gaps)
    # the unreproduced pick has stored data only: no candidate row that could read "ranked" beside "added"
    assert not target.conn.execute("SELECT 1 FROM candidate WHERE run_id = 1 AND tmdb_id = ?", (recorded_id,)).fetchone()
    rec_id = target.conn.execute("SELECT id FROM recommendation WHERE run_id = 1 AND tmdb_id = ?", (recorded_id,)).fetchone()[0]
    out = explain(target, rec_id=rec_id)
    assert out["outcome"] == "picked" and out["lineage"] == "backfill"
    assert isinstance(out["seeds"], str) and "not recorded" in out["seeds"]
    assert any("not reproduced" in g for g in out["gaps"])
    extra = explain(target, run_id=1, media_type="movie", tmdb_id=replayed_id)
    assert extra["outcome"] == "ranked" and extra["pick"].startswith("not picked")
    # replay compares with what the run recorded, so it reports the difference (not the backfill's own rows)
    assert not replay(target, 1).identical
    monkeypatch.setattr(cli, "load_config", lambda p: c.model_copy(update={"data_dir": tmp_path}))
    assert cli.main(["backfill-lineage", "--from-db", str(b29), "--runs", "1:manual"]) == 1
    assert json.loads(capsys.readouterr().out.splitlines()[0])["matched_all"] is False


def test_source_db_opened_immutable(tmp_path):
    target, b29, _, _, c = world(tmp_path)
    before = hashlib.sha256(b29.read_bytes()).hexdigest()
    src = SourceDB(b29)
    with pytest.raises(sqlite3.Error):
        src.conn.execute("DELETE FROM http_cache")
    src.cache_put("tmdb:x", {"a": 1})                              # a no-op, never a write
    assert src.cache_get("tmdb:x") is None
    backfill_run(src, target, 1, "manual", c)
    backfill_run(src, target, 3, "topoff", c)
    assert hashlib.sha256(b29.read_bytes()).hexdigest() == before
    assert not (tmp_path / "b29.db-wal").exists() and not (tmp_path / "b29.db-journal").exists()


def test_backup_with_a_wal_file_is_refused(tmp_path):
    d = DB(tmp_path / "raw.db")                                    # a live WAL database, copied raw
    d.conn.execute("INSERT INTO kv VALUES ('a', 'b')")
    d.conn.commit()
    assert (tmp_path / "raw.db-wal").exists()
    with pytest.raises(ValueError, match="-wal file"):
        SourceDB(tmp_path / "raw.db")


def test_dry_run_writes_nothing(tmp_path):
    target, b29, _, _, c = world(tmp_path)
    rep = backfill_run(SourceDB(b29), target, 1, "manual", c, dry_run=True)
    assert rep["matched_all"] and not rep["written"]
    assert target.conn.execute("SELECT lineage, run_trigger FROM run WHERE id = 1").fetchone()[0] is None
    for table in ("run_input", "candidate", "seed", "run_response"):
        assert target.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table


def test_refusals_say_why_and_write_nothing(tmp_path):
    target, b29, _, _, c = world(tmp_path)
    src = SourceDB(b29)
    with pytest.raises(BackfillError, match="isn't a live run"):
        backfill_run(src, target, 2, "manual", c)                  # run 2 is a collect
    target.conn.execute("UPDATE run SET started_at = started_at + 3600 WHERE id = 1")
    target.conn.commit()
    with pytest.raises(BackfillError, match="different database"):
        backfill_run(src, target, 1, "manual", c)
    target.conn.execute("UPDATE run SET started_at = started_at - 3600, lineage = 'native' WHERE id = 1")
    target.conn.commit()
    with pytest.raises(BackfillError, match="native lineage"):
        backfill_run(src, target, 1, "manual", c)
    target.conn.execute("UPDATE run SET lineage = NULL WHERE id = 3")
    target.conn.execute("DELETE FROM snapshot WHERE run_id = 3")
    target.conn.commit()
    with pytest.raises(BackfillError, match="no snapshot"):
        backfill_run(src, target, 3, "topoff", c)
    assert target.conn.execute("SELECT COUNT(*) FROM run_input").fetchone()[0] == 0


def test_backup_missing_a_list_the_run_read_fails_cleanly(tmp_path):
    target, b29, _, _, c = world(tmp_path)
    con = sqlite3.connect(b29)                                     # an older or partial backup
    con.execute("DELETE FROM http_cache WHERE key LIKE 'tmdb:/discover/%'")
    con.commit()
    con.close()
    with pytest.raises(BackfillError, match="lacks a response the run read"):
        backfill_run(SourceDB(b29), target, 1, "manual", c)
    assert target.conn.execute("SELECT lineage FROM run WHERE id = 1").fetchone()[0] is None


def test_missing_recommendation_lists_are_404s_and_counted(tmp_path):
    target, b29, _, _, c = world(tmp_path)
    con = sqlite3.connect(b29)
    n = con.execute("DELETE FROM http_cache WHERE key IN (SELECT key FROM http_cache"
                    " WHERE key LIKE 'tmdb:/movie/%/recommendations%' LIMIT 3)").rowcount
    con.commit()
    con.close()
    rep = backfill_run(SourceDB(b29), target, 1, "manual", c, dry_run=True)
    assert n == 3 and rep["missing_recommendation_lists"] >= 3     # treated as [] like the live client's 404


def _llm_answer(prompt):
    """A canned model answer naming titles the fixture's search can resolve (right title and year)."""
    from cycle_fixture import _attrs
    mt = "tv" if "TV" in prompt or "show" in prompt.lower() else "movie"
    ids = range(1200, 1212) if mt == "movie" else range(2140, 2152)
    return {"suggestions": [{"title": _attrs(mt, t)["title"], "year": _attrs(mt, t)["date"].year, "why": "because"}
                            for t in ids]}


def test_llm_answers_come_from_the_backup(tmp_path):
    target, b29, b7, picks, c = world(tmp_path, llm=_llm_answer)
    assert target.conn.execute("SELECT COUNT(*) FROM http_cache WHERE key LIKE 'llm:%'").fetchone()[0] > 0
    for run, trig, src in ((1, "manual", b29), (3, "topoff", b29), (4, "schedule", b7)):
        rep = backfill_run(SourceDB(src), target, run, trig, c)
        assert rep["matched_all"], rep
        assert replay(target, run).identical
    inputs = json.loads(target.conn.execute("SELECT inputs FROM run_input WHERE run_id = 1").fetchone()[0])
    assert any(v["stats"].get("error") is None for v in inputs["llm"].values())   # the LLM was really used
    assert sum(len(v["suggestions"]) for v in inputs["llm"].values()) > 0          # and its titles resolved


def test_llm_answer_missing_from_backup_fails_cleanly(tmp_path):
    target, b29, _, _, c = world(tmp_path, llm=_llm_answer)
    con = sqlite3.connect(b29)
    con.execute("DELETE FROM http_cache WHERE key LIKE 'llm:%'")
    con.commit()
    con.close()
    t0 = time.time()
    with pytest.raises(BackfillError, match="LLM answer"):
        backfill_run(SourceDB(b29), target, 1, "manual", c)
    assert time.time() - t0 < 5                                    # no retry sleep, no network


def test_cli_backfill(tmp_path, monkeypatch, capsys):
    target, b29, b7, _, c = world(tmp_path)
    monkeypatch.setattr(cli, "load_config", lambda p: c.model_copy(update={"data_dir": tmp_path}))
    assert cli.main(["backfill-lineage", "--from-db", str(b29), "--runs", "1:manual,3:topoff", "--dry-run"]) == 0
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert [x["run_id"] for x in lines] == [1, 3] and not any(x["written"] for x in lines)
    assert cli.main(["backfill-lineage", "--from-db", str(b29), "--runs", "1:manual,3:topoff"]) == 0
    capsys.readouterr()
    for bad in (["--runs", "1"], ["--runs", "1:weekly"], ["--runs", "x:manual"]):
        assert cli.main(["backfill-lineage", "--from-db", str(b29), *bad]) == 2
    assert cli.main(["backfill-lineage", "--from-db", str(tmp_path / "engine.db"), "--runs", "1:manual"]) == 2
    assert cli.main(["backfill-lineage", "--from-db", str(tmp_path / "nope.db"), "--runs", "1:manual"]) == 2
    assert cli.main(["backfill-lineage", "--from-db", str(b29), "--runs", "2:manual"]) == 1   # a refusal
    assert "isn't a live run" in capsys.readouterr().out


def test_parse_runs():
    assert parse_runs("1:manual, 3:topoff") == [(1, "manual"), (3, "topoff")]
    with pytest.raises(ValueError):
        parse_runs("1:manual,3")


# ---- added by the T16 test pass ----

def _counts(target, run):
    return {t: target.conn.execute(f"SELECT COUNT(*) FROM {t} WHERE run_id = ?", (run,)).fetchone()[0]
            for t in ("candidate", "candidate_seed", "seed", "run_input")}


def test_backfill_twice_replaces_rows(tmp_path):
    target, b29, _, picks, c = world(tmp_path)
    backfill_run(SourceDB(b29), target, 1, "manual", c)
    first = _counts(target, 1)
    rep = backfill_run(SourceDB(b29), target, 1, "manual", c)       # rerun: lineage 'backfill' is allowed
    assert rep["written"] and rep["matched_all"]
    assert _counts(target, 1) == first                              # replaced, not doubled
    assert replay(target, 1).identical


def test_today_is_the_snapshot_date_like_the_old_engine(tmp_path):
    target, b29, b7, _, c = world(tmp_path)
    backfill_run(SourceDB(b29), target, 1, "manual", c)
    backfill_run(SourceDB(b7), target, 4, "schedule", c)
    today = lambda run: json.loads(target.conn.execute(
        "SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])["today"]
    assert today(1) == "2026-11-29" and today(4) == "2026-12-07"


def test_evening_run_uses_the_utc_collection_date(tmp_path):
    """run_once never passed `today`: the cycle used the snapshot's UTC date. A run at 20:30 Chicago
    collected on the next UTC day, and the backfill must use that date too (discover keys carry it)."""
    c = cfg()
    live = DB(tmp_path / "live.db")
    late = dt.datetime(2026, 11, 29, 20, 30, tzinfo=CST)      # 02:30 UTC on 30 Nov
    run, _ = _live_run(live, c, late)
    _copy(live, tmp_path / "b.db")
    _copy(live, tmp_path / "engine.db")
    target = DB(tmp_path / "engine.db")
    rep = backfill_run(SourceDB(tmp_path / "b.db"), target, run, "manual", c)
    assert rep["matched_all"], rep
    inputs = json.loads(target.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])
    assert inputs["today"] == "2026-11-30"


def test_summary_lists_pick_add_picks_skipped(tmp_path):
    """The summary names a pick with no recommendation row (add_picks skipped it): it's still a recorded
    pick, so caps include it and the replay matches it."""
    def tamper(live, run, results):
        lane = next(r for r in results if r.lane == "movie")
        victim = lane.picks[-1].c.tmdb_id
        live.conn.execute("DELETE FROM recommendation WHERE run_id = ? AND tmdb_id = ?", (run, victim))
        live.conn.commit()
    target, b29, _, picks, c = world(tmp_path, tamper=tamper)
    assert target.conn.execute("SELECT COUNT(*) FROM recommendation WHERE run_id = 1").fetchone()[0] == 6
    rep = backfill_run(SourceDB(b29), target, 1, "manual", c)
    assert rep["lanes"]["movie"]["recorded"] == len(picks[1]["movie"]) and rep["matched_all"], rep
    assert replay(target, 1).identical


def test_summaryless_run_falls_back_to_recommendation_rows(tmp_path):
    def tamper(live, run, results):
        live.conn.execute("UPDATE run SET summary = NULL WHERE id = ?", (run,))
        live.conn.commit()
    target, b29, _, picks, c = world(tmp_path, tamper=tamper)
    rep = backfill_run(SourceDB(b29), target, 1, "manual", c)
    assert rep["matched_all"] and {k: v["recorded"] for k, v in rep["lanes"].items() if v["recorded"]} == \
        {k: len(v) for k, v in picks[1].items() if v}


def test_lineage_none_target_is_backfillable(tmp_path):
    target, b29, _, _, c = world(tmp_path)
    target.conn.execute("UPDATE run SET lineage = 'none', lineage_gaps = '[\"lineage not recorded\"]' WHERE id = 1")
    target.conn.commit()
    rep = backfill_run(SourceDB(b29), target, 1, "manual", c)
    row = target.conn.execute("SELECT lineage, lineage_gaps FROM run WHERE id = 1").fetchone()
    assert rep["written"] and row[0] == "backfill" and "lineage not recorded" not in row[1]


def test_missing_details_is_a_gap(tmp_path):
    target, b29, _, _, c = world(tmp_path)
    con = sqlite3.connect(b29)
    n = con.execute("DELETE FROM http_cache WHERE key IN (SELECT key FROM http_cache"
                    " WHERE key LIKE 'tmdb:/movie/%' AND key NOT LIKE '%/recommendations%' LIMIT 2)").rowcount
    con.commit()
    con.close()
    assert n == 2
    rep = backfill_run(SourceDB(b29), target, 1, "manual", c, dry_run=True)
    assert any("title details missing from the backup" in g for g in rep["gaps"]), rep["gaps"]


def test_extra_replayed_pick_never_shows_picked(tmp_path):
    """The recorded run picked fewer in a lane than its cap allows (summary and rows both trimmed):
    the replay, at the configured cap, picks one more, which is stored as ranked and reported."""
    def tamper(live, run, results):
        lane = next(r for r in results if r.lane == "movie")
        live.conn.execute("DELETE FROM recommendation WHERE run_id = ? AND tmdb_id = ?", (run, lane.picks[-1].c.tmdb_id))
        live.conn.commit()
    target, b29, _, picks, c = world(tmp_path, tamper=tamper)
    con = sqlite3.connect(b29)
    s = json.loads(con.execute("SELECT summary FROM run WHERE id = 1").fetchone()[0])
    gone = s["lanes"]["movie"]["picks"].pop()["tmdb_id"]
    con.execute("UPDATE run SET summary = ? WHERE id = 1", (json.dumps(s),))
    con.commit()
    con.close()
    rep = backfill_run(SourceDB(b29), target, 1, "manual", c)
    assert rep["lanes"]["movie"]["extra"] == [gone] and not rep["matched_all"]
    assert any("fewer than its cap" in g for g in rep["gaps"])
    assert target.conn.execute("SELECT outcome FROM candidate WHERE run_id = 1 AND lane = 'movie' AND tmdb_id = ?",
                               (gone,)).fetchone()[0] == "ranked"


# --- T16 review fixes -----------------------------------------------------------------------------
def _read(path, sql, *args):
    con = sqlite3.connect(path)
    try:
        return con.execute(sql, args).fetchone()[0]
    finally:
        con.close()


def _edit(path, sql, *args):
    con = sqlite3.connect(path)
    con.execute(sql, args)
    con.commit()
    con.close()


def test_row_past_its_max_age_at_run_start_is_a_miss(tmp_path):
    """The run re-fetched a list older than 7 days; if that answer isn't in the backup (a 404 wasn't
    cached), the backup's older copy is not what the run read: it's a miss (recommendations -> [])."""
    target, b29, _, _, c = world(tmp_path)
    key = _read(b29, "SELECT key FROM http_cache WHERE key LIKE 'tmdb:/movie/%/recommendations%' LIMIT 1")
    _edit(b29, "UPDATE http_cache SET fetched_at = ? WHERE key = ?", (NOV29 - dt.timedelta(days=8)).timestamp(), key)
    rep = backfill_run(SourceDB(b29), target, 1, "manual", c)
    assert rep["stale_rows"] >= 1
    from recommender import archive
    assert archive.load(target, 1).get(key) == archive.NOT_FOUND   # replayed as the 404 the run saw


def test_row_refreshed_after_the_run_is_a_gap(tmp_path):
    target, b29, _, _, c = world(tmp_path)
    _edit(b29, "UPDATE http_cache SET fetched_at = ? WHERE key IN (SELECT key FROM http_cache"
               " WHERE key LIKE 'tmdb:/discover/%' LIMIT 2)", (NOV29 + dt.timedelta(hours=5)).timestamp())
    rep = backfill_run(SourceDB(b29), target, 1, "manual", c, dry_run=True)
    assert rep["late_rows"] >= 1 and any("refreshed after the run" in g for g in rep["gaps"])


def test_failed_source_run_is_refused(tmp_path):
    target, b29, _, _, c = world(tmp_path)
    _edit(b29, "UPDATE run SET status = 'failed' WHERE id = 1")
    with pytest.raises(BackfillError, match="didn't finish ok"):
        backfill_run(SourceDB(b29), target, 1, "manual", c)


def test_same_picks_in_a_different_order_isnt_matched(tmp_path):
    target, b29, _, _, c = world(tmp_path)
    s = json.loads(_read(b29, "SELECT summary FROM run WHERE id = 1"))
    s["lanes"]["movie"]["picks"].reverse()
    _edit(b29, "UPDATE run SET summary = ? WHERE id = 1", json.dumps(s))
    rep = backfill_run(SourceDB(b29), target, 1, "manual", c, dry_run=True)
    assert not rep["matched_all"] and rep["lanes"]["movie"]["same_order"] is False
    assert any("different order" in g for g in rep["gaps"])


def test_unreproduced_pick_also_in_another_lane_never_shows_dropped(tmp_path):
    holder = {}

    def tamper(live, run, results):
        _swap_first_pick(live, run, results)
        holder["swap"] = live.swapped
    target, b29, _, _, c = world(tmp_path, tamper=tamper)
    _, recorded_id, _ = holder["swap"]
    backfill_run(SourceDB(b29), target, 1, "manual", c)
    target.conn.execute("INSERT INTO candidate (run_id, lane, media_type, tmdb_id, title, outcome, drop_reason)"
                        " VALUES (1, 'anime_movie', 'movie', ?, 'x', 'dropped', 'not_anime')", (recorded_id,))
    target.conn.commit()
    rec_id = target.conn.execute("SELECT id FROM recommendation WHERE run_id = 1 AND tmdb_id = ?", (recorded_id,)).fetchone()[0]
    out = explain(target, rec_id=rec_id)
    assert out["outcome"] == "picked" and out["drop_reason"] == "not dropped" and out["other_lanes"] == ["anime_movie"]


def test_llm_failed_lane_in_the_run_is_reproduced_as_none(tmp_path):
    """A lane whose LLM call failed in the run (its summary says so) gets no suggestions, as then."""
    target, b29, _, _, c = world(tmp_path, llm=_llm_answer)
    s = json.loads(_read(b29, "SELECT summary FROM run WHERE id = 1"))
    for v in s["lanes"].values():
        v["llm"] = {"error": "unavailable"}
    _edit(b29, "UPDATE run SET summary = ? WHERE id = 1", json.dumps(s))
    _edit(b29, "DELETE FROM http_cache WHERE key LIKE 'llm:%'")        # nothing cached: the calls had failed
    rep = backfill_run(SourceDB(b29), target, 1, "manual", c)    # no refusal (it would be an LLM miss)
    assert rep["written"]
    llm = json.loads(_read(tmp_path / "engine.db", "SELECT inputs FROM run_input WHERE run_id = 1"))["llm"]
    for lane, v in llm.items():
        assert v["suggestions"] == [] and v["stats"]["error"] == "unavailable", lane
    assert replay(target, 1).lanes                                 # replayable from what was recorded


def test_cli_never_migrates_or_creates_the_target(tmp_path, monkeypatch, capsys):
    target, b29, _, _, c = world(tmp_path)
    eng = tmp_path / "engine.db"
    target.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    target.conn.execute("PRAGMA user_version = 3")               # an older engine's database
    target.conn.commit()
    before = hashlib.sha256(eng.read_bytes()).hexdigest()
    monkeypatch.setattr(cli, "load_config", lambda p: c.model_copy(update={"data_dir": tmp_path}))
    assert cli.main(["backfill-lineage", "--from-db", str(b29), "--runs", "1:manual", "--dry-run"]) in (0, 1)
    assert hashlib.sha256(eng.read_bytes()).hexdigest() == before
    assert not list(tmp_path.glob("engine.db.pre-v*"))
    assert cli.main(["backfill-lineage", "--from-db", str(b29), "--runs", "1:manual"]) == 2
    assert "schema v3" in capsys.readouterr().err
    assert not list(tmp_path.glob("engine.db.pre-v*"))
    empty = tmp_path / "none"
    empty.mkdir()
    monkeypatch.setattr(cli, "load_config", lambda p: c.model_copy(update={"data_dir": empty}))
    assert cli.main(["backfill-lineage", "--from-db", str(b29), "--runs", "1:manual", "--dry-run"]) == 2
    assert not (empty / "engine.db").exists()


def test_busy_target_is_a_clean_per_run_error_and_nothing_half_written(tmp_path, monkeypatch, capsys):
    from recommender import db as dbmod
    target, b29, _, _, c = world(tmp_path)
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_S", 0.2)
    monkeypatch.setattr(cli, "load_config", lambda p: c.model_copy(update={"data_dir": tmp_path}))
    holder = sqlite3.connect(tmp_path / "engine.db")
    holder.execute("BEGIN IMMEDIATE")                             # the console holds the write lock
    try:
        assert cli.main(["backfill-lineage", "--from-db", str(b29), "--runs", "1:manual,3:topoff"]) == 1
    finally:
        holder.rollback()
        holder.close()
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert [x["run_id"] for x in lines] == [1, 3] and all("OperationalError" in x["error"] for x in lines)
    check = DB(tmp_path / "engine.db")
    assert check.conn.execute("SELECT COUNT(*) FROM run WHERE lineage IS NOT NULL").fetchone()[0] == 0
    assert check.conn.execute("SELECT COUNT(*) FROM run_response").fetchone()[0] == 0
    assert cli.main(["backfill-lineage", "--from-db", str(b29), "--runs", "1:manual"]) == 0   # a re-run succeeds
