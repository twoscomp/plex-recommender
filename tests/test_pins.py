"""T30: owner blocks and pins in score/select (M3.1 a, b; M3.2). Synthetic titles (cycle fixture) only."""

import json
import sqlite3

import pytest
from cycle_fixture import MOVIE_IDS, TODAY, FakeTmdb, fixture_transport, llm_suggestions, recommended, snapshot
from test_replay import cfg as rcfg

from recommender.db import DB
from recommender.lanes import lane_of_details
from recommender.pipeline import run_cycle
from recommender.rules import PickRules, SeedExclusions, load_pick_rules


EXTRA = 5000                                    # a movie TMDB knows that no source ever nominates


class PinTmdb(FakeTmdb):
    """The fixture's TMDB plus one movie outside every candidate source."""

    def details(self, media_type, tmdb_id):
        if (media_type, tmdb_id) == ("movie", EXTRA):
            for tid in sorted(MOVIE_IDS):
                d = super().details("movie", tid)
                if d and not d.get("adult") and lane_of_details("movie", d) == "movie":
                    return {**d, "id": EXTRA, "title": f"Film {EXTRA}"}
        return super().details(media_type, tmdb_id)


def cycle(tmp_path, pick=None, kids=(), exclusions="default", name="e.db", also_recommended=()):
    d = DB(tmp_path / name)
    ex = SeedExclusions(kids=list(kids)) if exclusions == "default" else exclusions
    return run_cycle(rcfg(), snapshot(), PinTmdb(), d, None, today=TODAY,
                     recommended=recommended() | set(also_recommended),
                     llm_suggestions=llm_suggestions(), exclusions=ex, pick_rules=pick)


def lane(results, name="movie"):
    return next(r for r in results if r.lane == name)


def picks(r):
    return [p.c.key for p in r.picks]


def out_of_pool_movie(results):
    assert ("movie", EXTRA) not in {c.key for r in results for c in r.all_candidates}
    return EXTRA


def soft_dropped_movie(results):
    """A movie-lane candidate a soft filter dropped (votes, rating): a pin overrides those."""
    r = lane(results)
    return next(c.tmdb_id for c in r.all_candidates if c.drop_reason in ("too_few_votes", "low_rating"))


@pytest.fixture
def plain(tmp_path):
    return cycle(tmp_path, name="plain.db")


def test_block_drops(tmp_path, plain):
    top = lane(plain).picks[0].c.key
    r = lane(cycle(tmp_path, PickRules(blocks={top: 1})))
    assert top not in picks(r)
    c = next(c for c in r.all_candidates if c.key == top)
    assert c.drop_reason == "owner_block" and r.drops["owner_block"] == 1
    assert len(r.picks) == len(lane(plain).picks)


def test_pin_replaces_lowest(tmp_path, plain):
    base = lane(plain)
    runner = next(s for s in base.ranked if s.c.key not in picks(base))     # ranked, not picked
    lowest = min(base.picks, key=lambda p: (p.score, -p.c.tmdb_id)).c.key
    r = lane(cycle(tmp_path, PickRules(pins=[(5, "movie", runner.c.key)])))
    assert runner.c.key in picks(r) and lowest not in picks(r)
    assert len(r.picks) == len(base.picks)                                  # the count never grows
    assert set(picks(r)) - {runner.c.key} == set(picks(base)) - {lowest}    # the others are untouched
    pinned = next(p for p in r.picks if p.c.key == runner.c.key)
    assert pinned.slot == "pin" and [p.pick_rank for p in r.picks] == list(range(1, len(r.picks) + 1))
    assert next(c for c in r.all_candidates if c.key == lowest).drop_reason == "displaced_by_pin"
    (eff,) = r.pins
    assert (eff["rule_id"], eff["effect"], eff["displaced"]) == (5, "pinned", lowest)
    outcome = {c.key: o for c, o, _ in r.outcomes()}
    assert outcome[runner.c.key] == "pinned" and outcome[lowest] == "ranked"


def test_pin_already_pick_no_change(tmp_path, plain):
    base = lane(plain)
    r = lane(cycle(tmp_path, PickRules(pins=[(5, "movie", base.picks[-1].c.key)])))
    assert picks(r) == picks(base) and r.pins[0]["effect"] == "already_pick"
    assert all(o != "pinned" for _, o, _ in r.outcomes())


def test_pin_out_of_pool_scored_without_moving_other_scores(tmp_path, plain):
    tid = out_of_pool_movie(plain)
    res = cycle(tmp_path, PickRules(pins=[(5, "movie", ("movie", tid))]))
    r = lane(res)
    assert ("movie", tid) in picks(r)
    c = next(c for c in r.all_candidates if c.key == ("movie", tid))
    assert c.sources == {"pin"} and r.pins[0]["new"]
    pin = next(p for p in r.picks if p.c.key == ("movie", tid))
    assert pin.features and pin.score is not None
    before = {s.c.key: s.score for s in lane(plain).ranked}
    after = {s.c.key: s.score for s in r.ranked}
    assert after == before                                                  # nobody else's score moved
    for other in ("tv", "anime_movie", "anime_tv"):
        assert picks(lane(res, other)) == picks(lane(plain, other))


