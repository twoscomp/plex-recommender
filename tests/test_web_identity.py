"""T26: the identity page: coverage, flags, member search, link / unlink / release (M4.2–M4.5, M5.6).
Synthetic people and IDs only."""

import pytest
from fastapi.testclient import TestClient
from test_web import BASE, _cfg, _secrets

from recommender.clients.base import ApiError
from recommender.console.main import build
from recommender.db import DB
from recommender.feedback.identity import SeerrUser, apply_sync

ALEX, SAM, KAI = "100000000000000001", "100000000000000002", "100000000000000003"
NOW = 1_800_000_000
DAY = 86400


@pytest.fixture
def env(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("collect")
    plays = ([{"user_id": 101, "user": "alex", "date": NOW - i * DAY, "tmdb_id": 1, "media_type": "movie"} for i in range(6)]
             + [{"user_id": 102, "user": "sam", "date": NOW - i * DAY, "tmdb_id": 1, "media_type": "movie"} for i in range(3)]
             + [{"user_id": 103, "user": "kai", "date": NOW, "tmdb_id": 1, "media_type": "movie"}])
    d.save_snapshot(run, {"plays": plays})
    apply_sync(d.conn, [SeerrUser(101, "alex", [ALEX])], NOW)        # alex linked from Seerr; sam and kai not in Seerr
    d.conn.commit()
    app = build(_cfg(tmp_path), _secrets(), d)[0]
    calls = []

    def search(q):
        calls.append(q)
        return [{"id": SAM, "username": "sammy", "display": "Sam W"}, {"id": ALEX, "username": "alexr", "display": "Alex R"}]
    app.state.member_search = search
    return d, app, TestClient(app, base_url=BASE), calls


def post(app, client, path, **data):
    return client.post(path, headers={"Origin": BASE}, data={"csrf_token": app.state.csrf.issue(), **data},
                       follow_redirects=False)


def ident(d, pid):
    r = d.conn.execute("SELECT * FROM identity WHERE plex_user_id = ?", (pid,)).fetchone()
    return dict(r) if r else None


def test_coverage_displayed(env):
    d, app, client, _ = env
    page = client.get("/identity").text
    assert "Active viewers linked: <strong>1 of 3</strong>" in page and "60% of plays" in page
    assert ALEX not in page and "…0001" in page                     # Discord IDs masked, never in full


def test_manual_link_from_search(env):
    d, app, client, calls = env
    page = client.get("/identity?search_for=102&q=sa").text
    assert calls == ["sa"] and "Sam W" in page and "Link to sam" in page
    assert "linked to alex: unlink there first" in page             # Alex's Discord user is taken
    r = post(app, client, "/identity/102/link", discord_user_id=SAM)
    assert r.status_code == 303 and r.headers["location"].startswith("/identity?done=linked")
    assert (ident(d, 102)["discord_user_id"], ident(d, 102)["source"], ident(d, 102)["manual_lock"]) == (SAM, "manual", 1)
    assert ident(d, 102)["plex_name"] == "sam"                      # a row created from the snapshot's account name
    apply_sync(d.conn, [SeerrUser(101, "alex", [ALEX]), SeerrUser(102, "sam", [KAI])], NOW + 3600)   # M4.3
    d.conn.commit()
    assert ident(d, 102)["discord_user_id"] == SAM


def test_link_is_one_to_one(env):
    d, app, client, _ = env
    r = post(app, client, "/identity/102/link", discord_user_id=ALEX)
    assert "done=taken" in r.headers["location"]
    assert ident(d, 102) is None and ident(d, 101)["discord_user_id"] == ALEX


def test_unlink_locks(env):
    d, app, client, _ = env
    assert "done=unlinked" in post(app, client, "/identity/101/unlink").headers["location"]
    assert (ident(d, 101)["discord_user_id"], ident(d, 101)["manual_lock"]) == (None, 1)
    apply_sync(d.conn, [SeerrUser(101, "alex", [ALEX])], NOW + 3600)  # Seerr still has the ID: not relinked
    d.conn.commit()
    assert ident(d, 101)["discord_user_id"] is None
    assert "Let Seerr manage it again" in client.get("/identity").text
    assert "done=released" in post(app, client, "/identity/101/release").headers["location"]
    apply_sync(d.conn, [SeerrUser(101, "alex", [ALEX])], NOW + 7200)
    d.conn.commit()
    assert (ident(d, 101)["discord_user_id"], ident(d, 101)["source"]) == (ALEX, "seerr")


def test_release_only_for_an_account_unlinked_by_hand(env):
    d, app, client, _ = env
    assert "done=not_unlinked" in post(app, client, "/identity/101/release").headers["location"]
    assert ident(d, 101)["discord_user_id"] == ALEX


def test_not_me_flag_listed_and_cleared_by_the_owner(env):
    d, app, client, _ = env
    d.conn.execute("UPDATE identity SET flagged = 'not_me' WHERE plex_user_id = 101")
    d.conn.execute("INSERT INTO discord_optout VALUES (?, 'not_me', ?)", (ALEX, NOW))
    d.conn.commit()
    page = client.get("/identity").text
    assert "Needs your attention" in page and "Not me" in page and "they said Not me" in page
    post(app, client, "/identity/101/unlink")                       # the owner fixes the wrong link
    assert ident(d, 101)["flagged"] is None
    assert "Needs your attention" not in client.get("/identity").text
    # the Discord user who said "Not me" is then linked to their own account: the opt-out is lifted
    post(app, client, "/identity/103/link", discord_user_id=ALEX)
    assert d.conn.execute("SELECT 1 FROM discord_optout WHERE discord_user_id = ?", (ALEX,)).fetchone() is None
    assert d.conn.execute("SELECT kind FROM dm_event WHERE discord_user_id = ?", (ALEX,)).fetchone()[0] == "relink"


def test_a_stop_is_never_lifted_by_a_link(env):
    d, app, client, _ = env
    d.conn.execute("INSERT INTO discord_optout VALUES (?, 'stop', ?)", (SAM, NOW))
    d.conn.commit()
    post(app, client, "/identity/102/link", discord_user_id=SAM)
    assert d.conn.execute("SELECT reason FROM discord_optout WHERE discord_user_id = ?", (SAM,)).fetchone()[0] == "stop"


def test_unknown_account_and_bad_ids_refused(env):
    d, app, client, _ = env
    assert post(app, client, "/identity/999/link", discord_user_id=SAM).status_code == 404
    assert post(app, client, "/identity/999/unlink").status_code == 404
    for bad in ("0" + SAM[1:], "12345", "not-an-id", SAM + "x"):
        assert "done=unknown_member" in post(app, client, "/identity/102/link", discord_user_id=bad).headers["location"]
    assert ident(d, 102) is None


def test_writes_need_csrf(env):
    d, app, client, _ = env
    assert client.post("/identity/102/link", headers={"Origin": BASE}, data={"discord_user_id": SAM}).status_code == 403
    assert client.post("/identity/101/unlink", headers={"Origin": "http://evil.example"},
                       data={"csrf_token": app.state.csrf.issue()}).status_code == 403
    assert ident(d, 102) is None and ident(d, 101)["discord_user_id"] == ALEX


def test_search_failure_shows_status_not_detail(env):
    d, app, client, _ = env

    def failing(q):
        raise ApiError("GET https://discord.com/api/v10/guilds/1/members/search?token=SECRET", status=429)
    app.state.member_search = failing
    page = client.get("/identity?search_for=102&q=sa").text
    assert "Discord search failed (status 429)" in page and "SECRET" not in page


def test_search_off_without_token_or_guild(tmp_path):
    d = DB(tmp_path / "e.db")
    app = build(_cfg(tmp_path), _secrets(), d)[0]
    assert getattr(app.state, "member_search", None) is None
    page = TestClient(app, base_url=BASE).get("/identity?search_for=1&q=x").text
    assert "Member search is off" in page
    cfg = _cfg(tmp_path)
    cfg.discord.guild_id = "123456789012345678"
    app2 = build(cfg, _secrets(token="t"), d)[0]
    assert app2.state.member_search is not None


def test_member_search_client_never_retries(tmp_path, monkeypatch):
    from recommender.console import main
    made = {}
    real = main.DiscordRest

    def spy(token, **kw):
        made.update(kw)
        return real(token, **kw)
    monkeypatch.setattr(main, "DiscordRest", spy)
    cfg = _cfg(tmp_path)
    cfg.discord.guild_id = "123456789012345678"
    build(cfg, _secrets(token="t"), DB(tmp_path / "e.db"))
    assert made.get("retries") == 0


def test_identity_page_without_snapshot(tmp_path):
    d = DB(tmp_path / "e.db")
    page = TestClient(build(_cfg(tmp_path), _secrets(), d)[0], base_url=BASE).get("/identity").text
    assert "No snapshot yet" in page and "hasn't run yet" in page


# --- edge cases (tester, T26) ---------------------------------------------------------------------

def test_rows_without_plays_and_active_viewers_without_rows(env):
    d, app, client, _ = env
    d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source, updated_at)"
                   " VALUES (555, 'ghost', ?, 'seerr', ?)", (KAI, NOW))
    d.conn.commit()
    page = client.get("/identity").text
    assert "ghost" in page and "not active this year" in page          # row with no plays
    assert "kai" in page and "not linked" in page                       # active viewer with no row
    assert KAI not in page and "…0003" in page
    assert page.count('id="p') == 4                                     # alex, sam, kai, ghost


