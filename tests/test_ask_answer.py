"""discord-ask T8: the answer builder (plan §2.4-§2.6, spec A1.4, A2.5, A3, A4, A5, A6, A7.4, A7.6, A8.2, A10).
Fakes for TMDB, Seerr and the model; synthetic data only. No network."""

import copy
import datetime as dt
import json
import re

import httpx
import pytest
from ask_seerr_fake import SHAPES, FakeSeerr
from ask_tmdb_fake import FakeTmdb
from test_explain_client import KEY, Recorder, chat

from recommender.ask import answer as A
from recommender.ask import texts
from recommender.ask.answer import Deps, build_answer
from recommender.ask.model import AskModel
from recommender.ask.people import Asker
from recommender.ask.resolve import Resolver
from recommender.ask.router import route
from recommender.db import DB
from recommender.explainer.client import LiteLlm

TODAY = dt.date(2026, 12, 9)
MACHINE = "b" * 40
LINKED = Asker("100000000000000001", "disc", 501, "linked", 12, "Viewer One")
UNLINKED = Asker("100000000000000009", "stranger", None, "unlinked")
NAMES = ["Sam Viewer", "Priya"]

LIST_PARSE = {"kind": "list", "target": {"title": "Skyfall Guardians: Reckoning", "year": 2026, "type": "movie"},
              "franchise": "Skyfall Guardians", "media": "any", "wants": ""}
REC_PARSE = {"kind": "recommend", "target": None, "franchise": None, "media": "movie", "wants": "quiet"}


class Seerr:
    """Seerr pages by (media_type, tmdb_id); quota; requests. `down` fails everything."""

    def __init__(self, pages=None, quota=None, requests=None):
        self.pages = pages or {}
        self.quota_body = quota if quota is not None else SHAPES["quota_limited"]
        self.requests = requests or []
        self.down = False
        self.fake = FakeSeerr(self.route)

    def route(self, req):
        if self.down:
            return httpx.Response(503, json={})
        p = req.url.path
        if m := re.fullmatch(r"/api/v1/(movie|tv)/(\d+)", p):
            page = self.pages.get((m.group(1), int(m.group(2))), {"id": int(m.group(2)), "mediaInfo": None})
            return httpx.Response(200, json=page)
        if re.fullmatch(r"/api/v1/user/\d+/quota", p):
            if self.quota_body == "down":
                return httpx.Response(500, json={})
            return httpx.Response(200, json=self.quota_body)
        if p == "/api/v1/request":
            return httpx.Response(200, json={"results": self.requests})
        return httpx.Response(404, json={})

    def client(self):
        return self.fake.client()


def available(rk="11"):
    return {"mediaInfo": {"status": 5, "ratingKey": rk, "requests": []}}


def snapshot_db(tmp_path, plays=(), library=None, kids={"keys": []}):
    db = DB(tmp_path / "e.db")
    library = library if library is not None else {
        "movies": [{"tmdb_id": 9001, "title": "Paper Lanterns", "year": 2019},
                   {"tmdb_id": 9050, "title": "Quiet Orbit", "year": 2017},
                   {"tmdb_id": 9002, "title": "Harbour Lights", "year": 2020},
                   {"tmdb_id": 9020, "title": "Amélie's Garden", "year": 2003}]}
    db.conn.execute("INSERT INTO run (id, started_at, kind, status) VALUES (1, 1, 'run', 'ok')")
    db.conn.execute("INSERT INTO snapshot (run_id, body) VALUES (1, ?)", (json.dumps(
        {"collected_at": "2026-12-07T15:00:00+00:00", "plays": list(plays), "library": library, "requests": [],
         "kids": kids}),))
    db.conn.commit()
    return db


DETAILS = {("movie", i): {"genres": [{"id": 18}], "vote_average": 7, "vote_count": 500, "title": f"m{i}"}
           for i in (9001, 9002, 9003, 9010, 9011, 9012, 9020, 9050, 9060)}


def deps(tmp_path, seerr=None, answers=(), requests_enabled=True, db=None, model=True, max_titles=10):
    rec = Recorder(*[(200, chat(a)) for a in answers])
    llm = LiteLlm("http://litellm.test/v1/", KEY, "home-ai", transport=httpx.MockTransport(rec), label="ask")
    tm = FakeTmdb()
    d = Deps(resolver=Resolver(tm.client(), today=lambda: TODAY), seerr=(seerr or Seerr()).client(),
             model=AskModel(llm, names=lambda: NAMES) if model else None, db=db or snapshot_db(tmp_path),
             details=lambda mt, tid: DETAILS.get((mt, tid)), machine_id=MACHINE, today=lambda: TODAY,
             requests_enabled=requests_enabled, max_titles=max_titles)
    return d, rec, tm


def run(q, d, asker=LINKED, model_state="ok", link_hint_due=False, names=NAMES):
    return build_answer(q, route(q, names), asker, d, deadline=A._clock() + 60, model_state=model_state,
                        link_hint_due=link_hint_due)


def shown(ans):
    return [(r.media_type, r.tmdb_id) for r in ans.rows if r.shown]


# --- lists and catch-up ---------------------------------------------------------------------------------


