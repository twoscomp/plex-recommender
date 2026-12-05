"""discord-ask T5: the asker's own viewing and the on-Plex shortlist (plan §2.4.3, spec A5, A10.2). No network."""

import json
import resource
import time

import pytest

from recommender.ask import history as h
from recommender.db import DB

ALICE, BOB, CARA, DEV = 11, 22, 33, 44            # synthetic Plex user ids
T0 = 1_760_000_000.0

DETAILS = {
    ("movie", 1): {"genres": [{"id": 18}], "vote_average": 7.5, "vote_count": 900},
    ("movie", 2): {"genres": [{"id": 18}, {"id": 10749}], "vote_average": 7.0, "vote_count": 400},
    ("movie", 3): {"genres": [{"id": 28}], "vote_average": 8.0, "vote_count": 2000},
    ("movie", 4): {"genres": [{"id": 18}], "vote_average": 6.0, "vote_count": 50},
    ("movie", 5): {"genres": [{"id": 16}], "vote_average": 7.9, "vote_count": 800},      # kids-labelled
    ("movie", 6): {"genres": [{"id": 18}], "vote_average": 8.2, "vote_count": 1500},
    ("tv", 100): {"genres": [{"id": 18}], "number_of_episodes": 10, "status": "Ended", "vote_average": 8, "vote_count": 300},
    ("tv", 101): {"genres": [{"id": 35}], "number_of_episodes": 10, "status": "Ended", "vote_average": 7, "vote_count": 100},
}


def details(mt, tid):
    return DETAILS.get((mt, tid))


def play(uid, mt, tid, pct, date, ep=None, user=None):
    return {"user_id": uid, "user": user or f"user{uid}", "friendly_name": f"Friend {uid}", "media_type": mt,
            "tmdb_id": tid, "percent_complete": pct, "date": date, "episode_key": ep}


def make_db(tmp_path, plays, kids=({"keys": [["movie", 5]]}), library=None, run=1):
    db = DB(tmp_path / "e.db")
    library = library or {"movies": [{"tmdb_id": i, "title": f"Movie {i}", "year": 2000 + i} for i in (1, 2, 3, 4, 5, 6)],
                          "tv": [{"tmdb_id": 100, "title": "Show 100", "year": 2020},
                                 {"tmdb_id": 101, "title": "Show 101", "year": 2021}]}
    snap = {"collected_at": "2026-12-07T15:00:00+00:00", "plays": plays, "library": library, "requests": [], "kids": kids}
    for r in range(1, run + 1):
        db.conn.execute("INSERT INTO run (id, started_at, kind, status) VALUES (?, 1, 'run', 'ok')", (r,))
        db.conn.execute("INSERT INTO snapshot (run_id, body) VALUES (?, ?)", (r, json.dumps(snap)))
    db.conn.commit()
    return db


BASE = [play(ALICE, "movie", 1, 95, T0 + 10), play(ALICE, "movie", 2, 30, T0 + 20),           # 2 sampled, not taste
        play(ALICE, "movie", 5, 100, T0 + 30),                                                 # kids title
        *[play(ALICE, "tv", 100, 90, T0 + 40 + i, ep=f"e{i}") for i in range(8)],              # 8/10: finished
        play(BOB, "movie", 3, 100, T0 + 5), play(BOB, "movie", 6, 100, T0 + 6),
        play(CARA, "movie", 6, 80, T0 + 7), play(DEV, "movie", 6, 60, T0 + 8), play(DEV, "movie", 3, 99, T0 + 9)]


def test_asker_history_own_only(tmp_path):
    db = make_db(tmp_path, BASE)
    idx = h.snapshot_index(db)
    v = h.asker_view(db, idx, ALICE, details)
    assert v.personalised and set(v.history) == {("movie", 1), ("tv", 100)}
    assert ("movie", 3) not in v.history and ("movie", 6) not in v.history         # Bob's, Cara's, Dev's titles
    b = h.asker_view(db, idx, BOB, details)
    assert set(b.history) == {("movie", 3), ("movie", 6)} and ("movie", 1) not in b.history


