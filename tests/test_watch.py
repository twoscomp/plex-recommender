"""Tautulli watch poller and kids set (T6). Synthetic data only; all HTTP via MockTransport."""

import json
import re
import time
from pathlib import Path

import httpx
import pytest

from recommender.clients.base import ApiError
from recommender.clients.plex import Plex, PlexProvider
from recommender.clients.tautulli import Tautulli
from recommender.clients.tmdb import CONSOLE_PREFIX, ConsoleCacheView, Tmdb
from recommender.db import DB
from recommender.feedback import watch as wm
from recommender.feedback.store import FeedbackStore, kv_get, kv_set
from recommender.feedback.watch import WatchPoller, season_finished

NOW = 1_800_000_000.0
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "tautulli_history_basic.json").read_text())["rows"]
SECTIONS = {"1": "movies", "2": "tv"}

TV = {   # TMDB tv details, as /tv/{id} returns them (the parts used)
    200: {"id": 200, "last_episode_to_air": {"season_number": 2, "episode_number": 8},
          "seasons": [{"season_number": 0, "episode_count": 3}, {"season_number": 1, "episode_count": 10},
                      {"season_number": 2, "episode_count": 8}]},
    300: {"id": 300, "last_episode_to_air": {"season_number": 3, "episode_number": 6},
          "next_episode_to_air": {"season_number": 3, "episode_number": 7},
          "seasons": [{"season_number": 3, "episode_count": 10}]},
}


def rows_at(now=NOW, rows=FIXTURE):
    out = []
    for r in rows:
        r = dict(r)
        r["stopped"] = now + r.pop("offset")
        r["date"] = r["stopped"] - 3000
        out.append(r)
    return out


class World:
    """Fake Tautulli, Plex, Plex provider and TMDB over httpx.MockTransport, plus a DB with a snapshot."""

    def __init__(self, tmp_path, rows=None, kids=(("1", 400),), plex_down=False):
        self.db = DB(tmp_path / "engine.db")
        self.rows = rows if rows is not None else rows_at()
        self.kids = kids
        self.plex_down = plex_down
        self.tmdb_calls = []
        self.history_sections = []
        self.past = []                  # older plays only the per-pair history lookup returns
        self.show_calls = []
        self.show_history_down = False
        run = self.db.start_run("collect")
        self.db.save_snapshot(run, {"library": {
            "movies": [{"rating_key": "m1", "tmdb_id": 100}, {"rating_key": "m2", "tmdb_id": 101},
                       {"rating_key": "m3", "tmdb_id": 400}],
            "tv": [{"rating_key": "s1", "tmdb_id": 200}, {"rating_key": "s2", "tmdb_id": 300}]},
            "radarr": [], "sonarr": []})
        self.store = FeedbackStore(self.db)

    def tautulli(self):
        def handler(req):
            q = req.url.params
            assert q["cmd"] == "get_history" and q["grouping"] == "0" and q["include_activity"] == "0"
            if "grandparent_rating_key" in q:          # tv-feedback first-sight lookup for one pair
                if self.show_history_down:
                    return httpx.Response(503)
                self.show_calls.append((q["user_id"], q["grandparent_rating_key"]))
                mine = [r for r in self.rows + self.past if str(r.get("user_id")) == q["user_id"]
                        and str(r.get("grandparent_rating_key")) == q["grandparent_rating_key"]]
                start, length = int(q["start"]), int(q["length"])
                return httpx.Response(200, json={"response": {"result": "success", "data": {
                    "recordsFiltered": len(mine), "data": mine[start:start + length]}}})
            self.history_sections.append(q["section_id"])
            mine = [r for r in self.rows if str(r.get("section_id") or
                                                 ("1" if r.get("media_type") == "movie" else "2")) == q["section_id"]]
            start, length = int(q["start"]), int(q["length"])
            return httpx.Response(200, json={"response": {"result": "success", "data": {
                "recordsFiltered": len(mine), "data": mine[start:start + length]}}})
        return Tautulli("http://tautulli", "k", transport=httpx.MockTransport(handler))

    def plex(self):
        def handler(req):
            if self.plex_down:
                return httpx.Response(503)
            m = re.fullmatch(r"/library/sections/(\d+)/all", req.url.path)
            assert m and req.url.params["label"] == wm.KIDS_LABEL
            items = [{"title": f"kids {t}", "ratingKey": f"k{t}", "Guid": [{"id": f"tmdb://{t}"}]}
                     for sid, t in self.kids if sid == m.group(1)]
            return httpx.Response(200, json={"MediaContainer": {"Metadata": items}})
        return Plex("http://plex", "t", transport=httpx.MockTransport(handler), retries=0)

    def tmdb(self):
        def handler(req):
            self.tmdb_calls.append(req.url.path)
            m = re.fullmatch(r"/3/tv/(\d+)", req.url.path)
            if m:
                tid = int(m.group(1))
                return httpx.Response(200, json=TV[tid]) if tid in TV else httpx.Response(404, json={})
            return httpx.Response(200, json={"movie_results": [], "tv_results": []})
        return Tmdb("k", ConsoleCacheView(self.db), transport=httpx.MockTransport(handler), retries=0)

    def poller(self, clock=lambda: NOW):
        provider = PlexProvider("t", transport=httpx.MockTransport(lambda r: httpx.Response(404)), retries=0)
        return WatchPoller(db=self.db, store=self.store, tautulli=self.tautulli(), plex=self.plex(),
                           provider=provider, tmdb=self.tmdb(), sections=SECTIONS, clock=clock)

    def launch(self, at=NOW - 3600):
        self.store.write_now(lambda c: kv_set(c, wm.LAUNCH_KEY, repr(at)))

    def signals(self, kind="finished_season"):
        return {(r["plex_user_id"], r["tmdb_id"], r["season"]): dict(r)
                for r in self.db.conn.execute("SELECT * FROM quiet_signal WHERE kind = ?", (kind,))}

    def progress(self):
        return {(r["plex_user_id"], r["tmdb_id"]): dict(r) for r in self.db.conn.execute("SELECT * FROM show_progress")}

    def events(self):
        return {(r["plex_user_id"], r["media_type"], r["tmdb_id"], r["season"]): dict(r)
                for r in self.db.conn.execute("SELECT * FROM watch_event")}


# --- season logic -------------------------------------------------------------------------------------
def test_season_finished_rules():
    ended, airing = TV[200], TV[300]
    assert season_finished(ended, 1, 10) and not season_finished(ended, 1, 9)       # earlier season: its count
    assert season_finished(ended, 2, 8) and not season_finished(ended, 2, 7)        # last season: last aired
    assert season_finished(airing, 3, 6) and not season_finished(airing, 3, 5)      # still airing: last aired
    assert not season_finished(airing, 4, 1)                                        # a season not aired yet
    assert not season_finished({}, 1, 1) and not season_finished({"last_episode_to_air": None}, 1, 1)
    assert season_finished(ended, 1, 12)          # numbering past TMDB's count still counts (anime quirks)


# --- the poller ---------------------------------------------------------------------------------------
def test_movie_watched_status_1(tmp_path):
    w = World(tmp_path)
    w.launch()
    rep = w.poller().poll()
    ev = w.events()
    assert (7, "movie", 100, 0) in ev                   # watched
    assert (7, "movie", 101, 0) not in ev               # half watched: not a finish
    assert ev[(7, "movie", 100, 0)]["finished_at"] == NOW + 60 and ev[(7, "movie", 100, 0)]["tautulli_row_id"] == 101
    assert rep.new_rows == 8 and rep.cursor == 108


def test_season_final_and_last_aired(tmp_path):
    w = World(tmp_path)
    w.launch()
    w.poller().poll()
    sig = w.signals()                                   # tv-feedback: a finished season is a quiet signal
    assert (8, 200, 1) in sig                           # S1E10 of an ended show: the season's final
    assert (8, 200, 2) not in sig                       # S2E4: mid-season
    assert (8, 300, 3) in sig                           # S3E6 of an airing show: the last aired
    assert all(k[2] != 0 for k in sig)                  # specials never count
    assert not [k for k in w.events() if k[1] == "tv"]  # and no season DM event any more (TF1.7)
    assert all(r["origin"] == "live" for r in sig.values())


