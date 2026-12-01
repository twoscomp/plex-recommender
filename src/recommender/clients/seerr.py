from __future__ import annotations

import logging

from .base import ApiError, BaseClient


log = logging.getLogger(__name__)


class Seerr(BaseClient):
    name = "seerr"

    def __init__(self, url: str, api_key: str, **kw):
        super().__init__(url, headers={"X-Api-Key": api_key}, timeout=60, **kw)

    def _all(self, path: str, label: str, **params) -> list[dict]:
        """Every row of a paged list. Pages advance by what actually came back (a server capping the
        page size would otherwise skip rows), and the list is re-read once from scratch if it comes
        back short or with repeats (a row added or removed mid-read shifts the pages); a second bad
        read raises: callers act on the full list, so a silently partial one is worse than none."""
        problem = ""
        for attempt in range(2):
            if attempt:
                log.warning("%s; reading it again", problem)
            out: list[dict] = []
            while True:
                page = self.get(path, take=100, skip=len(out), **params)
                total = page["pageInfo"]["results"]
                out += page["results"]
                if len(out) >= total:
                    if len({r["id"] for r in out}) == len(out):
                        return out
                    problem = f"seerr: {label} list has repeated {label}s; paging isn't working"
                    break
                if not page["results"]:
                    problem = f"seerr: {label} list stopped at {len(out)} of {total}"
                    break
        raise ApiError(problem)

    def requests(self) -> list[dict]:
        """All Seerr requests (a request deleted mid-read can still be missed once; it's back next run)."""
        return self._all("/api/v1/request", "request", filter="all", sort="added")

    def users(self) -> list[dict]:
        """All Seerr users (id, plexId, plexUsername, displayName, ...).

        A short list raises (see `_all`): the identity sync unlinks users missing from it, so a
        silently partial list would unlink real viewers.
        """
        return self._all("/api/v1/user", "user")

    def discord_ids(self, user_id: int) -> list[str]:
        """The Discord IDs a user saved in their Seerr notification settings, and nothing else.

        The response also carries Pushover/Pushbullet tokens and other settings: it's reduced to
        the Discord IDs here and never logged or stored (plan R15).
        """
        try:
            body = self.get(f"/api/v1/user/{int(user_id)}/settings/notifications")
        except ApiError as e:
            # The usual message carries the start of the response body, which here can hold
            # those tokens: re-raise with the status only, and drop the original from the chain.
            raise ApiError(f"seerr: notification settings of Seerr user {int(user_id)}: "
                           f"HTTP {e.status or 'error'}", status=e.status) from None
        except ValueError:               # a 200 that isn't JSON (the decode error quotes the body)
            raise ApiError(f"seerr: notification settings of Seerr user {int(user_id)}: not JSON") from None
        if not isinstance(body, dict):
            raise ApiError(f"seerr: notification settings of Seerr user {int(user_id)}: unexpected shape")
        ids = body.get("discordIds")
        if ids is None and body.get("discordId"):      # older Seerr/Overseerr: a single string
            ids = [body["discordId"]]
        if isinstance(ids, (str, int)):                 # a lone value where a list was expected
            ids = [ids]
        return [str(i).strip() for i in (ids or []) if str(i).strip()]
