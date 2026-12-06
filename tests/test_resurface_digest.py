"""resurface T13: the digest's "Already on Plex" group (R5). Render is pure; claim through the digest service."""

import asyncio

import pytest
from test_digest import add_run, digest_rows, env, run_pass  # noqa: F401 - the env fixture
from test_digest_render import CLOSE, MACHINE, MON, pick, selects, texts, week

from recommender import resurface_store as rs
from recommender.feedback.digest_render import DigestContent, DigestPick, build_digest, header_text, shown_picks, text_length


def again(rec_id=50, lane="movie", score=0.2, **kw):
    return pick(rec_id, lane, score, title=f"Old {rec_id}", resurfaced=True, status=kw.pop("status", "playable"),
                plex=kw.pop("plex", (MACHINE, "4242")), **kw)


def content(picks):
    return DigestContent(digest_id=12, run_date=MON, scheduled=True, picks=picks, closes_on=CLOSE)


def test_header_counts_new_then_resurfaced():
    c = week()
    c.picks.append(again())
    assert header_text(c).endswith("· 7 new titles · 1 already on Plex")


def test_header_unchanged_without():
    assert header_text(week()).endswith("· 7 new titles")


def test_zero_new_one_resurfaced_posts():
    c = content([again()])
    assert header_text(c).endswith("· 0 new titles · 1 already on Plex")
    v = build_digest(c)
    assert any("Already on Plex" in t for t in texts(v)) and len(selects(v)) == 1


def test_already_on_plex_group_last_with_library():
    c = week()
    c.picks.append(again(lane="anime_tv"))
    rows, _ = shown_picks(c.picks)
    assert rows[-1] == ("Already on Plex", c.picks[-1])
    t = texts(build_digest(c))
    old = next(x for x in t if "Old 50" in x)
    assert old.startswith("### Already on Plex") and "**Old 50** (2024) · Anime" in old


def test_cap_8_resurfaced_always_shown():
    c = week(n_extra=4)
    c.picks += [again(50, score=0.01), again(51, lane="tv", score=0.0)]
    rows, hidden = shown_picks(c.picks)
    assert len(rows) == 8 and [p.rec_id for _, p in rows][-2:] == [50, 51]
    assert hidden == len(c.picks) - 8
    assert any(t.startswith(f"+{hidden} more") for t in texts(build_digest(c)))


def test_worst_case_limits():
    reason = ("Requested by " + "N" * 30 + " · because " + "x" * 80)[:80]
    lanes = ["movie", "movie", "movie", "tv", "tv", "anime_tv"]
    picks = [DigestPick(rec_id=10 ** 9 + i, lane=lanes[i], title="W" * 200, year=2026, score=1 - i / 10, reason=reason,
                        status="playable", plex=(MACHINE, "9" * 12), counts={"seen": 99, "want": 99, "not_for_me": 99})
             for i in range(6)]
    picks += [DigestPick(rec_id=10 ** 9 + 10 + i, lane="anime_movie", title="W" * 200, year=2026, score=0, reason=reason,
                         status="playable", plex=(MACHINE, "9" * 12), counts={"seen": 99, "want": 99, "not_for_me": 99},
                         resurfaced=True) for i in range(2)]
    picks += [pick(i, "movie", 0) for i in range(30)]
    v = build_digest(content(picks))
    assert v.total_children_count <= 27 and text_length(v) < 4000


def test_watch_link_from_first_post():
    t = texts(build_digest(content([again()])))
    assert any("[Watch on Plex](" in x and "4242" in x for x in t)


def test_no_machine_id_on_plex_text():
    t = "\n".join(texts(build_digest(content([again(plex=None)]))))
    assert "On Plex" in t and "On its way" not in t and "Watch on Plex" not in t


def test_deleted_resurfaced_shows_no_longer_on_plex():
    t = "\n".join(texts(build_digest(content([again(status="removed", plex=None)]))))
    assert "No longer on Plex" in t


def test_claim_resurfaced_playable_with_rating_key(env):  # noqa: F811
    rid = add_run(env.d, picks=2)
    rs.record_pick(env.d.conn, rs.Pick(run_id=rid, lane="movie", media_type="movie", tmdb_id=777, title="Old One",
                                       score=0.1, reason="Highly rated Drama", features={}, arr_id=1, cycle_pos=0,
                                       lane_wanted="movie", source="other", marked_at=1.0, plex_rating_key="4242"))
    env.d.conn.commit()
    run_pass(env.service())
    rows = env.d.conn.execute("SELECT dp.status, dp.rating_key, r.kind FROM digest_pick dp JOIN recommendation r"
                              " ON r.id = dp.rec_id ORDER BY dp.position").fetchall()
    assert ("playable", "4242", "resurfaced") in [tuple(r) for r in rows]
    assert [r[0] for r in rows].count("coming") == 2
    c = env.service().content(digest_rows(env.d)[0]["id"])
    assert sum(p.resurfaced for p in c.picks) == 1 and header_text(c).endswith("· 2 new titles · 1 already on Plex")


def test_answers_on_resurfaced_stored(env):  # noqa: F811
    from recommender.feedback.store import save_answer
    rid = add_run(env.d, picks=1)
    rec = rs.record_pick(env.d.conn, rs.Pick(run_id=rid, lane="movie", media_type="movie", tmdb_id=778, title="Old Two",
                                             score=0.1, reason="r", features={}, arr_id=1, cycle_pos=0, lane_wanted="movie",
                                             source="other", marked_at=1.0, plex_rating_key="1"))
    env.d.conn.commit()
    run_pass(env.service())
    did = digest_rows(env.d)[0]["id"]
    save_answer(env.d.conn, source="digest", ref_id=did, rec_id=rec, discord_user_id="100000000000000001",
                plex_user_id=None, answer="seen", now=1.0, media_type="movie", tmdb_id=778)
    env.d.conn.commit()
    c = env.service().content(did)
    assert next(p for p in c.picks if p.resurfaced).counts == {"seen": 1}