def test_once_per_season_ever(tmp_path):
    rewatch = dict(FIXTURE[2], row_id=201, offset=9000)
    w = World(tmp_path, rows=rows_at(rows=FIXTURE + [rewatch]))
    w.launch()
    w.poller().poll()
    sig = w.signals()
    assert sig[(8, 200, 1)]["at"] == NOW + 180                    # the first finish stays the only one
    assert sum(1 for k in sig if k[:2] == (8, 200)) == 1
    assert w.progress()[(8, 200)]["episodes"] == 2                # the rewatch counts once


def test_kids_label_never_prompted(tmp_path):
    w = World(tmp_path)
    w.launch()
    w.poller().poll()
    kid = w.events()[(9, "movie", 400, 0)]
    assert kid["kids"] == 1 and kid["state"] == "ineligible"
    assert all(e["state"] == "new" for k, e in w.events().items() if k[2] != 400)


def test_kids_set_must_load_before_anything_is_recorded(tmp_path):
    w = World(tmp_path, plex_down=True)
    w.launch()
    p = w.poller()
    with pytest.raises(Exception):
        p.poll()
    assert w.events() == {} and kv_get(w.db.conn, wm.CURSOR_KEY) is None
    w.plex_down = False
    p.plex = w.plex()
    p.poll()
    assert w.events()


def test_before_launch_ignored(tmp_path):
    w = World(tmp_path, rows=rows_at(now=NOW - 7200))   # all finishes two hours before the first run
    rep = w.poller().poll()                              # first run sets the launch time to now
    assert float(kv_get(w.db.conn, wm.LAUNCH_KEY)) == NOW
    assert w.events() == {} and rep.before_launch >= 3   # movies
    assert w.signals() == {}                             # episodes count toward progress only (TF1.5)
    assert all(p["live_at"] is None for p in w.progress().values()) and w.progress()
    assert rep.cursor == 108                             # ...and moves past them for good


def test_cursor_resumes_after_restart(tmp_path):
    w = World(tmp_path, rows=rows_at()[:3])
    w.launch()
    w.poller().poll()
    assert int(kv_get(w.db.conn, wm.CURSOR_KEY)) == 103
    w.rows = rows_at()                                   # more history arrives; the console restarts
    w.db.conn.execute("DELETE FROM watch_event WHERE tautulli_row_id = 101")   # prove 101 isn't re-read
    w.db.conn.commit()
    rep = w.poller(clock=lambda: NOW + 3600).poll()      # an hour later: outside the 10-min re-check
    assert rep.new_rows == 5 and int(kv_get(w.db.conn, wm.CURSOR_KEY)) == 108
    assert (7, "movie", 100, 0) not in w.events()        # row 101 was behind the cursor


def test_pick_linked_via_recommendation_table(tmp_path):
    w = World(tmp_path)
    w.db.conn.execute(
        "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features, added_at,"
        " status) VALUES (1, 'tv', 'tv', 300, 'Airing Show', 0.9, '[]', '{}', 0, 'imported')")
    w.db.conn.commit()
    w.launch()
    w.poller().poll()
    rec_id = w.db.conn.execute("SELECT id FROM recommendation").fetchone()[0]
    assert w.signals()[(8, 300, 3)]["rec_id"] == rec_id
    assert w.progress()[(8, 300)]["rec_id"] == rec_id
    assert w.events()[(7, "movie", 100, 0)]["rec_id"] is None


def test_unresolved_play_skipped_and_counted(tmp_path):
    w = World(tmp_path)
    w.launch()
    rep = w.poller().poll()
    assert rep.unresolved == 1
    assert all(e["tmdb_id"] for e in w.events().values())


def test_console_never_overwrites_engine_cache_rows(tmp_path):
    w = World(tmp_path)
    w.launch()
    # an engine row for the same TMDB request, older than a day (stale for the console's purpose)
    key = 'tmdb:/tv/300?{}'
    w.db.conn.execute("INSERT INTO http_cache VALUES (?, ?, ?)",
                      (key, json.dumps({"engine": True}), time.time() - 5 * 86400))   # cache age uses the real clock
    w.db.conn.commit()
    p = w.poller(clock=lambda: NOW)
    p.poll()
    engine_rows = {r[0]: r[1] for r in w.db.conn.execute("SELECT key, body FROM http_cache WHERE key NOT LIKE 'console:%'")}
    assert engine_rows == {key: json.dumps({"engine": True})}                     # untouched, nothing added
    assert w.db.conn.execute("SELECT COUNT(*) FROM http_cache WHERE key = ?", (CONSOLE_PREFIX + key,)).fetchone()[0] == 1
    # id_map: the unresolvable play is cached under the console prefix only
    keys = [r[0] for r in w.db.conn.execute("SELECT key FROM id_map")]
    assert keys and all(k.startswith(CONSOLE_PREFIX) for k in keys)


def test_console_reads_fresh_engine_cache_rows(tmp_path):
    w = World(tmp_path)
    w.launch()
    key = 'tmdb:/tv/300?{}'
    w.db.conn.execute("INSERT INTO http_cache VALUES (?, ?, ?)", (key, json.dumps(TV[300]), time.time()))
    w.db.conn.commit()
    w.poller(clock=lambda: NOW).poll()
    assert "/3/tv/300" not in w.tmdb_calls


def test_cache_view_reads_engine_then_console():
    d = DB(":memory:")
    v = ConsoleCacheView(d)
    d.cache_put("tmdb:a", {"from": "engine"})
    v.cache_put("tmdb:a", {"from": "console"})
    v.cache_put("tmdb:b", {})                                  # a cached 404 is an answer, not a miss
    assert v.cache_get("tmdb:a", None) == {"from": "engine"}
    assert v.cache_get("tmdb:b", None) == {}
    d.put_id("plexguid:x", None, "movie", "unresolved")        # the engine's own verdict wins
    v.put_id("plexguid:x", 5, "movie", "plex-provider")
    assert v.get_id("plexguid:x")["tmdb_id"] is None
    v.put_id("plexguid:y", 6, "movie", "plex-provider")
    assert d.get_id("plexguid:y") is None and v.get_id("plexguid:y")["tmdb_id"] == 6


def test_events_and_cursor_written_together(tmp_path, monkeypatch):
    """A failure while writing leaves neither events nor a moved cursor (the next pass redoes it)."""
    w = World(tmp_path)
    w.launch()
    real = wm.record_watch
    n = {"calls": 0}

    def flaky(c, **kw):
        n["calls"] += 1
        if n["calls"] == 2:
            raise RuntimeError("boom")
        return real(c, **kw)

    monkeypatch.setattr(wm, "record_watch", flaky)
    with pytest.raises(RuntimeError):
        w.poller().poll()
    assert w.events() == {} and kv_get(w.db.conn, wm.CURSOR_KEY) is None
    assert w.progress() == {} and w.signals() == {}            # episodes roll back with the events
    monkeypatch.setattr(wm, "record_watch", real)
    w.poller().poll()
    assert len(w.events()) == 2 and len(w.signals()) == 2


def test_console_registers_poller_loops(tmp_path):
    from recommender.config import Config, ConsoleSecrets
    from recommender.console.main import build
    cfg = Config.model_validate({"data_dir": str(tmp_path), "plex_sections": SECTIONS,
                                 "urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    _app, sup, health = build(cfg, ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="t", plex_token="t",
                                                  seerr_api_key="t"))
    st = sup.states()
    assert st["tautulli_poll"].every == 600 and st["kids_refresh"].every == 6 * 3600
    assert "tautulli_poll" in health.loop_max_age               # its silence turns /healthz 503 (T5)
    assert st["show_quiet"].every == 6 * 3600 and "show_quiet" in health.loop_max_age   # tv-feedback T7


# --- edge cases added by the tester (T6) --------------------------------------------------------------
def _row(row_id, **kw):
    base = {"row_id": row_id, "user_id": 7, "user": "alex", "media_type": "movie", "rating_key": "m1",
            "guid": "plex://movie/aaa", "title": "Invented Movie", "year": 2024, "watched_status": 1, "live": 0,
            "stopped": NOW + 60, "date": NOW - 100}
    base.update(kw)
    return base


