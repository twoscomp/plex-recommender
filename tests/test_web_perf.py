"""T23 / M1.3: every page under 2 s with a year of data (52 weekly runs with full lineage)."""

import json
import random
import time

from fastapi.testclient import TestClient
from test_web import BASE, _cfg, _secrets

from recommender.console.main import build
from recommender.db import DB

LANES = (("movie", "movie", 3), ("tv", "tv", 2), ("anime_tv", "tv", 1), ("anime_movie", "movie", 1))


def synthetic_year(d: DB, candidates_per_lane: int = 650) -> tuple[int, int]:
    """52 live runs × ~2,600 candidates (as measured in T12), seeds, edges, picks and feedback."""
    rng = random.Random(7)
    t0 = time.time() - 365 * 86400
    rec_id = run = 0
    c = d.conn
    for week in range(52):
        started = t0 + week * 7 * 86400
        run = c.execute("INSERT INTO run (started_at, finished_at, kind, status, run_trigger, lineage, lineage_gaps)"
                        " VALUES (?, ?, 'run', 'ok', 'schedule', 'native', '[]')", (started, started + 300)).lastrowid
        c.execute("INSERT INTO run_input (run_id, config, config_hash, inputs) VALUES (?, '{}', ?, ?)",
                  (run, f"{week:064x}", json.dumps({"v": 1})))
        cand, edges, seeds, seed_users = [], [], [], []
        for li, (lane, mt, cap) in enumerate(LANES):
            for s in range(25):
                sid = 900000 + s
                seeds.append((run, lane, mt, sid, f"Seed {s}", 2000, s + 1, 0.1, 0.1, 2, 3, "[]", None))
                for ui, u in enumerate(("alex", "jo", "kai")):
                    seed_users.append((run, lane, mt, sid, ui + 1, u, 0.5, 1, 0.3, u.title()))
            for i in range(candidates_per_lane):
                tid = week * 100000 + li * 10000 + i
                outcome = "picked" if i < cap else "ranked" if i < 300 else "dropped"
                cand.append((run, lane, mt, tid, f"Title {tid}", 2020, '["seed_recs"]', outcome,
                             None if outcome != "dropped" else "filtered", rng.random(), rng.random(),
                             i + 1 if outcome != "dropped" else None,
                             json.dumps({"quality": rng.random(), "taste": rng.random()}) if outcome != "dropped" else None,
                             None, None, 0, "Because", i + 1 if outcome == "picked" else None, None, "Drama", '["Drama"]'))
                if outcome != "dropped":
                    for s in range(3):
                        edges.append((run, lane, mt, tid, 900000 + s, "forward", 0.01))
        c.executemany("INSERT INTO seed VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", seeds)
        c.executemany("INSERT INTO seed_user (run_id, lane, media_type, tmdb_id, plex_user_id, user_name, engagement,"
                      " finished, share, display_name) VALUES (?,?,?,?,?,?,?,?,?,?)", seed_users)
        c.executemany("INSERT INTO candidate (run_id, lane, media_type, tmdb_id, title, year, sources, outcome,"
                      " drop_reason, score, base_score, rank, features, multipliers, mmr_penalty, new_release, reason,"
                      " pick_rank, slot, main_genre, genres) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", cand)
        c.executemany("INSERT INTO candidate_seed VALUES (?,?,?,?,?,?,?)", edges)
        for li, (lane, mt, cap) in enumerate(LANES):
            for i in range(cap):
                tid = week * 100000 + li * 10000 + i
                rec_id = c.execute(
                    "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources, reason,"
                    " features, added_at, imported_at, status) VALUES (?, ?, ?, ?, ?, 2020, 0.5, '[]', 'Because', '{}',"
                    " ?, ?, 'imported')", (run, lane, mt, tid, f"Title {tid}", started, started + 86400)).lastrowid
                for u in range(5):
                    c.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, plex_user_id, answer,"
                              " created_at, updated_at) VALUES ('digest', ?, ?, ?, ?, 'want', ?, ?)",
                              (week, rec_id, str(u), (u % 3) + 1 if u < 3 else None, started, started))
    # a prod-sized snapshot (two years of plays, the whole library) and the latest run's profiles: the
    # scoreboard parses the snapshot and the taste page reads the profiles on every request
    snap_run = c.execute("INSERT INTO run (started_at, kind, status) VALUES (?, 'collect', 'ok')", (t0 + 364 * 86400,)).lastrowid
    snap = {"collected_at": "2026-11-30T16:00:00+00:00",
            "plays": [{"user": f"u{k % 25}", "user_id": k % 25, "tmdb_id": k % 3000, "media_type": "movie",
                       "percent_complete": 90, "date": t0 + k * 900, "friendly_name": f"U{k % 25}"} for k in range(30000)],
            "radarr": [{"id": k, "tmdb_id": k, "tags": ["recommended"] if k % 10 == 0 else ["pmm"], "size": 8 * 10 ** 9}
                       for k in range(2000)],
            "sonarr": [{"id": k, "tags": ["recommended-past"] if k % 7 == 0 else [], "size": 30 * 10 ** 9} for k in range(500)]}
    c.execute("INSERT INTO snapshot VALUES (?, ?)", (snap_run, json.dumps(snap)))
    for lane, mt, cap in LANES:
        c.execute("INSERT INTO profile (run_id, lane, body) VALUES (?, ?, ?)",
                  (run, lane, json.dumps({"genres": {f"G{g}": 1 / 20 for g in range(20)}, "users_counted": 25,
                                          "seeds": [{"title": f"Seed {s}"} for s in range(25)]})))
    for i in range(20):                                             # dry runs and previews: full candidate sets
        kind = "dry-run" if i % 2 else "preview"
        started = t0 + i * 3 * 86400 + 3600
        nl = c.execute("INSERT INTO run (started_at, finished_at, kind, status, lineage, lineage_gaps) VALUES"
                       " (?, ?, ?, 'ok', 'native', '[]')", (started, started + 60, kind)).lastrowid
        rows = []
        for li, (lane, mt, cap) in enumerate(LANES):
            for j in range(candidates_per_lane):
                outcome = "picked" if j < cap else "ranked" if j < 300 else "dropped"
                rows.append((nl, lane, mt, 9_000_000 + i * 10000 + li * 1000 + j, "Preview title", outcome,
                             j + 1 if outcome == "picked" else None, rng.random()))
        c.executemany("INSERT INTO candidate (run_id, lane, media_type, tmdb_id, title, outcome, pick_rank, score)"
                      " VALUES (?,?,?,?,?,?,?,?)", rows)
    c.commit()
    return rec_id, run


