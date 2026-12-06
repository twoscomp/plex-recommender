"""T28: owner rules: schema v5, validation at save, soft removal (M3.2, M3.4, M3.5). Synthetic titles only."""

import json
import sqlite3

import pytest

import recommender.db as dbmod
from recommender.config import Config
from recommender.db import DB, SCHEMA
from recommender.feedback.store import FeedbackStore
from recommender.profile import GENRE_NAMES
from recommender.rules import (Context, RuleRefused, active_rules, add_rule, all_rules, context_from, normalise,
                               remove_rule, validate)

NOW = 1_800_000_000.0
CAPS = {"movie": 3, "tv": 2, "anime_movie": 1, "anime_tv": 1}
ANIM, DRAMA, HORROR = 16, 18, 27
MT_OF = {"movie": "movie", "anime_movie": "movie", "tv": "tv", "anime_tv": "tv"}


def det(tid, mt="movie", *, anime=False, tvdb=None, adult=False, title=None):
    """TMDB details as the engine reads them: genres, language, keywords, external ids."""
    d = {"id": tid, "genres": [{"id": ANIM if anime else DRAMA}], "original_language": "ja" if anime else "en",
         "keywords": {"keywords": []}, "adult": adult}
    d["title" if mt == "movie" else "name"] = title or f"T{tid}"
    if mt == "tv":
        d["external_ids"] = {"tvdb_id": 10_000 + tid if tvdb is None else tvdb}
        d.update(status="Ended", last_episode_to_air={"season_number": 1, "episode_number": 8})   # season 1 aired
    else:
        d["release_date"] = "2000-01-01"                                                        # long released
    return d


def ctx(**kw):
    return Context(caps=dict(CAPS), **kw)


def pin(tid=1, lane="movie", **kw):
    return {"kind": "pin", "media_type": MT_OF.get(lane, "movie"), "tmdb_id": tid, "lane": lane, **kw}


def block(tid=1, mt="movie"):
    return {"kind": "block", "media_type": mt, "tmdb_id": tid}


def seed_title(tid=1, mt="movie"):
    return {"kind": "seed_title", "media_type": mt, "tmdb_id": tid}


def genre(gid, **kw):
    return {"kind": "seed_genre", "genre_id": gid, **kw}


def auto(new):
    """Details matching the rule's lane (a pin into an anime lane gets anime details)."""
    if new.get("tmdb_id") is None:
        return None
    return det(new["tmdb_id"], new["media_type"], anime=str(new.get("lane") or "").startswith("anime"))


@pytest.fixture
def d(tmp_path):
    return DB(tmp_path / "e.db")


def save(d, new, c=None, details="auto"):
    rid = add_rule(d.conn, new, c or ctx(), NOW, auto(new) if details == "auto" else details)
    d.conn.commit()
    return rid


# --- schema --------------------------------------------------------------------------------------------
def test_v5_applies_on_a_v4_db_with_data(tmp_path):
    p = tmp_path / "e.db"
    _v4_db(p)
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA) >= 5
    tables = {r[0] for r in d.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"owner_rule", "run_rule"} <= tables
    cols = {r[1] for r in d.conn.execute("PRAGMA table_info(owner_rule)")}
    assert "genre_id" in cols and "genre" not in cols
    assert sqlite3.connect(tmp_path / "e.db.pre-v5").execute("PRAGMA user_version").fetchone()[0] == 4


# --- unknown titles and genres (M3.4) ------------------------------------------------------------------
def test_unknown_genre_refused(d):
    for bad in (999, "Drama", "18", None, True, 18.0, [18], {"id": 18}):
        with pytest.raises(RuleRefused, match="unknown genre"):
            save(d, genre(bad))
    rid = save(d, genre(ANIM))
    (r,) = all_rules(d.conn)
    assert r.id == rid and r.genre_id == ANIM and r.genre == "Animation"     # stored by id, shown by name


@pytest.mark.parametrize("gid", sorted(GENRE_NAMES))
def test_every_profile_genre_is_accepted(d, gid):
    assert save(d, genre(gid))


def test_unknown_title_refused_without_tmdb_details(d):
    for details in (None, {}, "x", det(2)):                       # none, empty, junk, another title's details
        with pytest.raises(RuleRefused, match="TMDB doesn't know this title"):
            save(d, block(1), details=details)
    with pytest.raises(RuleRefused, match="no title"):
        save(d, block(1), details={"id": 1, "genres": []})
    assert all_rules(d.conn) == []


def test_title_comes_from_tmdb_not_the_form(d):
    save(d, {**block(1), "title": "Something else"}, details=det(1, title="Real\nTitle  Here"))
    assert all_rules(d.conn)[0].title == "Real Title Here"        # one line, from TMDB


