"""Identity sync from Seerr and coverage (T4). Synthetic users and IDs only."""

import json
import logging
import re

import httpx
import pytest

from recommender.clients.base import ApiError
from recommender.clients.seerr import Seerr
from recommender.db import DB
from recommender.feedback import identity as idm
from recommender.feedback.identity import SeerrUser, apply_sync, coverage, sync_from_seerr
from recommender.feedback.store import FeedbackStore

ALEX, SAM, KAI, JO = "111111111111111111", "222222222222222222", "333333333333333333", "444444444444444444"
SECRET = "pushbullet-token-abc123"


def seerr_server(users, notif, page_size=None):
    """A fake Seerr: users is a list of Seerr user dicts, notif maps Seerr user id -> notification settings."""
    calls = []

    def handler(req: httpx.Request):
        calls.append(req.url.path)
        assert req.headers["X-Api-Key"] == "k"
        if req.url.path == "/api/v1/user":
            skip, take = int(req.url.params["skip"]), int(req.url.params["take"])
            take = page_size or take
            return httpx.Response(200, json={"pageInfo": {"results": len(users)}, "results": users[skip:skip + take]})
        m = re.fullmatch(r"/api/v1/user/(\d+)/settings/notifications", req.url.path)
        if m:
            return httpx.Response(200, json=notif[int(m.group(1))])
        return httpx.Response(404, json={"message": "not found"})

    return Seerr("http://seerr", "k", transport=httpx.MockTransport(handler)), calls


def notif_body(ids):
    """Shaped like Seerr 3.5.1's response, including other people's secrets the sync must drop."""
    return {"discordIds": ids, "discordEnabled": True, "emailEnabled": False, "pgpKey": "-----BEGIN PGP-----",
            "pushbulletAccessToken": SECRET, "pushoverApplicationToken": SECRET + "-po",
            "pushoverUserKey": SECRET + "-pu", "telegramChatId": "-100123", "webPushEnabled": False,
            "notificationTypes": {"discord": 0}}


def _ids(db):
    return {r["plex_name"]: r["discord_user_id"] for r in db.conn.execute("SELECT * FROM identity")}


def _flags(db):
    return {r["plex_name"]: r["flagged"] for r in db.conn.execute("SELECT * FROM identity") if r["flagged"]}


def _sync(db, users, now=1000.0):
    return FeedbackStore(db).write_now(lambda c: apply_sync(c, users, now))


@pytest.fixture
def db():
    return DB(":memory:")


# --- Seerr client ------------------------------------------------------------------------------------
def test_seerr_sync_extracts_only_discord_ids(caplog):
    caplog.set_level(logging.DEBUG)
    users = [{"id": 1, "plexId": 101, "plexUsername": "alex"},
             {"id": 2, "plexId": None, "username": "local-only"},        # no Plex account: skipped
             {"id": 3, "plexId": 103, "plexUsername": "sam"}]
    seerr, calls = seerr_server(users, {1: notif_body([ALEX]), 3: notif_body([])})
    d = DB(":memory:")
    rep = sync_from_seerr(seerr, FeedbackStore(d), now=5.0)
    assert _ids(d) == {"alex": ALEX, "sam": None}
    assert "/api/v1/user/2/settings/notifications" not in calls
    stored = json.dumps([dict(r) for r in d.conn.execute("SELECT * FROM identity")])
    everything = stored + caplog.text + repr(rep)
    for leaked in (SECRET, "PGP", "-100123"):
        assert leaked not in everything
    assert ALEX not in caplog.text                                     # Discord IDs aren't logged either
    assert d.conn.execute("SELECT source, updated_at FROM identity WHERE plex_name='alex'").fetchone()[:] == ("seerr", 5.0)


def test_seerr_users_paginates():
    users = [{"id": i, "plexId": 1000 + i, "plexUsername": f"u{i}"} for i in range(1, 251)]
    seerr, _ = seerr_server(users, {})
    assert [u["id"] for u in seerr.users()] == list(range(1, 251))


def test_discord_ids_older_single_field_and_blanks():
    seerr, _ = seerr_server([], {1: {"discordId": ALEX, "pushbulletAccessToken": SECRET},
                                 2: {"discordIds": [" ", ""]}, 3: {}})
    assert seerr.discord_ids(1) == [ALEX]
    assert seerr.discord_ids(2) == [] and seerr.discord_ids(3) == []


def test_empty_seerr_aborts_instead_of_unlinking_everyone(db):
    _sync(db, [SeerrUser(101, "alex", [ALEX])])
    seerr, _ = seerr_server([], {})
    with pytest.raises(RuntimeError):
        sync_from_seerr(seerr, FeedbackStore(db))
    assert _ids(db) == {"alex": ALEX}


