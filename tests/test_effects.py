"""T31: rule effects (M2.2), pin expiry (M3.2), the report's Owner rules section, affected runs (M3.5)."""

import json

import pytest
from cycle_fixture import TODAY, fixture_transport, llm_suggestions, recommended, snapshot
from test_pins import lane, picks
from test_replay import cfg as rcfg

from recommender import archive
from recommender.archive import Recorder
from recommender.clients.tmdb import Tmdb
from recommender.db import DB
from recommender.feedback.store import FeedbackStore
from recommender.lineage import persist_cycle
from recommender.pipeline import run_cycle
from recommender.rules import (PickRules, Rule, SeedExclusions, affected_runs, compute_effects, consume_pins,
                               owner_rules_text, record_effects)

NOW = 1_800_000_000.0


def recorded(tmp_path, pick=None, ex=None, name="engine.db"):
    """A run through the HTTP fixture with its archive saved: what compute_effects reads offline."""
    c = rcfg()
    d = DB(tmp_path / name)
    snap_run = d.start_run("collect")
    d.save_snapshot(snap_run, snapshot())
    tmdb = Tmdb("secret-key", d, transport=fixture_transport([]), retries=0)
    run = d.start_run("run")
    rec = Recorder()
    tmdb.recorder = rec
    res = run_cycle(c, snapshot(), tmdb, d, None, today=TODAY, recommended=recommended(),
                    llm_suggestions=llm_suggestions(), exclusions=ex if ex is not None else SeedExclusions(kids=[], rules=[]),
                    pick_rules=pick if pick is not None else PickRules())
    tmdb.recorder = None
    persist_cycle(d, run, res, cfg=c, snapshot_run_id=snap_run, trigger="manual")
    archive.save(d, run, rec)
    return c, d, run, res


def prime(d):
    """An earlier run without the rules: it cached everything a counterfactual needs (in production, the
    weeks before the rule was saved, or the preview the owner looked at, do the same)."""
    t = Tmdb("secret-key", d, transport=fixture_transport([]), retries=0)
    run_cycle(rcfg(), snapshot(), t, d, None, today=TODAY, recommended=recommended(), llm_suggestions=llm_suggestions())


def effects_of(tmp_path, pick=None, ex=None, **kw):
    c, d, run, res = recorded(tmp_path, pick, ex)
    prime(d)
    eff = compute_effects(c, snapshot(), d, res, exclusions=ex if ex is not None else SeedExclusions(kids=[], rules=[]),
                          pick=pick if pick is not None else PickRules(), bodies=archive.load(d, run), **kw)
    return c, d, run, res, eff


def test_effect_changed_outcome(tmp_path):
    c, d, run, plain = recorded(tmp_path, name="plain.db")
    top = lane(plain).picks[0].c.key
    _, d2, run2, res, eff = effects_of(tmp_path, PickRules(blocks={top: 7}))
    effect, detail = eff[7]
    assert effect == "changed_outcome"
    diff = json.loads(detail)
    assert list(top) in diff["movie"]["without"] and list(top) not in diff["movie"]["with"]


def test_block_that_touched_nothing_is_no_change_without_a_counterfactual(tmp_path, monkeypatch):
    import recommender.pipeline as pmod
    cycles = []
    real = pmod.run_cycle
    c, d, run, res = recorded(tmp_path, PickRules(blocks={("movie", 99_999_999): 7}))
    monkeypatch.setattr(pmod, "run_cycle", lambda *a, **k: cycles.append(1) or real(*a, **k))
    eff = compute_effects(c, snapshot(), d, res, exclusions=SeedExclusions(kids=[], rules=[]),
                          pick=PickRules(blocks={("movie", 99_999_999): 7}), bodies=archive.load(d, run))
    assert eff[7] == ("applied_no_change", None) and cycles == []


def test_seed_rule_effect_and_no_change(tmp_path):
    _, _, _, plain = recorded(tmp_path, name="plain.db")
    seeds = {(s.media_type, s.tmdb_id) for r in plain for s in r.profile.seeds}
    ex = SeedExclusions(titles={k: "owner rule 3 (seed exclusion)" for k in seeds}, kids=[], rules=[3, 4])
    _, d, run, res, eff = effects_of(tmp_path, ex=ex)
    # all seeds out: the re-run needs recommendation lists the run never read; one of them is a TMDB 404,
    # which is never cached, so the offline re-run can't know it: a known, reported limitation
    assert eff[3] == ("not_computed", json.dumps({"why": "a TMDB answer it needs isn't cached"}))
    assert eff[4] == ("applied_no_change", None)                   # rule 4 left nothing out


