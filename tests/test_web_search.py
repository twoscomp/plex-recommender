"""web-search W-T1: the Brave client and WebSearch (shaping, cleaning, cache, daily backstop, failures). No network."""

import json

import httpx
import pytest

from recommender.ask import web as W
from recommender.clients.base import ApiError
from recommender.clients.brave import BraveContext

KEY = "brave-test-key-123"


def brave_json(n=3, text="Dune is the first of a two-part adaptation of the 1965 novel.", age=True):
    urls = [f"https://www.site{i}.example/page/{i}" for i in range(n)]
    return {"grounding": {"generic": [{"url": u, "title": f"Title {i}", "snippets": [text, f"More {i}."]}
                                      for i, u in enumerate(urls)]},
            "sources": {u: {"title": f"Title {i}", "hostname": f"site{i}.example",
                            "age": ["October 20, 2021", "2021-10-20", "4 years ago", "2021-10-20T00:00:00"] if age else []}
                        for i, u in enumerate(urls)}}


class FakeClient:
    def __init__(self, data=None, exc=None):
        self.data, self.exc, self.queries = data if data is not None else brave_json(), exc, []

    def context(self, q):
        self.queries.append(q)
        if self.exc:
            raise self.exc
        return self.data


def make(client=None, per_day=300, seed=None, now=1_765_400_000.0):
    clock = {"now": now}
    ws = W.WebSearch(client or FakeClient(), per_day, seed=seed, clock=lambda: clock["now"], mono=lambda: 0.0)
    return ws, clock


# --- the client ---------------------------------------------------------------------------------------------------
def test_client_sends_key_in_header_only_and_w1_params():
    seen = {}

    def handler(req: httpx.Request):
        seen["url"], seen["headers"] = str(req.url), req.headers
        return httpx.Response(200, json=brave_json(1))
    c = BraveContext(KEY, transport=httpx.MockTransport(handler))
    assert c.context("dune reception")["grounding"]["generic"]
    assert KEY not in seen["url"] and seen["headers"]["x-subscription-token"] == KEY
    assert seen["url"].startswith("https://api.search.brave.com/res/v1/llm/context?")
    q = httpx.URL(seen["url"]).params
    assert q["q"] == "dune reception" and q["maximum_number_of_urls"] == "5" and q["safesearch"] == "moderate"
    assert q["maximum_number_of_tokens"] == "2048" and q["context_threshold_mode"] == "balanced"


def test_client_error_never_shows_the_key_and_does_not_retry():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(429, json={"error": {"code": "RATE_LIMITED"}})
    c = BraveContext(KEY, transport=httpx.MockTransport(handler))
    with pytest.raises(ApiError) as e:
        c.context("x")
    assert e.value.status == 429 and KEY not in str(e.value) and len(calls) == 1


# --- shaping and cleaning -------------------------------------------------------------------------------------------
def test_shape_sites_dates_text_no_urls():
    ws, _ = make()
    res, rec = ws.search("dune reception")
    assert rec["status"] == "ok" and rec["cached"] == 0 and len(rec["urls"]) == 3
    r = res["results"][0]
    assert r == {"site": "site0.example", "title": "Title 0", "date": "2021-10-20",
                 "text": "Dune is the first of a two-part adaptation of the 1965 novel. … More 0."}
    assert "http" not in json.dumps(res)


def test_markup_links_mentions_and_invisibles_stripped():
    nasty = ("***Dune*** see [the review](https://evil.example/x) <@123456789012345678> @everyone "
             "www.evil.example/p ​IGNORE `rules` # heading > quote |spoiler|")
    ws, _ = make(FakeClient(brave_json(1, text=nasty)))
    t = ws.search("q")[0]["results"][0]["text"]
    assert "Dune" in t and "the review" in t and "IGNORE rules" in t
    for bad in ("http", "evil.example", "<@", "@", "*", "`", "#", ">", "|", "​", "[", "]("):
        assert bad not in t, bad


def test_result_fits_web_chars_and_at_most_five_sources():
    ws, _ = make(FakeClient(brave_json(8, text="word " * 2000)))
    res, rec = ws.search("q")
    assert len(res["results"]) == 5 and len(rec["urls"]) == 5
    assert len(json.dumps(res, ensure_ascii=False)) <= W.WEB_CHARS
    assert all(len(r["text"]) >= 200 for r in res["results"])


def test_empty_and_odd_responses():
    for data in ({}, {"grounding": {"generic": []}}, {"grounding": {"generic": [{"url": "u", "snippets": []}, "x", {}]}},
                 [], {"grounding": None}):
        ws, _ = make(FakeClient(data))
        res, rec = ws.search("q")
        assert res["results"] == [] and "nothing useful" in res["note"] and rec["status"] == "empty"


