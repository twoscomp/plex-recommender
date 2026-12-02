"""T33: the owner-rules pages (M3.3–M3.6, M1.10). Synthetic titles (cycle fixture) only."""

import json
import re

import pytest
from cycle_fixture import fixture_transport, recommended
from fastapi.testclient import TestClient
from test_replay import cfg as rcfg, recorded_run
from test_web import BASE, HOST, _secrets

from recommender.clients.base import ApiError
from recommender.clients.tmdb import ConsoleCacheView, Tmdb
from recommender.console.main import build
from recommender.rules import active_rules, all_rules


@pytest.fixture
def env(tmp_path):
    d, run, live = recorded_run(tmp_path)                       # a snapshot and a live run with LLM suggestions
    c = rcfg()
    c.data_dir = tmp_path
    c.console.allowed_hosts = [HOST, "localhost"]
    app = build(c, _secrets(), d)[0]
    app.state.tmdb = Tmdb("secret-key", ConsoleCacheView(d), transport=fixture_transport([]), retries=0)
    d.conn.execute("UPDATE run SET summary = '{}' WHERE id = ?", (run,))
    d.conn.commit()
    return d, run, live, app, TestClient(app, base_url=BASE)


def kids_known(d, keys=()):
    """The latest snapshot read the Plex labels (pins fail closed without them)."""
    rid = d.conn.execute("SELECT MAX(run_id) FROM snapshot").fetchone()[0]
    snap = d.load_snapshot(rid)
    snap["kids"] = {"keys": [list(k) for k in keys], "unresolved": 0}
    d.conn.execute("UPDATE snapshot SET body = ? WHERE run_id = ?", (json.dumps(snap), rid))
    d.conn.commit()


def post(app, client, path, **data):
    return client.post(path, headers={"Origin": BASE}, data={"csrf_token": app.state.csrf.issue(), **data},
                       follow_redirects=False)


def runner_up(live):
    movie = next(r for r in live if r.lane == "movie")
    picked = {p.c.key for p in movie.picks}
    return next(s.c for s in movie.ranked if s.c.key not in picked)


def test_title_search_then_preview_then_save(env):
    d, run, live, app, client = env
    t = runner_up(live)
    page = client.get(f"/rules?kind=block&media_type=movie&q={t.title}").text
    assert t.title in page and f'value="{t.tmdb_id}"' in page        # chosen from TMDB results, never typed
    pv = post(app, client, "/rules/preview", kind="block", media_type="movie", tmdb_id=str(t.tmdb_id), note="not for us")
    assert pv.status_code == 200 and "Rule preview" in pv.text and "With the rule" in pv.text
    assert "the next run would pick on the latest data" in pv.text and "Save the rule" in pv.text
    assert d.conn.execute("SELECT COUNT(*) FROM run WHERE kind = 'preview'").fetchone()[0] == 1
    r = post(app, client, "/rules/save", kind="block", media_type="movie", tmdb_id=str(t.tmdb_id), genre_id="",
             lane="", note="not for us")
    assert r.status_code == 303 and "done=saved" in r.headers["location"]
    (rule,) = active_rules(d.conn)
    assert (rule.kind, rule.tmdb_id, rule.title, rule.note) == ("block", t.tmdb_id, t.title, "not for us")
    assert "Block: " + t.title in client.get("/rules").text


def test_genre_rule_preview_and_save(env):
    d, run, live, app, client = env
    assert "Choose a genre" in client.get("/rules?kind=seed_genre").text
    pv = post(app, client, "/rules/preview", kind="seed_genre", genre_id="27")
    assert "Genre exclusion: Horror" in pv.text
    assert "done=saved" in post(app, client, "/rules/save", kind="seed_genre", genre_id="27", media_type="",
                                tmdb_id="", lane="", note="").headers["location"]
    assert active_rules(d.conn)[0].genre_id == 27