def test_pin_effects_come_from_the_pin_step(tmp_path):
    _, _, _, plain = recorded(tmp_path, name="plain.db")
    base = lane(plain)
    runner = next(s.c.key for s in base.ranked if s.c.key not in picks(base))
    pick = PickRules(pins=[(5, "movie", runner), (6, "movie", base.picks[0].c.key), (8, "movie", ("movie", 99_999_999))])
    _, d, run, res, eff = effects_of(tmp_path, pick)
    assert eff[5][0] == "changed_outcome" and json.loads(eff[5][1])["pinned"] == list(runner)
    assert eff[6] == ("applied_no_change", None) and eff[8][0] == "skipped:tmdb_missing"


def test_counterfactual_budget_not_computed(tmp_path):
    _, _, _, plain = recorded(tmp_path, name="plain.db")
    tops = [r.picks[0].c.key for r in plain if r.picks][:2]
    ticks = iter([0.0, 0.0, 61.0, 61.0, 61.0])
    _, d, run, res, eff = effects_of(tmp_path, PickRules(blocks={tops[0]: 7, tops[1]: 8}), clock=lambda: next(ticks))
    assert eff[7][0] == "changed_outcome"
    assert eff[8][0] == "not_computed" and "budget" in eff[8][1]


def test_counterfactual_with_nothing_cached_is_not_computed(tmp_path):
    """An input neither archived nor cached: not_computed, and no request leaves the process."""
    c, d, run, plain = recorded(tmp_path, name="plain.db")
    top = lane(plain).picks[0].c.key
    _, d2, run2, res, _ = effects_of(tmp_path, PickRules(blocks={top: 7}))
    d2.conn.execute("DELETE FROM http_cache")                          # nothing cached, nothing archived
    d2.conn.commit()
    eff = compute_effects(c, snapshot(), d2, res, exclusions=SeedExclusions(kids=[], rules=[]),
                          pick=PickRules(blocks={top: 7}), bodies={})
    assert eff[7] == ("not_computed", json.dumps({"why": "a TMDB answer it needs isn't cached"}))


def test_record_effects_replaces_and_affected_runs(tmp_path):
    d = DB(tmp_path / "e.db")
    r1, r2 = d.start_run("run"), d.start_run("run")
    store = FeedbackStore(d)
    store.write_now(lambda c: record_effects(c, r1, {7: ("changed_outcome", '{"movie": {}}'), 8: ("applied_no_change", None)}))
    store.write_now(lambda c: record_effects(c, r1, {7: ("changed_outcome", "{}")}))         # re-recorded: replaced
    store.write_now(lambda c: record_effects(c, r2, {7: ("applied_no_change", None)}))
    assert d.conn.execute("SELECT COUNT(*) FROM run_rule WHERE run_id = ?", (r1,)).fetchone()[0] == 1
    assert [r["run_id"] for r in affected_runs(d.conn, 7)] == [r1] and affected_runs(d.conn, 8) == []


def test_pin_expires_after_next_live_run(tmp_path, monkeypatch):
    from test_lineage import _fake_run_once_env
    from test_rules import CAPS, auto, pin

    from recommender import cli
    from recommender.rules import Context, active_rules, add_rule, remove_rule
    c, db, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    for t in (2, 3):
        add_rule(db.conn, pin(t, lane="movie"), Context(caps=dict(CAPS)), 1.0, auto(pin(t, lane="movie")))
    db.conn.commit()
    s = cli.run_once(c, db, clients, secrets, dry_run=True, no_llm=True, trigger="manual")
    assert s["pins_used_up"] == 0 and len(active_rules(db.conn)) == 2        # a dry run uses nothing up
    s = cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True, trigger="topoff")
    assert s["pins_used_up"] == 0 and len(active_rules(db.conn)) == 2        # topoff ignores pins
    s = cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True, trigger="schedule")
    assert s["pins_used_up"] == 2 and active_rules(db.conn) == []            # used or not
    rows = db.conn.execute("SELECT consumed_run_id FROM owner_rule").fetchall()
    assert {r[0] for r in rows} == {db.conn.execute("SELECT MAX(id) FROM run").fetchone()[0]}
    assert "2 pin(s) used up by this run" in open(s["report"]).read()