@pytest.mark.parametrize("case", ["recommended", "kids", "kids_unknown", "lane_mismatch", "blocked", "unknown"])
def test_pin_runtime_hard_rule_skip(tmp_path, plain, case):
    tid = out_of_pool_movie(plain)
    key = ("movie", tid)
    kw = {}
    if case == "recommended":
        kw["also_recommended"] = [key]                                  # picked in an earlier run
        want = "recommended_before"
    elif case == "kids":
        kw["kids"], want = [key], "kids"
    elif case == "kids_unknown":
        kw["exclusions"], want = None, "kids_unknown"
    elif case == "lane_mismatch":
        want = "lane_mismatch"
    elif case == "blocked":
        want = "owner_block"
    else:
        key, want = ("movie", 99_999_999), "tmdb_missing"
    pin_lane = "anime_movie" if case == "lane_mismatch" else "movie"
    pick = PickRules(pins=[(5, pin_lane, key)], blocks={key: 6} if case == "blocked" else {})
    r = lane(cycle(tmp_path, pick, **kw), pin_lane)
    assert r.pins[0]["effect"] == f"skipped:{want}"
    assert key not in picks(r)
    if case not in ("blocked",):
        assert picks(r) == picks(lane(plain, pin_lane))                      # a skipped pin changes nothing


def test_lane_count_never_grows(tmp_path, plain):
    base = lane(plain, "anime_movie")
    assert len(base.picks) == 1                                             # cap 1
    runners = [s.c.key for s in base.ranked if s.c.key not in picks(base)][:2]
    r = lane(cycle(tmp_path, PickRules(pins=[(5, "anime_movie", runners[0]), (6, "anime_movie", runners[1])])),
             "anime_movie")
    assert picks(r) == [runners[0]]
    assert [p["effect"] for p in r.pins] == ["pinned", "skipped:lane_full_of_pins"]


def test_load_pick_rules_and_topoff_ignores_pins(tmp_path):
    from test_rules import CAPS, auto, block, pin  # noqa: F401
    from recommender.rules import Context, add_rule
    d = DB(tmp_path / "e.db")
    for new in (block(1), pin(2, lane="movie")):
        add_rule(d.conn, new, Context(caps=dict(CAPS)), 1.0, auto(new))
    d.conn.commit()
    full = load_pick_rules(d.conn)
    assert full.blocks == {("movie", 1): 1} and full.pins == [(2, "movie", ("movie", 2))]
    top = load_pick_rules(d.conn, with_pins=False)
    assert top.blocks == full.blocks and top.pins == []


def test_topoff_runs_without_pins(tmp_path, monkeypatch):
    from recommender import cli
    from recommender import rules as rmod
    from test_lineage import _fake_run_once_env
    c, db, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    seen = []
    monkeypatch.setattr(rmod, "active_rules", lambda conn: [])
    real = cli.load_pick_rules
    monkeypatch.setattr(cli, "load_pick_rules", lambda conn, **k: seen.append(k) or real(conn, **k))
    cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True, trigger="topoff")
    cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True, trigger="schedule")
    assert seen == [{"with_pins": False}, {"with_pins": True}]


def test_blocks_fail_closed_nothing_added_and_kuma_down(tmp_path, monkeypatch):
    from recommender import act, cli
    from test_lineage import _fake_run_once_env
    c, db, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(act, "add_picks", lambda *a: calls.append(1) or [])
    monkeypatch.setattr(cli, "load_pick_rules",
                        lambda conn, **k: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
    s = cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True)
    assert calls == [] and s["added"] == [] and s["blocks_unknown"]
    assert any("blocks couldn't be loaded" in n and "nothing was added" in n for n in s["rule_notes"])
    sent = []
    monkeypatch.setattr(cli, "_kuma", lambda url, status, msg: sent.append((status, msg)))
    monkeypatch.setattr(cli, "_setup", lambda args: (c, db, clients))
    secrets.kuma_push_url = "http://kuma.invalid/push"
    monkeypatch.setattr(cli.Secrets, "from_env", classmethod(lambda cls: secrets))
    c.dry_run = False

    class A:
        dry_run, no_llm = False, True
    cli.cmd_run(A())
    assert sent[-1][0] == "down" and "owner rules NOT applied" in sent[-1][1]


def test_inputs_roundtrip():
    p = PickRules(blocks={("movie", 1): 3, ("tv", 2): 4}, pins=[(5, "movie", ("movie", 9)), (6, "tv", ("tv", 8))])
    assert PickRules.from_inputs(json.loads(json.dumps(p.to_inputs()))) == p


