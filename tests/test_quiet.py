"""tv-feedback T7: the abandoned check (QuietPass). TMDB over MockTransport, Plex faked; no network."""

import datetime as dt
import re

import httpx
import pytest

from recommender.clients.tmdb import ConsoleCacheView, Tmdb
from recommender.db import DB
from recommender.feedback import shows_store as ss
from recommender.feedback.quiet import QuietPass
from recommender.feedback.schedule import TZ
from recommender.feedback.shows_store import Episode
from recommender.feedback.store import FeedbackStore

DAY = 86400
NOW = dt.datetime(2026, 12, 20, 12, tzinfo=TZ).timestamp()
U, SHOW = 8, 200


class FakePlex:
    def __init__(self, present=None, fail=False):
        self.present, self.fail, self.calls = present, fail, []

    def existing_keys(self, keys):
        self.calls.append(list(keys))
        if self.fail:
            raise RuntimeError("plex down")
        return set(keys) if self.present is None else set(self.present)


class World:
    def __init__(self, tmp_path, seasons=None, details=None, tmdb_status=200):
        self.db = DB(tmp_path / "e.db")
        self.store = FeedbackStore(self.db)
        self.seasons = seasons if seasons is not None else {}
        self.details = details or {}
        self.tmdb_status = tmdb_status
        self.calls = []
        self.plex = FakePlex()

    def tmdb(self):
        def handler(req):
            self.calls.append(req.url.path)
            if self.tmdb_status != 200:
                return httpx.Response(self.tmdb_status, json={})
            m = re.fullmatch(r"/3/tv/(\d+)/season/(\d+)", req.url.path)
            if m:
                key = (int(m.group(1)), int(m.group(2)))
                return (httpx.Response(200, json={"episodes": self.seasons[key]}) if key in self.seasons
                        else httpx.Response(404, json={}))
            m = re.fullmatch(r"/3/tv/(\d+)", req.url.path)
            return httpx.Response(200, json=self.details.get(int(m.group(1)), {}))
        return Tmdb("k", ConsoleCacheView(self.db), transport=httpx.MockTransport(handler), retries=0)

    def pass_(self, now=NOW):
        return QuietPass(db=self.db, store=self.store, tmdb=self.tmdb(), plex=self.plex, clock=lambda: now)

    def pair(self, eps, user=U, show=SHOW, threshold=3, live=True, key="9001", start=1):
        self.store.write_now(lambda c: ss.add_episodes(c, user, show, [Episode(start, n, at) for n, at in eps]))
        self.store.write_now(lambda c: ss.upsert_progress(
            c, plex_user_id=user, tmdb_id=show, start_season=start, threshold=threshold, plex_key=key,
            live_at=min(at for _, at in eps) if live else None))

    def state(self, user=U, show=SHOW):
        return ss.get_progress(self.db.conn, user, show)["state"]

    def signal(self):
        r = self.db.conn.execute("SELECT * FROM quiet_signal WHERE kind = 'abandoned'").fetchone()
        return dict(r) if r else None


def aired(*dates):
    return [{"episode_number": i + 1, "air_date": d} for i, d in enumerate(dates)]


ENDED = aired("2024-01-01", "2024-01-08", "2024-01-15", "2024-01-22")


def test_abandoned_after_21_days(tmp_path):
    w = World(tmp_path, seasons={(SHOW, 1): ENDED})
    w.pair([(1, NOW - 22 * DAY)])
    rep = w.pass_().run()
    assert rep.abandoned == 1 and w.state() == "abandoned"


def test_not_yet_21_days(tmp_path):
    w = World(tmp_path, seasons={(SHOW, 1): ENDED})
    w.pair([(1, NOW - 20 * DAY)])
    rep = w.pass_().run()
    assert rep.candidates == 0 and w.state() == "watching"


def test_abandoned_row_fields(tmp_path):
    w = World(tmp_path, seasons={(SHOW, 1): ENDED})
    w.pair([(1, NOW - 40 * DAY), (2, NOW - 30 * DAY)])
    w.pass_().run()
    s = w.signal()
    assert (s["season"], s["at"], s["episodes"], s["threshold"], s["origin"], s["recorded_at"]) == \
        (1, NOW - 30 * DAY, 2, 3, "live", NOW)
    assert s["withdrawn_at"] is None


def test_abandon_clock_starts_at_next_air_date(tmp_path):
    eps = aired("2026-10-01", "2026-10-08", "2026-12-10")            # ep 3 aired 10 days ago
    w = World(tmp_path, seasons={(SHOW, 1): eps})
    w.pair([(1, NOW - 70 * DAY), (2, NOW - 60 * DAY)])
    assert w.pass_().run().waiting == 1 and w.state() == "watching"
    later = dt.datetime(2026, 12, 31, 12, tzinfo=TZ).timestamp()      # 21 days after Dec 10
    assert w.pass_(now=later).run().abandoned == 1


