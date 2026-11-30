"""DM scheduling (T7): pure decisions over events, links, opt-outs, sent prompts and now."""

import datetime as dt
import random
from zoneinfo import ZoneInfo

import pytest

from recommender.feedback.schedule import TZ, Event, Rules, SentPrompt
from recommender.feedback.schedule import decide as _decide


def decide(*args, allowlist=frozenset(), **kw):
    """Most tests use no staged-rollout allowlist (= everyone); `_decide` requires it explicitly."""
    return _decide(*args, allowlist=allowlist, **kw)

H = 3600
D = 86400


def local(y, m, d, hh, mm=0):
    return dt.datetime(y, m, d, hh, mm, tzinfo=TZ).timestamp()


NOON = local(2026, 12, 2, 12)        # a Wednesday, outside quiet hours
LINKS = {1: "d1", 2: "d2", 3: "d3"}


def ev(user=1, tmdb=100, at=NOON - H, rec=None, season=0, kids=False, mt="movie"):
    return Event(plex_user_id=user, media_type=mt, tmdb_id=tmdb, season=season, finished_at=at, rec_id=rec, kids=kids)


def test_sends_one_eligible_finish():
    d = decide([ev()], LINKS, set(), [], NOON)
    assert [(e.tmdb_id, who) for e, who in d.sends] == [(100, "d1")] and d.drops == [] and d.waiting == []


def test_two_per_rolling_7d():
    sent = [SentPrompt("d1", NOON - 6 * D), SentPrompt("d1", NOON - 2 * D)]
    d = decide([ev()], LINKS, set(), sent, NOON)
    assert d.sends == [] and [r for _, r in d.drops] == ["cap"]
    # the older one leaves the 7-day window: a slot opens
    later = NOON - 6 * D + 7 * D + 1
    d = decide([ev(at=later - H)], LINKS, set(), sent, later)
    assert len(d.sends) == 1
    # undeliverable or dropped prompts never reached anyone: they don't count
    d = decide([ev()], LINKS, set(), [SentPrompt("d1", NOON - D, "undeliverable"),
                                      SentPrompt("d1", NOON - D, "dropped"), SentPrompt("d1", NOON - D, "sent")], NOON)
    assert len(d.sends) == 1
    # sending and expired do count
    d = decide([ev()], LINKS, set(), [SentPrompt("d1", NOON - D, "sending"), SentPrompt("d1", NOON - 2 * D, "expired")], NOON)
    assert d.sends == [] and d.drops[0][1] == "cap"


def test_quiet_hours_hold_until_9():
    late = local(2026, 12, 2, 23, 30)
    d = decide([ev(at=late - 600)], LINKS, set(), [], late)
    assert d.sends == [] and [r for _, r in d.waiting] == ["quiet_hours"]
    for hh, mm in ((22, 0), (0, 0), (3, 0), (8, 59)):
        t = local(2026, 12, 3, hh, mm) if hh < 12 else local(2026, 12, 2, hh, mm)
        d = decide([ev(at=t - 600)], LINKS, set(), [], t)               # finished before t
        assert d.sends == [] and [r for _, r in d.waiting] == ["quiet_hours"]
    nine = local(2026, 12, 3, 9, 0)
    d = decide([ev(at=late - 600)], LINKS, set(), [], nine)
    assert len(d.sends) == 1                                # held, then sent at 09:00
    assert decide([ev(at=nine - H)], LINKS, set(), [], local(2026, 12, 3, 21, 59)).sends


