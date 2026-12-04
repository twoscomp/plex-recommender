"""discord-ask T4: the Seerr client for ask (plan §2.6, spec A6.3, A6.6, A6.12). No network."""

import logging

import httpx
import pytest
from ask_seerr_fake import KEY, SHAPES, FakeSeerr

from recommender.clients.base import ApiError
from recommender.clients.seerr import SeerrAsk


def answer(status, body=None):
    return lambda req: httpx.Response(status, json=body if body is not None else {})


def test_create_always_sends_x_api_user():
    f = FakeSeerr(answer(201, SHAPES["created_approved"]))
    out = f.client().create_request(12, "movie", 9001)
    p = f.posts()[0]
    assert p["path"] == "/api/v1/request" and p["headers"]["x-api-user"] == "12" and p["headers"]["x-api-key"] == KEY
    assert p["json"] == {"mediaType": "movie", "mediaId": 9001, "is4k": False}
    assert (out.outcome, out.request_id) == ("filed_approved", 501)


@pytest.mark.parametrize("uid", [None, 0, -3, "12", 12.0, True])
def test_refuses_without_user_id(uid):
    f = FakeSeerr(answer(201, SHAPES["created_approved"]))
    with pytest.raises(ValueError):
        f.client().create_request(uid, "movie", 9001)
    assert f.seen == []                                          # nothing sent


@pytest.mark.parametrize("args", [("book", 1, None), ("movie", 0, None), ("movie", "9001", None),
                                  ("tv", 8001, None), ("tv", 8001, []), ("tv", 8001, [0]), ("tv", 8001, ["1"]),
                                  ("movie", 9001, [1])])
def test_refuses_malformed_titles_before_sending(args):
    f = FakeSeerr(answer(201, SHAPES["created_approved"]))
    with pytest.raises(ValueError):
        f.client().create_request(12, *args)
    assert f.seen == []


def test_never_sends_userid_or_ignorequota():
    f = FakeSeerr(answer(201, SHAPES["created_pending"]))
    f.client().create_request(12, "tv", 8001, [2, 1, 2])
    body = f.posts()[0]["json"]
    assert set(body) == {"mediaType", "mediaId", "is4k", "seasons"}
    for k in ("userId", "ignoreQuota", "serverId", "profileId", "rootFolder"):
        assert k not in body


def test_tv_body_explicit_seasons():
    f = FakeSeerr(answer(201, SHAPES["created_pending"]))
    out = f.client().create_request(12, "tv", 8001, [2, 1])
    assert f.posts()[0]["json"]["seasons"] == [1, 2] and f.posts()[0]["json"]["seasons"] != "all"
    assert out.outcome == "filed_pending"


def test_no_post_retry():
    f = FakeSeerr(answer(503, {"message": "busy"}))
    out = f.client().create_request(12, "movie", 9001)
    assert len(f.posts()) == 1 and (out.outcome, out.reason) == ("failed", "server_error")


@pytest.mark.parametrize("case,expect", [
    ((201, SHAPES["created_approved"]), ("filed_approved", None)),
    ((201, SHAPES["created_pending"]), ("filed_pending", None)),
    ((201, {**SHAPES["created_approved"], "status": 3}), ("filed_pending", None)),     # never "on its way"
    ((202, {"message": "No seasons available to request"}), ("skipped", "nothing_left")),
    ((403, {"message": "Movie Quota exceeded."}), ("refused", "quota")),
    ((403, {"message": "Series Quota exceeded."}), ("refused", "quota")),
    ((403, {"message": "You do not have permission to make movie requests."}), ("refused", "permission")),
    ((403, {"message": "This media is blocklisted."}), ("refused", "blocked")),
    ((403, {"message": "something new"}), ("refused", "refused")),
    ((409, {"message": "Request for this media already exists."}), ("skipped", "already_requested")),
    ((401, {"message": "You must be logged in"}), ("failed", "user_unusable")),
    ((500, {"message": "boom"}), ("failed", "server_error")),
    ((400, {"message": "bad"}), ("failed", "rejected")),
], ids=["201_approved", "201_pending", "201_other", "202", "403_quota_movie", "403_quota_tv", "403_permission",
        "403_blocklisted", "403_other", "409", "401", "500", "400"])
