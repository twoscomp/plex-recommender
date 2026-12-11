"""ask-discuss test data: a small TMDB catalog for FakeTmdb. The three "Broken Eyes" films use public TMDB fields
only (titles, dates, genres, runtimes, shortened overviews, the director's public credit); everything else is
synthetic. Shared by the discuss tests. No network."""

from __future__ import annotations

import copy

DOC_OVERVIEW = ("What starts out as an attempt to hang onto her lifelong passion turns into a harrowing investigation "
                "into a multibillion industry and the discovery of an underground network of thousands of patients "
                "permanently scarred by Lasik, the so-called “safest elective surgery on the market.”")

CATALOG = {
    "movie": [
        {"id": 1268062, "title": "Broken Eyes", "original_title": "Broken Eyes", "release_date": "2024-04-14",
         "popularity": 1.2, "genre_ids": [99], "genres": [{"id": 99, "name": "Documentary"}], "runtime": 78,
         "status": "Released", "overview": DOC_OVERVIEW, "production_countries": [{"iso_3166_1": "US"}],
         "credits": {"cast": [{"name": "Dana Conroy", "order": 0}],
                     "crew": [{"name": "Dana Conroy", "job": "Director"}, {"name": "Mike Scholtz", "job": "Editor"}]},
         "keywords": {"keywords": [{"name": "loss of eyesight"}]},
         "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": [{"certification": ""}]}]}},
        {"id": 1197845, "title": "Broken Eyes", "original_title": "Broken Eyes", "release_date": "2023-10-07",
         "popularity": 2.5, "genre_ids": [18], "genres": [{"id": 18, "name": "Drama"}], "runtime": 114,
         "status": "Released", "overview": "A former nurse who lost her sight has gained the ability to see and speak "
                                           "to ghosts.", "production_countries": [{"iso_3166_1": "KR"}],
         "credits": {"cast": [], "crew": []}, "keywords": {"keywords": [{"name": "ghost"}]}},
        {"id": 1451984, "title": "Broken Eyes", "original_title": "Arrancar los ojos", "release_date": "2023-11-17",
         "popularity": 0.6, "genre_ids": [], "genres": [], "runtime": 30, "status": "Released",
         "overview": "A project that proposes a constellation of works around the gaze and its political dimension.",
         "production_countries": [{"iso_3166_1": "AR"}], "credits": {"cast": [], "crew": []},
         "keywords": {"keywords": []}},
        {"id": 7001, "title": "Paper Lanterns", "release_date": "2019-04-12", "popularity": 9.0, "genre_ids": [18],
         "genres": [{"id": 18, "name": "Drama"}], "runtime": 101, "status": "Released",
         "overview": "Two sisters run a lantern shop. " + "Long text. " * 80,
         "belongs_to_collection": {"id": 500, "name": "Lantern Collection"}, "production_countries": [],
         "credits": {"cast": [{"name": "Ana Example", "order": 1}, {"name": "Ben Example", "order": 0},
                              {"name": "Cy Example", "order": 2}, {"name": "Di Example", "order": 3}],
                     "crew": [{"name": "Rhea Director", "job": "Director"}]},
         "keywords": {"keywords": [{"name": f"k{i}"} for i in range(12)]},
         "release_dates": {"results": [{"iso_3166_1": "GB", "release_dates": [{"certification": "12A"}]},
                                       {"iso_3166_1": "US", "release_dates": [{"certification": ""},
                                                                              {"certification": "PG-13"}]}]}},
        {"id": 7002, "title": "Paper Lanterns II", "release_date": "2022-06-01", "popularity": 5.0, "genre_ids": [18],
         "genres": [], "status": "Released", "overview": "The shop again."},
        {"id": 7003, "title": "Paper Lanterns: Origins", "release_date": "2027-02-01", "popularity": 4.0,
         "genre_ids": [18], "genres": [], "status": "Post Production", "overview": "Before the shop."},
        {"id": 7999, "title": "Velvet Afterhours", "release_date": "2010-01-01", "popularity": 50.0, "adult": True,
         "genre_ids": [], "overview": "x"},
    ],
    "tv": [
        {"id": 8001, "name": "Harbour Watch", "original_name": "Harbour Watch", "first_air_date": "2021-03-01",
         "popularity": 7.0, "genre_ids": [80], "genres": [{"id": 80, "name": "Crime"}], "episode_run_time": [0, 48],
         "number_of_seasons": 3, "status": "Ended", "overview": "Dock workers solve crimes.",
         "origin_country": ["GB"], "created_by": [{"name": "Kit Creator"}],
         "credits": {"cast": [{"name": "Lee Example", "order": 0}], "crew": []},
         "keywords": {"results": [{"name": "harbour"}]},
         "content_ratings": {"results": [{"iso_3166_1": "US", "rating": "TV-14"}]}},
    ],
    "collection": [
        {"id": 500, "name": "Lantern Collection", "parts": [7002, 7001, 7003]},
    ],
    "person": [
        {"id": 3001, "name": "Rhea Director", "known_for_department": "Directing",
         "cast": [{"id": 8001, "media_type": "tv", "name": "Harbour Watch", "first_air_date": "2021-03-01",
                   "popularity": 7.0, "character": "Narrator"}],
         "crew": [{"id": 7001, "media_type": "movie", "title": "Paper Lanterns", "release_date": "2019-04-12",
                   "popularity": 9.0, "job": "Director"},
                  {"id": 7001, "media_type": "movie", "title": "Paper Lanterns", "release_date": "2019-04-12",
                   "popularity": 9.0, "job": "Writer"},
                  {"id": 7999, "media_type": "movie", "title": "Velvet Afterhours", "release_date": "2010-01-01",
                   "popularity": 50.0, "adult": True, "job": "Director"},
                  {"id": 1, "media_type": "person", "popularity": 99.0, "job": "x"}]},
        {"id": 3002, "name": "Rhea Directorson", "known_for_department": "Acting", "cast": [], "crew": []},
    ],
}


def catalog() -> dict:
    return copy.deepcopy(CATALOG)
