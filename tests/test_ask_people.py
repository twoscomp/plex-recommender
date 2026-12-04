"""discord-ask T6: askers, link states, owner, access list, membership (plan §2.1, spec A1, A9.3). No network."""

import asyncio
import logging

import pytest

from recommender.ask.people import Asker, Membership, People, allowed
from recommender.db import DB

D1, D2, D3, D4 = "100000000000000001", "100000000000000002", "100000000000000003", "100000000000000004"
P1, P2, P3, P4 = 501, 502, 503, 504          # synthetic Plex ids

USERS = [{"id": 12, "plexId": P1, "displayName": "Viewer One", "email": "v1@example.invalid"},
         {"id": 13, "plexId": P2, "plexUsername": "viewer2"},
         {"id": 14, "plexId": P3}, {"id": 15, "plexId": P3}]     # two Seerr users for P3


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "e.db")
    rows = [(P1, "one", D1, "seerr", None), (P2, "two", D2, "manual", None), (P3, "three", D3, "seerr", None),
            (P4, "four", D4, "seerr", None)]
    d.conn.executemany("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source, flagged)"
                       " VALUES (?, ?, ?, ?, ?)", rows)
    d.conn.commit()
    return d


def people(db, users=USERS, owners=(), clock=None):
    calls = []

    def fetch():
        calls.append(1)
        if isinstance(users, Exception):
            raise users
        return users
    p = People(db, fetch, owners, clock=clock or (lambda: 0.0))
    return p, calls


def test_seerr_user_from_identity_plex_id_only(db):
    p, _ = people(db)
    a = p.asker(D1, "disc1")
    assert (a.state, a.plex_user_id, a.seerr_user_id, a.seerr_name) == ("linked", P1, 12, "Viewer One")
    assert a.can_request and a.viewer_id == P1
    assert p.asker(D2).seerr_name == "viewer2"
    assert "example" not in repr(a)


def test_unlinked(db):
    p, _ = people(db)
    a = p.asker("100000000000000099", "stranger")
    assert a.state == "unlinked" and not a.can_request and a.viewer_id is None and a.plex_user_id is None


def test_two_seerr_users_no_requests(db):
    p, _ = people(db)
    a = p.asker(D3)
    assert a.state == "ambiguous_seerr" and not a.can_request and a.viewer_id == P3


def test_no_seerr_user_line(db):
    p, _ = people(db)
    a = p.asker(D4)
    assert a.state == "no_seerr" and not a.can_request and a.viewer_id == P4


@pytest.mark.parametrize("flag", ["not_me", "seerr:held", "seerr:conflict", "not_me | seerr:several"])
def test_any_flag_counts_unlinked(db, flag):
    db.conn.execute("UPDATE identity SET flagged = ? WHERE plex_user_id = ?", (flag, P1))
    db.conn.commit()
    p, calls = people(db)
    a = p.asker(D1)
    assert a.state == "flagged" and not a.can_request and a.viewer_id is None   # no requests, no "for me" history
    assert calls == []                                                          # Seerr not even asked


def test_owner_by_plex_id(db):
    p, _ = people(db, owners=[P2])
    assert p.asker(D2).is_owner and not p.asker(D1).is_owner
    assert not p.asker("100000000000000099").is_owner


def test_seerr_unreadable_no_requests(db, caplog):
    p, _ = people(db, users=RuntimeError("seerr down http://seerr/api?key=secret"))
    a = p.asker(D1)
    assert a.state == "seerr_unknown" and not a.can_request
    assert "secret" not in caplog.text and D1 not in caplog.text


def test_seerr_users_cached_and_fresh_at_confirm(db):
    now = [0.0]
    p, calls = people(db, clock=lambda: now[0])
    p.asker(D1)
    p.asker(D2)
    assert len(calls) == 1
    p.asker(D1, fresh=True)
    assert len(calls) == 2
    now[0] = 601
    p.asker(D1)
    assert len(calls) == 3


def test_seerr_user_ids_must_be_positive_ints(db):
    p, _ = people(db, users=[{"id": "12", "plexId": P1}, {"id": True, "plexId": P1}, {"id": 0, "plexId": P1}])
    assert p.asker(D1).state == "no_seerr"


def test_access_list_not_available_yet():
    assert allowed([], D1)
    assert allowed([D1], D1) and not allowed([D1], D2)


def test_not_member_dm_one_line():
    from recommender.ask import texts
    assert texts.NOT_MEMBER == "This bot only answers members of the twosclub server."


def test_member_check_cached_and_fails_closed(caplog):
    caplog.set_level(logging.WARNING)
    now = [0.0]
    seen = []

    async def fetch(uid):
        seen.append(uid)
        if uid == D3:
            raise RuntimeError("HTTP 403 Forbidden")
        return uid == D1

    m = Membership(fetch, clock=lambda: now[0])
    run = asyncio.run
    assert run(m.is_member(D1)) and run(m.is_member(D1)) and seen == [D1]           # cached yes
    assert not run(m.is_member(D2)) and not run(m.is_member(D2)) and seen.count(D2) == 1
    now[0] = 61
    assert not run(m.is_member(D2)) and seen.count(D2) == 2                        # a no is cached 1 min
    assert run(m.is_member(D1)) and seen.count(D1) == 1                            # a yes 10 min
    assert not run(m.is_member(D3))                                                # error → no
    assert D3 not in caplog.text and "membership check failed" in caplog.text
    now[0] = 700
    assert run(m.is_member(D1)) and seen.count(D1) == 2