def test_not_abandoned_during_midseason_break(tmp_path):
    eps = aired("2026-10-01", "2026-10-08", "2027-02-01")
    w = World(tmp_path, seasons={(SHOW, 1): eps})
    w.pair([(1, NOW - 70 * DAY), (2, NOW - 60 * DAY)])
    rep = w.pass_().run()
    assert rep.waiting == 1 and w.signal() is None


def test_not_abandoned_if_caught_up_unknown_season_falls_back(tmp_path):
    details = {SHOW: {"seasons": [{"season_number": 1, "episode_count": 2}],
                      "last_episode_to_air": {"season_number": 1, "episode_number": 2}}}
    w = World(tmp_path, details=details)                              # no season list: 404
    w.pair([(1, NOW - 70 * DAY), (2, NOW - 60 * DAY)])
    assert w.pass_().run().waiting == 1
    w2_details = {SHOW: {"seasons": [{"season_number": 1, "episode_count": 10}],
                         "last_episode_to_air": {"season_number": 1, "episode_number": 10}}}
    w.details = w2_details
    w.db.conn.execute("DELETE FROM http_cache")
    w.db.conn.commit()
    assert w.pass_().run().abandoned == 1                             # literal rule: 21 days from the last


def test_not_abandoned_if_show_gone(tmp_path):
    w = World(tmp_path, seasons={(SHOW, 1): ENDED})
    w.plex = FakePlex(present=set())
    w.pair([(1, NOW - 30 * DAY)])
    rep = w.pass_().run()
    assert rep.gone == 1 and w.state() == "watching" and w.signal() is None


def test_pre_launch_only_never_abandoned(tmp_path):
    w = World(tmp_path, seasons={(SHOW, 1): ENDED})
    w.pair([(1, NOW - 30 * DAY)], live=False)
    assert w.pass_().run().candidates == 0


def test_at_threshold_or_other_states_not_candidates(tmp_path):
    w = World(tmp_path, seasons={(SHOW, 1): ENDED})
    w.pair([(1, NOW - 30 * DAY), (2, NOW - 29 * DAY)], threshold=2)
    w.pair([(1, NOW - 30 * DAY)], show=201)
    w.store.write_now(lambda c: ss.set_state(c, U, 201, "past_at_launch", expect="watching"))
    assert w.pass_().run().candidates == 0


def test_no_dm_no_watch_event_no_cap_effect(tmp_path):
    w = World(tmp_path, seasons={(SHOW, 1): ENDED})
    w.pair([(1, NOW - 30 * DAY)])
    w.pass_().run()
    c = w.db.conn
    assert c.execute("SELECT COUNT(*) FROM watch_event").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM prompt").fetchone()[0] == 0


def test_one_failure_skips_that_row(tmp_path, monkeypatch):
    w = World(tmp_path, seasons={(SHOW, 1): ENDED, (201, 1): ENDED})
    w.pair([(1, NOW - 30 * DAY)])
    w.pair([(1, NOW - 30 * DAY)], show=201)
    qp = w.pass_()
    real = qp.tmdb.tv_season

    def flaky(tmdb_id, season):
        if tmdb_id == 201:
            raise RuntimeError("boom")
        return real(tmdb_id, season)
    qp.tmdb.tv_season = flaky
    rep = qp.run()
    assert (rep.abandoned, rep.failed) == (1, 1) and w.state(show=201) == "watching"


def test_all_failed_raises(tmp_path):
    w = World(tmp_path, tmdb_status=503)
    w.pair([(1, NOW - 30 * DAY)])
    with pytest.raises(RuntimeError):
        w.pass_().run()


def test_plex_failure_fails_the_pass_before_any_write(tmp_path):
    w = World(tmp_path, seasons={(SHOW, 1): ENDED})
    w.plex = FakePlex(fail=True)
    w.pair([(1, NOW - 30 * DAY)])
    with pytest.raises(RuntimeError):
        w.pass_().run()
    assert w.state() == "watching"


def test_episode_arriving_during_pass_wins(tmp_path):
    w = World(tmp_path, seasons={(SHOW, 1): ENDED})
    w.pair([(1, NOW - 30 * DAY)])
    qp = w.pass_()
    real = qp.plex.existing_keys

    def racing(keys):
        w.store.write_now(lambda c: ss.add_episodes(c, U, SHOW, [Episode(1, 2, NOW - 60)]))
        w.store.write_now(lambda c: ss.upsert_progress(c, plex_user_id=U, tmdb_id=SHOW, start_season=1, threshold=3))
        return real(keys)
    qp.plex.existing_keys = racing
    rep = qp.run()
    assert rep.abandoned == 0 and w.signal() is None and w.state() == "watching"


