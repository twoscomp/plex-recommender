"""T14: `explain` returns one dict for the CLI and the console's why page (M1.4), with explicit gaps (M1.5)."""

import json
import time

import pytest
from test_replay import cfg, recorded_run

from recommender import cli
from recommender.db import DB
from recommender.explain import NO_LINEAGE_GAPS, explain, render
from recommender.lineage import persist_cycle


def _picked(d, run):
    return d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = 'picked' ORDER BY lane, pick_rank"
                          " LIMIT 1", (run,)).fetchone()


def _add_rec(d, run, cand, status="added"):
    return d.conn.execute(
        "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources, reason, features,"
        " added_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (run, cand["lane"], cand["media_type"], cand["tmdb_id"], cand["title"], cand["year"], cand["score"] or 0.5,
         cand["sources"] or '["discover"]', cand["reason"], cand["features"] or "{}", time.time(), status)).lastrowid


def test_explain_feature_contributions_and_rank(tmp_path):
    d, run, live = recorded_run(tmp_path)
    p = _picked(d, run)
    out = explain(d, run_id=run, media_type=p["media_type"], tmdb_id=p["tmdb_id"])
    weights = cfg().scoring.weights
    feats = out["features"]
    assert {f["feature"] for f in feats} == set(json.loads(p["features"]))
    for f in feats:
        assert f["weight"] == weights[f["feature"]] and f["contribution"] == pytest.approx(f["weight"] * f["value"], abs=1e-5)
    contribs = [abs(f["contribution"]) for f in feats]
    assert contribs == sorted(contribs, reverse=True)             # biggest contributor first
    ranked = d.conn.execute("SELECT COUNT(*) FROM candidate WHERE run_id = ? AND lane = ? AND rank IS NOT NULL",
                            (run, p["lane"])).fetchone()[0]
    assert out["rank"] == {"rank": p["rank"], "of": ranked} and ranked > 1
    assert out["outcome"] == "picked" and out["pick"]["order"] == p["pick_rank"]
    assert out["runners_up"] and all(r["rank"] > 0 for r in out["runners_up"])
    assert out["lineage"] == "native" and out["gaps"] == []


