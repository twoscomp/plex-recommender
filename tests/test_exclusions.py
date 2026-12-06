"""T29 (tester pass): seed exclusions end to end. Synthetic titles only; no network."""

import copy
import json
from types import SimpleNamespace

import pytest
from cycle_fixture import TODAY, fixture_transport, llm_suggestions, recommended, snapshot
from fastapi.testclient import TestClient
from test_profile import FakeTmdb, play, snap as psnap
from test_replay import cfg as rcfg
from test_rules import NOW as RNOW, ctx as rctx, det as rdet, seed_title
from test_web import BASE, _cfg, _secrets

from recommender import archive, cli
from recommender.archive import Recorder
from recommender.clients.tmdb import Tmdb
from recommender.config import Config
from recommender.console.main import build
from recommender.console.metrics import taste_context
from recommender.db import DB
from recommender.explain import ReplayUnavailable, replay
from recommender.lineage import persist_cycle
from recommender.pipeline import run_cycle
from recommender.profile import build_profiles
from recommender.rules import KIDS_REASON, SeedExclusions, add_rule, load_seed_exclusions, remove_rule

PNOW = 2_000_000_000
DAY = 86400
WHY = "owner rule 7 (seed exclusion)"
GWHY = "owner rule 8 (genre exclusion: Science Fiction)"


def D(title, genres, lang="en", date="2015-01-01", tv=False, eps=4):
    d = {"genres": [{"id": g} for g in genres], "original_language": lang}
    if tv:
        d.update(name=title, first_air_date=date, status="Ended", number_of_episodes=eps)
    else:
        d.update(title=title, release_date=date)
    return d


DETS = {
    ("movie", 1): D("Keep One", [18], "ko", "2010-06-01"),
    ("movie", 2): D("Keep Two", [35], "en", "2001-06-01"),
    ("movie", 5): D("Excluded Film", [28], "fr", "1985-06-01"),
    ("tv", 10): D("Excluded Show", [10765], "en", "2015-01-01", tv=True),
    ("tv", 11): D("Keep Show", [18], "en", "2005-01-01", tv=True),
    ("movie", 6): D("Space Film", [878], "en", "1999-01-01"),
}


def eps(user, tid, n, date=PNOW):
    return [play(user, "tv", tid, role="tv", ep=f"s1e{i}", date=date) for i in range(n)]


def strip(p):
    d = p.to_dict()
    d.pop("excluded")
    d.pop("excluded_counts")
    return d


def build_p(plays, requests=(), library=None, ex=None, **kw):
    s = psnap(plays, requests)
    s["library"] = library or {}
    return build_profiles(s, FakeTmdb(DETS), now=PNOW, exclusions=ex, **kw)


def req(user, tid, mt="movie"):
    return {"user": user, "media_type": mt, "tmdb_id": tid, "created_at": "2033-05-18T03:33:20Z"}


# --- an excluded title's engagement is gone from every share --------------------------------------------
def test_excluded_engagement_leaves_no_trace_in_shares_movie_lane():
    base = [play("a", "movie", 1), play("b", "movie", 2), play("c", "movie", 2)]
    extra = [play("a", "movie", 5), play("d", "movie", 5), play("a", "movie", 5, date=PNOW - 3 * DAY)]
    lib = {"movies": [{"tmdb_id": 5, "user_rating": 9}, {"tmdb_id": 1, "user_rating": 9}]}
    clean = build_p(base, requests=[], library={"movies": [{"tmdb_id": 1, "user_rating": 9}]})["movie"]
    ex = SeedExclusions(titles={("movie", 5): WHY})
    got = build_p(base + extra, requests=[req("e", 5)], library=lib, ex=ex)["movie"]
    assert strip(got) == strip(clean)                  # genres, languages, decades, media mix, user shares, seeds
    assert got.users_counted == 4 and "Action" not in got.genres and "fr" not in got.languages
    assert "1980s" not in got.decades and 5 not in {s.tmdb_id for s in got.seeds}
    (e,) = got.excluded
    assert e["tmdb_id"] == 5 and e["excluded_by"] == WHY
    # without the exclusion those same inputs do move the profile (the test is not vacuous)
    unfiltered = build_p(base + extra, requests=[req("e", 5)], library=lib)["movie"]
    assert strip(unfiltered) != strip(clean) and "Action" in unfiltered.genres


def test_excluded_tv_lane_episode_engagement_dropped():
    base = eps("a", 11, 4) + eps("b", 11, 2)
    extra = eps("a", 10, 4) + eps("c", 10, 3, date=PNOW - 30 * DAY)
    clean = build_p(base)["tv"]
    got = build_p(base + extra, requests=[req("z", 10, "tv")], ex=SeedExclusions(titles={("tv", 10): WHY}))["tv"]
    assert strip(got) == strip(clean) and got.users_counted == 2
    (e,) = got.excluded
    assert e["media_type"] == "tv" and e["tmdb_id"] == 10 and e["engagement"] > 1.0   # episodes + request counted