@pytest.mark.parametrize("day", [(2026, 11, 1), (2027, 3, 14)])     # DST ends / starts in America/Chicago
def test_dst_boundary(day):
    y, m, d0 = day
    nine = local(y, m, d0, 9, 0)
    assert decide([ev(at=nine - 2 * H)], LINKS, set(), [], nine).sends          # 09:00 local, whatever the offset
    assert not decide([ev(at=nine - 2 * H)], LINKS, set(), [], nine - 60).sends  # 08:59 local is still quiet
    for fold in (0, 1):                     # 1 Nov: 01:30 happens twice; 14 Mar: an ordinary quiet hour
        one_thirty = dt.datetime(y, m, d0, 1, 30, fold=fold, tzinfo=TZ).timestamp()
        assert not decide([ev(at=one_thirty - 600)], LINKS, set(), [], one_thirty).sends
    if m == 3:                              # the spring gap: 02:00-03:00 doesn't exist; 03:30 is still quiet
        assert Rules().quiet(local(y, m, d0, 3, 30))
    assert Rules().quiet(local(y, m, d0, 22, 0)) and not Rules().quiet(local(y, m, d0, 21, 59))


def test_pick_priority_then_recency_rest_dropped():
    events = [ev(tmdb=1, at=NOON - 3 * H), ev(tmdb=2, at=NOON - H), ev(tmdb=3, at=NOON - 5 * H, rec=77),
              ev(tmdb=4, at=NOON - 2 * H, rec=78)]
    d = decide(events, LINKS, set(), [], NOON)
    assert [e.tmdb_id for e, _ in d.sends] == [4]          # picks first; of those, the most recent
    assert sorted((e.tmdb_id, r) for e, r in d.drops) == [(1, "lower_priority"), (2, "lower_priority"),
                                                          (3, "lower_priority")]
    d = decide([ev(tmdb=1, at=NOON - 3 * H), ev(tmdb=2, at=NOON - H)], LINKS, set(), [], NOON)
    assert [e.tmdb_id for e, _ in d.sends] == [2]          # no picks: the most recent


def test_one_dm_per_person_per_decision_even_with_free_slots():
    d = decide([ev(tmdb=1), ev(tmdb=2, at=NOON - 2 * H)], LINKS, set(), [], NOON)
    assert len(d.sends) == 1 and len(d.drops) == 1


def test_older_than_24h_dropped():
    d = decide([ev(at=NOON - 24 * H - 1), ev(tmdb=2, at=NOON - 24 * H + 60)], LINKS, set(), [], NOON)
    assert [(e.tmdb_id, r) for e, r in d.drops] == [(100, "too_old")] and [e.tmdb_id for e, _ in d.sends] == [2]


def test_events_from_before_dm_enable_dropped():
    """Recorded while DMs were off (or the viewer wasn't allowlisted): dropped once over 24 h, never sent later."""
    finished = NOON - 3 * H
    d = decide([ev(at=finished)], LINKS, set(), [], NOON, allowlist={2})
    assert d.sends == [] and [r for _, r in d.waiting] == ["not_allowlisted"]
    enabled_later = finished + 30 * H                       # the allowlist is emptied the next afternoon
    d = decide([ev(at=finished)], LINKS, set(), [], enabled_later, allowlist=set())
    assert d.sends == [] and [r for _, r in d.drops] == ["too_old"]


def test_unlinked_not_eligible():
    d = decide([ev(user=9)], LINKS, set(), [], NOON)
    assert d.sends == [] and [r for _, r in d.waiting] == ["unlinked"]
    d = decide([ev(user=9)], {**LINKS, 9: "d9"}, set(), [], NOON)   # linked within the 24 h: sent
    assert [who for _, who in d.sends] == ["d9"]
    d = decide([ev(user=9, at=NOON - 25 * H)], LINKS, set(), [], NOON)
    assert [r for _, r in d.drops] == ["unlinked_expired"]


def test_optout_not_eligible():
    d = decide([ev(), ev(user=2)], LINKS, {"d1"}, [], NOON)
    assert [(e.plex_user_id, r) for e, r in d.drops] == [(1, "opted_out")] and [w for _, w in d.sends] == ["d2"]


def test_kids_never_sent():
    d = decide([ev(kids=True)], LINKS, set(), [], NOON)
    assert d.sends == [] and [r for _, r in d.drops] == ["kids"]