def test_consume_leaves_removed_or_used_pins_alone(tmp_path):
    from test_rules import CAPS, auto, pin

    from recommender.rules import Context, add_rule, remove_rule
    d = DB(tmp_path / "e.db")
    ids = [add_rule(d.conn, pin(t, lane="movie"), Context(caps=dict(CAPS)), 1.0, auto(pin(t, lane="movie"))) for t in (2, 3, 4)]
    remove_rule(d.conn, ids[0], 2.0)
    d.conn.execute("UPDATE owner_rule SET consumed_run_id = 1 WHERE id = ?", (ids[1],))
    assert consume_pins(d.conn, 9, ids) == 1
    got = {r[0]: (r[1], r[2]) for r in d.conn.execute("SELECT id, consumed_run_id, removed_at FROM owner_rule")}
    assert got[ids[0]] == (None, 2.0) and got[ids[1]][0] == 1 and got[ids[2]][0] == 9


def test_report_lists_rule_effects():
    rules = {7: Rule(7, "block", "movie", 11, None, None, "Blocked Film", None, NOW),
             5: Rule(5, "pin", "movie", 12, None, "movie", "Pinned Film", None, NOW),
             6: Rule(6, "pin", "tv", 13, None, "tv", "Kids Show", None, NOW),
             3: Rule(3, "seed_genre", None, None, 27, None, None, None, NOW),
             4: Rule(4, "seed_title", "movie", 14, None, None, "Seed Film", None, NOW)}
    eff = {7: ("changed_outcome", json.dumps({"movie": {"with": [["movie", 20]], "without": [["movie", 11]]}})),
           5: ("changed_outcome", json.dumps({"lane": "movie", "pinned": ["movie", 12], "displaced": ["movie", 21]})),
           6: ("skipped:kids_unknown", json.dumps({"still_picked": True})),
           3: ("applied_no_change", None), 4: ("not_computed", json.dumps({"why": "time budget spent"}))}
    titles = {("movie", 11): "Blocked Film", ("movie", 21): "Dropped Film", ("movie", 20): "Other"}
    t = owner_rules_text(SeedExclusions(kids=[("movie", 1)], rules=[3, 4]), PickRules(), rules, eff, titles, pins_used_up=2)
    assert "## Owner rules" in t and "Standing kids rule: 1 labelled titles" in t
    assert "Rule 7, block of Blocked Film: changed the picks: Movies without it: Blocked Film." in t
    assert "Rule 5, pin of Pinned Film: changed the picks: pinned in Movies, replacing Dropped Film." in t
    assert "Rule 6, pin of Kids Show: skipped: the kids labels couldn't be read this run (it was picked anyway, as an ordinary pick; the pin is kept but will lapse next run)" in t
    assert "Rule 3, genre exclusion of Horror: applied, no change to the picks." in t
    assert "Rule 4, seed exclusion of Seed Film: effect not computed (time budget spent)." in t
    assert "2 pin(s) used up by this run" in t
    bare = owner_rules_text(None, None, {}, {}, {})
    assert "Standing kids rule: **NOT applied**" in bare and "Owner rules: **NOT applied**" in bare


def test_run_records_effects_and_report_section(tmp_path, monkeypatch):
    from test_lineage import _fake_run_once_env

    from recommender import cli
    c, db, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    s = cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True)
    assert s["rule_effects"] == {} and "## Owner rules" in open(s["report"]).read()


def test_effects_failure_never_costs_the_run(tmp_path, monkeypatch):
    from test_lineage import _fake_run_once_env

    from recommender import cli
    c, db, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "compute_effects", lambda *a, **k: 1 / 0)
    s = cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True)
    assert "rule effects not recorded (ZeroDivisionError)" in s["lineage"]