def test_request_only_title_is_excluded_and_recorded():
    got = build_p([play("a", "movie", 1)], requests=[req("r", 5)],
                  ex=SeedExclusions(titles={("movie", 5): WHY}))["movie"]
    assert got.users_counted == 1 and [e["tmdb_id"] for e in got.excluded] == [5]


def test_owner_rating_only_title_is_excluded_and_recorded():
    got = build_p([play("a", "movie", 1)], library={"movies": [{"tmdb_id": 5, "user_rating": 10}]},
                  ex=SeedExclusions(titles={("movie", 5): WHY}))["movie"]
    assert got.users_counted == 1 and [e["tmdb_id"] for e in got.excluded] == [5]


@pytest.mark.parametrize("gid", [878, 14])
def test_genre_exclusion_catches_a_folded_tv_genre(gid):
    """TV 10765 (Sci-Fi & Fantasy) folds onto 878/14: excluding either movie genre excludes the show."""
    base = eps("a", 11, 4)
    clean = build_p(base)["tv"]
    got = build_p(base + eps("b", 10, 4), ex=SeedExclusions(genres={gid: GWHY}))["tv"]
    assert strip(got) == strip(clean)
    assert [(e["tmdb_id"], e["excluded_by"]) for e in got.excluded] == [(10, GWHY)]


def test_excluded_capped_at_seed_count_and_ordered_by_engagement():
    ids = {7: 5, 8: 1, 9: 3, 12: 2}             # tmdb id -> days ago: smaller is more recent, so more engaged
    dets = dict(DETS) | {("movie", t): D(f"X{t}", [28]) for t in ids}
    plays = [play("a", "movie", 1)] + [play("a", "movie", t, date=PNOW - n * DAY) for t, n in ids.items()]
    ex = SeedExclusions(titles={("movie", t): WHY for t in ids})
    s = psnap(plays)
    s["library"] = {}
    p = build_profiles(s, FakeTmdb(dets), now=PNOW, exclusions=ex, seeds_per_lane={"movie": 3})["movie"]
    assert [e["tmdb_id"] for e in p.excluded] == [8, 12, 9]          # 1, 2, 3 days ago; the 5-day one is cut
    assert [e["engagement"] for e in p.excluded] == sorted((e["engagement"] for e in p.excluded), reverse=True)
    assert len(p.seeds) == 1


def test_excluded_goes_to_the_titles_own_lane_and_sums_users():
    dets = dict(DETS) | {("movie", 20): D("Anime Film", [16], "ja")}
    plays = [play("a", "movie", 20), play("b", "movie", 20), play("a", "movie", 1)]
    s = psnap(plays)
    s["library"] = {}
    out = build_profiles(s, FakeTmdb(dets), now=PNOW, exclusions=SeedExclusions(titles={("movie", 20): WHY}))
    assert [e["tmdb_id"] for e in out["anime_movie"].excluded] == [20] and out["movie"].excluded == []
    assert out["anime_movie"].excluded[0]["engagement"] == pytest.approx(2.0)     # two users, summed


# --- exclusion is seeds only ---------------------------------------------------------------------------
def test_excluded_title_can_still_be_recommended(tmp_path):
    c = rcfg()
    d = DB(tmp_path / "e.db")
    tmdb = Tmdb("k", d, transport=fixture_transport([]), retries=0)
    kw = dict(today=TODAY, recommended=recommended(), llm_suggestions=llm_suggestions())
    plain = run_cycle(c, snapshot(), tmdb, d, None, **kw)
    picks = {(p.c.media_type, p.c.tmdb_id) for r in plain for p in r.picks}
    assert picks
    ex = SeedExclusions(titles={k: WHY for k in picks}, kids=[], rules=[])      # excluded as seeds, never played
    again = run_cycle(c, snapshot(), tmdb, d, None, exclusions=ex, **kw)
    assert {(p.c.media_type, p.c.tmdb_id) for r in again for p in r.picks} == picks


# --- the taste page after a real persist -----------------------------------------------------------------
def record(tmp_path, ex_fn):
    """A live-like run with exclusions from `ex_fn(db, top_seed)`; returns db, run, results."""
    c = rcfg()
    d = DB(tmp_path / "engine.db")
    snap_run = d.start_run("collect")
    d.save_snapshot(snap_run, snapshot())
    tmdb = Tmdb("k", d, transport=fixture_transport([]), retries=0)
    kw = dict(today=TODAY, recommended=recommended(), llm_suggestions=llm_suggestions())
    top = run_cycle(c, snapshot(), tmdb, d, None, **kw)[0].profile.seeds[0]
    ex = ex_fn(d, top)
    run = d.start_run("run")
    rec = Recorder()
    tmdb.recorder = rec
    live = run_cycle(c, snapshot(), tmdb, d, None, exclusions=ex, **kw)
    tmdb.recorder = None
    persist_cycle(d, run, live, cfg=c, snapshot_run_id=snap_run, trigger="manual")
    archive.save(d, run, rec)
    d.finish_run(run, "ok")
    return d, run, live, top