@pytest.mark.parametrize("bad, why", [
    ({"kind": "mute", "media_type": "movie", "tmdb_id": 1}, "unknown rule type"),
    ({"kind": ["block"], "media_type": "movie", "tmdb_id": 1}, "unknown rule type"),
    ({"kind": "block", "media_type": "film", "tmdb_id": 1}, "movie or show"),
    ({"kind": "block", "media_type": ["movie"], "tmdb_id": 1}, "movie or show"),
    ({"kind": "block", "media_type": "movie", "tmdb_id": 0}, "no TMDB id"),
    ({"kind": "block", "media_type": "movie", "tmdb_id": -3}, "no TMDB id"),
    ({"kind": "block", "media_type": "movie", "tmdb_id": "12"}, "no TMDB id"),
    ({"kind": "block", "media_type": "movie", "tmdb_id": True}, "no TMDB id"),
    ({"kind": "block", "media_type": "movie", "tmdb_id": 2 ** 63}, "no TMDB id"),
    ({"kind": "block", "media_type": "movie", "tmdb_id": 1, "lane": "movie"}, "every lane"),
    ({"kind": "seed_title", "media_type": "movie", "tmdb_id": 1, "genre_id": DRAMA}, "no genre"),
    ({"kind": "seed_genre", "genre_id": DRAMA, "tmdb_id": 5}, "no title or lane"),
    ({"kind": "seed_genre", "genre_id": DRAMA, "lane": "movie"}, "no title or lane"),
    ({"kind": "block", "media_type": "movie", "tmdb_id": 1, "note": "x" * 501}, "longer than 500"),
    ({"kind": "block", "media_type": "movie", "tmdb_id": 1, "note": 5}, "must be text"),
    ({"kind": "pin", "media_type": "movie", "tmdb_id": 1, "lane": ["movie"]}, "unknown lane"),
    ({"kind": "pin", "media_type": "movie", "tmdb_id": 1, "lane": "docs"}, "unknown lane"),
])
def test_malformed_input_refused_with_a_reason_never_a_crash(d, bad, why):
    with pytest.raises(RuleRefused, match=why):
        save(d, bad, details=det(1))
    assert all_rules(d.conn) == []


def test_note_is_one_line_and_empty_is_none():
    assert normalise({**block(1), "note": "  two\n lines\tand  tabs "})["note"] == "two lines and tabs"
    assert normalise({**block(1), "note": "   "})["note"] is None
    assert normalise({**block(1), "note": "x" * 500})["note"] == "x" * 500


# --- duplicates and contradictions (M3.4) -------------------------------------------------------------
def test_duplicates_refused(d):
    save(d, block(1))
    with pytest.raises(RuleRefused, match="already saved"):
        save(d, block(1))
    save(d, block(1, mt="tv"))                                    # same id, other media type: another title
    save(d, genre(HORROR))
    with pytest.raises(RuleRefused, match="already saved"):
        save(d, genre(HORROR))


def test_pin_and_block_conflict_refused(d):
    save(d, block(1))
    with pytest.raises(RuleRefused, match="both pinned and blocked"):
        save(d, pin(1))
    save(d, pin(2))
    with pytest.raises(RuleRefused, match="both pinned and blocked"):
        save(d, block(2))
    save(d, seed_title(2))                                        # seed exclusions don't conflict


def test_same_id_across_media_types_never_conflicts(d):
    save(d, block(1))
    save(d, pin(1, lane="tv"))


def test_two_pins_of_one_title_refused(d):
    save(d, pin(1))
    with pytest.raises(RuleRefused, match="already saved"):
        save(d, pin(1, lane=None))


# --- the pin's lane is the engine's ------------------------------------------------------------------
@pytest.mark.parametrize("anime, mt, right", [(False, "movie", "movie"), (True, "movie", "anime_movie"),
                                              (False, "tv", "tv"), (True, "tv", "anime_tv")])
def test_pin_lane_derived_from_details_and_wrong_lane_refused(d, anime, mt, right):
    details = det(1, mt, anime=anime)
    r = validate({"kind": "pin", "media_type": mt, "tmdb_id": 1}, [], ctx(), details)
    assert r["lane"] == right                                     # no lane given: the engine's lane
    for lane in CAPS:
        if lane == right:
            continue
        with pytest.raises(RuleRefused, match="belongs in|unknown lane"):
            validate({"kind": "pin", "media_type": mt, "tmdb_id": 1, "lane": lane}, [], ctx(), details)


def test_wrong_lane_message_names_the_right_one():
    with pytest.raises(RuleRefused, match="T1 belongs in Movies, not Anime Movies"):
        validate(pin(1, lane="anime_movie"), [], ctx(), det(1))


def test_pin_in_an_unconfigured_lane_refused():
    with pytest.raises(RuleRefused, match="no Anime lane is configured"):
        validate(pin(1, lane="anime_tv"), [], Context(caps={"movie": 3, "tv": 2}), det(1, "tv", anime=True))


# --- pin limits (M3.2) --------------------------------------------------------------------------------
@pytest.mark.parametrize("lane", list(CAPS))
def test_pins_exactly_at_cap_ok_one_over_refused(d, lane):
    for i in range(CAPS[lane]):
        save(d, pin(100 + i, lane=lane))
    with pytest.raises(RuleRefused, match="never adds one"):
        save(d, pin(200, lane=lane))


def test_other_lanes_and_non_pins_dont_count_toward_the_cap(d):
    save(d, pin(1, lane="anime_movie"))
    save(d, block(2))
    save(d, seed_title(3))
    save(d, pin(4, lane="movie"))
    save(d, pin(5, lane="anime_tv"))


def test_removed_or_used_pin_frees_a_cap_slot(d):
    a = save(d, pin(1, lane="anime_movie"))
    remove_rule(d.conn, a, NOW)
    b = save(d, pin(2, lane="anime_movie"))
    d.conn.execute("UPDATE owner_rule SET consumed_run_id = 4 WHERE id = ?", (b,))
    d.conn.commit()
    save(d, pin(3, lane="anime_movie"))


# --- the engine's hard rules for pins (M3.2) ----------------------------------------------------------
def test_pin_refused_hard_rules(d):
    c = ctx(have={("movie", 1)}, have_tvdb={777}, recommended={("movie", 2)}, kids=frozenset({("movie", 3)}),
            excluded={("movie", 8)}, excluded_tvdb={888})
    for tid, why in ((1, "already on the server"), (2, "recommended before"), (3, "maintainerr_keep_kids"),
                     (8, "exclusion list")):
        with pytest.raises(RuleRefused, match=why):
            save(d, pin(tid), c)
    with pytest.raises(RuleRefused, match="adult"):
        save(d, pin(9), c, details=det(9, adult=True))
    with pytest.raises(RuleRefused, match="already on the server"):
        save(d, pin(5, lane="tv"), c, details=det(5, "tv", tvdb=777))     # on Sonarr by TVDB id
    with pytest.raises(RuleRefused, match="exclusion list"):
        save(d, pin(6, lane="tv"), c, details=det(6, "tv", tvdb=888))
    assert all_rules(d.conn) == []
    # hard rules are for pins only
    save(d, block(1), c)
    save(d, seed_title(3), c)


