"""T24b: viewers are shown by their Tautulli friendly names (owner decision 2026-12-01); picks unchanged."""

import time
from types import SimpleNamespace

from cycle_fixture import TODAY, fixture_transport, llm_suggestions, recommended, snapshot
from test_replay import cfg

from recommender import collect as collect_mod
from recommender.clients.tmdb import Tmdb
from recommender.db import DB
from recommender.explain import explain
from recommender.lineage import display_names, persist_cycle, viewer_name
from recommender.pipeline import run_cycle
from recommender.reasons import display_reason

FRIENDLY = {u: ("Priya" if u == "priya" else f"{u.title()} F") for u in {p["user"] for p in snapshot()["plays"]}}


def friendly_snapshot():
    snap = snapshot()
    for p in snap["plays"]:
        p["friendly_name"] = FRIENDLY.get(p["user"])
    return snap


def record(tmp_path, snap, d=None):
    d = d or DB(tmp_path / "engine.db")
    run = d.start_run("run")
    d.save_snapshot(run, snap)
    res = run_cycle(cfg(), snap, Tmdb("k", d, transport=fixture_transport([]), retries=0), d, None, today=TODAY,
                    recommended=recommended(), llm_suggestions=llm_suggestions())
    persist_cycle(d, run, res, cfg=cfg(), snapshot_run_id=run, trigger="manual")
    return d, run, res


def picks(res):
    return {r.lane: [(p.c.tmdb_id, p.score) for p in r.picks] for r in res}


def test_picks_are_unchanged_by_friendly_names(tmp_path):
    _, _, plain = record(tmp_path, snapshot())
    _, _, named = record(tmp_path / "b", friendly_snapshot(), DB((tmp_path / "b").mkdir() or tmp_path / "b" / "e.db"))
    assert picks(plain) == picks(named) and any(picks(plain).values())


def test_seed_viewers_recorded_and_shown_by_friendly_name(tmp_path):
    d, run, _ = record(tmp_path, friendly_snapshot())
    rows = d.conn.execute("SELECT DISTINCT user_name, display_name FROM seed_user WHERE run_id = ?", (run,)).fetchall()
    assert rows and all(r["display_name"] == FRIENDLY[r["user_name"]] for r in rows)
    c = d.conn.execute("SELECT c.media_type, c.tmdb_id FROM candidate c JOIN candidate_seed s ON s.run_id = c.run_id"
                       " AND s.lane = c.lane AND s.cand_tmdb_id = c.tmdb_id WHERE c.run_id = ? AND c.outcome = 'picked'"
                       " LIMIT 1", (run,)).fetchone()
    seeds = explain(d, run_id=run, media_type=c[0], tmdb_id=c[1])["seeds"]
    shown = {n for s in seeds for n in s["finished_by"] + s["engaged_by"]}
    assert shown and shown <= set(FRIENDLY.values())                  # never the usernames
    top = max(seeds, key=lambda s: s["weight"])
    if top["finished_by"]:                                           # the reason names the top seed's finishers
        reason = display_reason(seeds, "stored", max_len=200)
        assert any(n in reason for n in FRIENDLY.values()) and not any(u in reason.split() for u in FRIENDLY)


def test_older_runs_get_friendly_names_from_later_data(tmp_path):
    """A run recorded before friendly names (or a backfill) shows them once any later run has them."""
    d, old, _ = record(tmp_path, snapshot())
    assert d.conn.execute("SELECT COUNT(*) FROM seed_user WHERE run_id = ? AND display_name IS NOT NULL", (old,)).fetchone()[0] == 0
    record(tmp_path, friendly_snapshot(), d)                         # the next run carries friendly names
    c = d.conn.execute("SELECT c.media_type, c.tmdb_id FROM candidate c JOIN candidate_seed s ON s.run_id = c.run_id"
                       " AND s.lane = c.lane AND s.cand_tmdb_id = c.tmdb_id WHERE c.run_id = ? AND c.outcome = 'picked'"
                       " LIMIT 1", (old,)).fetchone()
    seeds = explain(d, run_id=old, media_type=c[0], tmdb_id=c[1])["seeds"]
    names = {n for s in seeds for n in s["finished_by"]}
    assert names and names <= set(FRIENDLY.values())


