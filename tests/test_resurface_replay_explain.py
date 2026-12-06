"""resurface T11: replay reproduces the resurfaced choice; explain shows a resurfaced title from its own rows."""

import copy
import json

import pytest
from cycle_fixture import TODAY, fixture_transport, llm_suggestions, recommended, snapshot
from test_replay import cfg as rcfg

from recommender import archive, explain
from recommender import resurface_run as rzr
from recommender import resurface_store as rs
from recommender.archive import Recorder
from recommender.clients.tmdb import Tmdb
from recommender.config import Config
from recommender.db import DB
from recommender.feedback.store import FeedbackStore
from recommender.lineage import persist_cycle
from recommender.pipeline import run_cycle
from recommender.rules import PickRules

OLD = 1_000_000_000


def world_snapshot():
    s = copy.deepcopy(snapshot())
    for role, items in s["library"].items():
        for it in items:
            it["added_at"] = OLD
    have = {m["tmdb_id"] for m in s["radarr"]}
    s["radarr"] += [{"added": "2020-01-01", "file_added": None, "has_file": True, "id": 500 + i, "size": 1, "tags": [],
                     "title": it["title"], "tmdb_id": it["tmdb_id"], "year": 2020}
                    for i, it in enumerate(s["library"]["movies"]) if it["tmdb_id"] not in have]
    for e in s["sonarr"]:
        e.update(s1_files=8, s1_total=8)
    s["kids"] = {"keys": [], "unresolved": 0, "rating_keys": []}
    s["collections"] = {sid: [{"rating_key": f"ls{sid}", "title": "X - Leaving Soon", "home": False, "kind": "leaving_soon"}]
                        for sid in ("1", "2", "3", "4")}
    s["collection_members"] = {f"ls{sid}": [] for sid in ("1", "2", "3", "4")}
    s["labels"] = {"keep": []}
    s["started_before_window"] = []
    return s


def config():
    return Config.model_validate({**rcfg().model_dump(mode="json"),
                                  "plex_sections": {"1": "movies", "2": "tv", "3": "anime", "4": "anime_movies"}})


def recorded(tmp_path, *, resurface=True):
    c = config()
    d = DB(tmp_path / "engine.db")
    snap = world_snapshot()
    snap_run = d.start_run("collect")
    d.save_snapshot(snap_run, snap)
    run = d.start_run("run")
    tmdb = Tmdb("k", d, transport=fixture_transport([]), retries=0)
    rec = Recorder()
    tmdb.recorder = rec
    live = run_cycle(c, snap, tmdb, d, None, today=TODAY, recommended=recommended(), llm_suggestions=llm_suggestions())
    res = None
    if resurface:
        started = d.conn.execute("SELECT started_at FROM run WHERE id = ?", (run,)).fetchone()[0]
        res = rzr.select(c, d, snap, live, tmdb, PickRules(), today=TODAY, run_ts=started)
    tmdb.recorder = None
    persist_cycle(d, run, live, cfg=c, snapshot_run_id=snap_run, trigger="manual")
    archive.save(d, run, rec)
    if res is not None:
        rzr.finish(c, d, FeedbackStore(d), run, res, live=False)
    d.finish_run(run, "ok")
    return d, run, res


def test_replay_reproduces_resurfaced(tmp_path):
    d, run, res = recorded(tmp_path)
    assert res.outcome == "chosen"
    out = explain.replay(d, run)
    assert out.identical, out.diff()
    assert out.resurface["recorded"] == out.resurface["replayed"] != []


def test_replay_detects_changed_resurfaced(tmp_path):
    d, run, res = recorded(tmp_path)
    d.conn.execute("UPDATE resurface_candidate SET outcome = 'eligible' WHERE run_id = ?", (run,))
    d.conn.execute("UPDATE resurface_candidate SET outcome = 'chosen' WHERE run_id = ? AND rowid = (SELECT MAX(rowid)"
                   " FROM resurface_candidate WHERE run_id = ?)", (run, run))
    d.conn.commit()
    out = explain.replay(d, run)
    assert not out.identical and any(x.startswith("resurfaced:") for x in out.diff())


def test_replay_pre_v9_not_recorded(tmp_path):
    d, run, _ = recorded(tmp_path, resurface=False)
    out = explain.replay(d, run)
    assert out.identical and out.resurface == "not recorded for this run"