def test_link_same_discord_id_again_is_idempotent(env):
    d, app, client, _ = env
    post(app, client, "/identity/102/link", discord_user_id=SAM)
    before = ident(d, 102)
    r = post(app, client, "/identity/102/link", discord_user_id=SAM)
    assert "done=linked" in r.headers["location"]
    after = ident(d, 102)
    assert (after["discord_user_id"], after["source"], after["manual_lock"]) == (SAM, "manual", 1)
    assert d.conn.execute("SELECT COUNT(*) FROM identity WHERE discord_user_id = ?", (SAM,)).fetchone()[0] == 1
    assert d.conn.execute("SELECT COUNT(*) FROM dm_event").fetchone()[0] == 0   # no relink event without an opt-out
    assert before["plex_name"] == after["plex_name"]


def test_unlink_active_viewer_without_a_row_creates_a_locked_row(env):
    d, app, client, _ = env
    assert ident(d, 103) is None
    r = post(app, client, "/identity/103/unlink")
    assert "done=unlinked" in r.headers["location"]
    row = ident(d, 103)
    assert (row["discord_user_id"], row["manual_lock"], row["source"], row["plex_name"]) == (None, 1, "manual", "kai")
    assert "unlinked by hand" in client.get("/identity").text
    apply_sync(d.conn, [SeerrUser(103, "kai", [KAI])], NOW + 3600)       # the sync respects the lock
    d.conn.commit()
    assert ident(d, 103)["discord_user_id"] is None


