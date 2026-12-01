"""T11 golden test: the cycle's picks on a synthetic world, captured BEFORE the lineage refactor.

`golden.json` was written by the pre-refactor pipeline (see the commit that added it). Any change to
picks, scores, reasons, ranking or drop counts on this fixture fails here: lineage capture must be
observation only.
"""

import json

from cycle_fixture import HERE, TODAY, FakeTmdb, llm_suggestions, recommended, snapshot

from recommender.config import Config
from recommender.pipeline import run_cycle

GOLDEN = HERE / "golden.json"


class FakeLlm:
    def __init__(self, s):
        self.s = s

    def suggestions(self, lane, profile):
        return list(self.s.get(lane, [])), {"lane": lane}


class RecDB:
    def __init__(self, keys):
        self.keys = keys

    def recommended_keys(self):
        return set(self.keys)


def cfg():
    return Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})


def capture(results) -> dict:
    out = {}
    for r in results:
        out[r.lane] = {
            "candidates": r.candidates,
            "drops": dict(sorted(r.drops.items())),
            "seeds": [[s.tmdb_id, s.rank_score] for s in r.profile.seeds],
            "picks": [[p.c.tmdb_id, p.score, p.reason, p.new_release, p.features] for p in r.picks],
            "ranked": [[s.c.tmdb_id, s.score] for s in r.ranked],
        }
    return out


def run_old_style():
    """The call shape the engine uses today (llm object, recommended keys from the DB)."""
    return run_cycle(cfg(), snapshot(), FakeTmdb(), RecDB(recommended()), FakeLlm(llm_suggestions()), today=TODAY)


def test_picks_unchanged():
    assert capture(run_old_style()) == json.loads(GOLDEN.read_text())


if __name__ == "__main__":                      # regenerate (only ever from pre-refactor code)
    GOLDEN.write_text(json.dumps(capture(run_old_style()), indent=1, sort_keys=True))


# --- T11: lineage capture -------------------------------------------------------------------------
def _run(**kw):
    return run_cycle(cfg(), snapshot(), FakeTmdb(), RecDB(recommended()), FakeLlm(llm_suggestions()), today=TODAY, **kw)


def test_explicit_inputs_give_the_same_picks():
    """A replay passes the run's own inputs instead of reading live state (DB, LLM)."""
    class NoDb:
        def recommended_keys(self):
            raise AssertionError("must not read live state")

    res = run_cycle(cfg(), snapshot(), FakeTmdb(), NoDb(), None, today=TODAY,
                    recommended=recommended(), llm_suggestions=llm_suggestions())
    assert capture(res) == json.loads(GOLDEN.read_text())
    assert all(r.suggestions == llm_suggestions()[r.lane] for r in res)


def test_forward_reverse_seed_weights():
    res = _run()
    fwd = rev = 0
    for r in res:
        seed_ids = {s.tmdb_id for s in r.profile.seeds}
        for c in r.all_candidates:
            assert set(c.seeds_fwd) | set(c.seeds_rev) == set(c.seeds)
            for k, v in c.seeds.items():                       # the combined weight is the sum of both
                assert abs(c.seeds_fwd.get(k, 0) + c.seeds_rev.get(k, 0) - v) < 1e-12
            assert set(c.seeds) <= seed_ids
            if c.seeds_fwd:
                assert "seed_recs" in c.sources                # forward edges come from seed recommendations
            fwd += bool(c.seeds_fwd)
            rev += bool(c.seeds_rev)
        # reverse edges are only computed for survivors of the filters
        assert all(not c.seeds_rev for c in r.all_candidates if c.drop_reason)
    assert fwd and rev                                          # both directions occur on the fixture


def test_all_candidates_have_outcome_and_drop_reason():
    for r in _run():
        outcomes = r.outcomes()
        assert len(outcomes) == len(r.all_candidates) == r.candidates   # no pool cap hit on this fixture
        by = {"picked": [], "ranked": [], "dropped": []}
        for c, outcome, s in outcomes:
            by[outcome].append((c, s))
            assert (outcome == "dropped") == (c.drop_reason is not None)
            assert (s is None) == (outcome == "dropped")
        assert len(by["picked"]) == len(r.picks) and len(by["ranked"]) == len(r.ranked) - len(r.picks)
        reasons = {}
        for c, _ in by["dropped"]:
            reasons[c.drop_reason] = reasons.get(c.drop_reason, 0) + 1
        assert reasons == r.drops                             # the counter is derived from the same drops
        assert [s.rank for s in r.ranked] == list(range(1, len(r.ranked) + 1))
        assert [p.pick_rank for p in r.picks] == list(range(1, len(r.picks) + 1))
        for p in r.picks:
            assert p.slot in ("new_release", "mmr") and p.mmr_penalty >= 0
            if p.slot == "new_release":
                assert p.new_release and p.mmr_penalty == 0
        assert all(s.main_genre is None or isinstance(s.main_genre, str) for s in r.ranked)
        assert any(s.main_genre for s in r.ranked)


