"""T26: the feedback health page (M1.9, M6.14). Synthetic people, IDs and titles only."""

import datetime as dt

from fastapi.testclient import TestClient
from test_web import BASE, _cfg, _secrets

from recommender.console.main import build
from recommender.console.views_feedback import feedback_context, week_start
from recommender.db import DB
from recommender.feedback.schedule import TZ

NOW = dt.datetime(2026, 12, 1, 12, 0, tzinfo=TZ).timestamp()          # Tue 1 Dec 2026, noon Chicago
MON = dt.datetime(2026, 11, 30, 0, 0, tzinfo=TZ).timestamp()          # this week's Monday
H, DAY = 3600, 86400
A, B, C = "11111111111111111", "22222222222222222", "33333333333333333"


def prompt(d, pid, did, tmdb, status, sent=None, due=None, kids=0):
    d.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, kids, state)"
                   " VALUES (?, 'movie', ?, 0, ?, ?, 'prompted')", (pid, tmdb, (sent or due or NOW) - H, kids))
    return d.conn.execute("INSERT INTO prompt (plex_user_id, discord_user_id, media_type, tmdb_id, season, due_at, sent_at,"
                          " status) VALUES (?, ?, 'movie', ?, 0, ?, ?, ?)",
                          (pid, did, tmdb, due if due is not None else sent, sent, status)).lastrowid


def answer(d, prompt_id, did, ans="loved"):
    d.conn.execute("INSERT INTO feedback (source, ref_id, discord_user_id, answer, created_at, updated_at)"
                   " VALUES ('dm', ?, ?, ?, ?, ?)", (prompt_id, did, ans, NOW, NOW))


def ctx(d, now=NOW):
    return feedback_context(d, now=now, cap=2, quiet=["22:00", "09:00"])


def test_weekly_rollup_numbers(tmp_path):
    d = DB(tmp_path / "e.db")
    p1 = prompt(d, 1, A, 1, "sent", sent=MON + 10 * H)
    p2 = prompt(d, 2, B, 2, "sent", sent=MON + 11 * H)
    prompt(d, 3, C, 3, "expired", sent=MON + 12 * H)
    prompt(d, 4, "44444444444444444", 4, "undeliverable", due=MON + 13 * H)
    prompt(d, 5, "55555555555555555", 5, "sending", due=NOW - 2 * H)         # outcome never came back
    prompt(d, 6, "66666666666666666", 6, "sending", due=NOW - 60)            # still in flight: not "unknown"
    prompt(d, 7, "77777777777777777", 7, "dropped", due=MON + 14 * H)        # never sent: not counted at all
    prompt(d, 1, A, 8, "expired", sent=MON - 3 * DAY)                         # last week
    answer(d, p1, A)
    answer(d, p2, B, "not_for_me")
    d.conn.execute("INSERT INTO dm_event (discord_user_id, kind, at) VALUES (?, 'stop', ?)", (A, MON + 20 * H))
    d.conn.execute("INSERT INTO dm_event (discord_user_id, kind, at) VALUES (?, 'stop', ?)", (A, MON + 21 * H))  # one viewer
    d.conn.execute("INSERT INTO dm_event (discord_user_id, kind, at) VALUES (?, 'not_me', ?)", (B, MON + 22 * H))
    for i in range(2):
        d.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, state)"
                       " VALUES (9, 'movie', ?, 0, ?, 'dropped')", (100 + i, MON + 5 * H))
    d.conn.commit()
    c = ctx(d)
    w, last = c["weeks"][0], c["weeks"][1]
    assert w["label"] == "week of Mon 30 Nov 2026" and last["label"] == "week of Mon 23 Nov 2026"
    assert (w["sent"], w["delivered"], w["answered"], w["undeliverable"], w["unknown"]) == (6, 3, 2, 1, 1)
    assert w["s2"] == 66.7                                       # S2: answered / delivered
    assert (w["stops"], w["prompted"], w["s3"], w["not_me"]) == (1, 3, 33.3, 1)   # S3: stoppers / prompted viewers
    assert w["dropped"] == 2 and w["violations"] == 0
    assert (last["sent"], last["delivered"], last["s2"]) == (1, 1, 0.0)
    assert len(c["weeks"]) == 8 and c["weeks"][2]["s2"] is None and c["weeks"][2]["s3"] is None