def test_soft_dropped_pin_is_scored_and_picked(tmp_path, plain):
    tid = soft_dropped_movie(plain)
    r = lane(cycle(tmp_path, PickRules(pins=[(5, "movie", ("movie", tid))])))
    assert ("movie", tid) in picks(r) and not r.pins[0]["new"]
    c = next(c for c in r.all_candidates if c.key == ("movie", tid))
    assert c.drop_reason is None and "pin" in c.sources
    assert {s.c.key: s.score for s in r.ranked} == {s.c.key: s.score for s in lane(plain).ranked}


def test_recorded_run_with_a_pin_replays_and_explains(tmp_path):
    from recommender import archive
    from recommender.archive import Recorder
    from recommender.clients.tmdb import Tmdb
    from recommender.console.views_picks import run_context
    from recommender.explain import explain, replay
    from recommender.lineage import persist_cycle
    plain = cycle(tmp_path, name="plain.db")
    tid = soft_dropped_movie(plain)                                  # the HTTP fixture knows only its own ids
    c = rcfg()
    d = DB(tmp_path / "engine.db")
    snap_run = d.start_run("collect")
    d.save_snapshot(snap_run, snapshot())
    tmdb = Tmdb("secret-key", d, transport=fixture_transport([]), retries=0)
    run = d.start_run("run")
    rec = Recorder()
    tmdb.recorder = rec
    live = run_cycle(c, snapshot(), tmdb, d, None, today=TODAY, recommended=recommended(),
                     llm_suggestions=llm_suggestions(), exclusions=SeedExclusions(kids=[], rules=[]),
                     pick_rules=PickRules(pins=[(5, "movie", ("movie", tid))]))
    tmdb.recorder = None
    assert ("movie", tid) in picks(lane(live))
    persist_cycle(d, run, live, cfg=c, snapshot_run_id=snap_run, trigger="manual")
    archive.save(d, run, rec)
    d.finish_run(run, "ok")
    row = d.conn.execute("SELECT outcome, slot, sources FROM candidate WHERE run_id = ? AND lane = 'movie' AND tmdb_id = ?",
                         (run, tid)).fetchone()
    assert (row["outcome"], row["slot"]) == ("pinned", "pin") and "pin" in json.loads(row["sources"])
    inputs = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])
    assert inputs["v"] == 3 and inputs["owner_rules"]["pins"] == [[5, "movie", "movie", tid]]
    res = replay(d, run)
    assert res.identical, res.diff()
    x = explain(d, run_id=run, media_type="movie", tmdb_id=tid)
    assert x["outcome"] == "pinned" and x["pick"]["slot"] == "pin"
    assert any(p["title"] == f"Film {tid}" for p in run_context(d, run)["picks"])   # the run page lists it


# --- T30 first-pass additions (tester) ---------------------------------------------------------------------

def runners(base, n=None):
    """Ranked-but-not-picked keys of a lane result, best score first."""
    out = [s for s in base.ranked if s.c.key not in picks(base)]
    return out[:n] if n else out


def test_two_pins_in_a_cap_3_lane_displace_the_two_lowest_and_never_a_pin(tmp_path, plain):
    base = lane(plain)
    assert len(base.picks) == 3
    ordered = sorted(base.picks, key=lambda p: (p.score, -p.c.tmdb_id))        # lowest first
    rs = runners(base)
    low_pin = rs[-1]                                                          # the pin that itself scores lowest
    assert low_pin.score < ordered[0].score
    r = lane(cycle(tmp_path, PickRules(pins=[(5, "movie", low_pin.c.key), (6, "movie", rs[0].c.key)])))
    assert len(r.picks) == 3
    assert set(picks(r)) == {low_pin.c.key, rs[0].c.key, ordered[2].c.key}    # only the best original pick survives
    assert [p["displaced"] for p in r.pins] == [ordered[0].c.key, ordered[1].c.key]
    dropped = {c.key: c.drop_reason for c in r.all_candidates}
    assert dropped[ordered[0].c.key] == dropped[ordered[1].c.key] == "displaced_by_pin"
    assert dropped[low_pin.c.key] is None                                      # the first pin was never displaced


def test_three_pins_fill_the_lane_and_a_fourth_is_skipped(tmp_path, plain):
    rs = [s.c.key for s in runners(lane(plain))][:4]
    pins = [(10 + i, "movie", k) for i, k in enumerate(rs)]
    r = lane(cycle(tmp_path, PickRules(pins=pins)))
    assert set(picks(r)) == set(rs[:3]) and len(r.picks) == 3
    assert [p["effect"] for p in r.pins] == ["pinned"] * 3 + ["skipped:lane_full_of_pins"]


