"""discord-ask T3: TMDB resolution and collections (plan §2.5, spec A3). No network."""

import datetime as dt

import pytest
from ask_tmdb_fake import FakeTmdb

from recommender.ask.resolve import Resolver, Title, TtlCache, Unavailable, catch_up_parts, franchise_parts
from recommender.db import DB

TODAY = dt.date(2026, 12, 9)


@pytest.fixture
def fake():
    return FakeTmdb()


@pytest.fixture
def r(fake):
    return Resolver(fake.client(), today=lambda: TODAY)


def ids(ts):
    return [(t.media_type, t.tmdb_id) for t in ts]


def test_exact_title_year_type(r):
    t = r.resolve("Paper Lanterns", 2019, "movie")
    assert (t.media_type, t.tmdb_id, t.title, t.year, t.release_date) == ("movie", 9001, "Paper Lanterns", 2019, "2019-04-12")
    assert r.resolve("paper   LANTERNS!", 2019, "movie").tmdb_id == 9001      # normalised


def test_original_title_match(r):
    assert r.resolve("Feux du port", 2020, "movie").tmdb_id == 9002
    assert r.resolve("Le jardin d'Amelie", 2003, "movie").tmdb_id == 9020      # accents folded
    assert r.resolve("Amelie's Garden", None, "movie").tmdb_id == 9020


def test_ambiguous_dropped(r):
    assert r.resolve("Echo Valley", 2021, "movie") is None                     # two in the same year
    assert r.resolve("Harbour Lights", None, "movie") is None                  # two, no year to tell them apart
    assert r.resolve("Harbour Lights", 1987, "movie").tmdb_id == 9003


def test_no_fuzzy_correction(r, fake):
    assert r.resolve("Paper Lantern", 2019, "movie") is None                   # a near miss is dropped, never mapped
    assert any(9001 in got for q, got in fake.searches if q == "Paper Lantern")   # though TMDB returned it
    assert r.resolve("Paper Lanterns 2", 2019, "movie") is None
    assert r.resolve("Skyfall Guardians: Second Dusk", 2015, "movie") is None
    assert r.resolve("", 2019, "movie") is None


def test_plus_minus_one_only_if_unique(r):
    assert r.resolve("Paper Lanterns", 2018, "movie").tmdb_id == 9001
    assert r.resolve("Paper Lanterns", 2020, "movie").tmdb_id == 9001
    assert r.resolve("Paper Lanterns", 2017, "movie") is None                  # two years off
    assert r.resolve("Echo Valley", 2022, "movie") is None                     # both one off: ambiguous


def test_no_year_unique_only(r):
    assert r.resolve("Quiet Orbit", None, "movie").tmdb_id == 9050
    assert r.resolve("Echo Valley", None, "movie") is None


def test_wrong_type_falls_back_to_the_other(r):
    # TMDB files TV specials as movies and the model calls them TV (live: A Charlie Brown Christmas, 2026-12-25)
    assert r.resolve("Paper Lanterns", 2019, "tv") == Title("movie", 9001, "Paper Lanterns", 2019, "2019-04-12")
    assert r.resolve("Paper Lanterns", None, "tv").tmdb_id == 9001
    assert r.resolve("Paper Lanterns", 2020, "tv").tmdb_id == 9001             # the year rules still apply
    assert r.resolve("Paper Lanterns", 2017, "tv") is None
    assert r.resolve("Lantern Street", 2018, "movie") == Title("tv", 8002, "Lantern Street", 2018, "2018-01-09")


def test_given_type_wins_when_it_matches(r, fake):
    assert r.resolve("Salt and Ember", None, "tv").media_type == "tv"         # a film and a show of that name
    assert r.resolve("Salt and Ember", None, "movie").media_type == "movie"
    assert r.resolve("Salt and Ember", 2021, "tv").tmdb_id == 8001
    fake.catalog = {**fake.catalog, "tv": fake.catalog["tv"] + [
        {"id": 8100, "name": "Echo Valley", "first_air_date": "2021-05-05", "adult": False}]}
    r2 = Resolver(fake.client(), today=lambda: TODAY)
    assert r2.resolve("Echo Valley", 2021, "movie") is None                    # ambiguous as a film: no fallback
    assert r2.resolve("Echo Valley", 2021, "tv").tmdb_id == 8100


