"""T32: the before/after preview (M3.3, G2). Synthetic titles (cycle fixture) only."""

import json
import time

import pytest
from cycle_fixture import fixture_transport
from test_replay import cfg as rcfg, recorded_run

from recommender.clients.tmdb import Tmdb
from recommender.preview import PROPOSED_ID, held_llm, preview, prune_previews


def setup(tmp_path):
    d, run, live = recorded_run(tmp_path)                       # a live run with LLM suggestions recorded
    calls = []
    return d, run, live, Tmdb("secret-key", d, transport=fixture_transport(calls), retries=0), calls


def lane_of(res, name="movie"):
    return next(r for r in res if r.lane == name)


def test_diff_picks_and_movers(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    top = lane_of(live).picks[0].c.key
    out = preview(d, rcfg(), tmdb, add={"kind": "block", "media_type": top[0], "tmdb_id": top[1]})
    m = out["lanes"]["movie"]
    assert m["changed"] and list(top) in [p["key"] for p in m["before"]] and list(top) not in [p["key"] for p in m["after"]]
    assert len(m["after"]) == len(m["before"])
    assert all(not v["changed"] for k, v in out["lanes"].items() if k != "movie")   # a movie block moves only Movies
    for mv in m["movers"]:
        assert mv["why"] and (mv["rank_before"] != mv["rank_after"])


def test_llm_held_constant(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    sugg, when = held_llm(d)
    assert when and sugg == {r.lane: r.suggestions for r in live}
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18})
    inputs = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (out["run_id"],)).fetchone()[0])
    assert {lane: v["suggestions"] for lane, v in inputs["llm"].items()} == sugg
    assert out["llm_held_from"] == when


def test_no_llm_calls(tmp_path, monkeypatch):
    from recommender import llm as llm_mod
    d, run, live, tmdb, _ = setup(tmp_path)
    monkeypatch.setattr(llm_mod.LlmSource, "suggestions", lambda *a, **k: (_ for _ in ()).throw(AssertionError("LLM called")))
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18})
    stats = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (out["run_id"],)).fetchone()[0])["llm"]
    assert all(v["stats"]["source"] == "given" for v in stats.values())


def test_under_10s_fixture_with_a_cold_tmdb_miss(tmp_path):
    d, run, live, tmdb, calls = setup(tmp_path)
    d.conn.execute("DELETE FROM http_cache WHERE key = (SELECT key FROM http_cache WHERE key LIKE '%recommendations%' LIMIT 1)")
    d.conn.commit()
    t = time.monotonic()
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18})
    assert time.monotonic() - t < 10 and out["seconds"] < 10
    assert calls                                                 # the miss was fetched (cache-first, fetch on a miss)


def test_preview_persisted_kind_preview_and_pruned_30d(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18})
    r = d.conn.execute("SELECT kind, status, summary FROM run WHERE id = ?", (out["run_id"],)).fetchone()
    assert (r["kind"], r["status"]) == ("preview", "ok") and json.loads(r["summary"])["preview"]["lanes"]
    assert d.conn.execute("SELECT COUNT(*) FROM candidate WHERE run_id = ?", (out["run_id"],)).fetchone()[0] > 0
    assert prune_previews(d, now=time.time()) == 0               # a fresh preview keeps its rows
    n = prune_previews(d, now=time.time() + 31 * 86400)
    assert n > 0 and d.conn.execute("SELECT COUNT(*) FROM candidate WHERE run_id = ?", (out["run_id"],)).fetchone()[0] == 0
    assert json.loads(d.conn.execute("SELECT summary FROM run WHERE id = ?", (out["run_id"],)).fetchone()[0])["preview"]
    assert d.conn.execute("SELECT COUNT(*) FROM candidate WHERE run_id = ?", (run,)).fetchone()[0] > 0   # live runs untouched


def test_preview_adds_nothing_and_uses_up_no_pin(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    before = d.conn.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0]
    runner = next(s.c.key for s in lane_of(live).ranked if s.c.key not in {p.c.key for p in lane_of(live).picks})
    out = preview(d, rcfg(), tmdb, add={"kind": "pin", "media_type": runner[0], "tmdb_id": runner[1], "lane": "movie"})
    assert d.conn.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0] == before
    m = out["lanes"]["movie"]
    assert list(runner) in [p["key"] for p in m["after"]] or any("pin would be skipped" in n for n in m["notes"])