def test_seerr_error_changes_nothing(db):
    _sync(db, [SeerrUser(101, "alex", [ALEX])])

    def handler(req):
        return httpx.Response(401, json={"message": "Unauthorized"})

    seerr = Seerr("http://seerr", "k", transport=httpx.MockTransport(handler), retries=0)
    with pytest.raises(ApiError):
        sync_from_seerr(seerr, FeedbackStore(db))
    assert _ids(db) == {"alex": ALEX}


# --- sync rules --------------------------------------------------------------------------------------
def test_manual_lock_survives_sync(db):
    _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(102, "sam", [SAM])])
    # the owner relinks alex by hand and unlinks sam by hand (T26 sets manual_lock)
    db.conn.execute("UPDATE identity SET discord_user_id = ?, source = 'manual', manual_lock = 1 WHERE plex_user_id = 101", (KAI,))
    db.conn.execute("UPDATE identity SET discord_user_id = NULL, source = 'manual', manual_lock = 1 WHERE plex_user_id = 102")
    db.conn.commit()
    rep = _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(102, "sam", [SAM])])
    assert _ids(db) == {"alex": KAI, "sam": None}
    assert rep.locked == 2 and rep.linked == 0


def test_conflicting_discord_id_flagged_not_linked(db):
    """Two Plex accounts with the same Discord ID in Seerr: neither gets it (M4.4), both flagged."""
    _sync(db, [SeerrUser(101, "alex", [ALEX])])
    assert _ids(db) == {"alex": ALEX}
    rep = _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(102, "sam", [ALEX])])
    assert _ids(db) == {"alex": None, "sam": None}            # the earlier holder loses it too
    flags = _flags(db)
    assert "same Discord ID" in flags["alex"] and "sam" in flags["alex"]
    assert "same Discord ID" in flags["sam"] and "alex" in flags["sam"]
    assert ALEX not in json.dumps(flags)
    assert rep.unlinked == 1 and rep.flagged == 2
    # resolved in Seerr: sam removes it, alex gets it back and the flags clear
    _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(102, "sam", [])])
    assert _ids(db) == {"alex": ALEX, "sam": None} and _flags(db) == {}


def test_seerr_cant_take_a_manually_linked_discord_id(db):
    db.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source, manual_lock)"
                    " VALUES (101, 'alex', ?, 'manual', 1)", (ALEX,))
    db.conn.commit()
    _sync(db, [SeerrUser(102, "sam", [ALEX])])
    assert _ids(db) == {"alex": ALEX, "sam": None}
    assert "linked by hand to alex" in _flags(db)["sam"]


def test_several_or_invalid_ids_flagged_not_linked(db):
    _sync(db, [SeerrUser(101, "alex", [ALEX, SAM]), SeerrUser(102, "sam", ["sam#1234"]),
               SeerrUser(103, "kai", [KAI, KAI])])                      # the same ID twice is one ID
    assert _ids(db) == {"alex": None, "sam": None, "kai": KAI}
    assert "several Discord IDs" in _flags(db)["alex"] and "isn't a valid" in _flags(db)["sam"]


def test_removed_in_seerr_or_gone_from_seerr_unlinks(db):
    _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(102, "sam", [SAM])])
    rep = _sync(db, [SeerrUser(101, "alex", [])])                         # alex cleared it; sam left Seerr
    assert _ids(db) == {"alex": None, "sam": None}
    assert rep.unlinked == 2
    assert "no longer in Seerr" in _flags(db)["sam"] and "alex" not in _flags(db)


def test_id_moving_between_accounts_in_one_sync(db):
    """sam takes over the ID alex gives up in the same sync: no UNIQUE failure mid-way."""
    _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(102, "sam", [SAM])])
    _sync(db, [SeerrUser(101, "alex", [JO]), SeerrUser(102, "sam", [ALEX])])
    assert _ids(db) == {"alex": JO, "sam": ALEX}
    _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(102, "sam", [JO])])   # and a swap
    assert _ids(db) == {"alex": ALEX, "sam": JO}


def test_not_me_flag_kept_seerr_flags_cleared(db):
    _sync(db, [SeerrUser(101, "alex", [ALEX])])
    db.conn.execute("UPDATE identity SET flagged = 'not_me' WHERE plex_user_id = 101")
    db.conn.commit()
    _sync(db, [SeerrUser(101, "alex", [ALEX])])
    assert _flags(db) == {"alex": "not_me"}


