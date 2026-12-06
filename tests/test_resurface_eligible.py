"""resurface T6: eligibility (R1), one test per rule. Pure; synthetic world; no network."""

import pytest
from resurface_world import DAY, RUN_TS, SECTIONS, DictTmdb, clone, ctx, good_details, world

from recommender.resurface import eligible


def keys(pool, lane):
    return [e.tmdb_id for e in pool.by_lane[lane]]


def drops(pool, lane):
    return dict(pool.counts[lane]["drops"])


def run(snap=None, tmdb=None, **kw):
    return eligible(snap or world(), ctx(**kw), tmdb or DictTmdb(), SECTIONS)


def test_all_eligible_by_default():
    p = run()
    assert p.outcome is None
    assert keys(p, "movie") == [101, 102, 103, 104, 105] and keys(p, "tv") == [201]
    assert keys(p, "anime_tv") == [301] and keys(p, "anime_movie") == [401]


def test_not_in_arr_counted():
    s = world()
    s["library"]["movies"].append({"rating_key": "1099", "title": "Untracked", "year": 2000, "tmdb_id": 199,
                                   "tvdb_id": None, "added_at": 1})
    s["library"]["movies"].append({"rating_key": "1098", "title": "No Ids", "year": 2000, "tmdb_id": None,
                                   "tvdb_id": None, "added_at": 1})
    p = run(s)
    assert drops(p, "movie") == {"not_in_arr": 2} and p.counts["movie"]["arr_managed"] == 5


def test_no_file_dropped():
    s = world()
    s["radarr"][0]["has_file"] = False
    assert drops(run(s), "movie") == {"no_file": 1}


@pytest.mark.parametrize("files,total", [(7, 8), (0, 0), (None, None)])
def test_s1_incomplete_dropped(files, total):
    s = world()
    s["sonarr"][0].update(s1_files=files, s1_total=total)
    assert drops(run(s), "tv") == {"s1_incomplete": 1}


def test_tvdb_only_show_matched():
    s = world()
    s["library"]["tv"][0]["tmdb_id"] = None              # Plex knows it only by TVDB id
    p = run(s)
    assert keys(p, "tv") == [201] and p.by_lane["tv"][0].tvdb_id == 9201


def test_too_new_boundary_30_days():
    s = world()
    s["library"]["movies"][0]["added_at"] = RUN_TS - 30 * DAY          # exactly 30 days: in
    s["library"]["movies"][1]["added_at"] = RUN_TS - 30 * DAY + 1      # a second short: out
    s["library"]["movies"][2]["added_at"] = None                       # unknown: out
    p = run(s)
    assert 101 in keys(p, "movie") and drops(p, "movie") == {"too_new": 2}


def test_started_10pct_any_episode():
    s = world()
    s["plays"] = [{"media_type": "movie", "tmdb_id": 101, "percent_complete": 10},
                  {"media_type": "tv", "tmdb_id": 201, "percent_complete": 55}]
    s["started_before_window"] = [["movie", 102], ["tv", 301]]
    p = run(s)
    assert drops(p, "movie") == {"started": 2} and drops(p, "tv") == {"started": 1} and drops(p, "anime_tv") == {"started": 1}


def test_below_10pct_is_browsing():
    s = world()
    s["plays"] = [{"media_type": "movie", "tmdb_id": 101, "percent_complete": 9}]
    assert 101 in keys(run(s), "movie")


def test_past_pick_never_eligible():
    s = world()
    s["radarr"][2]["tags"] = ["recommended-past"]
    p = run(s, recommended={("movie", 101)})
    assert drops(p, "movie") == {"picked_before": 2}


def test_resurfaced_once_even_after_readd():
    s = world()
    s["radarr"][1]["tags"] = ["resurfaced-past"]
    p = run(s, recommended={("movie", 101)}, resurfaced={("movie", 101)})     # deleted, re-added since: still out
    assert drops(p, "movie") == {"resurfaced_before": 2}


def test_engine_tag_on_entry_drops():
    s = world()
    s["radarr"][0]["tags"] = ["recommended"]
    assert drops(run(s), "movie") == {"picked_before": 1}


def test_kids_dropped():
    s = world()
    s["kids"]["keys"] = [["movie", 101]]
    assert drops(run(s), "movie") == {"kids": 1}


def test_kids_unknown_fails_closed():
    s = world()
    s["kids"] = None
    p = run(s)
    assert p.outcome == "kids_unknown" and p.by_lane == {}


def test_leaving_soon_dropped():
    s = world()
    s["collection_members"]["ls1"] = ["1001"]
    assert drops(run(s), "movie") == {"leaving_soon": 1}


def test_no_leaving_soon_collection_disables_library():
    s = world()
    s["collections"]["2"] = []
    p = run(s)
    assert keys(p, "tv") == [] and drops(p, "tv") == {"leaving_soon_unknown": 1} and keys(p, "movie")


def test_personal_collection_dropped():
    s = world()
    s["collections"]["1"].append({"rating_key": "p1", "title": "Movies for Someone", "home": False, "kind": "personal"})
    s["collection_members"]["p1"] = ["1002"]
    assert drops(run(s), "movie") == {"personal_collection": 1}


