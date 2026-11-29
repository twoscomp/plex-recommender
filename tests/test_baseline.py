from recommender.baseline import watch_rate
from recommender.db import DB

DAY = 86400
NOW = 1_000 * DAY


class FakeRadarr:
    def __init__(self, imports):
        self.imports = imports

    def movie_history(self, movie_id):
        d = self.imports.get(movie_id)
        return [{"eventType": "downloadFolderImported", "date": d}] if d else []


def iso(ts):
    import datetime as dt
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat()


def test_window_and_ever():
    movies = [
        {"id": 1, "tmdb_id": 11},  # imported 100d ago, watched 10d after import -> converted
        {"id": 2, "tmdb_id": 22},  # imported 100d ago, watched 90d after -> ever only
        {"id": 3, "tmdb_id": 33},  # imported 100d ago, never watched
        {"id": 4, "tmdb_id": 44},  # imported 10d ago -> not resolved yet
    ]
    imports = {i: iso(NOW - 100 * DAY) for i in (1, 2, 3)} | {4: iso(NOW - 10 * DAY)}
    plays = [
        {"media_type": "movie", "tmdb_id": 11, "percent_complete": 90, "date": NOW - 90 * DAY, "user": "a"},
        {"media_type": "movie", "tmdb_id": 22, "percent_complete": 60, "date": NOW - 10 * DAY, "user": "a"},
        {"media_type": "movie", "tmdb_id": 33, "percent_complete": 20, "date": NOW - 50 * DAY, "user": "b"},
    ]
    r = watch_rate(movies, plays, FakeRadarr(imports), DB(":memory:"), 60, now=NOW)
    assert (r["resolved"], r["converted_in_window"], r["converted_ever"]) == (3, 1, 2)