@pytest.mark.parametrize("fields, words", [
    ({"kind": "pin", "media_type": "movie", "tmdb_id": "PICK"}, "already recommended before"),
    ({"kind": "block", "media_type": "movie", "tmdb_id": "abc"}, "choose the title from the search results"),
    ({"kind": "seed_genre", "genre_id": "x"}, "unknown genre"),
    ({"kind": "block", "media_type": "movie", "tmdb_id": "99999999"}, "TMDB doesn&#39;t know this title"),
    ({"kind": "mute"}, "unknown rule type"),
])
def test_validation_errors_shown(env, fields, words):
    d, run, live, app, client = env
    if fields.get("tmdb_id") == "PICK":                        # a title picked in an earlier live run
        kids_known(d)
        t = runner_up(live)
        d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                       " added_at, status) VALUES (?, 'movie', 'movie', ?, 'x', 0.5, '[]', '{}', 0, 'added')", (run, t.tmdb_id))
        d.conn.commit()
        fields = {**fields, "tmdb_id": str(t.tmdb_id)}
    r = post(app, client, "/rules/preview", **fields)
    assert r.status_code == 200 and words in r.text and "Save the rule" not in r.text
    assert all_rules(d.conn) == []


def test_tmdb_unreachable_is_a_message_not_a_500(env):
    d, run, live, app, client = env

    class Down:
        def details(self, *a):
            raise ApiError("GET https://api.themoviedb.org/3/movie/1?api_key=SECRET failed", status=503)

        def search(self, *a, **k):
            raise ApiError("GET https://api.themoviedb.org/3/search?api_key=SECRET failed", status=503)
    app.state.tmdb = Down()
    r = post(app, client, "/rules/preview", kind="block", media_type="movie", tmdb_id="1001")
    assert r.status_code == 200 and "TMDB is unreachable" in r.text and "SECRET" not in r.text
    page = client.get("/rules?kind=block&q=x").text
    assert "TMDB is unreachable" in page and "SECRET" not in page


def test_remove_one_action_history_kept(env):
    d, run, live, app, client = env
    post(app, client, "/rules/save", kind="seed_genre", genre_id="27", media_type="", tmdb_id="", lane="", note="")
    rid = all_rules(d.conn)[0].id
    r = post(app, client, f"/rules/{rid}/remove")
    assert "done=removed" in r.headers["location"] and active_rules(d.conn) == []
    page = client.get("/rules").text
    assert "History" in page and "Genre exclusion: Horror" in page and "removed" in page
    assert "done=not_found" in post(app, client, f"/rules/{rid}/remove").headers["location"]


def test_kids_rule_not_deletable(env):
    d, run, live, app, client = env
    page = client.get("/rules").text
    assert "Standing rule:" in page and "can't be removed" in page
    assert "done=not_found" in post(app, client, "/rules/999/remove").headers["location"]


def test_affected_run_shown(env):
    d, run, live, app, client = env
    post(app, client, "/rules/save", kind="seed_genre", genre_id="27", media_type="", tmdb_id="", lane="", note="")
    rid = all_rules(d.conn)[0].id
    d.conn.execute("INSERT INTO run_rule (run_id, rule_id, effect, detail) VALUES (?, ?, 'changed_outcome', '{}')", (run, rid))
    d.conn.commit()
    page = client.get("/rules").text
    assert "1 live run" in page and f'href="/runs/{run}"' in page


def test_writes_need_csrf_and_busy_is_a_notice(env, monkeypatch):
    import sqlite3
    d, run, live, app, client = env
    assert client.post("/rules/save", headers={"Origin": BASE}, data={"kind": "seed_genre", "genre_id": "27"}).status_code == 403
    monkeypatch.setattr(app.state.store, "write_now", lambda fn, busy_ms=None: (_ for _ in ()).throw(
        sqlite3.OperationalError("database is locked")))
    r = post(app, client, "/rules/save", kind="seed_genre", genre_id="27", media_type="", tmdb_id="", lane="", note="")
    assert "done=busy" in r.headers["location"] and all_rules(d.conn) == []


