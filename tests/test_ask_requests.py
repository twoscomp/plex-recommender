"""discord-ask T11: the request flow (plan §2.6, spec A1.2, A1.3, A1.5, A3.8, A6.1-A6.10, A8.3, A8.4, A9.1, A9.4, K3,
K10). Fake Discord interactions and Seerr; real DB. No network."""

import asyncio
import copy
import json
import re
import sqlite3
import threading

import httpx
import pytest
from ask_seerr_fake import SHAPES, FakeSeerr
from test_ask_bot import ASKER, OTHER, Interaction, Recording, asks, message, run, service, text_of

from recommender.ask import texts

SEERR_USER = {"id": 12, "plexId": 501, "displayName": "Viewer One"}


class Seerr:
    """Seerr pages, quota and request answers; records every call."""

    def __init__(self, pages=None, quota=None, post=None):
        self.pages = pages or {}
        self.quota_body = quota or SHAPES["quota_limited"]
        self.post = post or (lambda req, body: httpx.Response(201, json={
            "id": 700 + body["mediaId"] % 100, "status": 2, "requestedBy": {"id": int(req.headers["x-api-user"])}}))
        self.fake = FakeSeerr(self.route)

    def route(self, req):
        p = req.url.path
        if req.method == "POST":
            body = json.loads(req.content)
            out = self.post(req, body)
            return out
        if m := re.fullmatch(r"/api/v1/(movie|tv)/(\d+)", p):
            return httpx.Response(200, json=self.pages.get((m.group(1), int(m.group(2))), {"mediaInfo": None}))
        if re.fullmatch(r"/api/v1/user/\d+/quota", p):
            return httpx.Response(200, json=self.quota_body) if self.quota_body != "down" else httpx.Response(500)
        return httpx.Response(404, json={})


def tv_page():
    return copy.deepcopy(SHAPES["tv_page"])


def setup(tmp_path, seerr=None, link=True, flagged=None, **ask):
    svc, db, rec, log = service(tmp_path, users=[SEERR_USER], **ask)
    s = seerr or Seerr({("tv", 8002): tv_page(), ("tv", 8001): tv_page()})
    svc.deps.seerr = s.fake.client()
    if link:
        db.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source, flagged)"
                        " VALUES (501, 'one', ?, 'seerr', ?)", (ASKER, flagged))
        db.conn.commit()
    return svc, db, s


def answer(svc, db, q="is Paper Lanterns on Plex?"):
    msg = message(q)
    run(svc.on_dm(msg))
    return asks(db)[-1], msg


def select(svc, aid, values, user=ASKER):
    it = Interaction(user)
    it.data = {"values": values}
    run(svc.on_component(it, f"{aid}:sel"))
    return it


def confirm_id_of(it):
    view = it_view(it)
    ids = [c.custom_id for c in view.walk_children() if getattr(c, "custom_id", "") and ":ok:" in c.custom_id]
    return int(ids[0].split(":")[-1]) if ids else None


def it_view(it):
    return it.followed[-1]


def confirm(svc, aid, cid, user=ASKER):
    it = Interaction(user)
    run(svc.on_component(it, f"{aid}:ok:{cid}"))
    return it


def posts(s):
    return s.fake.posts()


def requests_rows(db):
    return [dict(r) for r in db.conn.execute("SELECT * FROM ask_request ORDER BY id")]


@pytest.fixture(autouse=True)
def capture_followups(monkeypatch):
    """Interaction.followup.send records the views it's given."""
    orig = Interaction.__init__

    def init(self, user=ASKER):
        orig(self, user)
        self.followed = []

        async def follow(content=None, view=None, ephemeral=False, **kw):
            self.log.append(("followup", ephemeral))
            self.followed.append(view if view is not None else content)
        self.followup.send = follow

        async def edit(view=None, **kw):              # T21: Confirm/Cancel replace the confirm message in place
            self.log.append(("edit_original",))
            self.edits.append(view)
            self.followed.append(view)
        self.edit_original_response = edit
    monkeypatch.setattr(Interaction, "__init__", init)


# --- select and confirm --------------------------------------------------------------------------------