def test_finished_rules_match_profile(tmp_path):
    plays = BASE + [*[play(BOB, "tv", 101, 90, T0 + 50 + i, ep=f"x{i}") for i in range(7)],     # 7/10: not finished
                    play(BOB, "tv", 101, 40, T0 + 60, ep="x9")]                                 # under 50 %: no episode
    db = make_db(tmp_path, plays)
    idx = h.snapshot_index(db)
    a = h.asker_view(db, idx, ALICE, details)
    assert a.finished == {("movie", 1), ("movie", 5), ("tv", 100)}                  # movie 2 at 30 % isn't
    b = h.asker_view(db, idx, BOB, details)
    assert ("tv", 101) not in b.finished and ("tv", 101) in b.history               # engaged, not finished
    h.finish(idx, lambda mt, tid: None)                                            # no show details: shows unknown
    assert idx.finishers.get(("tv", 100), 0) == 0


def test_kids_titles_not_taste(tmp_path):
    db = make_db(tmp_path, BASE)
    v = h.asker_view(db, h.snapshot_index(db), ALICE, details)
    assert ("movie", 5) not in v.history and ("movie", 5) in v.finished             # never suggested again either
    db.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, kids, state)"
                    " VALUES (?, 'movie', 4, 0, ?, 1, 'ineligible')", (ALICE, T0 + 999))
    db.conn.commit()
    v = h.asker_view(db, h.snapshot_index(db), ALICE, details)
    assert ("movie", 4) not in v.history and ("movie", 4) in v.finished             # watch_event.kids


def test_kids_unknown_fails_closed(tmp_path):
    db = make_db(tmp_path, BASE, kids=None)
    v = h.asker_view(db, h.snapshot_index(db), ALICE, details)
    assert not v.personalised and v.history == [] and v.reason == "kids_unknown"
    assert ("movie", 1) in v.finished                                              # still never re-suggested
    assert h.asker_view(db, h.snapshot_index(db), None, details).reason == "unlinked"


def test_counts_three_or_more_only(tmp_path):
    db = make_db(tmp_path, BASE)
    idx = h.snapshot_index(db)
    h.finish(idx, details)
    assert h.finished_count(idx, ("movie", 6)) == 3                                 # Bob, Cara, Dev
    assert h.finished_count(idx, ("movie", 3)) is None                              # 2: not shown
    assert h.finished_count(idx, ("movie", 1)) is None
    names = repr([h.asker_view(db, idx, ALICE, details), idx.finishers])
    assert "user" not in names and "Friend" not in names


def test_snapshot_plus_newer_watch_events(tmp_path):
    db = make_db(tmp_path, BASE)
    db.conn.executemany("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, kids, state)"
                        " VALUES (?, ?, ?, ?, ?, 0, 'new')",
                        [(ALICE, "movie", 3, 0, T0 + 500), (ALICE, "tv", 101, 1, T0 + 600),
                         (ALICE, "movie", 4, 0, T0 - 500),                          # older than the snapshot: already in it
                         (BOB, "movie", 4, 0, T0 + 700)])                           # someone else's
    db.conn.commit()
    v = h.asker_view(db, h.snapshot_index(db), ALICE, details)
    assert v.history[:2] == [("tv", 101), ("movie", 3)]                             # newest first
    assert ("movie", 3) in v.finished and ("movie", 4) not in v.finished