def test_genre_exclusion_that_empties_a_lane_says_so(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 16}, persist=False)   # Animation
    notes = [n for v in out["lanes"].values() for n in v["notes"]]
    assert any("taste profile empty" in n for n in notes) and out["run_id"] is None


def test_preview_of_removing_a_rule(tmp_path):
    from test_rules import CAPS, auto, block

    from recommender.rules import Context, add_rule
    d, run, live, tmdb, _ = setup(tmp_path)
    top = lane_of(live).picks[0].c.key
    rid = add_rule(d.conn, block(top[1], mt=top[0]), Context(caps=dict(CAPS)), 1.0,
                   {"id": top[1], "title": "T", "genres": []})
    d.conn.commit()
    out = preview(d, rcfg(), tmdb, remove_id=rid, persist=False)
    m = out["lanes"]["movie"]
    assert list(top) in [p["key"] for p in m["after"]] and list(top) not in [p["key"] for p in m["before"]]


def test_no_snapshot_is_a_clear_error(tmp_path):
    from recommender.db import DB
    d = DB(tmp_path / "e.db")
    with pytest.raises(LookupError, match="no snapshot yet"):
        preview(d, rcfg(), None, add={"kind": "seed_genre", "genre_id": 18})


# ---- first-pass additions (tester): probes beyond the builder's tests -----------------------------

import httpx

from recommender.clients.tmdb import CONSOLE_PREFIX, ConsoleCacheView
from recommender.console.views_picks import picks_context, run_context, why_context
from recommender.explain import explain
from recommender.lineage import persist_cycle
from recommender.preview import diff_cycles, with_change


def kids_known(d, keys=()):
    """The snapshot as a collect after T29 stores it: kids labels read (pins need that or fail closed)."""
    row = d.conn.execute("SELECT run_id, body FROM snapshot ORDER BY run_id DESC LIMIT 1").fetchone()
    body = json.loads(row["body"])
    body["kids"] = {"keys": [list(k) for k in keys], "unresolved": 0}
    d.conn.execute("UPDATE snapshot SET body = ? WHERE run_id = ?", (json.dumps(body), row["run_id"]))
    d.conn.commit()


def runner_up(live, lane="movie", n=0):
    r = lane_of(live, lane)
    picked = {p.c.key for p in r.picks}
    return [s.c.key for s in r.ranked if s.c.key not in picked][n]


def picks_of(out, lane="movie", side="after"):
    return [tuple(p["key"]) for p in out["lanes"][lane][side]]


def tables(d, *names):
    return {n: [tuple(r) for r in d.conn.execute(f"SELECT * FROM {n} ORDER BY 1, 2")] for n in names}


def test_no_live_run_with_llm_suggestions_notes_it_and_does_not_crash(tmp_path, monkeypatch):
    from recommender import llm as llm_mod
    d, run, live = recorded_run(tmp_path, kind="dry-run")          # only a dry run exists: no live run at all
    tmdb = Tmdb("secret-key", d, transport=fixture_transport([]), retries=0)
    monkeypatch.setattr(llm_mod.LlmSource, "suggestions", lambda *a, **k: (_ for _ in ()).throw(AssertionError("LLM called")))
    assert held_llm(d) == ({}, None)
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18})
    assert out["llm_held_from"] is None
    assert any("No live run has recorded LLM suggestions" in n for n in out["notes"])
    assert set(out["lanes"]) == {"movie", "tv", "anime_movie", "anime_tv"}
    assert out["run_id"] is not None