def test_pin_fills_a_free_slot_when_the_lane_is_under_its_cap(plain):
    from recommender.score import apply_pins
    base = lane(plain)
    under = list(base.picks[:2])                                              # 2 picks, cap 3
    runner = runners(base)[0]
    res = {"rule_id": 5, "key": runner.c.key, "scored": runner, "skip": None, "new": False}
    out = apply_pins(under, [res], 3)
    assert [p.c.key for p in out][:2] == [p.c.key for p in base.picks[:2]] and out[-1] is runner
    assert len(out) == 3 and res["effect"] == "pinned" and "displaced" not in res
    assert all(p.c.drop_reason != "displaced_by_pin" for p in out)
    assert [p.pick_rank for p in out] == [1, 2, 3]
    res2 = {"rule_id": 5, "key": runner.c.key, "scored": runner, "skip": None, "new": False}
    full = apply_pins(list(base.picks), [res2], 3)                              # the same pin on a full lane displaces
    assert len(full) == 3 and res2["effect"] == "pinned" and "displaced" in res2


@pytest.mark.parametrize("reason", ["too_few_votes", "low_rating", "watched", "excluded_keyword", "short"])
def test_pin_overrides_each_soft_filter_drop(tmp_path, plain, reason):
    r0 = lane(plain)
    cands = [c.tmdb_id for c in r0.all_candidates if c.drop_reason == reason]
    assert cands, f"fixture has no {reason} drop in the movie lane"
    res = lane(cycle(tmp_path, PickRules(pins=[(5, "movie", ("movie", t)) for t in cands[:1]])))
    (eff,) = res.pins
    assert eff["effect"] == "pinned", eff                                     # not skipped by a soft filter
    assert ("movie", cands[0]) in picks(res)
    outcome = {c.key: o for c, o, _ in res.outcomes()}
    assert outcome[("movie", cands[0])] == "pinned"


def test_pin_of_a_hard_dropped_pool_candidate_is_skipped(tmp_path, plain):
    r0 = lane(plain)
    tid = next(c.tmdb_id for c in r0.all_candidates if c.drop_reason == "already_have")
    res = lane(cycle(tmp_path, PickRules(pins=[(5, "movie", ("movie", tid))])))
    assert res.pins[0]["effect"] == "skipped:already_have" and ("movie", tid) not in picks(res)
    assert picks(res) == picks(r0)


def test_pin_of_a_surviving_unpicked_title_keeps_its_score(tmp_path, plain):
    base = lane(plain)
    runner = runners(base)[0]
    r = lane(cycle(tmp_path, PickRules(pins=[(5, "movie", runner.c.key)])))
    assert not r.pins[0]["new"]
    assert next(p for p in r.picks if p.c.key == runner.c.key).score == runner.score


def test_pin_vs_the_new_release_slot(tmp_path, plain):
    base = lane(plain, "tv")
    nr = next(p for p in base.picks if p.slot == "new_release")
    mmr = next(p for p in base.picks if p.slot == "mmr")
    assert nr.score > mmr.score
    runner = runners(base)[0]
    r = lane(cycle(tmp_path, PickRules(pins=[(5, "tv", runner.c.key)])), "tv")
    assert len(r.picks) == 2
    assert nr.c.key in picks(r) and mmr.c.key not in picks(r)                  # the lowest score goes, the slot stays
    assert next(p for p in r.picks if p.c.key == nr.c.key).slot == "new_release"
    assert next(p for p in r.picks if p.c.key == runner.c.key).slot == "pin"
    # pinning the new-release candidate itself: it is already a pick, nothing moves
    r2 = lane(cycle(tmp_path, PickRules(pins=[(5, "tv", nr.c.key)]), name="n.db"), "tv")
    assert r2.pins[0]["effect"] == "already_pick" and picks(r2) == picks(base)


def test_a_pinned_new_release_title_is_a_pin_not_a_slot_pick(tmp_path, plain):
    base = lane(plain, "anime_tv")                                            # cap 1, its pick is a new release
    other = [s for s in base.ranked if s.c.key not in picks(base)]
    assert other
    r = lane(cycle(tmp_path, PickRules(pins=[(5, "anime_tv", other[0].c.key)])), "anime_tv")
    assert picks(r) == [other[0].c.key] and r.picks[0].slot == "pin" and len(r.picks) == 1


@pytest.mark.parametrize("name", ["movie", "tv", "anime_movie", "anime_tv"])
def test_block_in_every_lane_drops_and_refills(tmp_path, plain, name):
    base = lane(plain, name)
    top = base.picks[0].c.key
    r = lane(cycle(tmp_path, PickRules(blocks={top: 9}), name=f"b_{name}.db"), name)
    assert top not in picks(r) and len(r.picks) == min(len(base.picks), len(r.ranked))
    c = next(c for c in r.all_candidates if c.key == top)
    assert c.drop_reason == "owner_block"
    assert {o for k_, o in [(c.key, o) for c, o, _ in r.outcomes()] if k_ == top} == {"dropped"}
    assert r.drops["owner_block"] == 1


def test_block_beats_a_pin_of_a_pool_title(tmp_path, plain):
    runner = runners(lane(plain))[0].c.key
    r = lane(cycle(tmp_path, PickRules(blocks={runner: 6}, pins=[(5, "movie", runner)])))
    assert r.pins[0]["effect"] == "skipped:owner_block" and runner not in picks(r)
    assert picks(r) == picks(lane(plain))
    assert next(c for c in r.all_candidates if c.key == runner).drop_reason == "owner_block"