def test_pool_cap_overflow_is_accounted_for():
    c = cfg()
    c.discover.max_candidates_per_lane = 40
    res = run_cycle(c, snapshot(), FakeTmdb(), RecDB(recommended()), FakeLlm(llm_suggestions()), today=TODAY)
    movie = next(r for r in res if r.lane == "movie")
    capped = [x for x in movie.all_candidates if x.drop_reason == "pool_cap"]
    assert movie.candidates == 40 and capped and len(movie.all_candidates) == 40 + len(capped)
    assert all(o == "dropped" for x, o, _ in movie.outcomes() if x.drop_reason == "pool_cap")
    assert len({x.key for x in movie.all_candidates}) == len(movie.all_candidates)    # no double counting


def test_seed_users_engagement_finished():
    snap = snapshot()
    ids = {p["user"]: p["user_id"] for p in snap["plays"]}
    res = _run()
    seen_owner_rated = False
    for r in res:
        for s in r.profile.seeds:
            assert s.viewers or s.engagers == 0
            names = [v.user_name for v in s.viewers]
            assert "__owner_rating__" not in names             # never a name in reasons
            assert len(names) == len(set(names)) == s.engagers  # one entry per real viewer
            assert sum(v.finished for v in s.viewers) == s.finishers
            for v in s.viewers:
                assert v.engagement > 0
                assert v.plex_user_id == ids.get(v.user_name)  # from plays (None for request-only names)
            assert [v.engagement for v in s.viewers] == sorted((v.engagement for v in s.viewers), reverse=True)
    for it in snap["library"]["movies"]:
        if it.get("user_rating"):
            seen_owner_rated = True
    assert seen_owner_rated                                     # the fixture does exercise owner ratings


# --- T11 tester additions -------------------------------------------------------------------------
def test_drop_reasons_on_sites_the_fixture_never_reaches():
    """The golden fixture hits 10 of the 17 drop sites; the rest are checked directly, each one both
    counted and stamped on the candidate."""
    import datetime as dt
    import json as _json

    from recommender.discover import Candidate
    from recommender.score import Exclusions, score_lane

    profile = _run()[0].profile
    anime_kw = {"keywords": {"keywords": [{"id": 210024}]}}
    coll = {"belongs_to_collection": {"id": 99}}
    movie = {"genres": [{"id": 18}], "original_language": "en", "runtime": 100, "release_date": "2020-01-01"}
    details = {
        1: {},                                                   # tmdb_missing
        2: movie | {"adult": True},                              # adult (from details)
        3: movie | {"original_language": "ko"} | {"keywords": anime_kw["keywords"]},   # lane_mismatch
        4: movie | {"keywords": {"keywords": [{"id": 9716}]}},   # excluded_keyword
        5: movie | coll | {"id": 5},                             # mid_franchise (part 2 of 2, nobody has part 1)
        6: movie | {"runtime": 30},                              # short
        7: movie | {"release_date": "2099-01-01"},               # not_released
    }

    class T:
        def details(self, mt, tid):
            return details[tid]

        def cached(self, path, *a, **k):
            return {"parts": [{"id": 50, "release_date": "2010-01-01"}, {"id": 5, "release_date": "2015-01-01"}]}

        def recommendations(self, *a, **k):
            return []

    def cand(tid, genres=(18,)):
        return Candidate(tid, "movie", "movie", f"t{tid}", 2020, list(genres), "en", 8.0, 5000, 1.0, False)

    cands = [cand(1), cand(2), cand(3), cand(4), cand(5), cand(6), cand(7), cand(8, genres=(10763,))]
    ex = Exclusions(set(), set(), set(), set())
    ranked, drops = score_lane("movie", cands, profile, T(), ex, cfg(), dt.date(2026, 11, 29))
    want = {1: "tmdb_missing", 2: "adult", 3: "lane_mismatch", 4: "excluded_keyword", 5: "mid_franchise",
            6: "short", 7: "not_released", 8: "excluded_genre"}
    assert not ranked
    assert {c.tmdb_id: c.drop_reason for c in cands} == want
    assert dict(drops) == {v: 1 for v in want.values()}

    # a TV candidate: no tvdb id, and a tvdb id the server already has
    tv = {"genres": [{"id": 18}], "original_language": "en",
          "seasons": [{"season_number": 1, "episode_count": 5}],
          "last_episode_to_air": {"season_number": 1, "episode_number": 5}}
    tvd = {10: tv, 11: tv | {"external_ids": {"tvdb_id": 777}}}

    class TT(T):
        def details(self, mt, tid):
            return tvd[tid]

    tvc = [Candidate(t, "tv", "tv", f"t{t}", 2020, [18], "en", 8.0, 5000, 1.0, False) for t in (10, 11)]
    _, d2 = score_lane("tv", tvc, profile, TT(), Exclusions(set(), {777}, set(), set()), cfg(), dt.date(2026, 11, 29))
    assert [c.drop_reason for c in tvc] == ["no_tvdb_id", "already_have"] and dict(d2) == {"no_tvdb_id": 1, "already_have": 1}
    _json.dumps(want)