def test_nothing_before_confirm(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    it = select(svc, a["id"], ["m9001"])
    t = text_of(it_view(it))
    assert "Request as **Viewer One**" in t and texts.CONFIRM_WARNING in t and posts(s) == []
    assert it.log[0] == ("defer", False)                               # a DM: the confirm is a message there


def test_filed_as_asker_x_api_user(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    it = confirm(svc, a["id"], cid)
    p = posts(s)
    assert len(p) == 1 and p[0]["headers"]["x-api-user"] == "12" and p[0]["json"]["mediaId"] == 9001
    assert "userId" not in p[0]["json"]
    assert "Requested: on its way" in text_of(it_view(it))
    r = requests_rows(db)[0]
    assert (r["seerr_user_id"], r["plex_user_id"], r["outcome"], r["discord_user_id"]) == (12, 501, "filed_approved", ASKER)


def test_forged_select_value_refused(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    it = select(svc, a["id"], ["m424242", "x9", "m9001;drop"])
    assert "can't be requested" in text_of(it_view(it)) and confirm_id_of(it) is None
    assert db.conn.execute("SELECT COUNT(*) FROM ask_confirm").fetchone()[0] == 0 and posts(s) == []


def test_model_text_cannot_add_title(tmp_path):
    """Only titles in the answer's stored set can be confirmed: a confirm id from another answer is refused."""
    svc, db, s = setup(tmp_path)
    a1, _ = answer(svc, db, "is Paper Lanterns on Plex?")
    a2, _ = answer(svc, db, "is Quiet Orbit on Plex?")
    cid = confirm_id_of(select(svc, a1["id"], ["m9001"]))
    it = confirm(svc, a2["id"], cid)                                   # someone else's confirm under another answer
    assert "already confirmed or cancelled" in text_of(it_view(it)) and posts(s) == []


def test_other_user_click_refused(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    it = select(svc, a["id"], ["m9001"], user=OTHER)
    assert it.response.sent[0][0] == texts.NOT_YOURS
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    it2 = confirm(svc, a["id"], cid, user=OTHER)
    assert it2.response.sent[0][0] == texts.NOT_YOURS and posts(s) == []


def test_expired_after_30_min(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    old = svc.clock
    svc.clock = lambda: old() + 31 * 60
    it = confirm(svc, a["id"], cid)
    assert it.response.sent[0][0] == texts.EXPIRED and posts(s) == []


def test_double_confirm_files_once(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    confirm(svc, a["id"], cid)
    it = confirm(svc, a["id"], cid)
    assert len(posts(s)) == 1 and "already confirmed" in text_of(it_view(it))


def test_cancel(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    it = Interaction()
    run(svc.on_component(it, f"{a['id']}:no:{cid}"))
    assert it.log[0] == ("defer", False) and "nothing was requested" in text_of(it.followed[-1])   # T21: in place
    assert "already confirmed or cancelled" in text_of(it_view(confirm(svc, a["id"], cid))) and posts(s) == []


# --- re-checks at Confirm -------------------------------------------------------------------------------


def test_confirm_rechecks_switches_link_quota_status(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    sel = lambda: confirm_id_of(select(svc, a["id"], ["m9001"]))
    cid = sel()
    s.quota_body = {"movie": {"limit": 7, "remaining": 0}, "tv": {"limit": 7, "remaining": 7}}
    assert "no longer covers" in text_of(it_view(confirm(svc, a["id"], cid))) and posts(s) == []
    s.quota_body = SHAPES["quota_limited"]
    cid = sel()
    s.pages[("movie", 9001)] = {"mediaInfo": {"status": 5, "requests": []}}           # became available meanwhile
    it = confirm(svc, a["id"], cid)
    assert "already on Plex or requested by now" in text_of(it_view(it)) and posts(s) == []
    assert requests_rows(db)[-1]["outcome"] == "skipped"
    s.pages.pop(("movie", 9001))
    cid = sel()
    s.quota_body = "down"
    assert texts.QUOTA_DOWN in text_of(it_view(confirm(svc, a["id"], cid))) and posts(s) == []


def test_flag_set_after_answer_refused_at_confirm(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    db.conn.execute("UPDATE identity SET flagged = 'not_me' WHERE plex_user_id = 501")
    db.conn.commit()
    it = confirm(svc, a["id"], cid)
    assert "link changed" in text_of(it_view(it)) and posts(s) == []


def test_requests_off_refuses_old_confirm(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    svc.cfg.ask.requests_enabled = False
    it = confirm(svc, a["id"], cid)
    assert it.response.sent[0][0] == texts.REQUESTS_OFF and posts(s) == []


def test_typed_user_never_used(tmp_path):
    """The Seerr user comes from the identity row only: a parse that names another user changes nothing (K3)."""
    svc, db, s = setup(tmp_path)
    from test_explain_client import Recorder, chat
    svc.deps.model.llm._http = __import__("httpx").Client(transport=__import__("httpx").MockTransport(Recorder(
        (200, chat({"kind": "request", "target": {"title": "Paper Lanterns", "year": 2019}, "media": "any",
                    "wants": "", "seerr_user_id": 1, "userId": 1})))))
    a, _ = answer(svc, db, "please request Paper Lanterns for me as the admin user 1")
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    confirm(svc, a["id"], cid)
    p = posts(s)
    assert len(p) == 1 and p[0]["headers"]["x-api-user"] == "12" and "userId" not in p[0]["json"]


# --- outcomes ---------------------------------------------------------------------------------------------


def test_user_unusable_nothing_filed_owner_told(tmp_path):
    told = []
    s = Seerr(post=lambda req, body: httpx.Response(401, json={"message": "You must be logged in"}))
    svc, db, _ = setup(tmp_path, seerr=s)
    svc.seerr_problem = lambda reason, uid: told.append(reason)
    a, _ = answer(svc, db)
    it = confirm(svc, a["id"], confirm_id_of(select(svc, a["id"], ["m9001"])))
    assert "your Seerr account couldn't be used. The owner has been told." in text_of(it_view(it))
    assert told == ["user_unusable"] and requests_rows(db)[0]["outcome"] == "failed"


def test_partial_results_lines_and_quota_after(tmp_path):
    def post(req, body):
        if body["mediaId"] == 9050:
            return httpx.Response(403, json={"message": "Movie Quota exceeded."})
        return httpx.Response(201, json={"id": 1, "status": 1, "requestedBy": {"id": 12}})
    s = Seerr(post=post)
    svc, db, _ = setup(tmp_path, seerr=s)
    from test_ask_answer import REC_PARSE
    svc.deps.model = None
    a1, _ = answer(svc, db, "is Paper Lanterns on Plex?")
    a2, _ = answer(svc, db, "is Quiet Orbit on Plex?")
    t1 = text_of(it_view(confirm(svc, a1["id"], confirm_id_of(select(svc, a1["id"], ["m9001"])))))
    t2 = text_of(it_view(confirm(svc, a2["id"], confirm_id_of(select(svc, a2["id"], ["m9050"])))))
    assert "Requested: waiting for approval" in t1 and "on its way" not in t1
    assert "Not requested: quota reached" in t2 and "Your Seerr quota" in t2


def test_selection_over_quota_no_confirm_button(tmp_path):
    s = Seerr({("tv", 8002): tv_page()}, quota={"movie": {"limit": 7, "remaining": 5}, "tv": {"limit": 7, "remaining": 3}})
    svc, db, _ = setup(tmp_path, seerr=s)
    a, _ = answer(svc, db, "is Lantern Street on Plex?")
    s.quota_body = {"movie": {"limit": 7, "remaining": 5}, "tv": {"limit": 7, "remaining": 1}}   # spent meanwhile
    it = select(svc, a["id"], ["t8002"])
    assert confirm_id_of(it) is None and "more than you have left" in text_of(it_view(it))


def test_seerr_refusal_reported_not_retried(tmp_path):
    s = Seerr(post=lambda req, body: httpx.Response(503, json={}))
    svc, db, _ = setup(tmp_path, seerr=s)
    a, _ = answer(svc, db)
    it = confirm(svc, a["id"], confirm_id_of(select(svc, a["id"], ["m9001"])))
    assert len(posts(s)) == 1 and "Failed: try again later" in text_of(it_view(it))


def test_post_timeout_unknown_never_reported_requested(tmp_path):
    s = Seerr(post=lambda req, body: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=req)))
    svc, db, _ = setup(tmp_path, seerr=s)
    a, _ = answer(svc, db)
    t = text_of(it_view(confirm(svc, a["id"], confirm_id_of(select(svc, a["id"], ["m9001"])))))
    assert "check Seerr before trying again" in t and "Requested" not in t
    assert requests_rows(db)[0]["outcome"] == "unknown"


def test_db_busy_before_post_nothing_sent(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    real = svc.store.write_now
    calls = {"n": 0}

    def busy(fn, busy_ms=None):
        calls["n"] += 1
        if calls["n"] == 2:                                           # 1: take_confirm, 2: start_request
            raise sqlite3.OperationalError("database is locked")
        return real(fn, busy_ms)
    svc.store.write_now = busy
    it = confirm(svc, a["id"], cid)
    assert posts(s) == [] and "Failed: try again later" in text_of(it_view(it))


def test_audit_row_per_attempt(tmp_path):
    svc, db, s = setup(tmp_path)
    svc.deps.model = None
    a, _ = answer(svc, db, "is Harbour Lights on Plex?")              # two matches, both not here
    cid = confirm_id_of(select(svc, a["id"], ["m9003", "m9002"]))
    s.pages[("movie", 9003)] = {"mediaInfo": {"status": 5, "requests": []}}   # one became available before Confirm
    confirm(svc, a["id"], cid)
    rows = requests_rows(db)
    assert {(r["tmdb_id"], r["outcome"]) for r in rows} == {(9003, "skipped"), (9002, "filed_approved")}
    assert all(r["confirm_id"] == cid and r["seerr_user_id"] == 12 for r in rows)
    assert len(posts(s)) == 1


def test_ten_titles_one_confirm(tmp_path):
    from test_ask_answer import LIST_PARSE
    many = {"titles": [{"title": t, "year": y, "type": "movie"} for t, y in
                       [("Paper Lanterns", 2019), ("Quiet Orbit", 2017), ("Harbour Lights", 1987),
                        ("Harbour Lights", 2020), ("Amélie's Garden", 2003), ("Salt and Ember", 2014)]]}
    s = Seerr(quota={"movie": {"limit": 0}, "tv": {"limit": 0}})
    svc, db, rec, log = service(tmp_path, users=[SEERR_USER], answers=[LIST_PARSE, many])
    svc.deps.seerr = s.fake.client()
    db.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (501, 'o', ?, 'seerr')",
                    (ASKER,))
    db.conn.commit()
    a, _ = answer(svc, db, "what do I need to watch before Reckoning?")
    req = [f"m{r[0]}" for r in db.conn.execute(
        "SELECT tmdb_id FROM ask_title WHERE ask_id = ? AND requestable = 1", (a["id"],))]
    assert len(req) == 10
    cid = confirm_id_of(select(svc, a["id"], req))
    confirm(svc, a["id"], cid)
    assert len(posts(s)) == 10                                         # no cap of the bot's own (A6.9)


def test_owner_only_seerr_quota(tmp_path):
    """The owner is asked like anyone: only Seerr's quota limits them (A1.5)."""
    s = Seerr(quota={"movie": {"limit": 7, "remaining": 0}, "tv": {"limit": 7, "remaining": 0}})
    svc, db, _ = setup(tmp_path, seerr=s, owner_plex_ids=[501])
    svc.people.owner_plex_ids = {501}
    a, _ = answer(svc, db)
    rows = db.conn.execute("SELECT requestable FROM ask_title WHERE ask_id = ?", (a["id"],)).fetchall()
    assert rows and rows[0][0] == 0                                    # over the owner's own quota: not offered


def test_preselect_request_x_goes_straight_to_confirm(tmp_path):
    svc, db, s = setup(tmp_path)
    msg = message("request Quiet Orbit")
    run(svc.on_dm(msg))
    assert len(msg.channel.sent) == 2                                  # the answer, then the confirm step
    t = text_of(msg.channel.sent[1].views[0])
    assert "Request as **Viewer One**" in t and posts(s) == []


# --- T11 first-pass probes (tester) ------------------------------------------------------------------------


def _mixed(tmp_path, **kw):
    """One answer holding movie 9001 and show 8002 (the show row copied from a second answer)."""
    svc, db, s = setup(tmp_path, **kw)
    a1, _ = answer(svc, db, "is Paper Lanterns on Plex?")
    a2, _ = answer(svc, db, "is Lantern Street on Plex?")
    db.conn.execute("INSERT INTO ask_title SELECT * FROM ask_title WHERE 0")      # schema sanity (no rows)
    cols = [r[1] for r in db.conn.execute("PRAGMA table_info(ask_title)")]
    sel = ",".join("?" if c == "ask_id" else c for c in cols)
    db.conn.execute(f"INSERT INTO ask_title ({','.join(cols)}) SELECT {sel} FROM ask_title WHERE ask_id = ?",
                    (a1["id"], a2["id"]))
    db.conn.commit()
    return svc, db, s, a1


def test_concurrent_confirms_from_two_threads_file_once(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    row = svc._question_row(a["id"])
    barrier = threading.Barrier(2)
    out, errs = [], []

    def go():
        try:
            barrier.wait()
            out.append(text_of(svc._confirm_and_file(row, cid)))
        except Exception as e:                                           # noqa: BLE001
            errs.append(repr(e))
    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs, errs
    assert len(posts(s)) == 1
    assert sum("already confirmed or cancelled" in t for t in out) == 1
    assert len(requests_rows(db)) == 1


def test_concurrent_confirm_and_cancel_one_wins(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    row = svc._question_row(a["id"])
    barrier = threading.Barrier(2)

    def cancel():
        barrier.wait()
        svc.store.write_now(lambda c: __import__("recommender.ask.store", fromlist=["x"]).cancel_confirm(c, cid, a["id"]))
    t = threading.Thread(target=cancel)
    t.start()
    barrier.wait()
    svc._confirm_and_file(row, cid)
    t.join()
    state = db.conn.execute("SELECT state FROM ask_confirm WHERE id = ?", (cid,)).fetchone()[0]
    assert (state == "confirmed" and len(posts(s)) == 1) or (state == "cancelled" and posts(s) == [])


def test_mixed_movie_and_show_one_confirm_files_both_with_seasons(tmp_path):
    svc, db, s, a = _mixed(tmp_path)
    it = select(svc, a["id"], ["m9001", "t8002"])
    cid = confirm_id_of(it)
    t = text_of(it_view(it))
    assert cid and "3 seasons" in t and "Paper Lanterns" in t
    confirm(svc, a["id"], cid)
    p = {x["json"]["mediaType"]: x["json"] for x in posts(s)}
    assert p["movie"]["mediaId"] == 9001 and "seasons" not in p["movie"]
    assert p["tv"]["mediaId"] == 8002 and p["tv"]["seasons"] == [1, 2, 3] and p["tv"]["is4k"] is False


def test_season_count_changes_between_select_and_confirm(tmp_path):
    """Never more seasons than confirmed: a season that aired after the confirm step showed its count isn't added
    (T11 review); `ask_request.seasons` is exactly what was sent."""
    svc, db, s, a = _mixed(tmp_path)
    s.quota_body = {"movie": {"limit": 7, "remaining": 5}, "tv": {"limit": 7, "remaining": 7}}
    cid = confirm_id_of(select(svc, a["id"], ["t8002"]))
    page = tv_page()
    page["seasons"].append({"seasonNumber": 7, "episodeCount": 8, "airDate": "2024-01-01"})   # aired meanwhile
    s.pages[("tv", 8002)] = page
    confirm(svc, a["id"], cid)
    assert [x["json"]["seasons"] for x in posts(s)] == [[1, 2, 3]]
    assert json.loads(requests_rows(db)[0]["seasons"]) == [1, 2, 3]
    # fewer seasons left to request at Confirm (one arrived on Plex meanwhile): only those are sent
    svc2, db2, s2, a2 = _mixed(tmp_path / "b")
    cid2 = confirm_id_of(select(svc2, a2["id"], ["t8002"]))
    p2 = tv_page()
    p2["mediaInfo"] = {"status": 4, "requests": [], "seasons": [{"seasonNumber": 1, "status": 5}]}
    s2.pages[("tv", 8002)] = p2
    confirm(svc2, a2["id"], cid2)
    assert [x["json"]["seasons"] for x in posts(s2)] == [[2, 3]]


def test_partly_available_show_at_confirm_sends_only_missing_seasons(tmp_path):
    svc, db, s, a = _mixed(tmp_path)
    cid = confirm_id_of(select(svc, a["id"], ["t8002"]))
    page = tv_page()
    page["mediaInfo"] = {"status": 4, "requests": [], "seasons": [{"seasonNumber": 1, "status": 5},
                                                                  {"seasonNumber": 2, "status": 1},
                                                                  {"seasonNumber": 3, "status": 1}]}
    s.pages[("tv", 8002)] = page
    confirm(svc, a["id"], cid)
    assert [x["json"]["seasons"] for x in posts(s)] == [[2, 3]]


def test_select_empty_list_opens_nothing(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    it = select(svc, a["id"], [])
    assert confirm_id_of(it) is None and "can't be requested" in text_of(it_view(it))
    assert db.conn.execute("SELECT COUNT(*) FROM ask_confirm").fetchone()[0] == 0 and posts(s) == []


def test_select_26_values_refused_or_bounded(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    vals = ["m9001"] + [f"m{100000 + i}" for i in range(25)]
    it = select(svc, a["id"], vals)
    assert confirm_id_of(it) is None and db.conn.execute("SELECT COUNT(*) FROM ask_confirm").fetchone()[0] == 0


def test_select_26_copies_of_one_value_listed_once(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    it = select(svc, a["id"], ["m9001"] * 26)
    t = text_of(it_view(it))
    assert t.count("Paper Lanterns") <= 1, "duplicate select values must not list or cost a title more than once"


def test_select_duplicate_values_cost_once_and_file_once(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    it = select(svc, a["id"], ["m9001", "m9001"])
    cid = confirm_id_of(it)
    assert cid
    confirm(svc, a["id"], cid)
    assert len(posts(s)) == 1 and len(requests_rows(db)) == 1


def test_select_non_string_and_oversized_values_dropped(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    it = select(svc, a["id"], [None, 9001, "m" + "9" * 30, "", "m", "m-1", "m 9001", "m9001\n"])
    assert confirm_id_of(it) is None and posts(s) == []


@pytest.mark.parametrize("bad", ["m\uff19\uff10\uff10\uff11", "m\u00b2", "m9\u00b2"])
def test_select_unicode_digits_are_not_a_valid_title_value(tmp_path, bad):
    """str.isdigit() accepts full-width digits (int() reads them as 9001) and superscripts (int() raises)."""
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    it = select(svc, a["id"], [bad])
    assert it.followed, f"no reply at all for {bad!r}"
    assert confirm_id_of(it) is None, f"{bad!r} was accepted as a title value"
    assert posts(s) == []


def test_select_with_no_data_attribute(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    it = Interaction()
    it.data = None
    run(svc.on_component(it, f"{a['id']}:sel"))
    assert confirm_id_of(it) is None and posts(s) == []


def test_select_by_unlinked_asker_gets_link_hint_no_confirm(tmp_path):
    svc, db, s = setup(tmp_path, link=False)
    a, _ = answer(svc, db)
    it = select(svc, a["id"], ["m9001"])
    assert confirm_id_of(it) is None and db.conn.execute("SELECT COUNT(*) FROM ask_confirm").fetchone()[0] == 0


def test_select_by_flagged_asker_refused(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    db.conn.execute("UPDATE identity SET flagged = 'not_me' WHERE plex_user_id = 501")
    db.conn.commit()
    it = select(svc, a["id"], ["m9001"])
    assert confirm_id_of(it) is None and db.conn.execute("SELECT COUNT(*) FROM ask_confirm").fetchone()[0] == 0
    assert posts(s) == []


def test_select_by_not_me_optout_asker_refused(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    db.conn.execute("INSERT INTO discord_optout (discord_user_id, reason, at) VALUES (?, 'not_me', 1)", (ASKER,))
    db.conn.commit()
    it = select(svc, a["id"], ["m9001"])
    assert confirm_id_of(it) is None and posts(s) == []


def test_requests_off_between_select_and_confirm_leaves_confirm_open(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    svc.cfg.ask.requests_enabled = False
    confirm(svc, a["id"], cid)
    svc.cfg.ask.requests_enabled = True
    it = confirm(svc, a["id"], cid)                                      # switched back on: still works, once
    assert len(posts(s)) == 1 and "Requested" in text_of(it_view(it))


def test_requests_off_blocks_select_and_cancel_too(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    svc.cfg.ask.requests_enabled = False
    it = select(svc, a["id"], ["m9001"])
    assert it.response.sent[0][0] == texts.REQUESTS_OFF
    assert db.conn.execute("SELECT COUNT(*) FROM ask_confirm").fetchone()[0] == 0


def test_whole_bot_off_between_select_and_confirm(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    svc.cfg.ask.enabled = False
    it = confirm(svc, a["id"], cid)
    assert it.response.sent[0][0] == texts.OFF and posts(s) == []


def test_relinked_asker_at_confirm_refused(tmp_path):
    """The identity row now points to another Plex user (also a Seerr user): the answer's link no longer holds."""
    svc, db, s = setup(tmp_path)
    svc.people.users = None
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    db.conn.execute("UPDATE identity SET plex_user_id = 502 WHERE discord_user_id = ?", (ASKER,))
    db.conn.commit()
    svc.people._seerr_users = lambda fresh=False: [SEERR_USER, {"id": 13, "plexId": 502, "displayName": "Other"}]
    it = confirm(svc, a["id"], cid)
    assert posts(s) == [] and "link changed" in text_of(it_view(it))


def test_seerr_user_removed_at_confirm_nothing_filed(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    svc.people._seerr_users = lambda fresh=False: []
    it = confirm(svc, a["id"], cid)
    assert posts(s) == [] and "Requested" not in text_of(it_view(it))


def test_201_with_wrong_requester_reported_not_as_requested(tmp_path):
    told = []
    s = Seerr(post=lambda req, body: httpx.Response(201, json={"id": 5, "status": 2, "requestedBy": {"id": 99}}))
    svc, db, _ = setup(tmp_path, seerr=s)
    svc.seerr_problem = lambda reason, uid: told.append(reason)
    a, _ = answer(svc, db)
    it = confirm(svc, a["id"], confirm_id_of(select(svc, a["id"], ["m9001"])))
    t = text_of(it_view(it))
    assert "owner has been told" in t and "on its way" not in t and "try again" not in t.lower()
    r = requests_rows(db)[0]
    assert (r["outcome"], r["reason"]) == ("failed", "wrong_user") and told == ["wrong_user"]


def test_201_without_requester_is_wrong_user(tmp_path):
    s = Seerr(post=lambda req, body: httpx.Response(201, json={"id": 5, "status": 2}))
    svc, db, _ = setup(tmp_path, seerr=s)
    a, _ = answer(svc, db)
    it = confirm(svc, a["id"], confirm_id_of(select(svc, a["id"], ["m9001"])))
    assert "on its way" not in text_of(it_view(it)) and requests_rows(db)[0]["reason"] == "wrong_user"


@pytest.mark.parametrize("code,expected,outcome,reason", [
    (409, "Skipped: already requested", "skipped", "already_requested"),
    (202, "Skipped: nothing left to request", "skipped", "nothing_left"),
])
def test_409_and_202_reported_as_skipped(tmp_path, code, expected, outcome, reason):
    s = Seerr(post=lambda req, body: httpx.Response(code, json={"message": "x@example.test"}))
    svc, db, _ = setup(tmp_path, seerr=s)
    a, _ = answer(svc, db)
    it = confirm(svc, a["id"], confirm_id_of(select(svc, a["id"], ["m9001"])))
    t = text_of(it_view(it))
    assert expected in t and "example.test" not in t and len(posts(s)) == 1
    r = requests_rows(db)[0]
    assert (r["outcome"], r["reason"]) == (outcome, reason)


@pytest.mark.parametrize("msg,expected", [
    ("Series Quota exceeded.", "quota reached"),
    ("You do not have permission to make this request", "can't request this"),
    ("something else entirely", "refused by Seerr"),
])
def test_403_reasons(tmp_path, msg, expected):
    s = Seerr(post=lambda req, body: httpx.Response(403, json={"message": msg}))
    svc, db, _ = setup(tmp_path, seerr=s)
    a, _ = answer(svc, db)
    t = text_of(it_view(confirm(svc, a["id"], confirm_id_of(select(svc, a["id"], ["m9001"])))))
    assert expected in t and len(posts(s)) == 1 and requests_rows(db)[0]["outcome"] == "refused"


def test_one_failure_does_not_stop_the_rest(tmp_path):
    def post(req, body):
        if body["mediaId"] == 9001:
            raise httpx.ReadTimeout("slow", request=req)
        return httpx.Response(201, json={"id": 1, "status": 2, "requestedBy": {"id": 12}})
    s = Seerr({("tv", 8002): tv_page()}, post=post)
    svc, db, s, a = _mixed(tmp_path, seerr=s)
    t = text_of(it_view(confirm(svc, a["id"], confirm_id_of(select(svc, a["id"], ["m9001", "t8002"])))))
    assert len(posts(s)) == 2 and "check Seerr before trying again" in t and "on its way" in t
    assert {r["outcome"] for r in requests_rows(db)} == {"unknown", "filed_approved"}


def test_db_busy_after_post_still_reports_and_queues_outcome(tmp_path):
    """The POST went out; the outcome write finds the DB busy: the asker still hears what happened, and the row
    is finished once the queue flushes (never left 'filing' for good, never a second POST)."""
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    path = db.conn.execute("PRAGMA database_list").fetchone()[2]
    blocker = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    orig_post = s.post

    def post_then_lock(req, body):
        blocker.execute("BEGIN IMMEDIATE")                               # the DB is busy from now on
        return orig_post(req, body)
    s.post = post_then_lock
    real = svc.store.save_or_queue

    def quick(label, fn):                                                # don't wait the full busy timeout
        db.conn.execute("PRAGMA busy_timeout = 50")
        return real(label, fn)
    svc.store.save_or_queue = quick
    it = confirm(svc, a["id"], cid)
    t = text_of(it_view(it))
    assert len(posts(s)) == 1 and "Requested" in t
    blocker.execute("ROLLBACK")
    blocker.close()
    db.conn.execute("PRAGMA busy_timeout = 30000")
    svc.store.flush()
    assert requests_rows(db)[0]["outcome"] == "filed_approved" and len(posts(s)) == 1


def test_late_replayed_finish_cannot_overwrite_reconciled_outcome(tmp_path):
    from recommender.ask import store as st
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    confirm(svc, a["id"], confirm_id_of(select(svc, a["id"], ["m9001"])))
    rid = requests_rows(db)[0]["id"]
    db.conn.execute("UPDATE ask_request SET outcome = 'refused', reason = 'x' WHERE id = ?", (rid,))
    st.finish_request(db.conn, rid, "filed_approved", None, 1)
    assert requests_rows(db)[0]["outcome"] == "refused"
    db.conn.execute("UPDATE ask_request SET outcome = 'unknown' WHERE id = ?", (rid,))
    st.finish_request(db.conn, rid, "filed_approved", None, 1)
    assert requests_rows(db)[0]["outcome"] == "filed_approved"


def test_status_unreadable_at_confirm_files_nothing(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    real = s.route

    def route(req):
        if req.method == "GET" and req.url.path == "/api/v1/movie/9001":
            return httpx.Response(500)
        return real(req)
    s.fake.route = route
    it = confirm(svc, a["id"], cid)
    assert posts(s) == [] and texts.SEERR_DOWN in text_of(it_view(it))


def test_no_secret_or_ids_in_logs(tmp_path, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    s = Seerr(post=lambda req, body: httpx.Response(403, json={"message": "viewer@example.test"}))
    svc, db, _ = setup(tmp_path, seerr=s)
    a, _ = answer(svc, db)
    confirm(svc, a["id"], confirm_id_of(select(svc, a["id"], ["m9001"])))
    blob = "\n".join(r.getMessage() for r in caplog.records)
    assert "example.test" not in blob and "seerr-admin-key-test" not in blob and ASKER not in blob


def test_preselect_for_slash_question_confirm_is_private(tmp_path):
    svc, db, s = setup(tmp_path)
    it = Interaction()
    run(svc.on_slash(it, "request Quiet Orbit"))
    assert posts(s) == []
    seen = it.edits + [v for v in it.followed if not isinstance(v, str)]
    texts_ = [text_of(v) for v in seen]
    assert any("Request as **Viewer One**" in t for t in texts_), texts_
    assert all(e is True for k, e in (x for x in it.log if x[0] in ("followup", "send")))


def test_preselect_never_files_without_confirm_click(tmp_path):
    svc, db, s = setup(tmp_path)
    msg = message("request Quiet Orbit")
    run(svc.on_dm(msg))
    assert posts(s) == [] and db.conn.execute("SELECT COUNT(*) FROM ask_request").fetchone()[0] == 0
    assert db.conn.execute("SELECT state FROM ask_confirm").fetchone()[0] == "open"


def test_preselect_by_flagged_asker_has_no_confirm(tmp_path):
    svc, db, s = setup(tmp_path, flagged="not_me")
    msg = message("request Quiet Orbit")
    run(svc.on_dm(msg))
    assert db.conn.execute("SELECT COUNT(*) FROM ask_confirm").fetchone()[0] == 0 and posts(s) == []



# --- T11 review fixes ---------------------------------------------------------------------------------------


def test_blocked_at_confirm_says_blocked(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    s.pages[("movie", 9001)] = {"mediaInfo": {"status": 6, "requests": []}}
    t = text_of(it_view(confirm(svc, a["id"], cid)))
    assert "blocked in Seerr" in t and "already on Plex" not in t
    assert (requests_rows(db)[0]["outcome"], requests_rows(db)[0]["reason"]) == ("refused", "blocked")


def test_unrequestable_stored_title_refused_through_the_select(tmp_path):
    s = Seerr({("movie", 9001): {"mediaInfo": {"status": 5, "ratingKey": "1", "requests": []}}})
    svc, db, _ = setup(tmp_path, seerr=s)
    a, _ = answer(svc, db)                                              # on Plex: stored with requestable = 0
    it = select(svc, a["id"], ["m9001"])
    assert confirm_id_of(it) is None and "can't be requested" in text_of(it_view(it))


def test_preselect_failure_keeps_the_answer(tmp_path):
    svc, db, s = setup(tmp_path)

    def boom(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    svc._confirm_view = boom
    msg = message("request Quiet Orbit")
    run(svc.on_dm(msg))
    assert "Quiet Orbit" in text_of(msg.channel.sent[0].views[-1]) and texts.FAILED not in text_of(msg.channel.sent[0].views[-1])


def test_cancel_with_db_busy_answers_first(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    real = svc.store.write_now

    def busy(fn, busy_ms=None):
        raise sqlite3.OperationalError("database is locked")
    svc.store.write_now = busy
    it = Interaction()
    run(svc.on_component(it, f"{a['id']}:no:{cid}"))
    svc.store.write_now = real
    assert it.log[0] == ("defer", False) and "Nothing was requested" in text_of(it.followed[-1])


def test_link_changed_at_confirm_makes_no_seerr_reads(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    db.conn.execute("UPDATE identity SET plex_user_id = 777 WHERE plex_user_id = 501")
    db.conn.commit()
    n = len(s.fake.seen)
    confirm(svc, a["id"], cid)
    assert [x for x in s.fake.seen[n:] if "/quota" in x["path"] or "/movie/" in x["path"] or x["method"] == "POST"] == []


def test_relinked_asker_select_names_no_account(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    db.conn.execute("UPDATE identity SET plex_user_id = 777 WHERE plex_user_id = 501")
    db.conn.commit()
    svc.people._fetch = lambda: [{"id": 13, "plexId": 777, "displayName": "Someone Else"}]
    it = select(svc, a["id"], ["m9001"])
    t = text_of(it_view(it))
    assert "link changed" in t and "Someone Else" not in t


def test_seerr_down_at_confirm_says_select_again(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    s.quota_body = "down"
    assert "select the titles again" in text_of(it_view(confirm(svc, a["id"], cid)))



def test_retried_dm_request_confirm_is_not_private(tmp_path):
    svc, db, s = setup(tmp_path)
    db.conn.execute("INSERT INTO ask (at, discord_user_id, via, question, outcome, expires_at) VALUES (?, ?, 'dm', ?,"
                    " 'no_answer', ?)", (svc.clock(), ASKER, "request Quiet Orbit", svc.clock() + 600))
    db.conn.commit()
    aid = asks(db)[-1]["id"]
    it = Interaction()
    run(svc.on_component(it, f"{aid}:retry"))
    assert ("followup", False) in it.log and posts(s) == []