def test_failed_or_dry_runs_never_supply_the_held_llm(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    want, when = held_llm(d)
    bad = d.start_run("run")                                       # a later live run that failed
    d.conn.execute("INSERT INTO run_input (run_id, config, inputs, config_hash) VALUES (?, '{}', ?, 'x')",
                   (bad, json.dumps({"llm": {"movie": {"suggestions": [{"title": "X"}]}}})))
    d.finish_run(bad, "failed")
    dry = d.start_run("dry-run")
    d.conn.execute("INSERT INTO run_input (run_id, config, inputs, config_hash) VALUES (?, '{}', ?, 'x')",
                   (dry, json.dumps({"llm": {"movie": {"suggestions": [{"title": "Y"}]}}})))
    d.finish_run(dry, "ok")
    assert held_llm(d) == (want, when)


@pytest.mark.parametrize("inputs", ["not json {", "null", "[]", "42", '{"llm": []}', '{"llm": "x"}',
                                    '{"llm": {"movie": 5}}', '{"llm": {"movie": null}}'])
def test_malformed_latest_live_inputs_means_no_llm_not_a_crash(tmp_path, inputs):
    d, run, live, tmdb, _ = setup(tmp_path)
    d.conn.execute("UPDATE run_input SET inputs = ? WHERE run_id = ?", (inputs, run))
    d.conn.commit()
    sugg, when = held_llm(d)
    assert sugg == {} or sugg == {"movie": []}                     # nothing usable: no suggestions, not an error
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18}, persist=False)
    assert set(out["lanes"]) == {"movie", "tv", "anime_movie", "anime_tv"}


@pytest.mark.parametrize("sugg", ['"abc"', "[1, 2]", "[null]"])
def test_malformed_suggestion_entries_do_not_crash(tmp_path, sugg):
    d, run, live, tmdb, _ = setup(tmp_path)
    d.conn.execute("UPDATE run_input SET inputs = ? WHERE run_id = ?",
                   (json.dumps({"llm": {"movie": {"suggestions": json.loads(sugg)}}}), run))
    d.conn.commit()
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18}, persist=False)
    assert "movie" in out["lanes"]


def test_a_run_without_an_llm_section_says_so_not_that_it_was_held(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    d.conn.execute("UPDATE run_input SET inputs = '{}' WHERE run_id = ?", (run,))
    d.conn.commit()
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18}, persist=False)
    # the owner must not be told LLM picks were held when the latest run recorded none
    assert out["llm_held_from"] is None or any("LLM" in n for n in out["notes"])


def rule_dict(kind, live):
    top = lane_of(live).picks[0].c.key
    run_up = runner_up(live)
    return {"block": {"kind": "block", "media_type": top[0], "tmdb_id": top[1]},
            "pin": {"kind": "pin", "media_type": run_up[0], "tmdb_id": run_up[1], "lane": "movie"},
            "seed_title": {"kind": "seed_title", "media_type": "movie",
                           "tmdb_id": lane_of(live).profile.seeds[0].tmdb_id},
            "seed_genre": {"kind": "seed_genre", "genre_id": 27}}[kind]


@pytest.mark.parametrize("kind", ["block", "pin", "seed_title", "seed_genre"])
def test_adding_and_removing_a_rule_are_mirror_images(tmp_path, kind):
    """Each rule kind changes this week's picks or runner-ups, and removing the saved rule reverses it exactly."""
    from test_rules import CAPS, auto

    from recommender.rules import Context, add_rule
    d, run, live, tmdb, _ = setup(tmp_path)
    kids_known(d)
    new = rule_dict(kind, live)
    added = preview(d, rcfg(), tmdb, add=new, persist=False)
    m = added["lanes"]["movie"]
    assert m["changed"] or m["movers"], f"{kind}: the preview shows no effect at all"
    if kind == "block":
        assert new["tmdb_id"] in [k[1] for k in picks_of(added, side="before")]
        assert new["tmdb_id"] not in [k[1] for k in picks_of(added)]
    if kind == "pin":
        assert (new["media_type"], new["tmdb_id"]) in picks_of(added) and m["changed"]
    rid = add_rule(d.conn, new, Context(caps=dict(CAPS)), 1.0, auto(new) or {"id": 0, "title": "G", "genres": []})
    d.conn.commit()
    removed = preview(d, rcfg(), tmdb, remove_id=rid, persist=False)
    for lane in added["lanes"]:                                    # one rule only: the two previews mirror
        assert picks_of(removed, lane, "before") == picks_of(added, lane, "after"), (kind, lane)
        assert picks_of(removed, lane, "after") == picks_of(added, lane, "before"), (kind, lane)
    if len(m["movers"]) < 10 and len(removed["lanes"]["movie"]["movers"]) < 10:    # the list is capped at 10
        assert {(m_["rank_before"], m_["rank_after"]) for m_ in removed["lanes"]["movie"]["movers"]} == \
               {(m_["rank_after"], m_["rank_before"]) for m_ in m["movers"]}


