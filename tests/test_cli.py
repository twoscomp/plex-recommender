"""T15: `serve` catches up a slot missed less than 12 h ago, once, through the 4-day guard (D4 (a))."""

import datetime as dt
from types import SimpleNamespace

import pytest

from recommender import cli
from recommender.config import Config
from recommender.db import DB

TZ = dt.timezone(dt.timedelta(hours=-6))
SLOT = dt.datetime(2026, 11, 30, 10, 0, tzinfo=TZ)            # a Monday, the default slot (weekday 0, 10:00)


pytestmark = pytest.mark.usefixtures("chicago_tz")       # slots are wall-clock times under the container's TZ


class Stop(BaseException):                                    # escapes serve's `except Exception`
    pass


def simulate(tmp_path, monkeypatch, start, *, days=3.0, dry_run=False, runs=(), schedule=None, fail=False,
             summary=None):
    """Run `serve` on a fake clock from `start` for `days`; returns (run times, kuma messages, db)."""
    c = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                               "dry_run": dry_run, **({"schedule": schedule} if schedule else {})})
    d = DB(tmp_path / "engine.db")
    for kind, status, at in runs:
        d.conn.execute("INSERT INTO run (started_at, kind, status) VALUES (?, ?, ?)", (at.timestamp(), kind, status))
    d.conn.commit()
    clock = {"now": start}
    end = start + dt.timedelta(days=days)
    ran, kuma = [], []

    def sleep(seconds):
        clock["now"] += dt.timedelta(seconds=seconds)
        if clock["now"] >= end:
            raise Stop

    def run_once(cfg, db, clients, secrets, dry, *, trigger):
        ran.append((clock["now"], trigger, dry))
        if fail:
            raise RuntimeError("boom")
        db.conn.execute("INSERT INTO run (started_at, kind, status) VALUES (?, ?, 'ok')",
                        (clock["now"].timestamp(), "dry-run" if dry else "run"))
        db.conn.commit()
        return dict(summary) if summary else {"lanes": {}, "added": []}

    monkeypatch.setattr(cli, "_setup", lambda args: (c, d, SimpleNamespace()))
    monkeypatch.setattr(cli.Secrets, "from_env", classmethod(lambda cls: SimpleNamespace(kuma_push_url="")))
    monkeypatch.setattr(cli, "_now", lambda: clock["now"])
    monkeypatch.setattr(cli, "_sleep", sleep)
    monkeypatch.setattr(cli, "run_once", run_once)
    monkeypatch.setattr(cli, "_kuma", lambda url, status, msg: kuma.append((clock["now"], status, msg)))
    with pytest.raises(Stop):
        cli.cmd_serve(SimpleNamespace())
    return ran, kuma, d


def test_catch_up_after_missed_slot(tmp_path, monkeypatch):
    start = SLOT + dt.timedelta(hours=2)                       # restarted 2 h after the slot, no run since
    ran, kuma, _ = simulate(tmp_path, monkeypatch, start)
    assert ran == [(start, "schedule", False)]                 # once, at once, as a scheduled run
    assert kuma[0][1] == "up"


def test_catch_up_just_inside_12h(tmp_path, monkeypatch):
    start = SLOT + dt.timedelta(hours=11, minutes=59)
    ran, _, _ = simulate(tmp_path, monkeypatch, start)
    assert [r[0] for r in ran] == [start]


@pytest.mark.parametrize("after", [dt.timedelta(hours=12), dt.timedelta(hours=13), dt.timedelta(days=3)])
def test_no_catch_up_after_12h(tmp_path, monkeypatch, after):
    ran, _, _ = simulate(tmp_path, monkeypatch, SLOT + after, days=1.0)
    assert ran == []                                           # waits for next week's slot as before


def test_next_slot_still_runs_on_time_after_a_catch_up(tmp_path, monkeypatch):
    start = SLOT + dt.timedelta(hours=1)
    ran, _, _ = simulate(tmp_path, monkeypatch, start, days=7.5)
    # the catch-up, then next Monday's slot, which the 4-day guard allows (the catch-up was 7 days earlier)
    assert [r[0] for r in ran] == [start, SLOT + dt.timedelta(days=7)]


def test_no_double_run_with_4_day_guard(tmp_path, monkeypatch):
    manual = SLOT - dt.timedelta(days=2)                       # an owner's manual run on Saturday
    ran, kuma, _ = simulate(tmp_path, monkeypatch, SLOT + dt.timedelta(hours=2), days=3.0,
                            runs=[("run", "ok", manual)])
    assert ran == []                                           # the catch-up is skipped by the guard
    assert [k[2] for k in kuma] == ["catch-up, skipped: ran recently"]   # once: no retry every minute