def test_pages_under_2s_synthetic_year(tmp_path):
    d = DB(tmp_path / "engine.db")
    rec_id, run = synthetic_year(d)
    assert d.conn.execute("SELECT COUNT(*) FROM candidate").fetchone()[0] > 180_000
    assert d.conn.execute("SELECT COUNT(*) FROM run WHERE kind IN ('dry-run', 'preview')").fetchone()[0] == 20
    # a year of DMs: 37 viewers, about 2 a week each, with answers, stops and identity rows
    t1 = d.conn.execute("SELECT MAX(started_at) FROM run").fetchone()[0]
    for k in range(4000):
        did, at = str(10 ** 17 + k % 37), t1 - k * 7800
        pid = d.conn.execute("INSERT INTO prompt (plex_user_id, discord_user_id, media_type, tmdb_id, season, due_at, sent_at,"
                             " status) VALUES (?, ?, 'movie', ?, 0, ?, ?, ?)",
                             (k % 37, did, k, at, at, "expired" if k % 9 else "undeliverable")).lastrowid
        if k % 2:
            d.conn.execute("INSERT INTO feedback (source, ref_id, discord_user_id, answer, created_at, updated_at)"
                           " VALUES ('dm', ?, ?, 'loved', ?, ?)", (pid, did, at, at))
        if k % 50 == 0:
            d.conn.execute("INSERT INTO dm_event (discord_user_id, kind, at) VALUES (?, 'stop', ?)", (did, at))
    for u in range(37):
        d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (?, ?, ?, 'seerr')",
                       (u, f"u{u}", str(10 ** 17 + u) if u % 2 else None))
    d.conn.commit()
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    client = TestClient(app, base_url=BASE)
    tid = d.conn.execute("SELECT tmdb_id FROM candidate WHERE run_id = ? AND outcome = 'ranked' LIMIT 1", (run,)).fetchone()[0]
    assert "Preview title" in client.get("/picks?live=0").text      # the not-live list is really exercised
    assert "TB of" in client.get("/scoreboard").text and "Top seeds" in client.get("/taste").text   # the real paths
    d.__dict__.pop("_active_viewers", None)                          # time /identity with a cold snapshot cache
    for path in ("/", "/picks", "/picks?lane=tv&status=imported", "/picks?live=0", "/picks?live=0&lane=tv",
                 f"/picks/{rec_id}",
                 f"/runs/{run}", f"/runs/{run}/why/movie/{tid}", f"/api/graph?rec={rec_id}",
                 f"/api/graph?rec={rec_id}&widen=week", f"/api/graph?run={run}", f"/graph?rec={rec_id}",
                 "/scoreboard", "/taste", "/identity", "/feedback", "/rules"):
        t = time.perf_counter()
        r = client.get(path)
        took = time.perf_counter() - t
        assert r.status_code == 200, path
        assert took < 2.0, (path, took)