def test_preview_pick_not_labelled_not_added(tmp_path):
    """T23 note: a preview's picked candidate isn't "not added (see the run report)"; it's not live."""
    from recommender.explain import explain
    c, d, run, res = recorded(tmp_path)
    d.conn.execute("UPDATE run SET kind = 'preview' WHERE id = ?", (run,))
    d.conn.commit()
    p = lane(res).picks[0]
    x = explain(d, run_id=run, media_type=p.c.media_type, tmdb_id=p.c.tmdb_id)
    assert "added" not in x or x["added"] != "not added (see the run report)"


# --- tester additions (T31 first pass) ---------------------------------------------------------------
def _env(tmp_path, monkeypatch, n_pins=2):
    from test_lineage import _fake_run_once_env
    from test_rules import CAPS, auto, pin

    from recommender.rules import Context, add_rule
    c, db, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    for t in range(2, 2 + n_pins):
        add_rule(db.conn, pin(t, lane="movie"), Context(caps=dict(CAPS)), 1.0, auto(pin(t, lane="movie")))
    db.conn.commit()
    return c, db, clients, secrets


def _active(db):
    from recommender.rules import active_rules
    return len(active_rules(db.conn))


@pytest.mark.parametrize("trigger", ["schedule", "manual"])
def test_pins_not_consumed_when_blocks_unknown(tmp_path, monkeypatch, trigger):
    from recommender import cli
    c, db, clients, secrets = _env(tmp_path, monkeypatch)

    def boom(*a, **k):
        raise RuntimeError("db locked")
    monkeypatch.setattr(cli, "load_pick_rules", boom)
    s = cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True, trigger=trigger)
    assert s["blocks_unknown"] is True and s["pins_used_up"] == 0 and _active(db) == 2


def test_pins_not_consumed_when_run_raises_before_adding(tmp_path, monkeypatch):
    from recommender import act, cli
    c, db, clients, secrets = _env(tmp_path, monkeypatch)

    def boom(*a, **k):
        raise RuntimeError("radarr down")
    monkeypatch.setattr(act, "add_picks", boom)
    with pytest.raises(RuntimeError):
        cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True, trigger="schedule")
    assert _active(db) == 2


def test_pin_saved_mid_run_is_not_consumed(tmp_path, monkeypatch):
    from test_lineage import cycle
    from test_rules import CAPS, auto, pin

    from recommender import cli
    from recommender.rules import Context, add_rule
    c, db, clients, secrets = _env(tmp_path, monkeypatch)
    late = []

    def run_cycle_and_save(*a, **k):                    # the owner saves a pin after the run loaded its rules
        late.append(add_rule(db.conn, pin(9, lane="movie"), Context(caps=dict(CAPS)), 1.0, auto(pin(9, lane="movie"))))
        db.conn.commit()
        return cycle()
    monkeypatch.setattr(cli, "run_cycle", run_cycle_and_save)
    s = cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True, trigger="schedule")
    assert s["pins_used_up"] == 2
    row = db.conn.execute("SELECT consumed_run_id, removed_at FROM owner_rule WHERE id = ?", (late[0],)).fetchone()
    assert row[0] is None and row[1] is None


def test_summary_rule_effects_and_run_rule_rows(tmp_path, monkeypatch):
    from recommender import cli
    c, db, clients, secrets = _env(tmp_path, monkeypatch, n_pins=0)
    monkeypatch.setattr(cli, "compute_effects", lambda *a, **k: {7: ("changed_outcome", None), 3: ("applied_no_change", None)})
    s = cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True, trigger="schedule")
    assert s["rule_effects"] == {"3": "applied_no_change", "7": "changed_outcome"}
    run = db.conn.execute("SELECT MAX(id) FROM run").fetchone()[0]
    got = {r[0]: r[1] for r in db.conn.execute("SELECT rule_id, effect FROM run_rule WHERE run_id = ?", (run,))}
    assert got == {7: "changed_outcome", 3: "applied_no_change"}