def test_shortlist_on_plex_unfinished_of_type_ranked(tmp_path):
    db = make_db(tmp_path, BASE)
    idx = h.snapshot_index(db)
    v = h.asker_view(db, idx, ALICE, details)
    got = h.shortlist(idx, v, "movie", details)
    keys = [r["tmdb_id"] for r in got]
    assert 1 not in keys and 5 not in keys                                         # finished; kids-labelled
    assert all(r["media_type"] == "movie" for r in got)
    assert keys.index(6) < keys.index(4)                                           # drama like her taste, higher quality
    assert keys.index(6) < keys.index(3)                                           # action doesn't match her genres
    assert got[0]["title"] == "Movie 6" and got[0]["year"] == 2006
    assert [r["tmdb_id"] for r in h.shortlist(idx, v, "tv", details)] == [101]      # 100 finished
    assert len(h.shortlist(idx, v, "movie", details, limit=2)) == 2


def test_shortlist_skips_titles_without_details(tmp_path):
    db = make_db(tmp_path, BASE)
    idx = h.snapshot_index(db)
    v = h.asker_view(db, idx, ALICE, details)
    assert h.shortlist(idx, v, "movie", lambda mt, tid: details(mt, tid) if tid != 6 else None)[0]["tmdb_id"] != 6


def test_cached_per_snapshot(tmp_path, monkeypatch):
    db = make_db(tmp_path, BASE)
    calls = []
    real = db.load_snapshot
    monkeypatch.setattr(db, "load_snapshot", lambda rid: calls.append(rid) or real(rid))
    a = h.snapshot_index(db)
    assert h.snapshot_index(db) is a and calls == [1]
    db.conn.execute("INSERT INTO run (id, started_at, kind, status) VALUES (2, 2, 'run', 'ok')")
    db.conn.execute("INSERT INTO snapshot (run_id, body) VALUES (2, ?)", (json.dumps(
        {"collected_at": "x", "plays": [], "library": {}, "kids": {"keys": []}}),))
    db.conn.commit()
    b = h.snapshot_index(db)
    assert b is not a and b.run_id == 2 and calls == [1, 2]
    assert h.snapshot_index(DB(tmp_path / "empty.db")) is None


def test_warmup_fills_missing_details_in_memory_only(tmp_path):
    db = make_db(tmp_path, BASE)
    idx = h.snapshot_index(db)
    before = db.conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0]
    fetched = []

    def fetch(mt, tid):
        fetched.append((mt, tid))
        if tid == 4:
            raise RuntimeError("tmdb down")
        return {"id": tid}
    got = h.warm_details(idx, lambda mt, tid: details(mt, tid) if tid != 3 and tid != 4 else None, fetch)
    assert set(fetched) == {("movie", 3), ("movie", 4)} and set(got.details) == {("movie", 3)}
    assert (got.attempted, got.failed, got.gave_up) == (2, 1, False)
    assert db.conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0] == before
    capped = h.warm_details(idx, lambda *_: None, lambda mt, tid: {"id": tid}, limit=2)
    assert capped.attempted == 2 and len(capped.details) == 2


def test_memory_for_10000_play_snapshot_and_500_warm_entries(tmp_path):
    """The index plus 500 slim warm-cache entries stays under the plan's +15 MB (tracemalloc: live allocations held
    by references, not the process peak). The figure is printed for test-results.md."""
    import tracemalloc
    plays = [play(1000 + i % 36, "movie" if i % 3 else "tv", 1 + i % 600, 90, T0 + i, ep=f"e{i % 40}")
             for i in range(10_000)]
    lib = {"movies": [{"tmdb_id": i, "title": f"M{i}", "year": 2000} for i in range(1, 600)],
           "tv": [{"tmdb_id": i, "title": f"S{i}", "year": 2000} for i in range(1, 600)]}
    db = make_db(tmp_path, plays, library=lib)
    big = {"genres": [{"id": 18, "name": "Drama"}], "vote_average": 7.1, "vote_count": 999, "status": "Ended",
           "number_of_episodes": 40, "overview": "x" * 2000, "keywords": {"keywords": [{"id": i} for i in range(200)]},
           "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": [{"x": "y" * 50}] * 20}] * 30},
           "seasons": [{"season_number": n, "episode_count": 10, "overview": "z" * 500} for n in range(1, 5)]}
    tracemalloc.start()
    base = tracemalloc.get_traced_memory()[0]
    idx = h.snapshot_index(db)
    h.finish(idx, lambda mt, tid: {"number_of_episodes": 40, "status": "Ended"})
    warm = h.warm_details(idx, lambda *_: None, lambda mt, tid: big, limit=500)
    held = (idx, warm)
    mb = (tracemalloc.get_traced_memory()[0] - base) / 1e6
    tracemalloc.stop()
    print(f"\nMemory held: index of 10,000 plays + {len(held[1].details)} slim details = {mb:.1f} MB")
    assert len(warm.details) == 500 and "overview" not in next(iter(warm.details.values()))
    assert mb < 15


