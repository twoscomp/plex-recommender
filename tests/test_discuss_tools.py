"""ask-discuss T4: the discuss lookups (`ToolBox`) and the resolver reads behind them (spec B2). No network."""

import datetime as dt
import json

import pytest
from ask_tmdb_fake import FakeTmdb
from discuss_fixtures import catalog

from recommender.ask import tools as tl
from recommender.ask.resolve import Resolver, Unavailable
from recommender.ask.tools import TOOL_SPECS, ToolBox

TODAY = dt.date(2026, 12, 10)


@pytest.fixture
def fake():
    return FakeTmdb(catalog())


@pytest.fixture
def r(fake):
    return Resolver(fake.client(), today=lambda: TODAY)


def box(r, statuses=None, viewing=None):
    statuses = statuses if statuses is not None else {}
    return ToolBox(r, lambda mt, i: statuses.get((mt, i)), viewing)


def run(b, tool, **args):
    return b.run(tool, json.dumps(args))


# --- specs --------------------------------------------------------------------------------------------------
def test_tool_specs_schema():
    names = [t["function"]["name"] for t in TOOL_SPECS]
    assert names == ["search", "details", "person", "collection", "my_viewing", "final_answer"]
    for t in TOOL_SPECS:
        assert t["type"] == "function" and t["function"]["parameters"]["type"] == "object"
        json.dumps(t)                                       # serialisable as sent
    assert set(names) - {"final_answer"} == tl.LOOKUPS


def test_no_tool_can_write():
    """Plan standing rule: every lookup is a read; there is no request, Seerr or identity tool."""
    words = " ".join(t["function"]["name"] + " " + t["function"]["description"] for t in TOOL_SPECS).lower()
    assert not any(w in words for w in ("request(", "add to", "approve", "delete", "seerr"))


# --- search -------------------------------------------------------------------------------------------------
def test_search_slim_popular_first_and_adult_dropped(r, fake):
    fake.ignore_adult = True                                # TMDB has returned adult entries anyway
    b = box(r)
    got = run(b, "search", query="Broken Eyes")
    assert [x["id"] for x in got["results"]] == [1197845, 1268062, 1451984]          # popularity order
    doc = got["results"][1]
    assert doc == {"type": "movie", "id": 1268062, "title": "Broken Eyes", "year": 2024, "genres": ["Documentary"],
                   "overview": doc["overview"]} and len(doc["overview"]) <= tl.OVERVIEW_SEARCH + 1
    assert {("movie", 1268062), ("movie", 1197845), ("movie", 1451984)} <= set(b.seen)
    assert "Velvet" not in json.dumps(run(b, "search", query="Velvet Afterhours"))


def test_search_year_falls_back_and_type_filter(r):
    b = box(r)
    assert [x["id"] for x in run(b, "search", query="Broken Eyes", year=2024)["results"]] == [1268062]
    assert run(b, "search", query="Broken Eyes", year=1999)["results"]                # a wrong year: searched again
    assert run(b, "search", query="Harbour Watch", type="tv")["results"][0]["id"] == 8001
    assert run(b, "search", query="Harbour Watch", type="movie")["results"] == []


def test_search_needs_query(r):
    assert "error" in run(box(r), "search", query="  ")


# --- details ------------------------------------------------------------------------------------------------
def test_details_facts_and_status_no_requester(r):
    b = box(r, statuses={("movie", 1268062): "approved"})
    d = run(b, "details", type="movie", id=1268062)
    assert d["title"] == "Broken Eyes" and d["release_date"] == "2024-04-14" and d["runtime_minutes"] == 78
    assert d["director"] == ["Dana Conroy"] and d["genres"] == ["Documentary"] and d["cast"] == ["Dana Conroy"]
    assert d["on_this_server"] == "Requested: on its way" and d["us_rating"] is None
    assert "request" not in json.dumps({k: v for k, v in d.items() if k != "on_this_server"}).lower()
    assert ("movie", 1268062) in b.seen and ("movie", 1268062) in b.facts


def test_details_cast_order_rating_collection_and_cap(r):
    d = run(box(r), "details", type="movie", id=7001)
    assert d["cast"] == ["Ben Example", "Ana Example", "Cy Example"]                  # TMDB billing order, top 3
    assert d["us_rating"] == "PG-13" and d["collection"] == {"id": 500, "name": "Lantern Collection"}
    assert len(d["keywords"]) == 8 and len(d["overview"]) <= tl.OVERVIEW_DETAILS + 1
    assert len(json.dumps(d, ensure_ascii=False)) <= tl.RESULT_CHARS