def test_rules_from_config():
    r = Rules.from_config(["22:00", "09:00"], 2)
    assert r.quiet_start == dt.time(22) and r.quiet_end == dt.time(9) and r.cap_per_7d == 2
    daytime = Rules.from_config(["13:00", "14:00"], 1)            # a window that doesn't cross midnight
    assert daytime.quiet(local(2026, 12, 2, 13, 30)) and not daytime.quiet(local(2026, 12, 2, 14, 0))


def test_deterministic_order():
    events = [ev(user=u, tmdb=t, at=NOON - t * 60) for u in (1, 2, 3) for t in (1, 2)]
    a = decide(events, LINKS, set(), [], NOON)
    b = decide(list(reversed(events)), LINKS, set(), [], NOON)
    for part in ("sends", "drops", "waiting"):
        assert sorted((e.key, x) for e, x in getattr(a, part)) == sorted((e.key, x) for e, x in getattr(b, part))
    assert [(e.key, w) for e, w in a.sends] == [(e.key, w) for e, w in b.sends]


# --- property test: random finish streams, decisions every 10 minutes ---------------------------------
@pytest.mark.parametrize("seed", range(20))
def test_random_streams_never_violate_limits(seed):
    rng = random.Random(seed)
    start = local(2026, 10, 25, 0)                          # spans the 1 Nov DST change
    users = list(range(1, 9))
    links = {u: f"d{u}" for u in users if u != 8}           # user 8 never links
    optouts = {"d7"}
    kids_titles = {13, 17}
    finishes = []
    for _ in range(rng.randint(100, 180)):
        t = start + rng.uniform(0, 21 * D)
        tmdb = rng.randint(1, 30)
        finishes.append(ev(user=rng.choice(users), tmdb=tmdb, at=t, rec=rng.choice([None, None, 5]),
                           kids=tmdb in kids_titles))
    links[9] = "d9"                                         # a viewer outside the random pool: two late
    night = local(2026, 11, 3, 23, 0)                       # finishes wait out quiet hours and compete at 09:00
    finishes += [ev(user=9, tmdb=50, at=night), ev(user=9, tmdb=51, at=night + 1800)]
    finishes.sort(key=lambda e: e.finished_at)
    pending, sent, sent_events, recorded = [], [], [], set()
    reasons, waits = set(), set()
    t, i = start, 0
    while t < start + 23 * D:
        while i < len(finishes) and finishes[i].finished_at <= t:
            e = finishes[i]
            i += 1
            if e.key not in recorded:                        # once per person per title, ever
                recorded.add(e.key)
                pending.append(e)
        d = decide(pending, links, optouts, sent, t)
        reasons |= {r for _, r in d.drops}
        waits |= {r for _, r in d.waiting}
        decided = {e.key for e, _ in d.sends} | {e.key for e, _ in d.drops}
        pending = [e for e in pending if e.key not in decided]
        for e, who in d.sends:
            sent.append(SentPrompt(who, t))
            sent_events.append((e, who, t))
        t += rng.choice([600, 600, 900])                     # poll jitter
    assert sent_events                                     # the stream really exercised sending
    assert {"cap", "lower_priority"} <= reasons and "quiet_hours" in waits   # ...and the limits
    for e, who, at in sent_events:
        assert not e.kids                                    # S4: never for kids titles
        assert who in links.values() and who not in optouts  # M4.6 / stop
        hour = dt.datetime.fromtimestamp(at, ZoneInfo("America/Chicago")).hour   # independent of Rules
        assert 9 <= hour < 22                                # S4: none 22:00-09:00
        assert at - e.finished_at <= 24 * H                  # M5.4
    by_user = {}
    for _, who, at in sent_events:
        by_user.setdefault(who, []).append(at)
    for times in by_user.values():                           # S4: at most 2 in any rolling 7 days
        times.sort()
        for j in range(len(times)):
            assert sum(1 for x in times if times[j] - WINDOW < x <= times[j]) <= 2
    assert len({e.key for e, _, _ in sent_events}) == len(sent_events)   # never twice for one finish


WINDOW = 7 * D