def test_invented_title_dropped_under_both_types(r, fake):
    assert r.resolve("Paper Lantern", 2019, "tv") is None                      # a near miss, either type
    assert set(fake.calls) == {"/3/search/tv", "/3/search/movie"}              # the fallback ran, and still dropped it
    assert r.resolve("Skyfall Guardians: Second Dusk", 2015, "tv") is None


def test_type_missing_searches_both_ambiguous_dropped(r):
    assert r.resolve("Lantern Street", None, None) == Title("tv", 8002, "Lantern Street", 2018, "2018-01-09")
    assert r.resolve("Salt and Ember", None, None) is None                     # a film and a show
    assert r.resolve("Salt and Ember", 2021, None).media_type == "tv"         # the year tells them apart
    assert r.resolve("Salt and Ember", 2014, None).media_type == "movie"


def test_adult_dropped_search_and_collection(r, fake):
    assert r.resolve("Night Tide", 2010, "movie") is None
    assert r.exact_matches("Night Tide") == ([], 0)
    name, parts = r.collection(700)
    assert 9099 not in [p.tmdb_id for p in parts]
    fake.catalog = {**fake.catalog, "movie": [{**m, "adult": True} if m["id"] == 9013 else m for m in fake.catalog["movie"]]}
    assert Resolver(fake.client(), today=lambda: TODAY).target_facts(Title("movie", 9013, "x", None, None)) is None


def test_collection_release_order_before_target(r):
    name, parts = r.collection(700)
    assert name == "The Skyfall Guardians Collection"
    assert [p.tmdb_id for p in parts] == [9010, 9011, 9012, 9013, 9014]        # release order
    target = r.resolve("Skyfall Guardians: Reckoning", 2026, "movie")
    before = catch_up_parts(parts, target)
    assert [p.tmdb_id for p in before] == [9010, 9011, 9012]                   # target and later parts left out
    assert [p.tmdb_id for p in franchise_parts(parts)] == [9010, 9011, 9012, 9013, 9014]
    assert r.collection(999) is None


def test_franchise_collection_exact_name(r):
    assert r.collection_by_name("Skyfall Guardians") == 700                    # leading "The" ignored
    assert r.collection_by_name("The Skyfall Guardians Collection") == 700
    assert r.collection_by_name("The Skyfall Guardians") == 700
    assert r.collection_by_name("Skyfall") is None                             # a partial name doesn't match
    assert r.collection_by_name("Skyfall Guardians Animated") == 701
    assert r.collection_by_name("") is None


def test_target_facts_new_or_unreleased(r):
    t = r.target_facts(r.resolve("Skyfall Guardians: Reckoning", 2026, "movie"))
    assert (t.status, t.collection_id, t.collection_name, t.new) == ("Post Production", 700,
                                                                     "The Skyfall Guardians Collection", True)
    assert t.title.release_date == "2026-12-16" and t.overview == "A new threat."
    old = r.target_facts(r.resolve("Skyfall Guardians", 2012, "movie"))
    assert not old.new
    recent = Resolver(r.tmdb, today=lambda: dt.date(2020, 3, 1)).target_facts(r.resolve("Skyfall Guardians: Endtide", 2019, "movie"))
    assert recent.new                                                          # within 365 days
    assert r.target_facts(Title("movie", 123456, "Gone", None, None)) is None


