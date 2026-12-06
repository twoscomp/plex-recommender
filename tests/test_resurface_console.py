"""resurface T14-T16: console labels and filters, measurement kept apart, the preview, and every reader of
`recommendation` classified (new picks only vs all kinds). No network."""

import json
import pathlib
import re
import time

import pytest
from fastapi.testclient import TestClient
from test_web import BASE, _cfg, _secrets

from recommender import resurface_store as rs
from recommender.console.main import build
from recommender.db import DB

NOW = time.time()


def db_with_rows(tmp_path):
    d = DB(tmp_path / "engine.db")
    run = d.conn.execute("INSERT INTO run (started_at, finished_at, kind, status, run_trigger) VALUES (?, ?, 'run', 'ok',"
                         " 'schedule')", (NOW - 3600, NOW - 3000)).lastrowid
    d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources, reason,"
                   " features, added_at, imported_at, status) VALUES (?, 'movie', 'movie', 11, 'New Film', 2024, 0.8, '[]',"
                   " 'Trending this week', '{}', ?, ?, 'imported')", (run, NOW - 100 * 86400, NOW - 100 * 86400))
    rid = rs.record_pick(d.conn, rs.Pick(run_id=run, lane="movie", media_type="movie", tmdb_id=12, title="Old Film",
                                         score=0.5, reason="Highly rated Drama", features={}, arr_id=1, cycle_pos=0,
                                         lane_wanted="movie", source="request", marked_at=NOW - 100 * 86400,
                                         requested_by=[424242], plex_rating_key="77", plex_added_at=NOW - 400 * 86400))
    d.conn.execute("UPDATE recommendation SET status = 'converted' WHERE id = ?", (rid,))
    rs.record_run(d.conn, run_id=run, enabled=True, per_week=1, cycle_start=0, cycle_next=1, outcome="chosen", pool={})
    d.conn.commit()
    return d, run, rid


def client(tmp_path, d):
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    return TestClient(app, base_url=BASE)


def test_picks_label_and_filter_kind(tmp_path):
    d, run, rid = db_with_rows(tmp_path)
    c = client(tmp_path, d)
    page = c.get("/picks").text
    assert "Old Film" in page and "Already on Plex" in page and "New Film" in page
    only = c.get("/picks?kind=resurfaced").text
    assert "Old Film" in only and "New Film" not in only
    assert "Old Film" not in c.get("/picks?kind=new").text


def test_why_page_resurface_block_rendered(tmp_path):
    d, run, rid = db_with_rows(tmp_path)
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, source) VALUES (424242, 'Sam', 'seerr')")
    d.conn.commit()
    page = client(tmp_path, d).get(f"/picks/{rid}").text
    assert "<h2>Already on Plex</h2>" in page and "requested by Sam" in page and "300 days on the server" in page
    assert "No written explanation is generated for resurfaced titles yet." in page
    assert "424242" not in page


def test_graph_label(tmp_path):
    from recommender.console import graph as gr
    d, run, rid = db_with_rows(tmp_path)
    g = gr.pick_graph(d, rid)
    assert any(n["data"]["label"].endswith("· Already on Plex") for n in g["nodes"])


def test_run_page_shows_resurfaced_outcome(tmp_path):
    d, run, rid = db_with_rows(tmp_path)
    page = client(tmp_path, d).get(f"/runs/{run}").text
    assert "<dt>Already on Plex</dt><dd>chosen" in page and "already on Plex (resurfaced)" in page


def test_feedback_page_marks_resurfaced_digest_rows(tmp_path):
    from recommender.console.views_feedback import digests_context
    d, run, rid = db_with_rows(tmp_path)
    did = d.conn.execute("INSERT INTO digest (run_id, channel_id, nonce, state, closes_at) VALUES (?, 'c', 'n', 'posted', ?)",
                         (run, NOW + 86400)).lastrowid
    d.conn.execute("INSERT INTO digest_pick (digest_id, rec_id, position, status) VALUES (?, ?, 0, 'playable')", (did, rid))
    d.conn.commit()
    p = digests_context(d, 0)[0]["picks"][0]
    assert p["resurfaced"] is True


def test_explainer_skips_resurfaced(tmp_path):
    src = (pathlib.Path(__file__).resolve().parents[1] / "src/recommender/explainer/service.py").read_text()
    assert src.count("kind = 'new'") >= 3


# --- T15 measurement ------------------------------------------------------------------------------------------
def test_scoreboard_excludes_resurfaced_and_has_own_rows(tmp_path):
    from recommender.console.metrics import scoreboard_context
    d, run, rid = db_with_rows(tmp_path)
    ctx = scoreboard_context(d, now=NOW, window_days=60, disk_alert_tb=10)
    rows = {(r["kind"], r["name"]): r for r in ctx["rows"]}
    overall = rows[("overall", "All picks")]
    assert overall["converted"] == 0 and overall["pending"] + overall["not_converted"] + overall["seen"] == 1
    assert rows[("resurfaced", "Already on Plex (resurfaced)")]["converted"] == 1
    assert ("resurfaced", "Already on Plex: movies only") in rows
    assert ctx["resurface_baseline"]["pending"] is True


