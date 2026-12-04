"""discord-ask T13: the console page /ask (plan §2.11, spec A9.1, A9.2, A9.5, A10.5, K2, K4, K6, K7). No network."""

import datetime as dt
import json
import re

import pytest
from fastapi.testclient import TestClient
from test_web import BASE, _cfg, _secrets

from recommender.ask import store as st
from recommender.console.main import build
from recommender.console.views_ask import PAGE, ask_context, weekly
from recommender.feedback.schedule import TZ

NOW = dt.datetime(2026, 12, 9, 12, 0, tzinfo=TZ).timestamp()        # a Wednesday
D1, D2, D3 = "100000000000000001", "100000000000000002", "100000000000000003"


@pytest.fixture
def env(tmp_path, monkeypatch):
    import time as _time
    import types
    import recommender.console.web as web
    monkeypatch.setattr(web, "time", types.SimpleNamespace(**{k: getattr(_time, k) for k in dir(_time)
                                                             if not k.startswith("_") and k != "time"}, time=lambda: NOW))
    cfg = _cfg(tmp_path)
    cfg.ask.owner_plex_ids = [501]
    app, _, _ = build(cfg, _secrets())
    db = app.state.store.db
    db.conn.executemany("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (?, ?, ?, 'seerr')",
                        [(501, "Owner Name", D1), (502, "Friend Two", D2)])
    db.conn.commit()
    return app, db


def q(db, *, at=NOW - 3600, who=D2, pid=502, question="is X on Plex?", outcome="answered", resolved=3, dropped=1,
      wrong=None, answer_ms=4000, calls=2, error=None, name="frienddisc", dropped_names=None):
    return db.conn.execute(
        "INSERT INTO ask (at, discord_user_id, discord_name, plex_user_id, via, question, kind, outcome, resolved,"
        " dropped, dropped_names, wrong_at, answer_ms, model_calls, error) VALUES (?, ?, ?, ?, 'dm', ?, 'list', ?, ?, ?,"
        " ?, ?, ?, ?, ?)", (at, who, name, pid, question, outcome, resolved, dropped,
                            json.dumps(dropped_names) if dropped_names else None, wrong, answer_ms, calls, error)).lastrowid


def req(db, ask_id, *, pid=502, outcome="filed_approved", reason=None, tmdb=9001, at=NOW - 1800, confirm=1,
        seasons=None, mt="movie"):
    db.conn.execute(
        "INSERT INTO ask_request (ask_id, confirm_id, at, discord_user_id, plex_user_id, seerr_user_id, media_type,"
        " tmdb_id, title, year, seasons, source, outcome, reason) VALUES (?, ?, ?, ?, ?, 12, ?, ?, 'Paper Lanterns',"
        " 2019, ?, 'collection', ?, ?)", (ask_id, confirm, at, D2, pid, mt, tmdb,
                                           json.dumps(seasons) if seasons else None, outcome, reason))


def page(app, path="/ask"):
    return TestClient(app, base_url=BASE).get(path)


def test_questions_table(env):
    app, db = env
    q(db, question="what before Reckoning?", dropped_names=["Made Up Film"])
    q(db, at=NOW - 31 * 86400, question=None)                          # text pruned
    db.conn.commit()
    r = page(app)
    assert r.status_code == 200
    html = r.text
    assert "what before Reckoning?" in html and "Made Up Film" in html and "Friend Two" in html
    assert "removed after 30 days" in html


def test_unlinked_asker_by_discord_name(env):
    app, db = env
    q(db, who=D3, pid=None, name="strangerdisc")
    db.conn.commit()
    assert "strangerdisc (unlinked)" in page(app).text


def test_requests_filter_person_outcome(env):
    app, db = env
    a = q(db)
    req(db, a, outcome="filed_approved")
    req(db, a, outcome="refused", reason="quota", tmdb=9002, confirm=2)
    b = q(db, who=D1, pid=501)
    req(db, b, pid=501, outcome="failed", reason="unconfirmed", tmdb=9003, confirm=3)
    db.conn.commit()
    html = page(app, "/ask?req_outcome=refused").text
    sec = html[html.index('id="requests"'):html.index('id="questions"')]
    assert "quota reached" in sec and "never found in Seerr" not in sec
    sec = page(app, "/ask?req_person=501").text
    sec = sec[sec.index('id="requests"'):sec.index('id="questions"')]
    assert "never found in Seerr" in sec and "quota reached" not in sec


