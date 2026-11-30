import datetime as dt

from recommender.discover import Candidate
from recommender.lanes import lane_of
from recommender.llm import LlmSource
from recommender.score import Exclusions, Scored, franchise_ok, movie_released, season1_aired, select

TODAY = dt.date(2026, 11, 29)


def rd(t, date):
    return {"type": t, "release_date": date + "T00:00:00.000Z"}


def test_movie_released():
    digital = {"release_dates": {"results": [{"release_dates": [rd(3, "2026-10-01"), rd(4, "2026-11-01")]}]}}
    theatrical_only = {"release_dates": {"results": [{"release_dates": [rd(3, "2026-10-01")]}]}}
    old_theatrical = {"release_dates": {"results": [{"release_dates": [rd(3, "2026-01-01")]}]}}
    assert movie_released(digital, TODAY, 120)
    assert not movie_released(theatrical_only, TODAY, 120)
    assert movie_released(old_theatrical, TODAY, 120)


def test_season1_aired():
    seasons = [{"season_number": 1, "episode_count": 8}]
    assert not season1_aired({"last_episode_to_air": {"season_number": 1, "episode_number": 5}, "seasons": seasons})
    assert season1_aired({"last_episode_to_air": {"season_number": 1, "episode_number": 8}, "seasons": seasons})
    assert season1_aired({"last_episode_to_air": {"season_number": 2, "episode_number": 1}, "seasons": seasons})
    assert not season1_aired({"seasons": seasons})


class FakeTmdb:
    def cached(self, path, *a, **k):
        return {"parts": [{"id": 1, "release_date": "2014-01-01"}, {"id": 2, "release_date": "2017-01-01"},
                          {"id": 3, "release_date": "2023-01-01"}]}


def ex(have=(), watched=()):
    return Exclusions(set(have), set(), set(watched), set())


def test_franchise_rule():
    d = lambda i: {"id": i, "belongs_to_collection": {"id": 99}}
    assert franchise_ok(d(1), FakeTmdb(), ex())                   # first film
    assert not franchise_ok(d(3), FakeTmdb(), ex())               # part 3 of something nobody has
    assert franchise_ok(d(3), FakeTmdb(), ex(have={("movie", 1)}))
    assert franchise_ok(d(3), FakeTmdb(), ex(watched={("movie", 2)}))
    assert franchise_ok({"id": 5}, FakeTmdb(), ex())


def test_anime_lane_rule():
    assert lane_of("tv", [16, 18], "ja") == "anime_tv"
    assert lane_of("tv", [16], "zh") == "anime_tv"       # donghua live in the Anime library
    assert lane_of("tv", [16], "en") == "tv"             # Arcane etc.
    assert lane_of("movie", [18], "ja") == "movie"       # Japanese live action
    assert lane_of("movie", [18], "ko", {210024}) == "anime_movie"


def sc(tid, score, genres, seeds):
    c = Candidate(tid, "movie", "movie", str(tid), 2020, [], "en", 7, 100, 1, False, seeds=seeds)
    return Scored(c=c, details={}, features={}, score=score, reason="", genres=genres)


def test_select_spreads_across_seeds_and_genres():
    ranked = [sc(1, 0.80, ["Sci-Fi"], {10: 1}), sc(2, 0.79, ["Sci-Fi"], {10: 1}),
              sc(3, 0.70, ["Comedy"], {20: 1})]
    assert [p.c.tmdb_id for p in select(ranked, 2, 0.3)] == [1, 3]
    assert [p.c.tmdb_id for p in select(ranked, 2, 0.0)] == [1, 2]


class SearchTmdb:
    def search(self, mt, q, year=None):
        return [{"id": 7, "title": "Moon", "release_date": "2009-06-12"},
                {"id": 8, "title": "Moon", "release_date": "1999-01-01"}]


def test_llm_resolve_requires_title_and_year():
    src = LlmSource.__new__(LlmSource)
    src.tmdb = SearchTmdb()
    assert src.resolve("movie", "Moon", 2009)["id"] == 7
    assert src.resolve("movie", "Moon", 2010)["id"] == 7      # +-1 year
    assert src.resolve("movie", "Moon", 2005) is None
    assert src.resolve("movie", "Sun", 2009) is None
    assert src.resolve("movie", "Moon", "unknown") is None


def test_anticipated_sequel():
    from types import SimpleNamespace
    from recommender.score import anticipated_sequel
    f = SimpleNamespace(anticipated_days_before=30, anticipated_min_watchers=3)
    d = {"id": 3, "belongs_to_collection": {"id": 99}, "release_date": "2026-12-15"}
    watched_by = lambda n: Exclusions(set(), set(), set(), set(), {("movie", 1): n})
    assert anticipated_sequel(d, FakeTmdb(), watched_by(3), TODAY, f)            # 16 days out, 3 watchers
    assert not anticipated_sequel(d, FakeTmdb(), watched_by(2), TODAY, f)        # not enough interest
    assert not anticipated_sequel(d, FakeTmdb(), watched_by(5), dt.date(2026, 10, 1), f)  # too early


def test_next_run_is_next_monday_10am(chicago_tz):
    import datetime as dt
    from types import SimpleNamespace
    from recommender.cli import _next_run
    cfg = SimpleNamespace(schedule=SimpleNamespace(weekday=0, time="10:00"))
    tz = dt.timezone(dt.timedelta(hours=-6))
    assert _next_run(cfg, dt.datetime(2026, 11, 29, 12, 0, tzinfo=tz)) == dt.datetime(2026, 11, 30, 10, 0, tzinfo=tz)  # Sun -> Mon
    assert _next_run(cfg, dt.datetime(2026, 11, 30, 10, 0, tzinfo=tz)) == dt.datetime(2026, 12, 7, 10, 0, tzinfo=tz)   # at slot -> next week
    assert _next_run(cfg, dt.datetime(2026, 11, 30, 9, 59, tzinfo=tz)) == dt.datetime(2026, 11, 30, 10, 0, tzinfo=tz)
