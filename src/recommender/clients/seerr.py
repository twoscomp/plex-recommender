from __future__ import annotations

from .base import ApiError, BaseClient


class Seerr(BaseClient):
    name = "seerr"

    def __init__(self, url: str, api_key: str, **kw):
        super().__init__(url, headers={"X-Api-Key": api_key}, timeout=60, **kw)

    def requests(self) -> list[dict]:
        out, skip, take = [], 0, 100
        while True:
            page = self.get("/api/v1/request", take=take, skip=skip, filter="all", sort="added")
            out += page["results"]
            skip += take
            if skip >= page["pageInfo"]["results"]:
                return out

    def users(self) -> list[dict]:
        """All Seerr users (id, plexId, plexUsername, displayName, ...).

        Pages advance by what actually came back, and a short list raises: the identity sync
        unlinks users missing from it, so a silently partial list would unlink real viewers.
        """
        out: list[dict] = []
        while True:
            page = self.get("/api/v1/user", take=100, skip=len(out))
            total = page["pageInfo"]["results"]
            out += page["results"]
            if len(out) >= total:
                if len({u["id"] for u in out}) != len(out):   # a server ignoring `skip` repeats page 1
                    raise ApiError("seerr: user list has repeated users; paging isn't working")
                return out
            if not page["results"]:
                raise ApiError(f"seerr: user list stopped at {len(out)} of {total}")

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