def test_taste_page_shows_excluded_seed_with_reason_and_kids_sentence(tmp_path):
    d, run, live, top = record(tmp_path, lambda d, top: SeedExclusions(
        titles={(top.media_type, top.tmdb_id): KIDS_REASON}, kids=[(top.media_type, top.tmdb_id)], rules=[]))
    t = taste_context(d)
    lane = next(x for x in t["lanes"] if x["lane"] == live[0].lane)
    assert {"title": top.title, "why": KIDS_REASON} in lane["excluded"]
    assert top.title not in {s["title"] for s in lane["seeds"]}
    assert t["kids_rule"].startswith("Titles labelled maintainerr_keep_kids were left out of seeds")
    assert "1 labelled titles" in t["kids_rule"]
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    page = TestClient(app, base_url=BASE).get("/taste").text
    assert top.title in page and "standing kids rule" in page and "were left out of seeds" in page


def test_taste_kids_sentence_v2_with_empty_kids_is_applied(tmp_path):
    d, run, *_ = record(tmp_path, lambda d, top: SeedExclusions(kids=[], rules=[]))
    assert "were left out of seeds" in taste_context(d)["kids_rule"] and "0 labelled" in taste_context(d)["kids_rule"]


def test_taste_kids_sentence_v2_without_kids_says_not_applied(tmp_path):
    d, run, *_ = record(tmp_path, lambda d, top: SeedExclusions(kids=None, rules=[], notes=["kids rule NOT applied: x"]))
    k = taste_context(d)["kids_rule"]
    assert "NOT left out" in k and "predates" not in k


def test_taste_kids_sentence_v1_predates(tmp_path):
    from test_replay import recorded_run
    d, run, _ = recorded_run(tmp_path)
    assert "predates the standing kids rule" in taste_context(d)["kids_rule"]


# --- notes, Kuma ------------------------------------------------------------------------------------------
def test_kuma_suffix_short_and_only_for_not_applied():
    both = {"rule_notes": ["kids rule NOT applied: Plex labels couldn't be read (" + "E" * 500 + ")",
                           "owner rules NOT applied: they couldn't be loaded (OperationalError)"]}
    s = cli._rules_suffix(both)
    assert s == "; kids rule NOT applied, owner rules NOT applied" and len(s) < 60   # no error text leaks in
    assert cli._rules_suffix({"rule_notes": ["3 kids-labelled titles have no TMDB id in Plex"]}) == ""
    assert cli._rules_suffix({}) == ""


def test_notes_text_names_count_and_failures():
    ex = SeedExclusions(titles={("movie", 1): WHY}, genres={27: GWHY}, notes=["kids rule NOT applied: x (y)"])
    t = cli._rule_notes_text(ex)
    assert "Kids rule: NOT applied. Owner rules: NOT applied." in t and "**kids rule NOT applied: x (y)**" in t
    ok = SeedExclusions(titles={("movie", 1): WHY}, kids=[("movie", 1), ("movie", 2)], rules=[5])
    assert "Kids rule: 2 labelled titles. Owner rules: 1 seed rule(s)." in cli._rule_notes_text(ok)


# --- dry runs apply and report exclusions -----------------------------------------------------------------
def _dry(tmp_path, monkeypatch, snap):
    c = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    c.data_dir = tmp_path
    d = DB(tmp_path / "engine.db")
    tmdb = Tmdb("k", d, transport=fixture_transport([]), retries=0)
    seen = {}
    real = cli.run_cycle

    def cyc(cfg_, s, t, db, llm, **k):
        seen.update(k)
        return real(cfg_, s, t, db, llm, today=TODAY, recommended=recommended(), llm_suggestions=llm_suggestions(), **k)
    monkeypatch.setattr(cli, "_setup", lambda args: (c, d, SimpleNamespace(tmdb=tmdb)))
    monkeypatch.setattr(cli, "_latest_snapshot", lambda db: (1, snap), raising=False)
    monkeypatch.setattr(cli.Secrets, "from_env", classmethod(lambda cls: SimpleNamespace(litellm_api_key="")))
    monkeypatch.setattr(cli, "run_cycle", cyc)
    (tmp_path / "reports").mkdir()
    cli.cmd_dry_run(SimpleNamespace(no_llm=True, snapshot=None, fresh=False, config=None))
    report = next((tmp_path / "reports").glob("dry-run-*.md")).read_text()
    run = d.conn.execute("SELECT id FROM run WHERE kind = 'dry-run'").fetchone()[0]
    return d, run, seen, report