# --- tester additions (T5 first pass) ------------------------------------------------------------------

def _sub(tmp_path, name):
    d = tmp_path / name
    d.mkdir()
    return d


def _view(tmp_path, plays, **kw):
    d = kw.pop("details", details)
    db = make_db(tmp_path, plays, **kw)
    idx = h.snapshot_index(db)
    return db, idx, h.asker_view(db, idx, ALICE, d)


def test_movie_threshold_is_exactly_50(tmp_path):
    _, _, v = _view(tmp_path, [play(ALICE, "movie", 1, 50, T0), play(ALICE, "movie", 2, 49.9, T0 + 1)])
    assert ("movie", 1) in v.finished and ("movie", 2) not in v.finished
    assert v.history == [("movie", 1)]


def test_show_threshold_is_80_percent_of_aired_and_episodes_are_distinct(tmp_path):
    plays = [play(ALICE, "tv", 100, 90, T0 + i, ep=f"e{i % 7}") for i in range(20)]       # 7 distinct, replayed
    plays += [play(ALICE, "tv", 101, 90, T0 + i, ep=f"e{i}") for i in range(8)]           # 8 of 10
    _, _, v = _view(tmp_path, plays)
    assert ("tv", 100) not in v.finished and ("tv", 101) in v.finished
    assert ("tv", 100) in v.history                                                        # engaged still counts


def test_show_episode_below_50_percent_or_without_key_is_not_engagement(tmp_path):
    plays = [play(ALICE, "tv", 100, 49, T0, ep="e1"), play(ALICE, "tv", 101, 95, T0 + 1, ep=None)]
    _, _, v = _view(tmp_path, plays)
    assert v.history == [] and v.finished == frozenset()


def test_returning_series_uses_aired_episodes_like_profile(tmp_path):
    ret = {"genres": [{"id": 18}], "status": "Returning Series", "number_of_episodes": 30,
           "last_episode_to_air": {"season_number": 2, "episode_number": 2},
           "seasons": [{"season_number": 0, "episode_count": 9}, {"season_number": 1, "episode_count": 8},
                       {"season_number": 2, "episode_count": 10}]}                         # aired = 8 + 2 = 10
    d = lambda mt, tid: ret if (mt, tid) == ("tv", 100) else details(mt, tid)
    plays = [play(ALICE, "tv", 100, 90, T0 + i, ep=f"e{i}") for i in range(8)]
    db, idx, v = _view(tmp_path, plays, details=d)
    assert ("tv", 100) in v.finished                                                       # 8/10, not 8/30
    from recommender.profile import episodes_aired
    assert episodes_aired(ret) == 10


def test_show_without_details_is_not_finished_but_still_engaged(tmp_path):
    plays = [play(ALICE, "tv", 100, 90, T0 + i, ep=f"e{i}") for i in range(10)]
    db = make_db(tmp_path, plays)
    v = h.asker_view(db, h.snapshot_index(db), ALICE, lambda mt, tid: None)
    assert ("tv", 100) not in v.finished and ("tv", 100) not in v.history       # profile.py drops it too