def test_previews_stay_off_the_home_page_and_explain_says_preview(env):
    from recommender.explain import explain
    d, run, live, app, client = env
    post(app, client, "/rules/preview", kind="seed_genre", genre_id="18")
    pid = d.conn.execute("SELECT id FROM run WHERE kind = 'preview'").fetchone()[0]
    assert f'href="/runs/{pid}"' not in client.get("/").text
    c = d.conn.execute("SELECT media_type, tmdb_id FROM candidate WHERE run_id = ? LIMIT 1", (pid,)).fetchone()
    assert explain(d, run_id=pid, media_type=c[0], tmdb_id=c[1])["run_trigger"] == "none (preview)"


def test_pin_lane_derived_and_shown(env):
    d, run, live, app, client = env
    kids_known(d)
    t = runner_up(live)
    pv = post(app, client, "/rules/preview", kind="pin", media_type="movie", tmdb_id=str(t.tmdb_id))
    assert "Pin: " in pv.text and "(Movies)" in pv.text and 'name="lane" value="movie"' in pv.text



def test_pin_refused_while_kids_labels_are_unknown(env):
    d, run, live, app, client = env
    pv = post(app, client, "/rules/preview", kind="pin", media_type="movie", tmdb_id=str(runner_up(live).tmdb_id))
    assert "kids labels are unknown" in pv.text and "Save the rule" not in pv.text


# --- T33 tester pass ------------------------------------------------------------------------------------

def lane_runner_up(live, lane):
    res = next(r for r in live if r.lane == lane)
    picked = {p.c.key for p in res.picks}
    return next(s.c for s in res.ranked if s.c.key not in picked)


@pytest.mark.parametrize("kind", ["block", "seed_title"])
def test_tv_title_search_preview_save(env, kind):
    d, run, live, app, client = env
    t = lane_runner_up(live, "tv")
    page = client.get(f"/rules?kind={kind}&media_type=tv&q={t.title}").text
    assert t.title in page and f'value="{t.tmdb_id}"' in page and 'value="tv"' in page
    pv = post(app, client, "/rules/preview", kind=kind, media_type="tv", tmdb_id=str(t.tmdb_id))
    assert pv.status_code == 200 and "Save the rule" in pv.text
    r = post(app, client, "/rules/save", kind=kind, media_type="tv", tmdb_id=str(t.tmdb_id), genre_id="", lane="", note="")
    assert "done=saved" in r.headers["location"]
    (rule,) = active_rules(d.conn)
    assert (rule.kind, rule.media_type, rule.tmdb_id) == (kind, "tv", t.tmdb_id)
    assert "(show)" in client.get("/rules").text


def test_seed_title_movie_save(env):
    d, run, live, app, client = env
    t = runner_up(live)
    r = post(app, client, "/rules/save", kind="seed_title", media_type="movie", tmdb_id=str(t.tmdb_id))
    assert "done=saved" in r.headers["location"] and active_rules(d.conn)[0].kind == "seed_title"


def test_pin_tv_lane_derived_then_saved(env):
    d, run, live, app, client = env
    kids_known(d)
    t = lane_runner_up(live, "tv")
    pv = post(app, client, "/rules/preview", kind="pin", media_type="tv", tmdb_id=str(t.tmdb_id))
    assert pv.status_code == 200
    if "Save the rule" not in pv.text:                   # a refusal is shown as a message, not a 500
        assert "can't be saved" in pv.text
        pytest.skip("synthetic show not pinnable: " + pv.text[pv.text.find("can't be saved"):][:120])
    assert 'name="lane" value="tv"' in pv.text or 'name="lane" value="anime_tv"' in pv.text
    lane = "anime_tv" if 'name="lane" value="anime_tv"' in pv.text else "tv"
    r = post(app, client, "/rules/save", kind="pin", media_type="tv", tmdb_id=str(t.tmdb_id), lane=lane)
    assert "done=saved" in r.headers["location"] and active_rules(d.conn)[0].lane == lane


def test_pin_save_lane_derived_when_form_lane_empty(env):
    d, run, live, app, client = env
    kids_known(d)
    t = runner_up(live)
    r = post(app, client, "/rules/save", kind="pin", media_type="movie", tmdb_id=str(t.tmdb_id), lane="")
    assert "done=saved" in r.headers["location"] and active_rules(d.conn)[0].lane == "movie"