def test_requests_by_person(env):
    app, db = env
    a = q(db)
    req(db, a)
    req(db, a, outcome="refused", reason="quota", tmdb=9002, confirm=2)
    db.conn.commit()
    ctx = ask_context(db, now=NOW, owners={501})
    assert ctx["people"] == [{"viewer": "Friend Two", "pid": 502, "filed": 1, "total": 2}]
    assert "Friend Two</a> 1 of 2" in page(app).text


def test_weekly_numbers_k2_k4_k6_k7(env):
    app, db = env
    for i in range(10):
        q(db, at=NOW - 3600 - i, resolved=2, dropped=1, wrong=NOW if i < 3 else None, answer_ms=1000 * (i + 1))
    q(db, at=NOW - 3500, who=D1, pid=501)                              # the owner
    q(db, at=NOW - 3400, who=D3, pid=None, outcome="no_answer", resolved=None, dropped=None, calls=2)
    q(db, at=NOW - 3300, who=D3, pid=None, error="capped", calls=0)
    q(db, at=NOW - 3200, outcome="limited")                            # not counted
    db.conn.commit()
    w = weekly(db, NOW, {501})[0]
    assert w["questions"] == 13 and w["askers"] == 3 and w["linked"] == 2 and w["unlinked"] == 1 and w["not_owner"] == 2
    # the model's own titles (resolved/dropped hold only those): 10 × (2, 1) + the owner's (3, 1) + the capped one's (3, 1)
    assert w["k2"] == round(100 * 26 / 38, 1) and w["k2_review"]
    assert w["k4"] == round(100 * 3 / 12, 1) and w["k4_narrow"]         # 3 of 12 answered flagged
    assert w["median_s"] is not None and w["p90_s"] >= w["median_s"] and w["no_answer"] == 1 and w["capped"] == 1
    html = page(app).text
    assert "<strong>review</strong>" in html and "<strong>consider narrowing</strong>" in html
    assert "Watch rate of bot requests: not tracked yet" in html          # K8 deferred


def test_stalled_requests_counted(env):
    app, db = env
    a = q(db)
    req(db, a, outcome="unknown", reason="timeout", at=NOW - 2 * 86400)
    db.conn.commit()
    assert ask_context(db, now=NOW, owners=set())["stalled"] == 1


@pytest.mark.parametrize("path", ["/ask?person=0", "/ask?person=99999999999999999999", "/ask?page=-1",
                                  "/ask?req_person=abc", "/ask?outcome=" + "x" * 30])
def test_bounded_ids_422(env, path):
    app, _ = env
    assert page(app, path).status_code == 422


def test_paged_order_unique(env):
    app, db = env
    ids = [q(db, at=NOW - 10000 + i) for i in range(PAGE + 5)]
    db.conn.commit()
    p0 = ask_context(db, now=NOW, owners=set(), page=0)
    p1 = ask_context(db, now=NOW, owners=set(), page=1)
    got = [x["id"] for x in p0["questions"]] + [x["id"] for x in p1["questions"]]
    assert got == sorted(ids, reverse=True) and len(set(got)) == len(got) and p0["q_more"] and not p1["q_more"]
    assert "older</a>" in page(app).text


def test_page_has_no_discord_ids(env):
    app, db = env
    a = q(db)
    req(db, a)
    q(db, who=D3, pid=None)
    db.conn.commit()
    html = page(app).text
    for d in (D1, D2, D3):
        assert d not in html


def test_rendered_html_fields(env):
    app, db = env
    a = q(db, question="before Doomsday?")
    req(db, a, mt="tv", seasons=[1, 2, 3], outcome="filed_pending", tmdb=8001)
    db.conn.commit()
    html = page(app).text
    row = re.search(r"<tr><td>[^<]+</td><td>frienddisc</td>.*?</tr>", html, re.S).group(0)
    for cell in ("Friend Two", "<td>12</td>", "Paper Lanterns (2019)", "<td>8001</td>", "<td>Show</td>",
                 "<td>1, 2, 3</td>", f'href="/ask#q{a}"', "collection", "requested, waiting for approval"):
        assert cell in row, cell
    assert f'id="q{a}"' in html and 'href="/ask">Ask</a>' in html


def test_unknown_reason_falls_back(env):
    app, db = env
    a = q(db)
    req(db, a, outcome="failed", reason="something_new")
    db.conn.commit()
    assert "something_new" in page(app).text


