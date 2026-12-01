"""T23: the picks list, why page and run page (M1.2–M1.5, M1.10, M6.14)."""

import json
import time

import pytest
from fastapi.testclient import TestClient
from test_replay import recorded_run
from test_web import BASE, _cfg, _secrets

from recommender import cli
from recommender.console.main import build
from recommender.console.views_picks import why_context
from recommender.db import DB


def client_for(tmp_path, d):
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    return app, TestClient(app, base_url=BASE)


def add_rec(d, run, lane, tmdb, title, status, imported_days=None, score=0.5):
    now = time.time()
    return d.conn.execute(
        "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources, reason, features,"
        " added_at, imported_at, status) VALUES (?, ?, ?, ?, ?, 2024, ?, '[\"seed_recs\", \"trending\"]', ?, '{}', ?, ?, ?)",
        (run, lane, "tv" if "tv" in lane else "movie", tmdb, title, score, f"Because {title}", now,
         now - imported_days * 86400 if imported_days is not None else None, status)).lastrowid


def test_filters_library_status(tmp_path):
    d = DB(tmp_path / "engine.db")
    run = d.start_run("run")
    add_rec(d, run, "movie", 1, "Movie Added", "added")
    add_rec(d, run, "movie", 2, "Movie Imported", "imported", imported_days=3)
    add_rec(d, run, "tv", 3, "Show Imported", "imported", imported_days=10)
    add_rec(d, run, "anime_tv", 4, "Anime Converted", "converted", imported_days=40)
    d.conn.commit()
    _, c = client_for(tmp_path, d)
    page = c.get("/picks").text
    assert all(t in page for t in ("Movie Added", "Movie Imported", "Show Imported", "Anime Converted"))
    assert "trending this week" in page and "Because Show Imported" in page
    page = c.get("/picks?lane=tv&status=imported").text
    assert "Show Imported" in page and "Movie Imported" not in page and "Movie Added" not in page
    assert ">10<" in page                                          # days since import
    page = c.get("/picks?lane=movie&status=added").text
    assert "Movie Added" in page and "Movie Imported" not in page
    page = c.get("/picks?lane=nonsense&status=nonsense").text       # unknown filters are ignored, not errors
    assert "Anime Converted" in page


def test_dry_and_preview_marked_not_live(tmp_path):
    d, run, _ = recorded_run(tmp_path, kind="dry-run")
    live_run = d.start_run("run")
    add_rec(d, live_run, "movie", 999999, "A Live One", "added")
    d.conn.commit()
    _, c = client_for(tmp_path, d)
    live = c.get("/picks").text
    assert "A Live One" in live and "dry-run" not in live
    notlive = c.get("/picks?live=0").text
    assert "Not live" in notlive and "dry-run" in notlive and "A Live One" not in notlive
    p = d.conn.execute("SELECT media_type, tmdb_id FROM candidate WHERE run_id = ? AND outcome = 'picked' LIMIT 1",
                       (run,)).fetchone()
    why = c.get(f"/runs/{run}/why/{p[0]}/{p[1]}")
    assert why.status_code == 200 and "Not live" in why.text
    assert "Not live" in c.get(f"/runs/{run}").text