def test_bad_plays_are_skipped_not_crashes(tmp_path):
    plays = [play(None, "movie", 1, 90, T0), play(ALICE, "music", 1, 90, T0), play(ALICE, "movie", 0, 90, T0),
             play(ALICE, "movie", None, 90, T0), {"user_id": ALICE, "media_type": "movie", "tmdb_id": 2},
             play(ALICE, "movie", 3, None, None)]
    _, _, v = _view(tmp_path, plays)
    assert v.history == [] and v.finished == frozenset()


def test_snapshot_without_plays_library_or_kids_keys(tmp_path):
    db = make_db(tmp_path, None, kids={}, library={"movies": []})
    idx = h.snapshot_index(db)
    v = h.asker_view(db, idx, ALICE, details)
    assert not v.personalised and v.reason == "no_history" and h.shortlist(idx, v, "movie", details) == []
    db2 = make_db(_sub(tmp_path, "b"), BASE, kids={"keys": None})
    assert h.snapshot_index(db2).kids == set()


def test_history_is_capped_at_25_newest_first(tmp_path):
    plays = [play(ALICE, "movie", 1000 + i, 90, T0 + i) for i in range(40)]
    _, _, v = _view(tmp_path, plays)
    assert len(v.history) == 25 and v.history[0] == ("movie", 1039) and v.history[-1] == ("movie", 1015)
    assert len(v.finished) == 40                                                           # the cap is for taste only


def test_unlinked_asker_gets_nothing_even_with_a_snapshot(tmp_path):
    db = make_db(tmp_path, BASE)
    v = h.asker_view(db, h.snapshot_index(db), None, details)
    assert (v.personalised, v.history, v.finished, v.reason) == (False, [], frozenset(), "unlinked")


def test_asker_not_in_snapshot_is_not_personalised(tmp_path):
    db = make_db(tmp_path, BASE)
    v = h.asker_view(db, h.snapshot_index(db), 9999, details)
    assert not v.personalised and v.reason == "no_history" and v.finished == frozenset()


def test_no_snapshot_view_uses_watch_events_but_is_not_personalised(tmp_path):
    db = DB(tmp_path / "n.db")
    db.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, kids, state)"
                    " VALUES (?, 'movie', 1, 0, ?, 0, 'new')", (ALICE, T0))
    db.conn.commit()
    v = h.asker_view(db, None, ALICE, details)
    assert not v.personalised and v.history == [] and v.reason == "no_snapshot"
    assert ("movie", 1) in v.finished


def test_kids_unknown_never_leaks_watch_event_history(tmp_path):
    db = make_db(tmp_path, BASE, kids=None)
    db.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, kids, state)"
                    " VALUES (?, 'movie', 3, 0, ?, 0, 'new')", (ALICE, T0 + 900))
    db.conn.commit()
    v = h.asker_view(db, h.snapshot_index(db), ALICE, details)
    assert v.history == [] and not v.personalised


def test_kids_label_covers_shows_and_events_for_taste_titles(tmp_path):
    plays = [play(ALICE, "tv", 100, 90, T0 + i, ep=f"e{i}") for i in range(8)] + [play(ALICE, "movie", 1, 90, T0 + 50)]
    db, idx, v = _view(tmp_path, plays, kids={"keys": [["tv", 100]]})
    assert v.history == [("movie", 1)] and ("tv", 100) in v.finished
    db.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, kids, state)"
                    " VALUES (?, 'movie', 1, 0, ?, 1, 'ineligible')", (ALICE, T0 + 999))      # kids-labelled re-watch
    db.conn.commit()
    assert h.asker_view(db, h.snapshot_index(db), ALICE, details).history == []


def test_watch_event_boundaries(tmp_path):
    plays = [play(ALICE, "movie", 1, 90, T0 + 10)]
    db = make_db(tmp_path, plays)
    rows = [(ALICE, "movie", 3, 0, T0 + 10),            # exactly the newest play: not newer
            (ALICE, "music", 4, 0, T0 + 20),            # odd type ignored
            (ALICE, "movie", 2, 0, T0 + 11)]
    db.conn.executemany("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, kids, state)"
                        " VALUES (?, ?, ?, ?, ?, 0, 'new')", rows)
    db.conn.commit()
    v = h.asker_view(db, h.snapshot_index(db), ALICE, details)
    assert set(v.finished) == {("movie", 1), ("movie", 2)} and ("music", 4) not in v.history
    assert v.history[0] == ("movie", 2)