def _ep(row_id, show="s1", season=1, ep=10, user=8, **kw):
    return _row(row_id, user_id=user, media_type="episode", rating_key=f"e{row_id}", grandparent_rating_key=show,
                guid=f"plex://episode/{row_id}", title="Ep", grandparent_title="Show", parent_media_index=season,
                media_index=ep, **kw)


def test_string_row_ids_and_missing_stopped(tmp_path):
    r1 = _row(9); r1["row_id"] = "9"
    r2 = _row(10, user_id="8"); r2["row_id"] = "10"
    del r2["stopped"]                                     # falls back to `date`
    r2["date"] = NOW + 5
    w = World(tmp_path, rows=[r1, r2])
    w.launch()
    rep = w.poller().poll()
    assert rep.cursor == 10 and kv_get(w.db.conn, wm.CURSOR_KEY) == "10"
    assert w.events()[(8, "movie", 100, 0)]["finished_at"] == NOW + 5
    # "10" > "9" numerically, not as text: the next pass sees nothing new
    assert w.poller().poll().new_rows == 0


def test_live_row_and_non_play_types_ignored(tmp_path):
    rows = [_row(1, live=1), _row(2, media_type="track"), _row(3, media_type="clip")]
    w = World(tmp_path, rows=rows)
    w.launch()
    w.poller().poll()
    assert w.events() == {}


def test_movie_in_a_tv_section_branches_on_media_type(tmp_path):
    # Tautulli says "movie"; the section role is irrelevant, the event is a movie with season 0
    w = World(tmp_path, rows=[_row(1)])
    w.launch()
    w.poller().poll()
    assert list(w.events()) == [(7, "movie", 100, 0)]


def test_several_users_finishing_same_title(tmp_path):
    rows = [_row(1, user_id=7), _row(2, user_id=8), _ep(3, user=7), _ep(4, user=8), _ep(5, user=7, ep=10)]
    w = World(tmp_path, rows=rows)
    w.launch()
    w.poller().poll()
    assert {(7, "movie", 100, 0), (8, "movie", 100, 0)} == set(w.events())
    assert {(7, 200, 1), (8, 200, 1)} == set(w.signals())


def test_earlier_season_of_airing_show_uses_episode_count(tmp_path):
    TV[300]["seasons"].append({"season_number": 2, "episode_count": 5})
    try:
        TV_300 = TV[300]
        TV_300["last_episode_to_air"] = {"season_number": 3, "episode_number": 6}
        rows = [_ep(1, show="s2", season=2, ep=5), _ep(2, show="s2", season=2, ep=4, user=9)]
        w = World(tmp_path, rows=rows)
        w.launch()
        w.poller().poll()
        assert list(w.signals()) == [(8, 300, 2)]
    finally:
        TV[300]["seasons"].pop()


def test_lookback_boundary_and_cursor_never_moves_back(tmp_path):
    seen = []
    w = World(tmp_path, rows=[_row(50)])
    w.launch()
    p = w.poller()
    orig = p.tautulli.recent_history
    p.tautulli.recent_history = lambda sid, after: (seen.append(after), orig(sid, after))[1]
    p.poll()
    import datetime as dt
    assert set(seen) == {dt.date.fromtimestamp(NOW - 2 * 86400).isoformat()} and len(seen) == len(SECTIONS)
    assert kv_get(w.db.conn, wm.CURSOR_KEY) == "50"
    w.rows = [_row(10)]                                   # history shrinks / older rows only
    rep = p.poll()                                        # (re-checked as recent, but nothing new)
    assert rep.recorded == 0 and kv_get(w.db.conn, wm.CURSOR_KEY) == "50"
    w.rows = []
    assert p.poll().cursor == 50 and kv_get(w.db.conn, wm.CURSOR_KEY) == "50"


def test_finish_exactly_at_launch_counts_and_just_before_does_not(tmp_path):
    rows = [_row(1, stopped=NOW - 3600), _row(2, stopped=NOW - 3600 - 1, user_id=8)]
    w = World(tmp_path, rows=rows)
    w.launch(at=NOW - 3600)
    rep = w.poller().poll()
    assert list(w.events()) == [(7, "movie", 100, 0)] and rep.before_launch == 1


def test_kids_set_refreshes_and_changes_midlife(tmp_path):
    w = World(tmp_path, rows=[_row(1, rating_key="m1", user_id=7)])
    w.launch()
    p = w.poller()
    p.poll()
    assert w.events()[(7, "movie", 100, 0)]["kids"] == 0
    w.kids = (("1", 100),)                                # the label is added to the title later
    assert p.refresh() == 1 and ("movie", 100) in p.kids
    w.rows = [_row(1), _row(2, user_id=8)]
    p.poll()
    assert w.events()[(8, "movie", 100, 0)]["kids"] == 1 and w.events()[(8, "movie", 100, 0)]["state"] == "ineligible"
    assert w.events()[(7, "movie", 100, 0)]["state"] == "ineligible"   # re-flagged: never DMed (M5.2)
    w.kids = ()
    assert p.refresh() == 0 and p.kids == set()


def test_kids_label_on_tv_section_keys_by_tv(tmp_path):
    w = World(tmp_path, rows=[_ep(1, show="s1", season=1, ep=10)], kids=(("2", 200),))
    w.launch()
    p = w.poller()
    p.poll()
    assert ("tv", 200) in p.kids
    assert w.signals()[(8, 200, 1)]["kids"] == 1 and w.progress()[(8, 200)]["kids"] == 1


def test_busy_database_leaves_cursor_and_next_pass_has_no_duplicates(tmp_path):
    import sqlite3
    w = World(tmp_path)
    w.launch()
    p = w.poller()
    real = w.store.write_now

    def locked(fn):
        raise sqlite3.OperationalError("database is locked")

    w.store.write_now = locked
    with pytest.raises(sqlite3.OperationalError):
        p.poll()
    assert w.events() == {} and kv_get(w.db.conn, wm.CURSOR_KEY) is None
    w.store.write_now = real
    p.poll()
    first = w.events()
    assert first and kv_get(w.db.conn, wm.CURSOR_KEY) == "108"
    kv_set(w.db.conn, wm.CURSOR_KEY, "0")                 # even a re-read of everything adds no duplicates
    w.db.conn.commit()
    rep = p.poll()
    assert rep.recorded == 0 and w.events() == first


def test_tmdb_404_for_tv_details_does_not_wedge_the_poller(tmp_path):
    """A show TMDB no longer knows (merged/deleted) must not block every later finish forever."""
    rows = [_ep(1, show="s1", season=1, ep=10), _row(2, user_id=9)]
    w = World(tmp_path, rows=rows)
    w.launch()

    def tmdb():
        def handler(req):
            if req.url.path == "/3/tv/200":
                return httpx.Response(404, json={"status_code": 34})
            return httpx.Response(200, json={})
        return Tmdb("k", ConsoleCacheView(w.db), transport=httpx.MockTransport(handler), retries=0)

    p = w.poller()
    p.tmdb = tmdb()
    p.poll()                                              # must not raise
    assert (9, "movie", 100, 0) in w.events()
    assert kv_get(w.db.conn, wm.CURSOR_KEY) == "2"
    cached = w.db.conn.execute("SELECT body FROM http_cache WHERE key LIKE 'console:tmdb:/tv/200%'").fetchone()
    assert cached is not None and json.loads(cached[0]) == {}
    assert w.db.conn.execute("SELECT COUNT(*) FROM http_cache WHERE key NOT LIKE 'console:%'").fetchone()[0] == 0


# --- T6 test-pass fix: a row that can't be processed ----------------------------------------------------
def test_tmdb_outage_keeps_earlier_finishes_and_retries_from_the_failing_row(tmp_path):
    w = World(tmp_path)
    w.launch()
    p = w.poller()
    real = p.tmdb.tv_status
    down = {"on": True}

    def flaky(tmdb_id):
        if down["on"]:
            from recommender.clients.base import ApiError
            raise ApiError("tmdb: GET /tv/200: HTTP 503", status=503)
        return real(tmdb_id)

    p.tmdb.tv_status = flaky
    with pytest.raises(Exception):
        p.poll()
    assert set(w.events()) == {(7, "movie", 100, 0)}            # row 101 (before the failure) kept
    assert int(kv_get(w.db.conn, wm.CURSOR_KEY)) == 102          # stopped just before row 103
    assert w.progress() == {}
    down["on"] = False
    p.poll()
    assert (8, 200, 1) in w.signals() and int(kv_get(w.db.conn, wm.CURSOR_KEY)) == 108


