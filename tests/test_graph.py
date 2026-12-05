"""T24: the lineage graph (M1.6, M2.5) as Cytoscape JSON, and its page (vendored JS, no CDN)."""

import re
import time

from fastapi.testclient import TestClient
from test_replay import recorded_run
from test_web import BASE, _cfg, _secrets

from recommender.console import graph as gr
from recommender.console.main import build
from recommender.db import DB


def with_recs(d, run):
    """Record every picked candidate of the run as added (as act.add_picks would)."""
    ids = []
    for c in d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = 'picked' ORDER BY lane, pick_rank",
                            (run,)).fetchall():
        ids.append(d.conn.execute(
            "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources, reason,"
            " features, added_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, '[]', '', '{}', ?, 'imported')",
            (run, c["lane"], c["media_type"], c["tmdb_id"], c["title"], c["year"], c["score"] or 0.5, time.time())).lastrowid)
    d.conn.commit()
    return ids


def kinds(g, what):
    return [x["data"] for x in g[what]]


def client(tmp_path, d):
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    return TestClient(app, base_url=BASE)


def test_pick_ego_graph_nodes_edges(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    recs = with_recs(d, run)
    rid = next(r for r in recs if d.conn.execute(
        "SELECT 1 FROM candidate_seed cs JOIN recommendation rec ON rec.tmdb_id = cs.cand_tmdb_id AND rec.lane = cs.lane"
        " WHERE rec.id = ? AND cs.run_id = ?", (r, run)).fetchone())
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (5, 'Sam', '111', 'seerr')")
    now = time.time()
    d.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, rec_id, state)"
                   " SELECT 5, media_type, tmdb_id, 0, ?, id, 'new' FROM recommendation WHERE id = ?", (now, rid))
    for did, plex, ans in (("111", 5, "loved"), ("222", None, "want")):
        d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, plex_user_id, answer, created_at,"
                       " updated_at) VALUES ('dm', 1, ?, ?, ?, ?, ?, ?)", (rid, did, plex, ans, now, now))
    d.conn.commit()
    g = gr.pick_graph(d, rid)
    nodes = {n["id"]: n for n in kinds(g, "nodes")}
    edges = kinds(g, "edges")
    pick = f"p:{rid}"
    assert nodes[pick]["kind"] == "pick" and nodes[pick]["href"] == f"/picks/{rid}"
    seeds = [e for e in edges if e["kind"] == "led_to" and e["target"] == pick]
    assert 1 <= len(seeds) <= gr.MAX_SEEDS and all(nodes[e["source"]]["kind"] == "seed" for e in seeds)
    assert any(e["kind"] == "finished" and nodes[e["source"]]["kind"] == "viewer" and e["target"] == seeds[0]["source"]
               for e in edges)                                       # viewers who finished the top seed
    assert any(e["kind"] == "outcome" and nodes[e["target"]]["label"] == "imported" for e in edges)
    label = {n["id"]: n["label"] for n in nodes.values()}
    watchers = [label[e["source"]] for e in edges if e["kind"] == "finished" and e["target"] == pick]
    assert watchers == ["Sam"]                                       # Sam (plex 5) finished the pick
    answered = {(label[e["source"]], e["answer"]) for e in edges if e["kind"] == "answered"}
    assert answered == {("Sam", "loved"), (gr.ANON, "want")}
    assert all(not v["id"][2:].isdigit() or int(v["id"][2:]) < 100 for v in nodes.values() if v["kind"] == "viewer")
    assert g["view"] == "pick" and g["focus"] == pick and not g["truncated"]


