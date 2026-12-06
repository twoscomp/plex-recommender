"""resurface T5: quality filters shared with resurfacing, and LaneResult.norms. The golden cycle is the guard."""

from types import SimpleNamespace

import pytest
from cycle_fixture import TODAY, FakeTmdb, llm_suggestions, recommended, snapshot
from test_pipeline_golden import FakeLlm, RecDB, cfg

from recommender import score
from recommender.pipeline import run_cycle
from recommender.score import Exclusions, keyword_drop, quality_drop_cheap, runtime_drop, score_lane


def cand(**kw):
    base = dict(media_type="movie", tmdb_id=1, genre_ids=[18], vote_count=5000, vote_average=7.5, adult=False)
    return SimpleNamespace(**{**base, **kw})


@pytest.mark.parametrize("kw,lane,want", [
    ({}, "movie", None),
    ({"genre_ids": [10763]}, "movie", "excluded_genre"),
    ({"genre_ids": [10763], "vote_count": 1}, "movie", "excluded_genre"),          # genre is checked first
    ({"vote_count": 1}, "movie", "too_few_votes"),
    ({"vote_count": 1, "vote_average": 1.0}, "movie", "too_few_votes"),            # votes before rating
    ({"vote_average": 4.0}, "movie", "low_rating"),
])
def test_quality_drop_helpers_same_order_as_score_lane(kw, lane, want):
    assert quality_drop_cheap(cand(**kw), lane, cfg()) == want


def test_detail_helpers():
    c = cfg()
    assert keyword_drop({"keywords": {"keywords": [{"id": c.filters.exclude_keywords[0]}]}}, c) == "excluded_keyword"
    assert keyword_drop({"keywords": {"keywords": []}}, c) is None
    assert runtime_drop({"runtime": c.filters.min_runtime_movie - 1}, c) == "short"
    assert runtime_drop({"runtime": None}, c) is None


def test_lane_result_norms_equal_score_lane_norms():
    res = run_cycle(cfg(), snapshot(), FakeTmdb(), RecDB(recommended()), FakeLlm(llm_suggestions()), today=TODAY)
    for r in res:
        assert r.norms and {"m", "top_aff", "top_votes", "top_breadth", "sat"} <= set(r.norms)
        # re-scoring a lane's ranked titles with its norms reproduces their scores exactly
        for s in r.ranked[:5]:
            again = score._score(s.c, s.details, r.norms, r.profile, cfg(), TODAY)
            assert again.score == pytest.approx(s.score)