def test_exact_matches_lookup_max_5_order(r, fake):
    assert ids(r.exact_matches("Harbour Lights")[0]) == [("movie", 9003), ("movie", 9002)]
    assert ids(r.exact_matches("Salt and Ember")[0]) == [("movie", 9060), ("tv", 8001)]
    assert r.exact_matches("Paper Lantern") == ([], 0)
    assert any(9001 in got for q, got in fake.searches if q == "Paper Lantern")   # returned by TMDB, rejected
    many = {**fake.catalog, "movie": fake.catalog["movie"] + [
        {"id": 9500 + i, "title": "Twin", "release_date": f"{2000 + i}-01-01", "adult": False} for i in range(7)]}
    fake.catalog = many
    got, total = Resolver(fake.client(), today=lambda: TODAY).exact_matches("Twin")
    assert total == 7
    assert [t.year for t in got] == [2000, 2001, 2002, 2003, 2004]


def test_no_http_cache_writes(tmp_path, fake):
    db = DB(tmp_path / "e.db")
    q = "SELECT name FROM sqlite_master WHERE type = 'table'"
    tables = [n for (n,) in db.conn.execute(q)]

    def snapshot():
        return {t: db.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    before = snapshot()
    r = Resolver(fake.client(db), today=lambda: TODAY)
    r.resolve("Paper Lanterns", 2019, "movie")
    r.exact_matches("Harbour Lights")
    r.target_facts(Title("movie", 9013, "x", None, None))
    r.collection(700)
    r.collection_by_name("Skyfall Guardians")
    assert snapshot() == before


def test_memory_cache_ttl_and_bound(fake):
    now = [0.0]
    cache = TtlCache(max_entries=3, ttl_s=100, clock=lambda: now[0])
    r = Resolver(fake.client(), cache, today=lambda: TODAY)
    r.target_facts(Title("movie", 9001, "x", None, None))
    n = len(fake.calls)
    fake.down = "connect"                                    # a hit must not call the transport
    assert r.target_facts(Title("movie", 9001, "x", None, None)).title.tmdb_id == 9001
    assert len(fake.calls) == n
    now[0] = 101
    with pytest.raises(Unavailable):                         # expired: fetched again
        r.target_facts(Title("movie", 9001, "x", None, None))
    fake.down = None
    for i in (9001, 9002, 9003, 9010):
        r.target_facts(Title("movie", i, "x", None, None))
    assert len(cache) == 3                                   # bounded


@pytest.mark.parametrize("down", ["connect", 500, 503, 429, 401])
def test_tmdb_down_unavailable(fake, down):
    fake.down = down
    r = Resolver(fake.client(), today=lambda: TODAY)
    with pytest.raises(Unavailable) as e:
        r.resolve("Paper Lanterns", 2019, "movie")
    assert "test-key" not in str(e.value)


def test_interactive_client_no_retries(fake):
    fake.down = 503
    c = fake.client()
    assert c.retries == 0 and c.http.timeout.read == 5
    with pytest.raises(Unavailable):
        Resolver(c, today=lambda: TODAY).resolve("Paper Lanterns", 2019, "movie")
    assert len(fake.calls) == 1                              # one request, no retry


def test_resolve_many_in_order(r):
    got = r.resolve_many([("Quiet Orbit", 2017, "movie"), ("Nope", None, None), ("Lantern Street", 2018, "tv")])
    assert [t.tmdb_id if t else None for t in got] == [9050, None, 8002]
    assert r.resolve_many([]) == []


# --- tester additions (T3 first pass) ---------------------------------------------------------------------

def _with(fake, **extra):
    fake.catalog = {**fake.catalog, **{k: fake.catalog[k] + v for k, v in extra.items()}}
    return Resolver(fake.client(), today=lambda: TODAY)


def test_k1_shown_title_is_tmdbs_spelling_not_the_askers(r):
    assert r.resolve("amelie's garden", 2003, "movie").title == "Amélie's Garden"
    assert [t.title for t in r.exact_matches("harbour lights")[0]] == ["Harbour Lights", "Harbour Lights"]


def test_collection_by_name_two_exact_matches_ambiguous(fake):
    rr = _with(fake, collection=[{"id": 702, "name": "Skyfall Guardians Collection", "adult": False, "parts": []}])
    assert rr.collection_by_name("Skyfall Guardians") is None        # 700 ("The ...") and 702 both match exactly
    assert rr.collection_by_name("Skyfall Guardians Animated") == 701  # a distinct name is still unique


def test_collection_by_name_adult_dropped(fake):
    rr = _with(fake, collection=[{"id": 703, "name": "Velvet Hours Collection", "adult": True, "parts": []}])
    assert rr.collection_by_name("Velvet Hours") is None


@pytest.mark.parametrize("q", ["Collection", "The", "The Collection", "   ", "!!!"])
def test_collection_by_name_degenerate_queries_match_nothing(r, q):
    assert r.collection_by_name(q) is None


def test_collection_parts_tv_and_undated_handled(fake):
    parts = [{"id": 9101, "title": "Undated Part", "release_date": "", "adult": False},
             {"id": 9102, "name": "A Show", "first_air_date": "2001-01-01", "media_type": "tv", "adult": False},
             {"id": 9103, "title": "Early Part", "release_date": "2001-01-01", "adult": False}]
    rr = _with(fake, collection=[{"id": 704, "name": "Mixed Collection", "adult": False, "parts": parts}])
    _, got = rr.collection(704)
    assert [p.tmdb_id for p in got] == [9103, 9101]                  # tv part dropped; undated sorts last
    target = Title("movie", 9999, "T", 2005, "2005-01-01")
    assert [p.tmdb_id for p in catch_up_parts(got, target)] == [9103]  # undated part is not "before" the target
    assert [p.tmdb_id for p in franchise_parts(got)] == [9103, 9101]


def test_catch_up_target_without_date_keeps_dated_parts_only(r):
    _, parts = r.collection(700)
    target = Title("movie", 9013, "x", None, None)
    assert [p.tmdb_id for p in catch_up_parts(parts, target)] == [9010, 9011, 9012, 9014]  # target itself still out


def test_target_new_boundary_and_no_date(fake):
    rr = _with(fake, movie=[
        {"id": 9201, "title": "Edge", "release_date": "2025-12-09", "adult": False, "status": "Released"},
        {"id": 9202, "title": "Edge Plus", "release_date": "2025-12-10", "adult": False, "status": "Released"},
        {"id": 9203, "title": "Tba", "release_date": "", "adult": False, "status": "Planned"}])
    f = lambda i: rr.target_facts(Title("movie", i, "x", None, None))
    assert not f(9201).new          # exactly 365 days before TODAY: no longer new
    assert f(9202).new              # 364 days
    assert f(9203).new and f(9203).title.release_date is None   # no date: not out yet


def test_search_requests_exclude_adult_and_use_the_right_year_param():
    from recommender.clients.tmdb import interactive_tmdb
    import httpx
    seen = []

    def handler(req):
        seen.append((req.url.path.removeprefix("/3"), dict(req.url.params)))
        return httpx.Response(200, json={"results": []})
    rr = Resolver(interactive_tmdb("k", None, transport=httpx.MockTransport(handler)), today=lambda: TODAY)
    rr.resolve("X", 2018, "tv")
    rr.resolve("X", 2018, "movie")
    assert seen[0][0] == "/search/tv" and seen[0][1]["first_air_date_year"] == "2018" and "year" not in seen[0][1]
    assert any(p == "/search/movie" and q.get("year") == "2018" and "first_air_date_year" not in q for p, q in seen)
    assert all(q["include_adult"] == "false" for p, q in seen if p.startswith("/search/"))


def test_year_search_is_authoritative_no_plain_fallback():
    """Each year is checked with TMDB's year-filtered search (complete for that year); a plain search's first
    page isn't consulted for a year question (T3 review)."""
    from recommender.clients.tmdb import interactive_tmdb
    import httpx
    hit = {"id": 5, "title": "Late Bloom", "release_date": "2010-05-05", "adult": False}

    def handler(req):
        q = req.url.params
        return httpx.Response(200, json={"results": [] if "year" in q or "first_air_date_year" in q else [hit]})
    rr = Resolver(interactive_tmdb("k", None, transport=httpx.MockTransport(handler)), today=lambda: TODAY)
    assert rr.resolve("Late Bloom", 2010, "movie") is None


def test_movie_and_show_same_name_same_year_untyped_ambiguous(fake):
    rr = _with(fake, movie=[{"id": 9301, "title": "Twin Peak", "release_date": "2020-01-01", "adult": False}],
               tv=[{"id": 8301, "name": "Twin Peak", "first_air_date": "2020-06-01", "adult": False}])
    assert rr.resolve("Twin Peak", 2020, None) is None
    assert rr.resolve("Twin Peak", 2020, "tv").tmdb_id == 8301


def test_cache_is_lru_and_hit_does_not_refetch(fake):
    now = [0.0]
    cache = TtlCache(max_entries=2, ttl_s=100, clock=lambda: now[0])
    cache.put("a", 1)
    cache.put("b", 2)
    assert cache.get("a") == 1          # a is now most recent
    cache.put("c", 3)                   # evicts b, not a
    assert cache.get("a") == 1 and cache.get("b") is None and cache.get("c") == 3


def test_repeat_resolve_served_from_memory(fake):
    rr = Resolver(fake.client(), today=lambda: TODAY)
    rr.resolve("Paper Lanterns", 2019, "movie")
    n = len(fake.calls)
    fake.down = "connect"
    assert rr.resolve("Paper Lanterns", 2019, "movie").tmdb_id == 9001
    assert len(fake.calls) == n


def test_outage_in_collection_calls_is_unavailable_not_none(fake):
    rr = Resolver(fake.client(), today=lambda: TODAY)
    fake.down = 503
    with pytest.raises(Unavailable):
        rr.collection(700)
    with pytest.raises(Unavailable):
        rr.collection_by_name("Skyfall Guardians")
    with pytest.raises(Unavailable):
        rr.exact_matches("Paper Lanterns")


def test_resolve_many_propagates_unavailable(fake):
    fake.down = 500
    with pytest.raises(Unavailable):
        Resolver(fake.client(), today=lambda: TODAY).resolve_many([("Paper Lanterns", 2019, "movie")])


def test_tmdb_fetch_and_collection_methods_write_nothing(tmp_path, fake):
    db = DB(tmp_path / "e.db")
    c = fake.client(db)
    c.fetch("/movie/9001")
    c.collection(700)
    c.search_collection("Skyfall")
    assert db.conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0] == 0