def test_resolver_failure_mid_pass_and_failure_on_first_row(tmp_path):
    w = World(tmp_path, rows=[_row(1), _row(2, user_id=8), _row(3, user_id=9)])
    w.launch()
    p = w.poller()
    p.refresh()
    real = p.resolver.resolve_play
    fail = {"on": True}

    def flaky(play):
        if fail["on"] and play["row_id"] == 2:
            raise ApiError("plex-provider: GET /library/metadata/x: HTTP 503", status=503)
        return real(play)

    p.resolver.resolve_play = flaky
    with pytest.raises(ApiError):
        p.poll()
    assert set(w.events()) == {(7, "movie", 100, 0)} and kv_get(w.db.conn, wm.CURSOR_KEY) == "1"
    fail["on"] = False
    p.poll()
    assert len(w.events()) == 3 and kv_get(w.db.conn, wm.CURSOR_KEY) == "3"
    # failure on the very first new row: nothing recorded, cursor unchanged, error still raised
    w.rows = w.rows + [_row(4, user_id=10)]
    p.resolver.resolve_play = lambda play: (_ for _ in ()).throw(ApiError("down", status=None))
    with pytest.raises(ApiError):
        p.poll()
    assert kv_get(w.db.conn, wm.CURSOR_KEY) == "3" and len(w.events()) == 3