def test_feeds_edge_pick_to_later_seed(tmp_path):
    """M2.5: a pick that later became a seed links to the later picks it led to."""
    d, run, _ = recorded_run(tmp_path)
    rid = with_recs(d, run)[0]
    rec = d.conn.execute("SELECT * FROM recommendation WHERE id = ?", (rid,)).fetchone()
    run2 = d.start_run("run")
    d.conn.execute("INSERT INTO seed (run_id, lane, media_type, tmdb_id, title, rank) VALUES (?, ?, ?, ?, ?, 1)",
                   (run2, rec["lane"], rec["media_type"], rec["tmdb_id"], rec["title"]))
    d.conn.execute("INSERT INTO candidate_seed VALUES (?, ?, ?, 777001, ?, 'forward', 0.2)",
                   (run2, rec["lane"], rec["media_type"], rec["tmdb_id"]))
    later = d.conn.execute(
        "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources, reason, features,"
        " added_at, status) VALUES (?, ?, ?, 777001, 'The Later Pick', 2025, 0.6, '[]', '', '{}', ?, 'added')",
        (run2, rec["lane"], rec["media_type"], time.time())).lastrowid
    d.conn.commit()
    g = gr.pick_graph(d, rid)
    feeds = [e for e in kinds(g, "edges") if e["kind"] == "feeds"]
    assert [(e["source"], e["target"]) for e in feeds] == [(f"p:{rid}", f"p:{later}")]
    assert any(n["id"] == f"p:{later}" and n["label"].startswith("The Later Pick") for n in kinds(g, "nodes"))
    assert not [e for e in kinds(gr.pick_graph(d, later), "edges") if e["kind"] == "feeds"]   # no feeds backwards


def test_default_view_size_cap(tmp_path):
    """Today's scale (7 picks, top 3 seeds each) is readable untrimmed; a huge graph is trimmed to MAX_NODES."""
    d, run, _ = recorded_run(tmp_path)
    with_recs(d, run)
    week = gr.week_graph(d, run)
    picks = [n for n in kinds(week, "nodes") if n["kind"] == "pick"]
    per_pick = {}
    for e in kinds(week, "edges"):
        if e["kind"] == "led_to":
            per_pick[e["target"]] = per_pick.get(e["target"], 0) + 1
    assert len(picks) == 7 and max(per_pick.values()) <= gr.WEEK_SEEDS and not week["truncated"]
    assert len(week["nodes"]) <= gr.MAX_NODES
    big = DB(tmp_path / "big.db")                                   # 40 picks × 3 seeds × 4 viewers each: too many
    r = big.start_run("run")
    for p in range(40):
        big.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                         " added_at, status) VALUES (?, 'movie', 'movie', ?, ?, 0.5, '[]', '{}', 0, 'added')", (r, 1000 + p, f"P{p}"))
        for s in range(3):
            sid = 5000 + p * 10 + s
            big.conn.execute("INSERT INTO candidate_seed VALUES (?, 'movie', 'movie', ?, ?, 'forward', ?)",
                             (r, 1000 + p, sid, 0.01 * (s + 1)))
            big.conn.execute("INSERT INTO seed (run_id, lane, media_type, tmdb_id, title, rank) VALUES (?, 'movie', 'movie', ?, ?, 1)",
                             (r, sid, f"S{sid}"))
            for v in range(4):
                big.conn.execute("INSERT INTO seed_user (run_id, lane, media_type, tmdb_id, user_name, finished)"
                                 " VALUES (?, 'movie', 'movie', ?, ?, 1)", (r, sid, f"viewer{p}-{s}-{v}"))
    big.conn.commit()
    g = gr.week_graph(big, r)
    assert g["truncated"] and len(g["nodes"]) <= gr.MAX_NODES
    assert len([n for n in kinds(g, "nodes") if n["kind"] == "pick"]) == 40          # picks are never trimmed
    linked = {x for e in kinds(g, "edges") for x in (e["source"], e["target"])}
    assert all(n["id"] in linked for n in kinds(g, "nodes") if n["kind"] == "viewer")   # no orphan viewers