def test_reserved_new_release_slot_beats_higher_ranked_titles():
    """Decision check around select(): on anime_movie the only new release sits at rank 4; with a
    reserved slot it must be pick 1 (slot new_release, no MMR penalty), without it the rank-1 title wins."""
    on, off = cfg(), cfg()
    on.output.lanes["anime_movie"].new_release_slots = 1
    off.output.lanes["anime_movie"].new_release_slots = 0
    run = lambda c: next(r for r in run_cycle(c, snapshot(), FakeTmdb(), RecDB(recommended()), FakeLlm(llm_suggestions()),
                                              today=TODAY) if r.lane == "anime_movie")
    a, b = run(on), run(off)
    nr = [s for s in a.ranked if s.new_release]
    assert nr and nr[0].rank > 1
    assert a.picks[0].c.key == nr[0].c.key and a.picks[0].slot == "new_release" and a.picks[0].mmr_penalty == 0
    assert b.picks[0].rank == 1 and b.picks[0].slot == "mmr"
    assert [s.c.key for s in a.ranked] == [s.c.key for s in b.ranked]      # the slot only changes select


def test_mmr_penalty_is_the_diversity_term():
    """score - penalty is what MMR maximised: a similar second pick is penalised, the first isn't."""
    from recommender.score import Scored, select
    from recommender.discover import Candidate

    def sc(tid, score, genres, seeds):
        c = Candidate(tid, "movie", "movie", str(tid), 2020, [], "en", 7, 100, 1, False, seeds=seeds)
        return Scored(c=c, details={}, features={}, score=score, reason="", genres=genres)

    ranked = [sc(1, 0.80, ["A"], {10: 1}), sc(2, 0.79, ["A"], {10: 1}), sc(3, 0.70, ["B"], {20: 1})]
    p = select(ranked, 3, 0.3)
    assert [x.c.tmdb_id for x in p] == [1, 3, 2]
    assert [x.pick_rank for x in p] == [1, 2, 3]
    assert p[0].mmr_penalty == 0 and p[1].mmr_penalty == 0
    assert abs(p[2].mmr_penalty - 0.3) < 1e-9                  # fully similar to pick 1 (same genre, same seed)


def test_llm_stats_given_vs_live_vs_disabled():
    """Explicit suggestions replace the llm call (stats say so); the llm path and no-llm path keep their stats."""
    given = run_cycle(cfg(), snapshot(), FakeTmdb(), RecDB(recommended()), None, today=TODAY,
                      recommended=recommended(), llm_suggestions=llm_suggestions())
    for r in given:
        assert r.llm["source"] == "given" and r.llm["lane"] == r.lane
        assert r.llm["picked"] <= r.llm["survived_filters"]
    live = _run()
    assert all(r.llm["lane"] == r.lane and "source" not in r.llm for r in live)
    assert [r.llm["survived_filters"] for r in live] == [r.llm["survived_filters"] for r in given]
    off = run_cycle(cfg(), snapshot(), FakeTmdb(), RecDB(recommended()), None, today=TODAY)
    assert all(r.llm["error"] == "disabled" and r.suggestions == [] for r in off)
    # llm_suggestions={} (a replay of a run that had none) is not "ask the llm"
    none = run_cycle(cfg(), snapshot(), FakeTmdb(), RecDB(recommended()), FakeLlm(llm_suggestions()), today=TODAY,
                     llm_suggestions={})
    assert all(r.suggestions == [] and r.llm["source"] == "given" for r in none)


def test_explicit_empty_recommended_is_not_the_db_default():
    class NoDb:
        def recommended_keys(self):
            raise AssertionError("an explicit empty set must not fall back to the DB")

    run_cycle(cfg(), snapshot(), FakeTmdb(), NoDb(), None, today=TODAY, recommended=set(), llm_suggestions={})


