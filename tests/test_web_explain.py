"""pick-explainer T10: the why page's written explanation (htmx under the CSP). No network: a mock model."""

import json
import re
import resource
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from test_explain_service import Model, add_recs
from test_replay import recorded_run
from test_web import BASE, _cfg, _secrets

from recommender.console.main import build
from recommender.explainer.client import LiteLlm


def make_app(tmp_path, mode="good", kind="run", recs=True, **explain):
    d, run, live = recorded_run(tmp_path, kind=kind)
    if recs:
        add_recs(d, run, live)
    cfg = _cfg(tmp_path)
    cfg.explain.enabled = True
    cfg.urls.litellm = "http://litellm.test/v1"
    for k, v in explain.items():
        setattr(cfg.explain, k, v)
    app, _sup, _health = build(cfg, _secrets().model_copy(update={"litellm_api_key": "k"}), d)
    model = Model(mode)
    app.state.explainer.llm = LiteLlm("http://litellm.test/v1", "k", "home-ai", transport=httpx.MockTransport(model))
    return d, run, live, app, TestClient(app, base_url=BASE), model


def post(app, client, url):
    return client.post(url, headers={"Origin": BASE, "X-CSRF-Token": app.state.csrf.issue()})


def first_rec(d):
    return d.conn.execute("SELECT id, run_id, media_type, tmdb_id, title FROM recommendation ORDER BY id").fetchone()


def write_now(app, d):
    r = first_rec(d)
    app.state.explainer.request(r["run_id"], r["media_type"], r["tmdb_id"])
    app.state.explainer.work_pass()
    return r


def section(page):
    m = re.search(r'<section id="explanation".*?</section>', page, re.S)
    return m.group(0) if m else None


def test_why_page_complete_with_model_down(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, mode="down")
    r = first_rec(d)
    page = c.get(f"/picks/{r['id']}").text
    for part in ("From TMDB", "What viewers see", "Score", "Why it was picked"):
        assert part in page, part
    s = section(page)
    assert f'hx-post="/picks/{r["id"]}/explanation/write"' in s and 'hx-trigger="load"' in s
    assert model.requests == [] and app.state.explainer.job(r["run_id"], r["media_type"], r["tmdb_id"]) is None


def test_why_page_under_2s_with_explainer(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)

    def hang(request):
        time.sleep(30)
        raise AssertionError("never reached")
    app.state.explainer.llm = LiteLlm("http://litellm.test/v1", "k", "home-ai", transport=httpx.MockTransport(hang))
    r = first_rec(d)
    t = time.monotonic()
    assert c.get(f"/picks/{r['id']}").status_code == 200
    assert post(app, c, f"/picks/{r['id']}/explanation/write").status_code == 200   # queues; never calls the model
    assert time.monotonic() - t < 2