SUGGEST = {"titles": [{"title": "Quiet Orbit", "year": 2017, "type": "movie", "note": "Sets up the villain."},
                      {"title": "Skyfall Guardians: Endtide", "year": 2019, "type": "movie", "note": "The finale."},
                      {"title": "Nonexistent Prequel", "year": 2020, "type": "movie", "note": "made up"},
                      {"title": "Lantern Street", "year": 2018, "type": "tv", "note": "Introduces the team."}]}


def test_collection_group_first_dedup(tmp_path):
    d, rec, _ = deps(tmp_path, answers=[LIST_PARSE, SUGGEST])
    ans = run("what do I need to watch before Skyfall Guardians: Reckoning?", d)
    assert ans.kind == "list" and ans.groups[0][0] == "The Skyfall Guardians Collection"
    assert [r.tmdb_id for r in ans.groups[0][1]] == [9010, 9011, 9012]          # before the target, release order
    model_ids = [r.tmdb_id for r in ans.groups[1][1]]
    assert 9012 not in model_ids and model_ids == [9050, 8002]                  # Endtide shown once (collection)
    endtide = next(r for r in ans.rows if r.tmdb_id == 9012)
    assert endtide.source == "collection" and endtide.note == "The finale"
    assert ans.model_calls == 2 and ans.model_label


def test_target_header_tmdb_date_and_new_warning(tmp_path):
    d, _, _ = deps(tmp_path, answers=[LIST_PARSE, SUGGEST])
    ans = run("what do I need to watch before Reckoning?", d)
    h = ans.header
    assert (h.title.tmdb_id, h.title.release_date, h.status, h.new) == (9013, "2026-12-16", "Post Production", True)
    assert texts.NEW_TITLE in ans.lines
    assert shown(ans)[0] == ans.target_key and h.row.source == "target"       # the first row, drawn as the header
    assert all(r.source != "target" for _, rows in ans.groups for r in rows)  # never repeated in the groups
    assert h.row.status is not None and h.row.status.status == "not_here"


def test_model_year_guess_retried_without_it(tmp_path):
    parse = {**LIST_PARSE, "target": {"title": "Skyfall Guardians: Reckoning", "year": 2025, "type": "movie"}}
    d, _, _ = deps(tmp_path, answers=[parse, SUGGEST])
    ans = run("what do I need to watch before Reckoning?", d)
    assert ans.header is not None and ans.header.title.tmdb_id == 9013


def test_dropped_line_names_stored_not_shown(tmp_path):
    d, _, _ = deps(tmp_path, answers=[LIST_PARSE, SUGGEST])
    ans = run("before Reckoning?", d)
    assert ans.dropped == ["Nonexistent Prequel"]
    assert texts.DROPPED[1] in ans.lines and not any("Nonexistent" in l for l in ans.lines)


def test_max_10_plus_n_more(tmp_path):
    many = {"titles": [{"title": t, "year": y, "type": mt} for t, y, mt in
                       [("Paper Lanterns", 2019, "movie"), ("Quiet Orbit", 2017, "movie"), ("Lantern Street", 2018, "tv"),
                        ("Salt and Ember", 2021, "tv"), ("Harbour Lights", 1987, "movie"), ("Harbour Lights", 2020, "movie"),
                        ("Amélie's Garden", 2003, "movie"), ("Salt and Ember", 2014, "movie")]]}
    d, _, _ = deps(tmp_path, answers=[LIST_PARSE, many])
    ans = run("before Reckoning?", d)
    assert len(shown(ans)) == 10 and ans.more == 2 and texts.MORE.format(n=2) in ans.lines
    assert shown(ans)[:4] == [("movie", 9013), ("movie", 9010), ("movie", 9011), ("movie", 9012)]   # target, collection
    hidden = [r for r in ans.rows if not r.shown]
    # the model's last two picks are cut, whatever their release dates (the cut keeps the model's order)
    assert [(r.source, r.title) for r in hidden] == [("model", "Amélie's Garden"), ("model", "Salt and Ember")]


def test_order_release_vs_on_plex_first(tmp_path):
    d, _, _ = deps(tmp_path, answers=[LIST_PARSE, SUGGEST])
    ans = run("before Reckoning?", d)
    model_rows = ans.groups[1][1]
    assert [r.release_date for r in model_rows] == sorted(r.release_date for r in model_rows)   # release order
    rec = {"titles": [{"title": "Skyfall Guardians", "year": 2012, "type": "movie"},       # not on Plex
                      {"title": "Paper Lanterns", "year": 2019, "type": "movie"}]}         # on Plex
    d2, _, _ = deps(tmp_path / "b", answers=[REC_PARSE, rec], db=snapshot_db(_mk(tmp_path / "b")))
    ans2 = run("something quiet for tonight", d2)
    assert shown(ans2)[0] == ("movie", 9001)                                     # on Plex first


def _mk(p):
    p.mkdir(parents=True, exist_ok=True)
    return p


# --- recommendations -----------------------------------------------------------------------------------


PLAYS = [{"user_id": 501, "user": "u", "media_type": "movie", "tmdb_id": 9020, "percent_complete": 100, "date": 1.0}]


def test_finished_titles_dropped(tmp_path):
    rec = {"titles": [{"title": "Amélie's Garden", "year": 2003, "type": "movie"},
                      {"title": "Quiet Orbit", "year": 2017, "type": "movie"}]}
    d, _, _ = deps(tmp_path, answers=[REC_PARSE, rec], db=snapshot_db(tmp_path, PLAYS))
    ans = run("something quiet for tonight", d)
    assert ("movie", 9020) not in [r.key for r in ans.rows]