@pytest.mark.parametrize("tvdb", [None, 0, "123", False, -1])
def test_show_without_a_usable_tvdb_id_refused(d, tvdb):
    details = det(5, "tv")
    details["external_ids"] = {"tvdb_id": tvdb}
    with pytest.raises(RuleRefused, match="no TVDB id"):
        save(d, pin(5, lane="tv"), details=details)
    details.pop("external_ids")
    with pytest.raises(RuleRefused, match="no TVDB id"):
        save(d, pin(5, lane="tv"), details=details)


def test_hard_rule_keys_are_per_media_type(d):
    c = ctx(have={("tv", 1)}, recommended={("tv", 2)})
    save(d, pin(1), c)                                            # movie 1 isn't tv 1
    save(d, pin(2), c)


# --- writes through the real store ---------------------------------------------------------------------
def test_add_rule_through_write_now_commits_or_rolls_back(tmp_path):
    d = DB(tmp_path / "e.db")
    store = FeedbackStore(d)
    rid = store.write_now(lambda c: add_rule(c, pin(1, lane="anime_movie"), ctx(), NOW, auto(pin(1, lane="anime_movie"))))
    other = DB(tmp_path / "e.db")                                 # a second connection (the engine, say) sees it
    assert [r.id for r in active_rules(other.conn)] == [rid]
    with pytest.raises(RuleRefused):                              # over the cap: refused inside the write
        store.write_now(lambda c: add_rule(c, pin(2, lane="anime_movie"), ctx(), NOW, auto(pin(2, lane="anime_movie"))))
    assert not d.conn.in_transaction
    assert len(all_rules(other.conn)) == 1
    # a save from the second connection sees the first's pin too
    with pytest.raises(RuleRefused, match="already saved"):
        FeedbackStore(other).write_now(lambda c: add_rule(c, pin(1, lane="anime_movie"), ctx(), NOW,
                                                          auto(pin(1, lane="anime_movie"))))


def test_validation_sees_rules_saved_in_between(d):
    stale = active_rules(d.conn)
    save(d, pin(1, lane="anime_movie"))
    validate(pin(2, lane="anime_movie"), stale, ctx(), auto(pin(2, lane="anime_movie")))   # the stale view allows it...
    with pytest.raises(RuleRefused):
        save(d, pin(2, lane="anime_movie"))                        # ...the write doesn't


# --- removal (M3.5) ----------------------------------------------------------------------------------
def test_soft_delete_keeps_history(d):
    rid = save(d, block(1))
    assert remove_rule(d.conn, rid, NOW + 60)
    d.conn.commit()
    assert active_rules(d.conn) == []
    (r,) = all_rules(d.conn)
    assert r.id == rid and r.removed_at == NOW + 60 and not r.active
    assert not remove_rule(d.conn, rid, NOW + 120)
    assert all_rules(d.conn)[0].removed_at == NOW + 60
    assert not remove_rule(d.conn, 999, NOW)
    save(d, pin(1))                                               # the block is gone, so a pin is allowed now


def test_old_code_reading_rules_survives_a_later_column(d):
    d.conn.execute("ALTER TABLE owner_rule ADD COLUMN future TEXT")
    save(d, block(1))
    assert active_rules(d.conn)[0].tmdb_id == 1                  # explicit column list, not SELECT *


# --- context from the DB ------------------------------------------------------------------------------
def _snap(radarr=(), library=(), exclusions=None):
    return {"radarr": [{"tmdb_id": t} for t in radarr], "sonarr": [{"tmdb_id": None, "tvdb_id": 70}],
            "library": {"movies": [{"tmdb_id": t} for t in library]}, "requests": [{"media_type": "tv", "tmdb_id": 3}],
            "exclusions": exclusions or {"movie": [4], "tv_tvdb": [71]}, "plays": []}


def test_context_from_latest_snapshot_and_recommended(d):
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    c0 = context_from(d, cfg)
    assert c0.have == set() and c0.caps == {"movie": 3, "tv": 2, "anime_movie": 1, "anime_tv": 1}
    old = d.start_run("collect")
    d.save_snapshot(old, _snap(radarr=[99]))
    run = d.start_run("collect")
    d.save_snapshot(run, _snap(radarr=[1], library=[2]))
    live = d.start_run("run")
    d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                   " added_at, status) VALUES (?, 'movie', 'movie', 5, 'x', 0.5, '[]', '{}', 0, 'added')", (live,))
    d.conn.commit()
    c = context_from(d, cfg)
    assert c.have == {("movie", 1), ("movie", 2), ("tv", 3)}     # the newest snapshot only (99 was older)
    assert c.excluded == {("movie", 4)} and c.excluded_tvdb == {71} and c.have_tvdb == {70}
    assert c.recommended == {("movie", 5)}
    assert c.kids == frozenset() and not c.kids_known            # this snapshot has no kids labels: unknown



def test_consumed_pin_no_longer_blocks_a_block_or_a_new_pin_of_the_same_title(d):
    rid = save(d, pin(1, lane="anime_movie"))
    d.conn.execute("UPDATE owner_rule SET consumed_run_id = 3 WHERE id = ?", (rid,))
    d.conn.commit()
    save(d, block(1))                                             # no pin/block conflict with a used-up pin
    other = save(d, pin(2, lane="anime_movie"))                   # and its cap slot is free
    assert other != rid