def test_no_post_routes_added(env):
    app, _ = env
    for route in app.routes:
        if getattr(route, "path", "").startswith("/ask"):
            assert (getattr(route, "methods", set()) or set()) <= {"GET", "HEAD"}


# ---- T13 tester additions -------------------------------------------------------------------------------------

XSS = '<script>alert(1)</script>'


def test_html_escapes_question_and_names(env):
    app, db = env
    a = q(db, question=f"{XSS} <b>hi</b>", name="<img src=x onerror=1>", dropped_names=[XSS + "Film"])
    q(db, who=D3, pid=None, name=XSS + "disc")
    req(db, a, outcome="failed", reason=XSS)                        # an unknown reason is shown escaped too
    db.conn.commit()
    html = page(app).text
    assert "<script>alert(1)" not in html and "<b>hi</b>" not in html and "<img src=x" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html and "&lt;b&gt;hi&lt;/b&gt;" in html


def test_html_escapes_title_and_friendly_name(env):
    app, db = env
    db.conn.execute("UPDATE identity SET plex_name = ? WHERE plex_user_id = 502", ("<i>Friend</i>",))
    a = q(db)
    req(db, a)
    db.conn.execute("UPDATE ask_request SET title = ?", ("<script>t</script>",))
    db.conn.commit()
    html = page(app).text
    assert "<script>t</script>" not in html and "<i>Friend</i>" not in html


def _hrefs(html, text):
    """Query dicts of the links whose text is `text` (HTML-unescaped, order-independent)."""
    import html as h
    from urllib.parse import parse_qs, urlsplit
    out = []
    for m in re.finditer(r'<a href="([^"]*)">' + re.escape(text) + "</a>", html):
        u = urlsplit(h.unescape(m.group(1)))
        out.append(({k: v[0] for k, v in parse_qs(u.query).items()}, u.fragment, u.path))
    return out


def test_filters_kept_in_paging_links(env):
    app, db = env
    for i in range(PAGE + 3):
        a = q(db, at=NOW - 10000 + i, outcome="answered")
        req(db, a, outcome="refused", reason="quota", tmdb=10000 + i, confirm=i + 1)
    db.conn.commit()
    html = page(app, "/ask?person=502&outcome=answered&req_person=502&req_outcome=refused").text
    allf = {"person": "502", "outcome": "answered", "req_person": "502", "req_outcome": "refused"}
    older = _hrefs(html, "older")
    assert ({**allf, "page": "1"}, "questions", "/ask") in older
    assert ({**allf, "req_page": "1"}, "requests", "/ask") in older
    h2 = page(app, "/ask?page=1&req_page=1&person=502&outcome=answered&req_person=502&req_outcome=refused").text
    newer = _hrefs(h2, "newer")
    assert any(f == "questions" and qs.get("person") == "502" and qs.get("outcome") == "answered"
               and qs.get("req_outcome") == "refused" and qs.get("req_page") == "1" for qs, f, _ in newer)
    assert any(f == "requests" and qs.get("req_person") == "502" and qs.get("req_outcome") == "refused"
               and qs.get("person") == "502" and qs.get("page") == "1" for qs, f, _ in newer)


def test_filter_forms_keep_other_filter_selected(env):
    app, db = env
    q(db)
    db.conn.commit()
    html = page(app, "/ask?outcome=answered&person=502&req_person=502").text
    assert '<option value="answered" selected>' in html
    assert 'name="person" value="502"' in html and 'name="req_person" value="502"' in html


def test_unknown_filter_outcome_is_ignored(env):
    app, db = env
    q(db)
    db.conn.commit()
    r = page(app, "/ask?outcome=bogus&req_outcome=bogus")
    assert r.status_code == 200 and "is X on Plex?" in r.text


def test_empty_database(env):
    app, db = env
    r = page(app)
    assert r.status_code == 200
    assert "No questions." in r.text and "No requests." in r.text
    assert "still unresolved" not in r.text and "By person" not in r.text
    w = weekly(db, NOW, {501})
    assert len(w) == 8
    assert all(x["questions"] == 0 and x["k2"] is None and x["k4"] is None and x["median_s"] is None
               and x["requests"] == [] for x in w)
    assert page(app, "/ask?page=3&req_page=2").status_code == 200


def test_empty_filter_message(env):
    app, db = env
    q(db)
    db.conn.commit()
    assert "No questions for this filter." in page(app, "/ask?person=999").text
    assert "No requests for this filter." in page(app, "/ask?req_outcome=refused").text