def test_release_then_sync_may_relink(env):
    d, app, client, _ = env
    post(app, client, "/identity/101/unlink")
    assert "done=released" in post(app, client, "/identity/101/release").headers["location"]
    assert ident(d, 101)["manual_lock"] == 0
    apply_sync(d.conn, [SeerrUser(101, "alex", [ALEX])], NOW + 3600)
    d.conn.commit()
    assert ident(d, 101)["discord_user_id"] == ALEX


def test_mixed_flags_not_me_dropped_other_flag_survives(env):
    d, app, client, _ = env
    d.conn.execute("UPDATE identity SET flagged = 'not_me | owner note' WHERE plex_user_id = 101")
    d.conn.commit()
    page = client.get("/identity").text
    assert "Not me" in page and "owner note" in page
    post(app, client, "/identity/101/unlink")
    assert ident(d, 101)["flagged"] == "owner note"
    d.conn.execute("UPDATE identity SET flagged = 'not_me | seerr: boom | other' WHERE plex_user_id = 101")
    d.conn.commit()
    post(app, client, "/identity/101/link", discord_user_id=ALEX)
    assert ident(d, 101)["flagged"] == "other"


def test_seerr_flag_shown_without_prefix_and_not_me_is_a_flag_row(env):
    d, app, client, _ = env
    d.conn.execute("UPDATE identity SET flagged = 'seerr: the Discord ID saved in Seerr isn''t valid' WHERE plex_user_id = 101")
    d.conn.commit()
    page = client.get("/identity").text
    assert "Needs your attention" in page and "the Discord ID saved in Seerr" in page and "seerr:" not in page