def test_blocked_runner_up_is_listed_as_dropped_by_the_rule(tmp_path):
    """The title the owner just blocked is the first thing the preview must show: dropped, and why."""
    d, run, live, tmdb, _ = setup(tmp_path)
    victim = runner_up(live, n=2)                                  # a runner-up in the top 20, not a pick
    out = preview(d, rcfg(), tmdb, add={"kind": "block", "media_type": victim[0], "tmdb_id": victim[1]},
                  persist=False)
    mv = {tuple(m["key"]): m for m in out["lanes"]["movie"]["movers"]}
    assert victim in mv, "the blocked title is missing from the movers (list capped at 10 by rank_after, None sorts last)"
    assert mv[victim]["rank_after"] is None and mv[victim]["why"] == "dropped (owner block)"
    # the ones behind it only moved up a place: no feature of theirs changed
    assert any(m["why"] == "others moved" for k, m in mv.items() if k != victim)


def test_mover_why_names_a_feature_when_a_seed_rule_moved_it_and_never_says_dropped(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    seed = lane_of(live).profile.seeds[0].tmdb_id
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_title", "media_type": "movie", "tmdb_id": seed}, persist=False)
    whys = [m["why"] for m in out["lanes"]["movie"]["movers"] if m["rank_after"] is not None]
    assert whys and not any(w.startswith("dropped") for w in whys)
    assert any(w.split()[-1] in ("up", "down") for w in whys)       # e.g. "seed affinity down" (weighted)


def test_mover_left_the_top_20_without_a_drop_reason_says_so():
    from types import SimpleNamespace as NS

    def sc(key, rank, **feat):
        return NS(c=NS(key=key, title=f"T{key[1]}", drop_reason=None), rank=rank, features=feat)

    prof = NS(seeds=[1], excluded=[], excluded_counts={})
    b = NS(lane="movie", picks=[], ranked=[sc(("movie", 1), 1), sc(("movie", 2), 2)], profile=prof, pins=[],
           all_candidates=[])
    a = NS(lane="movie", picks=[], ranked=[sc(("movie", 2), 1)], profile=prof, pins=[],
           all_candidates=[NS(key=("movie", 1), drop_reason=None)])
    lane = diff_cycles([b], [a])["movie"]
    mv = {m["key"][1]: m for m in lane["movers"]}
    assert mv[1]["why"] == "left the top 20" and mv[1]["rank_after"] is None
    assert 2 not in mv and lane["shifted"] == 1                     # only moved up because 1 left: counted


def test_seeds_left_out_note_says_and_k_more(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    cfg = rcfg(history={"seeds_per_lane": {"movie": 2, "tv": 15, "anime_movie": 10, "anime_tv": 15}})
    out = preview(d, cfg, tmdb, add={"kind": "seed_genre", "genre_id": 27}, persist=False)
    # compute what the profile reports for the proposed cycle: shown (cap 2) vs every title left out
    snap = d.load_snapshot(d.conn.execute("SELECT MAX(run_id) FROM snapshot").fetchone()[0])
    from recommender.preview import with_change as wc
    from recommender.profile import build_profiles
    from recommender.rules import load_pick_rules, load_seed_exclusions
    ex2, _ = wc(load_seed_exclusions(d.conn, snap), load_pick_rules(d.conn), add={"kind": "seed_genre", "genre_id": 27})
    prof = build_profiles(snap, tmdb, half_life_days=cfg.history.half_life_days, user_cap=cfg.history.user_cap,
                          seeds_per_lane=cfg.history.seeds_per_lane, exclusions=ex2)["movie"]
    total = sum(prof.excluded_counts.values())
    assert len(prof.excluded) == 2 and total > 2, "fixture must exclude more than the cap"
    seeds = out["lanes"]["movie"]["seeds"]
    assert len(seeds["titles"]) == 2 and seeds["more"] == total - 2 and seeds["verb"] == "left out"
    # no note when everything left out is shown
    out2 = preview(d, rcfg(), tmdb, add={"kind": "seed_title", "media_type": "movie",
                                         "tmdb_id": lane_of(live).profile.seeds[0].tmdb_id}, persist=False)
    assert out2["lanes"]["movie"]["seeds"]["more"] == 0 and len(out2["lanes"]["movie"]["seeds"]["titles"]) == 1


def test_pin_the_preview_would_skip_is_noted_with_the_reason(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    # snapshot without kids labels (the state right after the T34 deploy): every pin is refused, failing closed
    out = preview(d, rcfg(), tmdb, add={"kind": "pin", "media_type": "movie", "tmdb_id": runner_up(live)[1],
                                        "lane": "movie"}, persist=False)
    m = out["lanes"]["movie"]
    assert any(n.startswith("The pin would be skipped: the kids labels are unknown") for n in m["notes"]) and not m["changed"]
    assert any("kids rule NOT applied" in n for n in out["notes"])
    # a kids-labelled title
    ru = runner_up(live)
    kids_known(d, keys=[ru])
    out = preview(d, rcfg(), tmdb, add={"kind": "pin", "media_type": ru[0], "tmdb_id": ru[1], "lane": "movie"},
                  persist=False)
    assert "The pin would be skipped: labelled maintainerr_keep_kids: kids titles are never picked." in out["lanes"]["movie"]["notes"]
    # a pin in the pool is not skipped, and one outside it (unknown to TMDB) is
    kids_known(d)
    out = preview(d, rcfg(), tmdb, add={"kind": "pin", "media_type": ru[0], "tmdb_id": ru[1], "lane": "movie"},
                  persist=False)
    assert ru in picks_of(out) and not any("skipped" in n for n in out["lanes"]["movie"]["notes"])
    out = preview(d, rcfg(), tmdb, add={"kind": "pin", "media_type": "movie", "tmdb_id": 999999, "lane": "movie"},
                  persist=False)
    assert "The pin would be skipped: TMDB doesn't know this title." in out["lanes"]["movie"]["notes"]
    assert not out["lanes"]["movie"]["changed"]


def test_an_existing_pin_that_is_skipped_is_not_blamed_on_the_proposed_change(tmp_path):
    from test_rules import CAPS, auto, pin as pin_rule

    from recommender.rules import Context, add_rule
    d, run, live, tmdb, _ = setup(tmp_path)                        # kids unknown: the saved pin is skipped too
    add_rule(d.conn, pin_rule(runner_up(live)[1]), Context(caps=dict(CAPS)), 1.0, auto(pin_rule(runner_up(live)[1])))
    d.conn.commit()
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18}, persist=False)
    assert not any("pin would be skipped" in n for v in out["lanes"].values() for n in v["notes"])


def test_preview_run_is_not_live_and_its_why_page_works(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    top = lane_of(live).picks[0].c.key
    out = preview(d, rcfg(), tmdb, add={"kind": "block", "media_type": top[0], "tmdb_id": top[1]})
    pid = out["run_id"]
    new_pick = picks_of(out)[0]
    assert new_pick != top
    # not in the console's live picks list; in the not-live list as a preview, linked to the why page
    live_rows = picks_context(d, live=True, now=time.time())["rows"]
    assert all(r["run_id"] != pid for r in live_rows)
    nl = [r for r in picks_context(d, live=False, now=time.time())["rows"] if r["run_id"] == pid]
    assert nl and all(r["kind"] == "preview" and r["status"] == "not live" for r in nl)
    assert any(r["href"] == f"/runs/{pid}/why/{new_pick[0]}/{new_pick[1]}" for r in nl)
    # the why page for a previewed title
    ctxt = why_context(d, run_id=pid, media_type=new_pick[0], tmdb_id=new_pick[1])
    assert ctxt["not_live"] and ctxt["x"]["run_kind"] == "preview" and ctxt["x"]["outcome"] in ("picked", "pinned")
    assert ctxt["x"]["added"] != "not added (see the run report)" and ctxt["x"]["title"] != "unknown title"
    assert explain(d, run_id=pid, media_type=new_pick[0], tmdb_id=new_pick[1])["added"] == ctxt["x"]["added"]
    rc = run_context(d, pid)
    assert rc["not_live"] and rc["picks"] and all(p["added"] == "not live" for p in rc["picks"])
    # the blocked title is shown as dropped in the preview run's lineage, not picked
    blocked = explain(d, run_id=pid, media_type=top[0], tmdb_id=top[1])
    assert blocked["outcome"] != "picked"


def test_preview_never_writes_live_state_or_uses_up_a_pin(tmp_path):
    from test_rules import CAPS, auto, pin as pin_rule

    from recommender.rules import Context, add_rule, all_rules
    d, run, live, tmdb, _ = setup(tmp_path)
    kids_known(d)
    ru = runner_up(live)
    rid = add_rule(d.conn, pin_rule(ru[1]), Context(caps=dict(CAPS)), 1.0, auto(pin_rule(ru[1])))
    d.conn.execute("INSERT INTO run_rule (run_id, rule_id, effect, detail) VALUES (?, ?, 'applied_no_change', NULL)",
                   (run, rid))
    d.conn.commit()
    guarded = ("recommendation", "owner_rule", "run_rule")
    before = tables(d, *guarded)
    top = lane_of(live).picks[0].c.key
    for kw in ({"add": {"kind": "block", "media_type": top[0], "tmdb_id": top[1]}}, {"remove_id": rid},
               {"add": {"kind": "seed_genre", "genre_id": 27}}):
        for persist in (True, False):
            preview(d, rcfg(), tmdb, persist=persist, **kw)
    assert tables(d, *guarded) == before
    assert d.conn.execute("SELECT consumed_run_id FROM owner_rule WHERE id = ?", (rid,)).fetchone()[0] is None
    assert [r.id for r in all_rules(d.conn) if r.removed_at is None] == [rid]      # and nothing was removed
    # the run_rule rows of the preview runs: none (effects are for live runs)
    assert d.conn.execute("SELECT COUNT(*) FROM run_rule WHERE run_id IN (SELECT id FROM run WHERE kind='preview')"
                          ).fetchone()[0] == 0


def test_preview_runs_are_the_only_new_run_rows_and_are_closed(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    n = d.conn.execute("SELECT COUNT(*) FROM run").fetchone()[0]
    preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 27})
    kinds = [r[0] for r in d.conn.execute("SELECT kind FROM run ORDER BY id")]
    assert len(kinds) == n + 1 and kinds[-1] == "preview"
    assert d.conn.execute("SELECT status FROM run WHERE kind = 'preview'").fetchone()[0] == "ok"
    assert d.recommended_keys() == set()                          # nothing the preview picked counts as recommended


def test_prune_leaves_dry_and_live_runs_and_keeps_summaries(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    snap_run = d.conn.execute("SELECT MAX(run_id) FROM snapshot").fetchone()[0]
    dry = d.start_run("dry-run")
    persist_cycle(d, dry, live, cfg=rcfg(), snapshot_run_id=snap_run, trigger=None)
    d.finish_run(dry, "ok")
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 27})
    out2 = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18})
    d.conn.execute("UPDATE run SET started_at = ? WHERE id = ?", (time.time() - 40 * 86400, out["run_id"]))
    d.conn.commit()                                               # one old preview, one fresh
    count = lambda t, r: d.conn.execute(f"SELECT COUNT(*) FROM {t} WHERE run_id = ?", (r,)).fetchone()[0]
    seeds_old, seeds_new = count("candidate_seed", out["run_id"]), count("candidate_seed", out2["run_id"])
    keep = {r: (count("candidate", r), count("candidate_seed", r)) for r in (run, dry, out2["run_id"])}
    assert seeds_old > 0
    far = time.time() + 365 * 86400
    assert prune_previews(d, now=time.time()) > 0                 # only the 40-day-old preview goes at 30 days
    assert count("candidate", out["run_id"]) == 0 and count("candidate_seed", out["run_id"]) == 0
    assert {r: (count("candidate", r), count("candidate_seed", r)) for r in keep} == keep
    prune_previews(d, now=far)                                    # a year on: every preview, still no dry/live run
    assert count("candidate", out2["run_id"]) == 0 and count("candidate_seed", out2["run_id"]) == 0
    assert (count("candidate", run), count("candidate_seed", run)) == keep[run]
    assert (count("candidate", dry), count("candidate_seed", dry)) == keep[dry]
    assert prune_previews(d, now=far) == 0                        # idempotent
    for r in (out["run_id"], out2["run_id"]):                     # the summary (the diff) stays, and so does the run
        row = d.conn.execute("SELECT kind, summary FROM run WHERE id = ?", (r,)).fetchone()
        assert row["kind"] == "preview" and json.loads(row["summary"])["preview"]["lanes"]
    assert count("run_input", out["run_id"]) == 0 and count("seed", out["run_id"]) == 0   # inputs and lineage pruned too
    assert count("run_input", run) == 1 and count("run_input", dry) == 1                  # live and dry runs untouched
    assert "pruned after 30 days" in d.conn.execute("SELECT lineage_gaps FROM run WHERE id = ?", (out["run_id"],)).fetchone()[0]


