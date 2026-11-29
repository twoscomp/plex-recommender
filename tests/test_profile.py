import pytest

from recommender.profile import _cap_shares, build_profiles, episodes_aired, genres_of

DAY = 86400
NOW = 2_000_000_000


class FakeTmdb:
    def __init__(self, d):
        self.d = d

    def details(self, mt, tid):
        return self.d.get((mt, tid), {})


def test_cap_shares_limits_heavy_users():
    raw = {"heavy": 100.0} | {f"u{i}": 1.0 for i in range(9)}
    s = _cap_shares(raw, 0.15)
    assert s["heavy"] == pytest.approx(0.15)
    assert sum(s.values()) == pytest.approx(1.0)
    assert max(v for k, v in s.items() if k != "heavy") <= 0.15


def test_tv_genres_fold_onto_movie_genres():
    assert genres_of({"genres": [{"id": 10765}, {"id": 18}]}) == [878, 14, 18]


def test_episodes_aired_ignores_unaired():
    d = {"status": "Returning Series", "number_of_episodes": 20,
         "last_episode_to_air": {"season_number": 2, "episode_number": 3},
         "seasons": [{"season_number": 0, "episode_count": 5}, {"season_number": 1, "episode_count": 10},
                     {"season_number": 2, "episode_count": 10}]}
    assert episodes_aired(d) == 13


def snap(plays, requests=()):
    return {"collected_at": "2033-05-18T03:33:20+00:00", "plays": plays, "requests": list(requests),
            "library": {}}


def play(user, mt, tid, pct=100, date=NOW, role="movies", ep=None):
    return {"user": user, "media_type": mt, "tmdb_id": tid, "percent_complete": pct, "date": date,
            "role": role, "episode_key": ep}


DET = {
    ("movie", 1): {"title": "Scifi", "genres": [{"id": 878}], "original_language": "en", "release_date": "2020-01-01"},
    ("movie", 2): {"title": "Kdrama", "genres": [{"id": 18}], "original_language": "ko", "release_date": "2010-01-01"},
    ("movie", 3): {"title": "Anime", "genres": [{"id": 16}], "original_language": "ja", "release_date": "2021-01-01"},
}


def test_profile_is_deterministic_splits_lanes_and_ignores_abandoned():
    plays = [play("a", "movie", 1), play("b", "movie", 2), play("b", "movie", 3),
             play("c", "movie", 2, pct=20)]  # abandoned: no signal
    p1 = build_profiles(snap(plays), FakeTmdb(DET), now=NOW)
    p2 = build_profiles(snap(plays), FakeTmdb(DET), now=NOW)
    assert {k: v.to_dict() for k, v in p1.items()} == {k: v.to_dict() for k, v in p2.items()}
    movie, anime = p1["movie"], p1["anime_movie"]
    assert {s.tmdb_id for s in movie.seeds} == {1, 2}
    assert [s.tmdb_id for s in anime.seeds] == [3]      # anime goes to its own lane
    assert movie.users_counted == 2
    assert movie.genres == {"Drama": 0.5, "Science Fiction": 0.5}
    assert movie.asian_affinity == 0.5


def test_recency_decay_shifts_weight():
    plays = [play("a", "movie", 1, date=NOW), play("a", "movie", 2, date=NOW - 240 * DAY)]
    p = build_profiles(snap(plays), FakeTmdb(DET), now=NOW, half_life_days=120)["movie"]
    assert p.genres["Science Fiction"] == pytest.approx(0.8, abs=1e-3)  # 1 vs 0.25