def test_remove_rule_on_consumed_pin_changes_nothing(d):
    rid = save(d, pin(1, lane="anime_movie"))
    d.conn.execute("UPDATE owner_rule SET consumed_run_id = 3 WHERE id = ?", (rid,))
    d.conn.commit()
    assert remove_rule(d.conn, rid, NOW + 5) is False
    (r,) = all_rules(d.conn)
    assert r.removed_at is None and r.consumed_run_id == 3 and not r.active


def test_all_rules_newest_first_and_includes_removed_and_consumed(d):
    a = save(d, block(1))
    b = save(d, block(2))
    remove_rule(d.conn, a, NOW)
    d.conn.commit()
    assert [r.id for r in all_rules(d.conn)] == [b, a]
    assert [r.id for r in active_rules(d.conn)] == [b]


def test_refused_save_writes_nothing_and_rule_roundtrips(d):
    with pytest.raises(RuleRefused):
        save(d, {**pin(1, lane="tv"), "media_type": "movie"}, details=det(1))   # a movie into the TV lane
    assert d.conn.execute("SELECT COUNT(*) FROM owner_rule").fetchone()[0] == 0
    rid = save(d, {**pin(4, lane="movie"), "note": "  because  "})
    (r,) = all_rules(d.conn)
    assert (r.id, r.kind, r.media_type, r.tmdb_id, r.lane, r.title, r.note, r.created_at) == \
        (rid, "pin", "movie", 4, "movie", "T4", "because", NOW)
    assert r.key == ("movie", 4) and r.active and r.genre is None


# --- schema v5 and the old engine ------------------------------------------------------------------------------
def _v4_db(p, with_data=True):
    c = sqlite3.connect(p)
    for script in SCHEMA[:4]:
        c.executescript(script)
    c.execute("PRAGMA user_version = 4")
    if with_data:
        c.execute("INSERT INTO run (started_at, kind, status) VALUES (1, 'run', 'ok')")
        c.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                  " added_at, status) VALUES (1, 'movie', 'movie', 5, 'x', 0.5, '[]', '{}', 0, 'added')")
    c.commit()
    c.close()


def test_v5_is_purely_additive_existing_table_definitions_unchanged(tmp_path):
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    _v4_db(a, with_data=False)
    DB(b)                                                         # fresh: all five versions
    ca, cb = sqlite3.connect(a), sqlite3.connect(b)
    q = "SELECT name, sql FROM sqlite_master WHERE type IN ('table', 'index') AND name NOT LIKE 'sqlite_%'"
    v4 = dict(ca.execute(q).fetchall())
    v5 = dict(cb.execute(q).fetchall())
    assert {"owner_rule", "owner_rule_active", "run_rule"} <= set(v5) - set(v4)
    assert all(v5[k] == v4[k] for k in v4 if k != "recommendation")   # v9 ALTERs recommendation (kind)


def test_v4_era_queries_still_work_on_a_v5_db(tmp_path):
    p = tmp_path / "e.db"
    _v4_db(p)
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)
    # old-engine style statements, naming only v4 columns
    rid = d.start_run("run")
    d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, features,"
                   " added_at, status) VALUES (?, 'tv', 'tv', 6, 'y', 0.4, '[]', '{}', 0, 'added')", (rid,))
    d.conn.commit()
    rows = d.conn.execute("SELECT run_id, lane, tmdb_id FROM recommendation ORDER BY tmdb_id").fetchall()
    assert [tuple(r) for r in rows] == [(1, "movie", 5), (rid, "tv", 6)]
    assert d.recommended_keys() == {("movie", 5), ("tv", 6)}
    assert d.conn.execute("SELECT COUNT(*) FROM run").fetchone()[0] == 2
    assert d.conn.execute("SELECT COUNT(*) FROM owner_rule").fetchone()[0] == 0


def test_code_with_four_schemas_leaves_a_v5_db_alone(tmp_path, monkeypatch):
    """Rollback to a v4 build: it must open a v5 DB without touching, downgrading or copying it."""
    p = tmp_path / "e.db"
    _v4_db(p)
    d = DB(p)
    rid = save(d, block(1))
    d.conn.close()
    before = {f.name for f in tmp_path.iterdir()}
    monkeypatch.setattr(dbmod, "SCHEMA", SCHEMA[:4])
    old = DB(p)
    assert old.conn.execute("PRAGMA user_version").fetchone()[0] == len(SCHEMA)
    assert old.conn.execute("SELECT id FROM owner_rule").fetchall()[0][0] == rid
    assert old.conn.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0] == 1
    assert {f.name for f in tmp_path.iterdir()} - before <= {"e.db-wal", "e.db-shm"}
    assert not (tmp_path / f"e.db.pre-v{len(SCHEMA) + 1}").exists()


def test_pre_v5_copy_is_a_v4_snapshot_with_the_data_and_is_not_overwritten(tmp_path):
    p = tmp_path / "e.db"
    _v4_db(p)
    DB(p).conn.close()
    cp = tmp_path / "e.db.pre-v5"
    c = sqlite3.connect(cp)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 4
    assert c.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0] == 1
    assert "owner_rule" not in {r[0] for r in c.execute("SELECT name FROM sqlite_master")}
    c.close()
    marker = cp.read_bytes()
    # restore-and-redeploy: a v4 DB again, stale copy still there -> kept, not overwritten
    p.unlink()
    _v4_db(p, with_data=False)
    DB(p).conn.close()
    assert cp.read_bytes() == marker