# --- T3 review fixes --------------------------------------------------------------------------------------


def test_near_misses_come_back_from_search_and_are_rejected(r, fake):
    for name, year, real in [("Paper Lanterns 2", 2019, 9001), ("Skyfall Guardians: Second Dusk", 2015, 9011),
                             ("Harbour Light", 1987, 9003), ("Quiet Orbits", None, 9050)]:
        fake.searches.clear()
        assert r.resolve(name, year, "movie") is None
        assert any(real in got for _, got in fake.searches), name


def test_client_side_adult_filter_when_tmdb_ignores_the_param(r, fake):
    fake.ignore_adult = True
    assert r.resolve("Night Tide", 2010, "movie") is None
    assert r.exact_matches("Night Tide") == ([], 0)
    adult_coll = {**fake.catalog, "collection": fake.catalog["collection"] + [
        {"id": 702, "name": "Night Tide Collection", "adult": True, "parts": []}]}
    fake.catalog = adult_coll
    assert Resolver(fake.client(), today=lambda: TODAY).collection_by_name("Night Tide") is None


def test_plus_minus_one_uses_year_searches_not_the_first_page(fake):
    """Two namesakes one year either side: ambiguous, even if a plain search's first page held only one."""
    import httpx
    from recommender.clients.tmdb import interactive_tmdb
    a = {"id": 1, "title": "Hamlet", "release_date": "1996-12-25", "adult": False}
    b = {"id": 2, "title": "Hamlet", "release_date": "1998-05-05", "adult": False}

    def handler(req):
        y = req.url.params.get("year")
        res = {"1996": [a], "1998": [b]}.get(y, [] if y else [a])    # the plain search only "shows" 1996
        return httpx.Response(200, json={"results": res})
    rr = Resolver(interactive_tmdb("k", None, transport=httpx.MockTransport(handler)), today=lambda: TODAY)
    assert rr.resolve("Hamlet", 1997, "movie") is None
    assert rr.resolve("Hamlet", 1995, "movie").tmdb_id == 1


