import httpx

from recommender.clients.tautulli import Tautulli


def test_history_paginates():
    total = 12000

    def handler(req):
        start, length = int(req.url.params["start"]), int(req.url.params["length"])
        rows = [{"i": i} for i in range(start, min(start + length, total))]
        return httpx.Response(200, json={"response": {"result": "success", "data": {
            "recordsFiltered": total, "data": rows}}})

    t = Tautulli("http://t", "k", transport=httpx.MockTransport(handler))
    assert len(t.history("1", "2025-01-01")) == total


def _show_handler(total, seen, empty_after=None):
    def handler(req):
        seen.append(dict(req.url.params))
        start, length = int(req.url.params["start"]), int(req.url.params["length"])
        stop = min(start + length, total) if empty_after is None or start < empty_after else start
        rows = [{"i": i, "user_id": int(req.url.params["user_id"]),
                 "grandparent_rating_key": req.url.params["grandparent_rating_key"]} for i in range(start, stop)]
        return httpx.Response(200, json={"response": {"result": "success", "data": {
            "recordsFiltered": total, "data": rows}}})
    return handler


def test_show_history_filters_and_pages():
    seen = []
    t = Tautulli("http://t", "k", transport=httpx.MockTransport(_show_handler(2500, seen)))
    assert len(t.show_history(42, "9001")) == 2500
    assert len(seen) == 3
    p = seen[0]
    assert (p["user_id"], p["grandparent_rating_key"], p["grouping"], p["include_activity"]) == ("42", "9001", "0", "0")
    assert [int(s["start"]) for s in seen] == [0, 1000, 2000]


def test_show_history_stops_on_empty_page():
    seen = []
    t = Tautulli("http://t", "k", transport=httpx.MockTransport(_show_handler(5000, seen, empty_after=1000)))
    assert len(t.show_history(1, "2")) == 1000 and len(seen) == 2


def test_show_history_error_raises_api_error():
    import pytest
    from recommender.clients.base import ApiError

    def handler(req):
        return httpx.Response(200, json={"response": {"result": "error", "message": "nope"}})
    t = Tautulli("http://t", "k", transport=httpx.MockTransport(handler))
    with pytest.raises(ApiError):
        t.show_history(1, "2")


def test_show_history_drops_rows_outside_the_filter():
    """A Tautulli that ignored the filter must not attribute other shows or people to this pair."""
    def handler(req):
        rows = [{"user_id": 1, "grandparent_rating_key": "2"}, {"user_id": 1, "grandparent_rating_key": 3},
                {"user_id": "9", "grandparent_rating_key": "2"}, {"user_id": "1", "grandparent_rating_key": 2}]
        return httpx.Response(200, json={"response": {"result": "success", "data": {
            "recordsFiltered": 4, "data": rows}}})
    t = Tautulli("http://t", "k", transport=httpx.MockTransport(handler))
    assert len(t.show_history(1, "2")) == 2