def test_newer_season_event_makes_history_not_finished(tmp_path):
    db = make_db(tmp_path, [play(ALICE, "movie", 1, 90, T0)])
    db.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, kids, state)"
                    " VALUES (?, 'tv', 101, 1, ?, 0, 'new')", (ALICE, T0 + 5))
    db.conn.commit()
    v = h.asker_view(db, h.snapshot_index(db), ALICE, details)
    assert ("tv", 101) in v.history and ("tv", 101) not in v.finished
    # so the show is not in the shortlist because it is in her history
    assert 101 not in [r["tmdb_id"] for r in h.shortlist(h.snapshot_index(db), v, "tv", details)]


def test_counts_distinct_viewers_and_boundary(tmp_path):
    plays = [play(BOB, "movie", 6, 100, T0 + i) for i in range(5)] + [play(CARA, "movie", 6, 100, T0)]   # 2 people
    db = make_db(tmp_path, plays)
    idx = h.snapshot_index(db)
    h.finish(idx, details)
    assert idx.finishers[("movie", 6)] == 2 and h.finished_count(idx, ("movie", 6)) is None
    db2 = make_db(_sub(tmp_path, "c"), plays + [play(DEV, "movie", 6, 50, T0)])
    i2 = h.snapshot_index(db2)
    h.finish(i2, details)
    assert h.finished_count(i2, ("movie", 6)) == 3
    assert h.finished_count(i2, ("movie", 999)) is None
    assert h.finished_count(h.SnapshotIndex(1, 0.0, {}, {}, set()), ("movie", 6)) is None   # finish() not run: no count


def test_shortlist_output_has_only_title_data(tmp_path):
    db = make_db(tmp_path, BASE)
    idx = h.snapshot_index(db)
    h.finish(idx, details)
    got = h.shortlist(idx, h.asker_view(db, idx, ALICE, details), "movie", details)
    assert got and all(set(r) == {"media_type", "tmdb_id", "title", "year", "genres", "score"} for r in got)
    text = json.dumps(got) + repr(h.asker_view(db, idx, ALICE, details))
    assert "user" not in text and "Friend" not in text


def test_shortlist_excludes_finished_and_history_keeps_kids(tmp_path):
    plays = BASE + [play(ALICE, "movie", 4, 20, T0 + 70)]                                  # 4 sampled only: allowed
    db = make_db(tmp_path, plays)
    idx = h.snapshot_index(db)
    v = h.asker_view(db, idx, ALICE, details)
    ids = {r["tmdb_id"] for r in h.shortlist(idx, v, "movie", details)}
    assert ids == {2, 3, 4, 6}                                              # not 1 or 5: Alice finished both
    unk = make_db(_sub(tmp_path, "k"), BASE, kids=None)
    i2 = h.snapshot_index(unk)
    v2 = h.asker_view(unk, i2, ALICE, details)
    assert {r["tmdb_id"] for r in h.shortlist(i2, v2, "movie", details)} == {2, 3, 4, 6}        # 5 is finished (never re-suggested)


def test_shortlist_empty_history_ranks_by_quality_and_caps_at_30(tmp_path):
    lib = {"movies": [{"tmdb_id": i, "title": f"M{i}", "year": 2000} for i in range(1, 51)]}
    d = lambda mt, tid: {"genres": [{"id": 18}], "vote_average": 5 + tid / 10, "vote_count": 500}
    db = make_db(tmp_path, [], library=lib)
    idx = h.snapshot_index(db)
    got = h.shortlist(idx, h.asker_view(db, idx, ALICE, d), "movie", d)
    assert len(got) == 30 and got[0]["tmdb_id"] == 50 and got[-1]["tmdb_id"] == 21


