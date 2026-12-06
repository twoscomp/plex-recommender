"""resurface T12: the reason line with the requester (R4). Pure, plus one DB-backed dispatch test."""

import pytest

from recommender.reasons import display_reason, resurfaced_display_reason

SEEDS = [{"title": "Knives Out", "tmdb_id": 1, "weight": 0.9, "finished_by": ["Priya", "Kai"]}]


def test_requested_by_first_and_n_others():
    assert resurfaced_display_reason(["Sam"], SEEDS, None) == "Requested by Sam · because Priya and Kai finished Knives Out"
    assert resurfaced_display_reason(["Sam", "Lee"], [], "Highly rated Drama from the 2010s") == \
        "Requested by Sam and 1 other · highly rated Drama from the 2010s"
    assert resurfaced_display_reason(["Sam", "Lee", "Ana"], [], "x" * 3).startswith("Requested by Sam and 2 others")


def test_no_requester_is_the_new_picks_line():
    assert resurfaced_display_reason([], SEEDS, None) == display_reason(SEEDS, None)


def test_taste_shortened_first():
    out = resurfaced_display_reason(["Sam"], [{"title": "A Very Long Seed Title " * 4, "weight": 1, "finished_by": ["Priya"]}],
                                    None)
    assert out.startswith("Requested by Sam · because") and len(out) <= 80 and out.endswith("…")


def test_taste_dropped_when_under_12():
    name = "N" * 60
    assert resurfaced_display_reason([name], SEEDS, None) == f"Requested by {name}"


def test_name_shortened_last():
    out = resurfaced_display_reason(["M" * 120], SEEDS, None)
    assert out.startswith("Requested by MMM") and len(out) <= 80 and out.endswith("…")


def test_measure_budget_used():
    escaped = lambda t: len(t.replace("*", "\\*"))
    out = resurfaced_display_reason(["S*a*m"], SEEDS, None, max_len=40, measure=escaped)
    assert escaped(out) <= 40


def test_name_plain_text():
    out = resurfaced_display_reason(["<@123456789012345678>"], [], "Highly rated Drama")
    assert out.startswith("Requested by <@123456789012345678>")     # the digest escapes mentions, as for every reason


@pytest.mark.parametrize("requesters,seeds,stored", [([], [], "Highly rated Drama from the 2010s"), (["Sam"], SEEDS, None),
                                                     (["Sam"], [], None), ([], SEEDS, None)])
def test_no_negative_social_proof_any_template(requesters, seeds, stored):
    out = resurfaced_display_reason(requesters, seeds, stored).lower()
    for bad in ("unwatched", "nobody", "still", "sitting", "haven't", "no one"):
        assert bad not in out


def test_pick_reason_dispatches_on_kind(tmp_path):
    from recommender import resurface_store as rs
    from recommender.db import DB
    from recommender.reasons import pick_reason
    d = DB(tmp_path / "e.db")
    d.conn.execute("INSERT INTO run (id, started_at, kind, status) VALUES (1, 1, 'run', 'ok')")
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, source) VALUES (7001, 'Sam', 'seerr')")
    rid = rs.record_pick(d.conn, rs.Pick(run_id=1, lane="movie", media_type="movie", tmdb_id=5, title="Old One", score=0.5,
                                         reason="Highly rated Drama from the 2010s", features={}, arr_id=1, cycle_pos=0,
                                         lane_wanted="movie", source="request", marked_at=1.0, requested_by=[7001, 9999]))
    d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, reason, features,"
                   " added_at, status) VALUES (1, 'movie', 'movie', 6, 'New One', 0.5, '[]', 'Trending this week', '{}', 1, 'added')")
    d.conn.commit()
    assert pick_reason(d, rid) == "Requested by Sam · highly rated Drama from the 2010s"   # unknown id skipped
    new_id = d.conn.execute("SELECT id FROM recommendation WHERE tmdb_id = 6").fetchone()[0]
    assert pick_reason(d, new_id) == "Trending this week"