def test_fresh_db_makes_no_premigration_copy(tmp_path):
    DB(tmp_path / "e.db").conn.close()
    assert not [f for f in tmp_path.iterdir() if ".pre-v" in f.name]


def test_run_rule_primary_key_is_run_and_rule(d):
    d.conn.execute("INSERT INTO run_rule (run_id, rule_id, effect) VALUES (1, 1, 'not_computed')")
    with pytest.raises(sqlite3.IntegrityError):
        d.conn.execute("INSERT INTO run_rule (run_id, rule_id, effect) VALUES (1, 1, 'changed_outcome')")
    d.conn.execute("INSERT INTO run_rule (run_id, rule_id, effect, detail) VALUES (1, 2, 'applied_no_change', NULL)")
    d.conn.rollback()


def test_owner_rule_required_columns(d):
    with pytest.raises(sqlite3.IntegrityError):
        d.conn.execute("INSERT INTO owner_rule (kind, created_at) VALUES (NULL, 1)")
    with pytest.raises(sqlite3.IntegrityError):
        d.conn.execute("INSERT INTO owner_rule (kind) VALUES ('block')")
    d.conn.rollback()


def test_details_without_an_id_are_accepted():
    """Deliberately lenient: some cached TMDB responses lack "id"; a different id is still refused."""
    details = det(1)
    details.pop("id")
    assert validate(block(1), [], ctx(), details)["title"] == "T1"


# ===================================================================================================
# T29: kids and seed exclusions in the profile (M3.1 c, d; M3.6; M1.8; G1)
# ===================================================================================================
from test_profile import DET, FakeTmdb, play, snap as psnap  # noqa: E402

from recommender.profile import build_profiles  # noqa: E402
from recommender.rules import KIDS_REASON, SeedExclusions, load_seed_exclusions  # noqa: E402

PNOW = 2_000_000_000
KDET = {**DET, ("movie", 4): {"title": "Family Film", "genres": [{"id": 10751}], "original_language": "en",
                              "release_date": "2019-01-01"}}


def profiles(plays, ex=None):
    return build_profiles(psnap(plays), FakeTmdb(KDET), now=PNOW, exclusions=ex)


def test_kids_labelled_never_seed():
    plays = [play("a", "movie", 1), play("b", "movie", 2), play("c", "movie", 4), play("d", "movie", 4)]
    before = profiles(plays)["movie"]
    assert 4 in {s.tmdb_id for s in before.seeds} and "Family" in before.genres
    ex = SeedExclusions(titles={("movie", 4): KIDS_REASON}, kids=[("movie", 4)])
    after = profiles(plays, ex)["movie"]
    assert 4 not in {s.tmdb_id for s in after.seeds}
    assert "Family" not in after.genres                         # dropped before shares: no genre weight either
    assert after.users_counted == 2                             # c and d only watched the kids title
    assert after.genres == {"Drama": 0.5, "Science Fiction": 0.5}
    (e,) = after.excluded
    assert (e["tmdb_id"], e["title"], e["excluded_by"]) == (4, "Family Film", KIDS_REASON) and e["engagement"] > 0


def test_seed_title_and_genre_excluded_from_profile():
    plays = [play("a", "movie", 1), play("b", "movie", 2), play("c", "movie", 4)]
    ex = SeedExclusions(titles={("movie", 1): "owner rule 7 (seed exclusion)"},
                        genres={10751: "owner rule 8 (genre exclusion: Family)"})
    p = profiles(plays, ex)["movie"]
    assert [s.tmdb_id for s in p.seeds] == [2] and p.genres == {"Drama": 1.0}
    assert {e["tmdb_id"]: e["excluded_by"] for e in p.excluded} == {
        1: "owner rule 7 (seed exclusion)", 4: "owner rule 8 (genre exclusion: Family)"}


def test_title_reason_wins_over_genre_and_kids_over_rules():
    ex = SeedExclusions(titles={("movie", 4): KIDS_REASON}, genres={10751: "owner rule 8"})
    assert ex.reason(("movie", 4), [10751]) == KIDS_REASON
    assert ex.reason(("movie", 9), [10751]) == "owner rule 8" and ex.reason(("movie", 9), [18]) is None


def test_no_exclusions_changes_nothing():
    plays = [play("a", "movie", 1), play("b", "movie", 2), play("c", "movie", 4)]
    a, b = profiles(plays), profiles(plays, SeedExclusions())
    assert {k: v.to_dict() for k, v in a.items()} == {k: v.to_dict() for k, v in b.items()}


def _snap_with_kids(kids):
    s = {"plays": []}
    if kids is not ...:
        s["kids"] = kids
    return s


def test_load_seed_exclusions_from_snapshot_and_rules(d):
    save(d, seed_title(1))
    save(d, genre(HORROR))
    save(d, block(2))                                          # not a seed rule: not here
    ex = load_seed_exclusions(d.conn, _snap_with_kids({"keys": [["movie", 4], ["tv", 5]], "unresolved": 0}))
    assert ex.titles == {("movie", 4): KIDS_REASON, ("tv", 5): KIDS_REASON, ("movie", 1): "owner rule 1 (seed exclusion)"}
    assert ex.genres == {HORROR: "owner rule 2 (genre exclusion: Horror)"}
    assert ex.kids == [("movie", 4), ("tv", 5)] and ex.rules == [1, 2] and ex.notes == []


def test_kids_title_also_seed_excluded_keeps_the_kids_reason(d):
    save(d, seed_title(4))
    ex = load_seed_exclusions(d.conn, _snap_with_kids({"keys": [["movie", 4]], "unresolved": 0}))
    assert ex.titles[("movie", 4)] == KIDS_REASON


