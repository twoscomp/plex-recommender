"""resurface T7: scoring, rotation, choice, reason. Pure; the cycle fixture supplies real lane results."""

import copy
import datetime as dt
import pickle
from types import SimpleNamespace

import pytest
from cycle_fixture import TODAY, FakeTmdb, llm_suggestions, recommended, snapshot
from test_pipeline_golden import FakeLlm, RecDB, capture
from test_pipeline_golden import cfg as gcfg

from recommender import resurface as rz
from recommender.pipeline import run_cycle
from recommender.resurface import Eligible, Pool, choose, score_pool
from recommender.score import _score

ROT = ["movie", "tv", "movie", "anime_tv", "movie", "tv", "anime_movie"]


@pytest.fixture(scope="module")
def lanes():
    return run_cycle(gcfg(), snapshot(), FakeTmdb(), RecDB(recommended()), FakeLlm(llm_suggestions()), today=TODAY)


def elig(lane, tid, mt=None, coll=None):
    mt = mt or ("movie" if lane in ("movie", "anime_movie") else "tv")
    d = FakeTmdb().details(mt, tid) or {}
    if coll is not None:
        d = {**d, "belongs_to_collection": {"id": coll}}
    return Eligible(lane=lane, media_type=mt, tmdb_id=tid, title=f"T{tid}", year=2010, rating_keys=[str(tid)],
                    added_at=1.0, arr_id=tid, source="other", details=d)


def scored(score, key, coll=None):
    return SimpleNamespace(score=score, c=SimpleNamespace(key=key), details={"belongs_to_collection": {"id": coll}} if coll else {})


def ranked_world(**per_lane):
    """lane -> list of (Eligible, Scored) with descending scores."""
    out = {}
    for lane, ids in per_lane.items():
        out[lane] = [(elig(lane, t), scored(1 - i / 100, ("movie" if lane.endswith("movie") or lane == "movie" else "tv", t)))
                     for i, t in enumerate(ids)]
    return out


# --- scoring ---------------------------------------------------------------------------------------------
def test_scored_with_lane_norms(lanes):
    movie = next(l for l in lanes if l.lane == "movie")
    tid = next(c.tmdb_id for c in movie.all_candidates if c.drop_reason == "already_have") \
        if any(c.drop_reason == "already_have" for c in movie.all_candidates) else 1003
    e = elig("movie", tid)
    out = score_pool(Pool(None, by_lane={"movie": [e]}), lanes, FakeTmdb(), gcfg(), TODAY)
    (got_e, s), = out["movie"]
    assert s.score == pytest.approx(_score(s.c, e.details, movie.norms, movie.profile, gcfg(), TODAY).score)
    assert s.c.sources == {"resurface"} and s.reason


def test_forward_edges_from_pool_copy(lanes):
    movie = next(l for l in lanes if l.lane == "movie")
    orig = next(c for c in movie.all_candidates if c.seeds_fwd)
    out = score_pool(Pool(None, by_lane={"movie": [elig("movie", orig.tmdb_id)]}), lanes, FakeTmdb(), gcfg(), TODAY)
    s = out["movie"][0][1]
    assert set(orig.seeds_fwd) <= set(s.c.seeds_fwd) and s.c is not orig


def test_no_lane_result_mutation(lanes):
    before = pickle.dumps([(l.lane, l.picks, l.ranked, l.all_candidates, l.norms) for l in lanes])
    movie = next(l for l in lanes if l.lane == "movie")
    pool = Pool(None, by_lane={"movie": [elig("movie", c.tmdb_id) for c in movie.all_candidates[:8]]})
    score_pool(pool, lanes, FakeTmdb(), gcfg(), TODAY)
    assert pickle.dumps([(l.lane, l.picks, l.ranked, l.all_candidates, l.norms) for l in lanes]) == before


def test_ties_by_tmdb_id(lanes, monkeypatch):
    monkeypatch.setattr(rz, "_score", lambda c, d, n, p, cfg, today: SimpleNamespace(
        score=0.5, reason="r", main_genre="Drama", rank=None, c=c, features={}, genres=[]))
    out = score_pool(Pool(None, by_lane={"movie": [elig("movie", 1010), elig("movie", 1002)]}), lanes, FakeTmdb(),
                     gcfg(), TODAY)
    assert [e.tmdb_id for e, _ in out["movie"]] == [1002, 1010]


def test_lane_not_configured_is_empty(lanes):
    out = score_pool(Pool(None, by_lane={"documentary": [elig("movie", 1002)]}), lanes, FakeTmdb(), gcfg(), TODAY)
    assert out["documentary"] == []


def test_seed_reason_same_template(lanes):
    movie = next(l for l in lanes if l.lane == "movie")
    orig = next(c for c in movie.all_candidates if c.seeds)
    s = score_pool(Pool(None, by_lane={"movie": [elig("movie", orig.tmdb_id)]}), lanes, FakeTmdb(), gcfg(), TODAY)["movie"][0][1]
    assert s.reason.startswith("Because ")