def engine_cache(d):
    return {r["key"]: (r["body"], r["fetched_at"]) for r in d.conn.execute("SELECT key, body, fetched_at FROM http_cache")}


@pytest.mark.parametrize("rule", ["block", "seed_genre"])
def test_console_tmdb_never_writes_engine_cache_keys_for_a_preview(tmp_path, rule):
    d, run, live, _, _ = setup(tmp_path)
    d.conn.execute("DELETE FROM http_cache WHERE key IN (SELECT key FROM http_cache WHERE key LIKE '%recommendations%'"
                   " LIMIT 3)")                                   # engine rows missing: live fetches on a miss
    d.conn.commit()
    engine_before, ids_before = engine_cache(d), [tuple(r) for r in d.conn.execute("SELECT * FROM id_map")]
    calls = []
    tmdb = Tmdb("secret-key", ConsoleCacheView(d), transport=fixture_transport(calls), retries=0)
    new = rule_dict(rule, live)
    preview(d, rcfg(), tmdb, add=new)
    after = engine_cache(d)
    assert calls                                                  # misses were fetched (cache-first, fetch on a miss)
    assert {k: v for k, v in after.items() if not k.startswith(CONSOLE_PREFIX)} == engine_before   # no engine key written
    assert sum(k.startswith(CONSOLE_PREFIX) for k in after) >= 1  # what was fetched is kept under the console prefix
    assert [tuple(r) for r in d.conn.execute("SELECT * FROM id_map")] == ids_before