def test_stored_text_rendered_server_side(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    s = section(c.get(f"/picks/{r['id']}").text)
    opening = s.split(">", 1)[0]
    assert 'class="why"' in s and "hx-post" not in opening and "hx-get" not in opening   # first response, no polling
    assert "<em>" in s and "Rewrite" in s


def test_fragment_get_has_no_side_effects(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = first_rec(d)
    frag = c.get(f"/picks/{r['id']}/explanation")
    assert frag.status_code == 200 and 'hx-post="' in frag.text                 # it asks for a POST, never queues
    assert app.state.explainer.job(r["run_id"], r["media_type"], r["tmdb_id"]) is None
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_attempt").fetchone()[0] == 0
    write_now(app, d)
    assert d.conn.execute("SELECT first_shown_at FROM explanation").fetchone()[0] is None
    c.get(f"/picks/{r['id']}/explanation")
    assert d.conn.execute("SELECT first_shown_at FROM explanation").fetchone()[0] is not None   # the only write


def test_write_requires_csrf(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = first_rec(d)
    for action in ("write", "again", "rewrite"):
        assert c.post(f"/picks/{r['id']}/explanation/{action}", headers={"Origin": BASE}).status_code == 403
    assert app.state.explainer.job(r["run_id"], r["media_type"], r["tmdb_id"]) is None


def test_htmx_csp_safe(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = first_rec(d)
    resp = c.get(f"/picks/{r['id']}")
    page = resp.text
    assert all("src=" in tag for tag in re.findall(r"<script[^>]*>", page))      # no inline script
    assert "<style" not in page and " style=" not in page                        # no inline style
    assert '<script src="/static/vendor/htmx.min.js" defer></script>' in page
    meta = re.search(r'<meta name="htmx-config" content=\'([^\']*)\'>', page).group(1)
    assert '"includeIndicatorStyles":false' in meta and '"allowEval":false' in meta
    assert "default-src 'self'" in resp.headers["content-security-policy"]
    assert "unsafe-inline" not in resp.headers["content-security-policy"]


def test_writing_then_filled_via_poll(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = first_rec(d)
    frag = post(app, c, f"/picks/{r['id']}/explanation/write").text
    assert "Writing an explanation" in frag and f'hx-get="/picks/{r["id"]}/explanation?t=' in frag
    assert 'hx-trigger="load delay:3s"' in frag
    app.state.explainer.work_pass()
    t0 = re.search(r"explanation\?t=([0-9.]+)", frag).group(1)
    filled = c.get(f"/picks/{r['id']}/explanation?t={t0}").text
    assert 'class="why"' in filled and "hx-get" not in filled


def test_polling_stops_after_75s(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = first_rec(d)
    post(app, c, f"/picks/{r['id']}/explanation/write")
    frag = c.get(f"/picks/{r['id']}/explanation?t={time.time() - 80}").text
    assert "Still writing" in frag and "hx-get" not in frag and "60" not in frag   # no promise of 60 s


def test_unavailable_shows_facts_and_try_again(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, mode="down")
    r = first_rec(d)
    post(app, c, f"/picks/{r['id']}/explanation/write")
    app.state.explainer.work_pass()
    page = c.get(f"/picks/{r['id']}").text
    s = section(page)
    assert "Explanation unavailable: the model didn't answer. The facts below are the full record." in s
    assert "Try again" in s and "hx-post" in s and "Score" in page
    frag = post(app, c, f"/picks/{r['id']}/explanation/again").text
    assert "Writing an explanation" in frag
    assert app.state.explainer.job(r["run_id"], r["media_type"], r["tmdb_id"]).state == "queued"


def test_withheld_message(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, mode="bad")
    r = write_now(app, d)
    s = section(c.get(f"/picks/{r['id']}").text)
    assert "An explanation was written but withheld: it mentioned something not in the records." in s
    assert "Try again" in s and 'class="why"' not in s
    post(app, c, f"/picks/{r['id']}/explanation/again")                         # a withheld row: Try again = rewrite
    assert app.state.explainer.job(r["run_id"], r["media_type"], r["tmdb_id"]).origin == "rewrite"


def test_stale_label_and_requeue(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    d.conn.execute("UPDATE candidate SET rank = 77 WHERE run_id = ? AND tmdb_id = ? AND outcome = 'picked'",
                   (r["run_id"], r["tmdb_id"]))
    d.conn.commit()
    s = section(c.get(f"/picks/{r['id']}").text)
    assert "Written from an older version of the facts" in s and 'class="why"' in s   # never shown as current
    assert 'hx-post="/picks/' in s                                                   # its replacement is queued on load
    post(app, c, f"/picks/{r['id']}/explanation/write")
    assert app.state.explainer.job(r["run_id"], r["media_type"], r["tmdb_id"]).state == "queued"


def test_labels_model_date_basis(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    s = section(c.get(f"/picks/{r['id']}").text)
    import datetime as dt

    from recommender.feedback.schedule import TZ
    day = dt.datetime.now(TZ).strftime("%-d %b %Y")                   # the code's zone, not the host's
    assert f"Written by home-ai · the desktop model (Qwen 3.6) · {day} · from the recorded facts" in s
    assert f"Written by home-ai · the desktop model (Qwen 3.6) · {day} · from the model&#39;s general knowledge" in s


def test_about_label_text(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    s = section(c.get(f"/picks/{r['id']}").text)
    assert "About the film: the model's own description, not checked against the records" in s
    app.state.explainer.set_about(False)
    assert "About the film" not in section(c.get(f"/picks/{r['id']}").text)   # off: stored About parts hidden too


def test_based_on_list(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    s = section(c.get(f"/picks/{r['id']}").text)
    assert "<summary>Based on</summary>" in s and "<li>Slot: " in s


def test_viewer_sentences_are_a_separate_line(tmp_path):
    """Two or more viewer sentences, incl. "started or requested": a neutral heading, spaces kept (T10 review)."""
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    row = d.conn.execute("SELECT based_on FROM explanation").fetchone()[0]
    import json
    payload = json.loads(row)
    payload["seeds"] = [{"ref": "S1", "title": "Paper Lanterns", "year": 2019, "weight": 0.4,
                         "link": "recommended from it on TMDB", "finished_by": ["Marisol", "Teodor"],
                         "engaged_by": ["Linnea"], "overview": None, "genres": [], "shared_genres": []}]
    d.conn.execute("UPDATE explanation SET based_on = ?, why_text = NULL", (json.dumps(payload),))
    d.conn.commit()
    s = section(c.get(f"/picks/{r['id']}").text)
    line = re.search(r'<p class="viewers">(.*?)</p>', s, re.S).group(1)
    assert line == ('<span class="muted">From the viewing records:</span> Marisol and Teodor finished '
                    '<em>Paper Lanterns</em>. Linnea started or requested <em>Paper Lanterns</em>.')
    assert "Who finished" not in s
    why = re.search(r'<p class="why">(.*?)</p>', s, re.S).group(1)
    assert "Marisol" not in why and "finished" not in why

def test_template_reason_still_shown(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = first_rec(d)
    page = c.get(f"/picks/{r['id']}").text
    from recommender.explain import explain
    reason = explain(d, rec_id=r["id"])["reason"]
    assert "<h2>What viewers see</h2>" in page and 'class="reason"' in page
    assert reason.replace("'", "&#39;") in page
    assert page.index("Why it was picked") < page.index("What viewers see") < page.index("<h2>Score</h2>")


def test_dry_run_pick_on_demand(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, kind="dry-run", recs=False)
    p = live[0].picks[0].c
    base = f"/runs/{run}/why/{p.media_type}/{p.tmdb_id}"
    assert f'hx-post="{base}/explanation/write"' in c.get(base).text
    post(app, c, f"{base}/explanation/write")
    app.state.explainer.work_pass()
    assert 'class="why"' in section(c.get(base).text)


def test_page_renders_while_job_running(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = first_rec(d)
    app.state.explainer.request(r["run_id"], r["media_type"], r["tmdb_id"])
    app.state.explainer._next()                                     # the worker has claimed it
    page = c.get(f"/picks/{r['id']}")
    assert page.status_code == 200 and "Writing an explanation" in section(page.text)


def test_bounded_ids_422(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    for url in ("/picks/0/explanation", "/picks/99999999999999999999/explanation",
                f"/runs/{run}/why/movie/0/explanation"):
        assert c.get(url).status_code == 422, url
    assert post(app, c, "/picks/0/explanation/write").status_code == 422
    assert c.get("/picks/999999/explanation").status_code == 404
    assert c.get(f"/runs/{run}/why/book/1/explanation").status_code == 404


def test_runner_up_has_no_explanation_area(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    ps = {(p.c.media_type, p.c.tmdb_id) for lane in live for p in lane.picks}
    ru = next((r[0], r[1]) for r in d.conn.execute(
        "SELECT media_type, tmdb_id FROM candidate WHERE run_id = ? AND outcome = 'ranked'", (run,))
        if (r[0], r[1]) not in ps)
    base = f"/runs/{run}/why/{ru[0]}/{ru[1]}"
    assert section(c.get(base).text) is None
    assert c.get(f"{base}/explanation").status_code == 404 and post(app, c, f"{base}/explanation/write").status_code == 404


def test_explainer_off_page_as_before(tmp_path):
    d, run, live = recorded_run(tmp_path)
    add_recs(d, run, live)
    app, _s, _h = build(_cfg(tmp_path), _secrets(), d)
    c = TestClient(app, base_url=BASE)
    r = first_rec(d)
    page = c.get(f"/picks/{r['id']}").text
    assert section(page) is None and "htmx" not in page and "What viewers see" in page
    assert c.get(f"/picks/{r['id']}/explanation").status_code == 404


def test_titles_escaped_in_the_explanation(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = first_rec(d)
    d.conn.execute("UPDATE candidate SET title = 'A <b>Bold</b> & Co' WHERE run_id = ? AND tmdb_id = ?",
                   (r["run_id"], r["tmdb_id"]))
    d.conn.execute("UPDATE recommendation SET title = 'A <b>Bold</b> & Co' WHERE id = ?", (r["id"],))
    d.conn.commit()
    write_now(app, d)
    s = section(c.get(f"/picks/{r['id']}").text)
    assert "<b>Bold</b>" not in s and "&lt;b&gt;Bold&lt;/b&gt; &amp; Co" in s


# --- T10 tester additions: the fragment for each state, failing safe, escaping ---------------------------------

def other_rec(d, n=1):
    return d.conn.execute("SELECT id, run_id, media_type, tmdb_id FROM recommendation ORDER BY id").fetchall()[n]


def key(r):
    return (r["run_id"], r["media_type"], r["tmdb_id"])


def test_fragment_writing_with_n_ahead(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    a, b = other_rec(d, 0), other_rec(d, 1)
    svc = app.state.explainer
    svc.request(*key(a))
    svc.request(*key(b))
    frag = c.get(f"/picks/{b['id']}/explanation").text
    assert "Writing an explanation" in frag and "(1 ahead)" in frag and "hx-get" in frag
    assert "(0 ahead)" not in c.get(f"/picks/{a['id']}/explanation").text


def test_fragment_slow_after_75s_keeps_no_poll(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = first_rec(d)
    app.state.explainer.request(*key(r))
    ok = c.get(f"/picks/{r['id']}/explanation?t={time.time() - 70}").text
    slow = c.get(f"/picks/{r['id']}/explanation?t={time.time() - 76}").text
    assert "Writing an explanation" in ok and "hx-get" in ok
    assert "Still writing" in slow and "hx-get" not in slow and "hx-post" not in slow


def test_fragment_limit_state(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, daily_limit=1)
    a, b = other_rec(d, 0), other_rec(d, 1)
    svc = app.state.explainer
    svc.request(*key(a))
    svc.work_pass()
    svc.request(*key(b))
    svc.work_pass()
    assert svc.job(*key(b)).state == "limit"
    frag = c.get(f"/picks/{b['id']}/explanation").text
    assert "Today's limit of 1 explanations is used up; the facts below are the full record." in frag
    assert "hx-get" not in frag and "hx-post" not in frag          # no polling, no re-queue on load
    n = len(model.requests)
    post(app, c, f"/picks/{b['id']}/explanation/write")
    svc.work_pass()
    assert len(model.requests) == n                                # still blocked for the rest of the day


def test_fragment_skipped_preview(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, kind="preview", recs=False)
    d.conn.execute("UPDATE run SET lineage_gaps = ? WHERE id = ?", ('["details pruned after 30 days"]', run))
    d.conn.commit()
    p = live[0].picks[0].c
    base = f"/runs/{run}/why/{p.media_type}/{p.tmdb_id}"
    svc = app.state.explainer
    svc.request(run, p.media_type, p.tmdb_id)
    svc.work_pass()
    assert svc.job(run, p.media_type, p.tmdb_id).state == "skipped"
    s = section(c.get(base).text)
    frag = c.get(f"{base}/explanation").text
    assert "can't be explained" in frag and "hx-get" not in frag and "hx-post" not in frag
    assert s is not None and model.requests == []


def test_stale_row_with_job_running_shows_label_and_writing(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    d.conn.execute("UPDATE candidate SET rank = 77 WHERE run_id = ? AND tmdb_id = ? AND outcome = 'picked'",
                   (r["run_id"], r["tmdb_id"]))
    d.conn.commit()
    svc = app.state.explainer
    svc.request(*key(r))
    svc._next()                                                    # claimed: writing
    s = section(c.get(f"/picks/{r['id']}").text)
    assert "Written from an older version of the facts" in s and "Written by home-ai" in s
    assert "Writing an explanation" in s and 'class="why"' in s
    assert "Rewrite" not in s                                      # no button while a unit is polling


def test_try_again_on_no_answer_bypasses_the_hold(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, mode="down")
    r = first_rec(d)
    svc = app.state.explainer
    post(app, c, f"/picks/{r['id']}/explanation/write")
    svc.work_pass()
    j = svc.job(*key(r))
    assert j.state == "no_answer" and j.detail not in ("busy", "error", "not_saved")   # a held failure
    n = len(model.requests)
    post(app, c, f"/picks/{r['id']}/explanation/write")            # opening the page again: held
    svc.work_pass()
    assert svc.job(*key(r)).state == "no_answer" and len(model.requests) == n
    frag = post(app, c, f"/picks/{r['id']}/explanation/again").text    # Try again: not held
    assert svc.job(*key(r)).state == "queued" and "Writing an explanation" in frag
    svc.work_pass()
    assert len(model.requests) > n


def test_withheld_rewrite_still_shows_previous_ok_text_and_label(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    before = section(c.get(f"/picks/{r['id']}").text)
    why = re.search(r'<p class="why">(.*?)</p>', before, re.S).group(1)
    model.mode = "bad"
    svc = app.state.explainer
    svc.request(*key(r), "rewrite")
    svc.work_pass()
    rows = d.conn.execute("SELECT why_status, origin FROM explanation ORDER BY id").fetchall()
    assert [x["why_status"] for x in rows][-1] == "withheld" and rows[-1]["origin"] == "rewrite"
    for page in (c.get(f"/picks/{r['id']}").text, c.get(f"/picks/{r['id']}/explanation").text):
        s = section(page)
        assert why in s and "Written by home-ai" in s                # the previous ok text and its label
        assert "Rewrite" in s or "Try again" in s                    # the owner can act on it


def test_mark_shown_busy_database_page_still_200(tmp_path, caplog):
    import sqlite3
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    svc = app.state.explainer

    def busy(fn, busy_ms=None):
        raise sqlite3.OperationalError("database is locked")
    svc.store.write_now = busy
    for url in (f"/picks/{r['id']}", f"/picks/{r['id']}/explanation"):
        resp = c.get(url)
        assert resp.status_code == 200 and 'class="why"' in resp.text, url
    assert d.conn.execute("SELECT COUNT(*) FROM explanation WHERE first_shown_at IS NOT NULL").fetchone()[0] == 0


def test_htmx_attributes_are_valid_in_every_state(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, mode="down")
    r = first_rec(d)
    svc = app.state.explainer
    frames = [c.get(f"/picks/{r['id']}").text]                     # write on load
    post(app, c, f"/picks/{r['id']}/explanation/write")
    frames.append(c.get(f"/picks/{r['id']}/explanation").text)     # polling
    svc.work_pass()
    frames.append(c.get(f"/picks/{r['id']}/explanation").text)     # no_answer: Try again
    model.mode = "good"
    post(app, c, f"/picks/{r['id']}/explanation/again")
    svc.work_pass()
    frames.append(c.get(f"/picks/{r['id']}/explanation").text)     # filled: Rewrite
    assert 'class="secondary"' in frames[-1] and "/explanation/rewrite" in frames[-1]
    for f in frames:
        s = section(f) if "<html" in f else f
        assert s.count('id="explanation"') == 1
        for tag in re.findall(r"<(?:section|button)[^>]*>", s):
            if "hx-post" in tag or "hx-get" in tag:
                assert 'hx-swap="outerHTML"' in tag, tag
                tgt = re.search(r'hx-target="([^"]+)"', tag)
                assert tgt is None or tgt.group(1) == "#explanation", tag   # buttons name the section id
                if "<button" in tag:
                    assert tgt is not None
                assert f"/picks/{r['id']}/explanation" in tag
        assert "onclick" not in s and "<script" not in s and "style=" not in s


def test_page_with_about_off_is_complete(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    app.state.explainer.set_about(False)
    r = write_now(app, d)
    page = c.get(f"/picks/{r['id']}").text
    s = section(page)
    assert 'class="why"' in s and "About the film" not in page and 'class="about"' not in s
    assert "Score" in page and "Rewrite" in s


@pytest.mark.parametrize("bad", ["{not json", '{"x": 1}', '[1, 2]', "null"])
def test_unrenderable_stored_row_shows_facts_not_500(tmp_path, bad, caplog):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    d.conn.execute("UPDATE explanation SET why_template = ?", (bad,))
    d.conn.commit()
    for url in (f"/picks/{r['id']}", f"/picks/{r['id']}/explanation"):
        resp = c.get(url)
        assert resp.status_code == 200, url
        assert 'class="why"' not in resp.text                     # no fields: the facts, never an empty paragraph
    assert "Score" in c.get(f"/picks/{r['id']}").text
    d.conn.execute("UPDATE explanation SET why_template = ?, based_on = ?",
                   ('{"main": "It is {pick}."}', "{not json"))
    d.conn.commit()
    assert c.get(f"/picks/{r['id']}").status_code == 200


def test_runs_path_and_picks_path_agree(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    a = c.get(f"/picks/{r['id']}/explanation")
    b = c.get(f"/runs/{r['run_id']}/why/{r['media_type']}/{r['tmdb_id']}/explanation")
    assert a.status_code == b.status_code == 200
    norm = lambda t, base: t.replace(base, "BASE")
    assert norm(a.text, f"/picks/{r['id']}") == norm(b.text, f"/runs/{r['run_id']}/why/{r['media_type']}/{r['tmdb_id']}")
    # and the POST routes queue the same unit
    p2 = other_rec(d, 1)
    post(app, c, f"/runs/{p2['run_id']}/why/{p2['media_type']}/{p2['tmdb_id']}/explanation/write")
    assert app.state.explainer.job(*key(p2)).state == "queued"


def test_model_html_in_free_text_never_reaches_the_page_raw(tmp_path):
    class Evil(Model):
        def __call__(self, request):
            resp = super().__call__(request)
            body = resp.json()
            msg = body["choices"][0]["message"]["content"]
            if '"known"' not in json.loads(request.content)["messages"][0]["content"]:
                msg = msg.replace("It is", "<script>alert(1)</script> It is", 1)
            body["choices"][0]["message"]["content"] = msg
            return httpx.Response(200, json=body)
    d, run, live, app, c, model = make_app(tmp_path)
    app.state.explainer.llm = LiteLlm("http://litellm.test/v1", "k", "home-ai", transport=httpx.MockTransport(Evil()))
    r = write_now(app, d)
    for url in (f"/picks/{r['id']}", f"/picks/{r['id']}/explanation"):
        t = c.get(url).text
        assert "<script>alert" not in t and "alert(1)" not in (section(t) or "")   # withheld by the checks
    # defence in depth: even a stored (checked-bypassed) free segment is escaped by the template
    d.conn.execute("UPDATE explanation SET why_status = 'ok', why_template = ?, about_text = ?, about_status = 'ok'",
                   (json.dumps({"main": "x <img src=x onerror=1> & {pick}"}), "<b>about</b> <script>1</script>"))
    d.conn.commit()
    s = section(c.get(f"/picks/{r['id']}").text)
    assert "<img" not in s and "<b>about" not in s and "<script" not in s
    assert "&lt;img src=x onerror=1&gt; &amp;" in s and "&lt;b&gt;about&lt;/b&gt;" in s


def test_peak_rss_over_20_generations(tmp_path, capsys):
    """Recorded in test-results.md (target: +15 MB at most). tracemalloc, not ru_maxrss (a process-wide peak an
    earlier test may already have set, T10 review)."""
    import tracemalloc
    d, run, live, app, c, model = make_app(tmp_path)
    svc = app.state.explainer
    keys = [(r["run_id"], r["media_type"], r["tmdb_id"]) for r in d.conn.execute("SELECT * FROM recommendation")]
    tracemalloc.start()
    try:
        base, _ = tracemalloc.get_traced_memory()
        for i in range(20):
            k = keys[i % len(keys)]
            svc.request(*k, "rewrite")
            svc.work_pass()
            c.get(f"/picks/{d.conn.execute('SELECT id FROM recommendation WHERE tmdb_id = ?', (k[2],)).fetchone()[0]}")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    grown_mb = (peak - base) / 1e6
    print(f"PEAK_TRACED_GROWTH_MB={grown_mb:.1f}")
    assert grown_mb < 15



# --- T10 review ----------------------------------------------------------------------------------------

def test_limit_state_on_the_page(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, daily_limit=1)
    recs = d.conn.execute("SELECT id, run_id, media_type, tmdb_id FROM recommendation ORDER BY id").fetchall()
    svc = app.state.explainer
    svc.request(recs[0]["run_id"], recs[0]["media_type"], recs[0]["tmdb_id"])
    svc.request(recs[1]["run_id"], recs[1]["media_type"], recs[1]["tmdb_id"])
    svc.work_pass()
    s = section(c.get(f"/picks/{recs[1]['id']}").text)
    assert "Today's limit of 1 explanations is used up; the facts below are the full record." in s
    assert "hx-post" not in s.split(">", 1)[0] and "Try again" not in s


def test_opening_after_the_hold_queues_and_our_side_never_blocks(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, mode="down")
    svc = app.state.explainer
    r = first_rec(d)
    key = (r["run_id"], r["media_type"], r["tmdb_id"])
    post(app, c, f"/picks/{r['id']}/explanation/write")
    svc.work_pass()
    assert "Explanation unavailable" in section(c.get(f"/picks/{r['id']}").text)    # held for 10 minutes
    svc._jobs[key].finished_at -= 601                                                # the hold has passed
    s = section(c.get(f"/picks/{r['id']}").text)
    assert 'hx-post="/picks/' in s.split(">", 1)[0] and "Explanation unavailable" not in s
    svc._set(key, "no_answer", "not_saved")                                          # a failure on our side
    s = section(c.get(f"/picks/{r['id']}").text)
    assert "wasn't saved" in s and "the model didn" not in s and 'hx-post="' in s.split(">", 1)[0]


def test_why_page_still_200_when_the_area_fails(tmp_path, monkeypatch):
    from recommender.console import views_explain
    d, run, live, app, c, model = make_app(tmp_path)
    r = first_rec(d)
    monkeypatch.setattr(views_explain, "build_facts", lambda *a: (_ for _ in ()).throw(RuntimeError("broken")))
    page = c.get(f"/picks/{r['id']}")
    assert page.status_code == 200 and section(page.text) is None and "Score" in page.text
    frag = c.get(f"/picks/{r['id']}/explanation")
    assert frag.status_code == 200 and "can&#39;t be shown right now" in frag.text


def test_rewrite_flow_replaces_the_text(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    frag = post(app, c, f"/picks/{r['id']}/explanation/rewrite").text
    assert "Writing an explanation" in frag and "hx-get" in frag
    app.state.explainer.work_pass()
    assert [x[0] for x in d.conn.execute("SELECT origin FROM explanation ORDER BY id")] == ["on_demand", "rewrite"]
    assert 'class="why"' in c.get(f"/picks/{r['id']}/explanation").text


def test_rewrite_withheld_says_so_and_offers_try_again(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    app.state.explainer.llm = LiteLlm("http://litellm.test/v1", "k", "home-ai", transport=httpx.MockTransport(Model("bad")))
    post(app, c, f"/picks/{r['id']}/explanation/rewrite")
    app.state.explainer.work_pass()
    s = section(c.get(f"/picks/{r['id']}").text)
    assert 'class="why"' in s and "A rewrite was written but withheld" in s and "Try again" in s


def test_runs_path_again_and_rewrite(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, kind="dry-run", recs=False)
    p = live[0].picks[0].c
    base = f"/runs/{run}/why/{p.media_type}/{p.tmdb_id}"
    assert post(app, c, f"{base}/explanation/again").status_code == 200
    app.state.explainer.work_pass()
    assert 'class="why"' in c.get(f"{base}/explanation").text
    assert "Writing" in post(app, c, f"{base}/explanation/rewrite").text


def test_drifted_render_is_shown_as_older_and_replaced(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    d.conn.execute("UPDATE explanation SET why_text = 'text the checks saw, different from today''s render'")
    d.conn.commit()
    s = section(c.get(f"/picks/{r['id']}").text)
    assert "Written from an older version of the facts" in s and 'hx-post="/picks/' in s.split(">", 1)[0]
    post(app, c, f"/picks/{r['id']}/explanation/write")                    # the replacement really is queued...
    svc = app.state.explainer
    assert svc.job(r["run_id"], r["media_type"], r["tmdb_id"]).state == "queued"
    svc.work_pass()                                                         # ...written, and shown as current
    s = section(c.get(f"/picks/{r['id']}").text)
    assert "older version" not in s and "hx-post" not in s.split(">", 1)[0] and 'class="why"' in s
    run2 = d.start_run("run")                                               # and the batch agrees it's current
    d.conn.execute("UPDATE run SET status = 'ok', run_trigger = 'schedule', finished_at = ? WHERE id = ?",
                   (time.time() - 60, run2))
    d.conn.commit()
    svc.batch_pass()
    assert svc.job(r["run_id"], r["media_type"], r["tmdb_id"]).state == "done"


@pytest.mark.parametrize("t", ["nan", "inf", str(time.time() + 3600)])
def test_odd_poll_start_times_cannot_poll_forever(tmp_path, t):
    d, run, live, app, c, model = make_app(tmp_path)
    r = first_rec(d)
    post(app, c, f"/picks/{r['id']}/explanation/write")
    frag = c.get(f"/picks/{r['id']}/explanation?t={t}").text
    m = re.search(r"explanation\?t=([0-9.]+)", frag)
    assert m and float(m.group(1)) <= time.time() + 1                       # restarted from now, never later


def test_mark_shown_takes_no_lock_once_marked(tmp_path, monkeypatch):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    c.get(f"/picks/{r['id']}")                                             # first view marks
    calls = []
    real = app.state.explainer.store.write_now
    monkeypatch.setattr(app.state.explainer.store, "write_now", lambda fn, busy_ms=None: (calls.append(1), real(fn, busy_ms))[1])
    c.get(f"/picks/{r['id']}")
    c.get(f"/picks/{r['id']}/explanation")
    assert calls == []


def test_error_fragments_are_swapped_by_htmx(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = first_rec(d)
    page = c.get(f"/picks/{r['id']}").text
    assert '"responseHandling":[{"code":"204","swap":false},{"code":"[2345]..","swap":true}]' in page
    ps = {(p.c.media_type, p.c.tmdb_id) for lane in live for p in lane.picks}
    ru = next((x[0], x[1]) for x in d.conn.execute(
        "SELECT media_type, tmdb_id FROM candidate WHERE run_id = ? AND outcome = 'ranked'", (run,)) if (x[0], x[1]) not in ps)
    resp = post(app, c, f"/runs/{run}/why/{ru[0]}/{ru[1]}/explanation/write")
    assert resp.status_code == 404 and '<section id="explanation"' in resp.text      # a fragment, not JSON


def test_phone_width_with_an_explanation(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    page = c.get(f"/picks/{r['id']}").text
    assert 'name="viewport" content="width=device-width' in page
    css = c.get("/static/console.css").text
    assert ".explanation .why, .explanation .about { max-width: 70ch; }" in css     # wraps, never a fixed width
