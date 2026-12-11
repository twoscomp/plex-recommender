"""ask-discuss T7: same-name matches get a details line and are ordered by the asker's hint words (spec B5). Fakes
for TMDB, Seerr and the model. No network."""

import pytest
from discuss_fixtures import catalog
from test_ask_answer import LINKED, Seerr
from test_discuss_loop import ask, deps
from test_explain_client import chat

from recommender.ask import answer as A
from recommender.ask.resolve import Resolver
from recommender.ask.router import route

REQ = "can you grab the LASIK documentary broken eyes for me?"


def parse(kind="request", hints="LASIK documentary", title="Broken Eyes"):
    return chat({"kind": kind, "target": {"title": title, "year": None, "type": None}, "media": "any", "wants": "",
                 "hints": hints})


def order(ans):
    return [r.tmdb_id for r in ans.rows]


def test_same_name_detail_line(tmp_path):
    d, _, _ = deps(tmp_path, [parse(hints="")])
    ans = ask(REQ, d)
    assert ans.kind == "request" and order(ans) == [1197845, 1268062, 1451984]   # TMDB popularity, no hints
    doc = next(r for r in ans.rows if r.tmdb_id == 1268062)
    assert doc.detail.startswith("Documentary · 78 min · 14 Apr 2024 · From TMDB: What starts out")
    assert doc.detail.endswith("…") and len(doc.detail.split("From TMDB: ")[1]) <= A.DETAIL_OVERVIEW + 1
    art = next(r for r in ans.rows if r.tmdb_id == 1451984)
    assert art.detail.startswith("30 min · 17 Nov 2023")                       # no genre on TMDB: skipped
    assert ans.preselect is None


def test_hint_documentary_first_and_preselected(tmp_path):
    d, _, _ = deps(tmp_path, [parse()])
    ans = ask(REQ, d)
    assert order(ans) == [1268062, 1197845, 1451984]
    assert ans.hint_pick == ("movie", 1268062) and ans.preselect == ("movie", 1268062)


@pytest.mark.parametrize("hints,first", [("the 2024 one", 1268062), ("the korean drama", 1197845),
                                         ("the one about ghosts", 1197845), ("argentine", 1451984)])
def test_hint_kinds(tmp_path, hints, first):
    d, _, _ = deps(tmp_path, [parse(hints=hints)])
    assert order(ask(REQ, d))[0] == first


def test_hint_never_adds_or_hides(tmp_path):
    d, _, _ = deps(tmp_path, [parse(hints="Harbour Watch crime show")])
    ans = ask(REQ, d)
    assert sorted(order(ans)) == [1197845, 1268062, 1451984] and ans.preselect is None


def test_preselect_only_when_one_fits(tmp_path):
    d, _, _ = deps(tmp_path, [parse(hints="2023")])                             # two fit: nothing preselected
    ans = ask(REQ, d)
    assert set(order(ans)[:2]) == {1197845, 1451984} and ans.hint_pick is None and ans.preselect is None


def test_status_question_orders_but_never_preselects(tmp_path):
    d, _, _ = deps(tmp_path, [parse(kind="status")])
    ans = ask("is the LASIK documentary broken eyes on plex", d)
    assert order(ans)[0] == 1268062 and ans.preselect is None


def test_no_model_details_no_hints(tmp_path):
    d, _, _ = deps(tmp_path, [])
    d.model = None
    ans = A.build_answer("is Broken Eyes on plex", route("is Broken Eyes on plex"), LINKED, d,
                         deadline=A._clock() + 60, model_state="off")
    assert ans.kind == "status" and order(ans) == [1197845, 1268062, 1451984]
    assert all(r.detail for r in ans.rows)


def test_detail_fetch_failure_row_kept(tmp_path, monkeypatch):
    d, _, _ = deps(tmp_path, [parse()])
    real = Resolver.facts

    def flaky(self, mt, tid):
        if tid == 1268062:
            raise RuntimeError("boom")
        return real(self, mt, tid)
    monkeypatch.setattr(Resolver, "facts", flaky)
    ans = ask(REQ, d)
    assert sorted(order(ans)) == [1197845, 1268062, 1451984]
    assert next(r for r in ans.rows if r.tmdb_id == 1268062).detail is None


def test_single_match_no_detail(tmp_path):
    d, _, tm = deps(tmp_path, [parse(hints="", title="Harbour Watch")])
    calls = len(tm.calls)
    ans = ask("can you get Harbour Watch", d)
    assert order(ans) == [8001] and ans.rows[0].detail is None
    assert not any(c.endswith("/tv/8001") for c in tm.calls[calls:])         # no extra details fetch
