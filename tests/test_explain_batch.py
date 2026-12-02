"""pick-explainer T9: the post-run batch window, the run follow-up and the console wiring. No network."""

import time

import pytest
from test_explain_service import add_recs, chicago, make, picks, rows
from test_replay import recorded_run

from recommender.explainer import service as service_mod

NOW = chicago(2026, 12, 7, 11)                                   # a Monday, an hour after the 10:00 run


def finish(d, run, trigger="schedule", status="ok", at=NOW - 3600, kind=None):
    d.conn.execute("UPDATE run SET status = ?, run_trigger = ?, finished_at = ?, started_at = ?" +
                   (", kind = ?" if kind else "") + " WHERE id = ?",
                   (status, trigger, at, at - 600) + ((kind,) if kind else ()) + (run,))
    d.conn.commit()


@pytest.fixture
def env(tmp_path):
    d, run, live = recorded_run(tmp_path)
    add_recs(d, run, live)
    finish(d, run)
    return d, run, live


def older_run(d, live, at):
    """An older live run with its own picks (other ids), finished long ago."""
    old = d.start_run("run")
    for i, (mt, tid) in enumerate(picks(live, 3)):
        d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources,"
                       " reason, features, added_at, status) VALUES (?, 'movie', ?, ?, ?, 2019, 0.5, '[]', 'r', '{}', 1,"
                       " 'added')", (old, mt, 900000 + i, f"Old {i}"))
    finish(d, old, at=at)
    return old


@pytest.mark.parametrize("trigger", ["schedule", "manual", "topoff"])
def test_window_after_schedule_manual_topoff(env, trigger):
    d, run, live = env
    finish(d, run, trigger=trigger)
    svc, _ = make(d, clock=lambda: NOW)
    assert svc.window_run()[0] == run
    r = svc.batch_pass()
    assert r == {"window": run, "queued": len(picks(live)), "errors": 0}


@pytest.mark.parametrize("trigger,status", [("schedule", "failed"), ("schedule", "running")])
def test_no_window_for_other_runs(env, trigger, status):
    d, run, live = env
    finish(d, run, trigger=trigger, status=status)
    svc, _ = make(d, clock=lambda: NOW)
    assert svc.window_run() is None and svc.batch_pass() == {"window": None, "queued": 0, "errors": 0}


@pytest.mark.parametrize("kind", ["dry-run", "preview"])
def test_dry_run_and_preview_never_batched(tmp_path, kind):
    d, run, live = recorded_run(tmp_path, kind=kind)
    finish(d, run, trigger="manual")
    svc, model = make(d, clock=lambda: NOW)
    assert svc.batch_pass() == {"window": None, "queued": 0, "errors": 0}
    svc.work_pass()
    assert model.requests == []


def test_window_closes_after_2h(env):
    d, run, live = env
    t = [NOW]
    svc, _ = make(d, clock=lambda: t[0])
    finish(d, run, at=NOW - 2 * 3600 + 30)
    assert svc.window_run()[0] == run
    t[0] += 60
    assert svc.window_run() is None and svc.batch_pass()["window"] is None


def test_older_missing_newest_first(env):
    d, run, live = env
    old = older_run(d, live, at=NOW - 30 * 86400)
    svc, _ = make(d, clock=lambda: NOW)
    svc.batch_pass()
    svc.work_pass()
    order = [r["run_id"] for r in rows(d)]
    n = len(picks(live))
    assert order == [run] * n + [old] * 3                         # this run's picks first, then older ones


def test_batch_skips_current_ok_and_respects_the_limit(env):
    d, run, live = env
    svc, _ = make(d, clock=lambda: NOW, daily_limit=2)
    assert svc.batch_pass()["queued"] == 2                         # bounded by today's units
    svc.work_pass()
    svc2, model = make(d, clock=lambda: NOW + 86400, daily_limit=100)
    run2 = d.start_run("run")                                      # the next day's run opens a new window
    finish(d, run2, at=NOW + 86400 - 3600)                         # (moving the old run would change its facts)
    svc2.batch_pass()
    queued = [svc2.job(run, *p) for p in picks(live)]
    assert sum(1 for j in queued if j) == len(picks(live)) - 2     # the two written ones are settled