def test_plex_name_follows_seerr_and_unchanged_sync_writes_nothing(db):
    _sync(db, [SeerrUser(101, "alex", [ALEX])], now=1.0)
    rep = _sync(db, [SeerrUser(101, "alex", [ALEX])], now=2.0)
    assert rep.linked == rep.unlinked == rep.flagged == 0
    assert db.conn.execute("SELECT updated_at FROM identity").fetchone()[0] == 1.0
    _sync(db, [SeerrUser(101, "alex_new", [ALEX])], now=3.0)
    assert _ids(db) == {"alex_new": ALEX}


def test_sync_is_one_transaction(db, monkeypatch):
    """A failure half-way leaves the identity table exactly as it was."""
    _sync(db, [SeerrUser(101, "alex", [ALEX])])
    real = idm._set_link
    n = {"calls": 0}

    def boom(*a, **k):
        n["calls"] += 1
        if n["calls"] == 2:
            raise RuntimeError("mid-sync")
        return real(*a, **k)

    monkeypatch.setattr(idm, "_set_link", boom)
    with pytest.raises(RuntimeError):
        _sync(db, [SeerrUser(101, "alex", []), SeerrUser(102, "sam", [SAM])])
    assert _ids(db) == {"alex": ALEX}


# --- coverage ----------------------------------------------------------------------------------------
DAY = 86400


def _snapshot(db, plays):
    run = db.start_run("collect")
    db.save_snapshot(run, {"plays": plays})


def _play(uid, name, date):
    return {"user_id": uid, "user": name, "date": date, "tmdb_id": 1, "media_type": "movie"}


def test_coverage_share_of_plays(db):
    assert coverage(db) is None
    now = 1_800_000_000
    plays = ([_play(101, "alex", now - i * DAY) for i in range(6)]
             + [_play(102, "sam", now - i * DAY) for i in range(3)]
             + [_play(103, "kai", now - 10 * DAY)]
             + [_play(104, "jo", now - 400 * DAY)])                       # not active: over a year ago
    _snapshot(db, plays)
    _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(103, "kai", [KAI])])
    c = coverage(db)
    assert (c["active"], c["linked"], c["plays"], c["linked_plays"]) == (3, 2, 10, 7)
    assert c["share"] == 0.7
    assert [(u["name"], u["plays"]) for u in c["unlinked"]] == [("sam", 3)]


def test_coverage_with_empty_snapshot(db):
    _snapshot(db, [])
    assert coverage(db)["share"] is None


# --- console wiring ----------------------------------------------------------------------------------
def test_console_registers_hourly_identity_sync(tmp_path):
    from recommender.config import Config, ConsoleSecrets
    from recommender.console.main import build
    cfg = Config.model_validate({"data_dir": str(tmp_path),
                                 "urls": {"tautulli": "", "plex": "", "seerr": "http://seerr", "radarr": "", "sonarr": ""}})
    secrets = ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="t", plex_token="t", seerr_api_key="k")
    _app, sup, _h = build(cfg, secrets)
    st = sup.states()["identity_sync"]
    assert st.every == 3600


# --- added by the tester (T4 probes) --------------------------------------------------------------------
def test_three_way_claim_of_one_id_links_nobody(db):
    _sync(db, [SeerrUser(101, "alex", [ALEX])])
    _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(102, "sam", [ALEX]), SeerrUser(103, "kai", [ALEX])])
    assert _ids(db) == {"alex": None, "sam": None, "kai": None}
    f = _flags(db)
    assert set(f) == {"alex", "sam", "kai"}
    assert "sam" in f["alex"] and "kai" in f["alex"]
    # two give it up: the last claimant gets it and every flag clears
    _sync(db, [SeerrUser(101, "alex", []), SeerrUser(102, "sam", []), SeerrUser(103, "kai", [ALEX])])
    assert _ids(db) == {"alex": None, "sam": None, "kai": ALEX} and _flags(db) == {}


def test_conflict_with_a_manual_locked_claimant_leaves_the_lock_alone(db):
    db.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source, manual_lock)"
                    " VALUES (101, 'alex', ?, 'manual', 1)", (ALEX,))
    db.conn.commit()
    _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(102, "sam", [ALEX]), SeerrUser(103, "kai", [ALEX])])
    assert _ids(db) == {"alex": ALEX, "sam": None, "kai": None}
    assert db.conn.execute("SELECT manual_lock, source, flagged FROM identity WHERE plex_user_id = 101").fetchone()[:] \
        == (1, "manual", None)
    assert set(_flags(db)) == {"sam", "kai"}