def test_dry_run_records_effects_but_consumes_nothing(tmp_path, monkeypatch):
    from test_rules import CAPS, auto, block, pin

    from recommender import cli
    from recommender.rules import Context, add_rule, load_pick_rules
    c, db, clients, secrets = _env(tmp_path, monkeypatch, n_pins=0)
    _, _, _, plain = recorded(tmp_path, name="plain.db")
    top = lane(plain).picks[0].c.key
    ctx = lambda: Context(caps=dict(CAPS))
    bid = add_rule(db.conn, block(top[1], top[0]), ctx(), 1.0, auto(block(top[1], top[0])))
    pid = add_rule(db.conn, pin(5, lane="movie"), ctx(), 1.0, auto(pin(5, lane="movie")))
    db.conn.commit()
    pk = load_pick_rules(db.conn)
    cc, d2, run, res = recorded(tmp_path, pk, name="real.db")
    prime(d2)
    # copy the rule rows into the DB that holds the run so all_rules sees them
    for r in db.conn.execute("SELECT * FROM owner_rule").fetchall():
        d2.conn.execute(f"INSERT INTO owner_rule ({','.join(r.keys())}) VALUES ({','.join('?' * len(r.keys()))})", tuple(r))
    d2.conn.commit()
    text, eff, used, err = cli._owner_rules_after(cc, snapshot(), d2, run, res, SeedExclusions(kids=[], rules=[]), pk,
                                                  use_up_pins=False)
    assert used == 0 and err is None and eff[bid][0] == "changed_outcome" and pid in eff
    assert d2.conn.execute("SELECT COUNT(*) FROM run_rule WHERE run_id = ?", (run,)).fetchone()[0] == len(eff)
    assert d2.conn.execute("SELECT COUNT(*) FROM owner_rule WHERE consumed_run_id IS NOT NULL").fetchone()[0] == 0
    assert f"Rule {bid}, block of" in text and f"Rule {pid}, pin of" in text
    _, _, used, _ = cli._owner_rules_after(cc, snapshot(), d2, run, res, SeedExclusions(kids=[], rules=[]), pk, use_up_pins=True)
    assert used == 1


def test_genre_rule_covering_no_seed_is_no_change_without_counterfactual(tmp_path, monkeypatch):
    import recommender.pipeline as pmod
    ex = SeedExclusions(genres={99_999: "owner rule 3 (genre exclusion)"}, kids=[], rules=[3])
    c, d, run, res = recorded(tmp_path, ex=ex)
    cycles = []
    real = pmod.run_cycle
    monkeypatch.setattr(pmod, "run_cycle", lambda *a, **k: cycles.append(1) or real(*a, **k))
    eff = compute_effects(c, snapshot(), d, res, exclusions=ex, pick=PickRules(), bodies=archive.load(d, run))
    assert eff[3] == ("applied_no_change", None) and cycles == []


def test_one_counterfactual_errors_others_still_computed(tmp_path, monkeypatch):
    import recommender.pipeline as pmod
    _, _, _, plain = recorded(tmp_path, name="plain.db")
    tops = [r.picks[0].c.key for r in plain if r.picks][:2]
    pick = PickRules(blocks={tops[0]: 7, tops[1]: 8})
    c, d, run, res = recorded(tmp_path, pick)
    prime(d)
    real, calls = pmod.run_cycle, []

    def flaky(*a, **k):
        calls.append(1)
        if len(calls) == 2:                                         # call 1 is the faithfulness re-run
            raise RuntimeError("boom with secret-key")
        return real(*a, **k)
    monkeypatch.setattr(pmod, "run_cycle", flaky)
    eff = compute_effects(c, snapshot(), d, res, exclusions=SeedExclusions(kids=[], rules=[]), pick=pick,
                          bodies=archive.load(d, run))
    assert eff[7] == ("not_computed", json.dumps({"why": "RuntimeError"}))          # class name only, no message
    assert eff[8][0] == "changed_outcome" and len(calls) == 3


def test_budget_clock_checked_before_each_counterfactual(tmp_path, monkeypatch):
    import recommender.pipeline as pmod
    _, _, _, plain = recorded(tmp_path, name="plain.db")
    tops = [r.picks[0].c.key for r in plain if r.picks][:2]
    pick = PickRules(blocks={tops[0]: 7, tops[1]: 8})
    c, d, run, res = recorded(tmp_path, pick)
    prime(d)
    ticks = []

    def clock():
        ticks.append(1)
        return 0.0
    eff = compute_effects(c, snapshot(), d, res, exclusions=SeedExclusions(kids=[], rules=[]), pick=pick,
                          bodies=archive.load(d, run), clock=clock)
    assert len(ticks) == 3 and eff[7][0] == eff[8][0] == "changed_outcome"           # start + one check per rule
    real, cycles = pmod.run_cycle, []
    monkeypatch.setattr(pmod, "run_cycle", lambda *a, **k: cycles.append(1) or real(*a, **k))
    eff = compute_effects(c, snapshot(), d, res, exclusions=SeedExclusions(kids=[], rules=[]), pick=pick,
                          bodies=archive.load(d, run), budget_s=-1.0)
    assert eff[7][0] == eff[8][0] == "not_computed" and cycles == [1]                # only the faithfulness re-run