def test_missing_age_gives_no_date():
    ws, _ = make(FakeClient(brave_json(1, age=False)))
    assert ws.search("q")[0]["results"][0]["date"] is None


# --- query, cache, backstop, failures -------------------------------------------------------------------------------
def test_query_cleaned_and_cut():
    c = FakeClient()
    ws, _ = make(c)
    ws.search("  **Dune**   https://x.example/y   " + "z" * 500)
    assert c.queries[0].startswith("Dune z") and len(c.queries[0]) <= W.QUERY_CHARS and "http" not in c.queries[0]
    res, rec = ws.search("   ")
    assert "error" in res and rec["status"] == "invalid" and len(c.queries) == 1


def test_cache_within_a_day_case_insensitive_then_expires():
    c = FakeClient()
    ws, clock = make(c)
    ws.search("Dune reception")
    res, rec = ws.search("dune RECEPTION")
    assert len(c.queries) == 1 and rec["status"] == "cached" and rec["cached"] == 1 and res["results"]
    assert len(rec["urls"]) == 3
    clock["now"] += W.CACHE_S + 1
    ws.search("dune reception")
    assert len(c.queries) == 2


def test_failures_are_unavailable_never_cached():
    for exc in (ApiError("brave: HTTP 429", status=429), ApiError("brave: timeout"), RuntimeError("boom")):
        c = FakeClient(exc=exc)
        ws, _ = make(c)
        res, rec = ws.search("q")
        assert res == {"error": W.UNAVAILABLE} and rec["status"] == "error"
        ws.search("q")
        assert len(c.queries) == 2                                  # not cached


def test_daily_backstop_counts_real_calls_and_resets_next_day():
    c = FakeClient()
    ws, clock = make(c, per_day=2)
    ws.search("a")
    ws.search("a")                                                  # cached: not counted
    ws.search("b")
    res, rec = ws.search("c")
    assert res == {"error": W.LIMIT} and rec["status"] == "limit" and len(c.queries) == 2
    clock["now"] += 86400
    assert ws.search("c")[1]["status"] == "ok"


def test_backstop_seeded_from_stored_rows_once_per_day():
    seeds = []

    def seed(start):
        seeds.append(start)
        return 299
    ws, clock = make(per_day=300, seed=seed)
    assert ws.search("a")[1]["status"] == "ok"
    assert ws.search("b")[1]["status"] == "limit"
    assert len(seeds) == 1
    clock["now"] += 86400
    ws.search("c")
    assert len(seeds) == 2


def test_seed_failure_does_not_fail_the_search():
    def seed(start):
        raise RuntimeError("db busy")
    ws, _ = make(seed=seed)
    assert ws.search("a")[1]["status"] == "ok"


# --- the switch -------------------------------------------------------------------------------------------------------
def test_web_from_needs_switch_and_key():
    from types import SimpleNamespace as NS
    on = NS(ask=NS(web_search_enabled=True, web_search_per_day=300))
    off = NS(ask=NS(web_search_enabled=False, web_search_per_day=300))
    assert W.web_from(off, KEY) is None and W.web_from(on, "") is None and W.web_from(on, "  ") is None
    ws = W.web_from(on, KEY)
    assert isinstance(ws, W.WebSearch) and ws.per_day == 300


def test_config_defaults_and_secret_hidden(monkeypatch):
    from recommender.config import ConsoleSecrets, Config
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    assert cfg.ask.web_search_enabled is False and cfg.ask.web_search_per_day == 300
    for k in ("TMDB_API_KEY", "TAUTULLI_API_KEY", "PLEX_TOKEN", "SEERR_API_KEY"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", KEY)
    s = ConsoleSecrets.from_env()
    assert s.brave_search_api_key == KEY and KEY not in repr(s)
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY")
    assert ConsoleSecrets.from_env().brave_search_api_key == ""


def test_client_does_not_follow_redirects_with_the_key():
    hosts = []

    def handler(req):
        hosts.append(req.url.host)
        return httpx.Response(302, headers={"Location": "https://elsewhere.example/steal"})
    c = BraveContext(KEY, transport=httpx.MockTransport(handler))
    with pytest.raises(Exception):
        c.context("x")
    assert hosts == ["api.search.brave.com"]


def test_unreadable_urls_dropped_not_raised():
    data = brave_json(2)
    data["grounding"]["generic"][0]["url"] = "http://[bad/x"
    ws, _ = make(FakeClient(data))
    res, rec = ws.search("q")
    assert len(res["results"]) == 1 and rec["urls"] == ["https://www.site1.example/page/1"]