def test_details_tv(r):
    d = run(box(r), "details", type="tv", id=8001)
    assert d["created_by"] == ["Kit Creator"] and d["seasons"] == 3 and d["runtime_minutes"] == 48
    assert d["us_rating"] == "TV-14" and d["countries"] == ["GB"] and d["on_this_server"] == "Status unknown"


@pytest.mark.parametrize("args", [{"type": "film", "id": 1}, {"type": "movie", "id": "x"}, {"type": "movie"},
                                  {"type": "movie", "id": True}, {"type": "movie", "id": -5}])
def test_details_bad_args_error_result(r, args):
    assert "error" in run(box(r), "details", **args)


def test_details_unknown_and_adult_id(r):
    b = box(r)
    assert "error" in run(b, "details", type="movie", id=123456)
    assert "error" in run(b, "details", type="movie", id=7999)
    assert ("movie", 7999) not in b.seen


# --- person, collection, viewing ----------------------------------------------------------------------------
def test_person_search_and_credits(r):
    b = box(r)
    p = run(b, "person", name="Rhea Director")
    assert p["person"] == "Rhea Director" and p["known_for"] == "Directing"
    assert [(c["type"], c["id"]) for c in p["credits"]] == [("movie", 7001), ("tv", 8001)]   # one per title, no adult
    assert ("tv", 8001) in b.seen and ("movie", 7999) not in b.seen
    assert "error" in run(b, "person", name="")
    assert run(b, "person", name="Nobody Atall")["people"] == []


def test_collection_release_order(r):
    b = box(r)
    c = run(b, "collection", id=500)
    assert [f["id"] for f in c["films"]] == [7001, 7002, 7003] and c["collection"] == "Lantern Collection"
    assert {("movie", 7002), ("movie", 7003)} <= set(b.seen)
    assert "error" in run(b, "collection", id=999)


def test_my_viewing_own_only():
    calls = []

    def viewing():
        calls.append(1)
        return [{"title": "Paper Lanterns", "year": 2019, "type": "movie", "plex_user_id": 7}]
    b = ToolBox(None, lambda mt, i: None, viewing)
    got = run(b, "my_viewing")
    assert got == {"recent": [{"title": "Paper Lanterns", "year": 2019, "type": "movie"}]}   # nothing but titles
    assert b.used_viewing and calls == [1]
    assert b.seen == {}                                     # viewing titles aren't looked-up TMDB entries


def test_my_viewing_unlinked_error():
    b = ToolBox(None, lambda mt, i: None, None)
    assert "error" in run(b, "my_viewing") and not b.used_viewing


# --- the box -------------------------------------------------------------------------------------------------
def test_unknown_tool_and_final_answer_not_runnable(r):
    b = box(r)
    assert "error" in b.run("request_title", "{}")
    assert "error" in b.run("final_answer", "{}")           # the loop handles final_answer, never the box
    assert b.lookups == 0


@pytest.mark.parametrize("raw", ["{not json", "[1, 2]", '"x"'])
def test_bad_arguments_json(r, raw):
    assert "error" in box(r).run("search", raw)


def test_lookup_limit(r):
    b = box(r)
    for _ in range(tl.MAX_LOOKUPS):
        run(b, "search", query="Harbour Watch")
    assert "limit" in run(b, "search", query="Harbour Watch")["error"]
    assert b.lookups == tl.MAX_LOOKUPS


def test_result_size_cap():
    big = {"results": [{"id": i, "title": "T" * 50, "overview": "o" * 300} for i in range(40)]}
    got = tl.fit(big)
    assert len(json.dumps(got, ensure_ascii=False)) <= tl.RESULT_CHARS and got["results"]
    assert tl.fit({"x": "y" * 5000}) == {"error": "result too large"}


def test_seen_records_every_returned_id(r):
    b = box(r)
    run(b, "search", query="Paper Lanterns")
    run(b, "person", name="Rhea Director")
    assert {("movie", 7001), ("movie", 7002), ("movie", 7003), ("tv", 8001)} <= set(b.seen)


def test_tmdb_down_raises(r, fake):
    fake.down = 503
    with pytest.raises(Unavailable):
        run(box(r), "search", query="Broken Eyes")


def test_facts_use_own_path_not_engine_details_path(r, fake):
    """Plan §1: the shared Tmdb.details_path (and so the engine's cache keys) is never used by discuss."""
    run(box(r), "details", type="movie", id=1268062)
    assert fake.calls[-1].endswith("/movie/1268062")
    from recommender.clients.tmdb import Tmdb
    assert Tmdb.details_path("movie", 1)[1] == {"append_to_response": "external_ids,release_dates,keywords"}
