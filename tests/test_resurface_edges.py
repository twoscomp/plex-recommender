"""resurface T5-T10 first-pass gap tests: named tests the author's files lacked, plus edge cases. No network."""

import json
from types import SimpleNamespace

import pytest
from resurface_world import SECTIONS, DictTmdb, world
from test_lineage import cycle
from test_resurface_choose import ROT, elig, ranked_world, scored
from test_resurface_eligible import run as elig_run
from test_resurface_lifecycle import NOW, DAY, FakeArr as LcArr, cfg as lc_cfg, new_pick, resurfaced, snap as lc_snap
from test_resurface_mark import MOVIE, SHOW, FakeArr, mark
from test_resurface_mark import store  # noqa: F401  (fixture)
from test_resurface_wiring import config, env, rrow

from recommender import act, cli, lifecycle
from recommender import resurface_run as rzr
from recommender import resurface_store as rs
from recommender.db import DB
from recommender.resurface import choose


# --- choose: edge cases -------------------------------------------------------------------------------------
def test_per_week_2_only_one_library_has_a_title():
    r = ranked_world(movie=[1], tv=[], anime_tv=[], anime_movie=[])
    ch, nxt = choose(r, ROT, 0, 2, [])
    assert [(c.eligible.tmdb_id, c.cycle_pos) for c in ch] == [(1, 0)] and nxt == 1      # never the same title twice


def test_per_week_2_one_library_two_titles_takes_both_skipping_empty_turns():
    r = ranked_world(movie=[1, 2], tv=[], anime_tv=[], anime_movie=[])
    ch, nxt = choose(r, ROT, 0, 2, [])
    assert [(c.eligible.tmdb_id, c.lane_wanted, c.cycle_pos) for c in ch] == [(1, "movie", 0), (2, "tv", 2)]
    assert nxt == 3


def test_rotation_wraps_past_position_6():
    r = ranked_world(movie=[1, 2], tv=[11], anime_tv=[21], anime_movie=[31])
    ch, nxt = choose(r, ROT, 6, 2, [])
    assert [(c.eligible.lane, c.cycle_pos) for c in ch] == [("anime_movie", 6), ("movie", 0)] and nxt == 1
    ch, nxt = choose(ranked_world(movie=[1], tv=[], anime_tv=[], anime_movie=[]), ROT, 6, 1, [])
    assert (ch[0].cycle_pos, ch[0].lane_wanted, nxt) == (0, "anime_movie", 1)             # 6 empty -> wraps to 0
    ch, nxt = choose(r, ROT, 13, 1, [])                                                     # any stored start is mod 7
    assert ch[0].cycle_pos == 6 and nxt == 0


def test_second_slot_same_tmdb_collection_as_first_choice_skipped():
    r = ranked_world(movie=[1, 2, 3], tv=[])
    r["movie"][0] = (elig("movie", 1, coll=5), r["movie"][0][1])
    r["movie"][1] = (elig("movie", 2, coll=5), r["movie"][1][1])
    ch, _ = choose(r, ROT, 0, 2, [])
    assert [c.eligible.tmdb_id for c in ch] == [1, 3]


def test_new_pick_collection_blocks_every_member_in_pool():
    r = ranked_world(movie=[1, 2], tv=[11])
    r["movie"] = [(elig("movie", t, coll=9), s) for (_, s), t in zip(r["movie"], (1, 2))]
    ch, _ = choose(r, ROT, 0, 1, [scored(0.9, ("movie", 99), coll=9)])
    assert ch[0].eligible.lane == "tv"                                                      # both movies shadowed


# --- eligibility: request order -----------------------------------------------------------------------------
def test_requesters_ids_in_request_order():
    e = next(x for x in elig_run().by_lane["movie"] if x.tmdb_id == 101)
    assert e.requesters == [7001, 7002]          # created 2026-01 before 2026-02, though listed in the other order


# --- marking ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("seasons", [
    [{"seasonNumber": 0, "monitored": False, "statistics": {"episodeFileCount": 9, "totalEpisodeCount": 9}},
     {"seasonNumber": 2, "monitored": True, "statistics": {"episodeFileCount": 9, "totalEpisodeCount": 9}}],
    [], None])
def test_show_without_season_1_in_list_not_marked(store, seasons):
    show = {**SHOW, "seasons": seasons}
    arr = FakeArr(show)
    res, = mark(store, sonarr=arr, mt="tv")
    assert (res["outcome"], res["reason"]) == ("mark_failed", "no_file")
    assert arr.writes == [] and store.db.recommended_keys() == set()


# --- lifecycle edge cases -----------------------------------------------------------------------------------
@pytest.fixture
def db():
    d = DB(":memory:")
    d.conn.execute("INSERT INTO run (id, started_at, kind, status) VALUES (1, 1, 'run', 'ok')")
    return d