def test_snapshot_cache_picks_up_a_newer_snapshot(env):
    d, app, client, _ = env
    assert "1 of 3" in client.get("/identity").text
    run2 = d.start_run("collect")
    d.save_snapshot(run2, {"plays": [{"user_id": 101, "user": "alex", "date": NOW + 1, "tmdb_id": 1, "media_type": "movie"},
                                     {"user_id": 104, "user": "robin", "date": NOW + 1, "tmdb_id": 1, "media_type": "movie"}]})
    d.conn.commit()
    page = client.get("/identity").text
    assert "1 of 2" in page and "robin" in page


def test_discord_ids_never_shown_unmasked_outside_the_link_form(env):
    d, app, client, _ = env
    d.conn.execute("INSERT INTO discord_optout VALUES (?, 'stop', ?)", (SAM, NOW))
    d.conn.commit()
    post(app, client, "/identity/102/link", discord_user_id=SAM)
    for url in ("/identity", "/identity?search_for=103&q=sa", "/feedback"):
        text = client.get(url).text
        assert ALEX not in text, url                 # linked or taken: never in the HTML
        assert SAM not in text.replace(f'value="{SAM}"', ""), url   # only a link form's hidden value may carry an ID


def test_blank_query_does_not_search(env):
    d, app, client, calls = env
    client.get("/identity?search_for=102&q=%20%20")
    assert calls == []


def test_no_member_ids_in_logs_on_search_failure(env, caplog):
    d, app, client, _ = env

    def failing(q):
        raise ApiError("boom " + SAM, status=500)
    app.state.member_search = failing
    with caplog.at_level("DEBUG"):
        client.get("/identity?search_for=102&q=sa")
    assert SAM not in caplog.text


def test_member_already_linked_here_gets_no_link_button(env):
    d, app, client, _ = env
    page = client.get("/identity?search_for=101&q=al").text
    assert "already linked to this account" in page and f'value="{ALEX}"' not in page   # no Link form for Alex R


def test_seerr_relink_with_a_not_me_optout_needs_attention(env):
    d, app, client, _ = env
    d.conn.execute("INSERT INTO discord_optout VALUES (?, 'not_me', ?)", (ALEX, NOW))
    d.conn.commit()
    page = client.get("/identity").text
    assert "Needs your attention" in page and "check this link" in page


def test_busy_db_shows_a_notice_and_writes_nothing(env, monkeypatch):
    import sqlite3
    d, app, client, _ = env

    def busy(fn, busy_ms=None):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(app.state.store, "write_now", busy)
    r = post(app, client, "/identity/102/link", discord_user_id=SAM)
    assert r.status_code == 303 and "done=busy" in r.headers["location"]
    assert ident(d, 102) is None
    assert "The database is busy" in client.get("/identity?done=busy").text


def test_search_with_an_unexpected_answer_shows_a_notice(env):
    d, app, client, _ = env

    def odd(q):
        raise KeyError("user")
    app.state.member_search = odd
    page = client.get("/identity?search_for=102&q=sa").text
    assert "unexpected answer" in page


def test_names_follow_display_names_with_the_account_beside(env):
    d, app, client, _ = env
    run = d.start_run("run")
    d.conn.execute("INSERT INTO seed_user (run_id, lane, media_type, tmdb_id, user_name, plex_user_id, display_name)"
                   " VALUES (?, 'movie', 'movie', 1, 'sam', 102, 'Sammy W')", (run,))
    d.conn.commit()
    page = client.get("/identity").text
    assert "Sammy W <span class=\"muted\">(Plex account sam)</span>" in page
    from recommender.feedback.identity import coverage
    assert {u["name"] for u in coverage(d)["unlinked"]} == {"Sammy W", "kai"}