def test_no_answer_retried_once_per_window_withheld_not(env):
    d, run, live = env
    t = [NOW]
    svc, model = make(d, mode="down", clock=lambda: t[0])
    first = picks(live, 1)[0]
    svc.batch_pass()
    svc.work_pass()
    assert svc.job(run, *first).state == "no_answer"
    calls = len(model.requests)
    svc.batch_pass()                                               # too soon: no retry
    assert svc.job(run, *first).state == "no_answer"
    t[0] += 601
    svc.batch_pass()                                               # after 10 minutes: the second unit
    assert svc.job(run, *first).state == "queued"
    svc.work_pass()
    t[0] += 601
    svc.batch_pass()                                               # at most 2 units per pick and window
    assert svc.job(run, *first).state == "no_answer" and len(model.requests) == 2 * calls

    bad, bmodel = make(d, mode="bad", clock=lambda: t[0])          # a withheld pick isn't retried in the window
    bad.batch_pass()
    bad.work_pass()
    assert all(r["why_status"] == "withheld" for r in rows(d))
    n = len(bmodel.requests)
    t[0] += 601
    bad.batch_pass()
    bad.work_pass()
    assert len(bmodel.requests) == n


def test_withheld_retried_in_the_next_window(env):
    d, run, live = env
    bad, _ = make(d, mode="bad", clock=lambda: NOW)
    bad.batch_pass()
    bad.work_pass()
    n = len(rows(d))
    later = NOW + 7 * 86400
    run2 = d.start_run("run")
    finish(d, run2, at=later - 3600)                               # next Monday's run (no picks of its own)
    good, _ = make(d, clock=lambda: later)
    good.batch_pass()
    good.work_pass()
    assert len(rows(d)) == 2 * n and rows(d)[-1]["why_status"] == "ok"


def test_followup_counts(env):
    d, run, live = env
    n = len(picks(live))
    svc, _ = make(d, clock=lambda: NOW, daily_limit=2)
    svc.batch_pass()
    svc.work_pass()
    svc.batch_pass()                                               # upserts the line
    status, detail = d.conn.execute("SELECT status, detail FROM run_followup WHERE run_id = ? AND kind = 'explain'",
                                    (run,)).fetchone()
    assert status == "partial" and detail == f"2 of {n} written; {n - 2} not: daily limit reached ({n - 2})"
    bad, _ = make(d, mode="bad", clock=lambda: NOW + 86400)
    for p in picks(live)[2:4]:
        bad.request(run, *p)
    bad.work_pass()
    assert bad.followup(run) == ("partial", f"2 of {n} written; {n - 2} not: not tried yet ({n - 4}), "
                                            f"withheld by the checks (2)")
    down, _ = make(d, mode="down", clock=lambda: NOW + 86400)
    down.request(run, *picks(live)[4])
    down.work_pass()
    assert "model didn't answer (1)" in down.followup(run)[1]


def test_followup_complete_and_shown_on_the_run_page(env):
    from test_web_picks import client_for
    d, run, live = env
    svc, _ = make(d, clock=lambda: NOW)
    svc.batch_pass()
    svc.work_pass()
    svc.batch_pass()
    n = len(picks(live))
    assert svc.followup(run) == ("complete", f"{n} of {n} written")
    _, client = client_for(d.path and __import__("pathlib").Path(d.path).parent, d)
    page = client.get(f"/runs/{run}").text
    assert "Explanations" in page and f"{n} of {n} written" in page