# --- added by the tester: boundaries, edge inputs, and a stronger liveness property -----------------
def test_boundary_exactly_24h_is_still_eligible():
    d = decide([ev(at=NOON - 24 * H)], LINKS, set(), [], NOON)          # "more than 24 h" drops; exactly 24 h is sent
    assert len(d.sends) == 1 and d.drops == []
    d = decide([ev(at=NOON - 24 * H - 0.001)], LINKS, set(), [], NOON)
    assert [r for _, r in d.drops] == ["too_old"]


def test_boundary_prompt_exactly_7d_old_leaves_window():
    sent = [SentPrompt("d1", NOON - 7 * D), SentPrompt("d1", NOON - D)]
    assert len(decide([ev()], LINKS, set(), sent, NOON).sends) == 1     # exactly 7 d ago no longer counts
    sent = [SentPrompt("d1", NOON - 7 * D + 1), SentPrompt("d1", NOON - D)]
    assert decide([ev()], LINKS, set(), sent, NOON).sends == []


def test_boundary_quiet_edges_wall_clock():
    e = ev(at=local(2026, 12, 2, 21, 0))
    assert decide([e], LINKS, set(), [], local(2026, 12, 2, 21, 59)).sends
    assert not decide([e], LINKS, set(), [], local(2026, 12, 2, 22, 0)).sends     # 22:00:00 is quiet
    e = ev(at=local(2026, 12, 2, 23, 0))
    assert not decide([e], LINKS, set(), [], local(2026, 12, 3, 8, 59) + 59).sends  # 08:59:59 quiet
    assert decide([e], LINKS, set(), [], local(2026, 12, 3, 9, 0)).sends           # 09:00:00 sends


def test_two_plex_accounts_one_discord_user_get_one_dm():
    links = {1: "d1", 2: "d1"}
    d = decide([ev(user=1, tmdb=1, at=NOON - 2 * H), ev(user=2, tmdb=2, at=NOON - H)], links, set(), [], NOON)
    assert [(e.tmdb_id, w) for e, w in d.sends] == [(2, "d1")]
    assert [(e.tmdb_id, r) for e, r in d.drops] == [(1, "lower_priority")]


def test_empty_inputs():
    d = decide([], {}, set(), [], NOON)
    assert d.sends == [] and d.drops == [] and d.waiting == []
    d = decide([ev()], {}, set(), [], NOON)
    assert [r for _, r in d.waiting] == ["unlinked"]


def test_allowlist_empty_means_everyone_none_refused_nonempty_restricts():
    assert len(decide([ev()], LINKS, set(), [], NOON, allowlist=set()).sends) == 1
    with pytest.raises(TypeError):                          # None is "not loaded", never "everyone"
        decide([ev()], LINKS, set(), [], NOON, allowlist=None)
    d = decide([ev(user=1), ev(user=2)], LINKS, set(), [], NOON, allowlist={2})
    assert [w for _, w in d.sends] == ["d2"] and [r for _, r in d.waiting] == ["not_allowlisted"]


def test_kids_and_optout_do_not_consume_the_slot():
    d = decide([ev(tmdb=1, kids=True, rec=5), ev(tmdb=2, at=NOON - 5 * H)], LINKS, set(), [], NOON)
    assert [e.tmdb_id for e, _ in d.sends] == [2]
    assert [(e.tmdb_id, r) for e, r in d.drops] == [(1, "kids")]


def test_every_event_lands_in_exactly_one_bucket():
    events = [ev(tmdb=1), ev(tmdb=2, kids=True), ev(user=9), ev(tmdb=3, at=NOON - 30 * H), ev(user=2, tmdb=4)]
    d = decide(events, LINKS, {"d2"}, [], NOON)
    seen = [e.key for e, _ in d.sends] + [e.key for e, _ in d.drops] + [e.key for e, _ in d.waiting]
    assert sorted(seen) == sorted(e.key for e in events)