@pytest.mark.parametrize("status", [400, 422])
def test_bad_request_for_one_title_drops_it_only(status):
    import httpx
    from recommender.clients.tmdb import interactive_tmdb

    def handler(req):
        if "Weird" in req.url.params.get("query", ""):
            return httpx.Response(status, json={"status_message": "x"})
        return httpx.Response(200, json={"results": [{"id": 7, "title": "Fine", "release_date": "2001-01-01"}]})
    rr = Resolver(interactive_tmdb("k", None, transport=httpx.MockTransport(handler)), today=lambda: TODAY)
    got = rr.resolve_many([("Weird ~~", 2001, "movie"), ("Fine", 2001, "movie")])
    assert got[0] is None and got[1].tmdb_id == 7


@pytest.mark.parametrize("status", [401, 403])
def test_credentials_refused_is_unavailable(status, fake):
    fake.down = status
    with pytest.raises(Unavailable):
        Resolver(fake.client(), today=lambda: TODAY).resolve("Paper Lanterns", 2019, "movie")


@pytest.mark.parametrize("body", [b"<html>captive portal</html>", b'[1, 2]'])
def test_non_json_or_wrong_shape_is_unavailable_status_only(body):
    import httpx
    from recommender.clients.tmdb import interactive_tmdb
    rr = Resolver(interactive_tmdb("secret-key", None, transport=httpx.MockTransport(
        lambda req: httpx.Response(200, content=body))), today=lambda: TODAY)
    with pytest.raises(Unavailable) as e:
        rr.resolve("Paper Lanterns", 2019, "movie")
    assert "secret-key" not in str(e.value) and e.value.__cause__ is None
    assert e.value.__suppress_context__ or e.value.__context__ is None


