"""resurface T4: snapshot additions in collect. Every service is a small in-memory fake; no network."""

import datetime as dt

import pytest

from recommender.collect import Clients, collect
from recommender.config import Config
from recommender.db import DB

TODAY = dt.date(2026, 12, 7)


class FakePlex:
    def __init__(self, fail_collections=False):
        self.fail_collections, self.member_calls = fail_collections, []

    def section_items(self, sid):
        return {"1": [{"ratingKey": 101, "title": "Movie A", "year": 2001, "addedAt": 1600000000,
                       "Guid": [{"id": "tmdb://11"}]},
                      {"ratingKey": 102, "title": "Movie B", "year": 2002, "addedAt": 1700000000,
                       "Guid": [{"id": "tmdb://12"}]}],
                "2": [{"ratingKey": 201, "title": "Show A", "year": 2010, "addedAt": 1650000000,
                       "Guid": [{"id": "tmdb://21"}, {"id": "tvdb://921"}]}]}[sid]

    def labelled_items(self, sid, label):
        if label == "maintainerr_keep":
            return [{"ratingKey": 101}] if sid == "1" else []
        return []

    def home_hubs(self, sid):
        return [{"identifier": "x", "title": "Popular Now", "collection_key": "13", "home": True},
                {"identifier": "y", "title": "twosclub Movies", "collection_key": "14", "home": True}] if sid == "1" else []

    def collections(self, sid):
        if self.fail_collections:
            raise RuntimeError("plex down")
        return {"1": [{"ratingKey": "11", "title": "Movies - Leaving Soon"}, {"ratingKey": "12", "title": "Movies for Someone"},
                      {"ratingKey": "13", "title": "Popular Now"}, {"ratingKey": "14", "title": "twosclub Movies"},
                      {"ratingKey": "15", "title": "Some Franchise"}],
                "2": [{"ratingKey": "21", "title": "TV Shows - Leaving Soon"}]}[sid]

    def collection_items(self, rk):
        self.member_calls.append(rk)
        return {"11": [{"ratingKey": 102}], "12": [{"ratingKey": 101}], "13": [{"ratingKey": 101}],
                "21": [{"ratingKey": 201}]}.get(rk, [])


class FakeArr:
    def __init__(self, kind):
        self.kind = kind

    def tags(self):
        return {1: "pmm"}

    def movies(self):
        return [{"id": 1, "tmdbId": 11, "title": "Movie A", "year": 2001, "tags": [1], "added": "2021-01-01",
                 "hasFile": True}]

    def series(self):
        return [{"id": 5, "tmdbId": 21, "tvdbId": 921, "title": "Show A", "year": 2010, "tags": [], "added": "2022-01-01",
                 "seasons": [{"seasonNumber": 0, "statistics": {"episodeFileCount": 1, "totalEpisodeCount": 9}},
                             {"seasonNumber": 1, "statistics": {"episodeFileCount": 8, "totalEpisodeCount": 10}}]},
                {"id": 6, "tmdbId": 22, "tvdbId": 922, "title": "Show B", "year": 2011, "tags": [], "added": "2022-01-01"}]

    def exclusions(self):
        return []


class FakeSeerr:
    def requests(self):
        return [{"type": "movie", "media": {"tmdbId": 12}, "requestedBy": {"plexUsername": "u1", "plexId": 7001,
                                                                          "displayName": "Viewer One"},
                 "createdAt": "2026-01-01", "status": 2}]