def test_on_home_dropped_except_own_row():
    s = world()
    s["collections"]["1"] += [{"rating_key": "h1", "title": "Popular Now", "home": True, "kind": "home"},
                              {"rating_key": "o1", "title": "twosclub Movies", "home": True, "kind": "own"}]
    s["collection_members"]["h1"] = ["1003"]
    s["collection_members"]["o1"] = ["1004"]               # (never fetched in practice; ignored anyway)
    p = run(s)
    assert drops(p, "movie") == {"on_home": 1} and 104 in keys(p, "movie")


def test_block_keeps_out():
    assert drops(run(blocks={("movie", 105)}), "movie") == {"owner_block": 1}


def test_blocks_unknown_no_resurface():
    assert run(blocks=None).outcome == "blocks_unknown"


@pytest.mark.parametrize("kw,why", [({"adult": True}, "adult"), ({"vote_count": 3}, "too_few_votes"),
                                    ({"vote_average": 3.0}, "low_rating"),
                                    ({"genres": [{"id": 10763, "name": "News"}]}, "excluded_genre"),
                                    ({"keywords": {"keywords": [{"id": 9716}]}}, "excluded_keyword"),
                                    ({"runtime": 20}, "short")])
def test_quality_filters_shared(kw, why):
    t = DictTmdb({("movie", 101): good_details("movie", 101, **kw)})
    assert drops(run(tmdb=t), "movie") == {why: 1}


def test_tmdb_missing_and_unaired_show():
    t = DictTmdb({("movie", 101): {}, ("tv", 201): good_details("tv", 201, last_episode_to_air=None)})
    p = run(tmdb=t)
    assert drops(p, "movie") == {"tmdb_missing": 1} and drops(p, "tv") == {"not_released": 1}


def test_watched_drop_replaced_by_started():
    """`watched` and `already_have` don't apply: a title on the server that nobody started is eligible."""
    p = run()
    assert all("watched" not in drops(p, l) and "already_have" not in drops(p, l) for l in p.counts)


def test_sources_request_pmm_other():
    p = run()
    by = {e.tmdb_id: e for e in p.by_lane["movie"]}
    assert (by[101].source, by[102].source, by[104].source) == ("request", "pmm", "other")
    assert by[101].requesters == [7001, 7002]                           # request order


def test_declined_request_not_a_request():
    by = {e.tmdb_id: e for e in run().by_lane["movie"]}
    assert by[103].source == "other" and by[103].requesters == []


def test_two_sections_lowest_kept_both_keys_checked():
    s = world()
    s["library"]["anime_movies"].append({"rating_key": "4101", "title": "Movie 101", "year": 2010, "tmdb_id": 101,
                                         "tvdb_id": None, "added_at": 1})
    p = run(s)
    e = next(x for x in p.by_lane["movie"] if x.tmdb_id == 101)
    assert e.rating_keys == ["1001", "4101"] and 101 not in keys(p, "anime_movie")
    s["collection_members"]["ls4"] = ["4101"]                          # leaving soon in the other section
    assert 101 not in keys(run(s), "movie")


@pytest.mark.parametrize("change", [lambda s: s.pop("collections"), lambda s: s.update(resurface_inputs_error="X")])
def test_collections_unreadable_inputs_missing(change):
    s = world()
    change(s)
    assert run(s).outcome == "inputs_missing"


def test_drop_counts_per_library_and_summary():
    s = world()
    s["radarr"][0]["has_file"] = False
    s["sonarr"][0]["s1_files"] = 1
    summ = run(s).summary()
    assert summ["movie"] == {"arr_managed": 5, "eligible": 4, "drops": {"no_file": 1}}
    assert summ["tv"]["drops"] == {"s1_incomplete": 1}


def test_maintainerr_state():
    s = world()
    s["labels"]["keep"] = ["1001"]
    s["collections"]["1"].append({"rating_key": "e1", "title": "Asian Cinema", "home": False, "kind": "exempt"})
    s["collection_members"]["e1"] = ["1002"]
    by = {e.tmdb_id: e.maintainerr for e in run(s).by_lane["movie"]}
    assert (by[101], by[102], by[103]) == ("kept_label", "kept_collection", "unprotected")


def test_reads_tmdb_only_after_cheap_rules():
    s = world()
    s["radarr"][0]["has_file"] = False
    t = DictTmdb()
    run(s, tmdb=t)
    assert ("movie", 101) not in t.calls


def test_home_pinned_exempt_collection_still_kept_collection():
    s = world()
    s["collections"]["1"].append({"rating_key": "e2", "title": "MyAnimeList Top Movies", "home": True, "kind": "home"})
    s["collection_members"]["e2"] = ["1005"]
    p = run(s)
    assert drops(p, "movie") == {"on_home": 1}                 # Home rule applies
    s["collections"]["1"][-1]["home"], s["collections"]["1"][-1]["kind"] = False, "exempt"
    by = {e.tmdb_id: e.maintainerr for e in run(s).by_lane["movie"]}
    assert by[105] == "kept_collection"