# --- T6 review fixes -----------------------------------------------------------------------------------
def test_real_lock_during_poll_leaves_the_connection_usable(tmp_path, monkeypatch):
    """Cache writes under the old engine's lock are skipped, not left mid-transaction."""
    import sqlite3

    from recommender import db as dbmod
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_S", 0.2)
    monkeypatch.setattr(ConsoleCacheView, "BUSY_MS", 50)
    w = World(tmp_path)
    w.launch()
    p = w.poller()
    p.refresh()
    other = sqlite3.connect(w.db.path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(sqlite3.OperationalError):        # the final write_now finds the DB busy
            p.poll()
        assert not w.db.conn.in_transaction                  # nothing left open by the cache writes
    finally:
        other.execute("COMMIT")
    w.store.write_now(lambda c: kv_set(c, "after", "1"))     # this thread's connection still works
    p.poll()
    assert (7, "movie", 100, 0) in w.events()


def test_kids_item_without_tmdb_guid_still_counts(tmp_path):
    w = World(tmp_path)
    w.launch()
    p = w.poller()

    def plex_handler(req):
        sid = req.url.path.split("/")[3]
        items = {"2": [{"title": "Kids Show A", "ratingKey": "s2", "Guid": []}],          # no ids at all
                 "1": [{"title": "Kids Movie B", "ratingKey": "zz", "Guid": [{"id": "imdb://tt0000001"}]}]}
        return httpx.Response(200, json={"MediaContainer": {"Metadata": items[sid]}})

    def tmdb_handler(req):
        if req.url.path == "/3/find/tt0000001":
            return httpx.Response(200, json={"movie_results": [{"id": 100}], "tv_results": []})
        m = re.fullmatch(r"/3/tv/(\d+)", req.url.path)
        return httpx.Response(200, json=TV.get(int(m.group(1)), {}) if m else {"movie_results": [], "tv_results": []})

    p.plex = Plex("http://plex", "t", transport=httpx.MockTransport(plex_handler))
    p.tmdb = Tmdb("k", ConsoleCacheView(w.db), transport=httpx.MockTransport(tmdb_handler))
    p.refresh()
    assert ("movie", 100) in p.kids and "s2" in p.kids_keys
    p.poll()
    ev = w.events()
    assert w.progress()[(8, 300)]["kids"] == 1                   # matched by Plex key (show s2)
    assert ev[(7, "movie", 100, 0)]["state"] == "ineligible"    # matched via IMDb → TMDB


def test_activity_rows_without_row_id_are_skipped(tmp_path):
    live = _row(None, rating_key="m1", user_id=11)
    w = World(tmp_path, rows=[live, _row(1, user_id=7)])
    w.launch()
    rep = w.poller().poll()
    assert rep.rows == 1 and set(w.events()) == {(7, "movie", 100, 0)}


def test_recent_history_pages_and_stops_on_empty_page():
    rows = [{"row_id": i} for i in range(1, 6)]
    calls = []

    def handler(req):
        start, length = int(req.url.params["start"]), int(req.url.params["length"])
        calls.append(start)
        return httpx.Response(200, json={"response": {"result": "success", "data": {
            "recordsFiltered": 99, "data": rows[start:start + length]}}})   # claims more than it has

    t = Tautulli("http://t", "k", transport=httpx.MockTransport(handler))
    assert [r["row_id"] for r in t.recent_history("1", "2026-01-01", page=2)] == [1, 2, 3, 4, 5]
    assert calls == [0, 2, 4, 6]


def test_unconfigured_sections_are_never_read(tmp_path):
    other = _row(50, user_id=12, section_id="9")
    w = World(tmp_path, rows=rows_at() + [other])
    w.launch()
    w.poller().poll()
    assert set(w.history_sections) == set(SECTIONS)
    assert all(k[0] != 12 for k in w.events())


def test_non_transient_row_error_is_skipped_not_stalling(tmp_path, caplog):
    w = World(tmp_path, rows=[_row(1, user_id=7), _row(2, user_id=8, guid=None, title=None), _row(3, user_id=9)])
    w.launch()
    p = w.poller()
    p.refresh()
    real = p.resolver.resolve_play

    def picky(play):
        if play["row_id"] == 2:
            raise TypeError("guid is None")
        return real(play)

    p.resolver.resolve_play = picky
    rep = p.poll()
    assert rep.errors == 1 and rep.cursor == 3
    assert {k[0] for k in w.events()} == {7, 9}
    assert "skipping history row 2" in caplog.text


def test_no_write_when_nothing_changed(tmp_path, monkeypatch):
    w = World(tmp_path)
    w.launch()
    p = w.poller()
    p.poll()
    writes = []
    real = w.store.write_now
    monkeypatch.setattr(w.store, "write_now", lambda fn: (writes.append(1), real(fn))[1])
    p.poll()                                                   # no new rows, kids unchanged
    assert writes == []
    p.refresh()                                                # the kids list reloads: re-flag once
    p.poll()
    assert writes == [1]


def test_poller_refuses_a_tmdb_client_on_engine_cache(tmp_path):
    w = World(tmp_path)
    with pytest.raises(TypeError):
        WatchPoller(db=w.db, store=w.store, tautulli=w.tautulli(), plex=w.plex(),
                    provider=PlexProvider("t"), tmdb=Tmdb("k", w.db), sections=SECTIONS)


def test_unknown_show_counted(tmp_path):
    w = World(tmp_path, rows=[_ep(1, show="s9")])
    w.db.save_snapshot(w.db.start_run("collect"), {"library": {"tv": [{"rating_key": "s9", "tmdb_id": 999}]},
                                                   "radarr": [], "sonarr": []})
    w.launch()
    rep = w.poller().poll()
    assert rep.unresolved == 1 and w.events() == {}


# --- T6 re-review fixes --------------------------------------------------------------------------------
@pytest.mark.parametrize("where", ["provider", "tv_status"])
def test_expired_credentials_stop_the_cursor_and_fail_the_pass(tmp_path, where):
    w = World(tmp_path, rows=[_row(1, user_id=7), _ep(2, show="s1", season=1, ep=10), _row(3, user_id=9)])
    w.launch()
    p = w.poller()
    p.refresh()
    if where == "provider":
        real = p.resolver.resolve_play
        p.resolver.resolve_play = lambda play: (_ for _ in ()).throw(
            ApiError("plex-provider: GET /library/metadata/x: HTTP 401", status=401)) if play["row_id"] == 2 else real(play)
    else:
        p.tmdb.tv_status = lambda tmdb_id: (_ for _ in ()).throw(ApiError("tmdb: GET /tv/200: HTTP 401", status=401))
    with pytest.raises(ApiError):
        p.poll()
    assert kv_get(w.db.conn, wm.CURSOR_KEY) == "1"                   # stopped before row 2, not skipped
    assert (8, "tv", 200, 1) not in w.events()


def test_many_row_errors_in_one_pass_fail_it(tmp_path):
    w = World(tmp_path, rows=[_row(i, user_id=i) for i in range(1, 6)])
    w.launch()
    p = w.poller()
    p.refresh()
    p.resolver.resolve_play = lambda play: (_ for _ in ()).throw(KeyError("grandparent_title"))
    with pytest.raises(RuntimeError, match="5 history rows failed"):
        p.poll()


def test_row_written_between_section_fetches_isnt_skipped(tmp_path):
    """Section 1 is fetched, then rows 501 (section 1) and 502 (section 2) are written: 501 must be seen."""
    w = World(tmp_path, rows=[_row(500, user_id=7)])
    w.launch()
    p = w.poller()
    p.poll()
    late_movie = _row(501, user_id=20, stopped=NOW + 30)
    late_ep = _ep(502, show="s2", season=3, ep=6, user=21, stopped=NOW + 31)
    orig = p.tautulli.recent_history
    state = {"calls": 0}

    def racing(sid, after):
        state["calls"] += 1
        if sid == "2":                                   # section 1 was already read without row 501
            w.rows = w.rows + [late_movie, late_ep]
        return orig(sid, after) if not (sid == "1" and state["calls"] == 1) else [r for r in orig(sid, after)
                                                                                 if r["row_id"] != 501]
    p.tautulli.recent_history = racing
    p.poll()
    assert (21, 300, 3) in w.signals() and (20, "movie", 100, 0) not in w.events()
    assert kv_get(w.db.conn, wm.CURSOR_KEY) == "502"
    p.tautulli.recent_history = orig
    p.poll()                                             # next pass re-checks recent rows: 501 found
    assert (20, "movie", 100, 0) in w.events()


def test_key_only_kids_item_labelled_later_is_reflagged(tmp_path):
    w = World(tmp_path, rows=[_ep(1, show="s2", season=3, ep=6, user=8)], kids=())
    w.launch()
    p = w.poller()
    p.poll()
    assert w.progress()[(8, 300)]["kids"] == 0 and w.signals()[(8, 300, 3)]["kids"] == 0

    def plex_handler(req):
        sid = req.url.path.split("/")[3]
        items = {"2": [{"title": "Kids Show", "ratingKey": "s2", "Guid": []}], "1": []}[sid]
        return httpx.Response(200, json={"MediaContainer": {"Metadata": items}})

    p.plex = Plex("http://plex", "t", transport=httpx.MockTransport(plex_handler))
    p.refresh()                                          # no Guids: mapped via the snapshot library
    assert ("tv", 300) in p.kids
    p.poll()
    assert w.progress()[(8, 300)]["kids"] == 1 and w.signals()[(8, 300, 3)]["kids"] == 1


def test_kids_tmdb_lookup_failure_keeps_plex_key_matching(tmp_path):
    w = World(tmp_path, rows=[_row(1, rating_key="m3", user_id=9)], kids=())
    w.launch()
    p = w.poller()

    def plex_handler(req):
        sid = req.url.path.split("/")[3]
        items = {"1": [{"title": "Kids Movie", "ratingKey": "m3", "Guid": [{"id": "imdb://tt0000009"}]}], "2": []}[sid]
        return httpx.Response(200, json={"MediaContainer": {"Metadata": items}})

    p.plex = Plex("http://plex", "t", transport=httpx.MockTransport(plex_handler))
    p.tmdb = Tmdb("k", ConsoleCacheView(w.db), retries=0, transport=httpx.MockTransport(
        lambda r: httpx.Response(503) if r.url.path.startswith("/3/find") else httpx.Response(404)))
    assert p.refresh() == 1                              # the refresh still succeeds
    assert "m3" in p.kids_keys
    p.poll()
    assert w.events()[(9, "movie", 400, 0)]["state"] == "ineligible"


def test_reflag_kept_pending_if_a_refresh_lands_mid_poll(tmp_path, monkeypatch):
    w = World(tmp_path)
    w.launch()
    p = w.poller()
    p.poll()
    p.refresh()
    real = w.store.write_now

    def write_then_refresh(fn):
        out = real(fn)
        p._kids_gen += 1                                 # another thread's refresh finished meanwhile
        return out

    monkeypatch.setattr(w.store, "write_now", write_then_refresh)
    p.poll()
    assert p._reflag is True                             # that refresh's re-flag still runs next pass


def test_kids_refresh_silence_alerts():
    from recommender.console.health import LOOP_MAX_AGE
    assert LOOP_MAX_AGE["kids_refresh"] == 13 * 3600


# --- T6 second re-review ---------------------------------------------------------------------------------
def test_race_miss_survives_a_tautulli_outage(tmp_path):
    clock = {"t": NOW}
    w = World(tmp_path, rows=[_row(500, user_id=7)])
    w.launch()
    p = w.poller(clock=lambda: clock["t"])
    p.poll()                                             # pass 1 at NOW
    missed = _row(501, user_id=20, stopped=NOW + 30)     # written during pass 1, missed by it
    w.rows = w.rows + [_row(502, user_id=21, stopped=NOW + 31)]
    p.poll()                                             # cursor moves to 502 without 501
    w.rows = w.rows + [missed]
    real = p.tautulli.recent_history
    p.tautulli.recent_history = lambda sid, after: (_ for _ in ()).throw(ApiError("tautulli down", status=None))
    for dt_s in (5, 15, 35, 75, 155, 315, 635):          # backoff retries over ~20 min
        clock["t"] = NOW + 600 + dt_s
        with pytest.raises(ApiError):
            p.poll()
    p.tautulli.recent_history = real
    p.poll()
    assert (20, "movie", 100, 0) in w.events()


def test_bad_rows_in_the_rescan_window_arent_counted_twice(tmp_path):
    w = World(tmp_path, rows=[_row(i, user_id=i) for i in range(1, 4)])
    w.launch()
    p = w.poller()
    p.refresh()
    real = p.resolver.resolve_play
    p.resolver.resolve_play = lambda play: (_ for _ in ()).throw(KeyError("x")) if play["user_id"] != 99 else real(play)
    rep = p.poll()                                       # 3 bad rows: at the limit, the pass succeeds
    assert rep.errors == 3
    w.rows = w.rows + [_row(4, user_id=4)]
    rep = p.poll()                                       # one new bad row; the 3 re-checked aren't recounted
    assert rep.errors == 1 and rep.new_rows == 1


def test_systematic_errors_stall_the_cursor_instead_of_discarding(tmp_path):
    w = World(tmp_path, rows=[_row(i, user_id=i) for i in range(1, 7)])
    w.launch()
    p = w.poller()
    p.refresh()
    real = p.resolver.resolve_play
    p.resolver.resolve_play = lambda play: (_ for _ in ()).throw(ValueError("odd shape")) if play["row_id"] >= 2 else real(play)
    with pytest.raises(RuntimeError):
        p.poll()
    assert kv_get(w.db.conn, wm.CURSOR_KEY) == "1"       # stopped at the first skipped row
    p.resolver.resolve_play = real
    p.poll()
    assert len(w.events()) == 6


# --- tv-feedback T4/T5: episode progress, the show prompt, go-live -------------------------------------
from recommender.feedback import shows_store as ss   # noqa: E402

LIVE = NOW - 3600            # tv-feedback go-live in these tests


def tvw(tmp_path, rows, past=(), kids=(), tv_launch=LIVE):
    w = World(tmp_path, rows=rows, kids=kids)
    w.launch(at=LIVE - 86400)
    if tv_launch is not None:
        w.store.write_now(lambda c: kv_set(c, wm.TV_LAUNCH_KEY, repr(tv_launch)))
    w.past = list(past)
    return w


def ep(row_id, n, at, user=8, show="s1", season=1, **kw):
    return _ep(row_id, show=show, season=season, ep=n, user=user, stopped=at, **kw)


def show_events(w):
    return {k: v for k, v in w.events().items() if k[1] == "tv" and k[3] == 0}


def test_threshold_creates_season0_event(tmp_path):
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 500), ep(3, 3, NOW - 400)])
    w.db.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                      " added_at, status) VALUES (1, 'tv', 'tv', 200, 'Ended Show', 0.9, '[]', '{}', 0, 'imported')")
    w.db.conn.commit()
    rep = w.poller().poll()
    ev = show_events(w)[(8, "tv", 200, 0)]
    assert (ev["finished_at"], ev["state"], ev["tautulli_row_id"]) == (NOW - 400, "new", 3)
    assert ev["rec_id"] == w.db.conn.execute("SELECT id FROM recommendation").fetchone()[0]
    pr = w.progress()[(8, 200)]
    assert (pr["state"], pr["episodes"], pr["threshold"], pr["reached_at"]) == ("reached", 3, 3, NOW - 400)
    assert rep.show_prompts == 1 and rep.new_pairs == 1 and rep.episodes == 3


