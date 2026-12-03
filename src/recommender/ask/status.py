"""Statuses, seasons and quota for discord-ask (plan §2.6, spec A4.3, A6.7-A6.9b).

- `title_status(media, media_type, today)`: Seerr's page for a title → one of `available`, `partial`, `approved`
  (on its way), `pending` (waiting for approval), `requested` (a request exists in another state, e.g. failed in
  Sonarr: Seerr would refuse a new one), `not_here`, `blocked`, `unknown`. `today` is the Chicago date, from the
  caller. `TitleStatus.requestable` is the one rule for what a select may offer. Never `not_here` for a title that wasn't
  checked: a missing page is `unknown` to the caller unless Seerr answered. The requester is never read.
- `seasons_to_request(media, today)`: the aired seasons (number > 0, with episodes, first aired by today), minus
  seasons Seerr already has or holds a request for that isn't declined or completed (Seerr's own rule, plan §H3). That explicit list is what a request
  sends, so the cost shown at Confirm is what Seerr's TV quota counts.
- `Quota`: what the asker has left (movies, seasons), or unlimited; `fits` and `too_many_seasons`.
- `watch_url`: the Watch on Plex link, through the digest's builder (one rule for well-formed links).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

from ..feedback.digest_render import plex_url

# Seerr's media statuses (server/constants/media.ts, v3.5.1)
M_UNKNOWN, M_PENDING, M_PROCESSING, M_PARTIAL, M_AVAILABLE, M_BLOCKLISTED, M_DELETED = 1, 2, 3, 4, 5, 6, 7
# request statuses
R_PENDING, R_APPROVED, R_DECLINED, R_FAILED, R_COMPLETED = 1, 2, 3, 4, 5
REQUESTABLE = ("not_here", "partial")      # statuses that can be requestable; see TitleStatus.requestable
OPEN_REQUEST = lambda r: r.get("status") not in (R_DECLINED, R_COMPLETED)   # Seerr counts these as existing


@dataclass(frozen=True)
class TitleStatus:
    status: str
    available_seasons: tuple[int, ...] = ()   # shows: seasons on Plex
    aired_seasons: int = 0                    # shows: aired seasons, for "seasons a-b of N"
    seasons: tuple[int, ...] = ()             # shows: what a request would ask for
    rating_key: str | None = None
    media_type: str = "movie"

    @property
    def requestable(self) -> bool:
        """A movie that isn't here; a show not here or partly here with aired seasons left to ask for. A show with
        nothing left to request (not aired yet, all there, or the rest already requested) is never offered."""
        if self.media_type == "tv":
            return self.status in REQUESTABLE and bool(self.seasons)
        return self.status == "not_here"


def _info(media: dict) -> dict:
    mi = media.get("mediaInfo")
    return mi if isinstance(mi, dict) else {}


def _open_requests(mi: dict) -> list[dict]:
    """Non-4K requests Seerr counts as existing (anything but declined or completed)."""
    return [r for r in mi.get("requests") or [] if isinstance(r, dict) and not r.get("is4k") and OPEN_REQUEST(r)]


def _aired(media: dict, today: dt.date) -> list[int]:
    out = []
    for s in media.get("seasons") or []:
        if not isinstance(s, dict):
            continue
        n, eps, air = s.get("seasonNumber"), s.get("episodeCount"), s.get("airDate")
        if not (isinstance(n, int) and n > 0 and isinstance(eps, int) and eps > 0 and isinstance(air, str)):
            continue
        try:
            if dt.date.fromisoformat(air[:10]) <= today:
                out.append(n)
        except ValueError:
            continue
    return sorted(set(out))


def seasons_to_request(media: dict, today: dt.date) -> list[int]:
    mi = _info(media)
    have = {s.get("seasonNumber") for s in mi.get("seasons") or []
            if isinstance(s, dict) and s.get("status") not in (None, M_UNKNOWN, M_DELETED)}
    asked = {s.get("seasonNumber") for r in _open_requests(mi) for s in r.get("seasons") or [] if isinstance(s, dict)}
    return [n for n in _aired(media, today) if n not in have and n not in asked]


def title_status(media: dict, media_type: str, today: dt.date) -> TitleStatus:
    """`media` is Seerr's page ({} when Seerr doesn't know the title, which means not here)."""
    mi = _info(media)
    ms = mi.get("status")
    rk = mi.get("ratingKey") if isinstance(mi.get("ratingKey"), str) else None
    reqs = _open_requests(mi)
    if media_type == "tv":
        aired = _aired(media, today)
        avail = tuple(sorted(s.get("seasonNumber") for s in mi.get("seasons") or []
                             if isinstance(s, dict) and s.get("status") == M_AVAILABLE and isinstance(s.get("seasonNumber"), int)))
        todo = tuple(seasons_to_request(media, today))
    else:
        aired, avail, todo = [], (), ()
    extra = dict(available_seasons=avail, aired_seasons=len(aired), seasons=todo, rating_key=rk, media_type=media_type)
    if ms == M_BLOCKLISTED:
        return TitleStatus("blocked", **{**extra, "seasons": ()})
    if ms == M_AVAILABLE:
        return TitleStatus("available", **{**extra, "seasons": ()})
    if ms == M_PARTIAL:
        return TitleStatus("partial", **extra)
    if ms == M_PROCESSING or any(r.get("status") == R_APPROVED for r in reqs):
        return TitleStatus("approved", **extra)
    if ms == M_PENDING or any(r.get("status") == R_PENDING for r in reqs):
        return TitleStatus("pending", **extra)
    if reqs and media_type == "movie":
        return TitleStatus("requested", **{**extra, "seasons": ()})    # e.g. failed in Radarr: Seerr would say 409
    if ms in (None, M_UNKNOWN, M_DELETED):
        return TitleStatus("not_here", **extra)
    return TitleStatus("unknown", **{**extra, "seasons": ()})


def season_range(ts: TitleStatus) -> str:
    """"seasons 1-3 of 5" / "season 2 of 5" / "seasons 1, 3 of 5" for a partly available show."""
    s = list(ts.available_seasons)
    if not s:
        return "some seasons"
    if len(s) == 1:
        span = f"season {s[0]}"
    elif s == list(range(s[0], s[-1] + 1)):
        span = f"seasons {s[0]}-{s[-1]}"
    else:
        span = "seasons " + ", ".join(map(str, s))
    return f"{span} of {max(ts.aired_seasons, s[-1])}"


@dataclass(frozen=True)
class Quota:
    movie_limit: int | None          # None: no limit
    movie_left: int | None
    tv_limit: int | None
    tv_left: int | None
    days: dict = field(default_factory=dict)

    @classmethod
    def from_seerr(cls, body: Any) -> "Quota":
        """Seerr's quota body. A limit that's null or 0 means unlimited (Seerr's own rule); `restricted` means
        nothing left; a limit without `remaining` means nothing left. Any other shape raises ValueError: the quota
        can't be read, so no request is offered (fail closed, A6.7)."""
        if not isinstance(body, dict):
            raise ValueError("quota: unexpected shape")

        def part(k: str) -> tuple[int | None, int | None, Any]:
            p = body.get(k)
            if not isinstance(p, dict) or "limit" not in p:
                raise ValueError("quota: unexpected shape")
            limit = p["limit"]
            if limit is None or (type(limit) is int and limit == 0):
                return None, None, p.get("days")
            if type(limit) is not int or limit < 0:
                raise ValueError("quota: unexpected limit")
            left = p.get("remaining")
            left = max(0, left) if type(left) is int else 0
            if p.get("restricted"):
                left = 0
            return limit, min(left, limit), p.get("days")
        ml, mleft, md = part("movie")
        tl, tleft, td = part("tv")
        return cls(ml, mleft, tl, tleft, {"movie": md, "tv": td})

    def fits(self, movies: int, seasons: int) -> bool:
        return ((self.movie_left is None or movies <= self.movie_left)
                and (self.tv_left is None or seasons <= self.tv_left))

    def too_many_seasons(self, seasons: int) -> bool:
        """More seasons than the whole limit: can never be requested here (pick seasons in Seerr)."""
        return self.tv_limit is not None and seasons > self.tv_limit

    def over_by(self, movies: int, seasons: int) -> tuple[int, int]:
        m = 0 if self.movie_left is None else max(0, movies - self.movie_left)
        s = 0 if self.tv_left is None else max(0, seasons - self.tv_left)
        return m, s


def cost(media_type: str, seasons: tuple[int, ...] | list[int]) -> tuple[int, int]:
    """(movies, seasons) a request uses."""
    return (1, 0) if media_type == "movie" else (0, len(seasons))


def watch_url(ts: TitleStatus, machine_id: str | None) -> str | None:
    if ts.status not in ("available", "partial") or not ts.rating_key or not machine_id:
        return None
    return plex_url((machine_id, ts.rating_key))
