"""Usage tuning 5: a web search for an About text the model couldn't write (explainer/web.py, service)."""
import json

import httpx
import pytest
from test_explain_service import Cfg, Model, add_recs, picks, rows
from test_replay import recorded_run

from recommender.clients.base import ApiError
from recommender.explainer.client import LiteLlm
from recommender.explainer.service import ExplainService
from recommender.explainer.web import WEB_MARK, AboutWeb, matching, query
from recommender.feedback.store import FeedbackStore


def brave(title_year: str, *, snippet: str | None = None):
    text = snippet if snippet is not None else f"{title_year} is a quiet drama about a lighthouse keeper. " * 8
    return {"grounding": {"generic": [{"url": "https://www.example.org/film", "title": title_year,
                                       "snippets": [text]}]}, "sources": {}}


class Brave:
    def __init__(self, mode="match"):
        self.mode, self.queries = mode, []

    def context(self, q):
        self.queries.append(q)
        if self.mode == "down":
            raise ApiError("down", status=503)
        if self.mode == "empty":
            return {"grounding": {"generic": []}}
        title_year = q.rsplit(" ", 1)[0] if q.endswith(" film") else q.rsplit(" ", 2)[0]
        if self.mode == "other_year":
            title, _, year = title_year.rpartition(" ")
            title_year = f"{title} {int(year) - 7}"
        return brave(title_year)


class WebModel(Model):
    """The plain About prompt doesn't know the title; the web variant does (unless `web` says otherwise)."""

    def __init__(self, web="good"):
        super().__init__("good")
        self.web = web

    def __call__(self, request):
        body = json.loads(request.content)
        system = body["messages"][0]["content"]
        if '"known"' in system:
            self.requests.append(body)
            if "web_sources" in system:
                data = {"known": True, "about": "A quiet drama about a lighthouse keeper." if self.web == "good"
                        else "Picked for this server."}
            else:
                data = {"known": False, "about": None}
            return httpx.Response(200, json={"model": "qwen3.6", "choices": [{"message": {"content": json.dumps(data)}}]})
        return super().__call__(request)


@pytest.fixture
def env(tmp_path):
    d, run, live = recorded_run(tmp_path)
    add_recs(d, run, live)
    return d, run, live


def make(d, brave_mode="match", web="good", per_day=20):
    model = WebModel(web)
    llm = LiteLlm("http://litellm.test/v1", "k", "home-ai", transport=httpx.MockTransport(model))
    b = Brave(brave_mode)
    svc = ExplainService(d, FeedbackStore(d), Cfg(), llm, web=AboutWeb(b, per_day))
    return svc, model, b


def one(svc, run, live):
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    return rows(d_of(svc))[-1]


def d_of(svc):
    return svc.db


def attempt_detail(d):
    return d.conn.execute("SELECT detail FROM explanation_attempt ORDER BY id DESC LIMIT 1").fetchone()[0]


def test_unknown_title_is_written_from_matching_web_sources(env):
    d, run, live = env
    svc, model, b = make(d)
    r = one(svc, run, live)
    assert r["about_status"] == "ok" and "lighthouse" in r["about_text"]
    based = json.loads(r["based_on"])
    assert based["about_web"]["sites"] == ["example.org"] and based["about_web"]["urls"] == ["https://www.example.org/film"]
    assert len(b.queries) == 1 and b.queries[0].endswith((" film", " TV series"))
    assert attempt_detail(d) == f"{WEB_MARK}:ok"
    web_call = model.requests[-1]
    sent = json.loads(web_call["messages"][1]["content"])
    assert sent["web_sources"][0]["site"] == "example.org" and "url" not in sent["web_sources"][0]


@pytest.mark.parametrize("mode,status", [("other_year", "no_match"), ("empty", "empty"), ("down", "error")])
def test_no_matching_source_keeps_unknown_without_a_second_call(env, mode, status):
    d, run, live = env
    svc, model, b = make(d, brave_mode=mode)
    r = one(svc, run, live)
    assert r["about_status"] == "unknown_film" and "about_web" not in json.loads(r["based_on"])
    assert not any("web_sources" in q["messages"][0]["content"] for q in model.requests)
    assert attempt_detail(d) == f"{WEB_MARK}:{status}"


def test_withheld_web_answer_keeps_unknown(env):
    d, run, live = env
    svc, model, b = make(d, web="bad")
    r = one(svc, run, live)
    assert r["about_status"] == "unknown_film"
    assert attempt_detail(d).startswith(f"{WEB_MARK}:ok:about_engine")


def test_daily_cap_counts_searches_and_survives_a_restart(env):
    d, run, live = env
    svc, model, b = make(d, per_day=1)
    (a, c) = picks(live, 2)
    svc.request(run, *a)
    svc.work_pass()
    svc.request(run, *c)
    svc.work_pass()
    assert len(b.queries) == 1 and attempt_detail(d) == "about:search_cap"


def test_db_cap_is_shared_by_processes_and_restarts(env):
    """Two AboutWeb objects (the console and the --retry-unknown CLI, or before and after a restart) share one
    count in the DB, taken before the call: a unit that fails after its search still counted it."""
    from recommender.explainer.web import KV_PREFIX, about_web_from
    d, run, live = env
    cfg = type("C", (), {"explain": Cfg(web_search_per_day=2).explain})()
    a, b = about_web_from(cfg, "key", d), about_web_from(cfg, "key", d)
    assert a._take() and b._take() and not a._take() and not b._take()
    assert d.conn.execute("SELECT value FROM kv WHERE key LIKE ?", (KV_PREFIX + "%",)).fetchone()[0] == "2"


def test_retry_unknown_updates_the_about_part_in_place(env):
    d, run, live = env
    svc, _, b = make(d, brave_mode="empty")
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    svc.work_pass()
    [before] = rows(d)
    assert before["about_status"] == "unknown_film"
    svc2, _, b2 = make(d)
    out = svc2.retry_unknown()
    assert out == {"tried": 1, "ok": 1, "unknown": 0, "limit": 0}
    [after] = rows(d)                               # same row: the why part is untouched
    assert after["id"] == before["id"] and after["why_text"] == before["why_text"]
    assert after["about_status"] == "ok" and json.loads(after["based_on"])["about_web"]["sites"] == ["example.org"]
    assert svc2.retry_unknown() == {"tried": 0, "ok": 0, "unknown": 0, "limit": 0}


def test_matching_needs_whole_title_and_year():
    src = [{"title": "Italy 2020", "text": "a trip"}, {"title": "It", "text": "It (2017) is a horror film"}]
    assert matching(src, ["It"], 2017) == [src[1]]
    assert matching(src, ["It"], 2019) == []
    assert matching(src, ["Italy"], None) == [src[0]]
    assert query("Dune", 2021, "film") == "Dune 2021 film" and query("Dark", None, "series") == "Dark TV series"


def test_page_says_from_the_web():
    from recommender.console.views_explain import _about_part
    row = {"about_status": "ok", "about_text": "A quiet drama.", "about_label": "desktop", "created_at": 0,
           "prompt_version": 2, "based_on": json.dumps({"seeds": [], "about_web": {"sites": ["example.org"]}})}
    part = _about_part(row, True)
    assert part["web"] and "from a web search (example.org)" in part["label"]