def test_no_catch_up_when_the_slot_ran_even_if_it_failed(tmp_path, monkeypatch):
    ran, _, _ = simulate(tmp_path, monkeypatch, SLOT + dt.timedelta(hours=1), days=1.0,
                         runs=[("run", "failed", SLOT + dt.timedelta(minutes=1))])
    assert ran == []                                           # a failed run is retried next week, as before


def test_dry_run_config_catches_up_dry_runs(tmp_path, monkeypatch):
    start = SLOT + dt.timedelta(hours=3)
    ran, _, _ = simulate(tmp_path, monkeypatch, start, days=1.0, dry_run=True,
                         runs=[("run", "ok", SLOT - dt.timedelta(days=1))])   # live runs don't count as this slot
    assert ran == [(start, "schedule", True)]


def test_dry_run_config_no_catch_up_when_its_dry_run_happened(tmp_path, monkeypatch):
    ran, _, _ = simulate(tmp_path, monkeypatch, SLOT + dt.timedelta(hours=3), days=1.0, dry_run=True,
                         runs=[("dry-run", "ok", SLOT + dt.timedelta(minutes=2))])
    assert ran == []


def test_before_the_slot_unchanged(tmp_path, monkeypatch):
    ran, _, _ = simulate(tmp_path, monkeypatch, SLOT - dt.timedelta(hours=20), days=1.0)
    assert [r[0] for r in ran] == [SLOT]                       # Sunday start: waits, runs at the slot


def test_missed_slot_helper_boundaries(tmp_path):
    c = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    d = DB(tmp_path / "e.db")
    assert cli._missed_slot(c, d, SLOT + dt.timedelta(seconds=1)) == SLOT
    # exactly at the slot, _next_run already points at next week, so without the catch-up a start at
    # that minute would skip the week; the catch-up runs it
    assert cli._missed_slot(c, d, SLOT) == SLOT
    assert cli._missed_slot(c, d, SLOT - dt.timedelta(minutes=1)) is None


def test_non_default_schedule(tmp_path, monkeypatch):
    sched = {"weekday": 4, "time": "18:30"}                    # Friday 2026-12-04, 18:30
    slot = dt.datetime(2026, 12, 4, 18, 30, tzinfo=TZ)
    start = slot + dt.timedelta(hours=5)
    ran, _, _ = simulate(tmp_path, monkeypatch, start, days=1.0, schedule=sched)
    assert [r[0] for r in ran] == [start]
    ran, _, _ = simulate(tmp_path, monkeypatch, slot + dt.timedelta(hours=13), days=1.0, schedule=sched)
    assert ran == []


def test_failed_catch_up_logged_then_waits_for_next_week(tmp_path, monkeypatch):
    start = SLOT + dt.timedelta(hours=2)
    ran, kuma, _ = simulate(tmp_path, monkeypatch, start, days=3.0, fail=True)
    assert [r[0] for r in ran] == [start]                      # tried once, no tight retry loop
    assert [(k[1], k[2]) for k in kuma] == [("down", "failed: boom")]


def test_topoff_or_manual_run_after_slot_suppresses_catch_up(tmp_path, monkeypatch):
    # topoff and manual runs are kind 'run' too: any run since the slot means the slot is not missed
    ran, _, _ = simulate(tmp_path, monkeypatch, SLOT + dt.timedelta(hours=3), days=1.0,
                         runs=[("run", "ok", SLOT + dt.timedelta(hours=1))])
    assert ran == []


def test_run_just_before_the_slot_does_not_suppress(tmp_path, monkeypatch):
    # a live run 5 h before the slot is not "since the slot"; the 4-day guard then skips it, once
    ran, kuma, _ = simulate(tmp_path, monkeypatch, SLOT + dt.timedelta(hours=2), days=1.0,
                            runs=[("run", "ok", SLOT - dt.timedelta(hours=5))])
    assert ran == []
    assert [k[2] for k in kuma] == ["catch-up, skipped: ran recently"]


def test_collect_kind_does_not_suppress(tmp_path, monkeypatch):
    start = SLOT + dt.timedelta(hours=2)
    ran, _, _ = simulate(tmp_path, monkeypatch, start, days=1.0,
                         runs=[("collect", "ok", SLOT + dt.timedelta(hours=1))])
    assert [r[0] for r in ran] == [start]