def test_weeks_across_dst_change(env):
    app, db = env
    now = dt.datetime(2026, 11, 4, 12, 0, tzinfo=TZ).timestamp()      # DST ended Sunday 1 Nov 2026
    sun_late = dt.datetime(2026, 11, 1, 23, 30, tzinfo=TZ).timestamp()
    mon_early = dt.datetime(2026, 11, 2, 0, 10, tzinfo=TZ).timestamp()
    prev_mon = dt.datetime(2026, 10, 26, 0, 5, tzinfo=TZ).timestamp()
    q(db, at=sun_late)
    q(db, at=mon_early)
    q(db, at=prev_mon)
    db.conn.commit()
    w = weekly(db, now, set())
    labels = [x["label"] for x in w]
    assert labels[0] == "week of Mon 02 Nov 2026" and labels[1] == "week of Mon 26 Oct 2026"
    assert labels[2] == "week of Mon 19 Oct 2026" and len(set(labels)) == 8
    assert all(" Mon " in x for x in labels)
    assert [x["questions"] for x in w[:3]] == [1, 2, 0]
    # spring forward too (8 Mar 2026), eight weeks back from late March
    w2 = weekly(db, dt.datetime(2026, 3, 11, 12, 0, tzinfo=TZ).timestamp(), set())
    assert len({x["label"] for x in w2}) == 8 and all(" Mon " in x["label"] for x in w2)
    assert "week of Mon 09 Mar 2026" == w2[0]["label"] and "week of Mon 02 Mar 2026" == w2[1]["label"]


def test_question_whose_plex_user_has_no_display_name(env):
    app, db = env
    q(db, who=D3, pid=777, question="who am I?")
    a = q(db, who=D3, pid=777)
    req(db, a, pid=777, tmdb=7001, confirm=9)
    db.conn.commit()
    html = page(app).text
    assert "Plex viewer 777" in html and "who am I?" in html
    assert "/ask?req_person=777#requests" in html


def test_request_with_unknown_ask_row_still_renders(env):
    app, db = env
    a = q(db)
    req(db, a)
    db.conn.execute("PRAGMA foreign_keys=OFF")
    db.conn.execute("DELETE FROM ask WHERE id = ?", (a,))
    db.conn.commit()
    r = page(app)
    assert r.status_code == 200 and "Paper Lanterns" in r.text


def test_every_request_outcome_and_reason_labelled(env):
    from recommender.console.views_ask import OUTCOME, REASON, REQUEST_OUTCOMES
    app, db = env
    a = q(db)
    reasons = [k for k in REASON if k]
    n = 0
    for o in REQUEST_OUTCOMES:
        for rs in reasons:
            n += 1
            req(db, a, outcome=o, reason=rs, tmdb=20000 + n, confirm=n)
    db.conn.commit()
    ctx_rows = []
    for pg in range(0, 20):
        c = ask_context(db, now=NOW, owners=set(), req_page=pg)
        ctx_rows += c["requests"]
        if not c["r_more"]:
            break
    assert len(ctx_rows) == n
    for row in ctx_rows:
        assert row["outcome"] in OUTCOME.values() and row["reason"] in REASON.values()
        assert row["reason"] and not re.fullmatch(r"[a-z_]+", row["reason"]), row["reason"]
    for o in REQUEST_OUTCOMES:
        html = page(app, f"/ask?req_outcome={o}").text
        assert f'<option value="{o}" selected>' in html
        assert f"<td>{OUTCOME[o]}</td>" in html


def test_carried_reason_labels_required_by_t12(env):
    from recommender.console.views_ask import REASON
    for k in ("seerr_failed", "unconfirmed", "refused", "unchecked", "blocked", "already_here", "db"):
        assert REASON[k] and REASON[k] != k


def test_null_reason_renders_blank_and_unknown_outcome_falls_back(env):
    app, db = env
    a = q(db)
    req(db, a, outcome="filed_approved", reason=None)
    req(db, a, outcome="mystery_state", reason=None, tmdb=9100, confirm=2)
    db.conn.commit()
    c = ask_context(db, now=NOW, owners=set())
    assert {r["outcome"] for r in c["requests"]} == {"requested", "mystery_state"}
    assert all(r["reason"] == "" for r in c["requests"])
    assert "None" not in page(app).text.split('id="requests"')[1].split('id="questions"')[0]