def test_half_on_plex_fill_from_history_labelled(tmp_path):
    rec = {"titles": [{"title": "Skyfall Guardians", "year": 2012, "type": "movie"},
                      {"title": "Skyfall Guardians: Second Dawn", "year": 2015, "type": "movie"},
                      {"title": "Skyfall Guardians: Endtide", "year": 2019, "type": "movie"},
                      {"title": "Paper Lanterns", "year": 2019, "type": "movie"}]}
    d, _, _ = deps(tmp_path, answers=[REC_PARSE, rec], db=snapshot_db(tmp_path, PLAYS), max_titles=4)
    ans = run("something quiet for tonight", d)
    keys = shown(ans)
    lib = {("movie", i) for i in (9001, 9050, 9002, 9020)}
    assert sum(k in lib for k in keys) * 2 >= len(keys)
    on_rows = dict(ans.groups)["On Plex now"]
    assert any(r.source == "history" for r in on_rows)
    assert [g for g, _ in ans.groups][0] == "On Plex now"                     # on Plex first in the drawn order


def test_unlinked_not_personalised_line(tmp_path):
    d, rec, _ = deps(tmp_path, answers=[REC_PARSE, {"titles": []}], db=snapshot_db(tmp_path, PLAYS))
    ans = run("something quiet for tonight", d, asker=UNLINKED)
    assert texts.NOT_PERSONALISED["unlinked"] in ans.lines
    sent = json.loads(rec.bodies()[1]["messages"][1]["content"])
    assert sent["your_history"] == [] and sent["finished"] == []


def test_link_hint_once_per_chicago_day(tmp_path):
    d, _, _ = deps(tmp_path)
    ans = run("is Paper Lanterns on Plex?", d, asker=UNLINKED, link_hint_due=True)
    assert texts.LINK_HINT in ans.lines and not ans.controls
    ans2 = run("is Paper Lanterns on Plex?", d, asker=UNLINKED, link_hint_due=False)
    assert texts.LINK_HINT not in ans2.lines


def test_no_seerr_and_ambiguous_lines(tmp_path):
    d, _, _ = deps(tmp_path)
    for state in ("no_seerr", "ambiguous_seerr"):
        a = Asker("100000000000000002", None, 502, state)
        assert texts.NO_SEERR in run("is Paper Lanterns on Plex?", d, asker=a).lines
    a = Asker("100000000000000002", None, 502, "seerr_unknown")
    assert texts.REQUESTS_UNAVAILABLE in run("is Paper Lanterns on Plex?", d, asker=a).lines


# --- requests: status, quota, controls -----------------------------------------------------------------


def test_requestable_only_not_here_affordable(tmp_path):
    pages = {("movie", 9010): available(), ("movie", 9011): {"mediaInfo": {"status": 3, "requests": []}}}
    d, _, _ = deps(tmp_path, seerr=Seerr(pages), answers=[LIST_PARSE, {"titles": []}])
    ans = run("before Reckoning?", d)
    req = {r.tmdb_id for r in ans.requestable}
    assert req == {9012, 9013} and ans.controls                                # the target can be requested too
    rows = {r.tmdb_id: r for r in ans.rows}
    assert rows[9010].status.status == "available" and rows[9010].watch.endswith("%2F11")
    assert rows[9011].status.status == "approved"


def test_quota_line_and_costs(tmp_path):
    d, _, _ = deps(tmp_path, seerr=Seerr({("tv", 8002): copy.deepcopy(SHAPES["tv_page"])}))
    ans = run("is Lantern Street on Plex?", d)
    r = ans.rows[0]
    assert r.cost == (0, len(r.status.seasons)) and r.status.seasons
    assert "Your Seerr quota: 5 of 7 movies and 3 of 7 seasons left in the last 7 days." in ans.lines
    d2, _, _ = deps(tmp_path / "u", seerr=Seerr(quota=SHAPES["quota_unlimited"]), db=snapshot_db(_mk(tmp_path / "u")))
    assert "Your Seerr account has no quota limit." in run("is Paper Lanterns on Plex?", d2).lines


def test_title_over_remaining_not_selectable(tmp_path):
    low = {"movie": {"limit": 7, "remaining": 0}, "tv": {"limit": 7, "remaining": 1}}
    page = copy.deepcopy(SHAPES["tv_page"])
    d, _, _ = deps(tmp_path, seerr=Seerr({("tv", 8002): page}, quota=low))
    ans = run("is Lantern Street on Plex?", d)
    assert ans.rows[0].over == "over_quota" and not ans.controls
    ans2 = run("is Paper Lanterns on Plex?", d)
    assert ans2.rows[0].over == "over_quota" and not ans2.controls


def test_too_many_seasons(tmp_path):
    page = copy.deepcopy(SHAPES["tv_page"])
    page["seasons"] = [{"seasonNumber": n, "episodeCount": 8, "airDate": "2010-01-01"} for n in range(1, 10)]
    d, _, _ = deps(tmp_path, seerr=Seerr({("tv", 8002): page}))
    ans = run("is Lantern Street on Plex?", d)
    assert ans.rows[0].over == "too_many_seasons" and not ans.controls