def test_pin_wrong_lane_refused_as_message(env):
    d, run, live, app, client = env
    kids_known(d)
    t = runner_up(live)
    r = post(app, client, "/rules/save", kind="pin", media_type="movie", tmdb_id=str(t.tmdb_id), lane="anime_movie")
    assert r.status_code == 200 and "belongs in" in r.text and all_rules(d.conn) == []


def test_save_revalidates_after_another_save(env):
    """Preview passes, someone else saves the same rule, then save is a message (not a 500, not a duplicate)."""
    d, run, live, app, client = env
    t = runner_up(live)
    fields = dict(kind="block", media_type="movie", tmdb_id=str(t.tmdb_id))
    assert "Save the rule" in post(app, client, "/rules/preview", **fields).text
    assert "done=saved" in post(app, client, "/rules/save", **fields).headers["location"]       # the other tab
    r = post(app, client, "/rules/save", **fields)
    assert r.status_code == 200 and "already saved" in r.text and len(all_rules(d.conn)) == 1


def test_save_revalidates_contradiction(env):
    d, run, live, app, client = env
    kids_known(d)
    t = runner_up(live)
    f = dict(media_type="movie", tmdb_id=str(t.tmdb_id))
    assert "Save the rule" in post(app, client, "/rules/preview", kind="pin", **f).text
    post(app, client, "/rules/save", kind="block", **f)
    r = post(app, client, "/rules/save", kind="pin", **f)
    assert r.status_code == 200 and "contradicts" in r.text and [x.kind for x in all_rules(d.conn)] == ["block"]


def test_save_refusals_are_messages(env):
    d, run, live, app, client = env
    for f in ({"kind": "block", "media_type": "movie", "tmdb_id": "99999999"}, {"kind": "block", "media_type": "movie"},
              {"kind": "seed_genre", "genre_id": "999999"}, {"kind": "nope"}):
        r = post(app, client, "/rules/save", **f)
        assert r.status_code == 200 and "can&#39;t be saved" in r.text.replace("can't", "can&#39;t"), f
    assert all_rules(d.conn) == []


@pytest.mark.parametrize("fields", [
    {"kind": "block"}, {"kind": "block", "media_type": "", "tmdb_id": ""},
    {"kind": "block", "media_type": "movie", "tmdb_id": "  "}, {"kind": "block", "media_type": "movie", "tmdb_id": "-5"},
    {"kind": "block", "media_type": "movie", "tmdb_id": "1.5"}, {"kind": "block", "media_type": "movie", "tmdb_id": "1" * 400},
    {"kind": "block", "media_type": "radio", "tmdb_id": "1001"}, {"kind": "seed_genre"},
    {"kind": "seed_genre", "genre_id": ""}, {"kind": "seed_genre", "genre_id": "-1"},
    {"kind": "seed_genre", "genre_id": "9" * 400}, {"kind": "seed_genre", "genre_id": "２７"},
    {"kind": "pin", "media_type": "movie", "tmdb_id": "1001", "lane": "zzz"},
    {"kind": "block", "media_type": "movie", "tmdb_id": "1001", "note": "x" * 5000},
    {"kind": "block", "media_type": "movie", "tmdb_id": "1001", "note": "\x00\x07 bell"},
])
def test_junk_form_fields_never_500(env, fields):
    d, run, live, app, client = env
    for path in ("/rules/preview", "/rules/save"):
        r = post(app, client, path, **fields)
        assert r.status_code in (200, 303), (path, fields, r.status_code)


def test_missing_kind_is_422_not_500(env):
    d, run, live, app, client = env
    r = client.post("/rules/preview", headers={"Origin": BASE}, data={"csrf_token": app.state.csrf.issue()})
    assert r.status_code == 422


def test_search_edge_cases(env):
    d, run, live, app, client = env
    assert "Nothing on TMDB matches that" in client.get("/rules?kind=block&q=zzzz-nothing").text
    for q in ("%00", "%27%3B--", "%F0%9F%98%80", "a" * 5000, "%", "  ", "<b>"):
        assert client.get(f"/rules?kind=block&q={q}").status_code == 200, q
    for mt in ("radio", "", "TV", "movie%00"):
        assert client.get(f"/rules?kind=block&media_type={mt}&q=Film").status_code == 200, mt
    assert client.get("/rules?kind=bogus&media_type=tv").status_code == 200
    assert client.get("/rules?done=<script>alert(1)</script>").status_code == 200
    assert "<script>alert(1)" not in client.get("/rules?done=<script>alert(1)</script>").text


