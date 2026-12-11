"""ask-discuss T6: the discuss loop and its answer (plan §2.3-§2.4, spec B2-B4, B6.1, B6.5). Fakes for TMDB,
Seerr and the model; synthetic data plus public TMDB fields. No network."""

import datetime as dt
import json

import httpx
import pytest
from ask_tmdb_fake import FakeTmdb
from discuss_fixtures import catalog
from test_ask_answer import LINKED, MACHINE, NAMES, UNLINKED, Seerr, snapshot_db
from test_discuss_client import turn
from test_explain_client import KEY, Recorder, chat

from recommender.ask import answer as A
from recommender.ask import discuss as D
from recommender.ask import texts
from recommender.ask.answer import Deps, build_answer
from recommender.ask.model import AskModel
from recommender.ask.resolve import Resolver
from recommender.ask.router import route
from recommender.explainer.client import LiteLlm

TODAY = dt.date(2026, 12, 10)
Q = "tell me about the documentary broken eyes"
PARSE = {"kind": "discuss", "target": {"title": "Broken Eyes", "year": None, "type": "movie"}, "media": "any",
         "wants": "", "hints": "documentary"}
DOC_ANSWER = ("Broken Eyes (2024) is a 78-minute documentary by Dana Conroy about the Lasik industry. "
              "It's pointed rather than balanced, so it's a strong watch if you're weighing the surgery.")


def call(name, cid="c1", **args):
    return (cid, name, json.dumps(args))


def final(answer=DOC_ANSWER, about=(("movie", 1268062),), mentions=(), cid="cf"):
    return call("final_answer", cid, answer=answer, about=[{"type": t, "id": i} for t, i in about],
                mentions=[{"type": t, "id": i} for t, i in mentions])


HAPPY = [chat(PARSE),
         turn(None, [call("search", query="Broken Eyes")]),
         turn(None, [call("details", "c2", type="movie", id=1268062)]),
         turn(None, [final()])]


def deps(tmp_path, bodies, seerr=None, enabled=True, rounds=6, max_titles=10, db=None):
    rec = Recorder(*[(200, b) for b in bodies])
    llm = LiteLlm("http://litellm.test/v1/", KEY, "home-ai", transport=httpx.MockTransport(rec), label="ask")
    tm = FakeTmdb(catalog())
    d = Deps(resolver=Resolver(tm.client(), today=lambda: TODAY), seerr=(seerr or Seerr()).client(),
             model=AskModel(llm, names=lambda: NAMES), db=db or snapshot_db(tmp_path), details=lambda mt, tid: None,
             machine_id=MACHINE, today=lambda: TODAY, requests_enabled=True, max_titles=max_titles,
             discuss_enabled=enabled, discuss_rounds=rounds)
    return d, rec, tm


def ask(q, d, asker=LINKED, deadline_s=60):
    return build_answer(q, route(q, NAMES), asker, d, deadline=A._clock() + deadline_s)


def test_three_round_happy_path(tmp_path):
    d, rec, _ = deps(tmp_path, HAPPY)
    ans = ask(Q, d)
    assert ans.kind == "discuss" and ans.outcome == "answered" and ans.paragraph == DOC_ANSWER
    assert [(r.media_type, r.tmdb_id, r.source) for r, _ in ans.cards] == [("movie", 1268062, "card")]
    f = ans.cards[0][1]
    assert f.runtime == 78 and f.people == ("Dana Conroy",) and f.genres == ("Documentary",)
    assert (ans.rounds, ans.lookups, ans.model_calls) == (3, 2, 4)            # parse + 3 rounds (B6.1)
    assert ans.model_label and ans.dropped == [] and ans.wrong
    bodies = rec.bodies()
    assert "tools" in bodies[1] and bodies[1]["messages"][0]["content"].startswith("You answer questions")
    tool_msgs = [m for m in bodies[2]["messages"] if m["role"] == "tool"]
    assert tool_msgs[0]["tool_call_id"] == "c1" and "1268062" in tool_msgs[0]["content"]


def test_card_status_and_request_controls(tmp_path):
    d, _, _ = deps(tmp_path, HAPPY)
    ans = ask(Q, d)
    r = ans.cards[0][0]
    assert r.shown and r.status is not None and r.status.status == "not_here" and r.requestable and ans.controls