def test_block_of_a_current_pick_while_another_title_is_pinned(tmp_path, plain):
    base = lane(plain)
    top, runner = base.picks[0].c.key, runners(base)[0].c.key
    r = lane(cycle(tmp_path, PickRules(blocks={top: 9}, pins=[(5, "movie", runner)])))
    assert top not in picks(r) and runner in picks(r) and len(r.picks) == 3


def test_a_blocked_title_is_never_a_displacement_victim_or_pin_in_other_lanes(tmp_path, plain):
    blocked = {lane(plain, n).picks[0].c.key: i for i, n in enumerate(["movie", "tv", "anime_movie", "anime_tv"], 1)}
    res = cycle(tmp_path, PickRules(blocks=blocked))
    assert all(set(picks(r)).isdisjoint(blocked) for r in res)


# --- persistence, console, explain, replay -----------------------------------------------------------------

def recorded(tmp_path, pick, kind="run", name="engine.db"):
    from recommender import archive
    from recommender.archive import Recorder
    from recommender.clients.tmdb import Tmdb
    from recommender.lineage import persist_cycle
    c = rcfg()
    d = DB(tmp_path / name)
    snap_run = d.start_run("collect")
    d.save_snapshot(snap_run, snapshot())
    tmdb = Tmdb("secret-key", d, transport=fixture_transport([]), retries=0)
    run = d.start_run(kind)
    rec = Recorder()
    tmdb.recorder = rec
    live = run_cycle(c, snapshot(), tmdb, d, None, today=TODAY, recommended=recommended(),
                     llm_suggestions=llm_suggestions(), exclusions=SeedExclusions(kids=[], rules=[]), pick_rules=pick)
    tmdb.recorder = None
    persist_cycle(d, run, live, cfg=c, snapshot_run_id=snap_run, trigger="manual" if kind == "run" else None)
    archive.save(d, run, rec)
    d.finish_run(run, "ok")
    return d, run, live


def test_explain_a_displaced_pick_says_displaced_by_pin(tmp_path, plain):
    from recommender.explain import explain
    base = lane(plain)
    lowest = min(base.picks, key=lambda p: (p.score, -p.c.tmdb_id)).c
    runner = runners(base)[0].c
    d, run, _ = recorded(tmp_path, PickRules(pins=[(5, "movie", runner.key)]))
    x = explain(d, run_id=run, media_type="movie", tmdb_id=lowest.tmdb_id)
    assert x["outcome"] == "ranked" and x["drop_reason"] == "displaced_by_pin"
    y = explain(d, run_id=run, media_type="movie", tmdb_id=runner.tmdb_id)
    assert y["outcome"] == "pinned" and y["pick"]["slot"] == "pin" and y["pick"]["order"] >= 1
    assert "drop_reason" not in y or y["drop_reason"] in (None, "not dropped")


def test_block_recorded_and_explained_as_owner_block(tmp_path, plain):
    from recommender.explain import explain, replay
    top = lane(plain).picks[0].c.key
    d, run, _ = recorded(tmp_path, PickRules(blocks={top: 9}))
    x = explain(d, run_id=run, media_type="movie", tmdb_id=top[1])
    assert x["outcome"] == "dropped" and x["drop_reason"] == "owner_block"
    assert replay(d, run).identical


def test_not_live_list_and_run_page_include_pinned(tmp_path, plain):
    import time
    from fastapi.testclient import TestClient
    from test_web import BASE, _cfg, _secrets
    from recommender.console.main import build
    from recommender.console.views_picks import picks_context, run_context
    runner = runners(lane(plain))[0].c
    d, run, _ = recorded(tmp_path, PickRules(pins=[(5, "movie", runner.key)]), kind="dry-run")
    ctx = picks_context(d, live=False, now=time.time())
    assert runner.title in {r["title"] for r in ctx["rows"]}
    assert runner.title in {p["title"] for p in run_context(d, run)["picks"]}
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    client = TestClient(app, base_url=BASE)
    assert runner.title in client.get("/picks?live=0").text
    page = client.get(f"/runs/{run}").text
    assert runner.title in page and "Not live" in page


def test_dry_run_applies_pins_and_blocks(tmp_path, monkeypatch, plain):
    from test_exclusions import _dry
    base = lane(plain)
    top, runner = base.picks[0].c.key, runners(base)[0].c.key
    pick = PickRules(blocks={top: 9}, pins=[(5, "movie", runner)])
    monkeypatch.setattr(cli_module(), "load_pick_rules", lambda conn, **k: pick)
    d, run, seen, report = _dry(tmp_path, monkeypatch, {**snapshot(), "kids": {"keys": [], "unresolved": 0}})
    assert seen["pick_rules"] is pick
    rows = {(r["tmdb_id"]): (r["outcome"], r["drop_reason"]) for r in d.conn.execute(
        "SELECT tmdb_id, outcome, drop_reason FROM candidate WHERE run_id = ? AND lane = 'movie'", (run,))}
    assert rows[top[1]] == ("dropped", "owner_block") and rows[runner[1]][0] == "pinned"
    inputs = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])
    assert inputs["owner_rules"]["blocks"] == [["movie", top[1], 9]]