def test_null_results_and_parts_tolerated():
    import httpx
    from recommender.clients.tmdb import interactive_tmdb

    def handler(req):
        if "/collection/" in req.url.path:
            return httpx.Response(200, json={"id": 1, "name": "X", "parts": None})
        return httpx.Response(200, json={"results": None})
    rr = Resolver(interactive_tmdb("k", None, transport=httpx.MockTransport(handler)), today=lambda: TODAY)
    assert rr.resolve("Anything", 2001, "movie") is None
    assert rr.collection(1) == ("X", [])
    assert rr.collection_by_name("X") is None


def test_unavailable_error_hides_key_and_cause(fake):
    fake.down = 503
    with pytest.raises(Unavailable) as e:
        Resolver(fake.client(), today=lambda: TODAY).resolve("Paper Lanterns", 2019, "movie")
    assert e.value.__cause__ is None and e.value.__suppress_context__ and "test-key" not in str(e.value)


def test_non_latin_original_name_never_shrinks_into_a_match(fake):
    rr = _with(fake, movie=[{"id": 9401, "title": "Dragon Saga Z", "original_title": "ドラゴンサーガZ",
                             "release_date": "1990-01-01", "adult": False},
                            {"id": 9402, "title": "Ninth Company", "original_title": "9 рота",
                             "release_date": "2005-01-01", "adult": False}])
    assert rr.resolve("Z", None, "movie") is None
    assert rr.resolve("9", None, "movie") is None
    assert rr.resolve("Dragon Saga Z", 1990, "movie").tmdb_id == 9401
    assert any(9401 in got for q, got in fake.searches if q == "Z")             # returned by search, rejected


def test_latin_letters_without_decomposition_still_match(fake):
    rr = _with(fake, movie=[{"id": 9403, "title": "Æon Flux", "original_title": "Æon Flux",
                             "release_date": "2005-12-01", "adult": False}])
    assert rr.resolve("Æon Flux", 2005, "movie").tmdb_id == 9403


