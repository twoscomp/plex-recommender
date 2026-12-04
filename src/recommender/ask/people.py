"""Who is asking (plan §2.1, spec A1, A9.3, A10).

- `People.asker(discord_user_id, name)`: the identity map's row for that Discord id → the link state:
  `linked` (one Seerr user with that Plex id), `flagged` (any open flag: Not me, held by the sync, a conflict, or a
  "Not me" DM opt-out on that Discord id, which the console lists for attention too),
  `no_seerr`, `ambiguous_seerr` (two Seerr users with that Plex id), `seerr_unknown` (Seerr's user list couldn't be
  read), `unlinked`. Only `linked` can request. The Seerr user is found only from the identity row's Plex id, never
  from anything typed. A flagged link isn't used for "for me" history either (it may be the wrong person).
- The owner is recognised by Plex id (`ask.owner_plex_ids`) from an unflagged identity row only.
- `Membership`: whether a DM's author is in the guild, cached (10 min yes, 1 min no); any error is a no (fail
  closed), logged without ids.
- `allowed(allow_list, discord_user_id)`: the access list (A9.3); empty = everyone.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable

log = logging.getLogger(__name__)

SEERR_TTL_S = 600
MEMBER_YES_S = 600
MEMBER_NO_S = 60


@dataclass(frozen=True)
class Asker:
    discord_user_id: str
    discord_name: str | None
    plex_user_id: int | None          # the identity row's Plex id (audit); None when unlinked
    state: str                        # linked | flagged | no_seerr | ambiguous_seerr | seerr_unknown | unlinked
    seerr_user_id: int | None = None
    seerr_name: str | None = None
    is_owner: bool = False

    @property
    def can_request(self) -> bool:
        return self.state == "linked" and self.seerr_user_id is not None

    @property
    def viewer_id(self) -> int | None:
        """The Plex id whose viewing may be used for "for me" answers: not for a flagged link."""
        return None if self.state in ("unlinked", "flagged") else self.plex_user_id


class People:
    def __init__(self, db: Any, seerr_users: Callable[[], list[dict]], owner_plex_ids: Iterable[int] = (),
                 clock: Callable[[], float] = time.monotonic):
        self.db, self._fetch, self.clock = db, seerr_users, clock
        self.owner_plex_ids = {int(x) for x in owner_plex_ids}
        self._users: list[dict] | None = None
        self._at = 0.0
        self._lock = threading.Lock()

    def _seerr_users(self, fresh: bool) -> list[dict] | None:
        with self._lock:
            if not fresh and self._users is not None and self.clock() - self._at < SEERR_TTL_S:
                return self._users
        try:
            users = self._fetch()
        except Exception as e:                 # noqa: BLE001 - any failure: requests unavailable, never guessed
            log.warning("ask: Seerr user list unreadable (%s)", type(e).__name__)
            return None
        if not isinstance(users, list):
            log.warning("ask: Seerr user list unreadable (unexpected shape)")
            return None
        with self._lock:
            self._users, self._at = users, self.clock()
        return users

    def asker(self, discord_user_id: str, discord_name: str | None = None, fresh: bool = False) -> Asker:
        """`fresh` re-reads Seerr's users (at Confirm)."""
        row = self.db.conn.execute("SELECT plex_user_id, flagged FROM identity WHERE discord_user_id = ?",
                                   (str(discord_user_id),)).fetchone()
        if row is None:
            return Asker(str(discord_user_id), discord_name, None, "unlinked")
        pid = int(row[0])
        not_me = self.db.conn.execute("SELECT 1 FROM discord_optout WHERE discord_user_id = ? AND reason = 'not_me'",
                                      (str(discord_user_id),)).fetchone() is not None
        if row[1] or not_me:                   # the link may be the wrong person: no requests, history or owner limit
            return Asker(str(discord_user_id), discord_name, pid, "flagged")
        owner = pid in self.owner_plex_ids
        users = self._seerr_users(fresh)
        if users is None:
            return Asker(str(discord_user_id), discord_name, pid, "seerr_unknown", is_owner=owner)
        matches = [u for u in users if isinstance(u, dict) and _plex_id(u.get("plexId")) == pid
                   and isinstance(u.get("id"), int) and not isinstance(u.get("id"), bool) and u["id"] > 0]
        if not matches:
            return Asker(str(discord_user_id), discord_name, pid, "no_seerr", is_owner=owner)
        if len(matches) > 1:
            return Asker(str(discord_user_id), discord_name, pid, "ambiguous_seerr", is_owner=owner)
        u = matches[0]
        name = u.get("displayName") or u.get("plexUsername") or u.get("username") or f"Seerr user {u['id']}"
        return Asker(str(discord_user_id), discord_name, pid, "linked", u["id"], str(name), owner)


def _plex_id(v: Any) -> int | None:
    """Seerr's plexId as the identity sync reads it (`int(...)`): an int or a digit string; never a bool."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.strip().isdigit():
        return int(v)
    return None


def allowed(allow_list: Iterable[str], discord_user_id: str) -> bool:
    allow = {str(x) for x in allow_list}
    return not allow or str(discord_user_id) in allow


class Membership:
    """Guild membership for DM authors. `fetch(discord_user_id)` is async and returns True for a member, False for
    "not a member" (404); anything it raises counts as not a member (fail closed) and is cached briefly."""

    def __init__(self, fetch: Callable[[str], Awaitable[bool]], clock: Callable[[], float] = time.monotonic):
        self._fetch, self.clock = fetch, clock
        self._cache: dict[str, tuple[bool, float]] = {}

    async def is_member(self, discord_user_id: str) -> bool:
        key = str(discord_user_id)
        hit = self._cache.get(key)
        if hit is not None and self.clock() < hit[1]:
            return hit[0]
        try:
            yes = bool(await self._fetch(key))
        except Exception as e:                 # noqa: BLE001 - fail closed; logged without the id
            log.warning("ask: guild membership check failed (%s)", type(e).__name__)
            yes = False
        self._cache[key] = (yes, self.clock() + (MEMBER_YES_S if yes else MEMBER_NO_S))
        if len(self._cache) > 5000:
            now = self.clock()
            self._cache = {k: v for k, v in self._cache.items() if v[1] > now}
        return yes