@pytest.mark.parametrize("kids, why", [(None, "unknown"), (..., "predates kids labels"), ({"keys": None}, "unknown")])
def test_kids_rule_fails_open_with_a_note(d, kids, why):
    ex = load_seed_exclusions(d.conn, _snap_with_kids(kids))
    assert ex.kids is None and ex.titles == {}
    assert any("kids rule NOT applied" in n and why in n for n in ex.notes)


def test_kids_error_named_in_the_note(d):
    ex = load_seed_exclusions(d.conn, {"kids": None, "kids_error": "ApiError"})
    assert ex.notes == ["kids rule NOT applied: Plex labels couldn't be read (ApiError)"]


def test_unresolved_kids_titles_are_reported(d):
    ex = load_seed_exclusions(d.conn, _snap_with_kids({"keys": [], "unresolved": 3}))
    assert ex.kids == [] and "3 kids-labelled titles couldn't be matched" in ex.notes[0]


def test_rules_fail_open_reported(d, monkeypatch):
    import recommender.rules as rmod

    def broken(conn):
        raise sqlite3.OperationalError("no such table: owner_rule")
    monkeypatch.setattr(rmod, "active_rules", broken)
    ex = load_seed_exclusions(d.conn, _snap_with_kids({"keys": [["movie", 4]], "unresolved": 0}))
    assert ex.rules is None and ex.kids == [("movie", 4)]       # the kids rule still applies
    assert ex.notes == ["owner rules NOT applied: they couldn't be loaded (OperationalError)"]
    i = ex.to_inputs()
    assert "rules" not in i and i["kids"] == [["movie", 4]] and i["rule_notes"] == ex.notes


def test_run_reports_rules_not_applied_in_report_summary_and_kuma(tmp_path, monkeypatch):
    import recommender.rules as rmod
    from recommender import cli
    from test_lineage import _fake_run_once_env
    c, db, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    monkeypatch.setattr(rmod, "active_rules", lambda conn: (_ for _ in ()).throw(sqlite3.OperationalError("x")))
    s = cli.run_once(c, db, clients, secrets, dry_run=False, no_llm=True)
    assert any("owner rules NOT applied" in n for n in s["rule_notes"])
    assert "owner rules NOT applied" in open(s["report"]).read()
    assert "owner rules NOT applied" in cli._rules_suffix(s)


def test_excluded_recorded_with_reason(tmp_path):
    from cycle_fixture import TODAY, fixture_transport, llm_suggestions, recommended, snapshot
    from test_replay import cfg as rcfg

    from recommender import archive
    from recommender.archive import Recorder
    from recommender.clients.tmdb import Tmdb
    from recommender.explain import replay
    from recommender.lineage import persist_cycle
    from recommender.pipeline import run_cycle
    c = rcfg()
    d = DB(tmp_path / "engine.db")
    snap_run = d.start_run("collect")
    d.save_snapshot(snap_run, snapshot())
    tmdb = Tmdb("secret-key", d, transport=fixture_transport([]), retries=0)
    plain = run_cycle(c, snapshot(), tmdb, d, None, today=TODAY, recommended=recommended(),
                      llm_suggestions=llm_suggestions())
    top = plain[0].profile.seeds[0]                             # exclude the first lane's top seed
    ex = SeedExclusions(titles={(top.media_type, top.tmdb_id): "owner rule 1 (seed exclusion)"}, kids=[], rules=[1])
    run = d.start_run("run")
    rec = Recorder()
    tmdb.recorder = rec
    live = run_cycle(c, snapshot(), tmdb, d, None, today=TODAY, recommended=recommended(),
                     llm_suggestions=llm_suggestions(), exclusions=ex)
    tmdb.recorder = None
    assert top.tmdb_id not in {s.tmdb_id for s in live[0].profile.seeds}
    persist_cycle(d, run, live, cfg=c, snapshot_run_id=snap_run, trigger="manual")
    archive.save(d, run, rec)
    d.finish_run(run, "ok")
    row = d.conn.execute("SELECT rank, excluded_by FROM seed WHERE run_id = ? AND lane = ? AND tmdb_id = ?",
                         (run, live[0].lane, top.tmdb_id)).fetchone()
    assert tuple(row) == (None, "owner rule 1 (seed exclusion)")
    inputs = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])
    assert inputs["v"] == 2 and inputs["rules"] == [1] and inputs["kids"] == []
    res = replay(d, run)                                        # the recorded exclusions are applied again
    assert res.identical, res.diff()


def test_old_snapshot_without_kids_replays(tmp_path):
    """A run recorded before T29 (inputs v1, snapshot without kids) replays with no exclusions."""
    from test_replay import recorded_run

    from recommender.explain import replay
    d, run, live = recorded_run(tmp_path)
    inputs = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])
    assert inputs["v"] == 1 and "seed_exclusions" not in inputs and "kids" not in d.load_snapshot(1)
    assert replay(d, run).identical


def test_inputs_roundtrip():
    ex = SeedExclusions(titles={("movie", 4): KIDS_REASON, ("tv", 9): "owner rule 2 (seed exclusion)"},
                        genres={27: "owner rule 3 (genre exclusion: Horror)"}, kids=[("movie", 4)], rules=[2, 3],
                        notes=["n"])
    back = SeedExclusions.from_inputs(json.loads(json.dumps(ex.to_inputs())))
    assert back == ex