def test_widen_to_week(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    recs = with_recs(d, run)
    c = client(tmp_path, d)
    one = c.get(f"/api/graph?rec={recs[0]}").json()
    week = c.get(f"/api/graph?rec={recs[0]}&widen=week").json()
    assert one["view"] == "pick" and len([n for n in one["nodes"] if n["data"]["kind"] == "pick"]) >= 1
    assert week["view"] == "week" and [r["run_id"] for r in week["runs"]] == [run] and week["focus"] == f"p:{recs[0]}"
    assert {f"p:{r}" for r in recs} <= {n["data"]["id"] for n in week["nodes"]}
    assert c.get(f"/api/graph?run={run}").json()["view"] == "week"
    page = c.get(f"/graph?rec={recs[0]}").text
    assert f"/graph?rec={recs[0]}&amp;widen=week" in page or f"/graph?rec={recs[0]}&widen=week" in page


def test_graph_errors(tmp_path):
    d = DB(tmp_path / "engine.db")
    c = client(tmp_path, d)
    assert c.get("/api/graph").status_code == 400
    assert c.get("/api/graph?rec=99").status_code == 404 and c.get("/api/graph?run=99").status_code == 404
    assert c.get("/graph?rec=99").status_code == 404
    assert c.get("/api/graph?rec=99999999999999999999").status_code == 422


def test_nothing_loads_from_a_cdn(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    recs = with_recs(d, run)
    c = client(tmp_path, d)
    page = c.get(f"/graph?rec={recs[0]}").text
    srcs = re.findall(r'<script[^>]+src="([^"]+)"', page)
    assert srcs and all(s.startswith("/static/") for s in srcs), srcs
    assert "//" not in "".join(srcs) and "cdn" not in page.lower()
    for f in ("vendor/cytoscape.min.js", "vendor/dagre.min.js", "vendor/cytoscape-dagre.js", "vendor/htmx.min.js",
              "graph.js", "vendor/LICENSE.cytoscape", "vendor/LICENSE.htmx", "vendor/VERSIONS"):
        assert c.get(f"/static/{f}").status_code == 200, f
    js = c.get("/static/graph.js").text
    assert "http" not in js                                          # no remote fetches from the graph script



def test_graph_page_works_under_the_csp(tmp_path):
    """The CSP (default-src 'self') blocks inline styles; Cytoscape skips its own when this id exists."""
    d, run, _ = recorded_run(tmp_path)
    recs = with_recs(d, run)
    c = client(tmp_path, d)
    r = c.get(f"/graph?rec={recs[0]}")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert 'id="__________cytoscape_stylesheet" rel="stylesheet" href="/static/graph.css"' in r.text
    assert "<style" not in r.text and " style=" not in r.text                 # nothing inline
    assert ".__________cytoscape_container { position: relative; }" in c.get("/static/graph.css").text
    vendor = (gr.__file__.rsplit("/", 1)[0]) + "/static/vendor/cytoscape.min.js"
    assert '"__________cytoscape_stylesheet"' in open(vendor).read()            # the id the library checks


def _closed(g):
    ids = {n["data"]["id"] for n in g["nodes"]}
    assert len(ids) == len(g["nodes"])
    eids = [e["data"]["id"] for e in g["edges"]]
    assert len(eids) == len(set(eids))                                   # stable ids, no duplicate edges
    for e in g["edges"]:
        assert e["data"]["source"] in ids and e["data"]["target"] in ids, e


def test_pick_without_lineage_is_valid(tmp_path):
    d = DB(tmp_path / "engine.db")
    r = d.start_run("run")
    rid = d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                         " added_at, status) VALUES (?, 'movie', 'movie', 9, 'Lone', 0.5, '[]', '{}', 0, 'added')", (r,)).lastrowid
    d.conn.commit()
    g = gr.pick_graph(d, rid)
    assert {n["data"]["kind"] for n in g["nodes"]} == {"pick", "outcome"} and len(g["edges"]) == 1
    _closed(g)


def test_edges_closed_and_no_duplicates(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    with_recs(d, run)
    _closed(gr.week_graph(d, run))


def test_week_with_zero_recommendations_and_unknown_widen(tmp_path):
    d, run, _ = recorded_run(tmp_path)                                  # a run, but no recommendation rows
    assert gr.week_graph(d, run)["nodes"] == []
    recs = with_recs(d, run)
    c = client(tmp_path, d)
    assert c.get(f"/api/graph?rec={recs[0]}&widen=bogus").status_code == 422
    assert c.get("/api/graph?rec=0").status_code == 422


def test_html_in_viewer_names_stays_data(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    rid = with_recs(d, run)[0]
    evil = "<script>alert(1)</script>"
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (7, ?, '9', 'seerr')", (evil,))
    d.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, rec_id, state)"
                   " SELECT 7, media_type, tmdb_id, 0, 1, id, 'new' FROM recommendation WHERE id = ?", (rid,))
    d.conn.commit()
    c = client(tmp_path, d)
    r = c.get(f"/api/graph?rec={rid}")
    assert r.headers["content-type"].startswith("application/json")
    assert any(n["data"]["label"] == evil for n in r.json()["nodes"])
    assert evil not in c.get(f"/graph?rec={rid}").text
    js = c.get("/static/graph.js").text
    assert "innerHTML" not in js and "document.write" not in js


def test_feeds_across_several_later_runs(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    rid = with_recs(d, run)[0]
    rec = d.conn.execute("SELECT * FROM recommendation WHERE id = ?", (rid,)).fetchone()
    laters = []
    for i in range(3):
        r2 = d.start_run("run")
        d.conn.execute("INSERT INTO seed (run_id, lane, media_type, tmdb_id, title, rank) VALUES (?, ?, ?, ?, 'x', 1)",
                       (r2, rec["lane"], rec["media_type"], rec["tmdb_id"]))
        d.conn.execute("INSERT INTO candidate_seed VALUES (?, ?, ?, ?, ?, 'forward', 0.2)",
                       (r2, rec["lane"], rec["media_type"], 888000 + i, rec["tmdb_id"]))
        laters.append(d.conn.execute(
            "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features, added_at, status)"
            " VALUES (?, ?, ?, ?, 'L', 0.6, '[]', '{}', 0, 'added')", (r2, rec["lane"], rec["media_type"], 888000 + i)).lastrowid)
    d.conn.commit()
    g = gr.pick_graph(d, rid)
    assert sorted(e["data"]["target"] for e in g["edges"] if e["data"]["kind"] == "feeds") == sorted(f"p:{x}" for x in laters)
    _closed(g)


def test_trimmed_graph_edges_closed(tmp_path):
    """After trimming, no edge references a dropped seed or viewer (and orphan viewers are gone)."""
    big = DB(tmp_path / "big.db")
    r = big.start_run("run")
    for p in range(40):
        big.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                         " added_at, status) VALUES (?, 'movie', 'movie', ?, ?, 0.5, '[]', '{}', 0, 'added')", (r, 1000 + p, f"P{p}"))
        for s in range(3):
            sid = 5000 + p * 10 + s
            big.conn.execute("INSERT INTO candidate_seed VALUES (?, 'movie', 'movie', ?, ?, 'forward', ?)", (r, 1000 + p, sid, 0.01 * (s + 1)))
            big.conn.execute("INSERT INTO seed_user (run_id, lane, media_type, tmdb_id, user_name, finished)"
                             " VALUES (?, 'movie', 'movie', ?, ?, 1)", (r, sid, f"u{sid}"))
    big.conn.commit()
    g = gr.week_graph(big, r)
    assert g["truncated"]
    _closed(g)
    linked = {x for e in g["edges"] for x in (e["data"]["source"], e["data"]["target"])}
    assert all(n["data"]["id"] in linked for n in g["nodes"] if n["data"]["kind"] == "viewer")


def test_vendor_hashes_match_versions(tmp_path):
    import hashlib
    from pathlib import Path
    vdir = Path(gr.__file__).parent / "static" / "vendor"
    listed = dict(reversed(l.split()) for l in (vdir / "VERSIONS").read_text().splitlines()
                  if re.match(r"^[0-9a-f]{64}\s", l))
    assert set(listed) == {"cytoscape.min.js", "dagre.min.js", "cytoscape-dagre.js", "htmx.min.js"}
    for name, h in listed.items():
        assert hashlib.sha256((vdir / name).read_bytes()).hexdigest() == h, name



# --- T24 review fixes -----------------------------------------------------------------------------
def _seeded_pick(d, run):
    """A pick with a seed finished by Plex account 5, recorded under Tautulli's name "Sam"."""
    rid = with_recs(d, run)[0]
    rec = d.conn.execute("SELECT * FROM recommendation WHERE id = ?", (rid,)).fetchone()
    d.conn.execute("DELETE FROM candidate_seed WHERE run_id = ? AND lane = ? AND cand_tmdb_id = ?", (run, rec["lane"], rec["tmdb_id"]))
    d.conn.execute("INSERT INTO candidate_seed VALUES (?, ?, ?, ?, 880001, 'forward', 0.3)",
                   (run, rec["lane"], rec["media_type"], rec["tmdb_id"]))
    d.conn.execute("INSERT INTO seed (run_id, lane, media_type, tmdb_id, title, rank) VALUES (?, ?, ?, 880001, 'Seed S', 1)",
                   (run, rec["lane"], rec["media_type"]))
    d.conn.execute("INSERT INTO seed_user (run_id, lane, media_type, tmdb_id, plex_user_id, user_name, finished)"
                   " VALUES (?, ?, ?, 880001, 5, 'Sam', 1)", (run, rec["lane"], rec["media_type"]))
    d.conn.commit()
    return rid, rec


def test_one_person_one_node_and_two_people_never_merged(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    rid, rec = _seeded_pick(d, run)
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (5, 'samk', '1', 'seerr')")
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (6, 'Sam', '2', 'seerr')")
    now = time.time()
    d.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, rec_id, state)"
                   " VALUES (5, ?, ?, 0, ?, ?, 'new')", (rec["media_type"], rec["tmdb_id"], now, rid))
    d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, plex_user_id, answer, created_at,"
                   " updated_at) VALUES ('dm', 1, ?, '2', 6, 'meh', ?, ?)", (rid, now, now))
    d.conn.commit()
    g = gr.pick_graph(d, rid)
    viewers = [n["data"] for n in g["nodes"] if n["data"]["kind"] == "viewer"]
    pid = f"p:{rid}"
    finished_seed = next(e["data"]["source"] for e in g["edges"] if e["data"]["kind"] == "finished"
                         and e["data"]["target"].startswith("s:"))
    finished_pick = next(e["data"]["source"] for e in g["edges"] if e["data"]["kind"] == "finished"
                         and e["data"]["target"] == pid)
    assert finished_seed == finished_pick                            # Sam (Tautulli) and samk (Seerr): one person
    answerer = next(e["data"]["source"] for e in g["edges"] if e["data"]["kind"] == "answered")
    assert answerer != finished_pick and len(viewers) == 2           # Plex account 6 is someone else
    assert "Plex account" not in json_text(g)
    assert all(re.fullmatch(r"v:\d+", v["id"]) for v in viewers) and "plex_user_id" not in json_text(g)