def test_counterfactuals_never_write_cache_or_touch_network(tmp_path, monkeypatch):
    import socket

    import httpx
    _, _, _, plain = recorded(tmp_path, name="plain.db")
    top = lane(plain).picks[0].c.key
    c, d, run, res = recorded(tmp_path, PickRules(blocks={top: 7}))
    prime(d)
    d.conn.execute("DELETE FROM http_cache WHERE key LIKE '%/trending%' OR key LIKE '%discover%'")  # force some archive/cache mix
    d.conn.commit()
    before = d.conn.execute("SELECT key, body, fetched_at FROM http_cache ORDER BY key").fetchall()
    sent = []
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, req: sent.append(req) or (_ for _ in ()).throw(AssertionError("network")))
    monkeypatch.setattr(httpx.MockTransport, "handle_request", lambda self, req: sent.append(req) or (_ for _ in ()).throw(AssertionError("network")))
    monkeypatch.setattr(socket.socket, "connect", lambda *a: (_ for _ in ()).throw(AssertionError("socket")))
    eff = compute_effects(c, snapshot(), d, res, exclusions=SeedExclusions(kids=[], rules=[]),
                          pick=PickRules(blocks={top: 7}), bodies=archive.load(d, run))
    after = d.conn.execute("SELECT key, body, fetched_at FROM http_cache ORDER BY key").fetchall()
    assert sent == [] and [tuple(r) for r in before] == [tuple(r) for r in after] and 7 in eff


def test_persist_cycle_clears_run_rule(tmp_path):
    from recommender import lineage
    assert "run_rule" in lineage.LINEAGE_TABLES
    c, d, run, res = recorded(tmp_path)
    FeedbackStore(d).write_now(lambda cn: record_effects(cn, run, {7: ("changed_outcome", "{}")}))
    persist_cycle(d, run, res, cfg=c, snapshot_run_id=run, trigger="manual")
    assert d.conn.execute("SELECT COUNT(*) FROM run_rule WHERE run_id = ?", (run,)).fetchone()[0] == 0


def test_report_skipped_pin_reasons_and_not_picked():
    rules = {5: Rule(5, "pin", "movie", 12, None, "movie", "Gone Film", None, NOW),
             6: Rule(6, "pin", "movie", 13, None, "movie", "Full Lane", None, NOW)}
    eff = {5: ("skipped:tmdb_missing", None), 6: ("skipped:lane_full_of_pins", None)}
    t = owner_rules_text(SeedExclusions(kids=[], rules=[]), PickRules(pins=[(5, "movie", ("movie", 12)), (6, "movie", ("movie", 13))]),
                         rules, eff, {})
    l5 = next(x for x in t.splitlines() if x.startswith("- Rule 5"))
    l6 = next(x for x in t.splitlines() if x.startswith("- Rule 6"))
    assert "skipped:" in l5 and "picked anyway" not in l5 and "skipped:" in l6 and "tmdb_missing" not in l5.split("skipped:")[0]
    assert "pins used up" not in t


def test_explain_live_run_still_says_not_added_control(tmp_path):
    """Control for the preview exemption: a live run's picked candidate with no recommendation row says so."""
    from recommender.explain import explain
    c, d, run, res = recorded(tmp_path)
    p = lane(res).picks[0]
    x = explain(d, run_id=run, media_type=p.c.media_type, tmdb_id=p.c.tmdb_id)
    d.conn.execute("UPDATE run SET kind = 'preview' WHERE id = ?", (run,))
    d.conn.commit()
    y = explain(d, run_id=run, media_type=p.c.media_type, tmdb_id=p.c.tmdb_id)
    assert x.get("added") == "not added (see the run report)" and y.get("added") != "not added (see the run report)"



