"""Which finished titles get a DM, and when (M5.3, M5.4, M4.6, S4). Pure: no DB, no clock, no Discord.

Given the `new` watch events, who's linked, who opted out, the DMs already sent and `now`:

- **Dropped for good:** kids titles (also flagged `ineligible` by the poller), viewers who opted
  out, finishes more than 24 h old (M5.4: no late DMs; this is also what drops events recorded
  while DMs were off or the viewer wasn't on the allowlist), and the finishes that lose the
  priority contest below.
- **Waiting:** an unlinked viewer, or one not on the staged-rollout allowlist, isn't sent anything
  (M4.6). Their events wait in case that changes within the 24 h, then drop (`unlinked_expired`,
  `not_allowlisted_expired`, kept apart from `too_old` for the console's numbers).
- **Quiet hours:** no sends between 22:00 and 09:00 America/Chicago (wall clock, so DST is
  handled by the time zone). Events wait; the first decision at or after 09:00 picks from them.
- **Cap and priority:** a viewer with fewer than 2 DMs (queued, sending, sent or expired) in the rolling
  7 days gets **one** DM per decision: the best eligible finish, twosclub picks first, then the
  most recently finished. Their other eligible finishes are dropped, not queued (M5.3). A viewer
  at the cap has all eligible finishes dropped.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Collection, Iterable
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Chicago")
MAX_AGE_S = 24 * 3600
WINDOW_S = 7 * 86400
# Prompts that have reached, are reaching, or may still reach the viewer. `queued` counts too: it
# fails safe (a stale row over-counts, never under-counts). Only a definite non-delivery
# (`undeliverable`) or a never-sent `dropped` prompt frees the slot.
COUNTED_STATUSES = frozenset({"queued", "sending", "sent", "expired"})


@dataclass(frozen=True)
class Event:
    plex_user_id: int
    media_type: str
    tmdb_id: int
    season: int
    finished_at: float
    rec_id: int | None = None
    kids: bool = False

    @property
    def key(self) -> tuple[int, str, int, int]:
        return (self.plex_user_id, self.media_type, self.tmdb_id, self.season)


@dataclass(frozen=True)
class SentPrompt:
    """A prompt row as the cap sees it. `sent_at` is the send time, or for rows not sent yet
    (`queued`, `sending`) the claim time (`COALESCE(sent_at, due_at)` with `due_at` set at claim):
    a crash between Discord accepting the DM and marking it sent must still count."""
    discord_user_id: str
    sent_at: float
    status: str = "sent"


@dataclass
class Rules:
    cap_per_7d: int = 2
    quiet_start: dt.time = dt.time(22, 0)
    quiet_end: dt.time = dt.time(9, 0)
    max_age_s: float = MAX_AGE_S
    tz: dt.tzinfo = TZ

    @classmethod
    def from_config(cls, quiet_hours: list[str], cap_per_7d: int) -> "Rules":
        """From `discord.quiet_hours` and `discord.dm_cap_per_7d` (validated at config load)."""
        start, end = (dt.time.fromisoformat(t) for t in quiet_hours)
        return cls(cap_per_7d=cap_per_7d, quiet_start=start, quiet_end=end)

    def quiet(self, now: float) -> bool:
        t = dt.datetime.fromtimestamp(now, self.tz).time()
        if self.quiet_start <= self.quiet_end:
            return self.quiet_start <= t < self.quiet_end
        return t >= self.quiet_start or t < self.quiet_end


@dataclass
class Decision:
    sends: list[tuple[Event, str]] = field(default_factory=list)      # (event, discord user id)
    drops: list[tuple[Event, str]] = field(default_factory=list)      # (event, reason)
    waiting: list[tuple[Event, str]] = field(default_factory=list)    # (event, why it isn't decided yet)


def decide(events: Iterable[Event], links: dict[int, str], optouts: set[str], sent: Iterable[SentPrompt],
           now: float, *, allowlist: Collection[int], rules: Rules | None = None) -> Decision:
    """`events`: watch events still in state `new`. `links`: Plex user id -> Discord user id, linked
    only (leave out links held only by the identity sync's mass-absence guard). `allowlist`:
    `discord.dm_allowlist` as configured, required so a caller can't forget it during staged
    rollout; empty means everyone.

    The caller decides only when it can send at once, and claims each send in one transaction that
    re-counts the viewer's prompts in the window (two overlapping deciders must not both send)."""
    if allowlist is None:                 # an unloaded or forgotten value must not mean "everyone"
        raise TypeError("allowlist is required: pass discord.dm_allowlist (empty means everyone)")
    rules = rules or Rules()
    out = Decision()
    candidates: dict[str, list[Event]] = defaultdict(list)
    quiet = rules.quiet(now)
    for ev in events:
        if ev.kids:
            out.drops.append((ev, "kids"))
            continue
        expired = now - ev.finished_at > rules.max_age_s
        discord_id = links.get(ev.plex_user_id)
        if discord_id is None:            # reported apart from timeliness failures (M1.9)
            (out.drops if expired else out.waiting).append((ev, "unlinked_expired" if expired else "unlinked"))
            continue
        if discord_id in optouts:
            out.drops.append((ev, "opted_out"))
            continue
        if allowlist and ev.plex_user_id not in allowlist:
            (out.drops if expired else out.waiting).append(
                (ev, "not_allowlisted_expired" if expired else "not_allowlisted"))
            continue
        if expired:
            out.drops.append((ev, "too_old"))
            continue
        if quiet:
            out.waiting.append((ev, "quiet_hours"))
            continue
        candidates[discord_id].append(ev)

    recent: dict[str, int] = defaultdict(int)
    for p in sent:
        if p.status in COUNTED_STATUSES and now - p.sent_at < WINDOW_S:
            recent[p.discord_user_id] += 1

    for discord_id in sorted(candidates):
        ranked = sorted(candidates[discord_id], key=lambda e: (e.rec_id is None, -e.finished_at, e.key))
        if recent[discord_id] >= rules.cap_per_7d:
            out.drops.extend((e, "cap") for e in ranked)
            continue
        out.sends.append((ranked[0], discord_id))
        out.drops.extend((e, "lower_priority") for e in ranked[1:])
    return out


def week_start(ts: float) -> float:
    """Monday 00:00 Chicago of the week holding `ts` (the console's weeks: M1.9, S5)."""
    d = dt.datetime.fromtimestamp(ts, TZ).date()
    monday = d - dt.timedelta(days=d.weekday())
    return dt.datetime.combine(monday, dt.time(0), TZ).timestamp()