def json_text(g):
    import json
    return json.dumps(g)


def test_every_answer_is_kept(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    rid = with_recs(d, run)[0]
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (5, 'Sam', '1', 'seerr')")
    now = time.time()
    rows = [("digest", "10", None, "want"), ("digest", "11", None, "want"), ("digest", "12", None, "loved"),
            ("dm", "1", 5, "loved"), ("digest", "1", 5, "seen")]
    for i, (src, did, plex, ans) in enumerate(rows):
        d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, plex_user_id, answer, created_at,"
                       " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (src, 100 + i, rid, did, plex, ans, now + i, now + i))
    d.conn.commit()
    g = gr.pick_graph(d, rid)
    label = {n["data"]["id"]: n["data"]["label"] for n in g["nodes"]}
    answered = {label[e["data"]["source"]]: (e["data"]["answer"], e["data"]["count"])
                for e in g["edges"] if e["data"]["kind"] == "answered"}
    assert answered == {gr.ANON: ("want ×2, loved", 3), "Sam": ("loved, seen", 2)}


def test_feeds_capped_and_never_over_the_node_limit(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    rid = with_recs(d, run)[0]
    rec = d.conn.execute("SELECT * FROM recommendation WHERE id = ?", (rid,)).fetchone()
    for k in range(gr.MAX_FEEDS + 4):                               # a pick that stays a seed for months
        r2 = d.start_run("run")
        d.conn.execute("INSERT INTO seed (run_id, lane, media_type, tmdb_id, title, rank) VALUES (?, ?, ?, ?, 'x', 1)",
                       (r2, rec["lane"], rec["media_type"], rec["tmdb_id"]))
        d.conn.execute("INSERT INTO candidate_seed VALUES (?, ?, ?, ?, ?, 'forward', 0.1)",
                       (r2, rec["lane"], rec["media_type"], 990000 + k, rec["tmdb_id"]))
        d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                       " added_at, status) VALUES (?, ?, ?, ?, ?, 0.5, '[]', '{}', 0, 'added')",
                       (r2, rec["lane"], rec["media_type"], 990000 + k, f"Later {k}"))
    d.conn.commit()
    g = gr.pick_graph(d, rid)
    feeds = [e for e in g["edges"] if e["data"]["kind"] == "feeds"]
    assert len(feeds) == gr.MAX_FEEDS and g["more_feeds"] == 4
    labels = {n["data"]["label"] for n in g["nodes"]}
    assert "Later 8" in labels and "Later 0" not in labels         # the newest ones are kept


def test_feeds_never_cross_media_types(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    rid = with_recs(d, run)[0]
    rec = d.conn.execute("SELECT * FROM recommendation WHERE id = ?", (rid,)).fetchone()
    other = "tv" if rec["media_type"] == "movie" else "movie"
    lane = "tv" if other == "tv" else "movie"
    r2 = d.start_run("run")
    d.conn.execute("INSERT INTO seed (run_id, lane, media_type, tmdb_id, title, rank) VALUES (?, ?, ?, ?, 'same id', 1)",
                   (r2, lane, other, rec["tmdb_id"]))
    d.conn.execute("INSERT INTO candidate_seed VALUES (?, ?, ?, 991000, ?, 'forward', 0.1)", (r2, lane, other, rec["tmdb_id"]))
    d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                   " added_at, status) VALUES (?, ?, ?, 991000, 'Other type', 0.5, '[]', '{}', 0, 'added')", (r2, lane, other))
    d.conn.commit()
    assert not [e for e in gr.pick_graph(d, rid)["edges"] if e["data"]["kind"] == "feeds"]


def test_week_means_the_calendar_week(tmp_path):
    """A topoff the day after the Monday run is in the same week; the next week's run isn't."""
    d = DB(tmp_path / "engine.db")
    mon = __import__("datetime").datetime(2026, 11, 30, 10, 0, tzinfo=gr.TZ).timestamp()
    ids = []
    for when, title in ((mon, "Monday pick"), (mon + 86400, "Topoff pick"), (mon + 7 * 86400, "Next week")):
        r = d.conn.execute("INSERT INTO run (started_at, kind, status) VALUES (?, 'run', 'ok')", (when,)).lastrowid
        d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                       " added_at, status) VALUES (?, 'movie', 'movie', ?, ?, 0.5, '[]', '{}', 0, 'added')", (r, r, title))
        ids.append(r)
    d.conn.commit()
    labels = {n["data"]["label"] for n in gr.week_graph(d, ids[1])["nodes"] if n["data"]["kind"] == "pick"}
    assert labels == {"Monday pick", "Topoff pick"}