def test_why_pages_under_2s_synthetic_year_with_explainer(tmp_path):
    """pick-explainer T10 / plan §4: a year of data, the explainer on, and a worker stuck in a hung model: why
    pages, fragments and the write POST stay under 2 s (E4.1, X3). Stored explanations are on some picks."""
    import threading

    import httpx

    from recommender.explainer.client import LiteLlm
    d = DB(tmp_path / "engine.db")
    rec_id, run = synthetic_year(d)
    cfg = _cfg(tmp_path)
    cfg.explain.enabled = True
    cfg.urls.litellm = "http://litellm.test/v1"
    app, _, _ = build(cfg, _secrets().model_copy(update={"litellm_api_key": "k"}), d)
    release = threading.Event()

    def hang(request):
        release.wait(30)
        return httpx.Response(500, text="down")
    svc = app.state.explainer
    svc.llm = LiteLlm("http://litellm.test/v1", "k", "home-ai", transport=httpx.MockTransport(hang))
    other = d.conn.execute("SELECT run_id, media_type, tmdb_id FROM recommendation WHERE id != ? LIMIT 1",
                           (rec_id,)).fetchone()
    svc.request(*other)
    worker = threading.Thread(target=svc.work_pass, daemon=True)
    worker.start()                                                    # stuck in the hung call for the whole test
    try:
        client = TestClient(app, base_url=BASE)
        tok = app.state.csrf.issue()
        tid = d.conn.execute("SELECT tmdb_id FROM candidate WHERE run_id = ? AND outcome = 'picked' LIMIT 1",
                             (run,)).fetchone()[0]
        for method, path in (("GET", f"/picks/{rec_id}"), ("GET", f"/picks/{rec_id}/explanation"),
                             ("POST", f"/picks/{rec_id}/explanation/write"), ("GET", f"/picks/{rec_id}/explanation"),
                             ("GET", f"/runs/{run}/why/movie/{tid}"), ("GET", f"/runs/{run}/why/movie/{tid}/explanation")):
            t = time.perf_counter()
            r = (client.post(path, headers={"Origin": BASE, "X-CSRF-Token": tok}) if method == "POST"
                 else client.get(path))
            took = time.perf_counter() - t
            assert r.status_code == 200, (path, r.status_code)
            assert took < 2.0, (path, took)
            if "/why/" in path or path == f"/picks/{rec_id}" or path.endswith("/explanation"):
                assert '<section id="explanation"' in r.text, path       # the area was really built at this scale
                assert "can&#39;t be" not in r.text and "can't be" not in r.text, path
        assert worker.is_alive()                                      # the model really was hanging meanwhile
    finally:
        release.set()
        worker.join(10)
