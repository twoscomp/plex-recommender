"""Usage tuning 2: picks that won't download are swapped (swap.py; lifecycle backstop in test_lifecycle)."""
from collections import defaultdict
from types import SimpleNamespace

import pytest

from recommender import swap
from recommender.clients.base import ApiError
from recommender.config import Config
from recommender.db import DB
from recommender.discover import Candidate
from recommender.score import Scored

URLS = {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}


def cfg(**lc):
    return Config.model_validate({"urls": URLS, "lifecycle": lc})


def sc(tmdb, score, media_type="movie", lane="movie"):
    c = Candidate(tmdb_id=tmdb, media_type=media_type, lane=lane, title=f"t{tmdb}", year=2020, genre_ids=[],
                  language="en", vote_average=7.0, vote_count=100, popularity=1.0, adult=False)
    return Scored(c, {"original_language": "en", "external_ids": {"tvdb_id": 9000 + tmdb}}, {}, score, "r")


class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


class FakeRadarr:
    """`fate` per tmdb id: grab | none | unreleased | running | failed | delay (pending in the queue)."""
    name = "radarr"

    def __init__(self, fate, *, fail_writes=False, add_refuses=()):
        self.fate = defaultdict(lambda: "grab", fate)
        self.entries = {}            # arr id -> tmdb
        self.writes = []
        self.fail_writes = fail_writes
        self.add_refuses = set(add_refuses)
        self.polls = 0
        self.released = {}           # tmdb -> ISO home release

    def lookup(self, tmdb):
        if tmdb in self.entries.values():
            return {"tmdbId": tmdb, "id": next(i for i, t in self.entries.items() if t == tmdb)}
        return {"tmdbId": tmdb, "title": f"t{tmdb}"}

    def add(self, body):
        if body["tmdbId"] in self.add_refuses:
            raise ApiError("refused", status=400)
        i = 100 + len(self.entries)
        self.entries[i] = body["tmdbId"]
        return {"id": i}

    def commands(self):
        self.polls += 1
        out = []
        for i, t in self.entries.items():
            f = self.fate[t]
            status = {"running": "started", "failed": "failed"}.get(f, "completed")
            out.append({"name": "MoviesSearch", "status": status, "body": {"movieIds": [i]}})
        out.append({"name": "RssSync", "status": "completed", "body": {}})
        return out

    def queue_for(self, i):
        return [{"status": "delay" if self.fate[self.entries[i]] == "delay" else "downloading"}] \
            if self.fate[self.entries[i]] in ("grab", "delay") else []

    def one(self, i):                                       # a Sonarr-shaped entry for the same fates
        f = self.fate[self.entries[i]]
        return {"firstAired": self.released.get(self.entries[i]),
                "seasons": [{"seasonNumber": 1, "statistics": {"episodeCount": 0 if f == "unreleased" else 8}}]}

    def grabbed(self, i, since=None):
        return self.fate[self.entries[i]] == "history"     # grabbed, not in the queue yet

    def movie(self, i):
        return {"isAvailable": self.fate[self.entries[i]] != "unreleased",
                "digitalRelease": self.released.get(self.entries[i])}

    def tag_id(self, label, create=True):
        return {"recommended": 1, "recommended-past": 2, "recommended-failed": 3, "asia": 4}[label]

    def set_monitored(self, ids, monitored):
        if self.fail_writes:
            raise ApiError("down", status=503)
        self.writes.append(("monitored", ids, monitored))

    def edit_tags(self, ids, tags, apply):
        self.writes.append(("tags", ids, tags, apply))


PRE = {"profiles": {"radarr": defaultdict(lambda: 1), "sonarr": defaultdict(lambda: 2)},
       "tags": {a: {"recommended": 1, "recommended-past": 2, "recommended-failed": 3, "asia": 4}
                for a in ("radarr", "sonarr")}}


def world(tmp_path, fate, picks=(1, 2), ranked=(1, 2, 3, 4, 5, 6), **kw):
    db = DB(tmp_path / "e.db")
    db.conn.execute("INSERT INTO run (id, started_at, kind, status) VALUES (1, 0, 'run', 'running')")
    db.conn.commit()
    scored = {t: sc(t, 1.0 - t / 100) for t in ranked}
    lane = SimpleNamespace(lane="movie", picks=[scored[t] for t in picks], ranked=list(scored.values()),
                           replacements=[])
    r = FakeRadarr(fate, **kw)
    return db, lane, r