def test_s4_violations_cap_quiet_hours_and_kids(tmp_path):
    d = DB(tmp_path / "e.db")
    for i in range(3):                                           # 3 counted prompts to one person in 7 days, cap 2
        prompt(d, 1, A, i + 1, "sent", sent=MON + 10 * H + i * DAY)
    prompt(d, 2, B, 10, "sent", sent=MON - 6 * DAY + 10 * H)     # 2 per 7 days, spread out: fine
    prompt(d, 2, B, 11, "sent", sent=MON + 10 * H)
    prompt(d, 2, B, 12, "sent", sent=MON + 7 * DAY + 11 * H - 7 * DAY + 2 * DAY)  # third within 7 days of the second only
    prompt(d, 3, C, 20, "sent", sent=MON + 23 * H)               # 23:00: inside the quiet hours
    prompt(d, 4, "44444444444444444", 21, "sent", sent=MON + 12 * H, kids=1)   # a kids title
    prompt(d, 5, "55555555555555555", 22, "undeliverable", due=MON + 23 * H + 30 * 60)   # refused: no DM went out
    d.conn.commit()
    w = ctx(d, now=MON + 6 * DAY)["weeks"][0]
    assert w["violations"] == 1 + 1 + 1 + 0                      # cap (A's third), quiet, kids; B stays within 2


def test_week_starts_on_monday_across_dst():
    tue = dt.datetime(2026, 3, 10, 9, 0, tzinfo=TZ).timestamp()   # after the 8 Mar DST change
    assert dt.datetime.fromtimestamp(week_start(tue), TZ) == dt.datetime(2026, 3, 9, 0, 0, tzinfo=TZ)
    sun = dt.datetime(2026, 3, 8, 23, 0, tzinfo=TZ).timestamp()
    assert dt.datetime.fromtimestamp(week_start(sun), TZ) == dt.datetime(2026, 3, 2, 0, 0, tzinfo=TZ)


def _digest(d):
    run = d.start_run("run")
    d.conn.execute("UPDATE run SET started_at = ? WHERE id = ?", (MON + 10 * H, run))
    recs = [d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources,"
                           " features, added_at, status) VALUES (?, 'movie', 'movie', ?, ?, 2020, 0.5, '[]', '{}', ?, 'added')",
                           (run, 500 + i, f"Pick {i}", MON)).lastrowid for i in range(2)]
    dg = d.conn.execute("INSERT INTO digest (run_id, state, posted_at) VALUES (?, 'posted', ?)", (run, MON + 11 * H)).lastrowid
    for i, r in enumerate(recs):
        d.conn.execute("INSERT INTO digest_pick (digest_id, rec_id, position, status) VALUES (?, ?, ?, 'coming')", (dg, r, i))
    for did, pid, rec, ans in ((A, 1, recs[0], "seen"), (A, 1, recs[1], "want"), (B, None, recs[0], "seen"),
                               (C, 3, recs[0], "not_for_me")):
        d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, plex_user_id, answer, created_at,"
                       " updated_at) VALUES ('digest', ?, ?, ?, ?, ?, ?, ?)", (dg, rec, did, pid, ans, NOW, NOW))
    d.conn.commit()
    return run, recs


def test_digest_responders_and_answers_per_pick(tmp_path):
    d = DB(tmp_path / "e.db")
    run, recs = _digest(d)
    (g,) = ctx(d)["digests"]
    assert (g["run_id"], g["state"], g["linked"], g["unlinked"], g["answers"], g["seen"]) == (run, "posted", 2, 1, 4, 2)
    assert g["picks"][0]["answers"] == [("Seen it", 2), ("Want it", 0), ("Not for me", 1)]
    assert g["picks"][1]["answers"] == [("Seen it", 0), ("Want it", 1), ("Not for me", 0)]