def test_long_query_is_cut_before_tmdb(env):
    d, run, live, app, client = env
    seen = []

    class Spy:
        def search(self, mt, q, **kw):
            seen.append((mt, q))
            return []
    app.state.tmdb = Spy()
    client.get("/rules?kind=block&media_type=radio&q=" + "a" * 5000)
    assert seen == [("movie", "a" * 100)]


def test_search_skips_malformed_results(env):
    d, run, live, app, client = env

    class Odd:
        def search(self, mt, q, **kw):
            return [{"id": "x", "title": "Bad"}, {"id": True}, {"id": 5}, {"id": 6, "name": "Named", "first_air_date": "2019-01-01"}]
    app.state.tmdb = Odd()
    page = client.get("/rules?kind=block&media_type=tv&q=q").text
    assert "Named (2019)" in page and 'value="6"' in page and 'value="5"' in page and "Bad" not in page


def test_no_tmdb_client_is_a_message(env):
    d, run, live, app, client = env
    app.state.tmdb = None
    assert "isn't available" in client.get("/rules?kind=block&q=x").text.replace("&#39;", "'")
    r = post(app, client, "/rules/preview", kind="block", media_type="movie", tmdb_id="1001")
    assert r.status_code == 200 and "Save the rule" not in r.text


def test_genre_preview_without_a_tmdb_client_is_not_a_500(env):
    d, run, live, app, client = env
    app.state.tmdb = None
    r = post(app, client, "/rules/preview", kind="seed_genre", genre_id="27")
    assert r.status_code == 200


def test_save_tmdb_down_saves_nothing(env):
    d, run, live, app, client = env

    class Down:
        def details(self, *a):
            raise ApiError("GET https://x/?api_key=SECRET failed", status=500)
    app.state.tmdb = Down()
    r = post(app, client, "/rules/save", kind="block", media_type="movie", tmdb_id="1001")
    assert r.status_code == 200 and "nothing was saved" in r.text and "SECRET" not in r.text and all_rules(d.conn) == []


def test_preview_lock_second_preview_gets_message(env, monkeypatch):
    import threading
    import recommender.console.views_rules as vr
    import recommender.preview as pvm
    d, run, live, app, client = env
    started, release = threading.Event(), threading.Event()
    real = pvm.preview

    def slow(*a, **k):
        started.set()
        release.wait(10)
        return real(*a, **k)
    monkeypatch.setattr(pvm, "preview", slow)
    monkeypatch.setattr(vr, "PREVIEW_WAIT_S", 0.05)
    out = {}
    th = threading.Thread(target=lambda: out.update(r=post(app, client, "/rules/preview", kind="seed_genre", genre_id="18")))
    th.start()
    assert started.wait(10)
    second = post(app, client, "/rules/preview", kind="seed_genre", genre_id="27")
    release.set()
    th.join(20)
    assert second.status_code == 200 and "Another preview is running" in second.text and "Save the rule" in second.text
    assert out["r"].status_code == 200 and "With the rule" in out["r"].text
    # the lock is released: a later preview works
    monkeypatch.setattr(pvm, "preview", real)
    assert "With the rule" in post(app, client, "/rules/preview", kind="seed_genre", genre_id="27").text


def test_preview_failures_release_lock_and_show_message(env, monkeypatch):
    import recommender.preview as pvm
    d, run, live, app, client = env

    def lookup(*a, **k):
        raise LookupError("no snapshot yet")

    def api(*a, **k):
        raise ApiError("GET https://x/?api_key=SECRET", status=503)
    monkeypatch.setattr(pvm, "preview", lookup)
    r = post(app, client, "/rules/preview", kind="seed_genre", genre_id="27")
    assert r.status_code == 200 and "No preview: no snapshot yet" in r.text and "Save the rule" in r.text
    monkeypatch.setattr(pvm, "preview", api)
    r = post(app, client, "/rules/preview", kind="seed_genre", genre_id="27")
    assert "TMDB is unreachable" in r.text and "SECRET" not in r.text and "Save the rule" in r.text
    monkeypatch.undo()
    assert "With the rule" in post(app, client, "/rules/preview", kind="seed_genre", genre_id="27").text