def test_explain_seeds_carry_weight_and_viewer_names(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    cand = d.conn.execute(
        "SELECT c.* FROM candidate c JOIN candidate_seed s ON s.run_id = c.run_id AND s.lane = c.lane"
        " AND s.cand_tmdb_id = c.tmdb_id WHERE c.run_id = ? AND c.outcome = 'picked' LIMIT 1", (run,)).fetchone()
    assert cand is not None                                      # the fixture has seed-led picks
    out = explain(d, run_id=run, media_type=cand["media_type"], tmdb_id=cand["tmdb_id"])
    seeds = out["seeds"]
    assert isinstance(seeds, list) and seeds
    assert [s["weight"] for s in seeds] == sorted((s["weight"] for s in seeds), reverse=True)
    assert all(s["title"] for s in seeds)
    assert any(s["finished_by"] for s in seeds) and all(not set(s["finished_by"]) & set(s["engaged_by"]) for s in seeds)


def test_backfill_gaps_rendered_not_blank(tmp_path):
    """A run recorded before lineage: what the stored data allows, plus explicit gap messages (M1.5)."""
    d = DB(tmp_path / "engine.db")
    run = d.start_run("run")                                     # no lineage at all (pre-v4 run)
    rec = d.conn.execute(
        "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources, reason, features,"
        " added_at, status) VALUES (?, 'movie', 'movie', 77, 'Old Pick', 2024, 0.61, '[\"seed_recs\"]', 'Because X',"
        " '{\"quality\": 0.8, \"taste\": 0.4}', ?, 'imported')", (run, time.time())).lastrowid
    out = explain(d, rec_id=rec)
    for key in ("seeds", "rank", "runners_up"):
        assert isinstance(out[key], str) and "not recorded" in out[key]
    assert out["gaps"] == NO_LINEAGE_GAPS + ["feature weights not recorded for this run"] and out["lineage"] == "none"
    assert out["features"][0]["feature"] == "quality" and out["features"][0]["weight"] is None   # values only
    assert out["reason"] == "Because X" and out["added"]["status"] == "imported"
    text = render(out)
    assert "Seeds: seed weights not recorded for this run" in text and "Gap: runners-up not recorded" in text
    assert out["pick"].startswith("picked") and out["year"] == 2024


def test_backfilled_run_lists_its_gaps(tmp_path):
    d, run, live = recorded_run(tmp_path)
    persist_cycle(d, run, live, cfg=cfg(), snapshot_run_id=1, trigger="manual", lineage="backfill",
                  gaps=["LLM suggestions reconstructed from cache"])
    p = _picked(d, run)
    out = explain(d, run_id=run, media_type=p["media_type"], tmdb_id=p["tmdb_id"])
    assert out["lineage"] == "backfill" and out["gaps"] == ["LLM suggestions reconstructed from cache"]
    assert "Gap: LLM suggestions reconstructed from cache" in render(out)


def test_explain_same_title_in_two_lanes_prefers_the_pick(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    p = _picked(d, run)
    d.conn.execute("INSERT INTO candidate (run_id, lane, media_type, tmdb_id, title, outcome, drop_reason)"
                   " VALUES (?, 'zz_other', ?, ?, ?, 'dropped', 'already_in_library')",
                   (run, p["media_type"], p["tmdb_id"], p["title"]))
    d.conn.commit()
    out = explain(d, run_id=run, media_type=p["media_type"], tmdb_id=p["tmdb_id"])
    assert out["lane"] == p["lane"] and out["outcome"] == "picked" and out["other_lanes"] == ["zz_other"]


def test_explain_dropped_title_says_why(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    c = d.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND outcome = 'dropped' LIMIT 1", (run,)).fetchone()
    out = explain(d, run_id=run, media_type=c["media_type"], tmdb_id=c["tmdb_id"])
    assert out["outcome"] == "dropped" and out["drop_reason"] == c["drop_reason"]
    assert out["features"] == f"not scored: dropped ({c['drop_reason']})"
    assert out["rank"].startswith("not ranked") and out["added"].startswith("not added")
    assert f"Dropped: {c['drop_reason']}" in render(out)


def test_anticipated_source_wording_and_seedless_pick(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    p = _picked(d, run)
    d.conn.execute("UPDATE candidate SET sources = '[\"anticipated\"]' WHERE run_id = ? AND lane = ? AND tmdb_id = ?",
                   (run, p["lane"], p["tmdb_id"]))
    d.conn.execute("DELETE FROM candidate_seed WHERE run_id = ? AND lane = ? AND cand_tmdb_id = ?",
                   (run, p["lane"], p["tmdb_id"]))
    d.conn.commit()
    out = explain(d, run_id=run, media_type=p["media_type"], tmdb_id=p["tmdb_id"])
    assert out["sources"] == [{"source": "anticipated", "meaning": "admitted as an anticipated sequel"}]
    assert out["seeds"] == "no seed titles led here: found by admitted as an anticipated sequel"


def test_explain_feedback_with_names_and_anonymous(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    p = _picked(d, run)
    rec = _add_rec(d, run, p)
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (5, 'Sam', '111', 'seerr')")
    now = time.time()
    for plex, answer in ((5, "loved"), (None, "meh")):
        d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, media_type, tmdb_id, discord_user_id, plex_user_id,"
                       " answer, created_at, updated_at) VALUES ('dm', 1, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (rec, p["media_type"], p["tmdb_id"], str(100 + (plex or 0)), plex, answer, now, now))
    d.conn.commit()
    out = explain(d, rec_id=rec)
    assert [(f["viewer"], f["answer"]) for f in out["feedback"]] == [("Sam", "loved"), ("someone (not linked)", "meh")]
    assert out["rec_id"] == rec and out["added"]["status"] == "added"
    assert "Sam: loved (dm)" in render(out)


def test_explain_cli_json_matches_function(tmp_path, monkeypatch, capsys):
    d, run, _ = recorded_run(tmp_path)
    p = _picked(d, run)
    monkeypatch.setattr(cli, "load_config", lambda path: cfg(data_dir=str(tmp_path)))
    assert cli.main(["explain", "--run", str(run), "--title-id", f"{p['media_type']}:{p['tmdb_id']}", "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == json.loads(json.dumps(explain(d, run_id=run, media_type=p["media_type"], tmdb_id=p["tmdb_id"])))
    assert cli.main(["explain", "--run", str(run), "--title-id", f"{p['media_type']}:{p['tmdb_id']}"]) == 0
    assert p["title"] in capsys.readouterr().out


def test_explain_cli_errors(tmp_path, monkeypatch, capsys):
    DB(tmp_path / "engine.db")
    monkeypatch.setattr(cli, "load_config", lambda path: cfg(data_dir=str(tmp_path)))
    assert cli.main(["explain", "--rec", "9"]) == 2
    assert "no recommendation 9" in capsys.readouterr().err
    for bad in (["explain"], ["explain", "--run", "1", "--title-id", "film:x"],
                ["explain", "--rec", "1", "--run", "1", "--title-id", "movie:1"]):
        assert cli.main(bad) == 2                                # usage errors: 2, like lookups


def test_explain_unknown_title_in_unrecorded_run(tmp_path):
    d = DB(tmp_path / "engine.db")
    run = d.start_run("run")
    out = explain(d, run_id=run, media_type="movie", tmdb_id=5)
    assert out["outcome"] == "unknown" and "this title isn't in the run's records" in out["gaps"]



# --- T14 review fixes -----------------------------------------------------------------------------
from recommender.explain import KEYS  # noqa: E402


def _all_shapes(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    shapes = {}
    for outcome in ("picked", "ranked", "dropped"):
        c = d.conn.execute("SELECT media_type, tmdb_id FROM candidate WHERE run_id = ? AND outcome = ? LIMIT 1",
                           (run, outcome)).fetchone()
        shapes[outcome] = explain(d, run_id=run, media_type=c[0], tmdb_id=c[1])
    shapes["unknown"] = explain(d, run_id=run, media_type="movie", tmdb_id=1)
    assert shapes["unknown"]["outcome"] == "unknown"             # movie 1 isn't a fixture candidate
    old = d.start_run("run")
    rid = d.conn.execute(
        "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources, reason, features,"
        " added_at, status) VALUES (?, 'movie', 'movie', 5, 'Old', NULL, 0.5, '[]', NULL, '{}', ?, 'added')",
        (old, time.time())).lastrowid
    shapes["no_lineage"] = explain(d, rec_id=rid)
    assert shapes["no_lineage"]["sources"] == "sources not recorded"
    gap_run = d.start_run("run")                                  # record_lineage's failure mark
    d.conn.execute("UPDATE run SET lineage = 'none', lineage_gaps = '[\"lineage not recorded\"]' WHERE id = ?", (gap_run,))
    d.conn.commit()
    shapes["lineage_failed"] = explain(d, run_id=gap_run, media_type="movie", tmdb_id=5)
    return shapes


def test_every_shape_has_the_same_keys_and_nothing_blank(tmp_path):
    for name, out in _all_shapes(tmp_path).items():
        assert tuple(out) == KEYS, name
        for k, v in out.items():
            assert v != "" and (v is not None or k == "rec_id"), (name, k)
        assert not any(g.startswith("explain:") for g in out["gaps"]), name   # no bug-blanks filled
        json.dumps(out)
        assert "None" not in render(out), name


def test_lineage_failed_run_says_so(tmp_path):
    out = _all_shapes(tmp_path)["lineage_failed"]
    assert out["gaps"][0] == "lineage not recorded" and "seed weights not recorded for this run" in out["gaps"]
    assert out["outcome"] == "unknown"


def test_missing_weight_counts_as_zero_and_ranks_last(tmp_path):
    weights = {"quality": 1.0}                                    # a partial YAML override: others are 0 in scoring
    d, run, _ = recorded_run(tmp_path, cfg(scoring={"weights": weights}))
    p = _picked(d, run)
    feats = explain(d, run_id=run, media_type=p["media_type"], tmdb_id=p["tmdb_id"])["features"]
    assert feats[0]["feature"] == "quality"
    assert all(f["weight"] == 0.0 and f["contribution"] == 0.0 for f in feats[1:])


def test_feedback_viewer_without_name_isnt_called_unlinked(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    rec = _add_rec(d, run, _picked(d, run))
    now = time.time()
    d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, plex_user_id, answer, created_at,"
                   " updated_at) VALUES ('dm', 1, ?, '9', 77, 'loved', ?, ?)", (rec, now, now))
    d.conn.commit()
    assert explain(d, rec_id=rec)["feedback"][0]["viewer"] == "a Plex account (name unknown)"


def test_live_pick_without_recommendation_points_to_the_report(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    p = _picked(d, run)
    out = explain(d, run_id=run, media_type=p["media_type"], tmdb_id=p["tmdb_id"])
    assert out["added"] == "not added (see the run report)"     # a live run's pick whose add failed or was skipped
    assert out["run_started"][-6] in "+-"                        # ISO with offset



def test_a_blank_that_slips_through_is_filled_and_named(monkeypatch):
    from recommender import explain as ex
    out = {k: "x" for k in KEYS}
    out.update(rec_id=None, gaps=[], other_lanes=[], reason="", genres=[])
    fixed = ex._checked(out)
    assert fixed["reason"] == "not recorded for this run" and fixed["genres"] == "not recorded for this run"
    assert fixed["other_lanes"] == [] and fixed["rec_id"] is None
    assert fixed["gaps"] == ["explain: reason was blank (a bug; please report)",
                             "explain: genres was blank (a bug; please report)"]



def test_scored_title_with_no_genres_is_none_not_a_bug(tmp_path):
    d, run, _ = recorded_run(tmp_path)
    p = _picked(d, run)
    d.conn.execute("UPDATE candidate SET genres = '[]' WHERE run_id = ? AND lane = ? AND tmdb_id = ?",
                   (run, p["lane"], p["tmdb_id"]))
    d.conn.commit()
    out = explain(d, run_id=run, media_type=p["media_type"], tmdb_id=p["tmdb_id"])
    assert out["genres"] == "none" and not any(g.startswith("explain:") for g in out["gaps"])