def test_shortlist_handles_missing_votes_and_genres(tmp_path):
    db = make_db(tmp_path, BASE)
    idx = h.snapshot_index(db)
    v = h.asker_view(db, idx, ALICE, details)
    bare = lambda mt, tid: {"id": tid}
    got = h.shortlist(idx, v, "movie", bare)
    assert got and all(r["genres"] == [] and r["score"] > 0 for r in got)


def test_index_holds_other_viewers_only_as_engagement_never_names(tmp_path):
    db = make_db(tmp_path, BASE)
    idx = h.snapshot_index(db)
    assert "user" not in repr(idx.engagement) and "Friend" not in repr(idx.library)


def test_cache_lives_on_the_db_object_and_survives_repeat_calls(tmp_path):
    db = make_db(tmp_path, BASE)
    assert h.snapshot_index(db) is h.snapshot_index(db)
    other = DB(tmp_path / "e.db")
    assert h.snapshot_index(other) is not h.snapshot_index(db)


def test_warmup_skips_cached_and_non_object_and_respects_limit(tmp_path):
    db = make_db(tmp_path, BASE)
    idx = h.snapshot_index(db)
    got = h.warm_details(idx, lambda mt, tid: {"x": 1}, lambda *_: pytest.fail("fetched a cached title"))
    assert got.details == {} and got.attempted == 0
    got = h.warm_details(idx, lambda *_: None, lambda mt, tid: None)
    assert got.details == {}                                                                       # empty answers aren't kept



# --- T5 review fixes ----------------------------------------------------------------------------------------


def test_kids_flag_set_later_on_an_old_row_stays_out_of_taste(tmp_path):
    db = make_db(tmp_path, BASE)
    db.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, kids, state)"
                    " VALUES (?, 'movie', 1, 0, ?, 1, 'ineligible')", (ALICE, T0 - 99_999))   # older than the snapshot
    db.conn.commit()
    v = h.asker_view(db, h.snapshot_index(db), ALICE, details)
    assert ("movie", 1) not in v.history and ("tv", 100) in v.history


def test_kids_titles_stay_in_the_shortlist_pool(tmp_path):
    db = make_db(tmp_path, BASE)
    idx = h.snapshot_index(db)
    bob = h.asker_view(db, idx, BOB, details)
    assert 5 in [r["tmdb_id"] for r in h.shortlist(idx, bob, "movie", details)]   # family titles still offered


def test_warm_gives_up_on_an_outage_and_caps_attempts(tmp_path):
    db = make_db(tmp_path, BASE)
    idx = h.snapshot_index(db)
    calls = []

    def down(mt, tid):
        calls.append(tid)
        raise RuntimeError("503")
    w = h.warm_details(idx, lambda *_: None, down)
    assert w.gave_up and w.attempted == h.WARM_GIVE_UP == len(calls) and w.details == {}
    flaky = iter([RuntimeError("x"), {"id": 1}, RuntimeError("x"), {"id": 2}, {"id": 3}, {"id": 4}, {"id": 5}, {"id": 6}])

    def sometimes(mt, tid):
        v = next(flaky)
        if isinstance(v, Exception):
            raise v
        return v
    w = h.warm_details(idx, lambda *_: None, sometimes)
    assert not w.gave_up and w.failed == 2                                     # one bad title isn't an outage


def test_cached_unknown_id_not_fetched_again(tmp_path):
    db = make_db(tmp_path, BASE)
    w = h.warm_details(h.snapshot_index(db), lambda mt, tid: {}, lambda *_: pytest.fail("refetched"))
    assert w.attempted == 0