def test_seed_that_was_an_earlier_pick_links_back(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    rid, rec = _seeded_pick(d, run)
    early = d.conn.execute("INSERT INTO run (started_at, kind, status) VALUES (1, 'run', 'ok')").lastrowid
    d.conn.execute("UPDATE run SET id = 0 WHERE id = ?", (early,))
    old = d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                         " added_at, status) VALUES (0, ?, ?, 880001, 'Seed S', 0.5, '[]', '{}', 0, 'converted')",
                         (rec["lane"], rec["media_type"])).lastrowid
    d.conn.commit()
    seed = next(n["data"] for n in gr.pick_graph(d, rid)["nodes"] if n["data"]["kind"] == "seed")
    assert seed["href"] == f"/picks/{old}" and seed["was_pick"]


def test_runs_meta_carries_lineage_gaps(tmp_path):
    d = DB(tmp_path / "engine.db")
    r = d.conn.execute("INSERT INTO run (started_at, kind, status, lineage, lineage_gaps) VALUES (1, 'run', 'ok',"
                       " 'backfill', '[\"seed weights not recorded for this run\"]')").lastrowid
    rid = d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                         " added_at, status) VALUES (?, 'movie', 'movie', 1, 'T', 0.5, '[]', '{}', 0, 'added')", (r,)).lastrowid
    d.conn.commit()
    assert gr.pick_graph(d, rid)["runs"] == [{"run_id": r, "kind": "run", "lineage": "backfill",
                                              "gaps": ["seed weights not recorded for this run"]}]