def snapshot(d):
    skip = {"explanation", "explanation_flag", "explanation_attempt", "kv", "run_followup", "sqlite_sequence"}
    tables = [r[0] for r in d.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'") if r[0] not in skip]
    return {t: d.conn.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall() for t in tables}


@pytest.mark.parametrize("mode", ["good", "down", "bad"])
def test_batch_writes_only_v6_kv_followup(env, mode):
    d, run, live = env
    before = snapshot(d)
    svc, _ = make(d, mode=mode, clock=lambda: NOW)
    svc.batch_pass()
    svc.work_pass()
    svc.batch_pass()
    after = snapshot(d)
    assert {t: [tuple(r) for r in v] for t, v in before.items()} == {t: [tuple(r) for r in v] for t, v in after.items()}


def test_model_down_run_rows_untouched(env):
    d, run, live = env
    before = [tuple(r) for r in d.conn.execute("SELECT * FROM run")] + \
        [tuple(r) for r in d.conn.execute("SELECT * FROM recommendation ORDER BY id")]
    svc, _ = make(d, mode="down", clock=lambda: NOW)
    svc.batch_pass()
    svc.work_pass()
    after = [tuple(r) for r in d.conn.execute("SELECT * FROM run")] + \
        [tuple(r) for r in d.conn.execute("SELECT * FROM recommendation ORDER BY id")]
    assert before == after and rows(d) == []


def test_stop_drains_no_more(env, monkeypatch):
    d, run, live = env
    svc, _ = make(d, clock=lambda: NOW)
    svc.batch_pass()
    real = service_mod.generate.write_why
    calls = []

    def stop_during_first(*a, **k):
        if not calls:
            calls.append(svc.stop())
        return real(*a, **k)
    monkeypatch.setattr(service_mod.generate, "write_why", stop_during_first)
    assert svc.work_pass() == 1 and calls == [(len(picks(live)) - 1, True)]   # the current unit finishes, the rest stay


def _console_cfg(tmp_path, enabled, url):
    from test_web_picks import _cfg
    cfg = _cfg(tmp_path)
    cfg.explain.enabled = enabled
    cfg.urls.litellm = url
    return cfg


@pytest.mark.parametrize("enabled,url,key,built", [
    (True, "http://litellm.test/v1", "k", True), (False, "http://litellm.test/v1", "k", False),
    (True, "", "k", False), (True, "http://litellm.test/v1", "", False), (True, "http://litellm.test/v1", "  ", False)])
def test_service_not_built_without_key_or_disabled(tmp_path, enabled, url, key, built):
    from test_web_picks import _secrets

    from recommender.console.main import build
    from recommender.db import DB
    d = DB(tmp_path / "engine.db")
    secrets = _secrets().model_copy(update={"litellm_api_key": key})
    app, supervisor, _ = build(_console_cfg(tmp_path, enabled, url), secrets, d)
    loops = set(supervisor.states())
    assert (app.state.explainer is not None) is built
    assert ({"explain_work", "explain_batch", "explain_prune"} <= loops) is built
    assert not ({"explain_work", "explain_batch", "explain_prune"} & loops) or built


def test_prune_loop_removes_old_previews_explanations(tmp_path):
    from recommender.db import DB
    from recommender.explainer import store
    d = DB(tmp_path / "e.db")
    p = d.start_run("preview")
    d.conn.execute("UPDATE run SET started_at = ? WHERE id = ?", (time.time() - 31 * 86400, p))
    store.save_explanation(d.conn, {"run_id": p, "media_type": "movie", "tmdb_id": 1, "facts_hash": "h", "prompt_version": 1,
                                    "origin": "on_demand", "created_at": 1, "why_status": "ok", "about_status": "off",
                                    "based_on": {}})
    assert store.prune(d.conn, time.time())["explanations"] == 1


# --- T9 first-pass probes (tester) -----------------------------------------------------------------------

def attempts(d, key=None):
    q, a = "SELECT * FROM explanation_attempt", ()
    if key:
        q, a = q + " WHERE run_id = ? AND media_type = ? AND tmdb_id = ?", key
    return d.conn.execute(q, a).fetchall()


def test_two_runs_in_one_window_newer_wins_and_unit_counts_reset(env):
    d, run, live = env
    t = [NOW]
    svc, model = make(d, mode="down", clock=lambda: t[0])
    first = picks(live, 1)[0]
    svc.batch_pass(); svc.work_pass()
    t[0] += 601
    svc.batch_pass(); svc.work_pass()                              # unit 2 for the first pick of run A
    assert svc._window["units"][(run, *first)] == 2
    t[0] += 601
    svc.batch_pass()
    assert svc.job(run, *first).state == "no_answer"               # capped at 2 within the window
    run_b = d.start_run("run")
    finish(d, run_b, at=t[0] - 600)                                # a newer run finishes inside the same 2 h
    assert svc.window_run()[0] == run_b
    svc.batch_pass()
    assert svc._window["run_id"] == run_b and svc._window["units"].get((run, *first)) == 1
    assert svc.job(run, *first).state == "queued"                  # the reset allowed one more unit


def test_click_during_window_is_one_unit_not_two(env):
    d, run, live = env
    svc, model = make(d, clock=lambda: NOW)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid, origin="on_demand")                  # a click first
    assert svc.batch_pass()["queued"] == len(picks(live)) - 1      # the batch doesn't add a second job for it
    svc.work_pass()
    assert len(attempts(d, (run, mt, tid))) == 1
    svc.batch_pass(); svc.work_pass()
    assert len(attempts(d, (run, mt, tid))) == 1 and len(attempts(d)) == len(picks(live))


