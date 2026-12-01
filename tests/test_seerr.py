"""T16b (from the T4 test pass): Seerr `requests()` pages by rows received and never returns a partial list."""

import httpx
import pytest

from recommender.clients.base import ApiError
from recommender.clients.seerr import Seerr


def server(rows, *, page_size=None, ignore_skip=False, stop_at=None):
    calls = []

    def handler(req):
        assert req.url.path == "/api/v1/request"
        take, skip = int(req.url.params["take"]), int(req.url.params["skip"])
        calls.append((take, skip))
        if ignore_skip:
            skip = 0
        n = min(take, page_size or take)
        page = rows[skip:skip + n] if stop_at is None or skip < stop_at else []
        return httpx.Response(200, json={"pageInfo": {"results": len(rows)}, "results": page})

    return Seerr("http://seerr", "k", transport=httpx.MockTransport(handler), retries=0), calls


REQS = [{"id": i, "media": {"tmdbId": 5000 + i}} for i in range(1, 251)]


@pytest.mark.parametrize("n", [0, 1, 100, 101, 250])
def test_requests_all_pages(n):
    seerr, calls = server(REQS[:n])
    assert [r["id"] for r in seerr.requests()] == [r["id"] for r in REQS[:n]]
    assert all(take == 100 for take, _ in calls)


def test_requests_complete_when_server_caps_page_size():
    seerr, calls = server(REQS, page_size=30)                     # asks for 100, gets 30 at a time
    assert [r["id"] for r in seerr.requests()] == [r["id"] for r in REQS]
    assert [skip for _, skip in calls][:3] == [0, 30, 60]         # advances by rows received


def test_requests_short_list_raises():
    seerr, _ = server(REQS, stop_at=100)
    with pytest.raises(ApiError, match="stopped at 100 of 250"):
        seerr.requests()


def test_requests_server_ignoring_skip_raises():
    seerr, _ = server(REQS[:150], ignore_skip=True)
    with pytest.raises(ApiError, match="repeated requests"):
        seerr.requests()



def test_request_added_mid_read_is_tolerated_by_one_reread():
    """Seerr lists newest first: a request added after page 1 shifts page 2 by one (a repeat). The
    list is read again once, consistently, instead of failing the Monday run."""
    rows = [{"id": i} for i in range(150, 0, -1)]                 # newest first
    state = {"calls": 0}

    def handler(req):
        take, skip = int(req.url.params["take"]), int(req.url.params["skip"])
        state["calls"] += 1
        if state["calls"] == 2:                                   # a new request arrives between pages
            rows.insert(0, {"id": 151})
        return httpx.Response(200, json={"pageInfo": {"results": len(rows)}, "results": rows[skip:skip + take]})

    seerr = Seerr("http://seerr", "k", transport=httpx.MockTransport(handler), retries=0)
    out = seerr.requests()
    assert [r["id"] for r in out] == list(range(151, 0, -1)) and state["calls"] == 4


def test_users_short_list_reread_once_then_raises():
    calls = []

    def handler(req):
        skip = int(req.url.params["skip"])
        calls.append(skip)
        rows = [{"id": i} for i in range(1, 51)] if skip == 0 else []
        return httpx.Response(200, json={"pageInfo": {"results": 120}, "results": rows})

    seerr = Seerr("http://seerr", "k", transport=httpx.MockTransport(handler), retries=0)
    with pytest.raises(ApiError, match="user list stopped at 50 of 120"):
        seerr.users()
    assert calls == [0, 50, 0, 50]                                # read twice, then refused