def test_cli_json_equals_console_context(tmp_path, monkeypatch, capsys):
    d, run, _ = recorded_run(tmp_path)
    p = d.conn.execute("SELECT media_type, tmdb_id FROM candidate WHERE run_id = ? AND outcome = 'picked' LIMIT 1",
                       (run,)).fetchone()
    monkeypatch.setattr(cli, "load_config", lambda path: _cfg(tmp_path))
    assert cli.main(["explain", "--run", str(run), "--title-id", f"{p[0]}:{p[1]}", "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    ctx = why_context(d, run_id=run, media_type=p[0], tmdb_id=p[1])
    assert json.loads(json.dumps(ctx["x"])) == printed              # the page renders exactly the CLI's dict


def test_why_page_lists_responders(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    c = d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = 'picked' LIMIT 1", (run,)).fetchone()
    rid = add_rec(d, run, c["lane"], c["tmdb_id"], c["title"], "imported", imported_days=2)
    d.conn.execute("UPDATE recommendation SET media_type = ? WHERE id = ?", (c["media_type"], rid))
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (5, 'Sam', '111', 'seerr')")
    now = time.time()
    for src, did, plex, ans in (("dm", "111", 5, "loved"), ("digest", "222", None, "want")):
        d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, media_type, tmdb_id, discord_user_id, plex_user_id,"
                       " answer, created_at, updated_at) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (src, rid, c["media_type"], c["tmdb_id"], did, plex, ans, now, now))
    d.conn.commit()
    _, client = client_for(tmp_path, d)
    page = client.get(f"/picks/{rid}").text
    assert "<strong>Sam</strong>: loved (dm" in page and "someone (not linked)</strong>: want (digest" in page
    assert "Seed titles" in page and "finished by" in page and "Runners-up" in page
    assert client.get("/picks/987654").status_code == 404


def test_old_pick_shows_gaps_never_blanks(tmp_path):
    d = DB(tmp_path / "engine.db")
    run = d.start_run("run")
    rid = add_rec(d, run, "movie", 7, "Old Pick", "imported", imported_days=5)
    d.conn.commit()
    _, c = client_for(tmp_path, d)
    page = c.get(f"/picks/{rid}").text
    assert "seed weights not recorded for this run" in page and "What isn't recorded" in page
    assert "None" not in page
    run_page = c.get(f"/runs/{run}").text
    assert "Old Pick" in run_page and "recorded before lineage" in run_page


def test_run_page_never_shows_the_raw_config_and_joins_what_was_added(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    cfg = json.loads(d.conn.execute("SELECT config FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])
    cfg.setdefault("discord", {})["dm_allowlist"] = [424242424242]
    d.conn.execute("UPDATE run_input SET config = ? WHERE run_id = ?", (json.dumps(cfg), run))
    picked = d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = 'picked' ORDER BY lane, pick_rank",
                            (run,)).fetchall()
    rid = add_rec(d, run, picked[0]["lane"], picked[0]["tmdb_id"], picked[0]["title"], "imported", imported_days=1)
    d.conn.execute("UPDATE recommendation SET media_type = ? WHERE id = ?", (picked[0]["media_type"], rid))
    d.conn.commit()
    _, c = client_for(tmp_path, d)
    page = c.get(f"/runs/{run}").text
    assert "424242424242" not in page and "dm_allowlist" not in page and "allowlist" not in page
    assert f'href="/picks/{rid}"' in page and "imported" in page
    assert "not added (see the run report)" in page                 # picked by the cycle, but no add recorded
    assert c.get("/runs/999999").status_code == 404


def test_only_allowed_post_routes(tmp_path):
    """M1.10: the console changes only owner rules, the identity map and the feedback switch."""
    allowed = ("/rules", "/identity", "/feedback-switch")
    app, _ = client_for(tmp_path, DB(tmp_path / "engine.db"))
    for route in app.routes:
        methods = getattr(route, "methods", set()) or set()
        if methods - {"GET", "HEAD"}:
            assert route.path.startswith(allowed), (route.path, methods)


def test_pages_are_usable_at_phone_width(tmp_path):
    d = DB(tmp_path / "engine.db")
    run = d.start_run("run")
    add_rec(d, run, "movie", 1, "M", "added")
    d.conn.commit()
    _, c = client_for(tmp_path, d)
    page = c.get("/picks").text
    assert 'name="viewport" content="width=device-width' in page and 'class="scroll"' in page
    css = c.get("/static/console.css").text
    assert "@media (max-width: 600px)" in css and "overflow-x: auto" in css


# ---- tester additions (T23 first pass) ----

def _picked(d, run, n=0):
    return d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = 'picked' ORDER BY lane, pick_rank",
                          (run,)).fetchall()[n]


def test_titles_reasons_and_viewer_names_are_html_escaped(tmp_path):
    d = DB(tmp_path / "engine.db")
    run = d.start_run("run")
    rid = add_rec(d, run, "movie", 7, "<script>alert(1)</script>", "added")
    d.conn.execute("UPDATE recommendation SET reason = '<img src=x onerror=boom>' WHERE id = ?", (rid,))
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (5, '<b>Eve</b>', '1', 'seerr')")
    now = time.time()
    d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, media_type, tmdb_id, discord_user_id, plex_user_id,"
                   " answer, created_at, updated_at) VALUES ('dm', 1, ?, 'movie', 7, '1', 5, 'loved', ?, ?)", (rid, now, now))
    d.conn.commit()
    _, c = client_for(tmp_path, d)
    for url in ("/picks", f"/picks/{rid}", f"/runs/{run}"):
        page = c.get(url).text
        assert "<script>alert" not in page and "<img src=x" not in page and "<b>Eve" not in page, url
    assert "&lt;script&gt;" in c.get("/picks").text
    assert "&lt;b&gt;Eve&lt;/b&gt;" in c.get(f"/picks/{rid}").text


def test_why_page_renders_every_explain_key(tmp_path):
    """No field of the contract may be silently dropped by the template (T14 note)."""
    from recommender.explain import KEYS
    d, run, _ = recorded_run(tmp_path)
    p = _picked(d, run)
    ctx = why_context(d, run_id=run, media_type=p["media_type"], tmdb_id=p["tmdb_id"])
    assert tuple(ctx["x"]) == KEYS and all(v is not None and v != "" for k, v in ctx["x"].items() if k != "rec_id")
    src = (__import__("pathlib").Path(__file__).parent.parent / "src/recommender/console/templates/picks_why.html").read_text()
    # lane/media_type/tmdb_id/rec_id/lineage are shown via the library label, URL and the run page
    shown_elsewhere = {"lane", "media_type", "tmdb_id", "rec_id", "lineage"}
    missing = [k for k in KEYS if k not in shown_elsewhere and f"x.{k}" not in src]
    assert not missing, f"template never renders: {missing}"


def test_why_page_for_dropped_and_ranked_candidates(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    _, c = client_for(tmp_path, d)
    seen = set()
    for r in d.conn.execute("SELECT media_type, tmdb_id, outcome, title FROM candidate WHERE run_id = ?"
                            " AND outcome != 'picked'", (run,)).fetchall():
        if r["outcome"] in seen:
            continue
        seen.add(r["outcome"])
        resp = c.get(f"/runs/{run}/why/{r['media_type']}/{r['tmdb_id']}")
        assert resp.status_code == 200 and "None" not in resp.text, r["outcome"]
        assert "Not live" not in resp.text
    assert seen, "fixture has no non-picked candidate"
    assert c.get(f"/runs/{run}/why/movie/123456789").status_code in (200, 404)   # unknown title: no 500
    assert c.get(f"/runs/{run}/why/book/1").status_code == 404


def test_preview_run_is_not_live(tmp_path):
    d, run, _ = recorded_run(tmp_path, kind="preview")
    _, c = client_for(tmp_path, d)
    assert "preview" in c.get("/picks?live=0").text and "No picks" not in c.get("/picks?live=0").text
    page = c.get(f"/runs/{run}").text
    assert "Not live" in page and "not live" in page and "not added (see the run report)" not in page
    p = _picked(d, run)
    assert "Not live" in c.get(f"/runs/{run}/why/{p['media_type']}/{p['tmdb_id']}").text
    assert "Not live" not in c.get("/picks").text and "No picks" in c.get("/picks").text


def test_filters_combine_with_live_zero(tmp_path):
    d, run, _ = recorded_run(tmp_path, kind="dry-run")
    lanes = {r["lane"] for r in d.conn.execute(
        "SELECT lane FROM candidate WHERE run_id = ? AND outcome = 'picked'", (run,))}
    _, c = client_for(tmp_path, d)
    lane = sorted(lanes)[0]
    titles = {r["title"]: r["lane"] for r in d.conn.execute(
        "SELECT title, lane FROM candidate WHERE run_id = ? AND outcome = 'picked'", (run,))}
    page = c.get(f"/picks?live=0&lane={lane}").text
    for t, ln in titles.items():
        assert (t.replace("&", "&amp;") in page or t in page) == (ln == lane) or "'" in t, (t, ln)
    # a status filter is meaningless for non-live picks and must not hide them
    assert "not live" in c.get("/picks?live=0&status=imported").text
    assert "No picks" not in c.get("/picks?live=0&status=imported").text


def test_every_pick_reachable_through_paging(tmp_path):
    from recommender.console.views_picks import PAGE, picks_context
    d = DB(tmp_path / "engine.db")
    run = d.start_run("run")
    for i in range(PAGE + 5):
        add_rec(d, run, "movie", i + 1, f"T{i}", "added")
    d.conn.commit()
    first = picks_context(d, now=time.time())
    second = picks_context(d, now=time.time(), page=2)
    assert len(first["rows"]) == PAGE and first["more"] and len(second["rows"]) == 5 and not second["more"]
    assert {r["title"] for r in first["rows"]} | {r["title"] for r in second["rows"]} == {f"T{i}" for i in range(PAGE + 5)}
    _, c = client_for(tmp_path, d)
    assert "page=2" in c.get("/picks").text and "Older" in c.get("/picks").text
    assert "Newer" in c.get("/picks?page=2").text
    d2 = DB(tmp_path / "small.db")
    add_rec(d2, d2.start_run("run"), "movie", 1, "Only", "added")
    d2.conn.commit()
    assert not picks_context(d2, now=time.time())["more"]


def test_run_page_shows_digest_followup_without_discord_ids(tmp_path):
    d = DB(tmp_path / "engine.db")
    run = d.start_run("run")
    d.conn.execute("INSERT INTO run_followup (run_id, kind, status, detail, at) VALUES (?, 'digest', 'posted',"
                   " 'message 1180000000000000000', ?)", (run, time.time()))
    other = d.start_run("run")
    d.conn.execute("INSERT INTO run_followup (run_id, kind, status, detail, at) VALUES (?, 'digest', 'failed',"
                   " 'post refused (Forbidden 403); retried hourly', ?)", (other, time.time()))
    d.conn.commit()
    _, c = client_for(tmp_path, d)
    page = c.get(f"/runs/{run}").text
    assert "posted" in page and "1180000000000000000" not in page   # the message id stays off the page
    assert "post refused (Forbidden 403)" in c.get(f"/runs/{other}").text


def test_head_requests_work_and_posts_are_refused(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    _, c = client_for(tmp_path, d)
    for url in ("/picks", f"/runs/{run}"):
        assert c.head(url).status_code < 500                        # never a crash
    assert c.post("/picks").status_code in (403, 404, 405)
    assert c.post(f"/runs/{run}").status_code in (403, 404, 405)


def test_run_page_shows_only_the_settings_hash_prefix(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    h = d.conn.execute("SELECT config_hash FROM run_input WHERE run_id = ?", (run,)).fetchone()[0]
    _, c = client_for(tmp_path, d)
    page = c.get(f"/runs/{run}").text
    assert h[:12] in page and h[:13] not in page



# --- T23 review fixes -----------------------------------------------------------------------------
def test_backfilled_run_lists_every_added_title(tmp_path):
    """A backfill pick it couldn't reproduce has no candidate row, but it was added: it's listed."""
    d, run, _ = recorded_run(tmp_path)
    picked = d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = 'picked' LIMIT 1", (run,)).fetchone()
    rid = add_rec(d, run, picked["lane"], 123456789, "Unreproduced Pick", "imported", imported_days=3)
    d.conn.commit()
    _, c = client_for(tmp_path, d)
    page = c.get(f"/runs/{run}").text
    assert "Unreproduced Pick" in page and f'href="/picks/{rid}"' in page and picked["title"] in page


def test_title_picked_in_two_lanes_is_added_in_one(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    c0 = d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = 'picked' AND lane = 'movie' LIMIT 1",
                        (run,)).fetchone()
    d.conn.execute("INSERT INTO candidate (run_id, lane, media_type, tmdb_id, title, outcome, pick_rank) VALUES"
                   " (?, 'anime_movie', 'movie', ?, ?, 'picked', 9)", (run, c0["tmdb_id"], c0["title"]))
    rid = add_rec(d, run, "movie", c0["tmdb_id"], c0["title"], "imported", imported_days=1)
    d.conn.commit()
    _, c = client_for(tmp_path, d)
    page = c.get(f"/runs/{run}").text
    assert page.count(f'href="/picks/{rid}"') == 1 and "not added (see the run report)" in page


def test_unknown_title_in_a_run_is_404(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    _, c = client_for(tmp_path, d)
    assert c.get(f"/runs/{run}/why/movie/1").status_code == 404
    assert c.get("/picks/99999999999999999999").status_code == 422          # out of range: not a 500
    assert c.get("/picks?page=20000000000000000").status_code == 422
    assert c.get("/picks?page=0").status_code == 422


def _assert_every_key_shown(page, x):
    """Every explain.KEYS value (or message string) appears on the page."""
    import html
    text = html.unescape(page)
    for key in ("title", "reason", "run_kind", "run_trigger", "run_started", "lineage", "outcome"):
        assert str(x[key]) in text, key
    for key in ("year", "score", "rank", "pick", "features", "sources", "seeds", "runners_up", "added", "feedback",
                "rules", "multipliers", "main_genre", "genres", "other_lanes", "drop_reason"):
        v = x[key]
        if isinstance(v, str):
            if key == "drop_reason" and v == "not dropped":
                continue
            assert v in text, (key, v)
    for g in x["gaps"]:
        assert g in text, g


def test_why_page_shows_every_key_for_an_old_pick(tmp_path):
    from recommender.explain import explain
    d = DB(tmp_path / "engine.db")
    run = d.start_run("run")
    rid = d.conn.execute(
        "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources, reason, features,"
        " added_at, status) VALUES (?, 'movie', 'movie', 5, 'Yearless', NULL, 0.5, '[]', NULL, '{}', ?, 'added')",
        (run, time.time())).lastrowid
    d.conn.commit()
    _, c = client_for(tmp_path, d)
    x = explain(d, rec_id=rid)
    assert x["year"] == "year unknown" and x["pick"].startswith("picked; pick order")
    _assert_every_key_shown(c.get(f"/picks/{rid}").text, x)


def test_why_page_shows_every_key_for_a_ranked_title_in_two_lanes(tmp_path):
    from recommender.explain import explain
    d, run, _ = recorded_run(tmp_path)
    r = d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = 'ranked' LIMIT 1", (run,)).fetchone()
    d.conn.execute("INSERT INTO candidate (run_id, lane, media_type, tmdb_id, title, outcome, drop_reason) VALUES"
                   " (?, 'zz_lane', ?, ?, ?, 'dropped', 'filtered')", (run, r["media_type"], r["tmdb_id"], r["title"]))
    d.conn.commit()
    _, c = client_for(tmp_path, d)
    x = explain(d, run_id=run, media_type=r["media_type"], tmdb_id=r["tmdb_id"])
    assert x["pick"].startswith("not picked: ranked") and x["other_lanes"] == ["zz_lane"]
    page = c.get(f"/runs/{run}/why/{r['media_type']}/{r['tmdb_id']}").text
    _assert_every_key_shown(page, x)
    assert "zz_lane" in page


def test_preview_runs_are_marked_not_live(tmp_path):
    d, run, _ = recorded_run(tmp_path, kind="dry-run")
    d.conn.execute("UPDATE run SET kind = 'preview' WHERE id = ?", (run,))
    d.conn.commit()
    _, c = client_for(tmp_path, d)
    assert "preview" in c.get("/picks?live=0").text
    p = d.conn.execute("SELECT media_type, tmdb_id FROM candidate WHERE run_id = ? AND outcome = 'picked' LIMIT 1", (run,)).fetchone()
    assert "Not live" in c.get(f"/runs/{run}/why/{p[0]}/{p[1]}").text and "Not live" in c.get(f"/runs/{run}").text



def test_paging_order_is_total_even_with_equal_scores(tmp_path):
    """Equal scores in one run and lane: the order still has a unique final key, so no pick is lost
    or shown twice across pages."""
    from recommender.console.views_picks import PAGE, picks_context
    d = DB(tmp_path / "engine.db")
    run = d.start_run("run")
    for i in range(PAGE + 20):
        add_rec(d, run, "movie", i + 1, f"T{i}", "added", score=0.5)   # all equal
    d.conn.commit()
    seen = [r["title"] for p in (1, 2) for r in picks_context(d, now=time.time(), page=p)["rows"]]
    assert len(seen) == len(set(seen)) == PAGE + 20