def test_manual_lock_row_gone_from_seerr_is_kept(db):
    db.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source, manual_lock)"
                    " VALUES (101, 'alex', ?, 'manual', 1)", (ALEX,))
    db.conn.commit()
    _sync(db, [SeerrUser(102, "sam", [])])
    assert _ids(db) == {"alex": ALEX, "sam": None}


def test_changed_plex_id_is_a_different_account(db):
    """Identity is keyed on plexId: a new plexId does not inherit the old row; the old link is released."""
    _sync(db, [SeerrUser(101, "alex", [ALEX])])
    _sync(db, [SeerrUser(201, "alex", [ALEX])])
    rows = {r["plex_user_id"]: r["discord_user_id"] for r in db.conn.execute("SELECT * FROM identity")}
    assert rows == {101: None, 201: ALEX}


def test_discord_ids_not_in_flags_or_logs(db, caplog):
    caplog.set_level(logging.DEBUG)
    seerr, _ = seerr_server(
        [{"id": 1, "plexId": 101, "plexUsername": "alex"}, {"id": 2, "plexId": 102, "plexUsername": "sam"},
         {"id": 3, "plexId": 103, "plexUsername": "kai"}],
        {1: notif_body([ALEX]), 2: notif_body([ALEX]), 3: notif_body([KAI, JO])})
    rep = sync_from_seerr(seerr, FeedbackStore(db))
    text = caplog.text + json.dumps(_flags(db)) + repr(rep) + rep.summary()
    for did in (ALEX, KAI, JO):
        assert did not in text


def test_api_error_for_notifications_does_not_carry_secrets(db):
    """A 500 whose body echoes the user's settings: the raised error (which the supervisor logs) must not hold them."""
    def handler(req):
        if req.url.path == "/api/v1/user":
            return httpx.Response(200, json={"pageInfo": {"results": 1},
                                             "results": [{"id": 1, "plexId": 101, "plexUsername": "alex"}]})
        return httpx.Response(500, json=notif_body([ALEX]))

    seerr = Seerr("http://seerr", "k", transport=httpx.MockTransport(handler), retries=0)
    with pytest.raises(ApiError) as e:            # the client error itself carries no body...
        seerr.discord_ids(1)
    assert SECRET not in str(e.value) and ALEX not in str(e.value)
    rep = sync_from_seerr(seerr, FeedbackStore(db))   # ...and the sync skips that user, flagged
    assert rep.unreadable == 1 and "couldn't read" in _flags(db)["alex"]
    assert SECRET not in json.dumps(_flags(db))


def test_users_pagination_exactly_one_and_two_pages():
    for n in (100, 101, 200):
        users = [{"id": i, "plexId": 1000 + i} for i in range(1, n + 1)]
        seerr, calls = seerr_server(users, {})
        assert len(seerr.users()) == n
        assert calls.count("/api/v1/user") == (n + 99) // 100


def test_seerr_user_without_names_gets_fallback_name(db):
    seerr, _ = seerr_server([{"id": 1, "plexId": 101}], {1: notif_body([ALEX])})
    sync_from_seerr(seerr, FeedbackStore(db))
    assert _ids(db) == {"plex 101": ALEX}


def test_coverage_ignores_identity_rows_without_plays(db):
    now = 1_800_000_000
    _snapshot(db, [_play(101, "alex", now), _play(102, "sam", now)])
    _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(900, "ghost", [KAI]), SeerrUser(901, "idle", [])])
    c = coverage(db)
    assert (c["active"], c["linked"], c["plays"], c["linked_plays"], c["share"]) == (2, 1, 2, 1, 0.5)
    assert [u["name"] for u in c["unlinked"]] == ["sam"]


def test_coverage_uses_latest_snapshot_and_window_boundary(db):
    now = 1_800_000_000
    _snapshot(db, [_play(101, "alex", now)])
    _snapshot(db, [_play(102, "sam", now), _play(103, "kai", now - 365 * DAY), _play(104, "jo", now - 365 * DAY - 1)])
    c = coverage(db)
    assert c["active"] == 2 and {u["name"] for u in c["unlinked"]} == {"sam", "kai"}


