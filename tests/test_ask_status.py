"""discord-ask T4: statuses, seasons to request and the quota (plan §2.6, spec A4.3, A6.7-A6.9b). No network."""

import copy
import datetime as dt

import pytest
from ask_seerr_fake import SHAPES

from recommender.ask.status import (REQUESTABLE, Quota, TitleStatus, cost, season_range, seasons_to_request,
                                    title_status, watch_url)

TODAY = dt.date(2026, 12, 9)
MACHINE = "a" * 40


def movie(ms=None, requests=(), rating_key=None):
    return {"id": 9001, "mediaInfo": None if ms is None and not requests else
            {"status": ms, "ratingKey": rating_key, "requests": list(requests)}}


def tv(mi=None):
    page = copy.deepcopy(SHAPES["tv_page"])
    page["mediaInfo"] = mi
    return page


@pytest.mark.parametrize("media,expect", [
    ({}, "not_here"),                                       # Seerr doesn't know it
    (movie(), "not_here"),
    (movie(1), "not_here"),
    (movie(7), "not_here"),                                 # deleted (Maintainerr): requestable again
    (movie(2), "pending"),
    (movie(1, [{"status": 1}]), "pending"),
    (movie(3), "approved"),
    (movie(1, [{"status": 2}]), "approved"),
    (movie(1, [{"status": 3}]), "not_here"),                # declined request: not here
    (movie(1, [{"status": 2, "is4k": True}]), "not_here"),  # a 4K request isn't ours
    (movie(5, rating_key="123"), "available"),
    (movie(6), "blocked"),
    (movie(99), "unknown"),
])
def test_status_values_all(media, expect):
    assert title_status(media, "movie", TODAY).status == expect


def test_partial_show_and_season_range():
    mi = {"status": 4, "ratingKey": "77", "seasons": [{"seasonNumber": 1, "status": 5}, {"seasonNumber": 2, "status": 5}],
          "requests": []}
    ts = title_status(tv(mi), "tv", TODAY)
    assert ts.status == "partial" and ts.available_seasons == (1, 2) and ts.aired_seasons == 3
    assert season_range(ts) == "seasons 1-2 of 3"
    assert ts.seasons == (3,) and "partial" in REQUESTABLE
    assert season_range(TitleStatus("partial", (2,), 5)) == "season 2 of 5"
    assert season_range(TitleStatus("partial", (1, 3), 5)) == "seasons 1, 3 of 5"
    assert season_range(TitleStatus("not_here")) == "some seasons"     # never blank for a partial show


def test_seasons_aired_minus_existing():
    assert seasons_to_request(tv(), TODAY) == [1, 2, 3]       # no season 0, no empty, future or undated seasons
    mi = {"status": 4, "seasons": [{"seasonNumber": 1, "status": 5}, {"seasonNumber": 2, "status": 7}],
          "requests": [{"status": 1, "seasons": [{"seasonNumber": 3}]}]}
    assert seasons_to_request(tv(mi), TODAY) == [2]           # 1 available, 3 requested; deleted 2 is requestable
    declined = {"status": 1, "seasons": [], "requests": [{"status": 3, "seasons": [{"seasonNumber": 1}]}]}
    assert seasons_to_request(tv(declined), TODAY) == [1, 2, 3]
    assert seasons_to_request(tv(), dt.date(2022, 6, 1)) == [1, 2]
    assert title_status(tv(), "tv", TODAY).seasons == (1, 2, 3)


def test_blocked_and_available_offer_no_seasons():
    assert title_status(tv({"status": 6}), "tv", TODAY).seasons == ()
    full = {"status": 5, "seasons": [{"seasonNumber": n, "status": 5} for n in (1, 2, 3)]}
    assert title_status(tv(full), "tv", TODAY).seasons == ()


def test_quota_unlimited_and_limited():
    q = Quota.from_seerr(SHAPES["quota_limited"])
    assert (q.movie_limit, q.movie_left, q.tv_limit, q.tv_left) == (7, 5, 7, 3)
    assert q.fits(5, 3) and not q.fits(6, 0) and not q.fits(0, 4)
    assert q.over_by(6, 5) == (1, 2)
    assert q.too_many_seasons(8) and not q.too_many_seasons(7)
    u = Quota.from_seerr(SHAPES["quota_unlimited"])
    assert u.movie_left is None and u.tv_left is None and u.fits(100, 100) and not u.too_many_seasons(50)
    r = Quota.from_seerr({"movie": {"limit": 7, "remaining": 4, "restricted": True}, "tv": {"limit": 7, "remaining": -2}})
    assert r.movie_left == 0 and r.tv_left == 0
    for junk in ({"movie": {"limit": "7", "remaining": 3}, "tv": {"limit": 7}}, {"movie": {"limit": 7}, "tv": "x"},
                 {"movie": {"limit": True}, "tv": {"limit": 7}}, {"movie": {"limit": -1}, "tv": {"limit": 7}}):
        with pytest.raises(ValueError):                              # can't read it: no requests offered
            Quota.from_seerr(junk)