def test_cards_facts_from_tmdb_not_model(tmp_path):
    lie = "Broken Eyes (1999) runs 300 minutes and was directed by Someone Else."
    d, _, _ = deps(tmp_path, HAPPY[:3] + [turn(None, [final(answer=lie)])])
    ans = ask(Q, d)
    f = ans.cards[0][1]
    assert (f.title.year, f.runtime, f.people) == (2024, 78, ("Dana Conroy",))  # the card is TMDB's
    assert ans.paragraph == lie                                                  # the paragraph is labelled, not fixed


def test_unseen_ids_dropped_counted(tmp_path):
    d, _, _ = deps(tmp_path, HAPPY[:3] + [turn(None, [final(about=(("movie", 1268062), ("movie", 424242)),
                                                             mentions=(("tv", 8001),))])])
    ans = ask(Q, d)
    assert [r.tmdb_id for r in ans.rows] == [1268062]
    assert ans.dropped == ["movie:424242", "tv:8001"] and ans.model_resolved == 1
    assert texts.DISCUSS_DROPPED_MANY.format(n=2) in ans.lines


def test_mentions_requestable_and_grouped(tmp_path):
    bodies = [chat(PARSE), turn(None, [call("search", query="Broken Eyes"), call("search", "c2", query="Harbour Watch")]),
              turn(None, [final(mentions=(("movie", 1197845), ("tv", 8001), ("movie", 1268062)))])]
    d, _, _ = deps(tmp_path, bodies)
    ans = ask(Q, d)
    assert [(r.tmdb_id, r.source) for r in ans.rows] == [(1268062, "card"), (1197845, "mention"), (8001, "mention")]
    assert ans.groups == [("Mentioned", ans.rows[1:])]
    assert all(r.requestable for r in ans.rows if r.status and r.status.requestable)


def test_no_title_paragraph_only(tmp_path):
    bodies = [chat({"kind": "discuss", "target": None, "media": "any", "wants": "", "hints": ""}),
              turn(None, [call("final_answer", answer="Slow pacing was a style choice of the era.")])]
    d, _, _ = deps(tmp_path, bodies)
    ans = ask("why are 70s thrillers so slow?", d)
    assert ans.kind == "discuss" and ans.cards == [] and ans.rows == [] and ans.paragraph.startswith("Slow pacing")
    assert ans.model_label and not ans.controls


def test_content_without_tool_is_paragraph(tmp_path):
    d, _, _ = deps(tmp_path, [chat(PARSE), turn("Plain **text** answer.")])
    ans = ask(Q, d)
    assert ans.kind == "discuss" and ans.paragraph == "Plain text answer." and ans.rounds == 1


def test_round_limit_forces_final(tmp_path):
    bodies = [chat(PARSE)] + [turn(None, [call("search", f"c{i}", query="Broken Eyes")]) for i in range(2)] + \
             [turn(None, [final()])]
    d, rec, _ = deps(tmp_path, bodies, rounds=2)
    ans = ask(Q, d)
    assert ans.kind == "discuss" and ans.rounds == 3
    last = rec.bodies()[-1]["messages"][-1]
    assert last == {"role": "user", "content": D.WRAP_UP}


def test_still_looking_after_wrap_up_is_no_answer(tmp_path):
    bodies = [chat(PARSE)] + [turn(None, [call("search", f"c{i}", query="Broken Eyes")]) for i in range(3)]
    d, _, _ = deps(tmp_path, bodies, rounds=2)
    ans = ask(Q, d)
    assert ans.kind == "no_model" and ans.error == "rounds" and ans.retry and ans.model_calls == 4


def test_deadline_forces_final(tmp_path, monkeypatch):
    d, rec, _ = deps(tmp_path, [chat(PARSE), turn(None, [final()])])
    ans = ask(Q, d, deadline_s=D.FORCE_S - 1)
    assert ans.kind == "discuss"
    assert rec.bodies()[1]["messages"][-1]["content"] == D.WRAP_UP           # told to answer on the first round


def test_no_time_left_is_no_answer(tmp_path):
    d, _, _ = deps(tmp_path, [chat(PARSE)])
    ans = build_answer(Q, route(Q, NAMES), LINKED, d, deadline=A._clock() + 0.5)
    assert ans.kind == "no_model" and ans.outcome == "no_answer"


@pytest.mark.parametrize("body,err", [(turn(None, []), "bad_json"), (turn(""), "bad_json")])
def test_empty_round_is_no_answer(tmp_path, body, err):
    d, _, _ = deps(tmp_path, [chat(PARSE), body])
    ans = ask(Q, d)
    assert ans.kind == "no_model" and ans.error == err