def test_below_threshold_no_event(tmp_path):
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 500)])
    w.poller().poll()
    assert show_events(w) == {} and w.progress()[(8, 200)]["state"] == "watching"


def test_short_season_threshold_2(tmp_path):
    TV[200]["seasons"].append({"season_number": 3, "episode_count": 6})
    try:
        w = tvw(tmp_path, [ep(1, 1, NOW - 600, season=3), ep(2, 2, NOW - 500, season=3)])
        w.poller().poll()
        assert (8, "tv", 200, 0) in show_events(w) and w.progress()[(8, 200)]["threshold"] == 2
    finally:
        TV[200]["seasons"].pop()


def test_first_sight_history_ignores_plays_after_this_row(tmp_path):
    """Tautulli's per-pair history includes the pass's later rows; they mustn't count early."""
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 500), ep(3, 3, NOW - 400), ep(4, 4, NOW - 300)])
    w.poller().poll()
    assert show_events(w)[(8, "tv", 200, 0)]["tautulli_row_id"] == 3
    assert w.progress()[(8, 200)]["episodes"] == 4


def test_first_sight_reads_pair_history_once(tmp_path):
    past = [ep(50, 1, LIVE - 9000), ep(51, 2, LIVE - 8000), ep(52, 1, LIVE - 7000, user=9),
            ep(53, 4, LIVE - 6000, show="s2", season=3)]
    w = tvw(tmp_path, [ep(1, 3, NOW - 600), ep(2, 4, NOW - 500)], past=past)
    rep = w.poller().poll()
    assert w.show_calls == [("8", "s1")] and rep.new_pairs == 1     # one lookup per new pair, not per row
    pr = w.progress()[(8, 200)]
    assert pr["episodes"] == 4 and pr["first_at"] == LIVE - 9000
    assert show_events(w)[(8, "tv", 200, 0)]["finished_at"] == NOW - 600   # crossed at episode 3, after go-live


def test_rewatch_and_rescan_count_once(tmp_path):
    rows = [ep(1, 1, NOW - 600), ep(2, 1, NOW - 500), ep(3, 2, NOW - 400)]
    w = tvw(tmp_path, rows)
    p = w.poller()
    p.poll()
    p.poll()                                                         # the rescan window sees them again
    assert w.progress()[(8, 200)]["episodes"] == 2
    assert w.db.conn.execute("SELECT COUNT(*) FROM episode_watch").fetchone()[0] == 2


def test_specials_live_partial_ignored(tmp_path):
    rows = [ep(1, 1, NOW - 600, season=0), ep(2, 2, NOW - 500, live=1), ep(3, 3, NOW - 400, watched_status=0.75),
            ep(4, 4, NOW - 300)]
    w = tvw(tmp_path, rows)
    w.poller().poll()
    assert w.progress()[(8, 200)]["episodes"] == 1


def test_threshold_fixed_at_first_sight(tmp_path):
    w = tvw(tmp_path, [ep(1, 1, NOW - 600)])
    p = w.poller()
    p.poll()
    TV[200]["seasons"][1]["episode_count"] = 4                       # TMDB changes its mind later
    try:
        w.rows = w.rows + [ep(2, 2, NOW + 10)]
        p.clock = lambda: NOW + 700
        p.poll()
        assert w.progress()[(8, 200)]["threshold"] == 3 and show_events(w) == {}
    finally:
        TV[200]["seasons"][1]["episode_count"] = 10


def test_past_threshold_at_launch_never_prompted_but_finishes_recorded(tmp_path):
    past = [ep(50, 1, LIVE - 9000), ep(51, 2, LIVE - 8000), ep(52, 3, LIVE - 7000)]
    w = tvw(tmp_path, [ep(1, 10, NOW - 600)], past=past)
    w.poller().poll()
    assert w.progress()[(8, 200)]["state"] == "past_at_launch"
    assert show_events(w) == {} and (8, 200, 1) in w.signals()       # TF1.5 and TF4


def test_crossing_threshold_after_launch_prompts(tmp_path):
    past = [ep(50, 1, LIVE - 9000), ep(51, 2, LIVE - 8000)]
    w = tvw(tmp_path, [ep(1, 3, NOW - 600)], past=past)
    w.poller().poll()
    assert (8, "tv", 200, 0) in show_events(w)


def test_pre_launch_rows_count_but_record_nothing(tmp_path):
    w = tvw(tmp_path, [ep(1, 9, LIVE - 600), ep(2, 10, LIVE - 500)])
    w.poller().poll()
    pr = w.progress()[(8, 200)]
    assert pr["episodes"] == 2 and pr["live_at"] is None and w.signals() == {} and show_events(w) == {}


def test_late_pre_launch_row_makes_pair_past_at_launch(tmp_path):
    w = tvw(tmp_path, [ep(1, 1, LIVE - 900), ep(2, 2, LIVE - 800)])
    p = w.poller()
    p.poll()
    w.rows = w.rows + [ep(3, 3, LIVE - 700)]                        # written late, played before go-live
    p.poll()
    assert w.progress()[(8, 200)]["state"] == "past_at_launch"
    w.rows = w.rows + [ep(4, 4, NOW + 5)]
    p.clock = lambda: NOW + 600
    p.poll()
    assert show_events(w) == {}


def test_go_live_boundary(tmp_path):
    w = tvw(tmp_path, [ep(1, 1, LIVE - 3), ep(2, 2, LIVE - 2), ep(3, 3, LIVE - 1)])
    w.poller().poll()
    assert w.progress()[(8, 200)]["state"] == "past_at_launch" and show_events(w) == {}   # just before: not live
    (tmp_path / "b").mkdir()
    w2 = tvw(tmp_path / "b", [ep(1, 1, LIVE - 2), ep(2, 2, LIVE - 1), ep(3, 3, LIVE)])
    w2.poller().poll()
    assert show_events(w2)[(8, "tv", 200, 0)]["finished_at"] == LIVE  # exactly at go-live counts as live


def test_go_live_sets_kv_and_switchover_once(tmp_path):
    w = tvw(tmp_path, [], tv_launch=None)
    from recommender.feedback.store import record_watch
    w.store.write_now(lambda c: record_watch(c, plex_user_id=8, media_type="tv", tmdb_id=200, season=1,
                                             finished_at=1.0, tautulli_row_id=1, rec_id=None, kids=False))
    p = w.poller()
    p.poll()
    assert float(kv_get(w.db.conn, wm.TV_LAUNCH_KEY)) == NOW
    assert w.signals()[(8, 200, 1)]["origin"] == "switchover"
    p.clock = lambda: NOW + 700
    p.poll()
    assert float(kv_get(w.db.conn, wm.TV_LAUNCH_KEY)) == NOW and len(w.signals()) == 1


def test_tautulli_outage_on_first_sight_stops_cursor_no_partial_progress(tmp_path):
    w = tvw(tmp_path, [_row(1, user_id=7), ep(2, 1, NOW - 600), ep(3, 2, NOW - 500)])
    w.show_history_down = True
    with pytest.raises(Exception):
        w.poller().poll()
    assert w.progress() == {} and int(kv_get(w.db.conn, wm.CURSOR_KEY)) == 1
    assert (7, "movie", 100, 0) in w.events()
    w.show_history_down = False
    w.poller().poll()
    assert w.progress()[(8, 200)]["episodes"] == 2 and int(kv_get(w.db.conn, wm.CURSOR_KEY)) == 3


