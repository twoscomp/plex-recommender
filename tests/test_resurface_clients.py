"""resurface T3: Plex collection/Home reads and Tautulli's pre-window history. MockTransport only."""

import httpx
import pytest

from recommender.clients.base import ApiError
from recommender.clients.plex import Plex
from recommender.clients.tautulli import Tautulli


def plex(handler):
    return Plex("http://plex", "tok", transport=httpx.MockTransport(handler), retries=0)


def test_collections_list():
    seen = []

    def h(req):
        seen.append(req.url.path)
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [
            {"ratingKey": "11", "title": "Movies - Leaving Soon", "childCount": 4},
            {"ratingKey": "12", "title": "Movies for Someone", "childCount": 2}]}})
    got = plex(h).collections("1")
    assert seen == ["/library/sections/1/collections"] and [c["title"] for c in got][0] == "Movies - Leaving Soon"
    assert plex(lambda r: httpx.Response(200, json={"MediaContainer": {}})).collections("2") == []


def test_collection_items_complete_with_guids():
    seen = {}

    def h(req):
        seen.update(path=req.url.path, guids=req.url.params.get("includeGuids"))
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [
            {"ratingKey": "101", "addedAt": 1700000000, "Guid": [{"id": "tmdb://55"}]}]}})
    got = plex(h).collection_items("11")
    assert seen == {"path": "/library/collections/11/children", "guids": "1"} and got[0]["addedAt"] == 1700000000


def test_home_hubs_parsed():
    def h(req):
        assert req.url.path == "/hubs/sections/1/manage"
        return httpx.Response(200, json={"MediaContainer": {"Hub": [
            {"identifier": "movie.recentlyadded.1", "title": "Recently Added", "promotedToOwnHome": True},
            {"identifier": "custom.collection.1.21", "title": "twosclub Movies", "promotedToSharedHome": 1},
            {"identifier": "custom.collection.1.22", "title": "Popular Now", "promotedToOwnHome": True},
            {"identifier": "custom.collection.1.23", "title": "Not Home", "promotedToOwnHome": False},
            {"identifier": "custom.collection.1.abc", "title": "Odd", "promotedToOwnHome": True}]}})
    hubs = plex(h).home_hubs("1")
    assert [(x["collection_key"], x["home"]) for x in hubs] == [(None, True), ("21", True), ("22", True),
                                                               ("23", False), (None, True)]


def _taut(handler):
    return Tautulli("http://t", "k", transport=httpx.MockTransport(handler), retries=0)


def test_history_before_paged():
    seen = []

    def h(req):
        q = req.url.params
        seen.append(dict(q))
        start, length = int(q["start"]), int(q["length"])
        rows = [{"i": i} for i in range(start, min(start + length, 7))]
        return httpx.Response(200, json={"response": {"result": "success", "data": {"recordsFiltered": 7, "data": rows}}})
    got = _taut(h).history_before("2", "2024-12-05", page=3)
    assert len(got) == 7 and len(seen) == 3
    q = seen[0]
    assert (q["section_id"], q["before"], q["grouping"], q["include_activity"]) == ("2", "2024-12-05", "0", "0")
    assert "after" not in q


def test_history_before_stops_on_empty_page():
    calls = []

    def h(req):
        calls.append(1)
        start = int(req.url.params["start"])
        rows = [{"i": 1}] * 3 if start == 0 else []
        return httpx.Response(200, json={"response": {"result": "success", "data": {"recordsFiltered": 99, "data": rows}}})
    assert len(_taut(h).history_before("1", "2024-01-01", page=3)) == 3 and len(calls) == 2


@pytest.mark.parametrize("call", [lambda p: p.collections("1"), lambda p: p.collection_items("9"),
                                  lambda p: p.home_hubs("1")])
def test_plex_errors_raise_api_error_with_status(call):
    """The shared client puts up to 200 characters of the body into the message (as for every caller), so
    resurfacing records and reports only the error's type and status, never str(e) (checked in T4/T10)."""
    with pytest.raises(ApiError) as e:
        call(plex(lambda r: httpx.Response(500, text="x")))
    assert e.value.status == 500 and "tok" not in str(e.value)


def test_tautulli_error_raises_api_error():
    with pytest.raises(ApiError):
        _taut(lambda r: httpx.Response(200, json={"response": {"result": "error", "message": "x"}})).history_before("1", "2024-01-01")
