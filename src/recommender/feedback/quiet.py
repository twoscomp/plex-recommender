"""The abandoned check (tv-feedback TF3; plan §2.5): a supervised console loop, `show_quiet`, every 6 h.

A (person, show) pair is recorded as **abandoned** (an owner-only `quiet_signal`, no DM, no effect on the
DM limits) when:
- it's `watching` with 1 to threshold-1 counted episodes, at least one of them after go-live (TF3.5);
- the abandon clock has run 21 days (`shows.abandon_clock`, owner decision 3): it starts at the later of
  the last counted episode and the air date of the first starting-season episode the viewer hasn't
  watched. A viewer who is caught up, or whose next episode hasn't aired, has no clock (TF3.2);
- the show is still on the Plex server (TF3.2), checked first, in one batch, before any TMDB call. A pair
  with no usable Plex key can't be checked and is skipped (fails closed);
- the viewer hasn't finished a season of it (a finish means they're waiting for more, not dropping it).

TMDB season lists come from a cached call (a day). If TMDB doesn't know the starting season, the clock
falls back to the last episode, and a viewer who is caught up per the show's details is skipped.
The write is a compare-and-set (`mark_abandoned`): an episode that arrives during the network calls
wins. One candidate's failure skips it until the next pass; if every candidate failed, the pass raises,
so the supervisor backs off and `/healthz` reports the loop stale; a failed Plex check fails the whole
pass the same way. Logs carry counts only.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

from ..clients.plex import Plex
from ..clients.tmdb import ConsoleCacheView, Tmdb
from ..db import DB
from . import shows
from . import shows_store as ss
from .store import FeedbackStore

log = logging.getLogger(__name__)


@dataclass
class QuietReport:
    candidates: int = 0
    abandoned: int = 0
    waiting: int = 0          # caught up, in a break, or the clock hasn't run out yet
    gone: int = 0             # the show left the server
    unverified: int = 0       # no usable Plex key, so "still on the server" can't be checked: skipped
    failed: int = 0

    def summary(self) -> str:
        return (f"{self.candidates} candidates: {self.abandoned} abandoned, {self.waiting} waiting, "
                f"{self.gone} left the server, {self.unverified} unverified, {self.failed} failed")


@dataclass
class QuietPass:
    db: DB
    store: FeedbackStore
    tmdb: Tmdb                       # over a ConsoleCacheView
    plex: Plex
    clock: Callable[[], float] = time.time

    def __post_init__(self) -> None:
        if not isinstance(getattr(self.tmdb, "db", None), ConsoleCacheView):
            raise TypeError("the console's TMDB client must use a ConsoleCacheView (never engine cache rows)")

    def run(self) -> QuietReport:
        now = self.clock()
        rep = QuietReport()
        rows = self.db.conn.execute(
            "SELECT * FROM show_progress WHERE state = 'watching' AND live_at IS NOT NULL AND episodes >= 1"
            " AND episodes < threshold AND last_at <= ?"
            " AND NOT EXISTS (SELECT 1 FROM quiet_signal q WHERE q.plex_user_id = show_progress.plex_user_id"
            "   AND q.media_type = 'tv' AND q.tmdb_id = show_progress.tmdb_id AND q.kind = 'finished_season')"
            " ORDER BY last_at",
            (now - shows.ABANDON_DAYS * 86400,)).fetchall()
        rep.candidates = len(rows)
        if not rows:
            return rep
        keyed = [r for r in rows if r["plex_key"] and str(r["plex_key"]).isdigit()]
        rep.unverified = len(rows) - len(keyed)
        present = self.plex.existing_keys([str(r["plex_key"]) for r in keyed]) if keyed else set()  # raises: pass fails
        due: list[Any] = []
        for r in keyed:
            if str(r["plex_key"]) not in present:
                rep.gone += 1                # no TMDB call for a show that left the server
                continue
            try:
                if self._due(r, now):
                    due.append(r)
                else:
                    rep.waiting += 1
            except Exception as e:  # noqa: BLE001 - one show's TMDB trouble mustn't block the others
                rep.failed += 1
                log.warning("show_quiet: a candidate failed (%s); retried next pass", type(e).__name__)

        def write(c: Any) -> int:
            return sum(ss.mark_abandoned(c, r["plex_user_id"], r["tmdb_id"], expect_last_at=r["last_at"],
                                         expect_episodes=r["episodes"], recorded_at=now) for r in due)
        if due:
            rep.abandoned = self.store.write_now(write)
        checked = rep.candidates - rep.gone - rep.unverified
        if rep.failed and rep.failed >= checked:
            raise RuntimeError(f"show_quiet: all {checked} checked candidates failed")
        if rep.abandoned or rep.failed:
            log.info("show_quiet: %s", rep.summary())
        return rep

    def _due(self, r: Any, now: float) -> bool:
        season = self.tmdb.tv_season(r["tmdb_id"], r["start_season"])
        eps = season.get("episodes") if season else None
        # no season list (a 404, or TMDB has no episodes for it) means "unknown": the literal rule (plan §2.5
        # step 2). That's not `abandon_clock([])`, which would mean "every episode watched".
        if not eps:
            details = self.tmdb.tv_status(r["tmdb_id"])
            if shows.caught_up(details, r["start_season"], r["start_episodes"]):
                return False
            start = shows.abandon_clock(r["last_at"], None, set(), now)
        else:
            watched = ss.watched_episodes(self.db.conn, r["plex_user_id"], r["tmdb_id"], r["start_season"])
            start = shows.abandon_clock(r["last_at"], eps, watched, now)
        return shows.abandon_due(episodes=r["episodes"], threshold=r["threshold"], live=True, clock_start=start,
                                 now=now)