def test_viewer_name_uses_the_lookup_then_the_recorded_name():
    names = {7: "Priya"}
    assert viewer_name(names, 7, "priya_r93") == "Priya"
    assert viewer_name(names, 8, "kai_l") == "kai_l"                 # no friendly name known: the username
    assert viewer_name(names, None, None) == "a Plex account (name unknown)"


def test_responders_shown_by_friendly_name(tmp_path):
    d, run, _ = record(tmp_path, friendly_snapshot())
    uid = d.conn.execute("SELECT plex_user_id FROM seed_user WHERE run_id = ? AND user_name = 'priya'", (run,)).fetchone()[0]
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (?, 'priya_seerr', '9', 'seerr')", (uid,))
    assert display_names(d)[uid] == "Priya"                          # the friendly name beats Seerr's
    c = d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = 'picked' LIMIT 1", (run,)).fetchone()
    rid = d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                         " added_at, status) VALUES (?, ?, ?, ?, ?, 0.5, '[]', '{}', ?, 'added')",
                         (run, c["lane"], c["media_type"], c["tmdb_id"], c["title"], time.time())).lastrowid
    now = time.time()
    d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, plex_user_id, answer, created_at, updated_at)"
                   " VALUES ('dm', 1, ?, '9', ?, 'loved', ?, ?)", (rid, uid, now, now))
    d.conn.commit()
    assert explain(d, rec_id=rid)["feedback"][0]["viewer"] == "Priya"
    from recommender.console.graph import pick_graph
    labels = {n["data"]["label"] for n in pick_graph(d, rid)["nodes"] if n["data"]["kind"] == "viewer"}
    assert "Priya" in labels and "priya" not in labels and "priya_seerr" not in labels


def test_collect_keeps_the_friendly_name(tmp_path, monkeypatch):
    """The snapshot's plays carry Tautulli's friendly_name next to the username."""
    row = {"user_id": 7, "user": "priya_r93", "friendly_name": "Priya", "date": 1, "percent_complete": 100,
           "watched_status": 1, "rating_key": 5, "media_type": "movie", "title": "T", "grandparent_title": "",
           "play_duration": 6000, "duration": 6000, "parent_media_index": None, "media_index": None}
    empty = SimpleNamespace(tags=lambda: {}, movies=lambda: [], series=lambda: [], exclusions=lambda: [])
    clients = SimpleNamespace(plex=SimpleNamespace(section_items=lambda sid: []), radarr=empty, sonarr=empty,
                              seerr=SimpleNamespace(requests=lambda: []), provider=None, tmdb=None,
                              tautulli=SimpleNamespace(history=lambda sid, after: [dict(row)]))
    monkeypatch.setattr(collect_mod.Resolver, "resolve_play",
                        lambda self, p: SimpleNamespace(tmdb_id=99, media_type="movie", source="test"))
    c = cfg()
    c.plex_sections = {"1": "movies"}
    snap = collect_mod.collect(c, clients, DB(tmp_path / "e.db"))
    assert [(p["user"], p["friendly_name"]) for p in snap["plays"]] == [("priya_r93", "Priya")]


# ---- first-pass additions by the test engineer ----

import pytest

from recommender import archive
from recommender.archive import Recorder
from recommender.explain import replay
from recommender.feedback.digest_render import safe
from recommender.llm import build_prompt
from recommender.profile import build_profiles


def _picked(d, run):
    return d.conn.execute("SELECT c.media_type, c.tmdb_id FROM candidate c WHERE c.run_id = ? AND c.outcome = 'picked'"
                          " AND EXISTS (SELECT 1 FROM candidate_seed s WHERE s.run_id = c.run_id AND s.lane = c.lane"
                          " AND s.cand_tmdb_id = c.tmdb_id)", (run,)).fetchall()


