"""T25: the scoreboard (M1.7, M7.3) and the taste profile (M1.8)."""

import datetime as dt
import json
import time

from fastapi.testclient import TestClient
from test_replay import recorded_run
from test_web import BASE, _cfg, _secrets

from recommender.console.main import build
from recommender.console.metrics import DESIGN_BASELINE, TOO_FEW, scoreboard_context, taste_context
from recommender.db import DB
from recommender.feedback.schedule import TZ
from recommender.lineage import BASELINE_KEY, record_baseline

NOW = dt.datetime(2026, 12, 1, 12, 0, tzinfo=TZ).timestamp()
DAY = 86400


def rec(d, run, lane, tmdb, status, imported=None, sources='["seed_recs"]'):
    return d.conn.execute(
        "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features, added_at,"
        " imported_at, status) VALUES (?, ?, ?, ?, ?, 0.5, ?, '{}', ?, ?, ?)",
        (run, lane, "tv" if "tv" in lane else "movie", tmdb, f"T{tmdb}", sources, NOW - 90 * DAY, imported, status)).lastrowid


def ctx(d, **kw):
    return scoreboard_context(d, now=NOW, window_days=60, disk_alert_tb=2.5, **kw)


def row(c, kind, name=None):
    return next(r for r in c["rows"] if r["kind"] == kind and (name is None or r["name"] == name))