def test_graph_is_linked_from_the_why_and_run_pages(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    rid = with_recs(d, run)[0]
    c = client(tmp_path, d)
    assert f'href="/graph?rec={rid}"' in c.get(f"/picks/{rid}").text
    assert f'href="/graph?run={run}"' in c.get(f"/runs/{run}").text


def test_graph_js_handles_errors_and_empty_graphs():
    js = open(gr.__file__.rsplit("/", 1)[0] + "/static/graph.js").read()
    assert "r.ok" in js and ".catch(" in js and "Nothing to show" in js and "innerHTML" not in js
    assert "wheelSensitivity" not in js



def test_trimming_drops_fed_picks_oldest_first_and_keeps_own_picks(tmp_path, monkeypatch):
    """Past the node limit, fed picks go after seeds, oldest run first (ids crossing a digit
    boundary sort numerically), the view's own picks all stay, the graph stays closed, and the
    hidden ones are counted."""
    d = DB(tmp_path / "engine.db")
    base = d.conn.execute("INSERT INTO run (started_at, kind, status) VALUES (1000, 'run', 'ok')").lastrowid
    own = [d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                          " added_at, status) VALUES (?, 'movie', 'movie', ?, ?, 0.5, '[]', '{}', 0, 'added')",
                          (base, 100 + i, f"Own {i}")).lastrowid for i in range(3)]
    d.conn.execute("UPDATE sqlite_sequence SET seq = 995 WHERE name = 'recommendation'")   # later ids cross 999 → 1000
    fed_ids = []
    for k in range(5):                                               # each own pick feeds a later run's pick
        r2 = d.conn.execute("INSERT INTO run (started_at, kind, status) VALUES (?, 'run', 'ok')",
                            (1000 + (k + 1) * 7 * 86400,)).lastrowid           # later weeks: not the view's own
        for i in range(3):
            d.conn.execute("INSERT INTO seed (run_id, lane, media_type, tmdb_id, title, rank) VALUES (?, 'movie', 'movie', ?, 'x', 1)",
                           (r2, 100 + i))
            d.conn.execute("INSERT INTO candidate_seed VALUES (?, 'movie', 'movie', ?, ?, 'forward', 0.1)", (r2, 5000 + k * 10 + i, 100 + i))
            fed_ids.append(d.conn.execute(
                "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features, added_at,"
                " status) VALUES (?, 'movie', 'movie', ?, ?, 0.5, '[]', '{}', 0, 'added')", (r2, 5000 + k * 10 + i, f"Fed {k}.{i}")).lastrowid)
    d.conn.commit()
    assert min(fed_ids) < 1000 <= max(fed_ids)
    monkeypatch.setattr(gr, "MAX_NODES", 12)                         # 3 own + 3 outcomes + 15 fed: too many
    g = gr.week_graph(d, base)
    ids = {n["data"]["id"] for n in g["nodes"]}
    assert {f"p:{i}" for i in own} <= ids and len(g["nodes"]) <= 12 and g["truncated"]
    kept = [n["data"] for n in g["nodes"] if n["data"].get("fed")]
    dropped_runs = {d.conn.execute("SELECT run_id FROM recommendation WHERE id = ?", (f,)).fetchone()[0]
                    for f in fed_ids if f"p:{f}" not in ids}
    assert kept and dropped_runs and max(dropped_runs) <= min(k["run_id"] for k in kept)   # oldest runs went first
    linked = {x for e in g["edges"] for x in (e["data"]["source"], e["data"]["target"])}
    assert linked <= ids                                            # closed: no edge to a dropped node
    assert g["more_feeds"] >= 15 - len(kept)