def test_failed_digest_shown_without_its_error_text(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    d.conn.execute("INSERT INTO digest (run_id, state, error) VALUES (?, 'failed', 'https://discord.com/api/x?token=SECRET')", (run,))
    d.conn.commit()
    page = TestClient(build(_cfg(tmp_path), _secrets(), d)[0], base_url=BASE).get("/feedback").text
    assert "failed (see the console" in page and "SECRET" not in page


def test_feedback_page_renders(tmp_path):
    d = DB(tmp_path / "e.db")
    _digest(d)
    p = prompt(d, 1, A, 1, "sent", sent=NOW - H)
    answer(d, p, A)
    d.conn.commit()
    page = TestClient(build(_cfg(tmp_path), _secrets(), d)[0], base_url=BASE).get("/feedback").text
    assert "Post-watch DMs by week" in page and "Pick 0" in page and "Seen it" in page
    assert "no snapshot yet" in page and A not in page          # no Discord IDs on the page


# --- edge cases (tester, T26) ---------------------------------------------------------------------

def _viol(d, now=None, cap=2):
    return feedback_context(d, now=now or NOW, cap=cap, quiet=["22:00", "09:00"])


def test_week_start_exactly_monday_midnight_and_one_second_before():
    assert week_start(MON) == MON
    assert week_start(MON - 1) == MON - 7 * DAY
    assert week_start(MON + 7 * DAY - 1) == MON


def test_week_start_across_fall_back_dst():
    # US DST ends Sun 1 Nov 2026: Monday 2 Nov 00:00 is CST, Monday 26 Oct 00:00 is CDT
    mon = dt.datetime(2026, 11, 2, 0, 0, tzinfo=TZ).timestamp()
    prev = dt.datetime(2026, 10, 26, 0, 0, tzinfo=TZ).timestamp()
    assert week_start(mon) == mon and week_start(mon - 1) == prev
    assert mon - prev == 7 * DAY + H                               # the 25-hour-day week
    d_now = dt.datetime(2026, 11, 4, 12, 0, tzinfo=TZ).timestamp()
    import tempfile, pathlib
    with tempfile.TemporaryDirectory() as t:
        d = DB(pathlib.Path(t) / "e.db")
        labels = [w["label"] for w in feedback_context(d, now=d_now, cap=2, quiet=["22:00", "09:00"])["weeks"]]
    assert len(set(labels)) == 8 and labels[0] == "week of Mon 02 Nov 2026" and labels[1] == "week of Mon 26 Oct 2026"


def test_prompt_at_exact_week_boundary_lands_in_new_week(tmp_path):
    d = DB(tmp_path / "e.db")
    prompt(d, 1, A, 1, "sent", sent=MON)
    prompt(d, 2, B, 2, "sent", sent=MON - 1)
    d.conn.commit()
    w = ctx(d)["weeks"]
    assert (w[0]["sent"], w[1]["sent"]) == (1, 1)


def test_cap_exactly_cap_is_fine_and_cap_plus_one_violates(tmp_path):
    d = DB(tmp_path / "e.db")
    for i in range(2):
        prompt(d, 1, A, i + 1, "sent", sent=MON + 10 * H + i * H)
    d.conn.commit()
    assert _viol(d)["weeks"][0]["violations"] == 0
    prompt(d, 1, A, 3, "sent", sent=MON + 12 * H)
    d.conn.commit()
    assert _viol(d)["weeks"][0]["violations"] == 1


def test_cap_prompts_exactly_7_days_apart_are_not_in_one_window(tmp_path):
    d = DB(tmp_path / "e.db")
    t0 = MON - 7 * DAY + 10 * H
    prompt(d, 1, A, 1, "sent", sent=t0)
    prompt(d, 1, A, 2, "sent", sent=t0 + 7 * DAY)                  # exactly 7 days later
    d.conn.commit()
    assert sum(w["violations"] for w in _viol(d, cap=1)["weeks"]) == 0
    prompt(d, 1, A, 3, "sent", sent=t0 + 14 * DAY - 1)             # 1 s short of 7 days after the second
    d.conn.commit()
    assert sum(w["violations"] for w in _viol(d, cap=1, now=t0 + 15 * DAY)["weeks"]) == 1


def test_cap_counts_sending_and_expired_but_not_undeliverable_or_dropped(tmp_path):
    d = DB(tmp_path / "e.db")
    prompt(d, 1, A, 1, "sending", due=MON + 10 * H)
    prompt(d, 1, A, 2, "expired", sent=MON + 11 * H)
    prompt(d, 1, A, 3, "undeliverable", due=MON + 12 * H)
    prompt(d, 1, A, 4, "dropped", due=MON + 13 * H)
    d.conn.commit()
    assert _viol(d, now=MON + 2 * DAY)["weeks"][0]["violations"] == 0      # 2 counted, cap 2
    prompt(d, 1, A, 5, "sending", due=MON + 14 * H)
    d.conn.commit()
    assert _viol(d, now=MON + 2 * DAY)["weeks"][0]["violations"] == 1


def test_quiet_hours_boundaries(tmp_path):
    d = DB(tmp_path / "e.db")
    for i, off in enumerate((22 * H, 22 * H - 1, 9 * H, 9 * H - 1, 0)):      # in, out, out, in, in (midnight)
        prompt(d, 10 + i, f"{i + 1}" * 17, 100 + i, "sent", sent=MON + off)
    d.conn.commit()
    assert _viol(d, now=MON + 2 * DAY)["weeks"][0]["violations"] == 3


def test_sending_unknown_threshold(tmp_path):
    d = DB(tmp_path / "e.db")
    prompt(d, 1, A, 1, "sending", due=NOW - 600)                   # exactly 10 minutes: still in flight
    prompt(d, 2, B, 2, "sending", due=NOW - 599)
    prompt(d, 3, C, 3, "sending", due=NOW - 601)                   # just over: unknown
    d.conn.commit()
    w = ctx(d)["weeks"][0]
    assert (w["sent"], w["delivered"], w["unknown"]) == (3, 0, 1)


def test_digest_with_no_picks_and_with_no_answers(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    d.conn.execute("UPDATE run SET started_at = ? WHERE id = ?", (MON + H, run))
    d.conn.execute("INSERT INTO digest (run_id, state, posted_at) VALUES (?, 'posted', ?)", (run, MON + 2 * H))
    d.conn.commit()
    (g,) = ctx(d)["digests"]
    assert g["picks"] == [] and (g["linked"], g["unlinked"], g["answers"], g["seen"]) == (0, 0, 0, 0)
    run2, recs = _digest(d)                                         # picks, then wipe the answers
    d.conn.execute("DELETE FROM feedback")
    d.conn.commit()
    g2 = [x for x in ctx(d)["digests"] if x["run_id"] == run2][0]
    assert g2["answers"] == 0 and all(n == 0 for p in g2["picks"] for _, n in p["answers"])
    page = TestClient(build(_cfg(tmp_path), _secrets(), d)[0], base_url=BASE).get("/feedback").text
    assert "Post-watch DMs by week" in page


def test_empty_db_context_and_page(tmp_path):
    d = DB(tmp_path / "e.db")
    c = ctx(d)
    assert len(c["weeks"]) == 8 and all(w["sent"] == 0 and w["s2"] is None for w in c["weeks"])
    assert c["digests"] == [] and c["linked"] == 0
    assert TestClient(build(_cfg(tmp_path), _secrets(), d)[0], base_url=BASE).get("/feedback").status_code == 200


def test_kids_prompt_counts_even_when_undeliverable_or_unsent(tmp_path):
    d = DB(tmp_path / "e.db")
    prompt(d, 1, A, 1, "sent", sent=MON + 12 * H, kids=1)
    d.conn.commit()
    assert _viol(d, now=MON + DAY)["weeks"][0]["violations"] == 1


def test_expired_without_sent_at_is_unknown_not_delivered(tmp_path):
    d = DB(tmp_path / "e.db")
    prompt(d, 1, A, 1, "expired", due=MON + 10 * H)              # an unknown-outcome claim that expire_pass closed
    prompt(d, 2, B, 2, "sent", sent=MON + 11 * H)
    d.conn.commit()
    w = ctx(d)["weeks"][0]
    assert (w["sent"], w["delivered"], w["unknown"], w["prompted"]) == (2, 1, 1, 1)


def test_unknown_outcome_inside_quiet_hours_counts_as_a_breach(tmp_path):
    d = DB(tmp_path / "e.db")
    prompt(d, 1, A, 1, "sending", due=MON + 23 * H)              # may have gone out at 23:00
    d.conn.commit()
    assert ctx(d, now=MON + 2 * DAY)["weeks"][0]["violations"] == 1


def test_stop_rate_counts_last_weeks_dm_and_stays_under_100(tmp_path):
    d = DB(tmp_path / "e.db")
    prompt(d, 1, A, 1, "sent", sent=MON - 2 * DAY)               # DM last week, Stop this week
    prompt(d, 2, B, 2, "sent", sent=MON + 10 * H)
    d.conn.execute("INSERT INTO dm_event (discord_user_id, kind, at) VALUES (?, 'stop', ?)", (A, MON + 5 * H))
    d.conn.commit()
    w = ctx(d)["weeks"][0]
    assert (w["stops"], w["s3"]) == (1, 50.0)


def test_linked_by_week_from_the_sync_record(tmp_path):
    from recommender.feedback.identity import SeerrUser, sync_from_seerr
    from recommender.feedback.store import FeedbackStore
    d = DB(tmp_path / "e.db")
    run = d.start_run("collect")
    d.save_snapshot(run, {"plays": [{"user_id": 1, "user": "a", "date": NOW, "tmdb_id": 1, "media_type": "movie"},
                                    {"user_id": 2, "user": "b", "date": NOW, "tmdb_id": 1, "media_type": "movie"}]})

    class FakeSeerr:
        pass
    import recommender.feedback.identity as ident
    orig = ident.fetch_seerr_users
    ident.fetch_seerr_users = lambda s: [SeerrUser(1, "a", [A])]
    try:
        sync_from_seerr(FakeSeerr(), FeedbackStore(d), now=MON + 3 * H)
    finally:
        ident.fetch_seerr_users = orig
    c = ctx(d)
    assert c["weeks"][0]["linked"] == {"linked": 1, "active": 2, "share": 0.5}
    assert c["weeks"][1]["linked"] is None                       # before recording started
    page = TestClient(build(_cfg(tmp_path), _secrets(), d)[0], base_url=BASE).get("/feedback").text
    assert "1 of 2, 50%" in page and "not recorded" in page


def test_weekly_coverage_failure_never_fails_the_sync(tmp_path, monkeypatch):
    from recommender.feedback import identity as ident
    from recommender.feedback.store import FeedbackStore
    d = DB(tmp_path / "e.db")
    monkeypatch.setattr(ident, "fetch_seerr_users", lambda s: [ident.SeerrUser(1, "a", [A])])
    monkeypatch.setattr(ident, "coverage", lambda db: 1 / 0)
    rep = ident.sync_from_seerr(object(), FeedbackStore(d), now=NOW)
    assert rep.linked == 1 and not d.conn.in_transaction


def test_digest_people_counted_once_across_linking(tmp_path):
    d = DB(tmp_path / "e.db")
    run, recs = _digest(d)
    dg = d.conn.execute("SELECT id FROM digest").fetchone()[0]
    d.conn.execute("UPDATE feedback SET plex_user_id = NULL WHERE discord_user_id = ? AND rec_id = ?", (A, recs[1]))
    d.conn.commit()
    (g,) = ctx(d)["digests"]
    assert (g["linked"], g["unlinked"], g["people"]) == (2, 2, 3)


# --- tv-feedback T9: show prompts by week and the quiet-signal list -------------------------------------
from recommender.feedback.store import kv_set  # noqa: E402
from recommender.feedback.watch import TV_LAUNCH_KEY  # noqa: E402


def show_prompt(d, pid, did, tmdb, status, sent, first_at=None):
    d.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, kids, state)"
                   " VALUES (?, 'tv', ?, 0, ?, 0, 'prompted')", (pid, tmdb, sent - H))
    if first_at is not None:
        d.conn.execute("INSERT INTO show_progress (plex_user_id, tmdb_id, title, start_season, threshold, episodes,"
                       " start_episodes, first_at, last_at, state) VALUES (?, ?, 'Invented Show', 1, 3, 3, 3, ?, ?,"
                       " 'reached')", (pid, tmdb, first_at, sent - H))
    return d.conn.execute("INSERT INTO prompt (plex_user_id, discord_user_id, media_type, tmdb_id, season, due_at, sent_at,"
                          " status) VALUES (?, ?, 'tv', ?, 0, ?, ?, ?)", (pid, did, tmdb, sent, sent, status)).lastrowid