def go(c, db, lane, r, owed=None):
    from recommender import act
    added = act.add_picks(c, [lane], r, None, db, 1, PRE)
    clock = Clock()
    out = swap.run(c, [lane], added, r, None, db, 1, PRE, owed=owed, clock=clock, sleep=clock.sleep, now=lambda: 5.0)
    return added, out, clock


def status(db):
    return dict(db.conn.execute("SELECT tmdb_id, status FROM recommendation"))


def test_no_release_is_retired_and_replaced_by_the_next_candidate(tmp_path):
    db, lane, r = world(tmp_path, {2: "none"})
    added, out, _ = go(cfg(), db, lane, r)
    assert status(db) == {1: "added", 2: "failed_download", 3: "added"}
    i2 = next(i for i, t in r.entries.items() if t == 2)
    assert r.writes == [("monitored", [i2], False), ("tags", [i2], [1], "remove"), ("tags", [i2], [3], "add")]
    assert [a["title"] for a in added] == ["t1", "t2", "t3"] and added[2]["slot"] == "replacement"
    assert [s.c.tmdb_id for s in lane.replacements] == [3] and lane.replacements[0].slot == "replacement"
    assert out["lanes"]["movie"]["no_release"] == ["t2 (2020)"] and out["lanes"]["movie"]["replacements"] == ["t3 (2020)"]
    ev = db.conn.execute("SELECT detail FROM recommendation_event").fetchall()
    assert [e[0] for e in ev] == [swap.NO_RELEASE_DETAIL]


def test_delay_pending_counts_as_a_grab(tmp_path):
    db, lane, r = world(tmp_path, {2: "delay"})
    _, out, _ = go(cfg(), db, lane, r)
    assert status(db) == {1: "added", 2: "added"} and r.writes == []


def test_unreleased_and_failed_searches_are_never_swapped(tmp_path):
    db, lane, r = world(tmp_path, {1: "unreleased", 2: "failed"}, picks=(1, 2, 3))
    _, out, _ = go(cfg(), db, lane, r)
    assert set(status(db).values()) == {"added"} and r.writes == []
    assert sorted(out["lanes"]["movie"]["unknown"]) == ["t1: not released yet", "t2: search failed"]


def test_a_search_still_running_at_the_limit_is_left_alone(tmp_path):
    db, lane, r = world(tmp_path, {2: "running"})
    _, out, clock = go(cfg(grab_check_minutes=1), db, lane, r)
    assert status(db)[2] == "added" and r.writes == []
    assert out["lanes"]["movie"]["unknown"] == ["t2: search still running at the time limit"]
    assert sum(clock.sleeps) == pytest.approx(60) and clock.t == pytest.approx(60)


def test_nothing_grabbed_at_all_looks_like_an_outage_and_swaps_nothing(tmp_path):
    db, lane, r = world(tmp_path, {1: "none", 2: "none"})
    added, out, _ = go(cfg(), db, lane, r)
    assert set(status(db).values()) == {"added"} and r.writes == [] and len(added) == 2
    assert out["no_grab_at_all"] == {"radarr": 2}
    assert "Nothing was swapped" in "\n".join(swap.report_lines(out))


def test_retries_stop_at_the_lane_limit(tmp_path):
    db, lane, r = world(tmp_path, {2: "none", 3: "none", 4: "none", 5: "none"})
    _, out, _ = go(cfg(grab_retries_per_lane=2), db, lane, r)
    st = status(db)
    assert st == {1: "added", 2: "failed_download", 3: "failed_download", 4: "failed_download"}
    assert out["lanes"]["movie"]["short"] == 1


def test_unmonitor_failure_keeps_the_pick_and_adds_nothing(tmp_path):
    db, lane, r = world(tmp_path, {2: "none"}, fail_writes=True)
    added, out, _ = go(cfg(), db, lane, r)
    assert status(db) == {1: "added", 2: "added"} and len(added) == 2
    assert out["lanes"]["movie"]["unknown"] == ["t2: unmonitor failed"]


