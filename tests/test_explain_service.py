"""pick-explainer T8: the ExplainService queue, daily limit and storage. No network: a mock transport whose
"model" writes a valid answer from the view it's sent (so the real prompt, checks and storage all run)."""

import datetime as dt
import json
import logging
import sqlite3
import threading
import time

import httpx
import pytest
from test_replay import recorded_run

from recommender.config import Explain
from recommender.explain import explain
from recommender.explainer import service as service_mod
from recommender.explainer import store
from recommender.explainer.client import LiteLlm
from recommender.explainer.facts import build_facts
from recommender.explainer.service import ExplainService
from recommender.feedback.schedule import TZ
from recommender.feedback.store import FeedbackStore


def answer_for(view: dict) -> dict:
    """What a well-behaved model writes for this view: each source in its exact words, the link, the rank."""
    ph = view["placeholders"]
    main = " ".join(f"It is {s}." for s in view["sources"]) or "{pick} was picked."
    return {"main": main, "lineage": "{pick} {seed1_link}." if "{seed1_link}" in ph else None,
            "selection": "It was {rank}." if "{rank}" in ph else None,
            "gaps": "The records say: {gaps}." if "{gaps}" in ph else None}


class Model:
    """A mock transport. `mode`: good | bad (withheld) | down (500) | slow_why (why times out) | about_bad."""

    def __init__(self, mode="good"):
        self.mode, self.requests, self.in_flight, self.max_in_flight = mode, [], 0, 0
        self._lock = threading.Lock()

    def __call__(self, request):
        with self._lock:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            body = json.loads(request.content)
            self.requests.append(body)
            time.sleep(0.01)
            system = body["messages"][0]["content"]
            about = '"known"' in system
            if self.mode == "down":
                return httpx.Response(500, text="down")
            if about and self.mode == "slow_about":
                raise httpx.ReadTimeout("slow", request=request)
            if about:
                data = {"known": True, "about": "A quiet harbour mystery." if self.mode != "about_bad" else "Picked for this server."}
            elif self.mode == "slow_why":
                raise httpx.ReadTimeout("slow", request=request)
            elif self.mode == "bad":
                data = {"main": "{pick} is for Marisol, who loved it.", "lineage": None, "selection": None, "gaps": None}
            else:
                data = answer_for(json.loads(body["messages"][1]["content"]))
            return httpx.Response(200, json={"model": "qwen3.6", "choices": [{"message": {"content": json.dumps(data)}}]})
        finally:
            with self._lock:
                self.in_flight -= 1


class Cfg:
    def __init__(self, **kw):
        self.explain = Explain(enabled=True, **kw)
        self.urls = type("U", (), {"litellm": "http://litellm.test/v1"})


def add_recs(d, run, live):
    for lane in live:
        for p in lane.picks:
            c = p.c
            d.conn.execute("INSERT OR IGNORE INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score,"
                           " sources, reason, features, added_at, status) VALUES (?, ?, ?, ?, ?, 2020, 0.5, '[]', 'r', '{}',"
                           " 1, 'added')", (run, lane.lane, c.media_type, c.tmdb_id, c.title))
    d.conn.commit()


@pytest.fixture
def env(tmp_path):
    d, run, live = recorded_run(tmp_path)
    add_recs(d, run, live)
    return d, run, live


def make(d, mode="good", clock=None, **cfg):
    model = Model(mode)
    llm = LiteLlm("http://litellm.test/v1", "k", "home-ai", transport=httpx.MockTransport(model))
    svc = ExplainService(d, FeedbackStore(d), Cfg(**cfg), llm, clock=clock or time.time)
    return svc, model


def picks(live, n=None):
    out = [(p.c.media_type, p.c.tmdb_id) for lane in live for p in lane.picks]
    return out[:n] if n else out


def fh(d, run, mt, tid):
    return build_facts(d, explain(d, run_id=run, media_type=mt, tmdb_id=tid))["facts_hash"]


def rows(d):
    return [dict(r) for r in d.conn.execute("SELECT * FROM explanation ORDER BY id")]


def test_about_and_why_one_row(env):
    d, run, live = env
    svc, model = make(d)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    assert svc.work_pass() == 1
    [r] = rows(d)
    assert r["why_status"] == "ok" and r["why_text"] and r["about_status"] == "ok" and r["about_text"]
    assert r["origin"] == "on_demand" and r["prompt_version"] == service_mod.prompt.PROMPT_VERSION and r["facts_hash"] == fh(d, run, mt, tid)
    assert [b["model"] for b in model.requests] == ["home-ai", "home-ai"]
    a = d.conn.execute("SELECT outcome, calls FROM explanation_attempt").fetchone()
    assert tuple(a) == ("ok", 2) and svc.job(run, mt, tid).state == "done"