def test_before_side_is_this_weeks_actual_picks(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    out = preview(d, rcfg(), tmdb, add={"kind": "block", "media_type": "movie", "tmdb_id": 999999}, persist=False)
    for r in live:
        assert picks_of(out, r.lane, "before") == [p.c.key for p in r.picks]
        assert picks_of(out, r.lane, "after") == [p.c.key for p in r.picks]
        assert not out["lanes"][r.lane]["changed"] and not out["lanes"][r.lane]["movers"]


# --- T32 review fixes --------------------------------------------------------------------------------
def test_busy_db_still_returns_the_diff_unsaved(tmp_path):
    import sqlite3
    from recommender.clients.tmdb import ConsoleCacheView
    d, run, live, _, _ = setup(tmp_path)
    tmdb = Tmdb("secret-key", ConsoleCacheView(d), transport=fixture_transport([]), retries=0)   # the console's client
    holder = sqlite3.connect(tmp_path / "engine.db", timeout=0)
    holder.execute("BEGIN IMMEDIATE")                              # the engine holds the write lock
    try:
        t = time.monotonic()
        out = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18})
        assert time.monotonic() - t < 10
    finally:
        holder.rollback()
        holder.close()
    assert out["run_id"] is None and out["lanes"] and any("Preview not saved" in n for n in out["notes"])
    assert d.conn.execute("SELECT COUNT(*) FROM run WHERE kind = 'preview'").fetchone()[0] == 0   # no 'running' row left
    assert not d.conn.in_transaction