def test_busy_db_no_half_write(tmp_path, monkeypatch):
    import sqlite3
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 500), ep(3, 3, NOW - 400)])
    real = wm.apply_episode
    calls = {"n": 0}

    def busy(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise sqlite3.OperationalError("database is locked")
        return real(*a, **kw)
    monkeypatch.setattr(wm, "apply_episode", busy)
    with pytest.raises(sqlite3.OperationalError):
        w.poller().poll()
    assert w.progress() == {} and w.db.conn.execute("SELECT COUNT(*) FROM episode_watch").fetchone()[0] == 0
    monkeypatch.setattr(wm, "apply_episode", real)
    w.poller().poll()
    assert (8, "tv", 200, 0) in show_events(w)


def test_old_season_prompt_blocks(tmp_path):
    w = tvw(tmp_path, [ep(1, 1, NOW - 600, season=2), ep(2, 2, NOW - 500, season=2), ep(3, 3, NOW - 400, season=2)])
    w.store.write_now(lambda c: c.execute(
        "INSERT INTO prompt (plex_user_id, discord_user_id, media_type, tmdb_id, season, status)"
        " VALUES (8, '100000000000000008', 'tv', 200, 1, 'sent')"))
    w.poller().poll()
    assert show_events(w) == {} and w.progress()[(8, 200)]["state"] == "reached"


def test_old_dropped_event_blocks(tmp_path):
    from recommender.feedback.store import record_watch
    w = tvw(tmp_path, [ep(1, 1, NOW - 600, season=2), ep(2, 2, NOW - 500, season=2), ep(3, 3, NOW - 400, season=2)])
    w.store.write_now(lambda c: record_watch(c, plex_user_id=8, media_type="tv", tmdb_id=200, season=1,
                                             finished_at=1.0, tautulli_row_id=1, rec_id=None, kids=False,
                                             state="dropped"))
    w.poller().poll()
    assert show_events(w) == {}


def test_show_event_dropped_by_cap_never_recreated(tmp_path):
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 500), ep(3, 3, NOW - 400)])
    p = w.poller()
    p.poll()
    w.store.write_now(lambda c: c.execute("UPDATE watch_event SET state = 'dropped' WHERE season = 0"))
    w.rows = w.rows + [ep(4, 4, NOW + 5)]
    p.clock = lambda: NOW + 700
    p.poll()
    assert show_events(w)[(8, "tv", 200, 0)]["state"] == "dropped"


def test_household_accounts_independent(tmp_path):
    rows = [ep(i, i, NOW - 700 + i) for i in (1, 2, 3)] + [ep(10 + i, i, NOW - 600 + i, user=9) for i in (1, 2, 3)]
    w = tvw(tmp_path, rows)
    w.poller().poll()
    assert {(8, "tv", 200, 0), (9, "tv", 200, 0)} == set(show_events(w))


def test_non_pick_show_prompts(tmp_path):
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 500), ep(3, 3, NOW - 400)])
    w.poller().poll()
    assert show_events(w)[(8, "tv", 200, 0)]["rec_id"] is None


def _abandon(w):
    w.store.write_now(lambda c: (ss.set_state(c, 8, 200, "abandoned", expect="watching"),
                                 ss.record_quiet(c, plex_user_id=8, tmdb_id=200, kind=ss.ABANDONED, season=1,
                                                 at=NOW - 500, recorded_at=NOW, episodes=2, threshold=3)))


@pytest.mark.parametrize("flag", [True, False])
def test_comeback_withdraws_and_follows_flag(tmp_path, monkeypatch, flag):
    from recommender.feedback import shows
    monkeypatch.setattr(shows, "ASK_AFTER_COMEBACK", flag)
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 500)])
    p = w.poller()
    p.poll()
    _abandon(w)
    w.rows = w.rows + [ep(3, 3, NOW + 5)]
    p.clock = lambda: NOW + 700
    p.poll()
    assert w.progress()[(8, 200)]["state"] == "reached"
    assert w.signals(ss.ABANDONED)[(8, 200, 1)]["withdrawn_at"] == NOW + 5
    assert ((8, "tv", 200, 0) in show_events(w)) is flag


def test_kids_show_event_ineligible(tmp_path):
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 500), ep(3, 3, NOW - 400)], kids=(("2", 200),))
    rep = w.poller().poll()
    assert show_events(w)[(8, "tv", 200, 0)]["state"] == "ineligible" and rep.kids == 1


def test_reflag_marks_progress_signals_and_show_event(tmp_path):
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 500), ep(3, 10, NOW - 400)])
    p = w.poller()
    p.poll()
    assert show_events(w)[(8, "tv", 200, 0)]["state"] == "new"
    w.kids = (("2", 200),)
    p.refresh()
    p.poll()
    assert show_events(w)[(8, "tv", 200, 0)]["state"] == "ineligible"
    assert w.progress()[(8, 200)]["kids"] == 1 and w.signals()[(8, 200, 1)]["kids"] == 1


def test_movies_unchanged_by_tv_rules(tmp_path):
    w = tvw(tmp_path, [_row(1, user_id=7)])
    w.poller().poll()
    assert set(w.events()) == {(7, "movie", 100, 0)} and w.progress() == {}


def test_summary_has_counts_without_ids(tmp_path):
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 500), ep(3, 3, NOW - 400)])
    rep = w.poller().poll()
    text = rep.summary()
    assert "3 episodes" in text and "1 show prompts" in text and "200" not in text


# --- tv-feedback Phase B: tester edge cases ------------------------------------------------------------
def test_several_pairs_and_shows_in_one_pass(tmp_path):
    rows = ([ep(i, i, NOW - 900 + i) for i in (1, 2, 3)]                              # user 8, show 200
            + [ep(10 + i, i, NOW - 800 + i, user=9) for i in (1, 2, 3)]               # user 9, show 200
            + [ep(20 + i, i, NOW - 700 + i, show="s2", season=3) for i in (1, 2)]     # user 8, show 300: 2 eps
            + [ep(30 + i, i, NOW - 600 + i, user=9, show="s2", season=3) for i in (1, 2, 3)])
    w = tvw(tmp_path, rows)
    rep = w.poller().poll()
    assert set(show_events(w)) == {(8, "tv", 200, 0), (9, "tv", 200, 0), (9, "tv", 300, 0)}
    assert {k: v["episodes"] for k, v in w.progress().items()} == {(8, 200): 3, (9, 200): 3, (8, 300): 2, (9, 300): 3}
    assert w.progress()[(8, 300)]["state"] == "watching"
    assert sorted(w.show_calls) == [("8", "s1"), ("8", "s2"), ("9", "s1"), ("9", "s2")]
    assert (rep.new_pairs, rep.show_prompts, rep.episodes) == (4, 3, 11)


def test_first_sight_same_timestamp_history_counts_each_play_once(tmp_path):
    past = [ep(50, 1, NOW - 600), ep(51, 2, NOW - 600)]            # same stopped time as the pass's row
    w = tvw(tmp_path, [ep(1, 3, NOW - 600)], past=past)
    w.poller().poll()
    assert w.progress()[(8, 200)]["episodes"] == 3
    assert list(show_events(w)) == [(8, "tv", 200, 0)]
    assert w.db.conn.execute("SELECT COUNT(*) FROM episode_watch").fetchone()[0] == 3


def test_same_timestamp_rows_in_one_pass_one_event_no_double_count(tmp_path):
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 600), ep(3, 3, NOW - 600)])
    rep = w.poller().poll()
    assert w.progress()[(8, 200)]["episodes"] == 3 and len(show_events(w)) == 1
    assert rep.show_prompts == 1 and rep.new_pairs == 1
    assert w.db.conn.execute("SELECT COUNT(*) FROM episode_watch").fetchone()[0] == 3