def test_dry_run_with_unloadable_rules_runs_and_says_so(tmp_path, monkeypatch):
    from test_exclusions import _dry
    monkeypatch.setattr(cli_module(), "load_pick_rules",
                        lambda conn, **k: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
    d, run, seen, report = _dry(tmp_path, monkeypatch, snapshot())
    assert seen["pick_rules"] is None and "owner rules NOT applied" in report
    assert "locked" not in report                                              # the error text isn't echoed


def cli_module():
    from recommender import cli
    return cli


def _kuma_run(tmp_path, monkeypatch, *, dry, fail_load, cmd="run"):
    from recommender import act, cli
    from test_lineage import _fake_run_once_env
    c, db, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    added = []
    monkeypatch.setattr(act, "add_picks", lambda *a: added.append(1) or [])
    if fail_load:
        monkeypatch.setattr(cli, "load_pick_rules",
                            lambda conn, **k: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
    sent = []
    monkeypatch.setattr(cli, "_kuma", lambda url, status, msg: sent.append((status, msg)))
    monkeypatch.setattr(cli, "_setup", lambda args: (c, db, clients))
    secrets.kuma_push_url = "http://kuma.invalid/push"
    monkeypatch.setattr(cli.Secrets, "from_env", classmethod(lambda cls: secrets))
    c.dry_run = False

    class A:
        dry_run, no_llm, to = dry, True, []
    (cli.cmd_run if cmd == "run" else cli.cmd_topoff)(A())
    return sent, added


@pytest.mark.parametrize("dry,fail_load,status,adds", [(False, True, "down", 0), (True, True, "up", 0),
                                                        (False, False, "up", 1)])
def test_kuma_down_only_for_live_runs_with_unknown_blocks(tmp_path, monkeypatch, dry, fail_load, status, adds):
    sent, added = _kuma_run(tmp_path, monkeypatch, dry=dry, fail_load=fail_load)
    assert sent[-1][0] == status, sent
    assert len(added) == adds


def test_kuma_down_for_topoff_with_unknown_blocks(tmp_path, monkeypatch):
    sent, added = _kuma_run(tmp_path, monkeypatch, dry=False, fail_load=True, cmd="topoff")
    assert added == [] and sent[-1][0] == "down"


def test_topoff_applies_blocks_but_not_pins(tmp_path, monkeypatch):
    from recommender import cli, rules as rmod
    from test_lineage import _fake_run_once_env
    c, db, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    seen = []
    full = PickRules(blocks={("movie", 1): 3}, pins=[(5, "movie", ("movie", 2))])

    def fake(conn, with_pins=True):
        return PickRules(blocks=dict(full.blocks), pins=list(full.pins) if with_pins else [])
    monkeypatch.setattr(cli, "load_pick_rules", fake)
    monkeypatch.setattr(cli, "run_cycle", lambda *a, **k: seen.append(k["pick_rules"]) or [])
    monkeypatch.setattr(cli, "record_lineage", lambda *a, **k: None)
    monkeypatch.setattr(cli.archive, "record_run", lambda *a, **k: None)
    monkeypatch.setattr(cli, "record_baseline", lambda *a, **k: None)
    cli.run_once(c, db, clients, secrets, dry_run=True, no_llm=True, trigger="topoff")
    assert seen[0].blocks == full.blocks and seen[0].pins == []


def test_replay_of_a_v3_run_with_blocks_and_pins_is_identical_even_after_the_live_rules_change(tmp_path, plain):
    from recommender.explain import replay
    base = lane(plain)
    top, runner = base.picks[0].c.key, runners(base)[0].c.key
    d, run, live = recorded(tmp_path, PickRules(blocks={top: 9}, pins=[(5, "movie", runner)]))
    res = replay(d, run)
    assert res.identical, res.diff()
    assert res.lanes["movie"]["replayed"] == [p.c.tmdb_id for p in lane(live).picks]
    assert runner[1] in res.lanes["movie"]["replayed"] and top[1] not in res.lanes["movie"]["replayed"]


def test_replay_really_uses_the_recorded_owner_rules(tmp_path, plain):
    from recommender.explain import ReplayUnavailable, replay
    from test_replay import _edit_inputs
    base = lane(plain)
    top, runner = base.picks[0].c.key, runners(base)[0].c.key
    d, run, _ = recorded(tmp_path, PickRules(blocks={top: 9}, pins=[(5, "movie", runner)]))
    assert replay(d, run).identical
    _edit_inputs(d, run, lambda i: i.update(owner_rules={"blocks": i["owner_rules"]["blocks"], "pins": []}))
    res = replay(d, run)                                                                  # strip only the pin
    assert not res.identical and any("movie" in x for x in res.diff())
    _edit_inputs(d, run, lambda i: i.update(owner_rules={"blocks": [], "pins": []}))     # strip both
    try:
        assert not replay(d, run).identical        # the blocked title is back, whose details were never archived,
    except ReplayUnavailable:                      # so ReplayUnavailable is the honest alternative
        pass
    _edit_inputs(d, run, lambda i: i.pop("owner_rules"))                                  # v3 without them
    with pytest.raises(ReplayUnavailable, match="owner rules"):
        replay(d, run)
    _edit_inputs(d, run, lambda i: i.update(owner_rules={"blocks": [["movie", "x", 1]], "pins": []}))
    with pytest.raises(ReplayUnavailable):                                                # malformed: no traceback
        replay(d, run)


def test_replay_of_a_v2_run_without_owner_rules_still_works(tmp_path, plain):
    from recommender.explain import replay
    from test_replay import _edit_inputs
    d, run, _ = recorded(tmp_path, None)                                                  # no rules: v2 shape
    _edit_inputs(d, run, lambda i: (i.update(v=2), i.pop("owner_rules", None)))
    assert replay(d, run).identical



# --- T30 review fixes --------------------------------------------------------------------------------
def test_a_pin_that_is_already_a_pick_is_never_displaced_by_a_later_pin(tmp_path, plain):
    base = lane(plain)
    lowest = min(base.picks, key=lambda p: (p.score, -p.c.tmdb_id)).c.key
    runner = next(s for s in base.ranked if s.c.key not in picks(base)).c.key
    r = lane(cycle(tmp_path, PickRules(pins=[(5, "movie", lowest), (6, "movie", runner)])))
    assert lowest in picks(r) and runner in picks(r) and len(r.picks) == len(base.picks)
    assert [p["effect"] for p in r.pins] == ["already_pick", "pinned"]
    reverse = lane(cycle(tmp_path, PickRules(pins=[(5, "movie", runner), (6, "movie", lowest)]), name="rev.db"))
    assert set(picks(reverse)) == set(picks(r))                         # rule order doesn't matter


def test_skipped_pin_leaves_the_candidate_and_drop_counts_as_they_were(tmp_path, plain):
    base = lane(plain, "anime_movie")
    dropped = next(c for c in base.all_candidates if c.drop_reason in ("too_few_votes", "low_rating"))
    runner = next(s.c.key for s in base.ranked if s.c.key not in picks(base))
    r = lane(cycle(tmp_path, PickRules(pins=[(5, "anime_movie", runner), (6, "anime_movie", dropped.key)])),
             "anime_movie")
    assert [p["effect"] for p in r.pins] == ["pinned", "skipped:lane_full_of_pins"]
    c = next(c for c in r.all_candidates if c.key == dropped.key)
    assert c.drop_reason == dropped.drop_reason and "pin" not in c.sources
    assert r.drops == base.drops


def test_pinned_soft_drop_leaves_the_drop_counts(tmp_path, plain):
    base = lane(plain)
    dropped = next(c for c in base.all_candidates if c.drop_reason in ("too_few_votes", "low_rating"))
    r = lane(cycle(tmp_path, PickRules(pins=[(5, "movie", dropped.key)])))
    assert r.drops.get(dropped.drop_reason, 0) == base.drops[dropped.drop_reason] - 1


def test_every_pin_records_the_pin_source_and_a_reason(tmp_path, plain):
    base = lane(plain)
    runner = next(s for s in base.ranked if s.c.key not in picks(base)).c.key
    for key, name in ((runner, "a.db"), (("movie", EXTRA), "b.db")):
        r = lane(cycle(tmp_path, PickRules(pins=[(5, "movie", key)]), name=name))
        p = next(p for p in r.picks if p.c.key == key)
        assert "pin" in p.c.sources and p.reason


@pytest.mark.parametrize("case, want", [("have", "already_have"), ("have_tvdb", "already_have"), ("adult", "adult"),
                                        ("no_tvdb", "no_tvdb_id"), ("unreleased", "not_released")])
def test_more_runtime_skips(tmp_path, monkeypatch, case, want):
    from recommender.score import Exclusions, score_pins
    from recommender.profile import TasteProfile
    d = {"id": 7, "genres": [{"id": 18}], "original_language": "en", "release_date": "2000-01-01",
         "vote_average": 7.0, "vote_count": 100}
    mt, pin_lane = ("tv", "tv") if case in ("have_tvdb", "no_tvdb") else ("movie", "movie")
    if mt == "tv":
        d = {**d, "name": "S", "status": "Ended", "last_episode_to_air": {"season_number": 1, "episode_number": 5},
             "external_ids": {"tvdb_id": None if case == "no_tvdb" else 77}}
    if case == "adult":
        d["adult"] = True
    if case == "unreleased":
        d["release_date"] = "2099-01-01"

    class T:
        def details(self, m, t):
            return d

        def recommendations(self, *a):
            return []
    ex = Exclusions(have={(mt, 7)} if case == "have" else set(), have_tvdb={77} if case == "have_tvdb" else set(),
                    watched=set(), recommended=set())
    prof = TasteProfile(lane=pin_lane, generated_at="", users_counted=0, genres={}, languages={}, decades={},
                        asian_affinity=0.0, media_mix={}, user_shares=[])
    (res,) = score_pins(pin_lane, [(5, (mt, 7))], [], [], prof, T(), ex, rcfg(), TODAY, {}, kids=set())
    assert res["skip"] == want


def test_pin_for_a_lane_this_config_doesnt_run_is_reported(tmp_path, plain):
    c = rcfg()
    c.output.lanes["anime_tv"].cap = 0
    d = DB(tmp_path / "x.db")
    res = run_cycle(c, snapshot(), PinTmdb(), d, None, today=TODAY, recommended=recommended(),
                    llm_suggestions=llm_suggestions(), exclusions=SeedExclusions(kids=[]),
                    pick_rules=PickRules(pins=[(9, "anime_tv", ("tv", 2001))]))
    found = [p for r in res for p in r.pins if p["rule_id"] == 9]
    assert found and found[0]["effect"] == "skipped:lane_not_configured" and found[0]["lane"] == "anime_tv"


def test_out_of_pool_pin_replays_from_the_archive(tmp_path, monkeypatch):
    import cycle_fixture

    from recommender import archive
    from recommender.archive import Recorder
    from recommender.clients.tmdb import Tmdb
    from recommender.explain import replay
    from recommender.lineage import persist_cycle
    monkeypatch.setattr(cycle_fixture, "FakeTmdb", PinTmdb)          # the HTTP fixture serves the extra movie too
    c = rcfg()
    d = DB(tmp_path / "engine.db")
    snap_run = d.start_run("collect")
    d.save_snapshot(snap_run, snapshot())
    tmdb = Tmdb("secret-key", d, transport=fixture_transport([]), retries=0)
    run = d.start_run("run")
    rec = Recorder()
    tmdb.recorder = rec
    live = run_cycle(c, snapshot(), tmdb, d, None, today=TODAY, recommended=recommended(),
                     llm_suggestions=llm_suggestions(), exclusions=SeedExclusions(kids=[], rules=[]),
                     pick_rules=PickRules(pins=[(5, "movie", ("movie", EXTRA))]))
    tmdb.recorder = None
    assert ("movie", EXTRA) in picks(lane(live))
    persist_cycle(d, run, live, cfg=c, snapshot_run_id=snap_run, trigger="manual")
    archive.save(d, run, rec)
    d.finish_run(run, "ok")
    d.conn.execute("UPDATE http_cache SET body = '{}'")                # replay must use the archive
    d.conn.commit()
    res = replay(d, run)
    assert res.identical, res.diff()


def test_serve_pushes_down_when_blocks_are_unknown(tmp_path, monkeypatch):
    import datetime as dt

    from test_cli import simulate

    from recommender.feedback.schedule import TZ
    start = dt.datetime(2026, 12, 7, 9, 59, tzinfo=TZ)
    _, kuma, _ = simulate(tmp_path, monkeypatch, start, days=0.1,
                          summary={"lanes": {}, "added": [], "blocks_unknown": True,
                                   "rule_notes": ["owner rules NOT applied: blocks couldn't be loaded (X), so nothing was added"]})
    assert kuma and kuma[-1][1] == "down" and "owner rules NOT applied" in kuma[-1][2]


def test_topoff_with_an_active_pin_in_the_db_passes_no_pins(tmp_path, monkeypatch):
    from test_lineage import _fake_run_once_env
    from test_rules import CAPS, auto, pin

    from recommender import cli
    from recommender.rules import Context, add_rule
    c, db, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    add_rule(db.conn, pin(2, lane="movie"), Context(caps=dict(CAPS)), 1.0, auto(pin(2, lane="movie")))
    db.conn.commit()
    seen = []
    real = cli.run_cycle
    monkeypatch.setattr(cli, "run_cycle", lambda *a, **k: seen.append(k.get("pick_rules")) or real(*a, **k))
    cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True, trigger="topoff")
    cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True, trigger="manual")
    assert seen[0].pins == [] and seen[1].pins == [(1, "movie", ("movie", 2))]



def test_kids_rule_applies_to_a_pin_that_survived_the_filters(tmp_path, plain):
    base = lane(plain)
    runner = next(s for s in base.ranked if s.c.key not in picks(base)).c.key
    unknown = lane(cycle(tmp_path, PickRules(pins=[(5, "movie", runner)]), exclusions=None, name="u.db"))
    assert unknown.pins[0]["effect"] == "skipped:kids_unknown" and runner not in picks(unknown)
    kid = lane(cycle(tmp_path, PickRules(pins=[(5, "movie", runner)]), kids=[runner], name="k.db"))
    assert kid.pins[0]["effect"] == "skipped:kids"