def test_withdraw_row_with_kids_and_block_counted_once_as_kids(db):
    both = resurfaced(db, 101, 10, NOW - DAY)
    only_block = resurfaced(db, 102, 11, NOW - DAY)
    r = LcArr()
    out = lifecycle.withdraw_resurfaced(lc_cfg(), db, lc_snap([(10, ["resurfaced"]), (11, ["resurfaced"])]), r, LcArr(),
                                        kids={("movie", 101)}, blocks={("movie", 101), ("movie", 102)},
                                        dry_run=False, now=NOW)
    assert (out["withdrawn_kids"], out["withdrawn_block"]) == (1, 1)
    assert r.calls == [([10, 11], [3], "remove"), ([10, 11], [4], "add")]            # each id moved exactly once
    why = {x["id"]: x["unmarked_why"] for x in rs.resurfaced_rows(db.conn)}
    assert why == {both: "kids", only_block: "block"}


def test_rotate_resurfaced_rows_in_two_lanes(db):
    ids = {}
    ids["m_old"] = resurfaced(db, 1, 10, NOW - 9 * DAY, lane="movie")
    ids["m_new"] = resurfaced(db, 2, 11, NOW - 1 * DAY, lane="movie")
    ids["t_old"] = resurfaced(db, 3, 20, NOW - 8 * DAY, lane="tv", mt="tv")
    ids["t_new"] = resurfaced(db, 4, 21, NOW - 2 * DAY, lane="tv", mt="tv")
    new_pick(db, 50, 12, NOW - 3 * DAY, lane="anime_movie")                            # another lane, kind
    rad, son = LcArr(), LcArr()
    out = lifecycle.rotate(lc_cfg(1), db, lc_snap([(10, ["resurfaced"]), (11, ["resurfaced"]), (12, ["recommended"])],
                                                   [(20, ["resurfaced"]), (21, ["resurfaced"])]),
                           rad, son, dry_run=False, now=NOW)
    assert out == {"rotated_out": 2, "resurfaced_rotated_out": 2}
    assert rad.calls == [([10], [3], "remove"), ([10], [4], "add")]
    assert son.calls == [([20], [3], "remove"), ([20], [4], "add")]
    gone = {r["id"] for r in rs.resurfaced_rows(db.conn) if r["unmarked_at"] is not None}
    assert gone == {ids["m_old"], ids["t_old"]}


# --- run_once wiring ----------------------------------------------------------------------------------------
def test_add_picks_raises_after_selection_nothing_marked(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=True)

    def boom(*a, **k):
        raise RuntimeError("sonarr said no")
    monkeypatch.setattr(act, "add_picks", boom)
    with pytest.raises(RuntimeError, match="sonarr said no"):
        cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    status, summary = d.conn.execute("SELECT status, summary FROM run ORDER BY id DESC LIMIT 1").fetchone()
    assert status == "failed" and json.loads(summary) == {"error": "sonarr said no"}
    assert cl.radarr.writes == [] and cl.sonarr.writes == [] and d.recommended_keys() == set()
    assert d.conn.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0] == 0
    assert rrow(d) is None and rs.cycle_start(d.conn) == 0


def test_topoff_makes_no_resurface_reads_through_run_once(tmp_path, monkeypatch):
    import test_resurface_collect as tc
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=True)
    plex, taut = tc.FakePlex(), tc.FakeTautulli()
    log = []
    plex.collections = lambda sid, _real=plex.collections: log.append("collections") or _real(sid)
    taut.history_before = lambda *a, _real=taut.history_before: log.append("history_before") or _real(*a)
    real_collect = cli.__dict__.get("_real_collect") or __import__("recommender.collect", fromlist=["collect"]).collect
    clients = tc.Clients(tautulli=taut, plex=plex, provider=tc.NoProvider(), seerr=tc.FakeSeerr(),
                         radarr=tc.FakeArr("r"), sonarr=tc.FakeArr("s"), tmdb=tc.NoTmdb())
    monkeypatch.setattr(cli, "collect", lambda cfg_, _c, db, **kw: real_collect(cfg_, clients, db, today=tc.TODAY, **kw))
    c.plex_sections = {"1": "movies", "2": "tv"}
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="topoff")
    assert log == [] and s["resurface"] is None and rrow(d) is None
    s = cli.run_once(c, d, cl, sec, dry_run=True, no_llm=True, trigger="schedule")     # control: a normal run reads
    assert "collections" in log and "history_before" in log and s["resurface"] is not None


def test_per_week_2_run_once_only_one_library_has_a_title(tmp_path, monkeypatch):
    snap = world()
    snap["library"] = {"movies": snap["library"]["movies"][:1], "tv": [], "anime": [], "anime_movies": []}
    snap["radarr"] = snap["radarr"][:1]
    snap["sonarr"] = []
    c, d, cl, sec = env(tmp_path, monkeypatch, snap=snap, enabled=True, per_week=2)
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert s["resurface"]["outcome"] == "chosen" and len(s["resurface"]["chosen"]) == 1
    assert [m["outcome"] for m in s["resurface"]["marks"]] == ["marked"]
    assert rs.cycle_start(d.conn) == 1


def test_one_per_run_default_and_manual_run_resurfaces(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=True)
    assert c.resurface.per_week == 1
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="manual")
    assert len(s["resurface"]["chosen"]) == 1 and s["resurface"]["marks"][0]["outcome"] == "marked"