def test_asker_is_frozen():
    a = Asker(D1, None, P1, "linked", 12, "x")
    with pytest.raises(Exception):
        a.state = "unlinked"


# ---- tester probes (T6 first pass) ----

def test_flag_wins_over_ambiguity_and_drops_owner(db):
    db.conn.execute("UPDATE identity SET flagged = 'seerr:held' WHERE plex_user_id = ?", (P3,))
    db.conn.commit()
    p, calls = people(db, owners=[P3])
    a = p.asker(D3)
    assert a.state == "flagged" and not a.is_owner and not a.can_request and calls == []   # fail closed


def test_owner_with_unreadable_seerr_is_still_owner_but_cannot_request(db):
    p, _ = people(db, users=OSError("down"), owners=[P1])
    a = p.asker(D1)
    assert a.state == "seerr_unknown" and a.is_owner and not a.can_request and a.viewer_id == P1


def test_empty_string_flag_is_not_flagged(db):
    db.conn.execute("UPDATE identity SET flagged = '' WHERE plex_user_id = ?", (P1,))
    db.conn.commit()
    p, _ = people(db)
    assert p.asker(D1).state == "linked"


def test_discord_id_given_as_int_matches_text_column(db):
    p, _ = people(db)
    assert p.asker(int(D1)).state == "linked"


def test_seerr_plexid_digit_string_matches_like_the_sync(db):
    p, _ = people(db, users=[{"id": 12, "plexId": str(P1)}, {"id": 13, "plexId": P2, "plexUsername": "x"},
                             "junk", None, {"id": 14}])
    assert p.asker(D1).seerr_user_id == 12      # the identity sync reads it with int(): the same user here
    assert p.asker(D2).seerr_user_id == 13


def test_seerr_name_fallback_never_empty(db):
    p, _ = people(db, users=[{"id": 12, "plexId": P1, "displayName": "", "email": "e@example.invalid"}])
    a = p.asker(D1)
    assert a.seerr_name == "Seerr user 12" and "example" not in repr(a)


def test_seerr_unreadable_is_not_cached(db):
    seq = [RuntimeError("x"), USERS]

    def fetch():
        r = seq.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    p = People(db, fetch, clock=lambda: 0.0)
    assert p.asker(D1).state == "seerr_unknown"
    assert p.asker(D1).state == "linked"        # the next question retries


def test_allowed_compares_as_text():
    assert allowed([int(D1)], D1) and not allowed([D2], D1) and allowed(set(), D1)


def test_membership_falsy_and_cache_expiry_boundary():
    now = [0.0]
    n = []

    async def fetch(uid):
        n.append(uid)
        return None if len(n) == 1 else True

    m = Membership(fetch, clock=lambda: now[0])
    assert not asyncio.run(m.is_member(D1))     # None is a no
    now[0] = 59.9
    assert not asyncio.run(m.is_member(D1)) and len(n) == 1
    now[0] = 60
    assert asyncio.run(m.is_member(D1)) and len(n) == 2


def test_membership_error_log_has_no_message_text(caplog):
    caplog.set_level(logging.WARNING)

    async def fetch(uid):
        raise RuntimeError("Bearer abc123 token for 100000000000000001")
    assert not asyncio.run(Membership(fetch).is_member(D1))
    assert "abc123" not in caplog.text and D1 not in caplog.text



# --- T6 review fixes ----------------------------------------------------------------------------------------


def test_not_me_optout_counts_as_flagged(db):
    db.conn.execute("INSERT INTO discord_optout (discord_user_id, reason, at) VALUES (?, 'not_me', 1)", (D1,))
    db.conn.commit()
    p, _ = people(db, owners=[P1])
    a = p.asker(D1)
    assert a.state == "flagged" and not a.can_request and a.viewer_id is None and not a.is_owner
    db.conn.execute("UPDATE discord_optout SET reason = 'stop' WHERE discord_user_id = ?", (D1,))
    db.conn.commit()
    assert p.asker(D1).state == "linked"                     # "Stop these" DMs doesn't affect asking (A1.6)


@pytest.mark.parametrize("bad", [{"id": 12, "plexId": P1}, None, "users", 42])
def test_seerr_list_of_wrong_shape_is_unknown(db, bad):
    p, _ = people(db, users=bad)
    assert p.asker(D1).state == "seerr_unknown"


def test_plexid_bool_or_junk_never_matches(db):
    p, _ = people(db, users=[{"id": 12, "plexId": True}, {"id": 13, "plexId": "50x"}, {"id": 14, "plexId": 501.0}])
    assert p.asker(D1).state == "no_seerr"


def test_access_list_wording():
    from recommender.ask import texts
    assert texts.NOT_AVAILABLE == "Not available yet."