def test_watch_rate_60d_counts_and_too_few(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    for i in range(3):
        rec(d, run, "movie", 100 + i, "converted", NOW - 80 * DAY)
    for i in range(2):
        rec(d, run, "tv", 200 + i, "not_converted", NOW - 80 * DAY, sources='["trending"]')
    d.conn.commit()
    c = ctx(d)
    overall = row(c, "overall")
    assert (overall["converted"], overall["not_converted"], overall["resolved"], overall["rate"]) == (3, 2, 5, 60.0)
    assert overall["too_few"] and TOO_FEW == 10
    assert row(c, "library", "Movies")["rate"] == 100.0 and row(c, "library", "TV")["rate"] == 0.0
    assert row(c, "source", "trending this week")["not_converted"] == 2
    for i in range(6):                                              # 11 resolved: readable
        rec(d, run, "movie", 300 + i, "converted", NOW - 80 * DAY)
    d.conn.commit()
    assert not row(ctx(d), "overall")["too_few"]


def test_pending_until_date(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    imp = dt.datetime(2026, 11, 20, 9, 0, tzinfo=TZ).timestamp()
    rec(d, run, "movie", 1, "imported", imp)
    rec(d, run, "movie", 2, "imported", imp + 5 * DAY)
    rec(d, run, "movie", 3, "added")                                # not imported yet
    d.conn.commit()
    r = row(ctx(d), "overall")
    assert r["pending"] == 3 and r["resolved"] == 0 and r["rate"] is None
    assert r["next_resolves"] == "Tue 19 Jan 2027" and r["pending_until"] == "Sun 24 Jan 2027"


def test_seen_it_separate(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    a = rec(d, run, "movie", 1, "not_converted", NOW - 80 * DAY)
    rec(d, run, "movie", 2, "not_converted", NOW - 80 * DAY)
    rec(d, run, "movie", 3, "converted", NOW - 80 * DAY)
    d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, answer, created_at, updated_at)"
                   " VALUES ('digest', 1, ?, '9', 'seen', 0, 0)", (a,))
    d.conn.commit()
    r = row(ctx(d), "overall")
    assert (r["seen"], r["not_converted"], r["resolved"], r["rate"]) == (1, 1, 2, 50.0)   # seen isn't a miss


def test_new_release_slot_vs_baseline(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    c0 = d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = 'picked' LIMIT 1", (run,)).fetchone()
    d.conn.execute("UPDATE candidate SET slot = 'new_release' WHERE run_id = ? AND lane = ? AND tmdb_id = ?",
                   (run, c0["lane"], c0["tmdb_id"]))
    d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                   " added_at, imported_at, status) VALUES (?, ?, ?, ?, 'NR', 0.5, '[]', '{}', 0, 1, 'converted')",
                   (run, c0["lane"], c0["media_type"], c0["tmdb_id"]))
    d.conn.commit()
    c = ctx(d)
    assert row(c, "new_release")["converted"] == 1
    assert c["baseline"]["rate_in_window_pct"] == DESIGN_BASELINE["rate_in_window_pct"]   # none recorded yet
    d.conn.execute("INSERT INTO kv VALUES (?, ?)", (BASELINE_KEY, json.dumps({"at": NOW, "rate_in_window_pct": 38.2,
                                                                               "resolved": 120})))
    d.conn.commit()
    assert ctx(d)["baseline"]["rate_in_window_pct"] == 38.2


def test_disk_vs_threshold(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("collect")
    tb = 10 ** 12
    d.save_snapshot(run, {"collected_at": "2026-11-30T16:00:00+00:00", "plays": [],
                          "radarr": [{"tags": ["recommended"], "size": int(1.2 * tb)},
                                     {"tags": ["recommended-past"], "size": int(0.5 * tb)},
                                     {"tags": ["pmm"], "size": 5 * tb}],
                          "sonarr": [{"tags": ["recommended"], "size": int(0.4 * tb)}]})
    c = ctx(d)["disk"]
    assert c["by_tag"] == {"recommended": 1.6, "recommended-past": 0.5} and c["total_tb"] == 2.1
    assert c["pct"] == 84.0 and not c["over"]
    over = scoreboard_context(d, now=NOW, window_days=60, disk_alert_tb=2.0)["disk"]
    assert over["over"]
    assert scoreboard_context(DB(tmp_path / "empty.db"), now=NOW, window_days=60, disk_alert_tb=2.5)["disk"]["known"] is False


def test_excluded_seeds_shown_with_reason(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    s = d.conn.execute("SELECT * FROM seed WHERE run_id = ? LIMIT 1", (run,)).fetchone()
    d.conn.execute("UPDATE seed SET excluded_by = 'kids title (maintainerr_keep_kids)' WHERE run_id = ? AND lane = ?"
                   " AND tmdb_id = ?", (run, s["lane"], s["tmdb_id"]))
    d.conn.commit()
    t = taste_context(d)
    lane = next(l for l in t["lanes"] if l["lane"] == s["lane"])
    assert lane["excluded"] == [{"title": s["title"], "why": "kids title (maintainerr_keep_kids)"}]
    assert lane["seeds"] and lane["genres"] and t["run"]["id"] == run
    assert "aren't left out of seeds yet" in t["kids_rule"]          # honest until T29 applies it
    assert taste_context(DB(tmp_path / "empty.db"))["lanes"] == []


def test_pages_render(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    rec(d, run, "movie", 999999, "converted", NOW - 80 * DAY)
    d.conn.commit()
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    c = TestClient(app, base_url=BASE)
    page = c.get("/scoreboard").text
    assert "Watch rate" in page and "too few to read" in page and "40.6%" in page
    taste = c.get("/taste").text
    assert "Top seeds" in taste and "Genres" in taste and "maintainerr_keep_kids" in taste


class FakeRadarr:
    def __init__(self, fail=False):
        self.fail = fail

    def movie_history(self, movie_id):
        if self.fail:
            raise ConnectionError("radarr down")
        return [{"eventType": "downloadFolderImported", "date": "2026-08-01T00:00:00Z"}]


def test_engine_records_the_baseline_weekly_and_best_effort(tmp_path):
    d = DB(tmp_path / "e.db")
    snap = {"radarr": [{"id": i, "tmdb_id": 10 + i, "tags": ["pmm"], "has_file": True, "file_added": None} for i in range(4)],
            "plays": [{"media_type": "movie", "tmdb_id": 10, "percent_complete": 90,
                       "date": dt.datetime(2026, 8, 10, tzinfo=dt.timezone.utc).timestamp(), "user": "u"}]}
    assert record_baseline(d, snap, FakeRadarr(), window_days=60, now=NOW) is None
    v = json.loads(d.conn.execute("SELECT value FROM kv WHERE key = ?", (BASELINE_KEY,)).fetchone()[0])
    assert (v["resolved"], v["converted"], v["rate_in_window_pct"]) == (4, 1, 25.0)
    calls = []
    assert record_baseline(d, snap, type("R", (), {"movie_history": lambda s, m: calls.append(m) or []})(),
                           window_days=60, now=NOW + DAY) is None
    assert calls == []                                              # measured less than a week ago: skipped
    d2 = DB(tmp_path / "f.db")
    msg = record_baseline(d2, snap, FakeRadarr(fail=True), window_days=60, now=NOW)
    assert msg and msg.startswith("baseline not recorded")          # reported, never raised
    assert d2.conn.execute("SELECT 1 FROM kv WHERE key = ?", (BASELINE_KEY,)).fetchone() is None


def test_dry_runs_never_record_the_baseline(tmp_path, monkeypatch):
    from recommender import cli
    from test_lineage import _fake_run_once_env
    c, d, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    called = []
    monkeypatch.setattr(cli, "record_baseline", lambda *a, **k: called.append(1))
    cli.run_once(c, d, clients, secrets, dry_run=True, no_llm=True)
    assert called == []
    cli.run_once(c, d, clients, secrets, dry_run=False, no_llm=True)
    assert called == [1]


# ---- first-pass additions (test engineer) ----

def _seen(d, rec_id):
    d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, answer, created_at, updated_at)"
                   " VALUES ('digest', 1, ?, '9', 'seen', 0, 0)", (rec_id,))


def test_multi_source_pick_counts_under_each_source(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    rec(d, run, "movie", 1, "converted", NOW - 80 * DAY, sources='["seed_recs", "trending"]')
    d.conn.commit()
    c = ctx(d)
    assert row(c, "source", "trending this week")["converted"] == 1
    assert sum(1 for r in c["rows"] if r["kind"] == "source" and r["converted"] == 1) == 2
    assert row(c, "overall")["converted"] == 1                      # but once overall


def test_failed_download_not_in_rate(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    rec(d, run, "movie", 1, "converted", NOW - 80 * DAY)
    rec(d, run, "movie", 2, "failed_download")
    d.conn.commit()
    r = row(ctx(d), "overall")
    assert (r["failed"], r["resolved"], r["rate"]) == (1, 1, 100.0)


def test_converted_and_seen_stays_converted(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    a = rec(d, run, "movie", 1, "converted", NOW - 80 * DAY)
    _seen(d, a)
    d.conn.commit()
    r = row(ctx(d), "overall")
    assert (r["converted"], r["seen"], r["resolved"]) == (1, 0, 1)


def test_seen_from_non_digest_source_is_still_a_miss(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    a = rec(d, run, "movie", 1, "not_converted", NOW - 80 * DAY)
    d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, answer, created_at, updated_at)"
                   " VALUES ('web', 1, ?, '9', 'seen', 0, 0)", (a,))
    d.conn.commit()
    r = row(ctx(d), "overall")
    assert (r["seen"], r["not_converted"]) == (0, 1)


def test_too_few_boundary_exactly_10(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    for i in range(9):
        rec(d, run, "movie", i, "converted", NOW - 80 * DAY)
    d.conn.commit()
    assert row(ctx(d), "overall")["too_few"]
    rec(d, run, "movie", 99, "not_converted", NOW - 80 * DAY)
    d.conn.commit()
    r = row(ctx(d), "overall")
    assert r["resolved"] == 10 and not r["too_few"] and r["rate"] == 90.0


def test_pending_date_across_dst(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    # imported 23:30 Chicago on 2026-01-10 (CST); +60 days of seconds lands after the March DST change,
    # still on 11 Mar local (23:30 CST + 60*86400s = 00:30 CDT 12 Mar would be wrong if naive; accept the real clock value)
    imp = dt.datetime(2026, 1, 10, 23, 30, tzinfo=TZ).timestamp()
    rec(d, run, "movie", 1, "imported", imp)
    d.conn.commit()
    later = scoreboard_context(d, now=imp, window_days=60, disk_alert_tb=2.5)   # asked before it resolves
    got = row(later, "overall")["pending_until"]
    want = dt.datetime.fromtimestamp(imp + 60 * DAY, TZ).strftime("%a %d %b %Y")
    assert got == want
    assert row(ctx(d), "overall")["pending_until"] == "the next run"   # window over, lifecycle not yet run


def test_pending_dates_from_two_imports_next_and_last(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    rec(d, run, "movie", 1, "imported", NOW - 10 * DAY)
    rec(d, run, "movie", 2, "imported", NOW - 1 * DAY)
    d.conn.commit()
    r = row(ctx(d), "overall")
    assert r["next_resolves"] != r["pending_until"]


def test_disk_item_with_both_tags_counted_once_in_the_total(tmp_path):
    """An item carrying both tags shows under both tag lines but counts once in the total."""
    d = DB(tmp_path / "e.db")
    run = d.start_run("collect")
    tb = 10 ** 12
    d.save_snapshot(run, {"collected_at": "2026-11-30T16:00:00+00:00", "plays": [],
                          "radarr": [{"tags": ["recommended", "recommended-past"], "size": tb}], "sonarr": []})
    c = ctx(d)["disk"]
    assert c["by_tag"] == {"recommended": 1.0, "recommended-past": 1.0}
    assert c["total_tb"] == 1.0


def test_disk_missing_or_null_size_and_tags(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("collect")
    d.save_snapshot(run, {"collected_at": "2026-11-30T16:00:00+00:00", "plays": [],
                          "radarr": [{"tags": ["recommended"]}, {"tags": ["recommended"], "size": None}, {"size": 5}],
                          "sonarr": [{"tags": None, "size": 7}]})
    c = ctx(d)["disk"]
    assert c["known"] and c["total_tb"] == 0.0 and not c["over"]


def test_disk_threshold_boundary_is_over(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("collect")
    d.save_snapshot(run, {"collected_at": "2026-11-30T16:00:00+00:00", "plays": [],
                          "radarr": [{"tags": ["recommended"], "size": int(2.5e12)}], "sonarr": []})
    assert ctx(d)["disk"]["over"] and ctx(d)["disk"]["pct"] == 100.0


def test_disk_alert_threshold_must_be_positive():
    import pytest
    from pydantic import ValidationError

    from recommender.config import Config
    with pytest.raises(ValidationError):
        Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                               "console": {"disk_alert_tb": 0}})


def test_malformed_baseline_kv_falls_back_to_design(tmp_path):
    d = DB(tmp_path / "e.db")
    d.conn.execute("INSERT INTO kv VALUES (?, ?)", (BASELINE_KEY, "{not json"))
    d.conn.commit()
    assert ctx(d)["baseline"]["rate_in_window_pct"] == DESIGN_BASELINE["rate_in_window_pct"]


def test_taste_malformed_profile_body_skipped(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    lanes = [r["lane"] for r in d.conn.execute("SELECT lane FROM profile WHERE run_id = ?", (run,))]
    d.conn.execute("UPDATE profile SET body = '{broken' WHERE run_id = ? AND lane = ?", (run, lanes[0]))
    d.conn.commit()
    t = taste_context(d)
    broken = next(l for l in t["lanes"] if l["lane"] == lanes[0])
    assert broken["gaps"] == ["this lane's profile couldn't be read"] and broken["genres"] == []
    assert broken["seeds"]                                          # seeds come from the seed table regardless


def test_taste_ignores_dry_run_profiles(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    d.conn.execute("UPDATE run SET kind = 'dry-run' WHERE id = ?", (run,))
    d.conn.commit()
    assert taste_context(d)["lanes"] == []


def test_scoreboard_html_for_group_with_no_rate_and_pending(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    rec(d, run, "movie", 1, "imported", NOW - 5 * DAY)
    rec(d, run, "movie", 2, "added")
    d.conn.commit()
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    page = TestClient(app, base_url=BASE).get("/scoreboard").text
    assert "no resolved picks yet" in page
    assert "next " in page and "last until" in page
    assert "None%" not in page


def test_scoreboard_html_empty_db(tmp_path):
    d = DB(tmp_path / "e.db")
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    c = TestClient(app, base_url=BASE)
    assert c.get("/scoreboard").status_code == 200 and "No picks yet" in c.get("/scoreboard").text
    assert c.get("/taste").status_code == 200


def test_baseline_exactly_six_days_old_is_remeasured(tmp_path):
    d = DB(tmp_path / "e.db")
    snap = {"radarr": [{"id": 1, "tmdb_id": 11, "tags": ["pmm"], "has_file": True, "file_added": None}], "plays": []}
    d.conn.execute("INSERT INTO kv VALUES (?, ?)", (BASELINE_KEY, json.dumps({"at": NOW - 6 * DAY})))
    d.conn.commit()
    calls = []
    fake = type("R", (), {"movie_history": lambda s, m: calls.append(m) or []})()
    assert record_baseline(d, snap, fake, window_days=60, now=NOW) is None
    assert calls == [1]
    d.conn.execute("UPDATE kv SET value = ? WHERE key = ?", (json.dumps({"at": NOW - 6 * DAY + 1}), BASELINE_KEY))
    d.conn.commit()
    calls.clear()
    record_baseline(d, snap, fake, window_days=60, now=NOW)
    assert calls == []


def test_baseline_no_pmm_movies_is_a_noop(tmp_path):
    d = DB(tmp_path / "e.db")
    snap = {"radarr": [{"id": 1, "tmdb_id": 11, "tags": ["recommended"], "has_file": True}], "plays": []}
    assert record_baseline(d, snap, FakeRadarr(), window_days=60, now=NOW) is None
    assert d.conn.execute("SELECT 1 FROM kv WHERE key = ?", (BASELINE_KEY,)).fetchone() is None


def test_baseline_failure_message_has_no_exception_text(tmp_path):
    d = DB(tmp_path / "e.db")
    snap = {"radarr": [{"id": 1, "tmdb_id": 11, "tags": ["pmm"], "has_file": True}], "plays": []}
    class Boom:
        def movie_history(self, m):
            raise ConnectionError("http://10.0.0.5:7878/api?apikey=SECRET")
    msg = record_baseline(d, snap, Boom(), window_days=60, now=NOW)
    assert msg and "SECRET" not in msg and "10.0.0.5" not in msg


def test_run_report_shows_baseline_failure(tmp_path, monkeypatch):
    from recommender import cli
    from test_lineage import _fake_run_once_env
    c, d, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "record_baseline", lambda *a, **k: "baseline not recorded: ConnectionError")
    out = cli.run_once(c, d, clients, secrets, dry_run=False, no_llm=True)
    report = open(out["report"]).read() if isinstance(out, dict) and "report" in out else ""
    assert "baseline not recorded: ConnectionError" in report



# --- T25 review fixes -----------------------------------------------------------------------------
def test_tv_new_release_picks_are_not_compared_to_the_movie_baseline(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    for lane in ("movie", "tv"):
        c0 = d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = 'picked' AND lane = ? LIMIT 1",
                            (run, lane)).fetchone()
        d.conn.execute("UPDATE candidate SET slot = 'new_release' WHERE run_id = ? AND lane = ? AND tmdb_id = ?",
                       (run, lane, c0["tmdb_id"]))
        d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                       " added_at, imported_at, status) VALUES (?, ?, ?, ?, 'x', 0.5, '[]', '{}', 0, 1, 'converted')",
                       (run, lane, c0["media_type"], c0["tmdb_id"]))
    d.conn.commit()
    c = ctx(d)
    assert row(c, "new_release")["converted"] == 1 and row(c, "new_release")["name"] == "New-release slot (movies)"
    assert row(c, "new_release_tv")["converted"] == 1


def test_picks_without_slot_data_are_a_shown_gap(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    rec(d, run, "movie", 1, "converted", NOW - 80 * DAY)              # no candidate row: made before lineage
    d.conn.commit()
    c = ctx(d)
    assert c["no_slot"] == 1 and not [r for r in c["rows"] if r["kind"].startswith("new_release")]


def test_baseline_without_a_rate_falls_back_and_shows_its_date(tmp_path):
    d = DB(tmp_path / "e.db")
    d.conn.execute("INSERT INTO kv VALUES (?, ?)", (BASELINE_KEY, json.dumps({"at": NOW, "rate_in_window_pct": None,
                                                                               "resolved": 0})))
    d.conn.commit()
    assert ctx(d)["baseline"]["rate_in_window_pct"] == 40.6
    d.conn.execute("UPDATE kv SET value = ? WHERE key = ?", (json.dumps({"at": NOW, "rate_in_window_pct": 30.0,
                                                                         "resolved": 4}), BASELINE_KEY))
    d.conn.commit()
    b = ctx(d)["baseline"]
    assert b["measured"] == "Tue 01 Dec 2026" and b["too_few"]


def test_taste_survives_a_wrong_shaped_profile(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    lane = d.conn.execute("SELECT lane FROM profile WHERE run_id = ? LIMIT 1", (run,)).fetchone()[0]
    for body in ('["a list"]', '{"genres": {"Drama": "lots"}}'):
        d.conn.execute("UPDATE profile SET body = ? WHERE run_id = ? AND lane = ?", (body, run, lane))
        d.conn.commit()
        t = taste_context(d)
        assert next(l for l in t["lanes"] if l["lane"] == lane)["gaps"]


def test_baseline_failure_rolls_back_the_open_transaction(tmp_path):
    """first_import's cache write times out mid-transaction: record_baseline itself rolls it back."""
    import sqlite3
    d = DB(tmp_path / "e.db")
    snap = {"radarr": [{"id": 1, "tmdb_id": 11, "tags": ["pmm"], "has_file": True, "file_added": None}], "plays": []}

    def locked_cache_put(key, value):
        d.conn.execute("INSERT INTO kv VALUES ('half', 'written')")    # the implicit BEGIN is now open
        raise sqlite3.OperationalError("database is locked")
    d.cache_put = locked_cache_put
    msg = record_baseline(d, snap, FakeRadarr(), window_days=60, now=NOW)
    assert msg == "baseline not recorded: OperationalError"
    assert not d.conn.in_transaction
    assert d.conn.execute("SELECT 1 FROM kv WHERE key = 'half'").fetchone() is None


def test_baseline_runs_after_the_archive_is_saved(tmp_path, monkeypatch):
    from recommender import archive, cli
    from test_lineage import _fake_run_once_env
    c, d, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    order = []
    real = archive.record_run
    monkeypatch.setattr(archive, "record_run", lambda *a, **k: order.append("archive") or real(*a, **k))
    monkeypatch.setattr(cli, "record_baseline", lambda *a, **k: order.append("baseline") or "baseline not recorded: X")
    s = cli.run_once(c, d, clients, secrets, dry_run=False, no_llm=True)
    assert order == ["archive", "baseline"] and "baseline not recorded" in s["lineage"]


def test_record_baseline_uses_the_per_movie_import_cache(tmp_path):
    d = DB(tmp_path / "e.db")
    snap = {"radarr": [{"id": i, "tmdb_id": 10 + i, "tags": ["pmm"], "has_file": True, "file_added": None} for i in range(3)],
            "plays": []}
    calls = []

    class Counting(FakeRadarr):
        def movie_history(self, movie_id):
            calls.append(movie_id)
            return super().movie_history(movie_id)
    record_baseline(d, snap, Counting(), window_days=60, now=NOW)
    assert sorted(calls) == [0, 1, 2]
    record_baseline(d, snap, Counting(), window_days=60, now=NOW + 7 * DAY)   # past the weekly gate
    assert sorted(calls) == [0, 1, 2]                                # every import date came from the cache


def test_scoreboard_html_shows_resolved_pending_and_disk(tmp_path):
    d = DB(tmp_path / "engine.db")
    run = d.start_run("collect")
    d.save_snapshot(run, {"collected_at": "2026-11-30T16:00:00+00:00", "plays": [],
                          "radarr": [{"tags": ["recommended"], "size": int(3e12)}], "sonarr": []})
    live = d.start_run("run")
    rec(d, live, "movie", 1, "converted", NOW - 80 * DAY)
    rec(d, live, "movie", 2, "imported", NOW - 5 * DAY)
    d.conn.commit()
    from recommender.console.main import build as b
    page = TestClient(b(_cfg(tmp_path), _secrets(), d)[0], base_url=BASE).get("/scoreboard").text
    assert "<th>Resolved</th>" in page and "over the alert threshold" in page and "3.0 TB of 2.5 TB" in page
    assert "last until" in page and "Slot not recorded for 2 picks" in page
