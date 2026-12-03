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
    assert f"Written by home-ai · the desktop model (Qwen 3.6) · {day} · from TMDB&#39;s overviews and the model&#39;s general knowledge" in s


def test_about_label_text(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    s = section(c.get(f"/picks/{r['id']}").text)
    seeds = bool(json.loads(d.conn.execute("SELECT based_on FROM explanation WHERE id = (SELECT max(id) FROM explanation)")
                            .fetchone()[0])["seeds"])
    compare = " and comparison with the seed titles" if seeds else ""
    assert f"About the film: the model's own description{compare}, not checked against the records" in s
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


# --- pick-explainer T11: flags, Rewrite, the About switch and /explanations ------------------------------

def flag(app, c, eid, part, note=""):
    return c.post(f"/explanations/{eid}/flag", data={"part": part, "note": note},
                  headers={"Origin": BASE, "X-CSRF-Token": app.state.csrf.issue()})


def form_post(app, c, url, data=None):
    return c.post(url, data={**(data or {}), "csrf_token": app.state.csrf.issue()}, headers={"Origin": BASE},
                  follow_redirects=False)


def test_flag_part_with_note_stored(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    eid = d.conn.execute("SELECT id FROM explanation").fetchone()[0]
    resp = flag(app, c, eid, "why", "the seed link is wrong")
    assert resp.status_code == 200 and "Flagged by you" in resp.text
    f = d.conn.execute("SELECT explanation_id, part, note FROM explanation_flag").fetchone()
    assert tuple(f) == (eid, "why", "the seed link is wrong")
    row = d.conn.execute("SELECT why_text, why_label, facts_hash FROM explanation WHERE id = ?", (eid,)).fetchone()
    assert all(row)                                                 # stored with the text, model label and facts


def test_flag_about_part(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    eid = d.conn.execute("SELECT id FROM explanation").fetchone()[0]
    s = section(flag(app, c, eid, "about").text)
    about = s.split("<h2>Why it was picked</h2>")[0]
    assert "Flagged by you" in about and "Flagged by you" not in s.split("<h2>Why it was picked</h2>")[1]
    assert d.conn.execute("SELECT part, note FROM explanation_flag").fetchone()[:] == ("about", None)


def test_flagged_mark_until_rewrite(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    eid = d.conn.execute("SELECT id FROM explanation").fetchone()[0]
    flag(app, c, eid, "why")
    assert "Flagged by you" in section(c.get(f"/picks/{r['id']}").text)
    post(app, c, f"/picks/{r['id']}/explanation/rewrite")
    app.state.explainer.work_pass()
    s = section(c.get(f"/picks/{r['id']}").text)
    assert "Flagged by you" not in s and "Flag as wrong" in s           # the newer row isn't flagged


def test_flag_targets_the_shown_why_row(tmp_path):
    """A withheld rewrite shows the earlier ok text: its flag goes on that row, not the withheld one (T8 note)."""
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    app.state.explainer.llm = LiteLlm("http://litellm.test/v1", "k", "home-ai", transport=httpx.MockTransport(Model("bad")))
    post(app, c, f"/picks/{r['id']}/explanation/rewrite")
    app.state.explainer.work_pass()
    ok_id = d.conn.execute("SELECT id FROM explanation WHERE why_status = 'ok'").fetchone()[0]
    s = section(c.get(f"/picks/{r['id']}").text)
    assert f'hx-post="/explanations/{ok_id}/flag"' in s


def test_rewrite_limited(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, daily_limit=2)
    r = write_now(app, d)                                            # unit 1
    post(app, c, f"/picks/{r['id']}/explanation/rewrite")
    post(app, c, f"/picks/{r['id']}/explanation/rewrite")            # one per pick at a time (deduplicated)
    app.state.explainer.work_pass()                                  # unit 2
    post(app, c, f"/picks/{r['id']}/explanation/rewrite")
    app.state.explainer.work_pass()                                  # over the limit
    assert d.conn.execute("SELECT COUNT(*) FROM explanation").fetchone()[0] == 2
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_attempt").fetchone()[0] == 2
    assert app.state.explainer.job(r["run_id"], r["media_type"], r["tmdb_id"]).state == "limit"


def test_rewrite_without_answer_says_so(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    app.state.explainer.llm = LiteLlm("http://litellm.test/v1", "k", "home-ai", transport=httpx.MockTransport(Model("down")))
    post(app, c, f"/picks/{r['id']}/explanation/rewrite")
    app.state.explainer.work_pass()
    s = section(c.get(f"/picks/{r['id']}").text)
    assert 'class="why"' in s and "The rewrite got no answer from the model" in s and "Try again" in s


def test_about_switch_kv_roundtrip(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    page = c.get("/explanations").text
    assert "The About part is <strong>on</strong>" in page
    resp = form_post(app, c, "/explanations/about", {"on": "off"})
    assert resp.status_code == 303 and resp.headers["location"] == "/explanations?done=about_off"
    assert d.conn.execute("SELECT value FROM kv WHERE key = 'explain_about'").fetchone()[0] == "off"
    assert "The About part is <strong>off</strong>" in c.get("/explanations?done=about_off").text
    form_post(app, c, "/explanations/about", {"on": "on"})
    assert app.state.explainer.about_on()
    assert form_post(app, c, "/explanations/about", {"on": "maybe"}).status_code == 422


def test_write_missing_button_queues_and_shows_count(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, daily_limit=3)
    n = d.conn.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0]
    page = c.get("/explanations").text
    assert f"{n} live pick(s) have no explanation yet; this would queue 3 now" in page
    assert "Write missing explanations now" in page
    resp = form_post(app, c, "/explanations/write-missing")
    assert resp.status_code == 303 and "n=3" in resp.headers["location"]
    assert app.state.explainer.queued() == 3
    assert f"Queued 3 explanation(s). {n - 3} more are over today" in c.get(resp.headers["location"]).text


def test_rates_x1_x2_x2b(tmp_path):
    from recommender.explainer import store
    d, run, live, app, c, model = make_app(tmp_path)
    d.conn.execute("UPDATE run SET status = 'ok', finished_at = ? WHERE id = ?", (time.time() - 600, run))
    d.conn.commit()
    svc = app.state.explainer
    recs = d.conn.execute("SELECT id, run_id, media_type, tmdb_id FROM recommendation ORDER BY id").fetchall()
    for x in recs[:2]:
        svc.request(x["run_id"], x["media_type"], x["tmdb_id"])
    svc.work_pass()
    for x in recs[:2]:
        c.get(f"/picks/{x['id']}")                                   # shown (first_shown_at)
    eid = d.conn.execute("SELECT id FROM explanation ORDER BY id").fetchone()[0]
    flag(app, c, eid, "why")
    flag(app, c, eid, "about")
    page = c.get("/explanations").text
    n = len(recs)
    assert f"2 of {n} ({round(200 / n)}%)" in page                  # X1: ready within 2 h
    assert "Why parts flagged as wrong (X2): 1 of 2 (50%)" in page
    assert "About parts flagged as wrong (X2b): 1 of 2 (50%)" in page
    assert "Withheld by the checks (X2): 0 of 2" in page


def test_x2b_warning_above_one_in_five(tmp_path):
    from recommender.console.views_explain import explanations_context
    d, run, live, app, c, model = make_app(tmp_path)
    svc = app.state.explainer
    for x in d.conn.execute("SELECT run_id, media_type, tmdb_id FROM recommendation").fetchall()[:6]:
        svc.request(*x)
    svc.work_pass()
    ids = [r[0] for r in d.conn.execute("SELECT id FROM explanation")]
    d.conn.execute("UPDATE explanation SET about_shown_at = ?", (time.time(),))
    for i in ids[:2]:
        d.conn.execute("INSERT INTO explanation_flag (explanation_id, part, note, created_at) VALUES (?, 'about', NULL, ?)",
                       (i, time.time()))
    d.conn.commit()
    assert explanations_context(d, svc, time.time())["x2b_warn"]


def test_usage_today_shown(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, daily_limit=50)
    write_now(app, d)
    assert "Today: 1 of 50 explanations used." in c.get("/explanations").text


def test_explanations_page_with_the_explainer_off(tmp_path):
    from test_web import _cfg as cfg_off
    d, run, live = recorded_run(tmp_path)
    app, _s, _h = build(cfg_off(tmp_path), _secrets(), d)
    c = TestClient(app, base_url=BASE)
    page = c.get("/explanations")
    assert page.status_code == 200 and "The explainer is off" in page.text
    assert form_post(app, c, "/explanations/write-missing").status_code == 404


def test_note_one_line_500_chars(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    write_now(app, d)
    eid = d.conn.execute("SELECT id FROM explanation").fetchone()[0]
    flag(app, c, eid, "why", "line one\nline two\r\n" + "x" * 600)
    note = d.conn.execute("SELECT note FROM explanation_flag").fetchone()[0]
    assert "\n" not in note and len(note) == 500 and note.startswith("line one line two x")
    assert flag(app, c, eid, "nonsense").status_code == 422
    assert flag(app, c, 999999, "why").status_code == 404


def test_flag_requires_csrf(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    write_now(app, d)
    eid = d.conn.execute("SELECT id FROM explanation").fetchone()[0]
    assert c.post(f"/explanations/{eid}/flag", data={"part": "why"}, headers={"Origin": BASE}).status_code == 403
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_flag").fetchone()[0] == 0


def _non_v6(d):
    skip = {"explanation", "explanation_flag", "explanation_attempt", "sqlite_sequence"}
    out = {}
    for (t,) in d.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
        if t in skip:
            continue
        rows = d.conn.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall()
        out[t] = [tuple(r) for r in rows if not (t == "kv" and r[0] == "explain_about")]
    return out


def test_controls_change_no_other_table(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    before = _non_v6(d)
    eid = d.conn.execute("SELECT id FROM explanation").fetchone()[0]
    flag(app, c, eid, "why", "wrong")
    flag(app, c, eid, "about")
    form_post(app, c, "/explanations/about", {"on": "off"})
    form_post(app, c, "/explanations/about", {"on": "on"})
    form_post(app, c, "/explanations/write-missing")
    post(app, c, f"/picks/{r['id']}/explanation/rewrite")
    app.state.explainer.work_pass()
    assert _non_v6(d) == before                                     # E6.3: picks, scores, rules, viewers untouched


# --- T11 tester probes ------------------------------------------------------------------------------------

def _eid(d):
    return d.conn.execute("SELECT id FROM explanation ORDER BY id").fetchone()[0]


def test_flag_busy_database_error_fragment_nothing_saved(tmp_path):
    import sqlite3
    d, run, live, app, c, model = make_app(tmp_path)
    write_now(app, d)
    eid = _eid(d)

    def busy(fn, busy_ms=None):
        raise sqlite3.OperationalError("database is locked")
    app.state.explainer.store.write_now = busy
    resp = flag(app, c, eid, "why", "wrong")
    assert resp.status_code == 200 and "the flag wasn&#39;t saved" in resp.text and 'id="explanation"' in resp.text
    assert "Flagged by you" not in resp.text
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_flag").fetchone()[0] == 0


def test_flag_non_busy_operational_error_is_not_swallowed(tmp_path):
    import sqlite3
    d, run, live, app, c, model = make_app(tmp_path)
    write_now(app, d)
    eid = _eid(d)

    def broken(fn, busy_ms=None):
        raise sqlite3.OperationalError("no such table: explanation_flag")
    app.state.explainer.store.write_now = broken
    cl = TestClient(app, base_url=BASE, raise_server_exceptions=False)
    resp = cl.post(f"/explanations/{eid}/flag", data={"part": "why"},
                   headers={"Origin": BASE, "X-CSRF-Token": app.state.csrf.issue()})
    assert resp.status_code == 500 and "no such table" not in resp.text      # not shown as "busy"; no detail leaks


def test_flag_dry_run_pick_fragment_uses_runs_base(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, kind="dry-run", recs=False)
    p = live[0].picks[0].c
    base = f"/runs/{run}/why/{p.media_type}/{p.tmdb_id}"
    post(app, c, f"{base}/explanation/write")
    app.state.explainer.work_pass()
    eid = _eid(d)
    resp = flag(app, c, eid, "why", "no")
    assert resp.status_code == 200 and "Flagged by you" in resp.text
    # the About flag form (still unflagged) posts to the flag route; the Rewrite button uses the /runs base
    assert f'hx-post="{base}/explanation/rewrite"' in resp.text and "/picks/" not in resp.text
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_flag").fetchone()[0] == 1


def test_two_flags_on_the_same_part_count_once(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    c.get(f"/picks/{r['id']}")
    eid = _eid(d)
    assert flag(app, c, eid, "why", "a").status_code == 200
    assert flag(app, c, eid, "why", "b").status_code == 200           # form is gone in the UI, but a replay is safe
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_flag").fetchone()[0] == 2
    page = c.get("/explanations").text
    assert "Why parts flagged as wrong (X2): 1 of 1 (100%)" in page   # one explanation, not two flags


def test_note_unicode_kept_and_whitespace_only_is_none(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    write_now(app, d)
    eid = _eid(d)
    flag(app, c, eid, "why", "wrong: é中文 \U0001F3AC")
    flag(app, c, eid, "about", " \t\n  \r\n ")
    notes = {r[0]: r[1] for r in d.conn.execute("SELECT part, note FROM explanation_flag")}
    assert notes["why"] == "wrong: é中文 \U0001F3AC" and notes["about"] is None
    # 500 characters, not bytes
    flag(app, c, eid, "why", "é" * 700)
    assert d.conn.execute("SELECT note FROM explanation_flag ORDER BY id DESC LIMIT 1").fetchone()[0] == "é" * 500


def test_clean_note_unit():
    from recommender.console.views_explain import clean_note
    assert clean_note(None) is None and clean_note("") is None and clean_note("  \n ") is None
    assert clean_note(" a \n b ") == "a b" and len(clean_note("y" * 501)) == 500


def test_explanations_page_no_runs_at_all(tmp_path):
    from recommender.db import DB
    cfg = _cfg(tmp_path)
    cfg.explain.enabled = True
    cfg.urls.litellm = "http://litellm.test/v1"
    app, _s, _h = build(cfg, _secrets().model_copy(update={"litellm_api_key": "k"}), DB(tmp_path / "empty.db"))
    c = TestClient(app, base_url=BASE)
    page = c.get("/explanations")
    assert page.status_code == 200 and "No live runs with picks yet." in page.text
    assert "0 live pick(s) have no explanation yet." in page.text
    assert "Write missing explanations now" not in page.text           # nothing missing: no button
    assert "0 of 0" in page.text                                       # no division by zero in the rates


def test_explanations_page_runs_without_picks_skipped(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, recs=False)
    d.conn.execute("UPDATE run SET finished_at = ? WHERE id = ?", (time.time() - 600, run))
    d.conn.commit()
    other = d.start_run("run")
    d.finish_run(other, "ok")
    page = c.get("/explanations")
    assert page.status_code == 200 and "No live runs with picks yet." in page.text


def test_explanations_page_phone_width(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    d.conn.execute("UPDATE run SET finished_at = ? WHERE id = ?", (time.time() - 600, run))
    d.conn.commit()
    page = c.get("/explanations").text
    assert 'name="viewport" content="width=device-width' in page
    assert '<div class="scroll"><table>' in page                      # the wide table scrolls, not the page
    assert 'href="/explanations">Explanations</a>' in page            # nav link
    assert "style=" not in page and "<script" not in page.replace('<script src="/static/', "")


def _live_ok_run(d, run, age=600):
    d.conn.execute("UPDATE run SET status = 'ok', finished_at = ? WHERE id = ?", (time.time() - age, run))
    d.conn.commit()


def test_x1_counts_only_explanations_within_two_hours(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    _live_ok_run(d, run)
    svc = app.state.explainer
    recs = d.conn.execute("SELECT run_id, media_type, tmdb_id FROM recommendation ORDER BY id").fetchall()
    for x in recs[:3]:
        svc.request(*x)
    svc.work_pass()
    ids = [r[0] for r in d.conn.execute("SELECT id FROM explanation ORDER BY id")]
    fin = d.conn.execute("SELECT finished_at FROM run WHERE id = ?", (run,)).fetchone()[0]
    d.conn.execute("UPDATE explanation SET created_at = ? WHERE id = ?", (fin + 7200 + 60, ids[0]))   # late
    d.conn.execute("UPDATE explanation SET created_at = ? WHERE id = ?", (fin + 7200 - 60, ids[1]))   # on time
    d.conn.execute("UPDATE explanation SET created_at = ? WHERE id = ?", (fin - 5, ids[2]))           # before the end
    d.conn.commit()
    n = len(recs)
    assert f"2 of {n} ({round(200 / n)}%)" in c.get("/explanations").text


def test_x1_ignores_withheld_and_dry_run(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    _live_ok_run(d, run)
    svc = app.state.explainer
    svc.request(*d.conn.execute("SELECT run_id, media_type, tmdb_id FROM recommendation").fetchone())
    svc.work_pass()
    d.conn.execute("UPDATE explanation SET why_status = 'withheld'")
    d.conn.commit()
    n = d.conn.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0]
    assert f"0 of {n} (0%)" in c.get("/explanations").text


def test_x2_withheld_share_uses_attempts_in_28_day_window(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    now = time.time()
    cols = [r[1] for r in d.conn.execute("PRAGMA table_info(explanation_attempt)")]
    assert "outcome" in cols and "at" in cols
    def att(outcome, at):
        vals = {"outcome": outcome, "at": at}
        for r in d.conn.execute("PRAGMA table_info(explanation_attempt)"):
            if r[1] not in vals and r[3] and r[4] is None and not r[5]:
                vals[r[1]] = {"INTEGER": 0, "REAL": 0, "TEXT": "x"}.get(r[2].upper(), "x")
        d.conn.execute(f"INSERT INTO explanation_attempt ({','.join(vals)}) VALUES ({','.join('?' * len(vals))})",
                       tuple(vals.values()))
    for _ in range(2):
        att("withheld", now - 86400)                     # in the window
    for _ in range(2):
        att("ok", now - 86400)
    for _ in range(10):
        att("withheld", now - 40 * 86400)                # out of the window: must not count
        att("ok", now - 40 * 86400)
    d.conn.commit()
    assert "Withheld by the checks (X2): 2 of 4 (50%)" in c.get("/explanations").text


def test_write_missing_nothing_missing_shows_no_button(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, daily_limit=100)
    svc = app.state.explainer
    for x in d.conn.execute("SELECT run_id, media_type, tmdb_id FROM recommendation").fetchall():
        svc.request(*x)
    svc.work_pass()
    page = c.get("/explanations").text
    assert "0 live pick(s) have no explanation yet." in page
    assert "Write missing explanations now" not in page
    resp = form_post(app, c, "/explanations/write-missing")             # a stale form still does nothing harmful
    assert resp.status_code == 303 and "n=0" in resp.headers["location"]
    assert app.state.explainer.queued() == 0


def test_write_missing_button_hidden_when_limit_exhausted(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, daily_limit=1)
    write_now(app, d)                                                   # the limit is used up
    page = c.get("/explanations").text
    assert "have no explanation yet; this would queue 0 now" in page and "Write missing explanations now" not in page


def test_about_switch_busy_database(tmp_path):
    import sqlite3
    d, run, live, app, c, model = make_app(tmp_path)

    def busy(fn, busy_ms=None):
        raise sqlite3.OperationalError("database is locked")
    app.state.explainer.store.write_now = busy
    resp = form_post(app, c, "/explanations/about", {"on": "off"})
    assert resp.status_code == 303 and resp.headers["location"] == "/explanations?done=busy"
    assert "nothing was changed" in c.get(resp.headers["location"]).text
    assert d.conn.execute("SELECT COUNT(*) FROM kv WHERE key = 'explain_about'").fetchone()[0] == 0
    assert app.state.explainer.about_on()                               # fails safe: unchanged


def test_about_switch_non_busy_error_not_swallowed(tmp_path):
    import sqlite3
    d, run, live, app, c, model = make_app(tmp_path)

    def broken(fn, busy_ms=None):
        raise sqlite3.OperationalError("disk I/O error")
    app.state.explainer.store.write_now = broken
    cl = TestClient(app, base_url=BASE, raise_server_exceptions=False)
    resp = cl.post("/explanations/about", data={"on": "off", "csrf_token": app.state.csrf.issue()},
                   headers={"Origin": BASE}, follow_redirects=False)
    assert resp.status_code == 500


def test_about_off_hides_stored_about_on_why_page(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    assert "About the film" in c.get(f"/picks/{r['id']}").text
    form_post(app, c, "/explanations/about", {"on": "off"})
    assert "About the film" not in section(c.get(f"/picks/{r['id']}").text)


def test_every_new_post_requires_csrf_and_origin(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    write_now(app, d)
    eid = _eid(d)
    before = _non_v6(d)
    reqs = [(f"/explanations/{eid}/flag", {"part": "why"}), ("/explanations/about", {"on": "off"}),
            ("/explanations/write-missing", {})]
    for url, data in reqs:
        assert c.post(url, data=data, headers={"Origin": BASE}, follow_redirects=False).status_code == 403, url
        bad = c.post(url, data={**data, "csrf_token": "forged"}, headers={"Origin": BASE},
                     follow_redirects=False)
        assert bad.status_code == 403, url
        evil = c.post(url, data={**data, "csrf_token": app.state.csrf.issue()},
                      headers={"Origin": "http://evil.test"}, follow_redirects=False)
        assert evil.status_code == 403, url
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_flag").fetchone()[0] == 0
    assert app.state.explainer.about_on() and app.state.explainer.queued() == 0
    assert _non_v6(d) == before


def test_get_explanations_has_no_side_effects(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    write_now(app, d)
    snap = [tuple(r) for r in d.conn.execute("SELECT * FROM explanation")], app.state.explainer.queued()
    c.get("/explanations?done=queued&n=5&over=2")
    assert ([tuple(r) for r in d.conn.execute("SELECT * FROM explanation")], app.state.explainer.queued()) == snap
    assert c.get("/explanations?n=-1").status_code == 422
    assert "<script>" not in c.get("/explanations?done=%3Cscript%3E").text


def test_rewrite_failed_state_shown_but_not_over_a_current_ok_when_succeeded(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    app.state.explainer.llm = LiteLlm("http://litellm.test/v1", "k", "home-ai", transport=httpx.MockTransport(Model("down")))
    post(app, c, f"/picks/{r['id']}/explanation/rewrite")
    app.state.explainer.work_pass()
    assert "rewrite got no answer" in c.get(f"/picks/{r['id']}").text
    app.state.explainer.llm = LiteLlm("http://litellm.test/v1", "k", "home-ai", transport=httpx.MockTransport(Model("good")))
    post(app, c, f"/picks/{r['id']}/explanation/rewrite")
    app.state.explainer.work_pass()
    assert "rewrite got no answer" not in c.get(f"/picks/{r['id']}").text


# --- T11 review --------------------------------------------------------------------------------------------

def test_rewrite_refused_by_the_limit_says_so(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, daily_limit=1)
    r = write_now(app, d)                                            # the day's only unit
    post(app, c, f"/picks/{r['id']}/explanation/rewrite")
    app.state.explainer.work_pass()
    s = section(c.get(f"/picks/{r['id']}").text)
    assert "Today's limit of 1 explanations is used up, so the rewrite wasn't written" in s
    assert 'class="why"' in s and "/explanation/rewrite" not in s     # no dead Rewrite button today


def test_x2b_warning_on_the_page_and_its_boundaries(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    svc = app.state.explainer
    for x in d.conn.execute("SELECT run_id, media_type, tmdb_id FROM recommendation").fetchall()[:6]:
        svc.request(*x)
    svc.work_pass()
    ids = [r[0] for r in d.conn.execute("SELECT id FROM explanation ORDER BY id")]
    now = time.time()

    def setup(shown, flagged):
        d.conn.execute("DELETE FROM explanation_flag")
        d.conn.execute("UPDATE explanation SET about_shown_at = NULL")
        for i in ids[:shown]:
            d.conn.execute("UPDATE explanation SET about_shown_at = ? WHERE id = ?", (now, i))
        for i in ids[:flagged]:
            d.conn.execute("INSERT INTO explanation_flag (explanation_id, part, note, created_at) VALUES (?, 'about', NULL, ?)",
                           (i, now))
        d.conn.commit()
        return "consider turning the About part off" in c.get("/explanations").text
    assert setup(5, 1) is False                                       # 1 in 5 exactly: no warning
    assert setup(5, 2) is True
    assert setup(4, 4) is False                                       # fewer than 5 shown: no warning even at 100%
    svc.set_about(False)
    assert setup(5, 2) is False                                       # About already off: no advice to turn it off


def test_owner_posts_404_when_the_explainer_is_off(tmp_path):
    from test_web import _cfg as cfg_off
    d, run, live = recorded_run(tmp_path)
    app, _s, _h = build(cfg_off(tmp_path), _secrets(), d)
    c = TestClient(app, base_url=BASE)
    assert form_post(app, c, "/explanations/about", {"on": "off"}).status_code == 404
    assert c.post("/explanations/1/flag", data={"part": "why"},
                  headers={"Origin": BASE, "X-CSRF-Token": app.state.csrf.issue()}).status_code == 404


def test_controls_take_effect_and_change_no_other_table(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    before = _non_v6(d)
    eid = d.conn.execute("SELECT id FROM explanation").fetchone()[0]
    flag(app, c, eid, "why", "wrong")
    flag(app, c, eid, "about")
    form_post(app, c, "/explanations/about", {"on": "off"})
    assert d.conn.execute("SELECT value FROM kv WHERE key = 'explain_about'").fetchone()[0] == "off"
    form_post(app, c, "/explanations/about", {"on": "on"})
    post(app, c, f"/picks/{r['id']}/explanation/rewrite")
    app.state.explainer.work_pass()
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_flag").fetchone()[0] == 2
    assert d.conn.execute("SELECT COUNT(*) FROM explanation").fetchone()[0] == 2     # the rewrite's new row
    assert _non_v6(d) == before


def test_flag_busy_keeps_the_text_and_the_form(tmp_path, monkeypatch):
    d, run, live, app, c, model = make_app(tmp_path)
    write_now(app, d)
    eid = d.conn.execute("SELECT id FROM explanation").fetchone()[0]
    svc = app.state.explainer
    real = svc.store.write_now

    def busy_flag(fn, busy_ms=None):
        if busy_ms == 2000:
            import sqlite3
            raise sqlite3.OperationalError("database is locked")
        return real(fn, busy_ms)
    monkeypatch.setattr(svc.store, "write_now", busy_flag)
    resp = flag(app, c, eid, "why", "x")
    assert resp.status_code == 200 and "the flag wasn&#39;t saved" in resp.text
    assert 'class="why"' in resp.text and "Flag as wrong" in resp.text
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_flag").fetchone()[0] == 0


def test_x2_withheld_share_counts_written_units_only(tmp_path):
    from recommender.console.views_explain import explanations_context
    d, run, live, app, c, model = make_app(tmp_path)
    now = time.time()
    for outcome, n in (("ok", 2), ("withheld", 2), ("no_answer", 6)):
        for _ in range(n):
            d.conn.execute("INSERT INTO explanation_attempt (at, run_id, media_type, tmdb_id, origin, outcome)"
                           " VALUES (?, ?, 'movie', 1, 'batch', ?)", (now, run, outcome))
    d.conn.commit()
    ctx = explanations_context(d, app.state.explainer, now)
    assert ctx["x2_withheld"] == "2 of 4 (50%)" and ctx["no_answer"] == 6
    assert "(6 more got no answer or weren't saved)" in c.get("/explanations").text


def test_run_line_computed_for_runs_without_a_followup_row(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    d.conn.execute("UPDATE run SET status = 'ok', finished_at = ? WHERE id = ?", (time.time() - 30 * 86400, run))
    d.conn.commit()
    app.state.explainer.write_missing()
    app.state.explainer.work_pass()
    n = d.conn.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0]
    page = c.get("/explanations").text
    assert f"{n} of {n} written" in page and "no explanations recorded" not in page
    assert "before the explainer" in page                             # a pre-launch run's X1 isn't read as 0%


def test_write_missing_count_after_queueing_blames_nothing(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    n = d.conn.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0]
    form_post(app, c, "/explanations/write-missing")
    page = c.get("/explanations").text
    assert f"{n} live pick(s) have no explanation yet, {n} of them already queued." in page
    assert "today's limit leaves" not in page


def test_no_flag_forms_while_polling(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    frag = post(app, c, f"/picks/{r['id']}/explanation/rewrite").text    # polling over the old text
    assert "hx-get" in frag and "Flag as wrong" not in frag


def test_flag_refused_for_parts_not_shown(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path, mode="bad")
    write_now(app, d)
    eid = d.conn.execute("SELECT id FROM explanation").fetchone()[0]
    assert flag(app, c, eid, "why").status_code == 404                 # a withheld why part isn't shown
    app.state.explainer.set_about(False)
    d.conn.execute("UPDATE explanation SET about_status = 'off'")
    d.conn.commit()
    assert flag(app, c, eid, "about").status_code == 404
    assert d.conn.execute("SELECT COUNT(*) FROM explanation_flag").fetchone()[0] == 0


def test_recent_flags_listed_with_notes(tmp_path):
    d, run, live, app, c, model = make_app(tmp_path)
    write_now(app, d)
    eid = d.conn.execute("SELECT id FROM explanation").fetchone()[0]
    flag(app, c, eid, "why", "the link is backwards")
    assert "the link is backwards" in c.get("/explanations").text


def test_rewrite_not_saved_is_worded_as_ours(tmp_path, monkeypatch):
    from recommender.explainer import service as service_mod
    d, run, live, app, c, model = make_app(tmp_path)
    r = write_now(app, d)
    monkeypatch.setattr(service_mod.ExplainService, "_write", lambda self, *a, **k: ("no_answer", "not_saved"))
    post(app, c, f"/picks/{r['id']}/explanation/rewrite")
    app.state.explainer.work_pass()
    s = section(c.get(f"/picks/{r['id']}").text)
    assert "The rewrite wasn't saved (a problem on the console's side)" in s and "the model" not in s.split("<h2>Why")[1].split("Written by")[0]


def test_x2b_counts_unknown_film_parts(tmp_path):
    from recommender.explainer import store
    d, run, live, app, c, model = make_app(tmp_path)
    write_now(app, d)
    eid = d.conn.execute("SELECT id FROM explanation").fetchone()[0]
    d.conn.execute("UPDATE explanation SET about_status = 'unknown_film', about_text = 'The model has no description of this title.'")
    d.conn.commit()
    flag(app, c, eid, "about")                                         # also marks it shown
    r = store.rates(d.conn, 0)
    assert (r["about_shown"], r["about_flagged"]) == (1, 1)