def test_season_list_cached_a_day(tmp_path):
    w = World(tmp_path, seasons={(SHOW, 1): aired("2026-10-01", "2027-02-01")})
    w.pair([(1, NOW - 30 * DAY)])
    w.pass_().run()
    w.pass_(now=NOW + 6 * 3600).run()
    assert w.calls.count(f"/3/tv/{SHOW}/season/1") == 1


def test_refuses_engine_cache_tmdb(tmp_path):
    w = World(tmp_path)
    with pytest.raises(TypeError):
        QuietPass(db=w.db, store=w.store, tmdb=Tmdb("k", w.db), plex=w.plex)


def test_show_quiet_loop_registered_and_age_limit():
    from recommender.console.health import LOOP_MAX_AGE
    assert LOOP_MAX_AGE["show_quiet"] == 13 * 3600


def test_tv_season_404_is_empty_and_cached(tmp_path):
    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(404, json={})
    db = DB(tmp_path / "e.db")
    t = Tmdb("k", ConsoleCacheView(db), transport=httpx.MockTransport(handler), retries=0)
    assert t.tv_season(1, 1) == {} and t.tv_season(1, 1) == {}
    assert len(calls) == 1


def test_episodes_without_air_date_means_no_clock(tmp_path):
    eps = [{"episode_number": 1, "air_date": "2026-10-01"}, {"episode_number": 2, "air_date": "2026-10-08"},
           {"episode_number": 3, "air_date": None}, {"episode_number": 4}]
    w = World(tmp_path, seasons={(SHOW, 1): eps})
    w.pair([(1, NOW - 70 * DAY), (2, NOW - 60 * DAY)])
    rep = w.pass_().run()
    assert rep.waiting == 1 and rep.abandoned == 0 and w.signal() is None


def test_season_404_then_literal_rule_and_cached(tmp_path):
    w = World(tmp_path, details={SHOW: {"seasons": [{"season_number": 1, "episode_count": 10}],
                                        "last_episode_to_air": {"season_number": 1, "episode_number": 10}}})
    w.pair([(1, NOW - 30 * DAY)])
    assert w.pass_().run().abandoned == 1
    assert w.calls.count(f"/3/tv/{SHOW}/season/1") == 1
    w.pass_(now=NOW + 3600).run()
    assert w.calls.count(f"/3/tv/{SHOW}/season/1") == 1


@pytest.mark.parametrize("key", [None, "plex://show/abc"])
def test_candidate_without_usable_plex_key_is_skipped(tmp_path, key):
    """TF3.2 can't be checked without a Plex key: fail closed (review finding 2)."""
    w = World(tmp_path, seasons={(SHOW, 1): ENDED})
    w.pair([(1, NOW - 60 * DAY)], key=key)
    rep = w.pass_().run()
    assert (rep.abandoned, rep.unverified) == (0, 1) and w.plex.calls == [] and w.calls == []


def test_gone_shows_cost_no_tmdb_call(tmp_path):
    w = World(tmp_path, seasons={(SHOW, 1): ENDED})
    w.plex = FakePlex(present=set())
    w.pair([(1, NOW - 30 * DAY)])
    rep = w.pass_().run()
    assert rep.gone == 1 and w.calls == []


def test_plex_check_failure_fails_the_pass_even_with_waiting_rows(tmp_path):
    w = World(tmp_path, seasons={(SHOW, 1): aired("2026-10-01", "2027-02-01"), (201, 1): ENDED})
    w.plex = FakePlex(fail=True)
    w.pair([(1, NOW - 30 * DAY)])
    w.pair([(1, NOW - 30 * DAY)], show=201)
    with pytest.raises(RuntimeError):
        w.pass_().run()


def test_not_abandoned_after_finishing_a_season(tmp_path):
    """Resumed at S2E9, watched E9-E10 (a finale): waiting for S3, not dropping it (review finding 4)."""
    w = World(tmp_path, seasons={(SHOW, 2): aired(*["2024-01-01"] * 10)})
    w.pair([(9, NOW - 30 * DAY), (10, NOW - 29 * DAY)], start=2)
    w.store.write_now(lambda c: ss.record_quiet(c, plex_user_id=U, tmdb_id=SHOW, kind=ss.FINISHED, season=2,
                                                at=NOW - 29 * DAY, recorded_at=NOW - 29 * DAY))
    assert w.pass_().run().candidates == 0


def test_not_abandoned_if_caught_up_known_season(tmp_path):
    w = World(tmp_path, seasons={(SHOW, 1): aired("2024-01-01", "2024-01-08")})
    w.pair([(1, NOW - 40 * DAY), (2, NOW - 30 * DAY)])
    rep = w.pass_().run()
    assert rep.waiting == 1 and w.signal() is None