def signal(d, pid, tmdb, kind, at, recorded, season=1, origin="live", withdrawn=None, episodes=None):
    d.conn.execute("INSERT INTO quiet_signal (plex_user_id, media_type, tmdb_id, kind, season, at, recorded_at, episodes,"
                   " threshold, origin, withdrawn_at) VALUES (?, 'tv', ?, ?, ?, ?, ?, ?, 3, ?, ?)",
                   (pid, tmdb, kind, season, at, recorded, episodes, origin, withdrawn))


def test_feedback_week_show_columns(tmp_path):
    d = DB(tmp_path / "e.db")
    kv_set(d.conn, TV_LAUNCH_KEY, repr(MON - 30 * DAY))
    p1 = show_prompt(d, 1, A, 200, "sent", MON + 10 * H)
    show_prompt(d, 2, B, 201, "sent", MON + 11 * H)
    prompt(d, 3, C, 5, "sent", sent=MON + 12 * H)                              # a movie: not in the show table
    answer(d, p1, A)
    d.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, state)"
                   " VALUES (4, 'tv', 202, 0, ?, 'dropped')", (MON + 5 * H,))
    signal(d, 5, 203, "abandoned", MON - 30 * DAY, MON + 6 * H, episodes=1)
    signal(d, 6, 203, "abandoned", MON - 30 * DAY, MON + 7 * H, withdrawn=MON + 9 * H, episodes=2)
    signal(d, 7, 204, "finished_season", MON + 8 * H, MON + 8 * H)
    signal(d, 8, 204, "finished_season", MON + 8 * H, MON + 8 * H, origin="switchover")   # not new information
    d.conn.commit()
    w = ctx(d)["show_weeks"][0]
    assert (w["sent"], w["answered"], w["dropped"], w["abandoned"], w["withdrawn"], w["finished"]) == (2, 1, 1, 2, 1, 1)
    assert ctx(d)["weeks"][0]["sent"] == 3                                     # the main DM table counts both