class FakeTautulli:
    def __init__(self, fail_before=False):
        self.fail_before = fail_before

    def history(self, sid, after):
        return [{"user_id": 1, "user": "u", "media_type": "movie", "rating_key": 101, "guid": "plex://m/a",
                 "title": "Movie A", "date": 1, "percent_complete": 100, "grandparent_title": ""}] if sid == "1" else []

    def history_before(self, sid, before):
        if self.fail_before:
            raise RuntimeError("tautulli down")
        if sid == "1":
            return [{"user_id": 2, "user": "v", "media_type": "movie", "rating_key": 102, "guid": "plex://m/b",
                     "title": "Movie B", "date": 1, "percent_complete": 15, "grandparent_title": ""},
                    {"user_id": 2, "user": "v", "media_type": "movie", "rating_key": 999, "guid": "plex://m/z",
                     "title": "Gone", "date": 1, "percent_complete": 90, "grandparent_title": ""}]
        return [{"user_id": 3, "user": "w", "media_type": "episode", "rating_key": 2011, "grandparent_rating_key": 201,
                 "guid": "plex://e/1", "title": "Ep", "grandparent_title": "Show A", "date": 1, "percent_complete": 9},
                {"user_id": 3, "user": "w", "media_type": "episode", "rating_key": 2012, "grandparent_rating_key": 201,
                 "guid": "plex://e/2", "title": "Ep", "grandparent_title": "Show A", "date": 1, "percent_complete": 10}]


class NoProvider:
    def metadata(self, guid):
        return None


class NoTmdb:
    def __getattr__(self, name):
        def f(*a, **k):
            return {}
        return f


def cfg(per_week=1):
    return Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                  "plex_sections": {"1": "movies", "2": "tv"}, "resurface": {"per_week": per_week}})


def run(tmp_path, per_week=1, **kw):
    plex = FakePlex(fail_collections=kw.get("fail_collections", False))
    c = Clients(tautulli=FakeTautulli(fail_before=kw.get("fail_before", False)), plex=plex, provider=NoProvider(),
                seerr=FakeSeerr(), radarr=FakeArr("r"), sonarr=FakeArr("s"), tmdb=NoTmdb())
    return collect(cfg(per_week), c, DB(tmp_path / "e.db"), today=TODAY), plex


def test_added_at_in_snapshot(tmp_path):
    snap, _ = run(tmp_path)
    assert [i["added_at"] for i in snap["library"]["movies"]] == [1600000000, 1700000000]


def test_snapshot_s1_counts(tmp_path):
    snap, _ = run(tmp_path)
    by = {s["tmdb_id"]: s for s in snap["sonarr"]}
    assert (by[21]["s1_files"], by[21]["s1_total"]) == (8, 10)
    assert (by[22]["s1_files"], by[22]["s1_total"]) == (None, None)


def test_request_plex_id_and_display_name(tmp_path):
    snap, _ = run(tmp_path)
    assert (snap["requests"][0]["plex_id"], snap["requests"][0]["display_name"]) == (7001, "Viewer One")


def test_collections_members_only_for_needed_kinds(tmp_path):
    snap, plex = run(tmp_path)
    kinds = {c["title"]: (c["kind"], c["home"]) for c in snap["collections"]["1"]}
    assert kinds == {"Movies - Leaving Soon": ("leaving_soon", False), "Movies for Someone": ("personal", False),
                     "Popular Now": ("home", True), "twosclub Movies": ("own", True),
                     "Some Franchise": ("other", False)}
    assert sorted(plex.member_calls) == ["11", "12", "13", "21"]              # never our own row or "other"
    assert snap["collection_members"]["11"] == ["102"]


def test_keep_labels(tmp_path):
    snap, _ = run(tmp_path)
    assert snap["labels"]["keep"] == ["101"]


def test_started_before_window_resolved(tmp_path):
    snap, _ = run(tmp_path)
    assert snap["started_before_window"] == [["movie", 12], ["tv", 21]]     # 15% movie; a 10% episode; not 9%
    assert snap["started_before_window_unresolved"] == 1                   # the play of a title gone from Plex


@pytest.mark.parametrize("kw", [{"fail_collections": True}, {"fail_before": True}])
def test_resurface_inputs_error_never_fails_collect(tmp_path, kw):
    snap, _ = run(tmp_path, **kw)
    assert snap["resurface_inputs_error"] == "RuntimeError"
    assert "collections" not in snap and "started_before_window" not in snap
    assert len(snap["plays"]) == 1 and snap["library"]["movies"]


def test_plays_and_profile_inputs_unchanged(tmp_path):
    on, _ = run(tmp_path)
    (tmp_path / "off").mkdir()
    off, plex = run(tmp_path / "off", per_week=0)
    assert plex.member_calls == [] and "collections" not in off and "resurface_inputs_error" not in off
    for k in ("plays", "library", "radarr", "requests", "exclusions", "resolution", "kids", "history_after"):
        assert on[k] == off[k], k