def test_show_readded_under_new_plex_key_makes_no_second_lookup(tmp_path):
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 500)])
    p = w.poller()
    p.poll()
    assert w.show_calls == [("8", "s1")]
    run = w.db.start_run("collect")                                  # the re-added show has a new library key
    w.db.save_snapshot(run, {"library": {"movies": [], "tv": [{"rating_key": "s1b", "tmdb_id": 200}]},
                             "radarr": [], "sonarr": []})
    w.rows = w.rows + [ep(3, 3, NOW + 10, show="s1b")]
    p.clock = lambda: NOW + 700
    p.refresh()
    rep = p.poll()
    assert w.show_calls == [("8", "s1")] and rep.new_pairs == 0       # progress exists: no second lookup
    pr = w.progress()[(8, 200)]
    assert pr["episodes"] == 3 and len(w.progress()) == 1
    assert (8, "tv", 200, 0) in show_events(w)


def test_pending_old_season1_event_at_go_live_blocks_show_prompt(tmp_path):
    from recommender.feedback.store import record_watch
    w = tvw(tmp_path, [ep(1, 1, NOW + 5, season=2), ep(2, 2, NOW + 6, season=2), ep(3, 3, NOW + 7, season=2)],
            tv_launch=None)
    w.store.write_now(lambda c: record_watch(c, plex_user_id=8, media_type="tv", tmdb_id=200, season=1,
                                             finished_at=1.0, tautulli_row_id=1, rec_id=None, kids=False))
    w.poller().poll()                                                # first pass of this code: go-live switchover
    assert (8, "tv", 200, 1) in w.events() and w.events()[(8, "tv", 200, 1)]["state"] == "new"
    assert show_events(w) == {}
    assert w.progress()[(8, 200)]["state"] == "reached"
    assert w.signals()[(8, 200, 1)]["origin"] == "switchover"


def test_kids_label_added_after_season0_event_prompted_keeps_event_flags_progress(tmp_path):
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 500), ep(3, 3, NOW - 400)])
    p = w.poller()
    p.poll()
    w.store.write_now(lambda c: c.execute("UPDATE watch_event SET state = 'prompted' WHERE season = 0"))
    w.kids = (("2", 200),)
    p.refresh()
    rep = p.poll()
    ev = show_events(w)[(8, "tv", 200, 0)]
    assert ev["state"] == "prompted" and ev["kids"] == 0              # a DM already went: not rewritten
    assert w.progress()[(8, 200)]["kids"] == 1 and rep.reflagged == 0


def test_two_users_sharing_a_plex_key_history_is_per_user(tmp_path):
    past = [ep(50, 1, LIVE - 9000), ep(51, 2, LIVE - 8000)]          # only user 8 watched before
    w = tvw(tmp_path, [ep(1, 3, NOW - 600), ep(2, 3, NOW - 500, user=9)], past=past)
    w.poller().poll()
    assert sorted(w.show_calls) == [("8", "s1"), ("9", "s1")]
    assert {k: v["episodes"] for k, v in w.progress().items()} == {(8, 200): 3, (9, 200): 1}
    assert set(show_events(w)) == {(8, "tv", 200, 0)}


def test_failed_busy_pass_leaves_next_report_counting_once(tmp_path, monkeypatch):
    import sqlite3
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 500), ep(3, 3, NOW - 400)])
    real = wm.apply_episode

    def busy(*a, **kw):
        real(*a, **kw)
        if a[1].row_id == 3:                 # fails after counting this row's prompt in the pass's report
            raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(wm, "apply_episode", busy)
    with pytest.raises(sqlite3.OperationalError):
        w.poller().poll()
    assert show_events(w) == {} and w.progress() == {}
    monkeypatch.setattr(wm, "apply_episode", real)
    rep = w.poller().poll()
    assert (rep.episodes, rep.new_pairs, rep.show_prompts, rep.recorded) == (3, 1, 1, 1)


def test_transient_failure_midpass_keeps_earlier_rows_and_counts_later_once(tmp_path, monkeypatch):
    w = tvw(tmp_path, [ep(1, 1, NOW - 600), ep(2, 2, NOW - 500), ep(3, 3, NOW - 400)])
    p = w.poller()
    real = p._episode

    def flaky(r, rep, seen, pass_rows=frozenset()):
        if int(r["row_id"]) == 3:
            raise ApiError("tmdb: HTTP 503", status=503)
        return real(r, rep, seen, pass_rows)
    monkeypatch.setattr(p, "_episode", flaky)
    with pytest.raises(ApiError):
        p.poll()
    assert w.progress()[(8, 200)]["episodes"] == 2 and show_events(w) == {}
    assert int(kv_get(w.db.conn, wm.CURSOR_KEY)) == 2
    monkeypatch.setattr(p, "_episode", real)
    rep = p.poll()
    assert w.progress()[(8, 200)]["episodes"] == 3 and (8, "tv", 200, 0) in show_events(w)
    assert (rep.new_pairs, rep.show_prompts) == (0, 1)               # the pair was seen last pass: no second lookup
    assert w.show_calls == [("8", "s1")]



# --- Phase B review fixes ------------------------------------------------------------------------------------
def test_pending_old_event_blocks_show_prompt(tmp_path):
    """TF7.2: an old season event still `new` (no prompt yet) is the show's prompt; it's left to send."""
    from recommender.feedback.store import record_watch
    w = tvw(tmp_path, [ep(1, 1, NOW - 600, season=2), ep(2, 2, NOW - 500, season=2), ep(3, 3, NOW - 400, season=2)])
    w.store.write_now(lambda c: record_watch(c, plex_user_id=8, media_type="tv", tmdb_id=200, season=1,
                                             finished_at=NOW - 7200, tautulli_row_id=None, rec_id=None, kids=False))
    w.poller().poll()
    assert show_events(w) == {} and w.progress()[(8, 200)]["state"] == "reached"
    assert w.events()[(8, "tv", 200, 1)]["state"] == "new"


def test_late_in_pass_finale_not_swallowed_by_first_sight_history(tmp_path, monkeypatch):
    """Row 2 (a finale written late, earlier `stopped`) is in row 1's per-pair history; a transient failure on
    row 2 must not leave its finish signal unwritten."""
    rows = [ep(1, 2, NOW - 400), ep(2, 10, NOW - 500)]
    w = tvw(tmp_path, rows)
    p = w.poller()
    real = p._episode

    def flaky(r, rep, seen, pass_rows=frozenset()):
        if int(r["row_id"]) == 2:
            raise ApiError("tmdb: HTTP 503", status=503)
        return real(r, rep, seen, pass_rows)
    monkeypatch.setattr(p, "_episode", flaky)
    with pytest.raises(ApiError):
        p.poll()
    assert w.progress()[(8, 200)]["episodes"] == 1                   # row 2 not counted via history
    monkeypatch.setattr(p, "_episode", real)
    p.poll()
    assert (8, 200, 1) in w.signals() and w.progress()[(8, 200)]["episodes"] == 2


def test_rewatch_in_first_sight_pass_has_no_live_effects(tmp_path):
    """A finale first watched before go-live and rewatched after: counted once, no live_at, no finish signal."""
    w = tvw(tmp_path, [ep(1, 10, NOW - 600)], past=[ep(50, 10, LIVE - 9000)])
    w.poller().poll()
    pr = w.progress()[(8, 200)]
    assert pr["episodes"] == 1 and pr["live_at"] is None and w.signals() == {}


def test_episode_row_never_makes_a_watch_event_via_finish(tmp_path):
    w = tvw(tmp_path, [])
    p = w.poller()
    p.refresh()
    assert p._finish(ep(1, 10, NOW), LIVE, wm.PollReport()) is None


def test_full_pass_logs_carry_no_ids_or_titles(tmp_path, caplog):
    import logging
    w = tvw(tmp_path, [ep(1, 1, NOW - 600, user=4242), ep(2, 2, NOW - 500, user=4242), ep(3, 10, NOW - 400, user=4242)],
            tv_launch=None)
    with caplog.at_level(logging.DEBUG, logger="recommender.feedback.watch"):
        w.poller().poll()
    text = caplog.text
    assert "4242" not in text and "Ended Show" not in text and "tmdb" not in text.lower().replace("tmdb lookup", "")