def test_scoreboard_page_notes_handicap_and_pending(tmp_path):
    d, run, rid = db_with_rows(tmp_path)
    page = client(tmp_path, d).get("/scoreboard").text
    assert "Already on Plex (resurfaced)" in page and "sorts last in its row" in page and "pending" in page


def test_concurrent_baseline_once_per_title_and_resurfaced_left_out(tmp_path):
    from recommender.console.metrics import RESURFACE_BASELINE_KEY
    from recommender.lineage import record_resurface_baseline
    d = DB(tmp_path / "e.db")
    t0 = NOW - 200 * 86400
    r1 = d.conn.execute("INSERT INTO run (started_at, kind, status, run_trigger) VALUES (?, 'run', 'ok', 'schedule')", (t0,)).lastrowid
    r2 = d.conn.execute("INSERT INTO run (started_at, kind, status, run_trigger) VALUES (?, 'run', 'ok', 'schedule')",
                        (t0 + 7 * 86400,)).lastrowid
    c = lambda tid, mt="movie": rs.CandidateRow(lane="movie", media_type=mt, tmdb_id=tid, outcome="eligible", source="pmm")
    rs.record_candidates(d.conn, r1, [c(1), c(2), c(3)])
    rs.record_candidates(d.conn, r2, [c(1), c(4)])
    rs.record_pick(d.conn, rs.Pick(run_id=r2, lane="movie", media_type="movie", tmdb_id=3, title="x", score=0, reason=None,
                                   features={}, arr_id=1, cycle_pos=0, lane_wanted="movie", source="pmm",
                                   marked_at=t0 + 10 * 86400))
    d.conn.commit()
    snap = {"plays": [{"media_type": "movie", "tmdb_id": 1, "percent_complete": 90, "date": t0 + 20 * 86400},
                      {"media_type": "movie", "tmdb_id": 4, "percent_complete": 30, "date": t0 + 20 * 86400}],
            "sonarr": []}
    assert record_resurface_baseline(d, snap, window_days=60, now=NOW) is None
    v = json.loads(d.conn.execute("SELECT value FROM kv WHERE key = ?", (RESURFACE_BASELINE_KEY,)).fetchone()[0])
    assert (v["resolved"], v["converted"], v["rate_in_window_pct"]) == (3, 1, 33.3)     # 1, 2, 4; 3 was resurfaced


def test_baseline_groups_resurfaced_moved_out():
    from recommender.cli import baseline_groups
    movies = [{"tags": ["pmm"]}, {"tags": ["pmm", "resurfaced"]}, {"tags": ["resurfaced-past"]}, {"tags": []},
              {"tags": ["recommended", "pmm"]}]
    g = baseline_groups(movies, ["recommended"])
    assert [len(g[k]) for k in ("kometa (pmm tag)", "recommended (this engine)", "resurfaced (already on Plex)",
                                "other (requests)")] == [1, 1, 2, 1]


def test_record_baseline_pmm_excludes_resurfaced(tmp_path, monkeypatch):
    from recommender import baseline, lineage
    d = DB(tmp_path / "e.db")
    seen = []
    monkeypatch.setattr(baseline, "watch_rate", lambda movies, *a, **k: seen.append(len(movies)) or
                        {"resolved": 0, "converted_in_window": 0, "rate_in_window_pct": None})
    snap = {"radarr": [{"has_file": True, "tags": ["pmm"]}, {"has_file": True, "tags": ["pmm", "resurfaced"]}], "plays": []}
    lineage.record_baseline(d, snap, None, window_days=60, now=NOW)
    v = json.loads(d.conn.execute("SELECT value FROM kv WHERE key = 'baseline_watch_rate'").fetchone()[0])
    assert seen == [1] and v["resurfaced_moved_out"] == 1


# --- T16 sweep -----------------------------------------------------------------------------------------------
# Every reader of `recommendation` in src/, with how many of its queries filter `kind = 'new'` (the engine's
# downloads) on purpose. A new reader, or a changed filter, fails this until it's classified here.
READERS = {
    "ask/asklog.py": (1, 0),             # titles for the owner log: any kind
    "backfill.py": (3, 2),               # per-run picks compared: new; earlier keys (what the cycle used): all
    "cli.py": (1, 1),                    # topoff's per-lane count: new
    "console/graph.py": (4, 0),          # every pick, labelled by kind
    "console/metrics.py": (1, 0),        # split by kind in Python (resurfaced rows on their own)
    "console/views_explain.py": (5, 1),  # explanation counts: new (none are written for resurfaced)
    "console/views_feedback.py": (1, 0),  # digest rows, labelled
    "console/views_picks.py": (4, 0),    # listed with a kind filter and label
    "db.py": (1, 0),                     # recommended_keys: both kinds (never picked again)
    "explain.py": (3, 0),                # resurfaced titles branch to their own rows
    "explainer/service.py": (4, 3),      # explanations: new only
    "feedback/digest.py": (7, 0),        # resurfaced shown in their own group
    "feedback/dm.py": (1, 0),            # title fallback
    "feedback/watch.py": (2, 0),         # rec_id of a watched pick: any kind
    "lifecycle.py": (2, 0),              # rotation and conversion per kind
    "lineage.py": (3, 2),                # recorded picks for replay/backfill: new; baseline: kind-split
    "reasons.py": (1, 0),                # dispatches on kind
    "resurface_run.py": (1, 0),          # the resurfaced set
    "resurface_store.py": (1, 0),        # resurfaced rows
}