def test_profile_to_dict_with_viewers_is_plain_and_prompt_is_unchanged():
    import dataclasses

    from recommender.llm import build_prompt

    for r in _run():
        d = r.profile.to_dict()
        json.dumps(d)                                           # plain data, serialisable
        assert all(isinstance(s["viewers"], list) for s in d["seeds"])
        assert any(s["viewers"] for s in d["seeds"])
        assert set(d["seeds"][0]["viewers"][0]) == {"user_name", "plex_user_id", "engagement", "finished", "share",
                                                    "display_name"}
        stripped = dataclasses.replace(
            r.profile, seeds=[dataclasses.replace(s, viewers=[]) for s in r.profile.seeds])
        prompt = build_prompt(r.lane, r.profile, 10)
        assert prompt == build_prompt(r.lane, stripped, 10)     # the viewers never reach the LLM
        for s in r.profile.seeds:
            for v in s.viewers:
                assert v.user_name not in prompt


def test_owner_rating_still_counts_toward_strength_but_not_viewers():
    """The pseudo-user stays in the engagement maths (strength/engagers unchanged: golden) and is only
    absent from viewers; a seed rated only by the owner has no viewers."""
    res = _run()
    seeds = [s for r in res for s in r.profile.seeds]
    assert any(s.engagers and s.viewers for s in seeds)
    assert all(len(s.viewers) == s.engagers for s in seeds)



# --- T11 review fixes -----------------------------------------------------------------------------
GOLDEN_CAP40 = HERE / "golden_cap40.json"


def test_pool_cap_picks_unchanged():
    """The pool-cap path (300 in prod) against a golden captured from the pre-refactor code (7e00782)."""
    c = cfg()
    c.discover.max_candidates_per_lane = 40
    res = run_cycle(c, snapshot(), FakeTmdb(), RecDB(recommended()), FakeLlm(llm_suggestions()), today=TODAY)
    assert capture(res) == json.loads(GOLDEN_CAP40.read_text())


def test_mmr_penalty_none_unless_picked_and_select_resets():
    from recommender.score import select
    r = next(x for x in _run() if x.lane == "movie")
    picked = {p.c.key for p in r.picks}
    assert all(s.mmr_penalty is None and s.pick_rank is None and s.slot is None
               for s in r.ranked if s.c.key not in picked)
    first = select(r.ranked, 3, 0.3)
    again = select(r.ranked, 1, 0.3)                          # e.g. a counterfactual on the same list
    assert [p.c.key for p in again] == [first[0].c.key]
    assert all(s.pick_rank is None for s in r.ranked if s.c.key != again[0].c.key)


def test_inputs_used_are_returned_and_json_lists_accepted():
    as_json = [list(k) for k in sorted(recommended())]            # how run_input stores them
    res = run_cycle(cfg(), snapshot(), FakeTmdb(), RecDB(set()), None, today=TODAY,
                    recommended=as_json, llm_suggestions=llm_suggestions())
    assert capture(res) == json.loads(GOLDEN.read_text())          # lists matched like tuples
    inputs = res[0].inputs
    assert inputs["today"] == TODAY.isoformat()
    assert [tuple(k) for k in inputs["recommended"]] == sorted(recommended())
    assert all(r.inputs is inputs for r in res)
    assert all(r.llm["asked"] == r.llm["resolved"] == len(llm_suggestions()[r.lane]) for r in res)


def test_owner_rating_affects_strength_but_never_viewers():
    from recommender.profile import _lane_profile
    det = lambda mt, tid: {"genres": [{"id": 18}], "original_language": "en", "title": f"T{tid}"}
    eng = {"__owner_rating__": {("movie", 1): 1.0}, "alex": {("movie", 1): 0.5, ("movie", 2): 1.0},
           "seerr_only": {("movie", 1): 0.5}}
    p = _lane_profile("movie", eng, det, {("movie", 1): {"alex"}}, 0.9, 5, "2026-11-29", {"alex": 101})
    seed1 = next(s for s in p.seeds if s.tmdb_id == 1)
    assert [v.user_name for v in seed1.viewers] == ["alex", "seerr_only"]         # owner excluded
    assert seed1.engagers == 2 and seed1.finishers == 1
    assert next(v for v in seed1.viewers if v.user_name == "seerr_only").plex_user_id is None   # request-only
    owner_share = seed1.strength - sum(v.share for v in seed1.viewers)
    assert owner_share > 0.01                                       # the owner's rating did add strength
    assert abs(sum(v.share for s in p.seeds for v in s.viewers) + owner_share - 1) < 1e-4