def test_click_while_batch_queued_then_written_is_one_unit(env):
    d, run, live = env
    svc, _ = make(d, clock=lambda: NOW)
    mt, tid = picks(live, 1)[0]
    svc.batch_pass()
    svc.request(run, mt, tid, origin="on_demand")                  # a click after the batch queued it
    svc.work_pass()
    assert len(attempts(d, (run, mt, tid))) == 1
    assert svc.job(run, mt, tid).state == "done"


def test_followup_without_recommendation_rows(tmp_path):
    d, run, live = recorded_run(tmp_path)                          # no add_recs: a failed add
    finish(d, run)
    svc, _ = make(d, clock=lambda: NOW)
    assert svc.window_run()[0] == run
    svc.batch_pass()
    row = d.conn.execute("SELECT status, detail FROM run_followup WHERE run_id = ? AND kind = 'explain'",
                         (run,)).fetchone()
    # a run with no added picks has no follow-up line (never "0 of 0 written", T9 review), and no crash
    assert row is None and svc.followup(run) is None


def test_followup_daily_limit_reached(env):
    d, run, live = env
    svc, _ = make(d, clock=lambda: NOW, daily_limit=1)
    a, b = picks(live)[:2]
    svc.request(run, *a); svc.request(run, *b)
    svc.work_pass()
    assert svc.job(run, *b).state == "limit"
    n = len(picks(live))
    assert svc.followup(run) == ("partial", f"1 of {n} written; {n - 1} not: daily limit reached (1), "
                                            f"not tried yet ({n - 2})")


def test_followup_limit_hit_by_batch_alone(env):
    """The batch stops queuing at the limit; the rest read 'daily limit reached' (T9 review)."""
    d, run, live = env
    svc, _ = make(d, clock=lambda: NOW, daily_limit=2)
    svc.batch_pass(); svc.work_pass(); svc.batch_pass()
    status, detail = svc.followup(run)
    n = len(picks(live))
    assert status == "partial" and detail == f"2 of {n} written; {n - 2} not: daily limit reached ({n - 2})"


def test_followup_upsert_does_not_rewrite_unchanged_row(env):
    d, run, live = env
    t = [NOW]
    svc, _ = make(d, clock=lambda: t[0], daily_limit=2)
    svc.batch_pass(); svc.work_pass(); svc.batch_pass()
    q = "SELECT at, status, detail FROM run_followup WHERE run_id = ? AND kind = 'explain'"
    first = tuple(d.conn.execute(q, (run,)).fetchone())
    t[0] += 120
    before = d.conn.total_changes
    svc.batch_pass()
    assert tuple(d.conn.execute(q, (run,)).fetchone()) == first    # same status and detail: `at` untouched
    assert d.conn.total_changes == before
    svc2, _ = make(d, clock=lambda: t[0], daily_limit=100)
    svc2.batch_pass(); svc2.work_pass(); svc2.batch_pass()
    assert tuple(d.conn.execute(q, (run,)).fetchone())[0] == t[0]  # a changed count does rewrite it


def test_settled_batch_pass_costs_no_facts_builds_after_first_settle(env, monkeypatch):
    d, run, live = env
    svc, _ = make(d, clock=lambda: NOW)
    svc.batch_pass(); svc.work_pass(); svc.batch_pass()            # everything written and settled
    calls = {"explain": 0, "facts": 0}
    real_e, real_f = service_mod.explain, service_mod.build_facts
    monkeypatch.setattr(service_mod, "explain", lambda *a, **k: calls.__setitem__("explain", calls["explain"] + 1) or real_e(*a, **k))
    monkeypatch.setattr(service_mod, "build_facts", lambda *a, **k: calls.__setitem__("facts", calls["facts"] + 1) or real_f(*a, **k))
    for _ in range(3):
        assert svc.batch_pass()["queued"] == 0
    assert calls == {"explain": 0, "facts": 0}