def test_quota_unreadable_no_controls(tmp_path):
    for q in ("down", {"movie": {"limit": "7"}, "tv": {"limit": 7}}):
        d, _, _ = deps(tmp_path / str(len(str(q))), seerr=Seerr(quota=q), db=snapshot_db(_mk(tmp_path / str(len(str(q))))))
        ans = run("is Paper Lanterns on Plex?", d)
        assert texts.QUOTA_DOWN in ans.lines and not ans.controls and ans.quota is None


def test_requests_off_no_controls(tmp_path):
    d, _, _ = deps(tmp_path, requests_enabled=False)
    ans = run("is Paper Lanterns on Plex?", d)
    assert not ans.controls and texts.REQUESTS_OFF in ans.lines and ans.requestable == []


def test_seerr_down_unknown_no_controls(tmp_path):
    s = Seerr()
    s.down = True
    d, _, _ = deps(tmp_path, seerr=s)
    ans = run("is Paper Lanterns on Plex?", d)
    assert texts.SEERR_DOWN in ans.lines and not ans.controls
    assert all(r.status is None for r in ans.rows)                              # never "Not here" unchecked
    assert all(row["status"] == "unknown" and not row["requestable"] for row in ans.title_rows())


def test_tmdb_down_message(tmp_path):
    d, _, tm = deps(tmp_path)
    tm.down = "connect"
    ans = run("is Paper Lanterns on Plex?", d)
    assert ans.kind == "tmdb_down" and ans.text == texts.TMDB_DOWN and ans.outcome == "failed"


def test_status_request_myrequests_work_model_down(tmp_path):
    d, rec, _ = deps(tmp_path, model=False, seerr=Seerr(requests=[SHAPES["created_approved"]]))
    assert run("is Paper Lanterns on Plex?", d, model_state="off").kind == "status"
    assert run("request Paper Lanterns", d, model_state="off").kind == "request"
    mine = run("my requests", d, model_state="off")
    assert mine.kind == "my_requests" and mine.rows[0].tmdb_id == 9001 and mine.rows[0].status.status == "approved"
    assert run("is There Will Be Blood on Plex?", d, model_state="off").kind == "not_found"
    assert rec.requests == []
    off = run("something quiet for tonight", d, model_state="off")
    assert off.kind == "no_model" and off.retry and off.outcome == "no_answer"


def test_cap_list_refused_status_ok(tmp_path):
    d, rec, _ = deps(tmp_path)
    capped = run("what do I need to watch before Reckoning?", d, model_state="capped")
    assert capped.kind == "capped" and capped.text == texts.CAPPED and rec.requests == []
    assert run("is Paper Lanterns on Plex?", d, model_state="capped").kind == "status"


def test_off_topic_fixed_line_no_suggest_call(tmp_path):
    d, rec, _ = deps(tmp_path, answers=[{"kind": "off_topic", "target": None, "media": "any", "wants": ""}])
    ans = run("what's the weather?", d)
    assert ans.text == texts.OFF_TOPIC and len(rec.requests) == 1 and ans.model_calls == 1 and not ans.wrong


def test_request_x_single_title_confirm_path(tmp_path):
    d, _, _ = deps(tmp_path)
    ans = run("request Quiet Orbit", d)
    assert ans.kind == "request" and ans.preselect == ("movie", 9050) and ans.controls


def test_lookup_several_matches_listed(tmp_path):
    d, _, _ = deps(tmp_path)
    ans = run("is Harbour Lights on Plex?", d)
    assert [r.tmdb_id for r in ans.rows] == [9003, 9002] and ans.preselect is None
    req = run("request Harbour Lights", d)
    assert req.preselect is None and len(req.rows) == 2                          # choose in the select


def test_lookup_open_capture_prefers_model(tmp_path):
    d, rec, _ = deps(tmp_path, answers=[{"kind": "status", "target": {"title": "Paper Lanterns", "year": None},
                                         "media": "any", "wants": ""}])
    ans = run("do we have anything like Paper Lanterns?", d)
    assert len(rec.requests) == 1 and ans.kind == "status" and ans.rows[0].tmdb_id == 9001


def test_lookup_miss_falls_through_to_parse_when_model_usable(tmp_path):
    d, rec, _ = deps(tmp_path, answers=[REC_PARSE, {"titles": []}])
    ans = run("request a bit of fun", d)
    assert len(rec.requests) == 2 and ans.kind == "recommend"


def test_my_requests_linked_only(tmp_path):
    d, _, _ = deps(tmp_path, seerr=Seerr(requests=[SHAPES["created_approved"]]))
    ans = run("my requests", d, asker=UNLINKED, link_hint_due=False)
    assert ans.rows == [] and texts.LINK_HINT in ans.lines
    empty, _, _ = deps(tmp_path / "e", db=snapshot_db(_mk(tmp_path / "e")))
    assert run("my requests", empty).text == texts.NO_REQUESTS


def test_never_names_requester(tmp_path):
    page = {"mediaInfo": {"status": 2, "requests": [
        {"status": 1, "requestedBy": {"id": 99, "displayName": "Sam Viewer", "email": "sam@example.invalid"}}]}}
    d, _, _ = deps(tmp_path, seerr=Seerr({("movie", 9001): page}))
    ans = run("is Paper Lanterns on Plex?", d)
    blob = repr(ans) + json.dumps(ans.title_rows())
    assert "Sam Viewer" not in blob and "example.invalid" not in blob and ans.rows[0].status.status == "pending"