def test_one_call_at_a_time(env):
    d, run, live = env
    svc, model = make(d)
    for mt, tid in picks(live, 4):
        svc.request(run, mt, tid, "batch")
    threads = [threading.Thread(target=svc.work_pass) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert model.max_in_flight == 1 and len(rows(d)) == 4


def test_on_demand_before_batch_and_dedup(env):
    d, run, live = env
    svc, model = make(d)
    (a, b, c) = picks(live, 3)
    svc.request(run, *a, "batch")
    svc.request(run, *b, "batch")
    svc.request(run, *c, "on_demand")
    svc.request(run, *a, "batch")                              # dedup: one entry per pick
    assert svc.ahead(run, *c) == 0 and svc.ahead(run, *b) == 2
    svc.request(run, *b, "on_demand")                          # a click moves a queued batch unit up,
    assert svc.ahead(run, *c) == 0 and svc.ahead(run, *b) == 1   # behind earlier clicks (first in, first out)
    svc.work_pass()
    order = [(r["media_type"], r["tmdb_id"]) for r in rows(d)]
    assert order == [c, b, a] and len(order) == 3


def test_click_queues_without_any_desktop_check(env):
    d, run, live = env
    svc, model = make(d)
    mt, tid = picks(live, 1)[0]
    s = svc.open_pick(run, mt, tid, fh(d, run, mt, tid))
    assert s["job"].state == "queued" and model.requests == []  # no probe, no call until the worker runs


def test_no_answer_stores_nothing_and_page_state_is_facts_with_retry(env):
    d, run, live = env
    svc, model = make(d, mode="down")
    mt, tid = picks(live, 1)[0]
    svc.open_pick(run, mt, tid, fh(d, run, mt, tid))
    svc.work_pass()
    assert rows(d) == [] and svc.job(run, mt, tid).state == "no_answer"
    assert [b["model"] for b in model.requests] == ["home-ai"]  # why first; no About after no answer, no other model
    assert tuple(d.conn.execute("SELECT outcome FROM explanation_attempt").fetchone()) == ("no_answer",)
    svc.open_pick(run, mt, tid, fh(d, run, mt, tid))           # reopening within 10 minutes doesn't retry
    assert svc.job(run, mt, tid).state == "no_answer"
    svc.request(run, mt, tid, "on_demand")                     # Try again does
    assert svc.job(run, mt, tid).state == "queued"


def test_withheld_not_stored_as_ok_and_counted(env):
    d, run, live = env
    svc, model = make(d, mode="bad")
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    [r] = rows(d)
    assert r["why_status"] == "withheld" and r["why_text"] is None and r["why_template"] is None
    failures = json.loads(r["why_failures"])
    assert {"verb", "people", "title_free"} <= set(failures) and any(f.startswith("retry:") for f in failures)
    assert len(model.requests) == 3                            # About, why, one retry
    assert store.rates(d.conn, 0)["units"] == {"withheld": 1}            # counted for X2


def test_timeout_midway_nothing_stored(env):
    d, run, live = env
    svc, model = make(d, mode="slow_why")
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    assert rows(d) == [] and svc.job(run, mt, tid).state == "no_answer"
    assert svc.job(run, mt, tid).detail == "timeout"


def chicago(y, m, day, h=12):
    return dt.datetime(y, m, day, h, tzinfo=TZ).timestamp()


def test_limit_chicago_day_then_facts(env):
    d, run, live = env
    now = [chicago(2026, 11, 1, 0) + 1800]                     # 00:30 on the DST change day (CDT -> CST)
    svc, model = make(d, clock=lambda: now[0], daily_limit=2)
    ps = picks(live, 4)
    for mt, tid in ps[:3]:
        svc.request(run, mt, tid)
    svc.work_pass()
    assert [svc.job(run, *p).state for p in ps[:3]] == ["done", "done", "limit"] and len(rows(d)) == 2
    svc.open_pick(run, *ps[2], fh(d, run, *ps[2]))             # same day: no new unit
    assert svc.job(run, *ps[2]).state == "limit"
    now[0] = chicago(2026, 11, 1, 23) + 3000                   # 23:50 the same (25-hour) day: still the limit
    svc.open_pick(run, *ps[2], fh(d, run, *ps[2]))
    assert svc.job(run, *ps[2]).state == "limit"
    now[0] = chicago(2026, 11, 2, 0) + 600                     # 00:10 next day: queued again
    svc.open_pick(run, *ps[2], fh(d, run, *ps[2]))
    svc.work_pass()
    assert svc.job(run, *ps[2]).state == "done" and len(rows(d)) == 3


def test_about_on_by_default(env):
    d, run, live = env
    svc, _ = make(d)
    assert svc.about_on()


def test_about_off_not_generated_not_shown(env):
    d, run, live = env
    svc, model = make(d)
    svc.set_about(False)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    [r] = rows(d)
    assert r["about_status"] == "off" and r["about_text"] is None and len(model.requests) == 1
    assert not any('"known"' in b["messages"][0]["content"] for b in model.requests)
    svc.set_about(True)
    assert svc.about_on()


def test_about_withheld_why_still_shown(env):
    d, run, live = env
    svc, _ = make(d, mode="about_bad")
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    [r] = rows(d)
    assert r["about_status"] == "withheld" and r["about_text"] is None and r["why_status"] == "ok"


def test_stale_marked_and_replaced(env):
    d, run, live = env
    svc, model = make(d)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    h0 = fh(d, run, mt, tid)
    assert not svc.shown(run, mt, tid, h0)["stale"]
    d.conn.execute("INSERT INTO owner_rule (id, kind, media_type, tmdb_id, title, created_at)"
                   " VALUES (9, 'block', ?, ?, 'Y', 1796000000)", (mt, tid))
    d.conn.execute("INSERT INTO run_rule (run_id, rule_id, effect) VALUES (?, 9, 'applied_no_change')", (run,))
    d.conn.commit()
    h1 = fh(d, run, mt, tid)
    assert h1 != h0
    s = svc.open_pick(run, mt, tid, h1)
    assert s["stale"] and s["row"]["facts_hash"] == h0 and s["job"].state == "queued"   # shown as older, replaced
    svc.work_pass()
    s = svc.shown(run, mt, tid, h1)
    assert not s["stale"] and s["row"]["facts_hash"] == h1 and len(rows(d)) == 2


def test_reused_across_restart(env):
    d, run, live = env
    svc, model = make(d)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    svc2, model2 = make(d)                                     # a restarted console
    s = svc2.open_pick(run, mt, tid, fh(d, run, mt, tid))
    assert s["row"] and not s["stale"] and s["job"] is None and model2.requests == []


def test_rewrite_withheld_keeps_the_previous_ok_text(env):
    d, run, live = env
    svc, _ = make(d)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    bad, _ = make(d, mode="bad")
    bad.request(run, mt, tid, "rewrite")
    bad.work_pass()
    s = svc.shown(run, mt, tid, fh(d, run, mt, tid))
    assert s["row"]["why_status"] == "withheld" and s["why_row"]["why_status"] == "ok"


class BusyOnSave(FeedbackStore):
    def write_now(self, fn, busy_ms=None):
        name = getattr(fn, "__name__", "")
        if name == "write":
            raise sqlite3.OperationalError("database is locked")
        return super().write_now(fn, busy_ms)


def test_write_busy_not_saved_logged_no_half_row(env, caplog):
    d, run, live = env
    model = Model()
    llm = LiteLlm("http://litellm.test/v1", "k", "home-ai", transport=httpx.MockTransport(model))
    svc = ExplainService(d, BusyOnSave(d), Cfg(), llm)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    with caplog.at_level(logging.WARNING):
        svc.work_pass()
    assert rows(d) == [] and "not saved" in caplog.text
    assert tuple(d.conn.execute("SELECT outcome, detail FROM explanation_attempt").fetchone()) == ("not_saved", "busy")
    assert (svc.job(run, mt, tid).state, svc.job(run, mt, tid).detail) == ("no_answer", "not_saved")


def test_write_missing_queues_all_live_picks_once_within_limit(env):
    d, run, live = env
    svc, _ = make(d, daily_limit=3)
    n = len(picks(live))
    assert n > 3
    r = svc.write_missing()
    assert r == {"missing": n, "queued": 3, "over_limit": n - 3}
    assert svc.write_missing()["queued"] == 0                  # already queued: never twice
    svc.work_pass()
    assert len(rows(d)) == 3
    svc2, _ = make(d, daily_limit=100)
    assert svc2.write_missing() == {"missing": n - 3, "queued": n - 3 - 0, "over_limit": 0}


def test_dry_run_and_preview_picks_can_be_written_on_demand(tmp_path):
    d, run, live = recorded_run(tmp_path, kind="dry-run")
    svc, _ = make(d)
    mt, tid = picks(live, 1)[0]
    svc.open_pick(run, mt, tid, fh(d, run, mt, tid))
    svc.work_pass()
    assert len(rows(d)) == 1
    assert svc.write_missing()["missing"] == 0                 # never batched: live picks only


def test_pruned_preview_is_never_written(tmp_path):
    d, run, live = recorded_run(tmp_path, kind="preview")
    d.conn.execute("UPDATE run SET lineage_gaps = ? WHERE id = ?", (json.dumps(["details pruned after 30 days"]), run))
    d.conn.commit()
    svc, model = make(d)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    assert rows(d) == [] and model.requests == [] and svc.job(run, mt, tid).state == "skipped"


def test_unit_deadline_shared_across_calls(env, monkeypatch):
    """An on-demand unit gets timeout_s (60 s) in all; why goes first, About gets what's left (T8 review)."""
    d, run, live = env
    seen = []
    real = LiteLlm.ask

    def spy(self, messages, *, timeout_s):
        seen.append(("about" if '"known"' in messages[0]["content"] else "why", timeout_s))
        return real(self, messages, timeout_s=timeout_s)
    monkeypatch.setattr(LiteLlm, "ask", spy)
    t = [0.0]
    svc, _ = make(d)
    svc.monotonic = lambda: t[0]
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    real_why = service_mod.generate.write_why

    def why_then_time_passes(*a, **k):
        r = real_why(*a, **k)
        t[0] += 50                                             # why took 50 s of the 60 s budget
        return r
    monkeypatch.setattr(service_mod.generate, "write_why", why_then_time_passes)
    svc.work_pass()
    assert seen[0] == ("why", 60) and seen[1][0] == "about" and seen[1][1] == pytest.approx(10)


def test_batch_unit_deadline(env, monkeypatch):
    d, run, live = env
    seen = []
    real = LiteLlm.ask
    monkeypatch.setattr(LiteLlm, "ask", lambda self, m, *, timeout_s: (seen.append(timeout_s), real(self, m, timeout_s=timeout_s))[1])
    svc, _ = make(d)
    svc.request(run, *picks(live, 1)[0], "batch")
    svc.work_pass()
    assert seen and seen[0] == 180                             # per call; 3 x 180 s for the unit

def test_a_failing_unit_never_stops_the_worker(env, monkeypatch):
    d, run, live = env
    svc, _ = make(d)
    (a, b) = picks(live, 2)
    svc.request(run, *a)
    svc.request(run, *b)
    real = service_mod.build_facts
    calls = []

    def boom_once(db, x):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("bad facts")
        return real(db, x)
    monkeypatch.setattr(service_mod, "build_facts", boom_once)
    assert svc.work_pass() == 2
    assert svc.job(run, *a).state == "no_answer" and svc.job(run, *b).state == "done"


# --- T8 tester probes ------------------------------------------------------------------------------------

V6 = {"explanation", "explanation_flag", "explanation_attempt"}


def dump(d):
    """Every table's rows, except the v6 tables; kv without the explain_about key."""
    out = {}
    names = [r[0] for r in d.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
    for n in sorted(set(names) - V6):
        q = "SELECT * FROM kv WHERE key != 'explain_about'" if n == "kv" else f"SELECT * FROM {n}"
        out[n] = [tuple(r) for r in d.conn.execute(q)]
    return out


def test_request_while_same_pick_writing_adds_no_second_unit(env, monkeypatch):
    d, run, live = env
    svc, model = make(d)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    real = service_mod.generate.write_about
    seen = []

    def about_with_clicks(*a, **k):
        if not seen:                                            # once, during the first unit
            seen.append(svc.job(run, mt, tid).state)
            seen.append(svc.request(run, mt, tid, "on_demand").seq == svc.job(run, mt, tid).seq)   # a double click
            seen.append(svc.job(run, mt, tid).origin)           # the writing unit's origin is unchanged
            svc.request(run, mt, tid, "rewrite")                # a Rewrite mid-write is kept as a follow-up
        return real(*a, **k)
    monkeypatch.setattr(service_mod.generate, "write_about", about_with_clicks)
    assert svc.work_pass() == 2                                 # the unit, then the follow-up rewrite
    assert seen == ["writing", True, "on_demand"]
    assert [r["origin"] for r in rows(d)] == ["on_demand", "rewrite"]
    assert svc.job(run, mt, tid).state == "done" and svc.work_pass() == 0

def test_non_picks_never_spend_a_unit(env):
    """A runner-up, an id not in the run and an unknown run are skipped before the claim (T8 tester finding)."""
    d, run, live = env
    svc, model = make(d)
    ps = set(picks(live))
    ru = [tuple(r) for r in d.conn.execute("SELECT media_type, tmdb_id FROM candidate WHERE run_id = ?"
                                           " AND outcome = 'ranked'", (run,))]
    ru = [x for x in ru if x not in ps]
    assert ru, "fixture has a runner-up"
    for key in ((run, *ru[0]), (run, "movie", 999999999), (999, "movie", 1)):
        svc.request(*key)
    assert svc.work_pass() == 3
    for key in ((run, *ru[0]), (run, "movie", 999999999), (999, "movie", 1)):
        assert (svc.job(*key).state, svc.job(*key).detail) == ("skipped", "not a pick of this run")
    assert rows(d) == [] and model.requests == [] and store.units_today(d.conn, time.time()) == 0

def test_sweep_relabels_a_started_unit_after_10_minutes_and_it_still_counts(env):
    """Intended (T8 decision): `sweep_stale` only relabels the
    row (no_answer / stale), and `units_today` counts every attempt row of the day whatever its outcome, so a
    unit left `started` 11 minutes ago still counts against today's limit. That fails safe (a unit that may
    have made calls is never refunded), and E7.1 only asks for a cap."""
    d, run, live = env
    now = chicago(2026, 12, 2, 12)
    d.conn.execute("INSERT INTO explanation_attempt (at, run_id, media_type, tmdb_id, origin, outcome)"
                   " VALUES (?, ?, 'movie', 1, 'batch', 'started')", (now - 660, run))
    d.conn.commit()
    a, b = picks(live, 2)
    svc, _ = make(d, clock=lambda: now, daily_limit=1)
    svc.request(run, *a)
    svc.work_pass()
    assert svc.job(run, *a).state == "limit" and rows(d) == []
    old = d.conn.execute("SELECT outcome, detail FROM explanation_attempt ORDER BY id").fetchone()
    assert tuple(old) == ("no_answer", "stale")                             # swept by the claim that was refused
    svc2, _ = make(d, clock=lambda: now, daily_limit=2)                      # one more unit of room
    svc2.request(run, *b)
    svc2.work_pass()
    assert svc2.job(run, *b).state == "done" and len(rows(d)) == 1


def test_swept_unit_from_yesterday_never_counts(env):
    d, run, live = env
    now = chicago(2026, 12, 2, 12)
    d.conn.execute("INSERT INTO explanation_attempt (at, run_id, media_type, tmdb_id, origin, outcome)"
                   " VALUES (?, ?, 'movie', 1, 'batch', 'started')", (now - 86400, run))
    d.conn.commit()
    svc, _ = make(d, clock=lambda: now, daily_limit=1)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    assert svc.job(run, mt, tid).state == "done"


def test_started_5_minutes_ago_still_counts(env):
    d, run, live = env
    now = chicago(2026, 12, 2, 12)
    svc, model = make(d, clock=lambda: now, daily_limit=1)
    d.conn.execute("INSERT INTO explanation_attempt (at, run_id, media_type, tmdb_id, origin, outcome)"
                   " VALUES (?, ?, 'movie', 1, 'batch', 'started')", (now - 300, run))
    d.conn.commit()
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    assert svc.job(run, mt, tid).state == "limit" and model.requests == [] and rows(d) == []


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_limit_exactly_at_daily_limit(env, limit):
    d, run, live = env
    svc, model = make(d, daily_limit=limit)
    ps = picks(live, limit + 1)
    for p in ps:
        svc.request(run, *p)
    svc.work_pass()
    assert [svc.job(run, *p).state for p in ps] == ["done"] * limit + ["limit"]
    assert len(rows(d)) == limit and len(model.requests) == 2 * limit        # the refused unit made no call
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_attempt").fetchone()[0] == limit


def test_no_answer_units_count_against_the_limit(env):
    d, run, live = env
    svc, _ = make(d, mode="down", daily_limit=1)
    a, b = picks(live, 2)
    svc.request(run, *a)
    svc.request(run, *b)
    svc.work_pass()
    assert [svc.job(run, *p).state for p in (a, b)] == ["no_answer", "limit"]


def test_job_and_ahead_with_many_queued(env, monkeypatch):
    d, run, live = env
    svc, _ = make(d)
    keys = [(run, "movie", 5000 + i) for i in range(40)]
    for i, k in enumerate(keys):
        svc.request(*k, "batch" if i % 2 == 0 else "on_demand")
    assert all(svc.job(*k).state == "queued" for k in keys)
    on_demand = [k for i, k in enumerate(keys) if i % 2]
    batch = [k for i, k in enumerate(keys) if i % 2 == 0]
    assert [svc.ahead(*k) for k in on_demand] == list(range(20))            # on demand first, in click order
    assert [svc.ahead(*k) for k in batch] == [20 + i for i in range(20)]
    assert svc.ahead(run, "movie", 1) == 0 and svc.job(run, "movie", 1) is None   # unknown key: nothing ahead
    svc.request(*batch[-1], "on_demand")                                      # the last batch unit is clicked
    assert svc.ahead(*batch[-1]) == 20                                        # after all 20 earlier clicks (FIFO)
    assert svc.ahead(*batch[0]) == 21                                         # and it now sits before batch[0]
    assert svc.job(*batch[-1]).origin == "on_demand"


def test_ahead_counts_the_unit_being_written(env, monkeypatch):
    d, run, live = env
    svc, _ = make(d)
    a, b = picks(live, 2)
    svc.request(run, *a)
    svc.request(run, *b)
    real = service_mod.generate.write_about
    seen = []

    def spy(*x, **k):
        seen.append((svc.job(run, *a).state, svc.ahead(run, *b), svc.ahead(run, *a)))
        return real(*x, **k)
    monkeypatch.setattr(service_mod.generate, "write_about", spy)
    svc.work_pass()
    assert seen[0] == ("writing", 1, 0)


def test_write_missing_newest_run_first_and_skips_explained(env):
    d, run1, live = env
    run2 = d.start_run("run")                                           # a title is recommended once ever, so
    ps = picks(live)                                                     # move three picks to a second, older run
    for mt, tid in ps[:3]:
        d.conn.execute("UPDATE recommendation SET run_id = ? WHERE media_type = ? AND tmdb_id = ?", (run2, mt, tid))
    d.conn.execute("UPDATE run SET started_at = 5000 WHERE id = ?", (run1,))   # run1 has the lower id but is newer
    d.conn.execute("UPDATE run SET started_at = 2000 WHERE id = ?", (run2,))
    d.conn.commit()
    svc, _ = make(d, daily_limit=100)
    done = (run1, *ps[3])
    svc.request(*done)
    svc.work_pass()                                                     # one pick of the newest run explained
    r = svc.write_missing()
    n = len(ps)
    assert r == {"missing": n - 1, "queued": n - 1, "over_limit": 0}
    assert svc.job(*done).state == "done"                               # not queued again
    order = [k[0] for k, j in sorted(svc._jobs.items(), key=lambda kv: kv[1].seq) if j.state == "queued"]
    assert order == [run1] * (n - 4) + [run2] * 3                       # newest run (by time) first
    assert all(j.origin == "backfill" for j in svc._jobs.values() if j.state == "queued")
    svc.work_pass()
    assert svc.write_missing() == {"missing": 0, "queued": 0, "over_limit": 0}


def test_write_missing_counts_units_already_used_today(env):
    d, run, live = env
    svc, _ = make(d, daily_limit=3)
    svc.request(run, *picks(live, 1)[0])
    svc.work_pass()                                                     # one unit used
    n = len(picks(live))
    assert svc.write_missing() == {"missing": n - 1, "queued": 2, "over_limit": n - 3}


def test_shown_withheld_batch_row_does_not_fall_back_to_older_ok(env):
    d, run, live = env
    svc, _ = make(d)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    ok = rows(d)[0]                                            # a later withheld batch row for the same facts
    store.save_explanation(d.conn, {**{k: ok[k] for k in store.EXPLANATION_COLUMNS}, "origin": "batch",
                                    "why_status": "withheld", "why_text": None, "why_template": None,
                                    "why_failures": ["verb"]})
    d.conn.commit()
    s = svc.shown(run, mt, tid, fh(d, run, mt, tid))
    assert [r["why_status"] for r in rows(d)] == ["ok", "withheld"]
    assert s["row"]["origin"] == "batch" and s["why_row"] is s["row"] and s["why_row"]["why_status"] == "withheld"
    store.save_explanation(d.conn, {**{k: ok[k] for k in store.EXPLANATION_COLUMNS}, "origin": "on_demand",
                                    "why_status": "withheld", "why_text": None, "why_template": None})
    d.conn.commit()                                            # same for a withheld on-demand row
    s = svc.shown(run, mt, tid, fh(d, run, mt, tid))
    assert s["why_row"]["why_status"] == "withheld" and s["why_row"]["id"] == s["row"]["id"]


def test_rewrite_withheld_does_not_use_ok_row_of_other_facts(env):
    d, run, live = env
    svc, _ = make(d)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    d.conn.execute("INSERT INTO owner_rule (id, kind, media_type, tmdb_id, title, created_at)"
                   " VALUES (9, 'block', ?, ?, 'Y', 1796000000)", (mt, tid))
    d.conn.execute("INSERT INTO run_rule (run_id, rule_id, effect) VALUES (?, 9, 'applied_no_change')", (run,))
    d.conn.commit()
    bad, _ = make(d, mode="bad")
    bad.request(run, mt, tid, "rewrite")
    bad.work_pass()
    s = svc.shown(run, mt, tid, fh(d, run, mt, tid))
    assert s["why_row"]["why_status"] == "withheld"                    # the older ok text is of other facts


def test_shown_stale_with_changed_prompt_version(env, monkeypatch):
    d, run, live = env
    svc, model = make(d)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    h = fh(d, run, mt, tid)
    assert not svc.shown(run, mt, tid, h)["stale"]
    monkeypatch.setattr(service_mod.prompt, "PROMPT_VERSION", service_mod.prompt.PROMPT_VERSION + 1)
    s = svc.open_pick(run, mt, tid, h)
    assert s["stale"] and s["row"]["prompt_version"] == service_mod.prompt.PROMPT_VERSION - 1 and s["job"].state == "queued"
    svc.work_pass()
    s = svc.shown(run, mt, tid, h)
    assert not s["stale"] and s["row"]["prompt_version"] == service_mod.prompt.PROMPT_VERSION and len(rows(d)) == 2


def test_about_switch_persists_across_a_new_service(env):
    d, run, live = env
    svc, _ = make(d)
    svc.set_about(False)
    svc2, model2 = make(d)
    assert not svc2.about_on()
    mt, tid = picks(live, 1)[0]
    svc2.request(run, mt, tid)
    svc2.work_pass()
    assert rows(d)[0]["about_status"] == "off" and len(model2.requests) == 1
    svc2.set_about(True)
    assert make(d)[0].about_on()
    assert d.conn.execute("SELECT value FROM kv WHERE key = 'explain_about'").fetchone()[0] == "on"


def test_about_times_out_but_why_succeeds_is_stored(env):
    d, run, live = env
    svc, model = make(d, mode="slow_about")
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    [r] = rows(d)
    assert r["why_status"] == "ok" and r["why_text"] and r["about_status"] == "no_answer" and r["about_text"] is None
    assert svc.job(run, mt, tid).state == "done"
    assert tuple(d.conn.execute("SELECT outcome, calls FROM explanation_attempt").fetchone()) == ("ok", 2)


def test_work_pass_writes_only_v6_tables_and_kv_explain_about(env):
    d, run, live = env
    before = dump(d)
    for mode in ("good", "bad", "down", "slow_why", "slow_about"):
        svc, _ = make(d, mode=mode, daily_limit=100)
        svc.set_about(mode != "slow_about")
        svc.write_missing()
        svc.request(run, *picks(live, 1)[0], "rewrite")
        svc.work_pass()
    assert dump(d) == before
    assert len(rows(d)) > 0 and d.conn.execute("SELECT COUNT(*) FROM explanation_attempt").fetchone()[0] > 0



# --- T8 review --------------------------------------------------------------------------------------------

def hold_lock(d):
    """A second connection holding the write lock (as the engine's run does)."""
    other = sqlite3.connect(d.path, timeout=0.1, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    return other


def test_busy_at_claim_requeues_and_the_next_pass_writes(env, monkeypatch):
    d, run, live = env
    monkeypatch.setattr(service_mod, "BUSY_MS", 100)
    svc, model = make(d)
    a, b = picks(live, 2)
    svc.request(run, *a, "batch")
    svc.request(run, *b, "batch")
    other = hold_lock(d)
    assert svc.work_pass() == 0                                # the pass ends; nothing discarded
    assert [svc.job(run, *k).state for k in (a, b)] == ["queued", "queued"]
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_attempt").fetchone()[0] == 0 and model.requests == []
    other.execute("ROLLBACK")
    other.close()
    assert svc.work_pass() == 2 and len(rows(d)) == 2


def test_real_busy_save_records_not_saved(env, monkeypatch):
    d, run, live = env
    monkeypatch.setattr(service_mod, "BUSY_MS", 100)            # the finish meets the same lock: fail fast
    svc, model = make(d)
    svc.save_busy_ms = 100
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    held = {}
    real_about = service_mod.generate.write_about

    def lock_after_about(*a, **k):
        r = real_about(*a, **k)
        held["c"] = hold_lock(d)                               # the lock arrives between the calls and the save
        return r
    monkeypatch.setattr(service_mod.generate, "write_about", lock_after_about)
    svc.work_pass()
    held["c"].execute("ROLLBACK")
    held["c"].close()
    assert rows(d) == []                                       # nothing half-written
    att = d.conn.execute("SELECT outcome, detail FROM explanation_attempt").fetchone()
    assert tuple(att) == ("started", None)                     # the lock outlasted the finish too: the sweep's
    # (the not_saved record itself is covered by test_write_busy_not_saved_logged_no_half_row)
    assert svc.job(run, mt, tid).detail == "not_saved"
    svc.open_pick(run, mt, tid, fh(d, run, mt, tid))           # our side: reopening retries at once
    assert svc.job(run, mt, tid).state == "queued"


def test_no_answer_hold_ends_after_10_minutes(env):
    d, run, live = env
    now = [chicago(2026, 12, 2, 12)]
    svc, model = make(d, mode="down", clock=lambda: now[0])
    mt, tid = picks(live, 1)[0]
    svc.open_pick(run, mt, tid, fh(d, run, mt, tid))
    svc.work_pass()
    now[0] += 300
    svc.open_pick(run, mt, tid, fh(d, run, mt, tid))
    assert svc.job(run, mt, tid).state == "no_answer"
    now[0] += 301                                              # past 10 minutes: opening retries (E5.1)
    svc.open_pick(run, mt, tid, fh(d, run, mt, tid))
    assert svc.job(run, mt, tid).state == "queued"


def test_exception_after_claim_finishes_the_attempt(env, monkeypatch):
    d, run, live = env
    svc, _ = make(d)
    monkeypatch.setattr(service_mod.check, "known_names", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    assert tuple(d.conn.execute("SELECT outcome, detail FROM explanation_attempt").fetchone()) == ("no_answer", "error")
    assert (svc.job(run, mt, tid).state, svc.job(run, mt, tid).detail) == ("no_answer", "error")
    svc.open_pick(run, mt, tid, fh(d, run, mt, tid))           # our side: never held
    assert svc.job(run, mt, tid).state == "queued"


def test_three_errors_in_a_row_stall_the_loop(env, monkeypatch):
    """The pass raises, so the supervisor backs off; repeated passes never empty the queue (T8 re-check)."""
    import asyncio

    from recommender.console.supervisor import Supervisor
    d, run, live = env
    svc, _ = make(d)
    monkeypatch.setattr(service_mod, "build_facts", lambda *a: (_ for _ in ()).throw(RuntimeError("broken")))
    keys = picks(live, 5)
    for k in keys:
        svc.request(run, *k, "batch")
    sup = Supervisor()
    sup.every("explain_work", 2, svc.work_pass)
    assert asyncio.run(sup.run_pass("explain_work")) is False   # a failed pass: backoff and last_error
    assert svc.queued() == 2 and sup.states()["explain_work"].last_error
    with pytest.raises(RuntimeError):
        svc.work_pass()                                      # the next pass (after the backoff) tries one unit
    assert svc.queued() == 1


def test_rewrite_without_answer_keeps_showing_the_previous_row(env):
    d, run, live = env
    svc, _ = make(d)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    down, _ = make(d, mode="down")
    down.request(run, mt, tid, "rewrite")
    down.work_pass()
    s = svc.shown(run, mt, tid, fh(d, run, mt, tid))
    assert len(rows(d)) == 1 and s["why_row"]["why_status"] == "ok" and s["why_row"] is s["row"]


def test_ahead_counts_a_writing_unit(env, monkeypatch):
    d, run, live = env
    svc, _ = make(d)
    a, b = picks(live, 2)
    svc.request(run, *a)
    svc.request(run, *b)
    seen = []
    real = service_mod.generate.write_why

    def peek(*x, **k):
        if not seen:
            seen.append(svc.ahead(run, *b))
        return real(*x, **k)
    monkeypatch.setattr(service_mod.generate, "write_why", peek)
    svc.work_pass()
    assert seen == [1]


def test_write_missing_skips_picks_with_any_row(env):
    """Decision: "missing" = no explanation row at all; an older or withheld one is replaced on opening (E5.5)."""
    d, run, live = env
    svc, _ = make(d)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    d.conn.execute("UPDATE explanation SET facts_hash = 'old', why_status = 'withheld'")
    d.conn.commit()
    r = svc.write_missing()
    assert r["missing"] == len(picks(live)) - 1 and svc.job(run, mt, tid).state == "done"


def test_about_withheld_codes_recorded_on_the_attempt(env):
    d, run, live = env
    svc, _ = make(d, mode="about_bad")
    svc.request(run, *picks(live, 1)[0])
    svc.work_pass()
    detail = d.conn.execute("SELECT detail FROM explanation_attempt").fetchone()[0]
    assert detail and detail.startswith("about:") and "about_engine" in detail


def test_answer_label_stored(env):
    d, run, live = env
    svc, _ = make(d)
    svc.request(run, *picks(live, 1)[0])
    svc.work_pass()
    r = rows(d)[0]
    assert r["why_label"] == "the desktop model (Qwen 3.6)" and r["about_label"] == "the desktop model (Qwen 3.6)"


def test_job_returns_a_copy(env):
    d, run, live = env
    svc, _ = make(d)
    key = (run, *picks(live, 1)[0])
    svc.request(*key)
    j = svc.job(*key)
    j.state = "done"
    assert svc.job(*key).state == "queued"



def test_rewrite_on_a_queued_on_demand_job_becomes_a_rewrite(env):
    d, run, live = env
    svc, _ = make(d)
    key = (run, *picks(live, 1)[0])
    svc.request(*key)
    svc.work_pass()                                            # a current row now exists
    svc.request(*key, "on_demand")
    svc.request(*key, "rewrite")
    assert svc.job(*key).origin == "rewrite"
    svc.work_pass()
    assert [r["origin"] for r in rows(d)] == ["on_demand", "rewrite"]   # not dropped as "exists"


def test_about_skipped_when_too_little_time_is_left(env, monkeypatch):
    d, run, live = env
    t = [0.0]
    svc, model = make(d)
    svc.monotonic = lambda: t[0]
    real_why = service_mod.generate.write_why

    def slow_why(*a, **k):
        r = real_why(*a, **k)
        t[0] += 55                                             # 5 s left of the 60 s budget
        return r
    monkeypatch.setattr(service_mod.generate, "write_why", slow_why)
    svc.request(run, *picks(live, 1)[0])
    svc.work_pass()
    r = rows(d)[0]
    assert r["why_status"] == "ok" and r["about_status"] == "no_answer" and len(model.requests) == 1
    assert d.conn.execute("SELECT detail, calls FROM explanation_attempt").fetchone()[0] == "about:no_time"



def test_rewrite_on_a_batch_job_queues_behind_earlier_clicks(env):
    d, run, live = env
    svc, _ = make(d)
    a, b = picks(live, 2)
    svc.request(run, *a, "batch")
    svc.request(run, *b, "on_demand")
    svc.request(run, *a, "rewrite")
    assert svc.ahead(run, *b) == 0 and svc.ahead(run, *a) == 1 and svc.job(run, *a).origin == "rewrite"


def test_drifted_row_is_not_current_for_the_service(env):
    """A stored ok text that today's render.py no longer reproduces is replaced: shown, _current and the batch
    agree (T10 re-check)."""
    d, run, live = env
    svc, _ = make(d)
    key = (run, *picks(live, 1)[0])
    svc.request(*key)
    svc.work_pass()
    d.conn.execute("UPDATE explanation SET why_text = 'what the checks saw then'")
    d.conn.commit()
    h = fh(d, *key)
    assert svc.shown(*key, h)["stale"] and not svc._current(key, h)
    assert svc._batch_state(key, own=True) == "todo"
    svc.open_pick(*key, h)
    assert svc.job(*key).state == "queued"
