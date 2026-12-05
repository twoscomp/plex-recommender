"""tv-feedback T2: the pure show rules (threshold, caught up, abandon clock). No DB, clock or network."""

import datetime as dt

import pytest

from recommender.feedback import shows as sh
from recommender.feedback.shows import TZ

DAY = 86400


def details(seasons, last=None):
    d = {"seasons": [{"season_number": s, "episode_count": n} for s, n in seasons.items()]}
    if last:
        d["last_episode_to_air"] = {"season_number": last[0], "episode_number": last[1]}
    return d


ENDED = details({0: 4, 1: 10, 2: 6, 3: 8}, last=(3, 8))


def ts(y, m, d, h=12):
    return dt.datetime(y, m, d, h, tzinfo=TZ).timestamp()


def test_threshold_3():
    assert sh.threshold(ENDED, 1) == 3
    assert sh.threshold(ENDED, 3) == 3


def test_threshold_2_short_season():
    assert sh.threshold(ENDED, 2) == 2


def test_threshold_airing_fewer_aired_min_2():
    airing = details({1: 10, 2: 10}, last=(2, 1))
    assert sh.threshold(airing, 2) == 2                         # 1 aired, but never below 2
    assert sh.threshold(details({1: 10}, last=(1, 2)), 1) == 2
    assert sh.threshold(details({1: 10}, last=(1, 5)), 1) == 3
    assert sh.threshold(details({1: 10, 2: 8}, last=(1, 10)), 2) == 2   # announced, nothing aired yet


def test_threshold_default_when_season_unknown():
    assert sh.threshold(ENDED, 7) == 3
    assert sh.threshold({}, 1) == 3


def test_aired_uses_last_episode_to_air_not_episode_count():
    d = details({1: 10, 2: 8}, last=(2, 5))
    assert sh.aired_in_season(d, 2) == 5
    assert sh.aired_in_season(d, 1) == 10
    assert sh.aired_in_season(d, 3) == 0
    assert sh.aired_in_season({}, 1) is None


def test_caught_up_start_season():
    d = details({1: 10, 2: 8}, last=(2, 5))
    assert sh.caught_up(d, 2, 5) and sh.caught_up(d, 2, 6)
    assert not sh.caught_up(d, 2, 4)
    assert not sh.caught_up(d, 1, 9)


def test_never_caught_up_when_season_unknown():
    assert not sh.caught_up({}, 1, 50)
    assert not sh.caught_up(ENDED, 9, 50)


def test_start_season_from_earliest():
    assert sh.start_season_of([(2, 1, 50.0), (1, 1, 60.0), (0, 1, 10.0)]) == 2
    assert sh.start_season_of([(3, 2, 5.0), (3, 1, 5.0), (1, 1, 5.0)]) == 1   # same time: lowest season
    assert sh.start_season_of([(0, 1, 1.0)]) is None



def season_eps(*air_dates):
    return [{"episode_number": i + 1, "air_date": a} for i, a in enumerate(air_dates)]


def test_abandon_clock_ended_season_starts_at_last_episode():
    eps = season_eps("2024-01-01", "2024-01-08", "2024-01-15")
    last = ts(2026, 11, 1)
    assert sh.abandon_clock(last, eps, {1}, now=ts(2026, 12, 1)) == last


def test_abandon_clock_starts_at_next_air_date():
    eps = season_eps("2026-11-01", "2026-11-08", "2026-11-29")
    last = ts(2026, 11, 9)
    start = sh.abandon_clock(last, eps, {1, 2}, now=ts(2026, 12, 5))
    assert start == dt.datetime(2026, 11, 29, tzinfo=TZ).timestamp()
    assert not sh.abandon_due(episodes=2, threshold=3, live=True, clock_start=start, now=ts(2026, 12, 15))
    assert sh.abandon_due(episodes=2, threshold=3, live=True, clock_start=start, now=ts(2026, 12, 20))