def test_owed_slots_from_the_backstop_are_filled_and_capped(tmp_path):
    db, lane, r = world(tmp_path, {})
    added, out, _ = go(cfg(replace_failed_per_lane=2), db, lane, r, owed={"movie": 5, "anime_tv": 1})
    assert [a["title"] for a in added] == ["t1", "t2", "t3", "t4"]
    assert out["lanes"]["movie"]["replaced_failed"] == 2 and "anime_tv" not in out["lanes"]


def test_a_refused_candidate_is_skipped_for_the_next(tmp_path):
    db, lane, r = world(tmp_path, {2: "none"}, add_refuses={3})
    added, _, _ = go(cfg(), db, lane, r)
    assert [a["title"] for a in added] == ["t1", "t2", "t4"]


def test_grab_check_off_swaps_nothing(tmp_path):
    db, lane, r = world(tmp_path, {2: "none"})
    _, out, _ = go(cfg(grab_check_minutes=0), db, lane, r)
    assert status(db) == {1: "added", 2: "added"} and r.polls == 0


def test_search_state_reads_both_arrs():
    cmds = [{"name": "MoviesSearch", "status": "completed", "body": {"movieIds": [5]}},
            {"name": "MoviesSearch", "status": "queued", "body": {"movieIds": [6]}},
            {"name": "MissingEpisodeSearch", "status": "completed", "body": {"seriesId": 7}},
            {"name": "RefreshMovie", "status": "completed", "body": {"movieIds": [8]}}]
    assert swap._search_state(cmds, "radarr", 5) == "completed"
    assert swap._search_state(cmds, "radarr", 6) is None
    assert swap._search_state(cmds, "sonarr", 7) == "completed"
    assert swap._search_state(cmds, "radarr", 8) is None          # a refresh isn't a search


def test_show_with_nothing_aired_or_just_aired_is_not_judged():
    now = 1_800_000_000.0
    s = SimpleNamespace(one=lambda i: {"seasons": [{"seasonNumber": 0, "statistics": {"episodeCount": 3}},
                                                   {"seasonNumber": 1, "statistics": {"episodeCount": 0}}]})
    assert swap._out_long_enough("sonarr", s, 1, 7, now) == "season 1 not aired yet"
    s2 = SimpleNamespace(one=lambda i: {"firstAired": "2020-01-01T00:00:00Z",
                                        "seasons": [{"seasonNumber": 1, "statistics": {"episodeCount": 2}}]})
    assert swap._out_long_enough("sonarr", s2, 1, 7, now) is None
    import datetime as dt
    yesterday = dt.datetime.fromtimestamp(now - 86400, dt.timezone.utc).isoformat()
    s3 = SimpleNamespace(one=lambda i: {"firstAired": yesterday,
                                        "seasons": [{"seasonNumber": 1, "statistics": {"episodeCount": 1}}]})
    assert swap._out_long_enough("sonarr", s3, 1, 7, now) == "released too recently to judge"


def test_replacement_is_its_own_lineage_outcome():
    from recommender.pipeline import LaneResult
    a, b, c = sc(1, 0.9), sc(2, 0.8), sc(3, 0.7)
    lr = LaneResult("movie", None, [a], [a, b, c], {}, 3, {}, all_candidates=[a.c, b.c, c.c])
    lr.replacements.append(b)
    assert [o for _, o, _ in lr.outcomes()] == ["picked", "replacement", "ranked"]


def test_run_once_reports_swaps_and_survives_a_grab_check_crash(tmp_path, monkeypatch):
    from test_resurface_wiring import env

    from recommender import cli, lifecycle
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=False)
    monkeypatch.setattr(lifecycle, "update", lambda *a, **k: {"failed_by_lane": {"movie": 1}})
    seen = {}

    def fake(cfg_, results, added, *a, owed=None, **k):
        seen["owed"] = owed
        return {"lanes": {"movie": {"replaced_failed": 1, "no_release": ["Dud (2020)"], "unknown": [],
                                    "replacements": ["Next (2021)"], "short": 0}}}
    monkeypatch.setattr(swap, "run", fake)
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert seen["owed"] == {"movie": 1} and s["swaps"]["lanes"]["movie"]["no_release"] == ["Dud (2020)"]
    report = open(s["report"]).read()
    assert "## Swapped picks" in report and "no release, swapped: Dud (2020)" in report

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(swap, "run", boom)
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert s["swaps"] == {"error": "RuntimeError"} and "Grab check failed" in open(s["report"]).read()

    called = []
    monkeypatch.setattr(swap, "run", lambda *a, **k: called.append(1))
    cli.run_once(c, d, cl, sec, dry_run=True, no_llm=True, trigger="schedule")
    assert called == []                                   # a dry run never checks or swaps