def test_outcome_mapping(case, expect):
    f = FakeSeerr(answer(*case))
    out = f.client().create_request(12, "movie", 9001)
    assert (out.outcome, out.reason) == expect and out.status == case[0]


def test_outcome_mapping_timeout_and_connect():
    connect = FakeSeerr(lambda req: httpx.ConnectError("refused", request=req))
    assert (connect.client().create_request(12, "movie", 9001).outcome) == "failed"
    timeout = FakeSeerr(lambda req: httpx.ReadTimeout("slow", request=req))
    out = timeout.client().create_request(12, "movie", 9001)
    assert (out.outcome, out.reason) == ("unknown", "timeout")       # sent: it may exist
    assert len(timeout.posts()) == 1
    notjson = FakeSeerr(lambda req: httpx.Response(201, content=b"<html>"))
    assert notjson.client().create_request(12, "movie", 9001).outcome == "unknown"


def test_requested_by_mismatch_failed():
    f = FakeSeerr(answer(201, {**SHAPES["created_approved"], "requestedBy": {"id": 1, "email": "admin@example.invalid"}}))
    out = f.client().create_request(12, "movie", 9001)
    assert (out.outcome, out.reason, out.request_id) == ("failed", "wrong_user", 501)
    f2 = FakeSeerr(answer(201, {"id": 7, "status": 2}))                # no requestedBy at all
    assert f2.client().create_request(12, "movie", 9001).reason == "wrong_user"


def test_bodies_never_logged_or_in_exceptions(caplog):
    caplog.set_level(logging.DEBUG)
    email = "viewer12@example.invalid"
    f = FakeSeerr(answer(201, SHAPES["created_approved"]))
    out = f.client().create_request(12, "movie", 9001)
    assert email not in repr(out)
    bad = FakeSeerr(answer(500, {"message": email, "key": KEY}))
    c = bad.client()
    for call in (lambda: c.quota(12), lambda: c.media("movie", 9001), lambda: c.user_requests(12)):
        with pytest.raises(ApiError) as e:
            call()
        assert email not in str(e.value) and KEY not in str(e.value) and e.value.__cause__ is None
    notjson = FakeSeerr(lambda req: httpx.Response(200, content=email.encode()))
    with pytest.raises(ApiError) as e:
        notjson.client().quota(12)
    assert email not in str(e.value)
    for r in caplog.records:
        assert email not in r.getMessage() and KEY not in r.getMessage() and "12" not in r.getMessage().split()


def test_quota_unlimited_and_limited():
    f = FakeSeerr(answer(200, SHAPES["quota_limited"]))
    assert f.client().quota(12)["tv"]["remaining"] == 3
    assert f.seen[0]["path"] == "/api/v1/user/12/quota"
    with pytest.raises(ValueError):
        f.client().quota(0)
    lst = FakeSeerr(answer(200, [1, 2]))
    with pytest.raises(ApiError):
        lst.client().quota(12)


def test_media_404_is_empty_and_errors_raise():
    assert FakeSeerr(answer(404)).client().media("movie", 9001) == {}
    with pytest.raises(ApiError):
        FakeSeerr(answer(503)).client().media("tv", 8001)
    with pytest.raises(ApiError):
        FakeSeerr(lambda req: httpx.ConnectError("x", request=req)).client().media("tv", 8001)
    with pytest.raises(ValueError):
        FakeSeerr().client().media("person", 1)


def test_user_requests_filtered_by_link():
    rows = [SHAPES["created_approved"], SHAPES["created_pending"],
            {**SHAPES["created_approved"], "id": 600, "requestedBy": {"id": 99, "email": "other@example.invalid"}},
            {"id": 601, "status": 1, "media": {"mediaType": "person"}, "requestedBy": {"id": 12}}]
    f = FakeSeerr(answer(200, {"pageInfo": {"results": 4}, "results": rows}))
    got = f.client().user_requests(12, take=10)
    assert [r["id"] for r in got] == [501, 502]
    assert got[1] == {"id": 502, "status": 1, "media_type": "tv", "tmdb_id": 8001, "media_status": 2, "seasons": [1, 2],
                      "created_at": None}
    assert all("email" not in str(r) for r in got)
    s = f.seen[0]
    assert s["params"] == {"requestedBy": "12", "take": "10", "sort": "added", "filter": "all"}
    assert s["headers"]["x-api-user"] == "12"