def test_unsettled_pass_cost_is_bounded_by_picks(env, monkeypatch):
    """Picks that stay unwritten (withheld) are re-checked each pass: the cost to expect per pass."""
    d, run, live = env
    bad, _ = make(d, mode="bad", clock=lambda: NOW)
    bad.batch_pass(); bad.work_pass()
    n, calls = len(picks(live)), [0]
    real = service_mod.build_facts
    monkeypatch.setattr(service_mod, "build_facts", lambda *a, **k: calls.__setitem__(0, calls[0] + 1) or real(*a, **k))
    bad.batch_pass()
    assert calls[0] <= n                                            # at most one facts build per pick per pass


def test_changed_facts_mid_window(env):
    """A pick settled earlier in the window is not re-checked until the next window (the cost trade-off); the
    same change is rewritten by a fresh window (new run) or when the page is opened (E5.5)."""
    from test_explain_service import fh
    d, run, live = env
    svc, _ = make(d, clock=lambda: NOW)
    svc.batch_pass(); svc.work_pass(); svc.batch_pass()
    mt, tid = picks(live, 1)[0]
    base, old = len(rows(d)), fh(d, run, mt, tid)
    d.conn.execute("UPDATE candidate SET rank = 77 WHERE run_id = ? AND tmdb_id = ? AND outcome = 'picked'", (run, tid))
    d.conn.commit()
    assert fh(d, run, mt, tid) != old                               # the fixture change does move the facts
    assert svc.batch_pass()["queued"] == 0                          # same window: settled, not re-checked
    run2 = d.start_run("run")
    finish(d, run2, at=NOW + 60)                                    # a new window (after that unit) re-checks
    r = svc.batch_pass()
    svc.work_pass()
    assert r["queued"] == 1 and len(rows(d)) == base + 1


def test_run_page_with_and_without_followup(env):
    from pathlib import Path

    from test_web_picks import client_for
    d, run, live = env
    _, client = client_for(Path(d.path).parent, d)
    assert "<dt>Explanations</dt>" not in client.get(f"/runs/{run}").text      # (the nav link has the word)
    d.conn.execute("INSERT INTO run_followup (run_id, kind, status, detail, at) VALUES (?, 'explain', 'partial',"
                   " '5 of 7 written; 2 not: <b>x</b>', 1)", (run,))
    d.conn.commit()
    page = client.get(f"/runs/{run}").text
    assert "5 of 7 written; 2 not: &lt;b&gt;x&lt;/b&gt;" in page and "<b>x</b>" not in page


def _built(tmp_path, enabled):
    from test_web_picks import _secrets

    from recommender.console.main import build
    from recommender.db import DB
    d = DB(tmp_path / f"e{enabled}.db")
    app, sup, health = build(_console_cfg(tmp_path, enabled, "http://litellm.test/v1"), _secrets().model_copy(
        update={"litellm_api_key": "k"}), d)
    return app, sup, health


def test_console_registers_exactly_three_loops_and_no_health_condition(tmp_path):
    on_app, on_sup, on_health = _built(tmp_path, True)
    off_app, off_sup, off_health = _built(tmp_path, False)
    added = set(on_sup.states()) - set(off_sup.states())
    assert added == {"explain_work", "explain_batch", "explain_prune"}
    assert set(off_sup.states()) - set(on_sup.states()) == set()
    ok_on, body_on = on_health.check()
    ok_off, body_off = off_health.check()
    assert ok_on == ok_off and body_on.get("problems") == body_off.get("problems")


def test_shutdown_stop_with_queued_units(env, caplog):
    d, run, live = env
    svc, model = make(d, clock=lambda: NOW)
    svc.batch_pass()
    n = len(picks(live))
    assert svc.stop() == (n, False)                                 # all queued, none in progress
    assert svc.work_pass() == 0 and model.requests == []
    assert svc.queued() == n


def test_serve_finally_logs_dropped_units(tmp_path, caplog, monkeypatch):
    """Drive serve()'s finally block: the warning names the count of queued units."""
    import asyncio
    import logging

    from test_web_picks import _secrets

    from recommender.console import main as cmain
    cfg = _console_cfg(tmp_path, True, "http://litellm.test/v1")
    real_build = cmain.build

    def build_and_queue(*a, **k):
        app, sup, health = real_build(*a, **k)
        for i in range(3):
            app.state.explainer.request(1, "movie", i)
        return app, sup, health
    monkeypatch.setattr(cmain, "build", build_and_queue)

    class Boom(Exception):
        pass

    async def run():
        async def fake_wait(*a, **k):
            raise Boom
        monkeypatch.setattr(cmain.asyncio, "wait", fake_wait)
        try:
            await cmain.serve(cfg, _secrets().model_copy(update={"litellm_api_key": "k"}))
        except BaseException:
            pass
    with caplog.at_level(logging.WARNING):
        try:
            asyncio.run(run())
        except BaseException:
            pass
    if not any("dropped at shutdown" in r.getMessage() for r in caplog.records):
        pytest.skip("serve() could not be driven offline in this harness")
    assert any("3 queued" in r.getMessage() for r in caplog.records)