# --- T4 test-pass fixes ------------------------------------------------------------------------------
def test_settings_error_logged_with_traceback_has_no_secrets(caplog):
    """The supervisor logs failures with log.exception: the chained original must not carry the body."""
    def handler(req):
        if req.url.path == "/api/v1/user":
            return httpx.Response(200, json={"pageInfo": {"results": 1}, "results": [{"id": 1, "plexId": 101}]})
        return httpx.Response(500, json=notif_body([ALEX]))      # an error page echoing the settings

    seerr = Seerr("http://seerr", "k", transport=httpx.MockTransport(handler), retries=0)
    sync_from_seerr(seerr, FeedbackStore(DB(":memory:")))         # logs a warning for that user
    with pytest.raises(ApiError) as e:
        seerr.discord_ids(1)
    logging.getLogger("t").exception("loop identity_sync failed", exc_info=e.value)
    assert e.value.status == 500 and e.value.__cause__ is None and e.value.__suppress_context__
    for leaked in (SECRET, ALEX, "PGP"):
        assert leaked not in caplog.text and leaked not in str(e.value)


def test_users_complete_when_server_caps_page_size():
    users = [{"id": i, "plexId": 1000 + i} for i in range(1, 121)]
    seerr, calls = seerr_server(users, {}, page_size=50)          # asks for 100, gets 50 at a time
    assert [u["id"] for u in seerr.users()] == list(range(1, 121))


def test_users_short_list_raises_instead_of_unlinking():
    def handler(req):
        skip = int(req.url.params["skip"])
        rows = [{"id": i, "plexId": 1000 + i} for i in range(1, 51)] if skip == 0 else []
        return httpx.Response(200, json={"pageInfo": {"results": 120}, "results": rows})

    seerr = Seerr("http://seerr", "k", transport=httpx.MockTransport(handler))
    with pytest.raises(ApiError, match="stopped at 50 of 120"):
        seerr.users()


# --- T4 review fixes ---------------------------------------------------------------------------------
def test_non_canonical_id_cant_pose_as_a_second_id(db):
    """'0111…' or non-ASCII digits would parse to the same Discord user: refused, never linked."""
    _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(102, "sam", ["0" + ALEX]),
               SeerrUser(103, "kai", ["١١١١١١١١١١١١١١١١١١"])])                    # Arabic-Indic digits
    assert _ids(db) == {"alex": ALEX, "sam": None, "kai": None}
    assert "isn't a valid" in _flags(db)["sam"] and "isn't a valid" in _flags(db)["kai"]


def test_users_without_plex_ids_abort_instead_of_unlinking():
    users = [{"id": 1, "plexId": None, "username": "a"}, {"id": 2, "username": "b"}]
    seerr, _ = seerr_server(users, {})
    d = DB(":memory:")
    _sync(d, [SeerrUser(101, "alex", [ALEX])])
    with pytest.raises(RuntimeError, match="none with a Plex account"):
        sync_from_seerr(seerr, FeedbackStore(d))
    assert _ids(d) == {"alex": ALEX}


def test_mass_absence_held_for_24h_while_present_users_still_sync(db):
    every = [SeerrUser(100 + i, f"u{i}", [str(10 ** 17 + i)]) for i in range(8)]
    _sync(db, every, now=0.0)
    # a partial Seerr answer: only 2 of 8 come back, and u0 has fixed a mistyped ID meanwhile
    fixed = [SeerrUser(100, "u0", [str(10 ** 17 + 99)]), every[1]]
    rep = _sync(db, fixed, now=10.0)
    ids = _ids(db)
    assert ids["u0"] == str(10 ** 17 + 99)                       # the present user's fix applied anyway
    assert all(ids[f"u{i}"] for i in range(2, 8)) and rep.held == 6   # the missing ones kept...
    assert all("missing from Seerr" in _flags(db)[f"u{i}"] for i in range(2, 8))   # ...and flagged
    _sync(db, every, now=3600.0)                                  # they're back: flags clear
    assert _flags(db) == {} and all(_ids(db).values())


def test_mass_absence_accepted_after_24h(db):
    every = [SeerrUser(100 + i, f"u{i}", [str(10 ** 17 + i)]) for i in range(8)]
    _sync(db, every, now=0.0)
    assert _sync(db, every[:2], now=100.0).held == 6
    assert _sync(db, every[:2], now=100.0 + idm.HOLD_S / 2).held == 6
    rep = _sync(db, every[:2], now=100.0 + idm.HOLD_S + 1)        # still missing a day later: real
    assert rep.held == 0 and rep.unlinked == 6
    assert sum(1 for v in _ids(db).values() if v) == 2


def test_few_leaving_is_normal(db):
    every = [SeerrUser(100 + i, f"u{i}", [str(10 ** 17 + i)]) for i in range(8)]
    _sync(db, every)
    rep = _sync(db, every[:6])
    assert rep.held == 0 and sum(1 for v in _ids(db).values() if v) == 6