def test_client_has_no_retries_and_short_timeout():
    c = SeerrAsk("http://seerr.test", KEY)
    assert c.retries == 0 and c.http.timeout.read == 15


# --- T4 tester additions: edge cases around the same criteria ---------------------------------------------------

@pytest.mark.parametrize("exc,expect", [
    (httpx.ConnectTimeout("t"), ("failed", "unreachable")),          # never reached Seerr
    (httpx.ConnectError("c"), ("failed", "unreachable")),
    (httpx.ReadTimeout("t"), ("unknown", "timeout")),                # sent: may exist
    (httpx.ReadError("r"), ("unknown", "timeout")),
    (httpx.RemoteProtocolError("p"), ("unknown", "timeout")),
    (httpx.WriteTimeout("w"), ("unknown", "timeout")),
])
def test_transport_errors_classified_and_never_retried(exc, expect):
    f = FakeSeerr(lambda req: exc)
    out = f.client().create_request(12, "tv", 8001, [1])
    assert (out.outcome, out.reason) == expect and len(f.posts()) == 1


@pytest.mark.parametrize("by", ["12", None, {}, [], 12.5, True, 13])
def test_requested_by_id_must_be_exactly_the_int(by):
    f = FakeSeerr(answer(201, {"id": 5, "status": 2, "requestedBy": {"id": by}}))
    out = f.client().create_request(12, "movie", 9001)
    assert (out.outcome, out.reason) == ("failed", "wrong_user")


def test_201_list_body_is_unknown_not_a_crash():
    out = FakeSeerr(answer(201, [1])).client().create_request(12, "movie", 9001)
    assert (out.outcome, out.reason) == ("unknown", "unreadable")      # created, but unreadable: reconciled later


def test_201_pending_without_int_id_still_filed():
    f = FakeSeerr(answer(201, {"id": "x", "status": 1, "requestedBy": {"id": 12}}))
    out = f.client().create_request(12, "movie", 9001)
    assert (out.outcome, out.request_id) == ("filed_pending", None)


@pytest.mark.parametrize("status", [301, 404, 422, 429])
def test_other_statuses_fail_without_retry(status):
    f = FakeSeerr(answer(status, {"message": "x"}))
    out = f.client().create_request(12, "movie", 9001)
    assert out.outcome == "failed" and len(f.posts()) == 1


def test_403_with_non_json_or_odd_body_is_refused_generic():
    for resp in (httpx.Response(403, content=b"<html>no</html>"), httpx.Response(403, json=[1]),
                 httpx.Response(403, json={"message": None}), httpx.Response(403, json=None)):
        out = FakeSeerr(lambda req, r=resp: r).client().create_request(12, "movie", 9001)
        assert (out.outcome, out.reason) == ("refused", "refused")


def test_403_quota_wins_over_permission_wording():
    f = FakeSeerr(answer(403, {"message": "Movie Quota exceeded. You do not have permission"}))
    assert f.client().create_request(12, "movie", 9001).reason == "quota"


def test_outcome_never_carries_seerr_text():
    f = FakeSeerr(answer(403, {"message": "secret@example.invalid quota"}))
    out = f.client().create_request(12, "movie", 9001)
    assert "secret" not in repr(out)


def test_reads_send_the_key_and_requests_read_acts_as_the_user():
    f = FakeSeerr(answer(200, {"results": []}))
    c = f.client()
    c.user_requests(12)
    c.quota(12)
    assert all(s["headers"]["x-api-key"] == KEY for s in f.seen)
    assert f.seen[0]["headers"]["x-api-user"] == "12"


@pytest.mark.parametrize("body", [[], None, {"results": None}, {"results": "x"}, {}])
def test_user_requests_odd_shape_raises(body):
    """A changed shape is never read as "no requests" (the follow-up would give up on every row; T12 review)."""
    with pytest.raises(ApiError):
        FakeSeerr(answer(200, body)).client().user_requests(12)


def test_user_requests_skips_junk_rows():
    assert FakeSeerr(answer(200, {"results": [None, 3, "a"]})).client().user_requests(12) == []