@pytest.mark.parametrize("seed", range(10))
def test_property_no_silent_stall(seed):
    """Every finish by a linked, non-opted-out, non-kids viewer is sent or dropped with a reason once a
    non-quiet decision has run within its 24 h; nothing waits past 24 h; unlinked viewers are only dropped as unlinked_expired."""
    rng = random.Random(1000 + seed)
    start = local(2026, 10, 30, 0)
    links = {1: "d1", 2: "d2", 3: "d3"}
    finishes = [ev(user=rng.choice([1, 2, 3, 9]), tmdb=rng.randint(1, 40), at=start + rng.uniform(0, 5 * D),
                   rec=rng.choice([None, 3])) for _ in range(rng.randint(30, 90))]
    finishes = list({e.key: e for e in sorted(finishes, key=lambda e: -e.finished_at)}.values())
    pending, sent, outcome, decided_at = list(finishes), [], {}, {}
    t = start
    while t < start + 8 * D:
        d = decide([e for e in pending if e.finished_at <= t], links, set(), sent, t)
        assert not (d.sends and Rules().quiet(t))
        for e, who in d.sends:
            outcome[e.key] = "sent"
            sent.append(SentPrompt(who, t))
        for e, r in d.drops:
            outcome[e.key] = r
        for e, _ in d.sends + d.drops:
            decided_at[e.key] = t
        pending = [e for e in pending if e.key not in outcome]
        for e, why in d.waiting:
            assert t - e.finished_at <= 24 * H            # waiting never outlives the 24 h limit
        t += 600
    for e in finishes:
        if e.plex_user_id == 9:
            assert outcome[e.key] == "unlinked_expired"             # unlinked: waited the full 24 h, then dropped
        else:
            assert e.key in outcome                        # decided: never left waiting
            if outcome[e.key] == "sent":
                assert not Rules().quiet(decided_at[e.key])
    assert "sent" in outcome.values() and "cap" in outcome.values()   # non-vacuous


# --- T7 review fixes ------------------------------------------------------------------------------------
def test_queued_and_unsent_prompts_count_toward_the_cap():
    """A decided-but-unsent prompt (bot down) plus a new finish must never exceed 2 in 7 days."""
    sent = [SentPrompt("d1", NOON - 3 * D, "sent"), SentPrompt("d1", NOON - 600, "queued")]
    d = decide([ev(tmdb=2)], LINKS, set(), sent, NOON)
    assert d.sends == [] and [r for _, r in d.drops] == ["cap"]
    d = decide([ev(tmdb=2)], LINKS, set(), [SentPrompt("d1", NOON - 600, "undeliverable")], NOON)
    assert len(d.sends) == 1                                 # a definite non-delivery frees the slot


def test_allowlist_is_required_and_matches_config_types(tmp_path):
    from recommender.config import Config
    with pytest.raises(TypeError):
        _decide([ev()], LINKS, set(), [], NOON)              # forgetting it can't mean "everyone"
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                 "discord": {"dm_allowlist": ["2"]}})   # YAML may give strings
    assert cfg.discord.dm_allowlist == [2]
    d = _decide([ev(user=1), ev(user=2)], LINKS, set(), [], NOON, allowlist=set(cfg.discord.dm_allowlist))
    assert [w for _, w in d.sends] == ["d2"] and [r for _, r in d.waiting] == ["not_allowlisted"]
    d = _decide([ev(user=1, at=NOON - 25 * H)], LINKS, set(), [], NOON, allowlist={2})
    assert [r for _, r in d.drops] == ["not_allowlisted_expired"]


def test_quiet_hours_validated_at_config_load():
    from pydantic import ValidationError

    from recommender.config import Config
    base = {"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}}
    for bad in (["22:00"], ["9:00", "22:00"], ["22:00", "25:00"], ["22:00", "09:00", "10:00"]):
        with pytest.raises(ValidationError):
            Config.model_validate({**base, "discord": {"quiet_hours": bad}})
    assert Config.model_validate({**base, "discord": {"quiet_hours": ["23:00", "08:00"]}}).discord.quiet_hours[0] == "23:00"