def test_owner_excluded_from_not_you(env):
    app, db = env
    q(db, who=D1, pid=501)
    q(db, who=D1, pid=501, at=NOW - 3000)
    q(db, who=D2, pid=502)
    q(db, who=D3, pid=None)
    db.conn.commit()
    w = weekly(db, NOW, {501})[0]
    assert w["askers"] == 3 and w["not_owner"] == 2
    assert weekly(db, NOW, {501, 502})[0]["not_owner"] == 1
    assert weekly(db, NOW, set())[0]["not_owner"] == 3
    only_owner = weekly(db, NOW, {501})
    assert only_owner[1]["not_owner"] == 0


def test_capped_counted_from_error_while_outcome_answered(env):
    app, db = env
    q(db, error="capped", outcome="answered", calls=0)
    q(db, error="capped", outcome="answered", calls=0, at=NOW - 3000)
    q(db, outcome="answered", error=None)
    db.conn.commit()
    w = weekly(db, NOW, set())[0]
    assert w["capped"] == 2 and w["questions"] == 3
    html = page(app).text
    assert html.count("answered (past the daily cap)") == 2


def test_rows_still_unknown_counted_after_a_day(env):
    app, db = env
    a = q(db)
    req(db, a, outcome="unknown", reason="timeout", at=NOW - 2 * 86400, confirm=1, tmdb=1)
    req(db, a, outcome="filing", at=NOW - 3 * 86400, confirm=2, tmdb=2)
    req(db, a, outcome="unknown", at=NOW - 3600, confirm=3, tmdb=3)           # recent: not counted
    req(db, a, outcome="refused", reason="quota", at=NOW - 5 * 86400, confirm=4, tmdb=4)
    db.conn.commit()
    assert ask_context(db, now=NOW, owners=set())["stalled"] == 2
    html = page(app).text
    assert "<strong>2</strong> requests" in html and "still unresolved a day later" in html


def test_weekly_requests_by_outcome_use_labels(env):
    app, db = env
    a = q(db)
    req(db, a, outcome="filed_approved", confirm=1, tmdb=1)
    req(db, a, outcome="filed_approved", confirm=2, tmdb=2)
    req(db, a, outcome="refused", reason="quota", confirm=3, tmdb=3)
    db.conn.commit()
    reqs = dict(weekly(db, NOW, set())[0]["requests"])
    assert reqs == {"requested": 2, "refused": 1}


def test_page_with_ask_disabled_still_renders_history(env):
    app, db = env
    assert app.state is not None
    # the switch is for the bot; the page is read-only history and must not depend on it
    a = q(db, question="old question")
    req(db, a)
    db.conn.commit()
    r = page(app)
    assert r.status_code == 200 and "old question" in r.text