def test_replay_identical_with_friendly_names(tmp_path):
    """A recorded run whose snapshot carries friendly names replays to the same picks."""
    snap = friendly_snapshot()
    d = DB(tmp_path / "engine.db")
    snap_run = d.start_run("collect")
    d.save_snapshot(snap_run, snap)
    run = d.start_run("run")
    tmdb = Tmdb("k", d, transport=fixture_transport([]), retries=0)
    rec = Recorder()
    tmdb.recorder = rec
    live = run_cycle(cfg(), snap, tmdb, d, None, today=TODAY, recommended=recommended(), llm_suggestions=llm_suggestions())
    tmdb.recorder = None
    persist_cycle(d, run, live, cfg=cfg(), snapshot_run_id=snap_run, trigger="manual")
    archive.save(d, run, rec)
    d.finish_run(run, "ok")
    res = replay(d, run)
    assert res.identical, res.diff()
    assert all(v["recorded"] for v in res.lanes.values())


def test_old_snapshot_without_friendly_name_key(tmp_path):
    """Snapshots from before T24b have no friendly_name key: no crash, display_name NULL, usernames shown."""
    assert all("friendly_name" not in p for p in snapshot()["plays"])
    d, run, _ = record(tmp_path, snapshot())
    assert d.conn.execute("SELECT COUNT(*) FROM seed_user WHERE run_id = ?", (run,)).fetchone()[0] > 0
    assert d.conn.execute("SELECT COUNT(*) FROM seed_user WHERE display_name IS NOT NULL").fetchone()[0] == 0
    c = _picked(d, run)[0]
    seeds = explain(d, run_id=run, media_type=c[0], tmdb_id=c[1])["seeds"]
    shown = {n for s in seeds for n in s["finished_by"] + s["engaged_by"]}
    assert shown and shown <= set(FRIENDLY)                           # the recorded usernames


def test_llm_prompt_never_contains_friendly_names(tmp_path):
    d = DB(tmp_path / "engine.db")
    snap = friendly_snapshot()
    for p in snap["plays"]:
        p["friendly_name"] = "ZZQ-" + p["user"]
    profiles = build_profiles(snap, Tmdb("k", d, transport=fixture_transport([]), retries=0))
    assert profiles
    assert any(v.display_name for pr in profiles.values() for s in pr.seeds for v in s.viewers)   # non-vacuous
    for lane, pr in profiles.items():
        prompt = build_prompt(lane, pr, 5)
        assert "ZZQ" not in prompt
        assert not any(u in prompt for u in FRIENDLY if len(u) > 3 and f"{u} " in prompt)


def test_hostile_friendly_name_is_escaped_in_the_digest_text(tmp_path):
    d, run, _ = record(tmp_path, friendly_snapshot())
    hostile = "**Bo** @everyone"
    d.conn.execute("UPDATE seed_user SET display_name = ?", (hostile,))
    d.conn.commit()
    for c in _picked(d, run):
        seeds = explain(d, run_id=run, media_type=c[0], tmdb_id=c[1])["seeds"]
        raw = display_reason(seeds, "stored", max_len=500)
        if hostile in raw or "Bo" in raw:
            out = safe(raw)
            assert "@everyone" not in out and "**Bo**" not in out
            return
    pytest.fail("no pick reason named a viewer")


def test_shared_friendly_name_is_still_two_graph_nodes(tmp_path):
    from recommender.console.graph import pick_graph
    d, run, _ = record(tmp_path, friendly_snapshot())
    d.conn.execute("UPDATE seed_user SET display_name = 'Sam'")
    d.conn.commit()
    ids = {r[0] for r in d.conn.execute("SELECT plex_user_id FROM seed_user WHERE run_id = ?", (run,))}
    assert len(ids) >= 2
    c = d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = 'picked'", (run,)).fetchall()
    best = 0
    for cand in c:
        rid = d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                             " added_at, status) VALUES (?, ?, ?, ?, ?, 0.5, '[]', '{}', ?, 'added')",
                             (run, cand["lane"], cand["media_type"], cand["tmdb_id"], cand["title"], time.time())).lastrowid
        viewers = [n["data"] for n in pick_graph(d, rid)["nodes"] if n["data"]["kind"] == "viewer"]
        if len(viewers) >= 2:
            assert all(v["label"] == "Sam" for v in viewers)
            assert len({v["id"] for v in viewers}) == len(viewers)
            best = len(viewers)
            break
    assert best >= 2, "no pick had two viewers to compare"