def test_held_link_blocks_its_id_from_others(db):
    every = [SeerrUser(100 + i, f"u{i}", [str(10 ** 17 + i)]) for i in range(8)]
    _sync(db, every, now=0.0)
    _sync(db, [every[0], SeerrUser(101, "u1", [str(10 ** 17 + 5)])], now=10.0)   # u1 claims held u5's ID
    assert _ids(db)["u5"] == str(10 ** 17 + 5) and _ids(db)["u1"] is None
    assert "still linked to u5" in _flags(db)["u1"]


def test_healthz_reports_held_links_and_unreadable_users(tmp_path):
    from fastapi.testclient import TestClient

    from recommender.config import Config, ConsoleSecrets
    from recommender.console.main import build
    cfg = Config.model_validate({"data_dir": str(tmp_path),
                                 "urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    app, _sup, health = build(cfg, ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="t", plex_token="t",
                                                  seerr_api_key="t"))
    client = TestClient(app, base_url="http://localhost")
    assert client.get("/healthz").status_code == 200
    FeedbackStore(health.db).write_now(lambda c: idm.kv_set(c, "identity_sync_last", json.dumps(
        {"held": 6, "unreadable": 1})))
    r = client.get("/healthz")
    assert r.status_code == 503 and len(r.json()["problems"]) == 2


def test_unreadable_user_keeps_link_and_others_sync():
    users = [{"id": 1, "plexId": 101, "plexUsername": "alex"}, {"id": 2, "plexId": 102, "plexUsername": "sam"}]
    good = {2: notif_body([SAM])}

    def handler(req):
        if req.url.path == "/api/v1/user":
            return httpx.Response(200, json={"pageInfo": {"results": 2}, "results": users})
        if req.url.path.endswith("/1/settings/notifications"):
            return httpx.Response(404, json={"message": "gone"})
        return httpx.Response(200, json=good[2])

    d = DB(":memory:")
    _sync(d, [SeerrUser(101, "alex", [ALEX])])
    seerr = Seerr("http://seerr", "k", transport=httpx.MockTransport(handler), retries=0)
    rep = sync_from_seerr(seerr, FeedbackStore(d))
    assert _ids(d) == {"alex": ALEX, "sam": SAM} and rep.unreadable == 1


def test_pipe_in_account_name_doesnt_corrupt_flags(db):
    users = [SeerrUser(101, "sam", [ALEX]), SeerrUser(102, "Sam | Priya", [ALEX])]
    _sync(db, users)
    first = _flags(db)
    _sync(db, users)
    assert _flags(db) == first and "Sam / Priya" in first["sam"]
    _sync(db, [SeerrUser(101, "sam", [ALEX]), SeerrUser(102, "Sam | Priya", [])])
    assert _flags(db) == {}


def test_flag_helpers():
    assert idm.add_flag(None, "not_me") == "not_me"
    f = idm.add_flag("seerr: several Discord IDs saved in Seerr (2)", "not_me")
    assert idm.has_flag(f, "not_me") and idm.add_flag(f, "not_me") == f
    assert not idm.has_flag("not_me_please", "not_me")


def test_duplicate_plex_id_in_seerr():
    users = [{"id": 1, "plexId": 101, "plexUsername": "alex"}, {"id": 2, "plexId": 101, "plexUsername": "alex2"},
             {"id": 3, "plexId": 102, "plexUsername": "sam"}, {"id": 4, "plexId": 102, "plexUsername": "sam2"}]
    seerr, _ = seerr_server(users, {1: notif_body([ALEX]), 2: notif_body([KAI]),
                                    3: notif_body([SAM]), 4: notif_body([SAM])})
    d = DB(":memory:")
    sync_from_seerr(seerr, FeedbackStore(d))
    assert _ids(d) == {"alex": None, "sam": SAM}             # differing IDs: flagged; the same ID: fine
    assert "several Discord IDs" in _flags(d)["alex"]


def test_users_repeated_page_raises():
    def handler(req):                                        # ignores skip: always page 1
        return httpx.Response(200, json={"pageInfo": {"results": 4},
                                         "results": [{"id": 1, "plexId": 1}, {"id": 2, "plexId": 2}]})

    seerr = Seerr("http://seerr", "k", transport=httpx.MockTransport(handler))
    with pytest.raises(ApiError, match="repeated users"):
        seerr.users()