def test_resolve_many_propagates_unavailable_connect(fake):
    r = Resolver(fake.client(), today=lambda: TODAY)
    fake.down = "connect"
    with pytest.raises(Unavailable):
        r.resolve_many([("Paper Lanterns", 2019, "movie"), ("Quiet Orbit", 2017, "movie")])


def test_resolve_many_threads_share_the_cache(fake):
    r = Resolver(fake.client(), today=lambda: TODAY)
    got = r.resolve_many([("Paper Lanterns", 2019, "movie")] * 12)
    assert {t.tmdb_id for t in got} == {9001}
    n = len(fake.calls)
    r.resolve_many([("Paper Lanterns", 2019, "movie")] * 12)
    assert len(fake.calls) == n                                 # all hits now


def test_collection_names_differing_only_by_the_are_ambiguous(fake):
    two = {**fake.catalog, "collection": fake.catalog["collection"] + [
        {"id": 703, "name": "Quiet Orbit Collection", "adult": False, "parts": []},
        {"id": 704, "name": "The Quiet Orbit Collection", "adult": False, "parts": []}]}
    fake.catalog = two
    assert Resolver(fake.client(), today=lambda: TODAY).collection_by_name("Quiet Orbit") is None



# --- T17: lookups rank by popularity (live smoke test, 2026-12-04) --------------------------------------------


def test_exact_matches_most_popular_first_severance_case(fake):
    cat = {**fake.catalog,
           # popularity independent of the year: the oldest film is the second most popular (rules out "newest first")
           "movie": fake.catalog["movie"] + [{"id": 9800 + i, "title": "Severance", "release_date": f"{1988 + 6 * i}-01-01",
                                              "adult": False, "popularity": [30.0, 1.0, 5.0, 2.0, 4.0, 3.0, 0.5][i]}
                                             for i in range(7)],
           "tv": fake.catalog["tv"] + [{"id": 8800, "name": "Severance", "first_air_date": "2022-02-17", "adult": False,
                                        "popularity": 450.0}]}
    fake.catalog = cat
    got, total = Resolver(fake.client(), today=lambda: TODAY).exact_matches("Severance")
    assert total == 8 and len(got) == 5
    assert (got[0].media_type, got[0].tmdb_id) == ("tv", 8800)                 # the show everyone means comes first
    assert [t.tmdb_id for t in got[1:]] == [9800, 9802, 9804, 9805]            # then the most popular films (1988 first)


def test_exact_matches_without_popularity_fall_back_to_release_order(fake):
    got, total = Resolver(fake.client(), today=lambda: TODAY).exact_matches("Harbour Lights")
    assert [t.tmdb_id for t in got] == [9003, 9002] and total == 2


def _sev(fake, films, shows=()):
    """Add exact-name 'Severance' entries; films/shows are lists of (id, date, popularity-or-MISSING)."""
    def mk(kind, i, date, pop):
        e = {"id": i, "adult": False, ("title" if kind == "movie" else "name"): "Severance",
             ("release_date" if kind == "movie" else "first_air_date"): date}
        if pop is not MISSING:
            e["popularity"] = pop
        return e
    fake.catalog = {**fake.catalog,
                    "movie": fake.catalog["movie"] + [mk("movie", *f) for f in films],
                    "tv": fake.catalog["tv"] + [mk("tv", *s) for s in shows]}
    return Resolver(fake.client(), today=lambda: TODAY)


MISSING = object()


@pytest.mark.parametrize("bad", [MISSING, None, "450", "high", True, False, -5.0, -1])
def test_exact_matches_bad_popularity_never_outranks_a_real_one(fake, bad):
    res = _sev(fake, [(9901, "1990-01-01", bad), (9902, "1995-01-01", 3.0), (9903, "2000-01-01", bad)],
               [(8901, "2022-02-17", 450.0)])
    got, total = res.exact_matches("Severance")
    assert total == 4
    assert ids(got)[:2] == [("tv", 8901), ("movie", 9902)]
    assert len(got) == 4 and len({t.tmdb_id for t in got}) == 4          # nothing lost or duplicated


