"""Pure rules for TV/anime post-watch feedback (tv-feedback spec TF1-TF3). No DB, clock or network.

- The **episode count** for a person and a show is the number of distinct regular-season episodes
  they've watched (TF1.1). Their **starting season** is the season of their earliest counted episode.
- The **threshold** is 3 episodes, or 2 if the starting season has 6 or fewer. If the starting season
  is still airing and fewer than that have aired, it's the number aired, never below 2 (TF1.2). It's
  fixed when the pair is first seen.
- A pair is **abandoned** when the count is 1 to threshold-1 and the abandon clock has run 21 days
  (TF3.1). The clock (owner decision 3, 2026-12-05) starts at the later of the last counted episode
  and the air date of the first starting-season episode the viewer hasn't watched. If that episode
  hasn't aired (or has no air date), the viewer is caught up or in a break: no clock, no signal (TF3.2).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any, Iterable
from zoneinfo import ZoneInfo

BASE_THRESHOLD = 3
SHORT_SEASON_MAX = 6
SHORT_THRESHOLD = 2
MIN_THRESHOLD = 2
ABANDON_DAYS = 21
ASK_AFTER_COMEBACK = True      # open question 3: a viewer back after abandoning is asked at the threshold
TZ = ZoneInfo("America/Chicago")


def _season_count(details: dict[str, Any], season: int) -> int | None:
    for s in details.get("seasons") or []:
        if s.get("season_number") == season:
            return s.get("episode_count")
    return None


def aired_in_season(details: dict[str, Any], season: int) -> int | None:
    """Episodes of `season` aired so far, from TMDB TV details; None if TMDB doesn't know the season.
    `episode_count` can include announced, unaired episodes, so the airing season uses
    `last_episode_to_air`."""
    last = details.get("last_episode_to_air") or {}
    last_season = last.get("season_number")
    if not isinstance(last_season, int) or last_season <= 0:   # unknown, or a special aired last
        return _season_count(details, season)
    if season == last_season:
        return last.get("episode_number")
    if season > last_season:
        return 0
    return _season_count(details, season)


def threshold(details: dict[str, Any], start_season: int) -> int:
    """TF1.2. A season TMDB doesn't know (numbering mismatch) gets the base threshold."""
    count = _season_count(details, start_season)
    if not count:
        return BASE_THRESHOLD
    t = SHORT_THRESHOLD if count <= SHORT_SEASON_MAX else BASE_THRESHOLD
    aired = aired_in_season(details, start_season)
    if aired is not None and aired < t:
        t = aired
    return max(t, MIN_THRESHOLD)


def caught_up(details: dict[str, Any], start_season: int, watched_in_start: int) -> bool:
    """Has the viewer watched every aired episode of the starting season? False if TMDB doesn't know it."""
    aired = aired_in_season(details, start_season)
    return bool(aired) and watched_in_start >= aired


def start_season_of(episodes: Iterable[tuple[int, int, float]]) -> int | None:
    """(season, episode, watched_at) rows -> the season of the earliest counted one (ties: lowest season)."""
    best = None
    for season, episode, at in episodes:
        if season <= 0:
            continue
        key = (at, season, episode)
        if best is None or key < best:
            best = key
    return best[1] if best else None


def _day_start(date_str: str) -> float | None:
    try:
        d = dt.date.fromisoformat(date_str)
    except (TypeError, ValueError):
        return None
    return dt.datetime(d.year, d.month, d.day, tzinfo=TZ).timestamp()


def abandon_clock(last_at: float, season_episodes: list[dict[str, Any]] | None, watched: set[int],
                  now: float) -> float | None:
    """When the 21 days start, or None if no clock runs (caught up, or the next episode hasn't aired).

    `season_episodes` is TMDB's starting-season episode list (`episode_number`, `air_date`); None means
    TMDB doesn't know the season, and the clock falls back to `last_at` (the literal rule). In that case
    the caller must still skip a viewer who is `caught_up` per the TV details (plan §2.5 step 2)."""
    if season_episodes is None:
        return last_at
    numbered = [e for e in season_episodes
                if isinstance(e.get("episode_number"), int) and e["episode_number"] > 0]
    pending = sorted((e for e in numbered if e["episode_number"] not in watched),
                     key=lambda e: e["episode_number"])
    if not pending:
        return None
    aired = _day_start(pending[0].get("air_date") or "")
    if aired is None or aired > now:
        return None
    return max(last_at, aired)


@dataclass(frozen=True)
class Step:
    state: str            # the pair's new state
    prompt: bool = False  # write the show's season-0 watch_event (if not blocked)
    withdraw: bool = False  # withdraw the pair's abandoned signal


def progress_step(*, state: str | None, episodes: int, threshold: int, live: bool,
                  pre_launch_episodes: int = 0, ask_after_comeback: bool = ASK_AFTER_COMEBACK) -> Step:
    """What a counted episode does to a pair (plan §2.3 steps 2 and 4).

    `state` is the pair's state before this episode (None: first sight), `episodes` the count including
    it, `live` whether this episode was played at/after go-live, and `pre_launch_episodes` how many of
    the pair's counted episodes were played before go-live (a late pre-launch row can raise it)."""
    if state in (None, "watching") and pre_launch_episodes >= threshold:
        return Step("past_at_launch")                  # TF1.5: past the threshold at go-live, never asked
    if state is None:
        state = "watching"
    if state in ("watching", "abandoned") and live and episodes >= threshold:
        if state == "abandoned":                       # TF3.4: came back
            return Step("reached", prompt=ask_after_comeback, withdraw=True)
        return Step("reached", prompt=True)
    return Step(state)


def abandon_due(*, episodes: int, threshold: int, live: bool, clock_start: float | None, now: float) -> bool:
    """TF3.1/TF3.5: below threshold, watched after go-live, and 21 days since the clock started."""
    if not live or not (1 <= episodes < threshold) or clock_start is None:
        return False
    return now >= clock_start + ABANDON_DAYS * 86400