# --- edge cases (tester) ----------------------------------------------------------------------------------
def _run_with(tmp_path, plex, tautulli=None, sections=None):
    c = Clients(tautulli=tautulli or FakeTautulli(), plex=plex, provider=NoProvider(), seerr=FakeSeerr(),
                radarr=FakeArr("r"), sonarr=FakeArr("s"), tmdb=NoTmdb())
    conf = cfg()
    if sections is not None:
        conf = conf.model_copy(update={"plex_sections": sections})
    return collect(conf, c, DB(tmp_path / "e.db"), today=TODAY)


def test_non_library_section_role_skipped_for_collections(tmp_path):
    class P(FakePlex):
        def section_items(self, sid):
            return [] if sid == "9" else super().section_items(sid)

        def collections(self, sid):
            assert sid != "9", "collections read for a non-library section"
            return super().collections(sid)

        def home_hubs(self, sid):
            assert sid != "9"
            return super().home_hubs(sid)

        def labelled_items(self, sid, label):
            assert sid != "9"
            return super().labelled_items(sid, label)

    class T(FakeTautulli):
        def history(self, sid, after):
            return [] if sid == "9" else super().history(sid, after)

        def history_before(self, sid, before):
            return [] if sid == "9" else super().history_before(sid, before)

    snap = _run_with(tmp_path, P(), T(), {"1": "movies", "2": "tv", "9": "photos"})
    assert "resurface_inputs_error" not in snap and set(snap["collections"]) == {"1", "2"}


def test_title_in_two_collections_listed_in_each(tmp_path):
    snap, _ = run(tmp_path)           # Movie A (101) is in the personal and the Home collection
    assert snap["collection_members"]["12"] == ["101"] and snap["collection_members"]["13"] == ["101"]


def test_leaving_soon_children_listing_fails_closed(tmp_path):
    class P(FakePlex):
        def collection_items(self, rk):
            if rk == "11":
                raise RuntimeError("children unreadable")
            return super().collection_items(rk)

    snap = _run_with(tmp_path, P())
    assert snap["resurface_inputs_error"] == "RuntimeError"
    assert "collections" not in snap and "collection_members" not in snap       # no partial Leaving Soon list
    assert snap["library"]["movies"] and len(snap["plays"]) == 1


def test_history_before_live_and_missing_percent(tmp_path):
    class T(FakeTautulli):
        def history_before(self, sid, before):
            if sid != "1":
                return []
            base = {"user_id": 2, "user": "v", "media_type": "movie", "guid": "plex://m/b", "title": "Movie B",
                    "date": 1, "grandparent_title": ""}
            return [{**base, "rating_key": 101, "live": 1, "percent_complete": 100},   # live TV: ignored
                    {**base, "rating_key": 101, "percent_complete": None},             # null: not started
                    {**base, "rating_key": 102}]                                        # key absent: not started

    snap = _run_with(tmp_path, FakePlex(), T())
    assert snap["started_before_window"] == [] and snap["started_before_window_unresolved"] == 0


def test_history_before_exact_threshold_counts(tmp_path):
    class T(FakeTautulli):
        def history_before(self, sid, before):
            return [{"user_id": 2, "user": "v", "media_type": "movie", "rating_key": 102, "guid": "plex://m/b",
                     "title": "Movie B", "date": 1, "percent_complete": 10, "grandparent_title": ""}] if sid == "1" else []

    assert _run_with(tmp_path, FakePlex(), T())["started_before_window"] == [["movie", 12]]


def test_per_week_zero_enabled_true_reads_nothing(tmp_path):
    plex = FakePlex()
    c = Clients(tautulli=FakeTautulli(fail_before=True), plex=plex, provider=NoProvider(), seerr=FakeSeerr(),
                radarr=FakeArr("r"), sonarr=FakeArr("s"), tmdb=NoTmdb())
    conf = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                  "plex_sections": {"1": "movies", "2": "tv"},
                                  "resurface": {"enabled": True, "per_week": 0}})
    snap = collect(conf, c, DB(tmp_path / "e.db"), today=TODAY)       # history_before would raise if it were called
    assert "resurface_inputs_error" not in snap and "collections" not in snap and plex.member_calls == []