# --- collect: the kids labels ----------------------------------------------------------------------
def test_collect_kids_keys_from_plex_labels():
    from recommender.collect import KIDS_LABEL, collect_kids
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                 "plex_sections": {"1": "movies", "2": "tv", "9": "music"}})
    asked = []

    class Plex:
        def labelled_items(self, sid, label):
            asked.append((sid, label))
            return {"1": [{"Guid": [{"id": "tmdb://11"}]}, {"Guid": [{"id": "imdb://tt1"}]}],
                    "2": [{"Guid": [{"id": "tmdb://22"}, {"id": "tvdb://5"}]}]}[sid]
    kids, err = collect_kids(cfg, Plex())                       # no resolver: TMDB Guids only
    kids = {k: v for k, v in kids.items() if k != "rating_keys"} if kids else kids   # resurface added Plex keys
    assert err is None and kids == {"keys": [["movie", 11], ["tv", 22]], "unresolved": 1}
    assert asked == [("1", KIDS_LABEL), ("2", KIDS_LABEL)]            # sections without a role skipped


def test_collect_kids_fails_open():
    from recommender.clients.base import ApiError
    from recommender.collect import collect_kids
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                 "plex_sections": {"1": "movies"}})

    class Plex:
        def labelled_items(self, sid, label):
            raise ApiError("GET http://plex/library?X-Plex-Token=SECRET failed", status=500)
    assert collect_kids(cfg, Plex()) == (None, "ApiError")



# --- T29 review fixes -------------------------------------------------------------------------------
def test_collect_kids_resolves_items_the_way_plays_do():
    """A TVDB-only show and an IMDb-only movie resolve through the same Resolver path as their plays."""
    from recommender.collect import collect_kids
    from recommender.ids import Resolved
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                 "plex_sections": {"1": "movies", "2": "tv"}})

    class Plex:
        def labelled_items(self, sid, label):
            return {"1": [{"ratingKey": 7, "Guid": [{"id": "imdb://tt1"}]}, {"ratingKey": 8, "Guid": []}],
                    "2": [{"ratingKey": 9, "Guid": [{"id": "tvdb://5"}]}]}[sid]

    class Res:
        def resolve_item(self, it, mt):
            if it["ratingKey"] == 8:
                raise RuntimeError("TMDB down")                  # one item's failure: unresolved, not fatal
            return Resolved({7: 111, 9: 222}[it["ratingKey"]], mt, "library+x")
    kids, err = collect_kids(cfg, Plex(), Res())
    kids = {k: v for k, v in kids.items() if k != "rating_keys"} if kids else kids   # resurface added Plex keys
    assert err is None and kids == {"keys": [["movie", 111], ["tv", 222]], "unresolved": 1}


def test_resolve_item_uses_the_plays_cache_keys(tmp_path):
    from recommender.ids import Resolver
    d = DB(tmp_path / "e.db")
    d.put_id("plexshow-of:9", 222, "tv", "plex-provider")        # what a play of this show resolved to
    d.put_id("plexguid:plex://movie/abc", 111, "movie", "plex-provider")
    r = Resolver(d, provider=None, tmdb=None, library={}, arr_titles={})
    assert r.resolve_item({"ratingKey": 9, "guid": "plex://show/x", "title": "S"}, "tv").tmdb_id == 222
    assert r.resolve_item({"ratingKey": 7, "guid": "plex://movie/abc", "title": "M"}, "movie").tmdb_id == 111


def test_context_reads_kids_from_snapshot_and_pins_fail_closed_without(d):
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    run = d.start_run("collect")
    d.save_snapshot(run, {**_snap(), "kids": {"keys": [["movie", 6]], "unresolved": 0}})
    c = context_from(d, cfg)
    assert c.kids == frozenset({("movie", 6)}) and c.kids_known
    with pytest.raises(RuleRefused, match="maintainerr_keep_kids"):
        save(d, pin(6), c)
    save(d, pin(7), c)
    run2 = d.start_run("collect")
    d.save_snapshot(run2, {**_snap(), "kids": None, "kids_error": "ApiError"})
    c2 = context_from(d, cfg)
    assert not c2.kids_known
    with pytest.raises(RuleRefused, match="kids labels are unknown"):
        save(d, pin(8), c2)
    save(d, block(8), c2)                                        # only pins need the kids check


def test_malformed_kids_keys_fail_open_not_crash(d):
    ex = load_seed_exclusions(d.conn, {"kids": {"keys": [["movie"], ["tv", "x"]]}})
    assert ex.kids is None and "kids rule NOT applied" in ex.notes[0]


def test_requests_and_owner_ratings_on_an_excluded_title_are_dropped():
    s = psnap([play("a", "movie", 1)], requests=[{"user": "b", "media_type": "movie", "tmdb_id": 4,
                                                   "created_at": "2033-05-01T00:00:00Z"}])
    s["library"] = {"movies": [{"tmdb_id": 4, "user_rating": 9}]}
    before = build_profiles(s, FakeTmdb(KDET), now=PNOW)["movie"]
    assert 4 in {x.tmdb_id for x in before.seeds}
    after = build_profiles(s, FakeTmdb(KDET), now=PNOW, exclusions=SeedExclusions(titles={("movie", 4): KIDS_REASON}))["movie"]
    assert 4 not in {x.tmdb_id for x in after.seeds} and "Family" not in after.genres
    assert after.excluded[0]["tmdb_id"] == 4 and after.excluded[0]["engagement"] > 1.0   # request + rating summed