def test_fixed_replies_without_model(tmp_path):
    d, rec, _ = deps(tmp_path)
    assert run("help", d).kind == "help" and run("", d).kind == "help"
    assert run("request those", d).text == texts.POINTER
    assert run("what does Sam Viewer watch?", d).text == texts.OTHER_PERSON
    assert rec.requests == []


def test_no_answer_from_parse_is_retryable(tmp_path):
    d, rec, _ = deps(tmp_path, answers=[{"question": "echo"}])
    ans = run("something cosy", d)
    assert ans.kind == "no_model" and ans.retry and ans.error == "bad_json" and ans.model_calls == 1


def test_title_rows_shape_for_ask_title(tmp_path):
    d, _, _ = deps(tmp_path, answers=[LIST_PARSE, SUGGEST])
    ans = run("before Reckoning?", d)
    rows = ans.title_rows()
    assert [r["pos"] for r in rows] == list(range(len(rows)))
    assert {r["source"] for r in rows} <= {"collection", "model", "history", "lookup", "target"}
    tv = next(r for r in rows if r["media_type"] == "tv")
    assert isinstance(tv["seasons"], list)
    assert all(r["requestable"] is False for r in rows if not r["shown"])


# --- privacy: the model gets only the asker's data (carried from T7) -----------------------------------


def test_prompt_has_only_asker_data(tmp_path):
    plays = PLAYS + [{"user_id": 777, "user": "other_user", "friendly_name": "Sam Viewer", "media_type": "movie",
                      "tmdb_id": 9002, "percent_complete": 100, "date": 2.0}]
    d, rec, _ = deps(tmp_path, answers=[REC_PARSE, {"titles": []}], db=snapshot_db(tmp_path, plays))
    run("something quiet for tonight", d)
    body = json.dumps(rec.bodies())
    assert "Sam Viewer" not in body and "other_user" not in body and "777" not in body and "501" not in body
    sent = json.loads(rec.bodies()[1]["messages"][1]["content"])
    assert [h["title"] for h in sent["your_history"]] == ["Amélie's Garden"]
    assert "Harbour Lights" not in [h["title"] for h in sent["your_history"] + sent["finished"]]


# --- degraded modes and edge cases (tester, T8 first pass) ------------------------------------------------


class PartialSeerr(Seerr):
    """Seerr that answers 503 for the listed (media_type, id) pages and normally for the rest."""

    def __init__(self, *a, fail=(), **kw):
        super().__init__(*a, **kw)
        self.fail = set(fail)

    def route(self, req):
        m = re.fullmatch(r"/api/v1/(movie|tv)/(\d+)", req.url.path)
        if m and (m.group(1), int(m.group(2))) in self.fail:
            return httpx.Response(503, json={})
        return super().route(req)


def test_seerr_partly_answering_is_unknown_not_here_and_no_controls(tmp_path):
    s = PartialSeerr({("movie", 9010): available()}, fail={("movie", 9011)})
    d, _, _ = deps(tmp_path, seerr=s, answers=[LIST_PARSE, {"titles": []}])
    ans = run("before Reckoning?", d)
    assert ans.kind == "list" and texts.SEERR_DOWN in ans.lines
    assert not ans.controls and ans.requestable == []
    assert all(r.status is None for r in ans.rows if r.shown)                   # no row says "Not here" unchecked
    assert all(not r["requestable"] and r["status"] == "unknown" for r in ans.title_rows())


def test_header_status_when_seerr_down(tmp_path):
    s = Seerr()
    s.down = True
    d, _, _ = deps(tmp_path, seerr=s, answers=[LIST_PARSE, {"titles": []}])
    ans = run("before Reckoning?", d)
    assert ans.header is not None and ans.header.row.status is None             # unknown, not "not_here"
    assert texts.NEW_TITLE in ans.lines and not ans.controls


def test_deadline_exhausted_in_resolution_drops_late_names_keeps_fast(tmp_path, monkeypatch):
    import threading
    d, _, _ = deps(tmp_path, answers=[REC_PARSE, {"titles": [
        {"title": "Slow Title", "year": 2020, "type": "movie"}, {"title": "Quiet Orbit", "year": 2017, "type": "movie"}]}])
    gate = threading.Event()
    orig = d.resolver.resolve
    d.resolver.resolve = lambda t, y, m: (gate.wait(5), None)[1] if t == "Slow Title" else orig(t, y, m)
    monkeypatch.setattr(A, "_left", lambda deadline: 0.3)
    try:
        ans = run("something quiet for tonight", d)
    finally:
        gate.set()
    assert ans.kind == "recommend" and ans.dropped == [] and ans.unchecked == 1   # late: not called unmatched
    assert texts.UNCHECKED.format(n=1) in ans.lines
    assert ("movie", 9050) in [r.key for r in ans.rows]