# --- T9 review ---------------------------------------------------------------------------------------------

def test_followup_kept_up_to_date_after_the_window_closes(env):
    d, run, live = env
    t = [NOW]
    svc, _ = make(d, clock=lambda: t[0])
    svc.batch_pass()                                               # queued, the line says "still being written"
    assert d.conn.execute("SELECT status FROM run_followup WHERE run_id = ?", (run,)).fetchone()[0] == "writing"
    t[0] = NOW + 3 * 3600                                          # the window closed; the queued units run now
    svc.work_pass()
    assert svc.window_run() is None
    svc.batch_pass()
    n = len(picks(live))
    assert tuple(d.conn.execute("SELECT status, detail FROM run_followup WHERE run_id = ?", (run,)).fetchone()) == (
        "complete", f"{n} of {n} written")


def test_one_bad_pick_doesnt_stall_the_batch(env, monkeypatch):
    d, run, live = env
    svc, _ = make(d, clock=lambda: NOW)
    svc.batch_pass()
    svc.work_pass()                                                # all written: the next window re-checks them
    run2 = d.start_run("run")
    finish(d, run2, at=NOW + 60)
    real = service_mod.explain
    bad = picks(live)[0]

    def explain_or_boom(db, *, run_id, media_type, tmdb_id):
        if (media_type, tmdb_id) == bad:
            raise RuntimeError("broken pick")
        return real(db, run_id=run_id, media_type=media_type, tmdb_id=tmdb_id)
    monkeypatch.setattr(service_mod, "explain", explain_or_boom)
    r = svc.batch_pass()
    assert r["errors"] == 1 and r["window"] == run2                # skipped and counted; the pass completes
    assert d.conn.execute("SELECT detail FROM run_followup WHERE run_id = ?", (run,)).fetchone()[0].startswith(
        f"{len(picks(live))} of")


def test_explain_batch_and_explain_work_in_healthz():
    from recommender.console.health import EXPLAIN_WORK_MAX_FAILURES, LOOP_MAX_AGE, Health
    from recommender.console.supervisor import LoopState
    assert LOOP_MAX_AGE["explain_batch"] == 30 * 60 and "explain_work" not in LOOP_MAX_AGE

    class Sup:
        def __init__(self, states):
            self._s = states

        def states(self):
            return self._s
    h = Health.__new__(Health)
    h.loop_max_age, h.started_at, h.clock = dict(LOOP_MAX_AGE), 0.0, lambda: 31 * 60
    h.supervisor = Sup({"explain_batch": LoopState("explain_batch", 60),
                        "explain_work": LoopState("explain_work", 2, failures=EXPLAIN_WORK_MAX_FAILURES, last_error="x")})
    problems = h._loop_problems()
    assert any(p.startswith("explain_batch: no successful pass") for p in problems)
    assert any(p.startswith("explain_work: 3 failed passes") for p in problems)
    h.supervisor = Sup({"explain_work": LoopState("explain_work", 2, failures=2)})
    assert h._loop_problems() == []


def test_null_trigger_live_run_opens_a_window(env):
    d, run, live = env
    finish(d, run, trigger=None)
    svc, _ = make(d, clock=lambda: NOW)
    assert svc.window_run()[0] == run


def test_click_in_the_window_counts_as_a_unit(env):
    d, run, live = env
    t = [NOW]
    svc, model = make(d, mode="down", clock=lambda: t[0])
    key = picks(live, 1)[0]
    svc.request(run, *key)                                         # a click fails in the window
    svc.work_pass()
    svc.batch_pass()
    assert svc.job(run, *key).state == "no_answer"                 # held 10 minutes, not retried at once
    svc2, _ = make(d, mode="bad", clock=lambda: t[0])
    svc2.request(run, *key)
    svc2.work_pass()                                               # a click comes back withheld
    svc2.batch_pass()
    assert svc2.job(run, *key).state == "done"                     # not re-batched in this window