def test_a_grab_seen_only_in_history_counts(tmp_path):
    db, lane, r = world(tmp_path, {2: "history"})
    go(cfg(), db, lane, r)
    assert status(db) == {1: "added", 2: "added"} and r.writes == []


def test_a_movie_released_days_ago_is_not_judged(tmp_path):
    import datetime as dt
    import time as _t
    db, lane, r = world(tmp_path, {2: "none"})
    r.released[2] = dt.datetime.fromtimestamp(_t.time() - 2 * 86400, dt.timezone.utc).isoformat()
    from recommender import act
    added = act.add_picks(cfg(), [lane], r, None, db, 1, PRE)
    clock = Clock()
    out = swap.run(cfg(), [lane], added, r, None, db, 1, PRE, clock=clock, sleep=clock.sleep)   # real `now`
    assert status(db)[2] == "added" and out["lanes"]["movie"]["unknown"] == ["t2: released too recently to judge"]


def test_outage_guard_is_per_app(tmp_path):
    """Sonarr found nothing for its only pick while Radarr grabbed: the show isn't swapped."""
    from recommender import act
    db, lane, r = world(tmp_path, {})
    s = FakeRadarr({901: "none"})               # the same fake, playing Sonarr (one(), queue, commands)
    s.lookup = lambda tvdb: {"tvdbId": tvdb}
    s.add = lambda body: (s.entries.__setitem__(200, 901), {"id": 200})[1]
    s.commands = lambda: [{"name": "MissingEpisodeSearch", "status": "completed", "body": {"seriesId": 200}}]
    tv = SimpleNamespace(lane="tv", picks=[sc(901, 0.9, "tv", "tv")], ranked=[sc(901, 0.9, "tv", "tv"),
                                                                             sc(902, 0.8, "tv", "tv")], replacements=[])
    c = cfg()
    added = act.add_picks(c, [lane, tv], r, s, db, 1, PRE)
    clock = Clock()
    out = swap.run(c, [lane, tv], added, r, s, db, 1, PRE, clock=clock, sleep=clock.sleep, now=lambda: 5.0)
    assert status(db) == {1: "added", 2: "added", 901: "added"} and s.writes == []
    assert out["no_grab_at_all"] == {"sonarr": 1}


def test_pinned_pick_is_never_judged(tmp_path):
    db, lane, r = world(tmp_path, {2: "none", 1: "grab"})
    lane.pins = [{"key": ("movie", 2), "effect": "pinned"}]
    _, out, _ = go(cfg(), db, lane, r)
    assert status(db) == {1: "added", 2: "added"} and r.writes == []
    assert out["lanes"]["movie"]["unknown"] == ["t2: pinned by the owner, not judged"]


def test_a_crash_part_way_reports_what_was_done(tmp_path, monkeypatch):
    db, lane, r = world(tmp_path, {2: "none"})

    def boom(*a, **k):
        raise RuntimeError("db busy")
    monkeypatch.setattr(swap, "_mark_no_release", boom)
    _, out, _ = go(cfg(), db, lane, r)
    assert out["error"] == "RuntimeError" and len(r.writes) == 3        # the entry was retired before the crash
    assert "stopped part way" in "\n".join(swap.report_lines(out))


def test_swapped_picks_are_left_out_of_the_scoreboard_and_the_batch(tmp_path):
    db, lane, r = world(tmp_path, {2: "none"})
    go(cfg(), db, lane, r)
    rows = [x[0] for x in db.conn.execute(f"SELECT tmdb_id FROM recommendation rec WHERE NOT {swap.swapped_sql('rec')}"
                                          " ORDER BY tmdb_id")]
    assert rows == [1, 3]
