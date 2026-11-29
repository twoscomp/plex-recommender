from recommender.db import DB
from recommender.ids import Resolver


class FakeProvider:
    def __init__(self, meta):
        self.meta, self.calls = meta, 0

    def metadata(self, guid):
        self.calls += 1
        return self.meta.get(guid)


class FakeTmdb:
    def find_by_tvdb(self, tvdb):
        return {"tv_results": [{"id": 900}]} if tvdb == "555" else {}

    def find_by_imdb(self, imdb):
        return {"movie_results": [{"id": 800}]} if imdb == "tt1" else {}


def movie_play(**kw):
    return {"media_type": "movie", "rating_key": 1, "guid": "plex://movie/m1", "title": "X", "year": 2020, **kw}


def ep_play(**kw):
    return {"media_type": "episode", "rating_key": 10, "grandparent_rating_key": 7,
            "guid": "plex://episode/e1", "grandparent_title": "Show", "year": 2024, **kw}


def resolver(meta=None, library=None, arr=None):
    return Resolver(DB(":memory:"), FakeProvider(meta or {}), FakeTmdb(), library or {}, arr or {})


def test_library_hit_wins():
    r = resolver(library={"1": {"tmdb": "42"}})
    assert r.resolve_play(movie_play()).tmdb_id == 42


def test_deleted_movie_via_provider_and_cached():
    r = resolver(meta={"plex://movie/m1": {"Guid": [{"id": "tmdb://77"}]}})
    assert r.resolve_play(movie_play()).tmdb_id == 77
    assert r.resolve_play(movie_play()).tmdb_id == 77
    assert r.provider.calls == 1


def test_deleted_episode_resolves_show_through_grandparent():
    r = resolver(meta={
        "plex://episode/e1": {"grandparentGuid": "plex://show/s1"},
        "plex://show/s1": {"Guid": [{"id": "tvdb://555"}]},
    })
    res = r.resolve_play(ep_play())
    assert (res.tmdb_id, res.media_type, res.source) == (900, "tv", "plex-provider+tvdb")


def test_imdb_only_movie():
    r = resolver(meta={"plex://movie/m1": {"Guid": [{"id": "imdb://tt1"}]}})
    assert r.resolve_play(movie_play()).tmdb_id == 800


def test_legacy_agent_guid():
    r = resolver()
    res = r.resolve_play(movie_play(guid="com.plexapp.agents.themoviedb://123?lang=en"))
    assert res.tmdb_id == 123


def test_arr_title_fallback_needs_exact_year():
    r = resolver(arr={("movie", "x", 2020): 5})
    assert r.resolve_play(movie_play()).tmdb_id == 5
    assert resolver(arr={("movie", "x", 2019): 5}).resolve_play(movie_play()) is None


def test_unresolved_is_cached_as_none():
    r = resolver()
    assert r.resolve_play(movie_play()) is None
    assert r.resolve_play(movie_play()) is None
    assert r.provider.calls == 1