def test_model_error_round_is_no_answer(tmp_path):
    rec = Recorder((200, chat(PARSE)), (500, "boom"))
    d, _, _ = deps(tmp_path, [])
    d.model = AskModel(LiteLlm("http://litellm.test/v1/", KEY, "home-ai", transport=httpx.MockTransport(rec)),
                       names=lambda: NAMES)
    ans = ask(Q, d)
    assert ans.kind == "no_model" and ans.error == "server_error" and ans.model_calls == 2


def test_final_answer_bad_json_is_no_answer(tmp_path):
    d, _, _ = deps(tmp_path, [chat(PARSE), turn(None, [("cf", "final_answer", "{oops")])])
    assert ask(Q, d).error == "bad_json"


def test_max_4_calls_per_round(tmp_path):
    calls = [call("search", f"c{i}", query="Broken Eyes") for i in range(6)]
    d, rec, _ = deps(tmp_path, [chat(PARSE), turn(None, calls), turn(None, [final()])])
    ans = ask(Q, d)
    tool_msgs = [m for m in rec.bodies()[2]["messages"] if m["role"] == "tool"]
    assert len(tool_msgs) == 6 and ans.lookups == 4                           # every call answered, 4 run
    assert all("skipped" in m["content"] for m in tool_msgs[4:])


def test_rounds_counted_as_calls(tmp_path):
    d, _, _ = deps(tmp_path, HAPPY)
    assert ask(Q, d).model_calls == 4


def test_paragraph_names_viewer_rejected(tmp_path):
    d, _, _ = deps(tmp_path, HAPPY[:3] + [turn(None, [final(answer="Priya would love this one.")])])
    ans = ask(Q, d)
    assert ans.kind == "no_model" and ans.error == "bad_answer" and ans.paragraph is None


def test_paragraph_strips_links_mentions(tmp_path):
    d, _, _ = deps(tmp_path, HAPPY[:3] + [turn(None, [final(answer="See https://evil.example/x and <@123> [here](http://x).")])])
    p = ask(Q, d).paragraph
    assert "http" not in p and "<@" not in p and "evil" not in p and "here" in p


def test_paragraph_cut_140_words(tmp_path):
    long = " ".join(["Word"] * 300) + "."
    d, _, _ = deps(tmp_path, HAPPY[:3] + [turn(None, [final(answer=long)])])
    p = ask(Q, d).paragraph
    assert len(p.split()) <= 140 and len(p) <= 1001


def test_discuss_switch_off_is_offtopic(tmp_path):
    d, rec, _ = deps(tmp_path, HAPPY, enabled=False)
    ans = ask(Q, d)
    assert ans.kind == "off_topic" and ans.text == texts.OFF_TOPIC and len(rec.requests) == 1   # parse only


def test_used_viewing_set_and_own_titles_only(tmp_path):
    db = snapshot_db(tmp_path, plays=[{"user_id": 501, "media_type": "movie", "tmdb_id": 9001, "percent_complete": 100,
                                       "stopped": 1765000000, "title": "Paper Lanterns"}])
    bodies = [chat(PARSE), turn(None, [call("my_viewing")]), turn(None, [final(about=())])]
    d, rec, _ = deps(tmp_path, bodies, db=db)
    ans = ask("would I like broken eyes?", d)
    assert ans.used_viewing and ans.kind == "discuss"
    sent = json.dumps(rec.bodies()[2]["messages"])
    assert "501" not in sent                                 # no Plex id goes to the model


def test_unlinked_viewing_unavailable(tmp_path):
    bodies = [chat(PARSE), turn(None, [call("my_viewing")]), turn(None, [final(about=())])]
    d, rec, _ = deps(tmp_path, bodies)
    ans = ask("would I like broken eyes?", d, asker=UNLINKED)
    assert not ans.used_viewing
    assert json.loads(rec.bodies()[1]["messages"][1]["content"])["asker_viewing_available"] is False
    assert "not available" in rec.bodies()[2]["messages"][-1]["content"]


def test_tmdb_down_mid_loop_is_tmdb_line(tmp_path):
    d, _, tm = deps(tmp_path, HAPPY)
    tm.down = 503
    ans = ask(Q, d)
    assert ans.kind == "tmdb_down" and ans.text == texts.TMDB_DOWN


def test_router_status_with_discussion_words_goes_to_discuss(tmp_path):
    d, _, _ = deps(tmp_path, HAPPY)
    ans = ask("do we have broken eyes and is it any good", d)
    assert ans.kind == "discuss"