def test_cost():
    assert cost("movie", ()) == (1, 0)
    assert cost("tv", (1, 2, 3)) == (0, 3)


def test_watch_link_shared_with_digest():
    ts = title_status(movie(5, rating_key="12345"), "movie", TODAY)
    assert watch_url(ts, MACHINE) == f"https://app.plex.tv/desktop/#!/server/{MACHINE}/details?key=%2Flibrary%2Fmetadata%2F12345"
    assert watch_url(ts, None) is None
    assert watch_url(title_status(movie(5, rating_key="12; drop"), "movie", TODAY), MACHINE) is None
    assert watch_url(title_status(movie(3, rating_key="123"), "movie", TODAY), MACHINE) is None   # not on Plex yet


def test_requester_never_read():
    m = movie(1, [{"status": 1, "requestedBy": {"id": 99, "displayName": "Someone", "email": "x@example.invalid"}}])
    ts = title_status(m, "movie", TODAY)
    assert "Someone" not in repr(ts) and "example" not in repr(ts)


# --- T4 tester additions ---------------------------------------------------------------------------------------

def _seasons_page(seasons, mi=None):
    page = tv(mi)
    page["seasons"] = seasons
    return page


def test_air_date_boundaries_and_bad_dates():
    s = [{"seasonNumber": 1, "episodeCount": 3, "airDate": "2026-12-09"},               # today: aired
         {"seasonNumber": 2, "episodeCount": 3, "airDate": "2026-12-10"},               # tomorrow: not yet
         {"seasonNumber": 3, "episodeCount": 3, "airDate": "2020-01-01T00:00:00.000Z"},  # datetime string
         {"seasonNumber": 4, "episodeCount": 3, "airDate": "garbage"},
         {"seasonNumber": 5, "episodeCount": 3, "airDate": None},
         {"seasonNumber": 6, "episodeCount": 0, "airDate": "2020-01-01"},
         {"seasonNumber": 0, "episodeCount": 9, "airDate": "2010-01-01"},
         {"seasonNumber": -1, "episodeCount": 9, "airDate": "2010-01-01"},
         {"seasonNumber": "7", "episodeCount": 3, "airDate": "2010-01-01"},
         {"seasonNumber": 1, "episodeCount": 3, "airDate": "2026-12-09"},               # duplicate row
         None, "x"]
    assert seasons_to_request(_seasons_page(s), TODAY) == [1, 3]


@pytest.mark.parametrize("st", [2, 3, 4, 5, 6])
def test_season_in_any_status_but_unknown_or_deleted_is_not_requested(st):
    mi = {"status": 4, "seasons": [{"seasonNumber": 1, "status": st}], "requests": []}
    assert 1 not in seasons_to_request(tv(mi), TODAY)


def test_season_status_unknown_is_requestable():
    mi = {"status": 4, "seasons": [{"seasonNumber": 1, "status": 1}], "requests": []}
    assert 1 in seasons_to_request(tv(mi), TODAY)


def test_approved_request_seasons_and_4k_and_failed_requests():
    mi = {"status": 1, "seasons": [], "requests": [
        {"status": 2, "seasons": [{"seasonNumber": 1}]},                      # approved: excluded
        {"status": 2, "is4k": True, "seasons": [{"seasonNumber": 2}]},        # 4K: not ours
        {"status": 4, "seasons": [{"seasonNumber": 3}]},                      # failed: Seerr still counts it
        {"status": 5, "seasons": [{"seasonNumber": 2}]}]}                     # completed: no hold
    assert seasons_to_request(tv(mi), TODAY) == [2]


def test_partial_show_with_aired_seasons_seerr_lacks_is_requestable():
    mi = {"status": 4, "ratingKey": "9", "seasons": [{"seasonNumber": 1, "status": 5}], "requests": []}
    ts = title_status(tv(mi), "tv", TODAY)
    assert ts.status in REQUESTABLE and ts.seasons == (2, 3)
    assert cost("tv", ts.seasons) == (0, 2)


def test_partial_show_with_nothing_left_to_request_has_no_seasons():
    mi = {"status": 4, "seasons": [{"seasonNumber": 1, "status": 5}, {"seasonNumber": 2, "status": 5},
                                   {"seasonNumber": 3, "status": 2}], "requests": []}
    ts = title_status(tv(mi), "tv", TODAY)
    assert ts.status == "partial" and ts.seasons == ()


def test_partial_show_with_pending_request_on_the_rest_has_no_seasons():
    mi = {"status": 4, "seasons": [{"seasonNumber": 1, "status": 5}],
          "requests": [{"status": 1, "seasons": [{"seasonNumber": 2}, {"seasonNumber": 3}]}]}
    assert title_status(tv(mi), "tv", TODAY).seasons == ()