def test_history_shows_removed_and_used_up(env):
    d, run, live, app, client = env
    for g in ("27", "18"):
        post(app, client, "/rules/save", kind="seed_genre", genre_id=g)
    by = {r.genre_id: r.id for r in all_rules(d.conn)}
    a, b = by[27], by[18]
    post(app, client, f"/rules/{a}/remove")
    d.conn.execute("UPDATE owner_rule SET kind='pin', media_type='movie', tmdb_id=1, genre_id=NULL, lane='movie',"
                   " title='Used Pin', consumed_run_id = ? WHERE id = ?", (run, b))
    d.conn.commit()
    page = client.get("/rules").text
    hist = page[page.index("<h2>History"):]
    assert "Genre exclusion: Horror" in hist and "removed " in hist
    assert "Pin: Used Pin" in hist and f"used up by run {run}" in hist
    assert "Used Pin" not in page[:page.index("<h2>History")]
    assert "done=not_found" in post(app, client, f"/rules/{b}/remove").headers["location"]   # used-up: can't remove
    assert "done=not_found" in post(app, client, f"/rules/{a}/remove").headers["location"]


def test_remove_bounds_and_busy(env, monkeypatch):
    import sqlite3
    d, run, live, app, client = env
    for bad in ("0", "-1", "abc", str(2**63)):
        assert post(app, client, f"/rules/{bad}/remove").status_code == 422, bad
    post(app, client, "/rules/save", kind="seed_genre", genre_id="27")
    rid = all_rules(d.conn)[0].id
    monkeypatch.setattr(app.state.store, "write_now", lambda fn, busy_ms=None: (_ for _ in ()).throw(
        sqlite3.OperationalError("database is locked")))
    assert "done=busy" in post(app, client, f"/rules/{rid}/remove").headers["location"]
    assert len(active_rules(d.conn)) == 1
    monkeypatch.setattr(app.state.store, "write_now", lambda fn, busy_ms=None: (_ for _ in ()).throw(
        sqlite3.OperationalError("disk I/O error")))
    with pytest.raises(sqlite3.OperationalError):             # not a busy error: not hidden as a notice
        post(app, client, f"/rules/{rid}/remove")


def test_busy_notice_text_shown(env):
    d, run, live, app, client = env
    assert "database is busy" in client.get("/rules?done=busy").text
    assert "Saved." in client.get("/rules?done=saved").text
    assert client.get("/rules?done=unknown").status_code == 200


def test_kids_rule_has_no_remove_form(env):
    d, run, live, app, client = env
    page = client.get("/rules").text
    assert page.count("/remove") == 0                           # no owner rules yet: no remove form anywhere
    post(app, client, "/rules/save", kind="seed_genre", genre_id="27")
    page = client.get("/rules").text
    assert page.count('/remove"') == 1 and "Standing rule:" in page


def test_affected_runs_live_only(env):
    d, run, live, app, client = env
    post(app, client, "/rules/save", kind="seed_genre", genre_id="27")
    rid = all_rules(d.conn)[0].id
    dry = d.conn.execute("INSERT INTO run (kind, status, started_at) VALUES ('dry-run', 'ok', 1000)").lastrowid
    pre = d.conn.execute("INSERT INTO run (kind, status, started_at) VALUES ('preview', 'ok', 2000)").lastrowid
    for r in (dry, pre):
        d.conn.execute("INSERT INTO run_rule (run_id, rule_id, effect, detail) VALUES (?, ?, 'changed_outcome', '{}')", (r, rid))
    d.conn.execute("INSERT INTO run_rule (run_id, rule_id, effect, detail) VALUES (?, ?, 'applied_no_change', '{}')", (run, rid))
    d.conn.commit()
    page = client.get("/rules").text
    assert "not yet" in page and not re.search(r"\d+ live run", page) and f'href="/runs/{dry}"' not in page
    d.conn.execute("UPDATE run_rule SET effect = 'changed_outcome' WHERE run_id = ?", (run,))
    d.conn.commit()
    page = client.get("/rules").text
    assert "1 live run" in page and "1 live runs" not in page and f'href="/runs/{run}"' in page
    assert f'href="/runs/{dry}"' not in page and f'href="/runs/{pre}"' not in page