def test_median_first_episode_to_prompt_post_launch_only(tmp_path):
    d = DB(tmp_path / "e.db")
    kv_set(d.conn, TV_LAUNCH_KEY, repr(MON - 10 * DAY))
    show_prompt(d, 1, A, 200, "sent", MON + 10 * H, first_at=MON + 10 * H - 2 * DAY)
    show_prompt(d, 2, B, 201, "sent", MON + 11 * H, first_at=MON + 11 * H - 4 * DAY)
    show_prompt(d, 3, C, 202, "sent", MON + 12 * H, first_at=MON - 90 * DAY)   # resumed from before go-live
    d.conn.commit()
    assert ctx(d)["show_weeks"][0]["median_days"] == 3.0
    d2 = DB(tmp_path / "f.db")
    assert ctx(d2)["show_weeks"][0]["median_days"] is None                     # no go-live yet, no prompts


def test_quiet_list_labelled_not_answers(tmp_path):
    d = DB(tmp_path / "e.db")
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, source) VALUES (5, 'Viewer Five', 'seerr')")
    d.conn.execute("INSERT INTO show_progress (plex_user_id, tmdb_id, title, start_season, threshold, episodes,"
                   " start_episodes, first_at, last_at, state, kids) VALUES (5, 203, 'Invented Show', 1, 3, 2, 2, 1, 1,"
                   " 'abandoned', 0)")
    signal(d, 5, 203, "abandoned", NOW - 25 * DAY, NOW - DAY, episodes=2, withdrawn=NOW - 60)
    signal(d, 9, 205, "finished_season", NOW - 2 * DAY, NOW - 2 * DAY, season=2)
    signal(d, 5, 206, "finished_season", NOW - 40 * DAY, NOW - 40 * DAY)       # older than 30 days
    d.conn.commit()
    q = ctx(d)["quiet_signals"]
    assert [x["kind"] for x in q] == ["abandoned", "finished season 2"]
    assert q[0]["viewer"] == "Viewer Five" and q[0]["title"] == "Invented Show" and q[0]["detail"] == "2 of 3 episodes"
    assert q[0]["withdrawn"] and q[1]["viewer"] == "a Plex account (name unknown)"
    assert q[1]["title"] == "a show (title not recorded)"
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    page = TestClient(app, base_url=BASE).get("/feedback").text
    assert "Quiet signals (not answers)" in page and "Viewer Five" in page and "withdrawn (came back)" in page
    assert "TV and anime show prompts by week" in page and "203" not in page