def _resurfaced_rec(d, run, res):
    ch = res.selected.choices[0]
    e = ch.eligible
    return rs.record_pick(d.conn, rs.Pick(run_id=run, lane=e.lane, media_type=e.media_type, tmdb_id=e.tmdb_id,
                                          title=e.title, score=ch.scored.score, reason=ch.scored.reason,
                                          features=dict(ch.scored.features), arr_id=e.arr_id, cycle_pos=ch.cycle_pos,
                                          lane_wanted="tv", source="request", marked_at=OLD + 200 * 86400,
                                          requested_by=[7001], plex_rating_key=e.rating_keys[0], plex_added_at=OLD,
                                          maintainerr="kept_label"))


def test_explain_resurface_block(tmp_path):
    d, run, res = recorded(tmp_path)
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, source) VALUES (7001, 'Sam', 'seerr')")
    rid = _resurfaced_rec(d, run, res)
    d.conn.commit()
    x = explain.explain(d, rec_id=rid)
    assert set(x) == set(explain.KEYS) and x["outcome"] == "resurfaced"
    r = x["resurface"]
    assert (r["source"], r["requested_by"], r["days_on_server"], r["maintainerr"]) == ("request", ["Sam"], 200, "kept_label")
    assert r["library_wanted"] == "TV" and isinstance(x["runners_up"], (list, str))
    assert x["sources"] == [{"source": "resurface", "meaning": "already on Plex: resurfaced"}]
    assert x["rank"]["rank"] == res.selected.choices[0].scored.rank


def test_explain_never_reads_candidate_rows_for_the_pick(tmp_path):
    d, run, res = recorded(tmp_path)
    rid = _resurfaced_rec(d, run, res)
    d.conn.commit()
    e = res.selected.choices[0].eligible
    cand = d.conn.execute("SELECT outcome FROM candidate WHERE run_id = ? AND tmdb_id = ?", (run, e.tmdb_id)).fetchone()
    x = explain.explain(d, rec_id=rid)
    assert x["drop_reason"] == "not dropped" and x["outcome"] == "resurfaced"
    assert cand is None or cand[0] == "dropped"                       # the cycle's row says already_have; ignored


def test_explain_seeds_from_resurface_json_with_finishers(tmp_path):
    d, run, res = recorded(tmp_path)
    rid = _resurfaced_rec(d, run, res)
    d.conn.commit()
    x = explain.explain(d, rec_id=rid)
    seeds = json.loads(d.conn.execute("SELECT seeds FROM resurface_candidate WHERE run_id = ? AND outcome = 'chosen'",
                                      (run,)).fetchone()[0])
    if seeds:
        assert isinstance(x["seeds"], list) and {s["tmdb_id"] for s in x["seeds"]} == {e["seed_tmdb_id"] for e in seeds}
        assert all("finished_by" in s for s in x["seeds"])
    else:
        assert x["seeds"].startswith(explain.NO_SEEDS)


def test_explain_keys_contract_and_new_pick_unchanged(tmp_path):
    d, run, res = recorded(tmp_path)
    pick = d.conn.execute("SELECT media_type, tmdb_id FROM candidate WHERE run_id = ? AND outcome = 'picked' LIMIT 1",
                          (run,)).fetchone()
    x = explain.explain(d, run_id=run, media_type=pick[0], tmdb_id=pick[1])
    assert set(x) == set(explain.KEYS) and x["resurface"] == "not resurfaced" and x["outcome"] == "picked"
    rid = _resurfaced_rec(d, run, res)
    d.conn.execute("DELETE FROM resurface_candidate")
    d.conn.commit()
    y = explain.explain(d, rec_id=rid)
    assert set(y) == set(explain.KEYS) and "the resurfaced pool for this run isn't recorded" in y["gaps"]


def test_cli_replay_prints_resurfaced_line(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace

    from recommender import cli
    d, run, res = recorded(tmp_path)
    monkeypatch.setattr(cli, "load_config", lambda path: SimpleNamespace(db_path=tmp_path / "engine.db"))
    assert cli.cmd_replay(SimpleNamespace(config=None, run_id=run)) == 0
    out = capsys.readouterr().out
    assert "resurfaced: same [[" in out


@pytest.mark.parametrize("outcome", ["topoff", "off", "failed"])
def test_replay_not_evaluated_outcomes(tmp_path, outcome):
    d, run, res = recorded(tmp_path)
    d.conn.execute("UPDATE resurface_run SET outcome = ? WHERE run_id = ?", (outcome, run))
    d.conn.commit()
    out = explain.replay(d, run)
    assert out.identical and out.resurface == f"not evaluated ({outcome})"


def test_replay_malformed_inputs_unavailable(tmp_path):
    d, run, res = recorded(tmp_path)
    d.conn.execute("UPDATE resurface_run SET inputs = '{not json' WHERE run_id = ?", (run,))
    d.conn.commit()
    with pytest.raises(explain.ReplayUnavailable):
        explain.replay(d, run)