# --- T31 review fixes -------------------------------------------------------------------------------
def test_seed_rule_hidden_past_the_cap_still_gets_a_counterfactual(tmp_path, monkeypatch):
    """The left-out list is capped at the lane's seed count; the shortcut reads the uncapped counts."""
    import recommender.pipeline as pmod
    c, d, run, res = recorded(tmp_path)
    for r in res:
        r.profile.excluded = []                                    # nothing visible in the capped list...
    res[0].profile.excluded_counts = {"owner rule 3 (seed exclusion)": 2}   # ...but the rule did leave titles out
    cycles = []
    real = pmod.run_cycle
    monkeypatch.setattr(pmod, "run_cycle", lambda *a, **k: cycles.append(1) or real(*a, **k))
    compute_effects(c, snapshot(), d, res, exclusions=SeedExclusions(kids=[], rules=[3]), pick=PickRules(),
                    bodies=archive.load(d, run))
    assert cycles                                                  # not shortcut to applied_no_change


def test_profile_counts_every_left_out_title_uncapped():
    from test_profile import DET, FakeTmdb, play, snap as psnap

    from recommender.profile import build_profiles
    plays = [play(f"u{i}", "movie", 1) for i in range(3)] + [play("a", "movie", 2)]
    ex = SeedExclusions(titles={("movie", 1): "owner rule 3 (seed exclusion)", ("movie", 2): "owner rule 3 (seed exclusion)"})
    p = build_profiles(psnap(plays), FakeTmdb(DET), now=2_000_000_000, exclusions=ex, seeds_per_lane={"movie": 1})["movie"]
    assert len(p.excluded) == 1 and p.excluded_counts == {"owner rule 3 (seed exclusion)": 2}


def test_reorder_of_the_same_picks_is_no_change(tmp_path, monkeypatch):
    import copy

    import recommender.pipeline as pmod
    _, _, _, plain = recorded(tmp_path, name="plain.db")
    top = lane(plain).picks[0].c.key
    c, d, run, res = recorded(tmp_path, PickRules(blocks={top: 7}))
    prime(d)
    real, calls = pmod.run_cycle, []

    def reordered(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            return real(*a, **k)                                   # the faithfulness re-run
        out = copy.copy(res)                                       # the same picks as the run, in reverse order
        return [type(r)(**{**r.__dict__, "picks": list(reversed(r.picks))}) for r in out]
    monkeypatch.setattr(pmod, "run_cycle", reordered)
    eff = compute_effects(c, snapshot(), d, res, exclusions=SeedExclusions(kids=[], rules=[]),
                          pick=PickRules(blocks={top: 7}), bodies=archive.load(d, run))
    assert eff[7] == ("applied_no_change", None) and len(calls) == 2


def test_kids_unknown_pins_are_kept_for_the_next_run():
    from types import SimpleNamespace

    from recommender.rules import pins_to_use_up
    pick = PickRules(pins=[(5, "movie", ("movie", 1)), (6, "movie", ("movie", 2)), (7, "tv", ("tv", 3))])
    results = [SimpleNamespace(pins=[{"rule_id": 5, "effect": "skipped:kids_unknown"},
                                     {"rule_id": 6, "effect": "pinned"}]),
               SimpleNamespace(pins=[{"rule_id": 7, "effect": "skipped:recommended_before"}])]
    assert pins_to_use_up(pick, results) == [6, 7]
    assert pins_to_use_up(None, results) == []                     # blocks unknown: nothing loaded, nothing used up


def test_pins_not_used_up_when_the_run_fails_or_blocks_are_unknown(tmp_path, monkeypatch):
    import sqlite3

    from test_lineage import _fake_run_once_env
    from test_rules import CAPS, auto, pin

    from recommender import act, cli
    from recommender.rules import Context, active_rules, add_rule
    c, db, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    add_rule(db.conn, pin(2, lane="movie"), Context(caps=dict(CAPS)), 1.0, auto(pin(2, lane="movie")))
    db.conn.commit()
    monkeypatch.setattr(act, "add_picks", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True, trigger="schedule")
    assert len(active_rules(db.conn)) == 1                         # the run failed before adding
    monkeypatch.setattr(act, "add_picks", lambda *a: [])
    real = cli.load_pick_rules
    monkeypatch.setattr(cli, "load_pick_rules", lambda conn, **k: (_ for _ in ()).throw(sqlite3.OperationalError("x")))
    s = cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True, trigger="schedule")
    assert s["pins_used_up"] == 0 and len(active_rules(db.conn)) == 1
    monkeypatch.setattr(cli, "load_pick_rules", real)