def test_not_abandoned_during_midseason_break():
    eps = season_eps("2026-10-01", "2026-10-08", "2027-02-01")
    assert sh.abandon_clock(ts(2026, 10, 9), eps, {1, 2}, now=ts(2026, 12, 5)) is None
    eps = season_eps("2026-10-01", "2026-10-08", None)
    assert sh.abandon_clock(ts(2026, 10, 9), eps, {1, 2}, now=ts(2026, 12, 5)) is None
    assert sh.abandon_clock(ts(2026, 10, 9), eps[:2], {1, 2}, now=ts(2026, 12, 5)) is None   # nothing left


def test_abandon_clock_unknown_season_falls_back_to_last():
    assert sh.abandon_clock(123.0, None, {1}, now=1e10) == 123.0


def test_abandon_clock_skipped_episode_counts_as_next():
    eps = season_eps("2024-01-01", "2024-01-08", "2024-01-15")
    last = ts(2026, 11, 1)
    assert sh.abandon_clock(last, eps, {2, 3}, now=ts(2026, 12, 1)) == last   # ep 1 unwatched, aired long ago


@pytest.mark.parametrize("episodes,threshold,live,offset,due", [
    (1, 3, True, 21 * DAY, True),           # exactly 21 days
    (1, 3, True, 21 * DAY - 1, False),
    (0, 3, True, 30 * DAY, False),          # nothing counted
    (3, 3, True, 30 * DAY, False),          # at threshold
    (2, 3, False, 30 * DAY, False),         # no episode after go-live
])
def test_abandon_due_boundaries(episodes, threshold, live, offset, due):
    assert sh.abandon_due(episodes=episodes, threshold=threshold, live=live, clock_start=1000.0,
                          now=1000.0 + offset) is due


def test_abandon_due_no_clock():
    assert not sh.abandon_due(episodes=1, threshold=3, live=True, clock_start=None, now=1e10)



# --- Phase A probes (tester) -------------------------------------------------------------------------

def test_abandon_clock_last_episode_when_later():
    eps = season_eps("2026-11-01", "2026-11-08", "2026-11-15")
    last = ts(2026, 11, 20)
    assert sh.abandon_clock(last, eps, {1, 2}, now=ts(2026, 12, 5)) == last      # next aired before last watch


def test_abandon_clock_unsorted_episode_list():
    eps = list(reversed(season_eps("2024-01-01", "2024-01-08", "2024-01-15")))
    last = ts(2026, 11, 1)
    # lowest unwatched is ep 2 (aired long ago) whatever the list order
    assert sh.abandon_clock(last, eps, {1}, now=ts(2026, 12, 1)) == last
    eps = [{"episode_number": 3, "air_date": "2024-01-15"}, {"episode_number": 1, "air_date": "2026-12-30"},
           {"episode_number": 2, "air_date": "2024-01-08"}]
    assert sh.abandon_clock(last, eps, set(), now=ts(2026, 12, 1)) is None       # ep 1 is the next and unaired


def test_abandon_clock_empty_list_means_nothing_pending():
    assert sh.abandon_clock(5.0, [], {1}, now=1e10) is None


def test_abandon_clock_bad_air_date_is_no_clock():
    for bad in ("", "not-a-date", None, "2026-13-45"):
        assert sh.abandon_clock(5.0, [{"episode_number": 1, "air_date": bad}], set(), now=1e10) is None


def test_abandon_clock_air_date_today_counts_as_aired():
    now = ts(2026, 12, 5)
    eps = [{"episode_number": 1, "air_date": "2026-12-05"}]
    assert sh.abandon_clock(0.0, eps, set(), now=now) == dt.datetime(2026, 12, 5, tzinfo=TZ).timestamp()


def test_abandon_clock_episode_without_number_does_not_crash():
    eps = [{"air_date": "2024-01-01"}, {"episode_number": 2, "air_date": "2024-01-08"}]
    sh.abandon_clock(9.0, eps, {1, 2}, now=1e10)           # a numberless TMDB row must not raise


@pytest.mark.parametrize("count", [0, None])
def test_threshold_season_with_zero_or_none_episode_count(count):
    d = {"seasons": [{"season_number": 1, "episode_count": count}], "last_episode_to_air": {"season_number": 1, "episode_number": 1}}
    assert sh.threshold(d, 1) == sh.BASE_THRESHOLD         # unknown size: base, not the airing cap