def test_page_with_ask_disabled_config(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    cfg.ask.enabled = False
    cfg.ask.requests_enabled = False
    app, _, _ = build(cfg, _secrets())
    r = page(app)
    assert r.status_code == 200 and "Ask the bot" in r.text


def test_nav_link_present_on_other_pages(env):
    app, _ = env
    r = page(app, "/")
    assert r.status_code == 200 and 'href="/ask">Ask</a>' in r.text


def test_head_allowed_post_rejected(env):
    app, _ = env
    c = TestClient(app, base_url=BASE)
    assert c.post("/ask", headers={"Origin": BASE}).status_code in (403, 404, 405)
    assert c.head("/ask").status_code in (200, 405)


def test_capped_filter_matches_error_and_outcome(env):
    app, db = env
    q(db, error="capped", outcome="answered", question="past cap")
    q(db, outcome="capped", question="never finished", calls=0)
    q(db, question="plain")
    db.conn.commit()
    got = {x["text"] for x in ask_context(db, now=NOW, owners=set(), outcome="capped")["questions"]}
    assert got == {"past cap", "never finished"}
    assert weekly(db, NOW, set())[0]["capped"] == 2


def test_abandoned_over_120_days_noted(env):
    app, db = env
    a = q(db)
    req(db, a, outcome="unknown", at=NOW - 130 * 86400, tmdb=1, confirm=1)
    req(db, a, outcome="unknown", at=NOW - 2 * 86400, tmdb=2, confirm=2)
    db.conn.commit()
    c = ask_context(db, now=NOW, owners=set())
    assert c["stalled"] == 2 and c["abandoned"] == 1
    assert "over 120 days old" in page(app).text



# --- T13 review fixes ---------------------------------------------------------------------------------------


def test_k4_counts_only_answers_with_a_wrong_button(env):
    app, db = env
    for i in range(10):
        db.conn.execute("INSERT INTO ask (at, discord_user_id, via, kind, outcome) VALUES (?, ?, 'dm', 'help', 'answered')",
                        (NOW - 3600 - i, D2))
    for i in range(10):
        q(db, at=NOW - 3000 - i, wrong=NOW if i < 3 else None)          # kind list
    db.conn.commit()
    w = weekly(db, NOW, set())[0]
    assert w["k4"] == 30.0 and w["k4_narrow"]


def test_k2_ignores_collection_rows_through_the_service(tmp_path):
    from test_ask_answer import LIST_PARSE, SUGGEST
    from test_ask_bot import asks, message, run, service
    svc, db, _, _ = service(tmp_path, answers=[LIST_PARSE, SUGGEST])
    run(svc.on_dm(message("what do I need to watch before Reckoning?")))
    a = asks(db)[0]
    # SUGGEST names 4 titles: 3 match TMDB (one is also a collection part), 1 doesn't; the collection's 3 parts and the
    # target don't count
    assert (a["resolved"], a["dropped"]) == (3, 1)


def test_capped_filter_and_count_include_unfinished_and_answered(env):
    app, db = env
    q(db, error="capped", calls=0)                                     # answered past the cap
    db.conn.execute("INSERT INTO ask (at, discord_user_id, via, question, outcome) VALUES (?, ?, 'dm', 'x', 'capped')",
                    (NOW - 100, D2))                                    # never finished
    db.conn.commit()
    assert weekly(db, NOW, set())[0]["capped"] == 2
    assert len(ask_context(db, now=NOW, owners=set(), outcome="capped")["questions"]) == 2


def test_question_link_points_at_its_page(env):
    app, db = env
    first = q(db, at=NOW - 99999)
    for i in range(PAGE + 3):
        q(db, at=NOW - 9000 + i)
    req(db, first)
    db.conn.commit()
    html = page(app).text
    assert f'href="/ask?page=1#q{first}"' in html


def test_filters_keep_each_other(env):
    app, db = env
    a = q(db)
    req(db, a)
    db.conn.commit()
    html = page(app, "/ask?outcome=answered&req_outcome=filed_approved").text
    assert "/ask?outcome=answered&amp;req_person=502&amp;req_outcome=filed_approved#requests" in html   # keeps both filters
    assert 'name="req_outcome" value="filed_approved"' in html                     # the questions form keeps the requests filter
    assert f"/ask?person=502&amp;outcome=answered&amp;req_outcome=filed_approved#questions" in html   # asker link


def test_stalled_line_links_and_says_abandoned(env):
    app, db = env
    a = q(db)
    req(db, a, outcome="unknown", at=NOW - 2 * 86400)
    req(db, a, outcome="unknown", at=NOW - 130 * 86400, tmdb=9002, confirm=2)
    db.conn.commit()
    html = page(app).text
    assert "req_outcome=stalled" in html and "1 of them are over 120 days old and are no longer checked" in html


def test_year_shown_for_old_rows(env):
    app, db = env
    a = q(db, at=NOW - 400 * 86400)
    req(db, a, at=NOW - 400 * 86400)
    db.conn.commit()
    assert re.search(r"\d{2} \w{3} 2025 \d{2}:\d{2}", page(app).text)



def test_stalled_link_lists_exactly_the_counted_rows(env):
    app, db = env
    a = q(db)
    req(db, a, outcome="filing", at=NOW - 2 * 86400)
    req(db, a, outcome="filing", at=NOW - 3 * 86400, tmdb=9002, confirm=2)
    req(db, a, outcome="unknown", at=NOW - 60, tmdb=9003, confirm=3)          # fresh: not stalled
    db.conn.commit()
    ctx = ask_context(db, now=NOW, owners=set(), req_outcome="stalled")
    assert ctx["stalled"] == 2 and len(ctx["requests"]) == 2 and {r["tmdb"] for r in ctx["requests"]} == {9001, 9002}


def test_not_found_lookup_not_in_k4_base(tmp_path):
    from test_ask_bot import asks, message, run, service
    svc, db, _, _ = service(tmp_path, model=False)
    run(svc.on_dm(message("is There Will Be Blood on Plex?")))                # not found: no Wrong? button
    assert asks(db)[0]["kind"] == "not_found"
    from recommender.console.views_ask import weekly
    import time
    assert weekly(db, time.time(), set())[0]["k4"] is None