def test_not_me_kept_when_link_removed_or_moved(db):
    _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(102, "sam", [SAM])])
    db.conn.execute("UPDATE identity SET flagged = 'not_me'")
    db.conn.commit()
    _sync(db, [SeerrUser(101, "alex", [KAI]), SeerrUser(102, "sam", [])])   # alex moved; sam removed
    assert _ids(db) == {"alex": KAI, "sam": None}
    assert _flags(db) == {"alex": "not_me", "sam": "not_me"}
    _sync(db, [SeerrUser(101, "alex", [KAI, JO]), SeerrUser(102, "sam", [])])   # plus a Seerr problem
    assert _flags(db)["alex"].startswith("not_me | seerr:")
    _sync(db, [SeerrUser(101, "alex", [KAI]), SeerrUser(102, "sam", [])])
    assert _flags(db)["alex"] == "not_me"                                      # problem gone, not_me kept


def test_sync_flag_clears_for_unlinked_user_who_left_seerr(db):
    _sync(db, [SeerrUser(101, "alex", [ALEX, SAM]), SeerrUser(102, "sam", [SAM])])
    assert "several" in _flags(db)["alex"]
    _sync(db, [SeerrUser(102, "sam", [SAM])])
    assert "alex" not in _flags(db)


def test_locked_row_loses_stale_sync_flag(db):
    _sync(db, [SeerrUser(101, "alex", [ALEX, SAM])])
    db.conn.execute("UPDATE identity SET discord_user_id = ?, source = 'manual', manual_lock = 1", (ALEX,))
    db.conn.commit()
    _sync(db, [SeerrUser(101, "alex", [ALEX, SAM])])
    assert _flags(db) == {} and _ids(db) == {"alex": ALEX}


def test_unlocked_manual_link_is_still_never_changed(db):
    db.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source, manual_lock)"
                    " VALUES (101, 'alex', ?, 'manual', 0)", (ALEX,))
    db.conn.commit()
    _sync(db, [SeerrUser(101, "alex", [KAI]), SeerrUser(102, "sam", [ALEX])])
    assert _ids(db) == {"alex": ALEX, "sam": None}
    assert "linked by hand to alex" in _flags(db)["sam"]


def test_sync_under_held_lock_changes_nothing_then_applies(tmp_path, monkeypatch):
    import sqlite3

    from recommender import db as dbmod
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_S", 0.2)
    p = tmp_path / "e.db"
    d = DB(p)
    seerr, _ = seerr_server([{"id": 1, "plexId": 101, "plexUsername": "alex"}], {1: notif_body([ALEX])})
    other = sqlite3.connect(p, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")                       # the old engine mid-lifecycle
    try:
        with pytest.raises(sqlite3.OperationalError):
            sync_from_seerr(seerr, FeedbackStore(d))
        assert _ids(d) == {}
    finally:
        other.execute("COMMIT")
    sync_from_seerr(seerr, FeedbackStore(d))               # the supervisor's next pass
    assert _ids(d) == {"alex": ALEX}


def test_discord_ids_string_instead_of_list():
    seerr, _ = seerr_server([], {1: {"discordIds": ALEX}, 2: {"discordIds": int(ALEX)}})
    assert seerr.discord_ids(1) == [ALEX] and seerr.discord_ids(2) == [ALEX]


def test_last_sync_report_kept_for_console():
    from recommender.feedback.store import kv_get
    seerr, _ = seerr_server([{"id": 1, "plexId": 101, "plexUsername": "alex"}], {1: notif_body([ALEX])})
    d = DB(":memory:")
    sync_from_seerr(seerr, FeedbackStore(d), now=7.0)
    last = json.loads(kv_get(d.conn, "identity_sync_last"))
    assert last["at"] == 7.0 and last["changes"] == ["alex: linked from Seerr"] and ALEX not in json.dumps(last)


def test_unreadable_flag_clears_when_settings_readable_again(db):
    users = [{"id": 1, "plexId": 101, "plexUsername": "alex"}, {"id": 2, "plexId": 102, "plexUsername": "sam"}]
    state = {"down": False}

    def handler(req):
        if req.url.path == "/api/v1/user":
            return httpx.Response(200, json={"pageInfo": {"results": 2}, "results": users})
        if req.url.path.startswith("/api/v1/user/1/") and state["down"]:
            return httpx.Response(500, json=notif_body([ALEX]))
        n = 1 if "/user/1/" in req.url.path else 2
        return httpx.Response(200, json=notif_body([ALEX if n == 1 else SAM]))

    seerr = Seerr("http://seerr", "k", transport=httpx.MockTransport(handler), retries=0)
    store = FeedbackStore(db)
    sync_from_seerr(seerr, store, now=1.0)
    state["down"] = True
    rep = sync_from_seerr(seerr, store, now=2.0)
    assert rep.unreadable == 1 and _ids(db) == {"alex": ALEX, "sam": SAM} and "alex" in _flags(db)
    state["down"] = False
    rep = sync_from_seerr(seerr, store, now=3.0)
    assert rep.unreadable == 0 and _flags(db) == {} and _ids(db) == {"alex": ALEX, "sam": SAM}


# --- T4 second re-review ------------------------------------------------------------------------------
def test_no_longer_in_seerr_flag_stays_until_back(db):
    _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(102, "sam", [SAM])])
    _sync(db, [SeerrUser(101, "alex", [ALEX])])
    _sync(db, [SeerrUser(101, "alex", [ALEX])])                    # a later pass keeps it visible
    assert _flags(db) == {"sam": idm.GONE}
    _sync(db, [SeerrUser(101, "alex", [ALEX]), SeerrUser(102, "sam", [SAM])])
    assert _flags(db) == {} and _ids(db)["sam"] == SAM