def test_caught_up_false_when_zero_episodes_aired():
    d = details({1: 0})
    assert sh.caught_up(d, 1, 0) is False
    assert sh.caught_up(details({1: 8}, last=(0, 1)), 1, 0) is False   # airing an earlier season only


def test_threshold_empty_details_and_missing_keys():
    assert sh.threshold({}, 1) == 3
    assert sh.threshold({"seasons": None}, 1) == 3
    assert sh.aired_in_season({}, 1) is None
    assert sh.aired_in_season({"last_episode_to_air": {}}, 1) is None


def test_threshold_future_start_season_not_yet_aired_floors_at_min():
    d = details({1: 10, 2: 8}, last=(1, 10))
    assert sh.aired_in_season(d, 2) == 0
    assert sh.threshold(d, 2) == sh.MIN_THRESHOLD


def test_threshold_airing_one_episode_aired_floors_at_two():
    d = details({1: 12}, last=(1, 1))
    assert sh.threshold(d, 1) == 2


def test_threshold_short_season_boundary_six_vs_seven():
    assert sh.threshold(details({1: 6}, last=(1, 6)), 1) == 2
    assert sh.threshold(details({1: 7}, last=(1, 7)), 1) == 3


def test_start_season_ignores_specials_and_ties_pick_lowest_season():
    assert sh.start_season_of([(0, 1, 1.0), (2, 1, 5.0), (1, 4, 5.0)]) == 1
    assert sh.start_season_of([(0, 1, 1.0)]) is None
    assert sh.start_season_of([]) is None


def test_special_aired_last_does_not_break_regular_seasons():
    d = details({0: 3, 1: 10, 2: 10}, last=(0, 3))
    assert sh.aired_in_season(d, 1) == 10 and sh.threshold(d, 2) == 3
    assert sh.caught_up(d, 2, 10)


def test_abandon_clock_ignores_numberless_entries():
    eps = [{"episode_number": None, "air_date": "2020-01-01"}, {"air_date": "2020-01-01"},
           {"episode_number": 1, "air_date": "2026-11-01"}, {"episode_number": 2, "air_date": "2027-06-01"}]
    assert sh.abandon_clock(ts(2026, 11, 2), eps, {1}, now=ts(2026, 12, 5)) is None   # next real ep unaired


@pytest.mark.parametrize("date", ["2026-11-01", "2027-03-14"])        # DST fall back / spring forward
def test_abandon_clock_day_start_is_chicago_midnight_across_dst(date):
    eps = [{"episode_number": 1, "air_date": date}]
    start = sh.abandon_clock(0.0, eps, set(), now=ts(2027, 6, 1))
    local = dt.datetime.fromtimestamp(start, TZ)
    assert (local.isoformat()[:10], local.hour, local.minute) == (date, 0, 0)


@pytest.mark.parametrize("state,episodes,live,pre,flag,want", [
    (None, 1, True, 0, True, sh.Step("watching")),
    (None, 3, True, 2, True, sh.Step("reached", prompt=True)),            # crossed after go-live
    (None, 4, True, 3, True, sh.Step("past_at_launch")),                  # TF1.5
    (None, 3, False, 0, True, sh.Step("watching")),                       # pre-launch row: never prompts
    ("watching", 3, True, 0, True, sh.Step("reached", prompt=True)),
    ("watching", 2, True, 0, True, sh.Step("watching")),
    ("watching", 3, False, 0, True, sh.Step("watching")),
    ("abandoned", 3, True, 0, True, sh.Step("reached", prompt=True, withdraw=True)),
    ("abandoned", 3, True, 0, False, sh.Step("reached", prompt=False, withdraw=True)),
    ("abandoned", 2, True, 0, True, sh.Step("abandoned")),
    ("reached", 9, True, 0, True, sh.Step("reached")),
    ("past_at_launch", 9, True, 0, True, sh.Step("past_at_launch")),
])
def test_comeback_decision_follows_flag(state, episodes, live, pre, flag, want):
    assert sh.progress_step(state=state, episodes=episodes, threshold=3, live=live, pre_launch_episodes=pre,
                            ask_after_comeback=flag) == want