@pytest.mark.parametrize("uid", [None, 0, -1, "12", True])
def test_user_requests_refuses_bad_id_before_sending(uid):
    f = FakeSeerr(answer(200, {"results": []}))
    with pytest.raises(ValueError):
        f.client().user_requests(uid)
    assert f.seen == []


def test_user_requests_row_without_tmdb_or_seasons_dropped_or_reduced():
    rows = [{"id": 1, "status": 2, "media": {"mediaType": "movie"}, "requestedBy": {"id": 12}},          # no tmdbId
            {"id": 2, "status": 2, "media": {"mediaType": "tv", "tmdbId": 5, "status": 3}, "requestedBy": {"id": 12},
             "seasons": [{"seasonNumber": 2}, {"seasonNumber": "x"}, None, {"seasonNumber": 1}]},
            {"id": 3, "status": 2, "media": None, "requestedBy": {"id": 12}},
            {"id": 4, "status": 2, "media": {"mediaType": "movie", "tmdbId": 6}, "requestedBy": None}]
    got = FakeSeerr(answer(200, {"results": rows})).client().user_requests(12)
    assert [(r["id"], r["seasons"]) for r in got] == [(2, [1, 2])]


def test_media_non_json_and_list_bodies():
    with pytest.raises(ApiError):
        FakeSeerr(lambda req: httpx.Response(200, content=b"<html>")).client().media("movie", 1)
    with pytest.raises(ApiError):                                       # never read as "not here"
        FakeSeerr(answer(200, [1])).client().media("movie", 1)


def test_quota_403_raises_status_only():
    with pytest.raises(ApiError) as e:
        FakeSeerr(answer(403, {"message": "viewer12@example.invalid"})).client().quota(12)
    assert "viewer12" not in str(e.value) and e.value.status == 403


def test_error_messages_hide_transport_detail_and_cause():
    c = FakeSeerr(lambda req: httpx.ConnectError(f"cannot reach {req.url}", request=req)).client()
    with pytest.raises(ApiError) as e:
        c.quota(12)
    assert "seerr.test" not in str(e.value) and e.value.__cause__ is None and e.value.__suppress_context__


# --- T4 review fixes ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirect_on_post_not_followed(status):
    f = FakeSeerr(lambda req: httpx.Response(status, headers={"Location": "http://elsewhere.test/api/v1/request"}))
    out = f.client().create_request(12, "movie", 9001)
    assert len(f.seen) == 1 and f.seen[0]["path"] == "/api/v1/request"    # no re-POST, nothing to another host
    assert (out.outcome, out.reason) == ("failed", "rejected")


def test_redirect_on_read_raises():
    f = FakeSeerr(lambda req: httpx.Response(302, headers={"Location": "http://elsewhere.test/"}))
    with pytest.raises(ApiError):
        f.client().quota(12)
    assert len(f.seen) == 1


def test_504_may_have_been_filed():
    out = FakeSeerr(answer(504)).client().create_request(12, "movie", 9001)
    assert (out.outcome, out.reason) == ("unknown", "timeout")


@pytest.mark.parametrize("exc,expect", [
    (lambda r: httpx.ConnectError("x", request=r), ("failed", "unreachable")),
    (lambda r: httpx.ConnectTimeout("x", request=r), ("failed", "unreachable")),
    (lambda r: httpx.WriteTimeout("x", request=r), ("unknown", "timeout")),
    (lambda r: httpx.RemoteProtocolError("x", request=r), ("unknown", "timeout")),
    (lambda r: httpx.DecodingError("x", request=r), ("unknown", "timeout")),
])
def test_transport_errors_classified(exc, expect):
    f = FakeSeerr(lambda req: exc(req))
    out = f.client().create_request(12, "movie", 9001)
    assert (out.outcome, out.reason) == expect and len(f.posts()) == 1


def test_read_http_errors_status_only():
    f = FakeSeerr(lambda req: httpx.DecodingError("body with viewer12@example.invalid", request=req))
    with pytest.raises(ApiError) as e:
        f.client().quota(12)
    assert "example" not in str(e.value)