def test_before_is_the_next_run_with_this_weeks_picks_already_recommended(tmp_path):
    """The prod shape: the latest live run's picks are in `recommendation`, so a preview shows the next run."""
    d, run, live, tmdb, _ = setup(tmp_path)
    for r in live:
        for p in r.picks:
            d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                           " added_at, status) VALUES (?, ?, ?, ?, ?, 0.5, '[]', '{}', 0, 'added')",
                           (run, r.lane, p.c.media_type, p.c.tmdb_id, p.c.title))
    d.conn.commit()
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18}, persist=False)
    this_week = {tuple(p.c.key) for r in live for p in r.picks}
    before = {tuple(p["key"]) for v in out["lanes"].values() for p in v["before"]}
    assert not (before & this_week)                                # already recommended: not picked again
    assert out["snapshot"] == d.load_snapshot(1)["collected_at"][:10]


def test_kids_exclusions_dont_show_as_the_changes_seeds(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    kids_known(d, keys=[tuple((s.media_type, s.tmdb_id)) for s in lane_of(live).profile.seeds[:3]])
    out = preview(d, rcfg(), tmdb, add={"kind": "block", "media_type": "tv", "tmdb_id": 2001}, persist=False)
    assert all(v["seeds"] == {"titles": [], "more": 0, "verb": "left out"} for v in out["lanes"].values())


def test_dropped_title_survives_the_cap_and_shifts_are_counted():
    from types import SimpleNamespace as NS

    def sc(key, rank, **feat):
        return NS(c=NS(key=key, title=f"T{key[1]}", drop_reason=None), rank=rank, features=feat or {"taste": 0.5})

    prof = NS(seeds=[1], excluded=[], excluded_counts={})
    b_ranked = [sc(("movie", i), i) for i in range(1, 21)]
    a_ranked = [sc(("movie", i), i - 1) for i in range(2, 21)] + [sc(("movie", 99), 20)]
    b = NS(lane="movie", picks=[], ranked=b_ranked, profile=prof, pins=[], all_candidates=[])
    a = NS(lane="movie", picks=[], ranked=a_ranked, profile=prof, pins=[],
           all_candidates=[NS(key=("movie", 1), drop_reason="owner_block")])
    lane = diff_cycles([b], [a], weights={"taste": 1.0})["movie"]
    assert lane["movers"][0]["key"] == ["movie", 1] and lane["movers"][0]["why"] == "dropped (owner block)"
    assert lane["shifted"] == 19 and len(lane["movers"]) == 2      # the blocked title + the newcomer at 20


def test_why_is_weighted():
    from types import SimpleNamespace as NS

    from recommender.preview import _why_moved
    before = NS(features={"taste": 0.2, "discovery": 0.1})
    after = NS(features={"taste": 0.3, "discovery": 0.9})
    assert _why_moved(before, after, {"taste": 3.0, "discovery": 0.1}) == "taste up"     # 0.3 vs 0.08 weighted


def test_any_age_cache_used_without_refetching(tmp_path):
    d, run, live, tmdb, calls = setup(tmp_path)
    preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18}, persist=False)
    calls.clear()
    preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18}, persist=False)
    warm = len(calls)                                              # true misses: uncached 404s and the like
    d.conn.execute("UPDATE http_cache SET fetched_at = 0")        # every cached row is now ancient
    d.conn.commit()
    calls.clear()
    preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18}, persist=False)
    assert len(calls) == warm                                      # aged rows are read, not fetched again