def test_latest_friendly_name_wins_when_it_changes(tmp_path):
    d, first, _ = record(tmp_path, friendly_snapshot())
    snap = snapshot()
    for p in snap["plays"]:
        p["friendly_name"] = "Priya Renamed" if p["user"] == "priya" else FRIENDLY.get(p["user"])
    record(tmp_path, snap, d)
    uid = d.conn.execute("SELECT plex_user_id FROM seed_user WHERE user_name = 'priya' LIMIT 1").fetchone()[0]
    assert display_names(d)[uid] == "Priya Renamed"
    c = _picked(d, first)[0]                                         # the older run shows the newer name
    seeds = explain(d, run_id=first, media_type=c[0], tmdb_id=c[1])["seeds"]
    shown = {n for s in seeds for n in s["finished_by"] + s["engaged_by"]}
    assert "Priya" not in shown


@pytest.mark.parametrize("value", ["", None])
def test_empty_friendly_name_is_none(tmp_path, monkeypatch, value):
    row = {"user_id": 7, "user": "priya_r93", "friendly_name": value, "date": 1, "percent_complete": 100,
           "watched_status": 1, "rating_key": 5, "media_type": "movie", "title": "T", "grandparent_title": "",
           "play_duration": 6000, "duration": 6000, "parent_media_index": None, "media_index": None}
    empty = SimpleNamespace(tags=lambda: {}, movies=lambda: [], series=lambda: [], exclusions=lambda: [])
    clients = SimpleNamespace(plex=SimpleNamespace(section_items=lambda sid: []), radarr=empty, sonarr=empty,
                              seerr=SimpleNamespace(requests=lambda: []), provider=None, tmdb=None,
                              tautulli=SimpleNamespace(history=lambda sid, after: [dict(row)]))
    monkeypatch.setattr(collect_mod.Resolver, "resolve_play",
                        lambda self, p: SimpleNamespace(tmdb_id=99, media_type="movie", source="test"))
    c = cfg()
    c.plex_sections = {"1": "movies"}
    snap = collect_mod.collect(c, clients, DB(tmp_path / "e.db"))
    assert snap["plays"][0]["friendly_name"] is None


def test_profile_empty_friendly_name_ignored():
    """build_profiles treats a falsy friendly_name as absent (display_name stays None)."""
    snap = snapshot()
    for p in snap["plays"]:
        p["friendly_name"] = ""
    from tempfile import TemporaryDirectory
    from pathlib import Path
    with TemporaryDirectory() as t:
        d = DB(Path(t) / "e.db")
        profiles = build_profiles(snap, Tmdb("k", d, transport=fixture_transport([]), retries=0))
        assert all(v.display_name is None for pr in profiles.values() for s in pr.seeds for v in s.viewers)



def test_precedence_without_friendly_names_uses_the_username_not_seerr(tmp_path):
    """No friendly name recorded yet: the play's username, never Seerr's string (it can be an email)."""
    d, run, _ = record(tmp_path, snapshot())
    uid = d.conn.execute("SELECT plex_user_id FROM seed_user WHERE run_id = ? AND user_name = 'priya'", (run,)).fetchone()[0]
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (?, 'priya@example.com', '9', 'seerr')", (uid,))
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (999, 'NoPlays', '8', 'seerr')")
    d.conn.commit()
    names = display_names(d)
    assert names[uid] == "priya" and names[999] == "NoPlays"           # Seerr only for people without plays