def test_media_is_reduced_no_people():
    page = {"id": 9001, "mediaInfo": {"status": 2, "ratingKey": "5", "requests": [
        {"status": 1, "is4k": False, "requestedBy": {"id": 3, "email": "a@example.invalid"},
         "modifiedBy": {"email": "b@example.invalid"}, "seasons": [{"seasonNumber": 1, "status": 1, "x": 1}]}]},
            "seasons": [{"seasonNumber": 1, "episodeCount": 8, "airDate": "2021-01-01", "overview": "long"}]}
    got = FakeSeerr(answer(200, page)).client().media("tv", 9001)
    assert "example" not in str(got)
    assert got["mediaInfo"]["requests"] == [{"status": 1, "is4k": False, "seasons": [{"seasonNumber": 1, "status": 1}]}]
    assert got["seasons"] == [{"seasonNumber": 1, "episodeCount": 8, "airDate": "2021-01-01"}]


def test_user_requests_malformed_rows_skipped():
    rows = [{"id": 1, "requestedBy": "12", "media": {}}, {"id": 2, "requestedBy": {"id": 12}, "media": "x"},
            {"id": 3, "requestedBy": {"id": 12}, "media": {"mediaType": "movie", "tmdbId": "abc"}},
            {"id": 4, "requestedBy": {"id": 12}, "media": {"mediaType": "movie", "tmdbId": True}},
            SHAPES["created_approved"]]
    got = FakeSeerr(answer(200, {"results": rows})).client().user_requests(12)
    assert [r["id"] for r in got] == [501]


def test_wrong_user_request_id_guarded():
    out = FakeSeerr(answer(201, {"id": "x", "status": 2, "requestedBy": {"id": 1}})).client().create_request(12, "movie", 9001)
    assert (out.outcome, out.reason, out.request_id) == ("failed", "wrong_user", None)


# --- users_list (T10) ---------------------------------------------------------------------------------------


def _users(n, start=0):
    return [{"id": start + i + 1, "plexId": 7000 + start + i, "displayName": f"User{start + i}", "email": f"u{start + i}@example.test",
             "plexUsername": f"pu{start + i}", "username": None, "jellyfinUsername": "x", "avatar": "http://a"}
            for i in range(n)]


def test_users_list_pages_and_drops_emails():
    def route(req):
        skip = int(req.url.params.get("skip", 0))
        return httpx.Response(200, json={"pageInfo": {"results": 230}, "results": _users(min(100, 230 - skip), skip)})
    f = FakeSeerr(route)
    out = f.client().users_list()
    assert len(out) == 230 and len({u["id"] for u in out}) == 230
    assert [(s["params"]["take"], s["params"]["skip"]) for s in f.seen] == [("100", "0"), ("100", "100"), ("100", "200")]
    assert all(set(u) == {"id", "plexId", "displayName", "plexUsername", "username"} for u in out)
    assert "example.test" not in repr(out) and "avatar" not in repr(out)
    assert all("x-api-user" not in s["headers"] and s["method"] == "GET" for s in f.seen)


def test_users_list_short_or_odd_lists_raise():
    """A partial list could miss a second account with the same Plex id: it raises, never returns part (T10 review)."""
    for body in ({"pageInfo": {"results": 999}, "results": []}, ["not", "a", "dict"], {"results": [1, "x"]},
                 {"pageInfo": {"results": 2}, "results": [_users(1)[0], _users(1)[0]]}):
        f = FakeSeerr(lambda req, body=body: httpx.Response(200, json=body))
        with pytest.raises(ApiError):
            f.client().users_list()
        assert len(f.seen) == 1


@pytest.mark.parametrize("status", [401, 403, 500, 503])
def test_users_list_errors_raise_api_error(status):
    f = FakeSeerr(lambda req: httpx.Response(status, json={"message": "no", "email": "leak@example.test"}))
    with pytest.raises(ApiError) as e:
        f.client().users_list()
    assert e.value.status == status and "leak@example.test" not in str(e.value) and KEY not in str(e.value)


def test_users_list_unreachable_error_hides_details():
    f = FakeSeerr(lambda req: httpx.ConnectError("boom http://seerr.test key"))
    with pytest.raises(ApiError) as e:
        f.client().users_list()
    assert KEY not in str(e.value)