def test_approved_beats_pending_and_available_beats_requests():
    both = movie(1, [{"status": 1}, {"status": 2}])
    assert title_status(both, "movie", TODAY).status == "approved"
    assert title_status(movie(5, [{"status": 2}], rating_key="1"), "movie", TODAY).status == "available"
    assert title_status(movie(6, [{"status": 2}]), "movie", TODAY).status == "blocked"


@pytest.mark.parametrize("media", [{"mediaInfo": "x"}, {"mediaInfo": []}, {"mediaInfo": {"requests": "x"}},
                                   {"mediaInfo": {"requests": [None, 5], "seasons": [None]}}, {"seasons": "x"}])
def test_junk_pages_do_not_crash(media):
    for kind in ("movie", "tv"):
        assert title_status(media, kind, TODAY).status in ("not_here", "unknown")


def test_unknown_media_status_is_not_requestable():
    ts = title_status(movie(42), "movie", TODAY)
    assert ts.status == "unknown" and ts.status not in REQUESTABLE


def test_movie_page_has_no_seasons():
    assert title_status(movie(), "movie", TODAY).seasons == ()


def test_season_range_when_aired_count_is_stale():
    assert season_range(TitleStatus("partial", (1, 2, 3), 2)) == "seasons 1-3 of 3"


def test_watch_link_only_for_available_and_partial():
    for st, ok in (("available", True), ("partial", True), ("approved", False), ("pending", False),
                   ("not_here", False), ("blocked", False), ("unknown", False)):
        ts = TitleStatus(st, rating_key="55")
        assert (watch_url(ts, MACHINE) is not None) is ok
    assert watch_url(TitleStatus("available"), MACHINE) is None            # no ratingKey
    assert watch_url(TitleStatus("available", rating_key="55"), "") is None


def test_quota_missing_remaining_with_a_limit_fails_safe():
    q = Quota.from_seerr({"movie": {"limit": 5}, "tv": {"limit": 5, "remaining": None}})
    assert q.movie_left == 0 and q.tv_left == 0 and not q.fits(1, 0)


def test_quota_remaining_above_limit_is_capped_and_zero_limit_unlimited():
    q = Quota.from_seerr({"movie": {"limit": 3, "remaining": 99}, "tv": {"limit": 0, "remaining": 0}})
    assert q.movie_left == 3 and q.tv_left is None and q.tv_limit is None


@pytest.mark.parametrize("body", [{}, {"movie": None, "tv": None}, [], None, {"movie": {}, "tv": {}}])
def test_quota_odd_body_fails_closed(body):
    with pytest.raises(ValueError):
        Quota.from_seerr(body)


def test_quota_fits_boundaries_and_over_by_unlimited_side():
    q = Quota(7, 2, None, None)
    assert q.fits(2, 99) and not q.fits(3, 0) and q.over_by(5, 50) == (3, 0)
    assert not q.too_many_seasons(10 ** 6)


# --- T4 review fixes ----------------------------------------------------------------------------------------


def test_requestable_rule_unaired_and_nothing_left():
    unaired = copy.deepcopy(SHAPES["tv_page"])
    unaired["seasons"] = [{"seasonNumber": 1, "episodeCount": 8, "airDate": "2027-05-01"}]
    ts = title_status(unaired, "tv", TODAY)
    assert ts.status == "not_here" and not ts.requestable
    no_seasons = {"id": 1, "mediaInfo": None}
    assert not title_status(no_seasons, "tv", TODAY).requestable
    full = {"status": 4, "seasons": [{"seasonNumber": n, "status": 5} for n in (1, 2, 3)], "requests": []}
    assert not title_status(tv(full), "tv", TODAY).requestable                  # every aired season is there
    rest_pending = {"status": 4, "seasons": [{"seasonNumber": 1, "status": 5}],
                    "requests": [{"status": 1, "seasons": [{"seasonNumber": 2}, {"seasonNumber": 3}]}]}
    ts = title_status(tv(rest_pending), "tv", TODAY)
    assert ts.status == "partial" and not ts.requestable
    assert title_status(tv(), "tv", TODAY).requestable
    assert title_status(movie(), "movie", TODAY).requestable
    assert not title_status(movie(5, rating_key="1"), "movie", TODAY).requestable


def test_failed_request_counts_as_existing():
    m = title_status(movie(1, [{"status": 4}]), "movie", TODAY)
    assert m.status == "requested" and not m.requestable                        # Seerr would answer 409
    mi = {"status": 1, "seasons": [], "requests": [{"status": 4, "seasons": [{"seasonNumber": 1}]}]}
    assert title_status(tv(mi), "tv", TODAY).seasons == (2, 3)


def test_quota_limit_without_remaining_is_nothing_left():
    q = Quota.from_seerr({"movie": {"limit": 7}, "tv": {"limit": 0}})
    assert q.movie_left == 0 and q.tv_left is None and not q.fits(1, 0)