CDT, CST = dt.timezone(dt.timedelta(hours=-5)), dt.timezone(dt.timedelta(hours=-6))


def test_slot_stays_10am_local_across_dst_fall_back(tmp_path, monkeypatch):
    # DST ends Sun 7 Nov 2027: the slots are Mon 1 Nov 10:00 CDT and Mon 8 Nov 10:00 CST (not 09:00)
    ran, _, _ = simulate(tmp_path, monkeypatch, dt.datetime(2027, 10, 31, 12, 0, tzinfo=CDT), days=9.0)
    assert [r[0].timestamp() for r in ran] == [dt.datetime(2027, 11, 1, 10, 0, tzinfo=CDT).timestamp(),
                                               dt.datetime(2027, 11, 8, 10, 0, tzinfo=CST).timestamp()]


def test_slot_stays_10am_local_across_dst_spring_forward(tmp_path, monkeypatch):
    # DST starts Sun 14 Mar 2027: Mon 8 Mar 10:00 CST, then Mon 15 Mar 10:00 CDT (not 11:00)
    ran, _, _ = simulate(tmp_path, monkeypatch, dt.datetime(2027, 3, 7, 12, 0, tzinfo=CST), days=9.0)
    assert [r[0].timestamp() for r in ran] == [dt.datetime(2027, 3, 8, 10, 0, tzinfo=CST).timestamp(),
                                               dt.datetime(2027, 3, 15, 10, 0, tzinfo=CDT).timestamp()]


def test_failed_slot_run_in_dst_week_blocks_catch_up(tmp_path, monkeypatch):
    slot = dt.datetime(2027, 11, 8, 10, 0, tzinfo=CST)         # first Monday after the fall-back
    ran, _, _ = simulate(tmp_path, monkeypatch, slot + dt.timedelta(hours=5), days=1.0,
                         runs=[("run", "failed", slot + dt.timedelta(minutes=1))])
    assert ran == []                                           # a failed slot run is retried next week
    assert cli._prev_slot(Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "",
                                                          "sonarr": ""}}), slot + dt.timedelta(hours=5)) == slot


def test_catch_up_never_runs_a_slot_the_guard_skipped(tmp_path, monkeypatch):
    """Manual run Thu 20:00 -> the Mon 10:00 slot is 3 d 14 h later: skipped. A restart Mon 20:30 is
    more than 4 days after the manual run, but the catch-up asks about the slot, so it skips too."""
    manual = SLOT - dt.timedelta(days=3, hours=14)
    restart = SLOT + dt.timedelta(hours=10, minutes=30)
    ran, kuma, _ = simulate(tmp_path, monkeypatch, restart, days=3.0, runs=[("run", "ok", manual)])
    assert ran == [] and [k[2] for k in kuma] == ["catch-up, skipped: ran recently"]


def test_catch_up_runs_when_the_slot_itself_was_clear_of_the_guard(tmp_path, monkeypatch):
    manual = SLOT - dt.timedelta(days=4, hours=1)              # the slot would have run
    start = SLOT + dt.timedelta(hours=2)
    ran, kuma, _ = simulate(tmp_path, monkeypatch, start, days=1.0, runs=[("run", "ok", manual)])
    assert [r[0] for r in ran] == [start] and kuma[0][2].startswith("catch-up, ")


def test_live_config_dry_run_or_collect_since_slot_does_not_block(tmp_path, monkeypatch):
    start = SLOT + dt.timedelta(hours=2)
    ran, _, _ = simulate(tmp_path, monkeypatch, start, days=1.0,
                         runs=[("dry-run", "ok", SLOT + dt.timedelta(minutes=5)),
                               ("collect", "ok", SLOT + dt.timedelta(minutes=30))])
    assert [r[0] for r in ran] == [start]


def test_running_row_since_slot_blocks_catch_up(tmp_path, monkeypatch):
    # the slot run crashed or was OOM-killed mid-cycle: its row stays 'running'; never run it twice
    ran, _, _ = simulate(tmp_path, monkeypatch, SLOT + dt.timedelta(hours=1), days=1.0,
                         runs=[("run", "running", SLOT + dt.timedelta(seconds=5))])
    assert ran == []


def test_serve_started_exactly_at_the_slot_runs_it(tmp_path, monkeypatch):
    ran, kuma, _ = simulate(tmp_path, monkeypatch, SLOT, days=1.0)
    assert [r[0] for r in ran] == [SLOT]                       # used to skip the whole week