def test_graph_finished_edges_from_signals_not_season0(tmp_path):
    """tv-feedback: a finished-a-season signal draws "finished"; a show-level prompt event (season 0) doesn't."""
    d, run, _ = recorded_run(tmp_path)
    rid = with_recs(d, run)[0]
    for pid, name in ((5, "Sam"), (6, "Kai"), (7, "Lee")):
        d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, source) VALUES (?, ?, 'seerr')", (pid, name))
    now = time.time()
    d.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, rec_id, state)"
                   " VALUES (5, 'tv', 1, 0, ?, ?, 'new')", (now, rid))                  # started only
    d.conn.execute("INSERT INTO quiet_signal (plex_user_id, media_type, tmdb_id, kind, season, at, recorded_at, rec_id,"
                   " origin) VALUES (6, 'tv', 1, 'finished_season', 1, ?, ?, ?, 'live'),"
                   " (6, 'tv', 1, 'finished_season', 2, ?, ?, ?, 'live'),"
                   " (7, 'tv', 1, 'abandoned', 1, ?, ?, ?, 'live')", (now, now, rid) * 3)
    d.conn.commit()
    g = gr.pick_graph(d, rid)
    label = {n["data"]["id"]: n["data"]["label"] for n in g["nodes"]}
    watchers = [label[e["source"]] for e in kinds(g, "edges") if e["kind"] == "finished" and e["target"] == f"p:{rid}"]
    assert watchers == ["Kai"]                                       # once, despite two seasons; abandoned not drawn