def test_pages_no_raw_ids(tmp_path):
    d = DB(tmp_path / "e.db")
    kv_set(d.conn, TV_LAUNCH_KEY, repr(MON - 10 * DAY))
    show_prompt(d, 424242, A, 987654, "sent", MON + 10 * H, first_at=MON)
    signal(d, 424242, 987654, "finished_season", NOW - DAY, NOW - DAY)
    d.conn.commit()
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    page = TestClient(app, base_url=BASE).get("/feedback").text
    assert "424242" not in page and "987654" not in page and A not in page


# --- T9 tester additions: edge cases ---------------------------------------------------------------------
def test_show_weeks_dst_boundaries(tmp_path):
    """Fall-back (Sun 1 Nov 2026) and spring-forward (Sun 8 Mar 2026): late Sunday and early Monday land in
    different weeks, and the week labels stay Mondays."""
    d = DB(tmp_path / "e.db")
    sun_late = dt.datetime(2026, 11, 1, 23, 30, tzinfo=TZ).timestamp()
    mon_early = dt.datetime(2026, 11, 2, 0, 30, tzinfo=TZ).timestamp()
    show_prompt(d, 1, A, 200, "sent", sun_late)
    show_prompt(d, 2, B, 201, "sent", mon_early)
    d.conn.commit()
    now = dt.datetime(2026, 11, 4, 12, 0, tzinfo=TZ).timestamp()
    w = feedback_context(d, now=now, cap=2, quiet=["22:00", "09:00"])["show_weeks"]
    assert w[0]["label"] == "week of Mon 02 Nov 2026" and w[1]["label"] == "week of Mon 26 Oct 2026"
    assert (w[0]["sent"], w[1]["sent"]) == (1, 1)
    d2 = DB(tmp_path / "f.db")
    sun_late = dt.datetime(2026, 3, 8, 23, 30, tzinfo=TZ).timestamp()
    mon_early = dt.datetime(2026, 3, 9, 0, 30, tzinfo=TZ).timestamp()
    signal(d2, 1, 300, "abandoned", sun_late, sun_late, episodes=1)
    signal(d2, 2, 301, "abandoned", mon_early, mon_early, episodes=1)
    d2.conn.commit()
    now = dt.datetime(2026, 3, 11, 12, 0, tzinfo=TZ).timestamp()
    w = feedback_context(d2, now=now, cap=2, quiet=["22:00", "09:00"])["show_weeks"]
    assert (w[0]["abandoned"], w[1]["abandoned"]) == (1, 1) and len({x["label"] for x in w}) == len(w)