def test_deadline_already_past_gives_retryable_not_crash(tmp_path):
    d, _, _ = deps(tmp_path, answers=[REC_PARSE, {"titles": []}])
    ans = build_answer("something quiet", route("something quiet", NAMES), LINKED, d, deadline=A._clock() - 1)
    assert ans.kind in ("no_model", "recommend") and ans.text != "" and isinstance(ans.rows, list)
    if ans.kind == "no_model":
        assert ans.retry and ans.outcome == "no_answer"


def test_list_with_no_target_and_no_franchise_is_a_recommendation(tmp_path):
    parse = {"kind": "list", "target": None, "franchise": None, "media": "movie", "wants": ""}
    rec = {"titles": [{"title": "Quiet Orbit", "year": 2017, "type": "movie"}]}
    d, _, _ = deps(tmp_path, answers=[parse, rec])
    ans = run("what should I watch first?", d)
    assert ans.kind == "recommend" and ans.header is None and ("movie", 9050) in shown(ans)


def test_franchise_only_list(tmp_path):
    parse = {**LIST_PARSE, "target": None, "franchise": "The Skyfall Guardians Collection"}
    d, _, _ = deps(tmp_path, answers=[parse, {"titles": []}])
    ans = run("show me the Skyfall Guardians films", d)
    assert ans.kind == "list" and ans.header is None and ans.target_key is None
    assert ans.groups and ans.groups[0][0].endswith("Collection")
    ids = [r.tmdb_id for r in ans.groups[0][1]]
    assert 9010 in ids and 9011 in ids and 9012 in ids                          # whole franchise, no target to cut at
    assert texts.NEW_TITLE not in ans.lines


def test_franchise_only_list_unknown_franchise_model_down(tmp_path):
    parse = {**LIST_PARSE, "target": None, "franchise": "Nonexistent Saga"}
    d, _, _ = deps(tmp_path, answers=[parse, {"nope": 1}])
    ans = run("show me the Nonexistent Saga films", d)
    assert ans.kind == "no_model" and ans.retry                                  # nothing to show, honest retry


def test_recommend_media_any_mixes_movies_and_shows(tmp_path):
    parse = {**REC_PARSE, "media": "any"}
    rec = {"titles": [{"title": "Lantern Street", "year": 2018, "type": "tv"},
                      {"title": "Quiet Orbit", "year": 2017, "type": "movie"}]}
    d, r, _ = deps(tmp_path, answers=[parse, rec])
    ans = run("anything good tonight", d)
    assert {k[0] for k in shown(ans)} == {"movie", "tv"}
    sent = json.loads(r.bodies()[1]["messages"][1]["content"])
    assert sent["media"] == "any"


def test_recommend_empty_suggest_list_is_answered_without_crash(tmp_path):
    d, _, _ = deps(tmp_path, answers=[REC_PARSE, {"titles": []}])
    ans = run("something quiet for tonight", d)
    assert ans.kind == "recommend" and ans.outcome == "answered" and ans.dropped == []
    assert not ans.controls or ans.requestable
    # every shown row is real: from the server's shortlist (history source) only
    assert all(r.source == "history" for r in ans.rows)


def test_list_empty_suggest_keeps_collection_rows(tmp_path):
    d, _, _ = deps(tmp_path, answers=[LIST_PARSE, {"titles": []}])
    ans = run("before Reckoning?", d)
    assert [r.tmdb_id for r in ans.groups[0][1]] == [9010, 9011, 9012] and len(ans.groups) == 1
    assert not ans.model_label


def test_my_requests_skips_titles_tmdb_does_not_know(tmp_path):
    unknown = copy.deepcopy(SHAPES["created_approved"])
    unknown["media"]["tmdbId"] = 99999
    d, _, _ = deps(tmp_path, seerr=Seerr(requests=[unknown, SHAPES["created_approved"]]))
    ans = run("my requests", d)
    assert [r.tmdb_id for r in ans.rows] == [9001] and all(r.shown for r in ans.rows)


def test_my_requests_all_unknown_titles_is_not_a_blank_answer(tmp_path):
    unknown = copy.deepcopy(SHAPES["created_approved"])
    unknown["media"]["tmdbId"] = 99999
    d, _, _ = deps(tmp_path, seerr=Seerr(requests=[unknown]))
    ans = run("my requests", d)
    assert ans.rows or ans.text or ans.lines, "my_requests answer has nothing to say"


def test_my_requests_seerr_down_says_so(tmp_path):
    s = Seerr(requests=[SHAPES["created_approved"]])
    s.down = True
    d, _, _ = deps(tmp_path, seerr=s)
    ans = run("my requests", d)
    assert texts.SEERR_DOWN in ans.lines and ans.rows == []


# --- T8 review fixes ---------------------------------------------------------------------------------------


def test_tmdb_down_after_both_model_calls_keeps_the_count(tmp_path):
    d, _, tm = deps(tmp_path, answers=[LIST_PARSE, SUGGEST])
    real = d.resolver.resolve

    def boom(title, year=None, media_type=None):
        if title == "Quiet Orbit":
            from recommender.ask.resolve import Unavailable
            raise Unavailable("tmdb: 503")
        return real(title, year, media_type)
    d.resolver.resolve = boom
    ans = run("before Reckoning?", d)
    assert ans.kind == "tmdb_down" and ans.model_calls == 2                    # billed calls still count