def test_fallback_quality_line_never_empty(lanes, monkeypatch):
    movie = next(l for l in lanes if l.lane == "movie")
    real = rz._score

    def no_reason(*a):
        s = real(*a)
        s.reason = ""
        return s
    monkeypatch.setattr(rz, "_score", no_reason)
    e = elig("movie", 1002)
    s = score_pool(Pool(None, by_lane={"movie": [e]}), lanes, FakeTmdb(), gcfg(), TODAY)["movie"][0][1]
    assert s.reason.startswith("Highly rated") and s.reason.endswith("s")              # "... from the 2010s"
    for bad in ("unwatched", "nobody", "still", "sitting", "haven't", "no one", "trending", "new"):
        assert bad not in s.reason.lower()


# --- rotation and choice ---------------------------------------------------------------------------------
def test_rotation_3_2_1_1_over_7():
    r = ranked_world(movie=[1, 2, 3, 4, 5, 6, 7, 8], tv=[11, 12, 13], anime_tv=[21, 22], anime_movie=[31, 32])
    start, got = 0, []
    for _ in range(7):
        ch, start = choose(r, ROT, start, 1, [])
        got.append(ch[0].eligible.lane)
        r = {l: [p for p in items if p[0].tmdb_id != ch[0].eligible.tmdb_id] for l, items in r.items()}
    assert got == ROT and start == 0


def test_empty_library_skips_and_continues():
    r = ranked_world(movie=[1, 2], tv=[], anime_tv=[21], anime_movie=[])
    ch, nxt = choose(r, ROT, 1, 1, [])                         # tv's turn, but tv is empty
    assert ch[0].eligible.lane == "movie" and ch[0].lane_wanted == "tv" and ch[0].cycle_pos == 2 and nxt == 3


def test_not_same_title_or_tmdb_collection_as_new_pick():
    r = ranked_world(movie=[1, 2, 3])
    r["movie"][1] = (elig("movie", 2, coll=77), r["movie"][1][1])
    new = [scored(0.9, ("movie", 1)), scored(0.8, ("movie", 9), coll=77)]
    ch, _ = choose(r, ROT, 0, 1, new)
    assert ch[0].eligible.tmdb_id == 3


def test_per_week_2_two_positions():
    r = ranked_world(movie=[1, 2], tv=[11], anime_tv=[21], anime_movie=[31])
    ch, nxt = choose(r, ROT, 0, 2, [])
    assert [(c.eligible.lane, c.cycle_pos) for c in ch] == [("movie", 0), ("tv", 1)] and nxt == 2


def test_none_eligible_returns_start():
    ch, nxt = choose(ranked_world(movie=[], tv=[]), ROT, 4, 1, [])
    assert ch == [] and nxt == 4


def test_select_none_eligible_reports_counts(lanes):
    from resurface_world import SECTIONS, ctx, world
    s = world()
    for r in s["radarr"]:
        r["has_file"] = False
    for r in s["sonarr"]:
        r["s1_files"] = 0
    from resurface_world import DictTmdb
    o = rz.select(s, ctx(), lanes, DictTmdb(), gcfg(), TODAY, start=3, sections=SECTIONS)
    assert (o.outcome, o.cycle_start, o.cycle_next, o.choices) == ("none", 3, 3, [])
    text = "\n".join(rz.render_section(o, enabled=True))
    assert "no library had an eligible title" in text and "no_file 5" in text


def test_select_outcome_rows_and_render(lanes):
    from resurface_world import SECTIONS, DictTmdb, ctx, world
    o = rz.select(world(), ctx(), lanes, DictTmdb(), gcfg(), TODAY, start=0, sections=SECTIONS)
    assert o.outcome == "chosen" and o.choices[0].eligible.lane == "movie" and o.cycle_next == 1
    assert sum(r.outcome == "chosen" for r in o.candidates) == 1 and len(o.candidates) == 8
    assert {r.lane for r in o.candidates} == {"movie", "tv", "anime_tv", "anime_movie"}
    shadow = "\n".join(rz.render_section(o, enabled=False))
    assert "switch off: would have resurfaced" in shadow and "Movies: 5 eligible of 5" in shadow
    live = "\n".join(rz.render_section(o, enabled=True, marked=True))
    assert "would have" not in live and "source " in live


@pytest.mark.parametrize("why", ["inputs_missing", "kids_unknown", "blocks_unknown"])
def test_select_fail_closed_outcomes(lanes, why):
    from resurface_world import SECTIONS, ctx, world
    s = world()
    kw = {}
    if why == "inputs_missing":
        s["resurface_inputs_error"] = "X"
    elif why == "kids_unknown":
        s["kids"] = None
    else:
        kw["blocks"] = None
    o = rz.select(s, ctx(**kw), lanes, FakeTmdb(), gcfg(), TODAY, start=2, sections=SECTIONS)
    assert (o.outcome, o.cycle_next, o.choices) == (why, 2, [])
    assert why.replace("_", " ") in "\n".join(rz.render_section(o, enabled=True))


def test_cycle_identical_on_off_matches_golden(lanes):
    """R-S4: selecting a resurfaced title after the cycle leaves the cycle's captures exactly as golden.json."""
    import json
    from cycle_fixture import HERE
    from resurface_world import SECTIONS, DictTmdb, ctx, world
    o = rz.select(world(), ctx(), lanes, DictTmdb(), gcfg(), TODAY, start=0, sections=SECTIONS)
    assert o.outcome == "chosen"
    assert capture(lanes) == json.loads((HERE / "golden.json").read_text())
