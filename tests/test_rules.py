"""T28: owner rules: schema v5, validation at save, soft removal (M3.2, M3.4, M3.5). Synthetic titles only."""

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
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == 5 == len(SCHEMA)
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
    c = context_from(d, cfg, kids=frozenset({("movie", 6)}))
    assert c.have == {("movie", 1), ("movie", 2), ("tv", 3)}     # the newest snapshot only (99 was older)
    assert c.excluded == {("movie", 4)} and c.excluded_tvdb == {71} and c.have_tvdb == {70}
    assert c.recommended == {("movie", 5)} and ("movie", 6) in c.kids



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
    assert set(v5) - set(v4) == {"owner_rule", "owner_rule_active", "run_rule"}
    assert all(v5[k] == v4[k] for k in v4)


def test_v4_era_queries_still_work_on_a_v5_db(tmp_path):
    p = tmp_path / "e.db"
    _v4_db(p)
    d = DB(p)
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == 5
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
    assert old.conn.execute("PRAGMA user_version").fetchone()[0] == 5
    assert old.conn.execute("SELECT id FROM owner_rule").fetchall()[0][0] == rid
    assert old.conn.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0] == 1
    assert {f.name for f in tmp_path.iterdir()} - before <= {"e.db-wal", "e.db-shm"}
    assert not (tmp_path / "e.db.pre-v6").exists()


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