def test_kids_sentence_for_each_kind_of_run(tmp_path):
    from recommender.console.metrics import _kids_rule
    d = DB(tmp_path / "e.db")
    for rid, inputs in ((1, {"v": 1}), (2, {"v": 2, "seed_exclusions": {}, "kids": [["movie", 1], ["movie", 2]]}),
                        (3, {"v": 2, "seed_exclusions": {}, "rule_notes": ["kids rule NOT applied: x"]}),
                        (4, {"v": 2, "seed_exclusions": {}, "kids": [["movie", 1]],
                             "rule_notes": ["2 kids-labelled titles couldn't be matched to TMDB and weren't left out"]})):
        d.conn.execute("INSERT INTO run_input (run_id, config, config_hash, inputs) VALUES (?, '{}', 'h', ?)",
                       (rid, json.dumps(inputs)))
    d.conn.commit()
    assert "predates" in _kids_rule(d, 1)
    assert "were left out of seeds" in _kids_rule(d, 2) and "2 labelled titles" in _kids_rule(d, 2)
    assert "were NOT left out" in _kids_rule(d, 3)
    assert "But 2 kids-labelled titles couldn't be matched" in _kids_rule(d, 4)


def test_kuma_message_carries_the_suffix(tmp_path, monkeypatch):
    import recommender.rules as rmod
    from recommender import cli
    from test_lineage import _fake_run_once_env
    c, db, clients, secrets = _fake_run_once_env(tmp_path, monkeypatch)
    monkeypatch.setattr(rmod, "active_rules", lambda conn: (_ for _ in ()).throw(sqlite3.OperationalError("x")))
    sent = []
    monkeypatch.setattr(cli, "_kuma", lambda url, status, msg: sent.append((status, msg)))
    monkeypatch.setattr(cli, "_setup", lambda args: (c, db, clients))
    secrets.kuma_push_url = "http://kuma.invalid/push"
    monkeypatch.setattr(cli.Secrets, "from_env", classmethod(lambda cls: secrets))

    class A:
        dry_run, no_llm = False, True
    cli.cmd_run(A())
    assert sent and sent[-1][0] == "up" and "owner rules NOT applied" in sent[-1][1]


def test_replay_really_uses_the_recorded_exclusions(tmp_path):
    """Strip the recorded exclusions: the replay no longer matches (so it did apply them)."""
    from cycle_fixture import TODAY, fixture_transport, llm_suggestions, recommended, snapshot
    from test_replay import _edit_inputs, cfg as rcfg

    from recommender import archive
    from recommender.archive import Recorder
    from recommender.clients.tmdb import Tmdb
    from recommender.explain import ReplayUnavailable, replay
    from recommender.lineage import persist_cycle
    from recommender.pipeline import run_cycle
    c = rcfg()
    d = DB(tmp_path / "engine.db")
    snap_run = d.start_run("collect")
    d.save_snapshot(snap_run, snapshot())
    tmdb = Tmdb("secret-key", d, transport=fixture_transport([]), retries=0)
    plain = run_cycle(c, snapshot(), tmdb, d, None, today=TODAY, recommended=recommended(),
                      llm_suggestions=llm_suggestions())
    # exclude every lane's seeds, so the picks must change
    ex = SeedExclusions(titles={(s.media_type, s.tmdb_id): "owner rule 1 (seed exclusion)"
                                for r in plain for s in r.profile.seeds}, kids=[], rules=[1])
    run = d.start_run("run")
    rec = Recorder()
    tmdb.recorder = rec
    live = run_cycle(c, snapshot(), tmdb, d, None, today=TODAY, recommended=recommended(),
                     llm_suggestions=llm_suggestions(), exclusions=ex)
    tmdb.recorder = None
    assert [[p.c.tmdb_id for p in r.picks] for r in live] != [[p.c.tmdb_id for p in r.picks] for r in plain]
    persist_cycle(d, run, live, cfg=c, snapshot_run_id=snap_run, trigger="manual")
    archive.save(d, run, rec)
    d.finish_run(run, "ok")
    assert replay(d, run).identical
    _edit_inputs(d, run, lambda i: i.update(seed_exclusions={"titles": [["movie", "x", "y"]]}))
    with pytest.raises(ReplayUnavailable, match="seed exclusions or owner rules don't load"):
        replay(d, run)                                           # malformed: exit 2, never a traceback
    _edit_inputs(d, run, lambda i: (i.update(v=1), i.pop("seed_exclusions"), i.pop("kids"), i.pop("rules")))
    try:
        assert not replay(d, run).identical                      # without them, the picks differ
    except ReplayUnavailable:
        pass                                                     # or the archive lacks what the other picks need


def test_items_without_their_play_key_never_share_an_id_map_entry(tmp_path):
    from recommender.ids import Resolver
    d = DB(tmp_path / "e.db")
    r = Resolver(d, provider=None, tmdb=None, library={}, arr_titles={("movie", "first", 2001): 111})
    assert r.resolve_item({"ratingKey": 1, "title": "First", "year": 2001}, "movie").tmdb_id == 111
    assert r.resolve_item({"ratingKey": 2, "title": "Second", "year": 2002}, "movie") is None   # not 111
    assert r.resolve_item({"title": "Show"}, "tv") is None
    assert d.conn.execute("SELECT COUNT(*) FROM id_map").fetchone()[0] == 0     # nothing cached under ''



def test_unreleased_pin_refused_at_save_when_context_has_a_date(d):
    """T30 review: an unreleased pin would be added, never download, and count as a failed pick."""
    import datetime as dt
    c = ctx(today=dt.date(2026, 12, 1), grace_days=30)
    soon = det(1)
    soon.update(release_date="2027-05-01")
    with pytest.raises(RuleRefused, match="not released yet"):
        save(d, pin(1), c, details=soon)
    airing = det(2, "tv")
    airing.update(status="Returning Series", last_episode_to_air={"season_number": 1, "episode_number": 2},
                  seasons=[{"season_number": 1, "episode_count": 10}])
    with pytest.raises(RuleRefused, match="not released yet"):
        save(d, pin(2, lane="tv"), c, details=airing)
    save(d, block(1), c, details=soon)                           # only pins
    save(d, pin(3), c)                                           # released long ago