def test_one_person_named_once_after_a_username_change(tmp_path):
    d, run, _ = record(tmp_path, friendly_snapshot())
    row = d.conn.execute("SELECT * FROM seed_user WHERE run_id = ? AND finished = 1 LIMIT 1", (run,)).fetchone()
    d.conn.execute("INSERT INTO seed_user (run_id, lane, media_type, tmdb_id, plex_user_id, user_name, engagement, finished,"
                   " share, display_name) VALUES (?, ?, ?, ?, ?, 'old_handle', 0.1, 0, 0.0, ?)",
                   (run, row["lane"], row["media_type"], row["tmdb_id"], row["plex_user_id"], row["display_name"]))
    d.conn.commit()
    c = d.conn.execute("SELECT c.media_type, c.tmdb_id FROM candidate c JOIN candidate_seed s ON s.run_id = c.run_id"
                       " AND s.lane = c.lane AND s.cand_tmdb_id = c.tmdb_id AND s.seed_tmdb_id = ? WHERE c.run_id = ?"
                       " AND c.lane = ? LIMIT 1", (row["tmdb_id"], run, row["lane"])).fetchone()
    seed = next(s for s in explain(d, run_id=run, media_type=c[0], tmdb_id=c[1])["seeds"] if s["tmdb_id"] == row["tmdb_id"])
    everyone = seed["finished_by"] + seed["engaged_by"]
    assert everyone.count(row["display_name"]) == 1 and row["display_name"] in seed["finished_by"]


def test_latest_name_follows_the_data_not_the_run_id(tmp_path):
    """A dry run over an old snapshot (a higher run id, older data) doesn't bring back an old name."""
    d, newer, _ = record(tmp_path, friendly_snapshot())
    uid = d.conn.execute("SELECT plex_user_id FROM seed_user WHERE run_id = ? AND user_name = 'priya'", (newer,)).fetchone()[0]
    old_snap_run = d.conn.execute("INSERT INTO run (started_at, kind, status) VALUES (1, 'collect', 'ok')").lastrowid
    d.conn.execute("UPDATE run SET id = 0 WHERE id = ?", (old_snap_run,))            # an older snapshot
    dry = d.conn.execute("INSERT INTO run (started_at, kind, status, snapshot_run_id) VALUES (2, 'dry-run', 'ok', 0)").lastrowid
    d.conn.execute("INSERT INTO seed_user (run_id, lane, media_type, tmdb_id, plex_user_id, user_name, finished, display_name)"
                   " VALUES (?, 'movie', 'movie', 1, ?, 'priya', 1, 'Old Priya')", (dry, uid))
    d.conn.commit()
    assert dry > newer and display_names(d)[uid] == "Priya"


def test_collect_maps_a_missing_or_empty_friendly_name_to_none(tmp_path, monkeypatch):
    for value in (None, ""):
        row = {"user_id": 7, "user": "u", "date": 1, "percent_complete": 100, "watched_status": 1, "rating_key": 5,
               "media_type": "movie", "title": "T", "grandparent_title": "", "play_duration": 1, "duration": 1,
               "parent_media_index": None, "media_index": None}
        if value is not None:
            row["friendly_name"] = value
        empty = SimpleNamespace(tags=lambda: {}, movies=lambda: [], series=lambda: [], exclusions=lambda: [])
        clients = SimpleNamespace(plex=SimpleNamespace(section_items=lambda sid: []), radarr=empty, sonarr=empty,
                                  seerr=SimpleNamespace(requests=lambda: []), provider=None, tmdb=None,
                                  tautulli=SimpleNamespace(history=lambda sid, after, r=row: [dict(r)]))
        monkeypatch.setattr(collect_mod.Resolver, "resolve_play",
                            lambda self, p: SimpleNamespace(tmdb_id=99, media_type="movie", source="test"))
        c = cfg()
        c.plex_sections = {"1": "movies"}
        assert collect_mod.collect(c, clients, DB(tmp_path / f"e{value!r}.db"))["plays"][0]["friendly_name"] is None