def test_dry_run_makes_no_arr_calls_at_all(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=True)
    seen = []
    for app in (cl.radarr, cl.sonarr):
        for name in ("movie", "one", "tags", "tag_id", "edit_tags"):
            monkeypatch.setattr(app, name, lambda *a, _n=name, **k: seen.append(_n), raising=False)
    s = cli.run_once(c, d, cl, sec, dry_run=True, no_llm=True, trigger="schedule")
    assert s["resurface"]["outcome"] == "chosen" and seen == []


def test_select_inside_recorder_window(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=True)
    state = []
    real = cl.tmdb.details
    cl.tmdb.details = lambda mt, tid: state.append(cl.tmdb.recorder is not None) or real(mt, tid)

    def fake_cycle(cfg_, snap, tmdb, *a, **k):
        assert tmdb.recorder is not None            # run_once set the recorder before the cycle
        return cycle()
    monkeypatch.setattr(cli, "run_cycle", fake_cycle)
    cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert state and all(state) and cl.tmdb.recorder is None


def test_mark_crash_isolated(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=True)

    def boom(*a, **k):
        raise RuntimeError("SECRET")
    monkeypatch.setattr(act, "mark_resurfaced", boom)
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert (s["resurface"]["outcome"], s["resurface"]["detail"]) == ("failed", "RuntimeError")
    assert "SECRET" not in json.dumps(s["resurface"]) and "SECRET" not in open(s["report"]).read()
    assert d.conn.execute("SELECT status FROM run ORDER BY id DESC LIMIT 1").fetchone()[0] == "ok"
    assert rrow(d)["outcome"] == "failed" and rs.cycle_start(d.conn) == 0 and cli._rules_suffix(s).endswith("failed")


def test_withdraw_crash_isolated(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=True)

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(lifecycle, "withdraw_resurfaced", boom)
    cl.radarr.entry["tags"] = []
    import recommender.cli as _cli
    real_collect = _cli.collect
    monkeypatch.setattr(_cli, "collect", lambda *a, **k: (lambda s: (s["radarr"][4]["tags"].append("resurfaced"), s)[1])(
        real_collect(*a, **k)))                                          # an orphan tag makes withdrawal run
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert s["resurface_withdrawn"] == {"error": "RuntimeError"} and s["resurface"]["outcome"] == "chosen"
    assert "Resurfaced titles withdrawn or swept" in open(s["report"]).read()
    assert cli._rules_suffix(s).endswith("; resurfacing failed") and not d.conn.in_transaction


def test_kuma_suffix():
    assert rzr.Result("failed").kuma_suffix == rzr.Result("mark_failed").kuma_suffix == "; resurfacing failed"
    for ok in ("chosen", "none", "shadow"):
        assert rzr.Result(ok).kuma_suffix == ""
        assert cli._rules_suffix({"resurface": {"outcome": ok}}) == ""
    for off, words in (("inputs_missing", "inputs missing"), ("kids_unknown", "kids labels unknown"),
                       ("blocks_unknown", "owner blocks unknown")):     # plan §5 (review): surfaced in Kuma
        assert cli._rules_suffix({"resurface": {"outcome": off}}) == f"; resurface off ({words})"
    assert cli._rules_suffix({"resurface": None}) == "" and cli._rules_suffix({}) == ""
    both = cli._rules_suffix({"rule_notes": ["owner rules NOT applied: x"], "resurface": {"outcome": "failed"}})
    assert both == "; owner rules NOT applied; resurfacing failed"


def test_report_resurfaced_section_chosen_none_off_failed(tmp_path, monkeypatch):
    def report(**kw):
        sub = tmp_path / str(len(list(tmp_path.iterdir())))
        sub.mkdir()
        resurface = kw.pop("resurface", {})
        trigger = kw.pop("trigger", "schedule")
        c, d, cl, sec = env(sub, monkeypatch, snap=kw.pop("snap", None), **resurface)
        return open(cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger=trigger)["report"]).read()

    chosen = report(resurface={"enabled": True})
    assert "## Resurfaced" in chosen and "Movie 101" in chosen and "would have" not in chosen
    empty = world()
    for r in empty["radarr"]:
        r["has_file"] = False
    for r in empty["sonarr"]:
        r["s1_files"] = 0
    none = report(resurface={"enabled": True}, snap=empty)
    assert "none this week: no library had an eligible title" in none
    off = report(resurface={"enabled": False})
    assert "switch off: would have resurfaced" in off
    monkeypatch.setattr(rzr.rz, "select", lambda *a, **k: (_ for _ in ()).throw(ValueError("x")))
    failed = report(resurface={"enabled": True})
    assert "none this week: failed (ValueError)" in failed


def test_summary_json_has_resurface(tmp_path, monkeypatch):
    c, d, cl, sec = env(tmp_path, monkeypatch, enabled=True)
    s = cli.run_once(c, d, cl, sec, dry_run=False, no_llm=True, trigger="schedule")
    assert set(s["resurface"]) == {"outcome", "detail", "chosen", "marks"} and "resurface_withdrawn" in s
    json.dumps(s["resurface"])                      # serializable (keys were tuples in marks)