def test_dry_run_applies_and_reports_exclusions(tmp_path, monkeypatch):
    s = snapshot()
    t = Tmdb("k", DB(tmp_path / "probe.db"), transport=fixture_transport([]), retries=0)
    top = run_cycle(rcfg(), s, t, DB(tmp_path / "probe.db"), None, today=TODAY, recommended=recommended(),
                    llm_suggestions=llm_suggestions())[0].profile.seeds[0]
    played = {"media_type": top.media_type, "tmdb_id": top.tmdb_id}
    s["kids"] = {"keys": [[played["media_type"], played["tmdb_id"]]], "unresolved": 0}
    d, run, seen, report = _dry(tmp_path, monkeypatch, s)
    assert isinstance(seen["exclusions"], SeedExclusions) and seen["exclusions"].kids
    assert "## Owner rules" in report and "kids rule NOT applied" not in report
    inputs = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])
    assert inputs["v"] == 3 and inputs["owner_rules"] == {"blocks": [], "pins": []}   # T30: format 3
    assert inputs["kids"] == [[played["media_type"], played["tmdb_id"]]]
    why = d.conn.execute("SELECT DISTINCT excluded_by FROM seed WHERE run_id = ? AND excluded_by IS NOT NULL",
                         (run,)).fetchall()
    assert [r[0] for r in why] == [KIDS_REASON]


def test_dry_run_says_loudly_when_the_snapshot_has_no_kids(tmp_path, monkeypatch):
    s = snapshot()
    s.pop("kids", None)
    d, run, seen, report = _dry(tmp_path, monkeypatch, s)
    assert "kids rule NOT applied" in report and seen["exclusions"].kids is None


# --- replay uses the recorded exclusions, not the live DB ---------------------------------------------------
def test_replay_applies_recorded_exclusion_after_the_owner_rule_is_removed(tmp_path):
    rid = {}

    def ex_fn(d, top):
        rid["id"] = add_rule(d.conn, seed_title(top.tmdb_id, top.media_type), rctx(), RNOW,
                             rdet(top.tmdb_id, top.media_type))
        d.conn.commit()
        s = snapshot()
        s["kids"] = {"keys": [], "unresolved": 0}
        ex = load_seed_exclusions(d.conn, s)
        assert ex.titles and ex.rules == [rid["id"]]
        return ex

    d, run, live, top = record(tmp_path, ex_fn)
    assert top.tmdb_id not in {s.tmdb_id for s in live[0].profile.seeds}
    assert remove_rule(d.conn, rid["id"], RNOW + 1)
    d.conn.commit()
    s = snapshot()
    s["kids"] = {"keys": [], "unresolved": 0}
    assert load_seed_exclusions(d.conn, s).titles == {}            # the live DB no longer has the rule
    res = replay(d, run)
    assert res.identical, res.diff()


def test_v2_inputs_without_seed_exclusions_not_replayable(tmp_path):
    d, run, *_ = record(tmp_path, lambda d, top: SeedExclusions(kids=[], rules=[]))
    inputs = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])
    inputs.pop("seed_exclusions")
    d.conn.execute("UPDATE run_input SET inputs = ? WHERE run_id = ?", (json.dumps(inputs), run))
    d.conn.commit()
    with pytest.raises(ReplayUnavailable):
        replay(d, run)


def test_unknown_inputs_version_not_replayable(tmp_path):
    d, run, *_ = record(tmp_path, lambda d, top: SeedExclusions(kids=[], rules=[]))
    inputs = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])
    inputs["v"] = 3
    d.conn.execute("UPDATE run_input SET inputs = ? WHERE run_id = ?", (json.dumps(inputs), run))
    d.conn.commit()
    with pytest.raises(ReplayUnavailable):
        replay(d, run)


# --- collect_kids: checked-and-none is not unknown -----------------------------------------------------------
def test_collect_kids_with_no_labelled_items_is_applied_and_empty():
    from recommender.collect import collect_kids
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                 "plex_sections": {"1": "movies", "2": "tv"}})

    class Plex:
        def labelled_items(self, sid, label):
            return []
    kids, err = collect_kids(cfg, Plex())
    kids = {k: v for k, v in kids.items() if k != "rating_keys"} if kids else kids   # resurface added Plex keys
    assert err is None and kids == {"keys": [], "unresolved": 0}
    ex = load_seed_exclusions(_mem().conn, {"kids": kids})
    assert ex.kids == [] and ex.notes == [] and ex.to_inputs()["kids"] == []


def _mem():
    import tempfile
    return DB(f"{tempfile.mkdtemp()}/x.db")