def test_proposed_rule_wording_and_failed_rules_stay_unapplied(tmp_path):
    from recommender.preview import with_change
    from recommender.rules import SeedExclusions
    ex = SeedExclusions(kids=None, rules=None)
    ex2, _ = with_change(ex, None, add={"kind": "seed_genre", "genre_id": 27})
    assert ex2.genres[27] == "the proposed rule (genre exclusion: Horror)" and ex2.rules is None


def test_builder_movers_not_vacuous(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    seed = lane_of(live).profile.seeds[0].tmdb_id
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_title", "media_type": "movie", "tmdb_id": seed}, persist=False)
    m = out["lanes"]["movie"]
    assert m["movers"] or m["shifted"] or m["changed"]



def test_a_non_busy_save_error_says_so_and_logs_the_traceback(tmp_path, monkeypatch, caplog):
    import recommender.preview as pmod
    d, run, live, tmdb, _ = setup(tmp_path)
    monkeypatch.setattr(pmod, "persist_cycle", lambda *a, **k: 1 / 0)
    out = preview(d, rcfg(), tmdb, add={"kind": "seed_genre", "genre_id": 18})
    assert out["run_id"] is None and any("couldn't be saved (see the console log)" in n for n in out["notes"])
    assert any(r.exc_info for r in caplog.records if "preview not saved" in r.getMessage())
    assert d.conn.execute("SELECT COUNT(*) FROM run WHERE kind = 'preview'").fetchone()[0] == 0


def test_a_run_with_only_empty_llm_lists_holds_nothing(tmp_path):
    d, run, live, tmdb, _ = setup(tmp_path)
    row = d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0]
    inputs = json.loads(row)
    for v in inputs["llm"].values():
        v["suggestions"] = []
    d.conn.execute("UPDATE run_input SET inputs = ? WHERE run_id = ?", (json.dumps(inputs), run))
    d.conn.commit()
    assert held_llm(d) == ({}, None)