def test_slim_keeps_what_history_needs():
    d = {"genres": [{"id": 18}], "vote_average": 7, "vote_count": 9, "number_of_episodes": 20, "status": "Returning Series",
         "seasons": [{"season_number": 1, "episode_count": 10, "overview": "long"}],
         "last_episode_to_air": {"season_number": 2, "episode_number": 3, "overview": "x"}, "overview": "big"}
    s = h.slim(d)
    assert "overview" not in s and s["seasons"] == [{"season_number": 1, "episode_count": 10}]
    from recommender.profile import episodes_aired, genres_of
    assert episodes_aired(s) == episodes_aired(d) and genres_of(s) == genres_of(d)


def test_movie_finish_boundaries_and_null_user(tmp_path):
    plays = [play(ALICE, "movie", 1, 50, T0), play(ALICE, "movie", 2, 49, T0 + 1),
             play(ALICE, "tv", 101, 40, T0 + 2, ep="a"), play(None, "movie", 3, 100, T0 + 3)]
    db = make_db(tmp_path, plays)
    idx = h.snapshot_index(db)
    v = h.asker_view(db, idx, ALICE, details)
    assert ("movie", 1) in v.finished and ("movie", 2) not in v.finished
    assert v.history == [("movie", 1)]                                         # 49 % and a show under 50 % aren't taste
    h.finish(idx, details)
    assert idx.finishers.get(("movie", 3), 0) == 0                             # a play with no user id is ignored


def test_finished_count_is_none_before_finish(tmp_path):
    db = make_db(tmp_path, BASE)
    idx = h.snapshot_index(db)
    assert idx.finishers is None and h.finished_count(idx, ("movie", 6)) is None
    h.finish(idx, details)
    assert h.finished_count(idx, ("movie", 6)) == 3


def test_finish_rules_match_profile(tmp_path):
    """The same synthetic snapshot through profile.build_profiles: its finishers agree with `finish` (one rule)."""
    from recommender.profile import build_profiles

    class FakeTmdb:
        def details(self, mt, tid):
            return {**(DETAILS.get((mt, tid)) or {}), "original_language": "en",
                    "release_date": "2010-01-01", "first_air_date": "2010-01-01"}
    plays = BASE + [*[play(BOB, "tv", 101, 90, T0 + 50 + i, ep=f"x{i}") for i in range(8)]]
    db = make_db(tmp_path, plays)
    snap = db.load_snapshot(1)
    profiles = build_profiles(snap, FakeTmdb(), now=T0 + 10_000)
    engine = {(s.media_type, s.tmdb_id): s.finishers for p in profiles.values() for s in p.seeds}
    idx = h.snapshot_index(db)
    h.finish(idx, FakeTmdb().details)
    assert len(engine) >= 4 and any(n >= 2 for n in engine.values())         # not vacuous
    for key, n in engine.items():
        assert idx.finishers.get(key, 0) == n, key



def test_warm_gone_ids_remembered_not_an_outage(tmp_path):
    from recommender.clients.base import ApiError
    db = make_db(tmp_path, BASE)
    idx = h.snapshot_index(db)

    def gone(mt, tid):
        raise ApiError("tmdb: HTTP 404", status=404)
    w = h.warm_details(idx, lambda *_: None, gone)
    assert not w.gave_up and w.failed == 0 and w.attempted == len(idx.library)
    assert all(v == {} for v in w.details.values()) and len(w.details) == len(idx.library)
    again = h.warm_details(idx, lambda mt, tid: w.details.get((mt, tid)), lambda *_: pytest.fail("retried a gone id"))
    assert again.attempted == 0


def test_ask_history_season0_event_counts_as_engagement_not_finish(tmp_path):
    """tv-feedback: a show-level prompt event (tv, season 0) means "started", so it's recent taste, not a finish."""
    db = make_db(tmp_path, BASE)
    db.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, kids, state)"
                    " VALUES (?, 'tv', 101, 0, ?, 0, 'new')", (ALICE, T0 + 900))
    db.conn.commit()
    v = h.asker_view(db, h.snapshot_index(db), ALICE, details)
    assert v.history[0] == ("tv", 101) and ("tv", 101) not in v.finished