def test_show_prompt_without_show_progress_row(tmp_path):
    d = DB(tmp_path / "e.db")
    kv_set(d.conn, TV_LAUNCH_KEY, repr(MON - 10 * DAY))
    show_prompt(d, 1, A, 200, "sent", MON + 10 * H)                           # no show_progress row
    d.conn.commit()
    w = ctx(d)["show_weeks"][0]
    assert w["sent"] == 1 and w["median_days"] is None


def test_tv_launch_key_missing_still_counts(tmp_path):
    d = DB(tmp_path / "e.db")
    show_prompt(d, 1, A, 200, "sent", MON + 10 * H, first_at=MON)             # no launch key: no median, no crash
    d.conn.commit()
    w = ctx(d)["show_weeks"][0]
    assert w["sent"] == 1 and w["median_days"] is None
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    assert TestClient(app, base_url=BASE).get("/feedback").status_code == 200


def test_empty_db_show_sections(tmp_path):
    d = DB(tmp_path / "e.db")
    c = ctx(d)
    assert len(c["show_weeks"]) == 8 and c["quiet_signals"] == []
    assert all(w["sent"] == w["abandoned"] == w["finished"] == 0 and w["median_days"] is None for w in c["show_weeks"])
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    page = TestClient(app, base_url=BASE).get("/feedback").text
    assert "None in the last 30 days." in page


def test_quiet_list_html_in_title_and_name_is_escaped(tmp_path):
    d = DB(tmp_path / "e.db")
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, source) VALUES (5, '<script>alert(1)</script>', 'seerr')")
    d.conn.execute("INSERT INTO show_progress (plex_user_id, tmdb_id, title, start_season, threshold, episodes,"
                   " start_episodes, first_at, last_at, state) VALUES (5, 203, '<img src=x onerror=alert(2)>', 1, 3, 2, 2,"
                   " 1, 1, 'abandoned')")
    signal(d, 5, 203, "abandoned", NOW - DAY, NOW - DAY, episodes=2)
    d.conn.commit()
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    page = TestClient(app, base_url=BASE).get("/feedback").text
    assert "<script>alert(1)" not in page and "<img src=x" not in page
    assert "&lt;script&gt;" in page and "&lt;img src=x" in page


def test_quiet_list_limit_200_newest_first(tmp_path):
    d = DB(tmp_path / "e.db")
    for i in range(230):
        signal(d, 5, 1000 + i, "abandoned", NOW - 2 * DAY, NOW - 2 * DAY + i, episodes=1)
    d.conn.commit()
    c = ctx(d)
    assert len(c["quiet_signals"]) == 200 and c["quiet_more"] == 30          # the cut is counted (review)
    app, _, _ = build(_cfg(tmp_path), _secrets(), d)
    page = TestClient(app, base_url=BASE).get("/feedback").text
    assert "and 30 more not shown" in page
    from recommender.feedback.shows_store import quiet_rows
    rows = quiet_rows(d.conn, since=0)
    assert len(rows) == 201 and rows[0]["tmdb_id"] == 1229 and rows[-1]["tmdb_id"] == 1029   # limit + 1



# --- T9 review fixes ---------------------------------------------------------------------------------------
def test_quiet_list_title_falls_back_to_tmdb_cache_and_prefers_own_row(tmp_path):
    import json
    d = DB(tmp_path / "e.db")
    d.conn.execute("INSERT INTO http_cache (key, body, fetched_at) VALUES (?, ?, 1)",
                   ("console:" + __import__("recommender.clients.tmdb", fromlist=["Tmdb"]).Tmdb.details_key("tv", 207),
                    json.dumps({"name": "Cached Show"})))
    signal(d, 5, 207, "abandoned", NOW - 25 * DAY, NOW - DAY, episodes=1)
    for pid, title in ((4, "Other Name"), (6, "Own Name")):
        d.conn.execute("INSERT INTO show_progress (plex_user_id, tmdb_id, title, start_season, threshold, episodes,"
                       " start_episodes, first_at, last_at, state) VALUES (?, 208, ?, 1, 3, 1, 1, 1, 1, 'watching')",
                       (pid, title))
    signal(d, 6, 208, "abandoned", NOW - 25 * DAY, NOW - DAY + 1, episodes=1)
    d.conn.commit()
    titles = {q["title"] for q in ctx(d)["quiet_signals"]}
    assert titles == {"Cached Show", "Own Name"}