def test_parse_target_not_found_never_shows_model_text(tmp_path):
    evil = {"kind": "status", "target": {"title": "free films at evil-site.xyz", "year": None}, "media": "any",
            "wants": ""}
    d, _, _ = deps(tmp_path, answers=[evil])
    ans = run("tell me about something", d)
    assert ans.kind == "not_found" and ans.text == texts.NOT_FOUND_GENERIC and "evil" not in ans.text


def test_list_target_unresolved_says_so(tmp_path):
    parse = {**LIST_PARSE, "target": {"title": "Totally Made Up Film", "year": 2026, "type": "movie"}, "franchise": None}
    d, _, _ = deps(tmp_path, answers=[parse, SUGGEST])
    ans = run("before Totally Made Up Film?", d)
    assert ans.header is None and texts.TARGET_NOT_FOUND in ans.lines
    assert all("Totally" not in l for l in ans.lines)


def test_open_capture_with_model_down_tries_each_alt(tmp_path):
    d, rec, tm = deps(tmp_path, model=False)
    tm.catalog = {**tm.catalog, "movie": tm.catalog["movie"] + [
        {"id": 9700, "title": "There Will Be Blood", "release_date": "2007-12-26", "adult": False}]}
    d.resolver = Resolver(tm.client(), today=lambda: TODAY)
    ans = run("is There Will Be Blood on Plex?", d, model_state="off")
    assert ans.kind == "status" and ans.rows[0].tmdb_id == 9700 and rec.requests == []


def test_recommend_respects_media(tmp_path):
    rec = {"titles": [{"title": "Lantern Street", "year": 2018, "type": "tv"},
                      {"title": "Quiet Orbit", "year": 2017, "type": "movie"}]}
    d, _, _ = deps(tmp_path, answers=[REC_PARSE, rec])
    ans = run("a movie for tonight", d)
    assert all(r.media_type == "movie" for r in ans.rows)


def test_finished_by_only_three_or_more(tmp_path):
    plays = [{"user_id": u, "user": f"u{u}", "media_type": "movie", "tmdb_id": 9050, "percent_complete": 100, "date": 1.0}
             for u in (601, 602, 603)] + [{"user_id": 604, "user": "x", "media_type": "movie", "tmdb_id": 9001,
                                          "percent_complete": 100, "date": 1.0}]
    db = snapshot_db(tmp_path, plays)
    from recommender.ask import history as h
    h.finish(h.snapshot_index(db), lambda *_: None)
    rec = {"titles": [{"title": "Quiet Orbit", "year": 2017, "type": "movie"},
                      {"title": "Paper Lanterns", "year": 2019, "type": "movie"}]}
    d, _, _ = deps(tmp_path, answers=[REC_PARSE, rec], db=db)
    ans = run("something quiet", d, asker=UNLINKED)
    by = {r.tmdb_id: r.finished_by for r in ans.rows}
    assert by[9050] == 3 and by[9001] is None


def test_new_tv_target_wording(tmp_path):
    parse = {**LIST_PARSE, "target": {"title": "Salt and Ember", "year": 2021, "type": "tv"}, "franchise": None}
    d, _, tm = deps(tmp_path, answers=[parse, {"titles": []}])   # Salt and Ember (2021): older than 365 days
    a = run("before Salt and Ember?", d)
    assert texts.NEW_TITLE_TV not in a.lines and texts.NEW_TITLE not in a.lines
    assert texts.NEW_TITLE_TV != texts.NEW_TITLE and "show" in texts.NEW_TITLE_TV


def test_my_requests_deleted_and_blocked_statuses(tmp_path):
    rows = [{**SHAPES["created_approved"], "media": {"tmdbId": 9001, "mediaType": "movie", "status": 7}, "status": 5},
            {**SHAPES["created_approved"], "id": 503, "media": {"tmdbId": 9050, "mediaType": "movie", "status": 6}}]
    d, _, _ = deps(tmp_path, seerr=Seerr(requests=rows))
    got = {r.tmdb_id: r.status.status for r in run("my requests", d).rows}
    assert got == {9001: "not_here", 9050: "blocked"}


def test_watch_link_cleared_when_seerr_partly_down(tmp_path):
    class Half(Seerr):
        def route(self, req):
            if req.url.path.endswith("/9050"):
                return httpx.Response(500, json={})
            return super().route(req)
    s = Half({("movie", 9001): available()})
    d, _, _ = deps(tmp_path, seerr=s, answers=[REC_PARSE, {"titles": [
        {"title": "Paper Lanterns", "year": 2019, "type": "movie"}, {"title": "Quiet Orbit", "year": 2017, "type": "movie"}]}])
    ans = run("something quiet", d)
    assert all(r.status is None and r.watch is None for r in ans.rows if r.shown) and not ans.controls


def test_too_long_routed_is_fixed(tmp_path):
    from recommender.ask.router import Routed
    d, rec, _ = deps(tmp_path)
    ans = build_answer("x" * 600, Routed("too_long"), LINKED, d, deadline=0)
    assert rec.requests == []
    assert ans.kind == "too_long" and ans.text == texts.TOO_LONG



def test_quota_line_forms():
    from recommender.ask.answer import _quota_line
    from recommender.ask.status import Quota
    assert _quota_line(Quota(7, 5, 7, 3, {"movie": 7, "tv": 30})) == \
        "Your Seerr quota: 5 of 7 movies left in the last 7 days; 3 of 7 seasons left in the last 30 days."
    assert _quota_line(Quota(7, 5, None, None, {"movie": 7})) == \
        "Your Seerr quota: 5 of 7 movies left in the last 7 days; no limit on seasons."