def test_consume_failure_is_a_note(tmp_path, monkeypatch):
    from test_lineage import _fake_run_once_env
    from test_rules import CAPS, auto, pin

    from recommender import cli
    from recommender.feedback import store as smod
    from recommender.rules import Context, add_rule
    c, db, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    add_rule(db.conn, pin(2, lane="movie"), Context(caps=dict(CAPS)), 1.0, auto(pin(2, lane="movie")))
    db.conn.commit()
    monkeypatch.setattr(cli, "consume_pins", lambda *a: 1 / 0)
    s = cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True, trigger="schedule")
    assert "pins not used up (ZeroDivisionError): they'll apply again next run" in s["lineage"]


def test_rerecording_a_run_clears_its_rule_effects(tmp_path):
    c, d, run, res = recorded(tmp_path)
    FeedbackStore(d).write_now(lambda conn: record_effects(conn, run, {7: ("applied_no_change", None)}))
    persist_cycle(d, run, res, cfg=c, snapshot_run_id=1, trigger="manual")
    assert d.conn.execute("SELECT COUNT(*) FROM run_rule WHERE run_id = ?", (run,)).fetchone()[0] == 0


def test_skipped_pin_that_was_picked_anyway_says_so(tmp_path):
    _, _, _, plain = recorded(tmp_path, name="plain.db")
    top = lane(plain).picks[0].c.key
    c, d, run, res = recorded(tmp_path, PickRules(pins=[(5, "movie", top)]), SeedExclusions(kids=None, rules=[]))
    eff = compute_effects(c, snapshot(), d, res, exclusions=SeedExclusions(kids=None, rules=[]),
                          pick=PickRules(pins=[(5, "movie", top)]), bodies=archive.load(d, run))
    assert eff[5] == ("skipped:kids_unknown", json.dumps({"still_picked": True}))


def test_affected_runs_counts_live_runs_only(tmp_path):
    d = DB(tmp_path / "e.db")
    live, dry = d.start_run("run"), d.start_run("dry-run")
    for r in (live, dry):
        FeedbackStore(d).write_now(lambda conn, r=r: record_effects(conn, r, {7: ("changed_outcome", "{}")}))
    assert [x["run_id"] for x in affected_runs(d.conn, 7)] == [live]


def test_counterfactual_reads_the_console_cache_too(tmp_path):
    from recommender.archive import ArchiveMiss, ArchiveTmdb
    from recommender.clients.tmdb import CONSOLE_PREFIX
    from recommender.rules import _CacheThenArchive
    d = DB(tmp_path / "e.db")
    t = _CacheThenArchive({}, d, ArchiveTmdb, ArchiveMiss)
    key = t.cache_key("/movie/9", append_to_response="x")
    d.cache_put(CONSOLE_PREFIX + key, {"id": 9})
    assert t.cached("/movie/9", append_to_response="x") == {"id": 9}
    assert d.cache_get(key, None) is None                          # read-only: nothing written under the engine key


def test_without_picks_named_from_the_counterfactual():
    t = owner_rules_text(SeedExclusions(kids=[], rules=[]), PickRules(),
                         {7: Rule(7, "block", "movie", 11, None, None, "B", None, NOW)},
                         {7: ("changed_outcome", json.dumps({"movie": {"with": [["movie", 1]], "without": [["movie", 99]],
                                                                       "titles": {"movie:99": "Never Seen Film"}}}))}, {})
    assert "Movies without it: Never Seen Film" in t



def test_kids_unknown_pin_not_picked_is_kept_wording():
    t = owner_rules_text(SeedExclusions(kids=None, rules=[]), PickRules(),
                         {6: Rule(6, "pin", "tv", 13, None, "tv", "Show", None, NOW)}, {6: ("skipped:kids_unknown", None)}, {})
    assert "skipped: the kids labels couldn't be read this run, so it's kept for the next run" in t