# --- Phase A review fixes ----------------------------------------------------------------------------------
def test_exempt_collection_members_fetched_for_maintainerr_state(tmp_path, monkeypatch):
    real = FakePlex.collections
    monkeypatch.setattr(FakePlex, "collections", lambda self, sid: real(self, sid) + (
        [{"ratingKey": "16", "title": "Asian Cinema"}] if sid == "1" else []))
    snap, plex = run(tmp_path)
    kinds = {c["title"]: c["kind"] for c in snap["collections"]["1"]}
    assert kinds["Asian Cinema"] == "exempt" and "16" in plex.member_calls


def test_history_before_is_the_day_after_history_after(tmp_path, monkeypatch):
    seen = []
    real = FakeTautulli.history_before
    monkeypatch.setattr(FakeTautulli, "history_before", lambda self, sid, before: (seen.append(before), real(self, sid, before))[1])
    snap, _ = run(tmp_path)
    import datetime as _dt
    assert set(seen) == {(_dt.date.fromisoformat(snap["history_after"]) + _dt.timedelta(days=1)).isoformat()}


def test_missing_hub_list_is_an_input_error(tmp_path, monkeypatch):
    from recommender.clients.plex import Plex
    import httpx
    p = Plex("http://p", "t", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"MediaContainer": {}})),
             retries=0)
    from recommender.clients.base import ApiError
    with pytest.raises(ApiError):
        p.home_hubs("1")
    q = Plex("http://p", "t", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"MediaContainer": {"Hub": []}})),
             retries=0)
    assert q.home_hubs("1") == []                                    # nothing promoted is fine


@pytest.mark.parametrize("where", ["home_hubs", "collection_items", "labelled_items"])
def test_any_plex_failure_gives_input_error_and_no_partial_keys(tmp_path, monkeypatch, where):
    def boom(self, *a):
        if where != "labelled_items" or (len(a) > 1 and a[1] == "maintainerr_keep"):
            raise RuntimeError("x")
        return []
    monkeypatch.setattr(FakePlex, where, boom)
    snap, _ = run(tmp_path)
    assert snap["resurface_inputs_error"] == "RuntimeError"
    assert not {"collections", "collection_members", "labels", "started_before_window"} & set(snap)


def test_failing_run_snapshot_equals_off_snapshot(tmp_path):
    bad, _ = run(tmp_path, fail_before=True)
    (tmp_path / "off").mkdir()
    off, _ = run(tmp_path / "off", per_week=0)
    strip = lambda s: {k: v for k, v in s.items() if k not in ("collected_at", "resurface_inputs_error")}
    assert strip(bad) == strip(off)


def test_per_week_0_makes_no_resurface_reads(tmp_path, monkeypatch):
    calls = []
    for name in ("home_hubs", "collections"):
        monkeypatch.setattr(FakePlex, name, lambda self, sid, n=name: calls.append(n) or [])
    monkeypatch.setattr(FakeTautulli, "history_before", lambda self, sid, before: calls.append("before") or [])
    real = FakePlex.labelled_items
    monkeypatch.setattr(FakePlex, "labelled_items", lambda self, sid, label: (calls.append(label) if label == "maintainerr_keep" else None, real(self, sid, label))[1])
    run(tmp_path, per_week=0)
    assert calls == []


def test_topoff_collect_skips_resurface_inputs(tmp_path):
    from recommender.collect import collect
    plex = FakePlex()
    c = Clients(tautulli=FakeTautulli(), plex=plex, provider=NoProvider(), seerr=FakeSeerr(), radarr=FakeArr("r"),
                sonarr=FakeArr("s"), tmdb=NoTmdb())
    snap = collect(cfg(1), c, DB(tmp_path / "e.db"), today=TODAY, resurface=False)
    assert "collections" not in snap and plex.member_calls == []