def test_affected_runs_cap_and_plural(env):
    d, run, live, app, client = env
    post(app, client, "/rules/save", kind="seed_genre", genre_id="27")
    rid = all_rules(d.conn)[0].id
    ids = [d.conn.execute("INSERT INTO run (kind, status, started_at) VALUES ('run', 'ok', ?)", (3000 + i,)).lastrowid
           for i in range(7)]
    for r in ids:
        d.conn.execute("INSERT INTO run_rule (run_id, rule_id, effect, detail) VALUES (?, ?, 'changed_outcome', '{}')", (r, rid))
    d.conn.commit()
    page = client.get("/rules").text
    assert "7 live runs" in page and page.count('href="/runs/') >= 5 and f'href="/runs/{ids[0]}"' not in page


ALL_POSTS = ["/rules/preview", "/rules/save", "/rules/1/remove"]


@pytest.mark.parametrize("path", ALL_POSTS)
def test_every_post_needs_csrf_and_same_origin(env, path):
    d, run, live, app, client = env
    body = {"kind": "seed_genre", "genre_id": "27"}
    tok = app.state.csrf.issue()
    assert client.post(path, headers={"Origin": BASE}, data=body).status_code == 403            # no token
    assert client.post(path, headers={"Origin": BASE}, data={**body, "csrf_token": "bad"}).status_code == 403
    assert client.post(path, headers={"Origin": "http://evil.example"}, data={**body, "csrf_token": tok}).status_code == 403
    assert client.post(path, data={**body, "csrf_token": tok}).status_code == 403              # no Origin/Referer
    assert all_rules(d.conn) == []


def test_get_on_post_routes_is_405(env):
    d, run, live, app, client = env
    for p in ALL_POSTS:
        assert client.get(p).status_code == 405


def test_forms_carry_csrf_tokens(env):
    d, run, live, app, client = env
    post(app, client, "/rules/save", kind="seed_genre", genre_id="27")
    page = client.get("/rules").text
    assert page.count('name="csrf_token"') == page.count('method="post"') >= 1
    pv = post(app, client, "/rules/preview", kind="seed_genre", genre_id="18").text
    assert 'action="/rules/save"' in pv and 'name="csrf_token"' in pv
    assert "<form method=\"post\" action=\"/rules/preview\"" in client.get("/rules?kind=seed_genre").text


XSS = "<script>alert(1)</script>"


def test_xss_title_and_note_escaped(env):
    d, run, live, app, client = env
    t = runner_up(live)

    class Evil(Tmdb):
        def search(self, mt, q, **kw):
            return [{"id": t.tmdb_id, "title": XSS, "release_date": '"><img src=x>'}]

        def details(self, mt, tid, *a, **k):
            return {**super().details(mt, tid, *a, **k), "title": XSS}
    real = app.state.tmdb
    app.state.tmdb = Evil("k", real.db, transport=fixture_transport([]), retries=0)
    page = client.get("/rules?kind=block&q=x").text
    assert XSS not in page and "&lt;script&gt;" in page and "<img src=x>" not in page
    note = "<script>note()</script>"
    pv = post(app, client, "/rules/preview", kind="block", media_type="movie", tmdb_id=str(t.tmdb_id), note=note).text
    assert XSS not in pv and note not in pv and "&lt;script&gt;" in pv
    post(app, client, "/rules/save", kind="block", media_type="movie", tmdb_id=str(t.tmdb_id), note=note)
    page = client.get("/rules").text
    assert XSS not in page and note not in page and "&lt;script&gt;" in page
    d.conn.execute("UPDATE owner_rule SET title = ?, note = ?", (XSS, note))
    d.conn.commit()
    page = client.get("/rules").text
    assert XSS not in page and note not in page