def test_switchover_rows_stay_off_the_30_day_list(tmp_path):
    d = DB(tmp_path / "e.db")
    signal(d, 5, 209, "finished_season", NOW - 400 * DAY, NOW - DAY, origin="switchover")
    signal(d, 5, 210, "finished_season", NOW - 2 * DAY, NOW - 2 * DAY)
    d.conn.commit()
    c = ctx(d)
    assert [q["kind"] for q in c["quiet_signals"]] == ["finished season 1"] and c["quiet_more"] == 0


def test_finished_bucketed_by_play_time_not_recorded_time(tmp_path):
    d = DB(tmp_path / "e.db")
    signal(d, 5, 211, "finished_season", MON - 2 * DAY, MON + 5 * H)        # played last week, recorded this week
    signal(d, 6, 212, "abandoned", MON - 40 * DAY, MON - 3 * DAY, episodes=1)  # recorded last week
    d.conn.commit()
    this, last = ctx(d)["show_weeks"][:2]
    assert (this["finished"], last["finished"]) == (0, 1)
    assert (this["abandoned"], last["abandoned"]) == (0, 1)


def test_show_table_ignores_old_season_prompts_and_events(tmp_path):
    d = DB(tmp_path / "e.db")
    d.conn.execute("INSERT INTO prompt (plex_user_id, discord_user_id, media_type, tmdb_id, season, due_at, sent_at,"
                   " status) VALUES (1, ?, 'tv', 213, 2, ?, ?, 'sent')", (A, MON + H, MON + H))
    d.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, state)"
                   " VALUES (2, 'tv', 214, 1, ?, 'dropped')", (MON + H,))
    d.conn.commit()
    w = ctx(d)["show_weeks"][0]
    assert (w["sent"], w["dropped"]) == (0, 0)


def test_show_answered_counts_delivered_only(tmp_path):
    d = DB(tmp_path / "e.db")
    pid = show_prompt(d, 1, A, 215, "undeliverable", MON + H)
    d.conn.execute("UPDATE prompt SET sent_at = NULL WHERE id = ?", (pid,))
    answer(d, pid, A)
    d.conn.commit()
    w = ctx(d)["show_weeks"][0]
    assert (w["sent"], w["answered"]) == (1, 0)


def test_malformed_cached_title_falls_back_not_500(tmp_path):
    from recommender.clients.tmdb import Tmdb
    d = DB(tmp_path / "e.db")
    for tid, body in ((216, "not json"), (217, "[1, 2]")):
        d.conn.execute("INSERT INTO http_cache (key, body, fetched_at) VALUES (?, ?, 1)",
                       ("console:" + Tmdb.details_key("tv", tid), body))
        signal(d, 5, tid, "abandoned", NOW - 25 * DAY, NOW - DAY + tid, episodes=1)
    d.conn.commit()
    assert {q["title"] for q in ctx(d)["quiet_signals"]} == {"a show (title not recorded)"}


def test_quiet_title_fallback_order(tmp_path):
    """Own row first (even over a lower id); own row without a title falls through; else the lowest id's title."""
    d = DB(tmp_path / "e.db")
    rows = [(5, 300, None), (2, 300, "Other A"), (3, 301, "Lower"), (4, 301, "Higher")]
    for pid, tid, title in rows:
        d.conn.execute("INSERT INTO show_progress (plex_user_id, tmdb_id, title, start_season, threshold, episodes,"
                       " start_episodes, first_at, last_at, state) VALUES (?, ?, ?, 1, 3, 1, 1, 1, 1, 'watching')",
                       (pid, tid, title))
    signal(d, 5, 300, "abandoned", NOW - 25 * DAY, NOW - DAY, episodes=1)      # own title NULL -> "Other A"
    signal(d, 9, 301, "abandoned", NOW - 25 * DAY, NOW - DAY + 1, episodes=1)  # no own row -> lowest id
    d.conn.commit()
    got = {q["title"] for q in ctx(d)["quiet_signals"]}
    assert got == {"Other A", "Lower"}