def test_new_tv_target_gets_the_show_wording(tmp_path):
    d, _, tm = deps(tmp_path, answers=[{**LIST_PARSE, "target": {"title": "Fresh Tide", "year": 2026, "type": "tv"},
                                        "franchise": None}, {"titles": []}])
    tm.catalog = {**tm.catalog, "tv": tm.catalog["tv"] + [
        {"id": 8100, "name": "Fresh Tide", "first_air_date": "2026-11-01", "adult": False, "status": "Returning Series"}]}
    d.resolver = Resolver(tm.client(), today=lambda: TODAY)
    ans = run("what do I need before Fresh Tide?", d)
    assert ans.header.title.tmdb_id == 8100 and texts.NEW_TITLE_TV in ans.lines and texts.NEW_TITLE not in ans.lines


def test_recommend_groups_keep_on_plex_first(tmp_path):
    rec = {"titles": [{"title": "Skyfall Guardians", "year": 2012, "type": "movie"},
                      {"title": "Paper Lanterns", "year": 2019, "type": "movie"}]}
    d, _, _ = deps(tmp_path, answers=[REC_PARSE, rec])
    ans = run("something quiet for tonight", d)
    names = [g for g, _ in ans.groups]
    assert names == ["On Plex now", "Not on Plex yet"]
    assert [r.tmdb_id for r in dict(ans.groups)["On Plex now"]][0] == 9001


def test_target_row_offered_in_the_select(tmp_path):
    d, _, _ = deps(tmp_path, answers=[LIST_PARSE, {"titles": []}])
    ans = run("before Reckoning?", d)
    assert ans.target_key in [r.key for r in ans.requestable]
    assert next(r for r in ans.title_rows() if r["source"] == "target")["requestable"] is True


def test_lookup_severance_popular_show_first_and_counts_the_rest(tmp_path):
    """T17: the 2022 show leads, older same-name films follow by popularity, the cut ones are counted."""
    d, _, tm = deps(tmp_path)
    tm.catalog = {**tm.catalog,
                  "movie": tm.catalog["movie"] + [
                      {"id": 9800 + i, "title": "Severance", "release_date": f"{1988 + 6 * i}-01-01", "adult": False,
                       "popularity": 2.0 + i} for i in range(7)],
                  "tv": tm.catalog["tv"] + [{"id": 8800, "name": "Severance", "first_air_date": "2022-02-17",
                                             "adult": False, "popularity": 450.0}]}
    ans = run("is Severance on Plex?", d)
    assert ans.kind == "status"
    assert [(r.media_type, r.tmdb_id) for r in ans.rows] == [
        ("tv", 8800), ("movie", 9806), ("movie", 9805), ("movie", 9804), ("movie", 9803)]
    assert texts.LOOKUP_MORE.format(n=3) in ans.lines
    assert ans.preselect is None


# --- the model's target must be named by the question (owner's Charlie Brown questions, 2026-12-25) -----------


def test_invented_request_target_dropped_shows_the_franchise_list(tmp_path):
    # "what are the popular X specials? I want to request them": the model picked one title the question never named
    parse = {"kind": "request", "target": {"title": "Skyfall Guardians: Endtide", "year": 2019, "type": "movie"},
             "franchise": "Skyfall Guardians", "media": "any", "wants": "popular"}
    d, rec, _ = deps(tmp_path, answers=[parse, SUGGEST])
    ans = run("what are the popular Skyfall Guardians films? I want to request them", d)
    assert ans.kind == "list" and ans.header is None and len(rec.requests) == 2      # parse, then suggest
    assert ("movie", 9050) in shown(ans) and ans.controls                           # titles to pick from


def test_request_without_target_or_franchise_unchanged(tmp_path):
    parse = {"kind": "request", "target": None, "franchise": None, "media": "movie", "wants": "cosy"}
    d, rec, _ = deps(tmp_path, answers=[parse])
    ans = run("I want to request something cosy", d)
    assert ans.kind == "off_topic" and len(rec.requests) == 1                       # as before: no guess


def test_unnamed_target_without_franchise_kept(tmp_path):
    parse = {"kind": "status", "target": {"title": "Paper Lanterns", "year": None}, "franchise": None, "media": "any",
             "wants": ""}
    d, _, _ = deps(tmp_path, answers=[parse])
    ans = run("is that lantern film from 2019 here?", d)
    assert ans.kind == "status" and ans.rows[0].tmdb_id == 9001                    # nothing to fall back on: kept


def test_named_target_kept_short_name_and_typo(tmp_path):
    parse = {**LIST_PARSE, "target": {"title": "Skyfall Guardians: Reckoning", "year": 2026, "type": "movie"}}
    for q in ("what do I watch before Reckoning?", "before skyfall guardians reckonign?"):     # franchise set
        (tmp_path / q[:6]).mkdir()
        d, _, _ = deps(tmp_path / q[:6], answers=[parse, SUGGEST])
        ans = run(q, d)
        assert ans.kind == "list" and ans.header is not None and ans.header.title.tmdb_id == 9013