def test_kind_filter_every_reader():
    root = pathlib.Path(__file__).resolve().parents[1] / "src" / "recommender"
    found = {}
    for f in sorted(root.rglob("*.py")):
        t = f.read_text()
        n = len(re.findall(r"(FROM|JOIN) recommendation\b", t))
        if n:
            found[str(f.relative_to(root))] = (n, t.count("kind = 'new'"))
    assert found == READERS


def test_topoff_counts_new_only(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from recommender import cli
    d, run, rid = db_with_rows(tmp_path)
    c = _cfg(tmp_path)
    caps = {}
    monkeypatch.setattr(cli, "_setup", lambda args: (c, d, None))
    monkeypatch.setattr(cli.Secrets, "from_env", classmethod(lambda cls: SimpleNamespace(kuma_push_url="")))
    monkeypatch.setattr(cli, "run_once", lambda cfg_, *a, **k: caps.update({l: x.cap for l, x in cfg_.output.lanes.items()})
                        or {"added": [], "lanes": {}})
    cli.cmd_topoff(SimpleNamespace(to=["movie=3"], dry_run=True))
    assert caps["movie"] == 2                                # 1 new pick counted; the resurfaced one isn't


def test_recorded_picks_new_only(tmp_path):
    from recommender.lineage import recorded_picks
    d, run, rid = db_with_rows(tmp_path)
    assert recorded_picks(d, run) == {"movie": [11]}


def test_prune_previews_deletes_resurface_rows(tmp_path):
    from recommender.preview import prune_previews
    d = DB(tmp_path / "e.db")
    pr = d.conn.execute("INSERT INTO run (started_at, kind, status) VALUES (1, 'preview', 'ok')").lastrowid
    rs.record_run(d.conn, run_id=pr, enabled=True, per_week=1, cycle_start=0, cycle_next=0, outcome="chosen", pool={})
    rs.record_candidates(d.conn, pr, [rs.CandidateRow(lane="movie", media_type="movie", tmdb_id=1, outcome="chosen",
                                                      source="pmm")])
    d.conn.commit()
    prune_previews(d, older_than_days=1, now=10 * 86400)
    assert d.conn.execute("SELECT COUNT(*) FROM resurface_candidate").fetchone()[0] == 0
    assert d.conn.execute("SELECT COUNT(*) FROM resurface_run").fetchone()[0] == 0


def test_preview_shows_resurfaced_change(monkeypatch):
    from recommender import preview
    from recommender import resurface_run as rzr
    from types import SimpleNamespace as NS
    calls = []

    def fake_select(cfg, db, snap, results, tmdb, pick, today=None, run_ts=None):
        calls.append(pick)
        title = "A" if pick == "before" else "B"
        return rzr.Result("chosen", selected=NS(choices=[NS(eligible=NS(title=title))]))
    monkeypatch.setattr(rzr, "select", fake_select)
    cfg = NS(resurface=NS(per_week=1))
    out = preview._resurface_change(None, cfg, {}, [], [], None, "before", "after", None)
    assert out == {"before": ["A"], "after": ["B"], "changed": True}
    assert preview._resurface_change(None, NS(resurface=NS(per_week=0)), {}, [], [], None, 1, 2, None) is None


# --- Sonnet review minors ---------------------------------------------------------------------------------------
def test_baseline_groups_follow_configured_tags():
    from recommender.cli import baseline_groups
    g = baseline_groups([{"tags": ["pmm", "again"]}], ["recommended"], ("again", "again-past"))
    assert len(g["resurfaced (already on Plex)"]) == 1 and not g["kometa (pmm tag)"]


def test_resurfaced_without_rating_key_claimed_coming(tmp_path):
    import asyncio
    from test_digest import add_run, env  # noqa: F401
    d, run, rid = db_with_rows(tmp_path)
    d.conn.execute("UPDATE resurface_pick SET plex_rating_key = NULL WHERE rec_id = ?", (rid,))
    d.conn.commit()
    src = pathlib.Path(__file__).resolve().parents[1] / "src/recommender/feedback/digest.py"
    assert 'r["kind"] == "resurfaced" and r["plex_rating_key"]' in src.read_text()


def test_lower_first_only_engine_openers():
    from recommender.reasons import resurfaced_display_reason
    assert resurfaced_display_reason(["Sam"], [], "Dune fans loved it") == "Requested by Sam · Dune fans loved it"