def test_preview_prune_loop_registered(env):
    d, run, live, app, client = env
    from recommender.console.main import build
    sup = build(env_cfg(d), _secrets(), d)[1]
    st = sup.states()
    assert "preview_prune" in st and st["preview_prune"].every == 86400


def env_cfg(d):
    c = rcfg()
    c.console.allowed_hosts = [HOST, "localhost"]
    return c


def test_preview_prune_loop_runs_prune(env, monkeypatch):
    import asyncio
    import recommender.preview as pvm
    from recommender.console.main import build
    d, run, live, app, client = env
    calls = []
    monkeypatch.setattr(pvm, "prune_previews", lambda db: calls.append(db) or 0)
    sup = build(env_cfg(d), _secrets(), d)[1]
    assert asyncio.run(sup.run_pass("preview_prune")) is True and calls == [d]


def test_previews_hidden_from_home_but_runs_remain(env):
    d, run, live, app, client = env
    pre = [d.conn.execute("INSERT INTO run (kind, status, started_at) VALUES ('preview', 'ok', ?)", (9e9 + i,)).lastrowid
           for i in range(8)]
    d.conn.commit()
    home = client.get("/").text
    assert all(f'href="/runs/{p}"' not in home for p in pre) and f'href="/runs/{run}"' in home
    assert client.get(f"/runs/{pre[0]}").status_code == 200       # still reachable by id (linked from /rules)


def test_nav_links_rules(env):
    d, run, live, app, client = env
    assert 'href="/rules"' in client.get("/").text



# --- T33 review fixes --------------------------------------------------------------------------------
@pytest.mark.parametrize("bad", ["\u00b2", "9" * 5000, "\uff12\uff17"])
def test_odd_digits_never_500(env, bad):
    d, run, live, app, client = env
    for path in ("/rules/preview", "/rules/save"):
        r = post(app, client, path, kind="block", media_type="movie", tmdb_id=bad, genre_id=bad, lane="", note="")
        assert r.status_code in (200, 303) and all_rules(d.conn) == []


def test_tampered_media_type_makes_no_tmdb_request(env):
    d, run, live, app, client = env
    calls = []

    class Spy:
        def details(self, *a):
            calls.append(a)
            return {}
    app.state.tmdb = Spy()
    for path in ("/rules/preview", "/rules/save"):
        r = post(app, client, path, kind="block", media_type="movie/550/credits", tmdb_id="550", genre_id="", lane="", note="")
        assert r.status_code == 200 and "search results" in r.text
    post(app, client, "/rules/preview", kind="mute", media_type="movie", tmdb_id="550")
    assert calls == []


def test_build_gives_the_rules_pages_a_fail_fast_tmdb_client(tmp_path):
    from recommender.db import DB
    from test_web import _cfg
    app = build(_cfg(tmp_path), _secrets(), DB(tmp_path / "e.db"))[0]
    assert app.state.tmdb.retries == 0 and app.state.tmdb.http.timeout.connect == 5


def test_tmdb_failure_on_preview_is_logged_by_status(env, caplog):
    d, run, live, app, client = env

    class Down:
        def details(self, *a):
            raise ApiError("GET https://api.themoviedb.org/3/movie/1?api_key=SECRET failed", status=401)
    app.state.tmdb = Down()
    post(app, client, "/rules/preview", kind="block", media_type="movie", tmdb_id="1001")
    assert any("status 401" in r.getMessage() for r in caplog.records)
    assert not any("SECRET" in r.getMessage() for r in caplog.records)


def test_saves_and_removes_leave_an_audit_line(env, caplog):
    import logging
    caplog.set_level(logging.INFO)
    d, run, live, app, client = env
    post(app, client, "/rules/save", kind="seed_genre", genre_id="27", media_type="", tmdb_id="", lane="", note="")
    rid = all_rules(d.conn)[0].id
    post(app, client, f"/rules/{rid}/remove")
    msgs = [r.getMessage() for r in caplog.records]
    assert f"rules: owner saved rule {rid} (seed_genre)" in msgs and f"rules: owner removed rule {rid}" in msgs