@pytest.mark.parametrize("bad", [MISSING, None, "450", True])
def test_exact_matches_all_bad_popularity_is_release_order(fake, bad):
    res = _sev(fake, [(9903, "2000-01-01", bad), (9901, "1990-01-01", bad), (9902, "1995-01-01", bad)])
    got, total = res.exact_matches("Severance")
    assert [t.tmdb_id for t in got] == [9901, 9902, 9903] and total == 3


def test_exact_matches_negative_popularity_ranks_below_missing_or_zero_by_release(fake):
    res = _sev(fake, [(9901, "1990-01-01", -5.0), (9902, "1995-01-01", 0), (9903, "2000-01-01", 1.0)])
    got, _ = res.exact_matches("Severance")
    assert got[0].tmdb_id == 9903                                         # real popularity first


def test_exact_matches_negative_popularity_is_not_ranked_above_zero(fake):
    res = _sev(fake, [(9901, "1990-01-01", -5.0), (9902, "1995-01-01", 0.0)])
    got, _ = res.exact_matches("Severance")
    assert [t.tmdb_id for t in got] == [9902, 9901]


def test_exact_matches_popularity_ties_break_by_release_then_id(fake):
    res = _sev(fake, [(9905, "2001-01-01", 7.0), (9904, "2001-01-01", 7.0), (9903, "1999-01-01", 7.0),
                      (9906, None, 7.0), (9907, "2010-01-01", 7.0), (9908, "2011-01-01", 7.0)])
    got, total = res.exact_matches("Severance")
    assert [t.tmdb_id for t in got] == [9903, 9904, 9905, 9907, 9908] and total == 6   # undated last, cut


def test_exact_matches_media_type_filter_ranks_within_the_type(fake):
    res = _sev(fake, [(9901, "1990-01-01", 2.0), (9902, "1995-01-01", 9.0)], [(8901, "2022-02-17", 450.0)])
    movies, tm = res.exact_matches("Severance", "movie")
    assert ids(movies) == [("movie", 9902), ("movie", 9901)] and tm == 2
    shows, ts = res.exact_matches("Severance", "tv")
    assert ids(shows) == [("tv", 8901)] and ts == 1
    both, tb = res.exact_matches("Severance")
    assert ids(both)[0] == ("tv", 8901) and tb == 3


def test_exact_matches_same_id_in_movie_and_tv_kept_apart(fake):
    res = _sev(fake, [(5000, "1990-01-01", 2.0)], [(5000, "2022-02-17", 9.0)])
    got, total = res.exact_matches("Severance")
    assert ids(got) == [("tv", 5000), ("movie", 5000)] and total == 2


def test_exact_matches_nan_or_inf_popularity_does_not_scramble_the_ranking(fake, monkeypatch):
    """NaN can't come through real JSON from TMDB, but Python's parser accepts it; a NaN must not break the sort."""
    nan, inf = float("nan"), float("inf")
    rows = [{"id": 1, "title": "Severance", "release_date": "1990-01-01", "popularity": nan},
            {"id": 2, "title": "Severance", "release_date": "1995-01-01", "popularity": 5.0},
            {"id": 3, "title": "Severance", "release_date": "2000-01-01", "popularity": nan},
            {"id": 4, "title": "Severance", "release_date": "2005-01-01", "popularity": 9.0},
            {"id": 5, "title": "Severance", "release_date": "2010-01-01", "popularity": inf}]
    res = Resolver(fake.client(), today=lambda: TODAY)
    monkeypatch.setattr(res, "_search", lambda mt, q, y: rows if mt == "movie" else [])
    got, total = res.exact_matches("Severance")
    assert total == 5
    # NaN and inf aren't popularity (math.isfinite): 1, 3 and 5 follow the real values, in release order
    assert [t.tmdb_id for t in got] == [4, 2, 1, 3, 5]