def test_non_json_settings_make_one_user_unreadable(caplog):
    users = [{"id": 1, "plexId": 101, "plexUsername": "alex"}, {"id": 2, "plexId": 102, "plexUsername": "sam"}]

    def handler(req):
        if req.url.path == "/api/v1/user":
            return httpx.Response(200, json={"pageInfo": {"results": 2}, "results": users})
        if "/1/" in req.url.path:
            return httpx.Response(200, text=f"<html>{SECRET}</html>")
        if "/2/" in req.url.path:
            return httpx.Response(200, json=[SAM])                 # a list where a dict belongs
        raise AssertionError(req.url.path)

    seerr = Seerr("http://seerr", "k", transport=httpx.MockTransport(handler), retries=0)
    d = DB(":memory:")
    rep = sync_from_seerr(seerr, FeedbackStore(d))
    assert rep.unreadable == 2 and SECRET not in caplog.text


def test_healthz_back_to_200_after_clean_sync(tmp_path):
    from fastapi.testclient import TestClient

    from recommender.config import Config, ConsoleSecrets
    from recommender.console.main import build
    cfg = Config.model_validate({"data_dir": str(tmp_path),
                                 "urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    app, _sup, health = build(cfg, ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="t", plex_token="t",
                                                  seerr_api_key="t"))
    client = TestClient(app, base_url="http://localhost")
    store = FeedbackStore(health.db)
    users = [{"id": 1, "plexId": 101, "plexUsername": "alex"}]
    bad = Seerr("http://seerr", "k", retries=0, transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"pageInfo": {"results": 1}, "results": users})
        if r.url.path == "/api/v1/user" else httpx.Response(500, json={})))
    import time
    sync_from_seerr(bad, store, now=time.time())
    assert client.get("/healthz").status_code == 503
    good, _ = seerr_server(users, {1: notif_body([ALEX])})
    sync_from_seerr(good, store, now=time.time())
    assert client.get("/healthz").status_code == 200


def test_missing_again_restarts_the_hold(db):
    every = [SeerrUser(100 + i, f"u{i}", [str(10 ** 17 + i)]) for i in range(8)]
    _sync(db, every, now=0.0)
    _sync(db, every[:2], now=10.0)                                 # missing: hold starts
    _sync(db, every, now=idm.HOLD_S - 10)                          # back
    rep = _sync(db, every[:2], now=idm.HOLD_S + 20)                # missing again: a fresh 24 h
    assert rep.held == 6 and all(_ids(db).values())


def test_held_then_locked_row_drops_out_of_the_hold(db):
    every = [SeerrUser(100 + i, f"u{i}", [str(10 ** 17 + i)]) for i in range(8)]
    _sync(db, every, now=0.0)
    _sync(db, every[:2], now=10.0)
    db.conn.execute("UPDATE identity SET source = 'manual', manual_lock = 1 WHERE plex_user_id = 105")
    db.conn.commit()
    _sync(db, every[:2], now=20.0)
    missing = json.loads(idm.kv_get(db.conn, "identity_missing"))
    assert "105" not in missing and len(missing) == 5
    assert "u5" not in _flags(db) and _ids(db)["u5"] == str(10 ** 17 + 5)


def test_healthz_survives_corrupt_sync_record(tmp_path):
    from fastapi.testclient import TestClient

    from recommender.config import Config, ConsoleSecrets
    from recommender.console.main import build
    cfg = Config.model_validate({"data_dir": str(tmp_path),
                                 "urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    app, _sup, health = build(cfg, ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="t", plex_token="t",
                                                  seerr_api_key="t"))
    FeedbackStore(health.db).write_now(lambda c: idm.kv_set(c, "identity_sync_last", "{not json"))
    assert TestClient(app, base_url="http://localhost").get("/healthz").status_code == 200