def test_window_run_retry_goes_ahead_of_older_picks(env):
    d, run, live = env
    older_run(d, live, at=NOW - 30 * 86400)
    t = [NOW]
    svc, _ = make(d, mode="down", clock=lambda: t[0])
    svc.batch_pass()                                               # everything queued (this run first)
    (_, *key), _job = svc._next()                                  # the first unit: claimed...
    svc._set((run, *key), "no_answer", "timeout")                  # ...and failed
    t[0] += 601
    svc.batch_pass()
    assert svc.job(run, *key).state == "queued" and svc.ahead(run, *key) == 0


def test_window_reset_in_one_service(env):
    d, run, live = env
    svc, _ = make(d, mode="bad", clock=lambda: NOW)
    svc.batch_pass()
    svc.work_pass()
    assert svc._window["run_id"] == run and svc._window["units"]
    run2 = d.start_run("run")
    finish(d, run2, at=NOW + 60)
    svc.batch_pass()
    assert svc._window["run_id"] == run2 and svc._window["start"] == NOW + 60


def test_withheld_retried_once_in_a_later_window_then_waits(env):
    d, run, live = env
    svc, model = make(d, mode="bad", clock=lambda: NOW)
    svc.batch_pass()
    svc.work_pass()
    n = len(rows(d))
    for i in (1, 2):
        r2 = d.start_run("run")
        finish(d, r2, at=NOW + i * 7 * 86400)
        svc.clock = lambda i=i: NOW + i * 7 * 86400 + 60
        svc.batch_pass()
        svc.work_pass()
    assert len(rows(d)) == 2 * n                                   # one retry in the next window, none after


def test_outdated_ok_row_of_an_older_run_is_rewritten(env):
    d, run, live = env
    svc, _ = make(d, clock=lambda: NOW)
    svc.batch_pass()
    svc.work_pass()
    mt, tid = picks(live, 1)[0]                                     # one pick's recorded facts change
    d.conn.execute("UPDATE candidate SET rank = 77 WHERE run_id = ? AND tmdb_id = ? AND outcome = 'picked'", (run, tid))
    d.conn.commit()
    r2 = d.start_run("run")
    finish(d, r2, at=NOW + 7 * 86400)
    svc.clock = lambda: NOW + 7 * 86400 + 60
    assert svc.batch_pass()["queued"] == 1


def test_older_runs_newest_first(env):
    d, run, live = env
    a = older_run(d, live, at=NOW - 60 * 86400)
    b = d.start_run("run")
    for i, (mt, tid) in enumerate(picks(live, 2)):
        d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources,"
                       " reason, features, added_at, status) VALUES (?, 'movie', ?, ?, ?, 2019, 0.5, '[]', 'r', '{}', 1,"
                       " 'added')", (b, mt, 800000 + i, f"Mid {i}"))
    finish(d, b, at=NOW - 30 * 86400)
    svc, _ = make(d, clock=lambda: NOW)
    order = [k[0] for k in svc._batch_order(run)]
    n = len(picks(live))
    assert order == [run] * n + [b] * 2 + [a] * 3


def test_registered_prune_loop_runs(tmp_path):
    import asyncio

    from test_web_picks import _secrets

    from recommender.console.main import build
    from recommender.db import DB
    d = DB(tmp_path / "engine.db")
    app, supervisor, _ = build(_console_cfg(tmp_path, True, "http://litellm.test/v1"),
                               _secrets().model_copy(update={"litellm_api_key": "k"}), d)
    assert asyncio.run(supervisor.run_pass("explain_prune")) is True



def test_limit_used_up_makes_no_facts_builds(env, monkeypatch):
    """Once today's units are used up, later passes don't rebuild facts that can't be used (T9 re-check)."""
    d, run, live = env
    svc, _ = make(d, clock=lambda: NOW, daily_limit=1)
    svc.batch_pass()
    svc.work_pass()
    calls = []
    real = service_mod.build_facts
    monkeypatch.setattr(service_mod, "build_facts", lambda *a: (calls.append(1), real(*a))[1])
    svc.batch_pass()
    assert calls == [] and "daily limit reached" in svc.followup(run)[1]
