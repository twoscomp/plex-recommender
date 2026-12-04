from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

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


# --- discord-ask (plan §2.6): reads for answers, and the one call that files a request ------------------------

REQUEST_PENDING, REQUEST_APPROVED = 1, 2


@dataclass(frozen=True)
class RequestOutcome:
    outcome: str                      # filed_pending | filed_approved | refused | skipped | failed | unknown
    reason: str | None = None         # fixed words, never Seerr's text: quota | permission | blocked | refused |
                                      # nothing_left | already_requested | user_unusable | wrong_user |
                                      # unreachable | server_error | rejected | timeout | unreadable
    request_id: int | None = None
    status: int | None = None         # the HTTP status, for logs


class SeerrAsk(BaseClient):
    """Seerr for discord-ask: no retries (a retried POST could file twice) and a 15 s timeout. Every call that acts
    for a person sends `X-Api-User`, so Seerr applies that user's own permissions, quota and auto-approve
    (verified in the v3.5.1 source, plan §H2). Response bodies carry users' emails: they're never logged, never
    put in an exception, and rows are reduced before they leave this class."""

    name = "seerr"

    def __init__(self, url: str, api_key: str, **kw):
        super().__init__(url, headers={"X-Api-Key": api_key}, timeout=15, retries=0, **kw)
        # Never follow a redirect: httpx would re-send a POST (307/308) and the admin key to the new host.
        self.http.follow_redirects = False

    def _read(self, path: str, user_id: int | None = None, **params) -> Any:
        headers = {"X-Api-User": str(_user_id(user_id))} if user_id is not None else {}
        try:
            r = self.http.get(path, params=params, headers=headers)
        except httpx.HTTPError:
            raise ApiError("seerr: unreachable") from None
        if r.is_error or r.is_redirect:
            raise ApiError(f"seerr: HTTP {r.status_code}", status=r.status_code) from None
        try:
            return r.json()
        except ValueError:
            raise ApiError("seerr: not JSON") from None

    def users_list(self) -> list[dict]:
        """Seerr's users, for the asker lookup (People): id, plexId and display names only (no emails). A short,
        repeated or odd list raises (People then says Seerr is unknown): a partial list could miss a second
        account with the same Plex id and file a request as the wrong one."""
        out, seen = [], set()
        while True:
            page = self._read("/api/v1/user", take=100, skip=len(out))
            if not isinstance(page, dict) or not isinstance(page.get("results"), list):
                raise ApiError("seerr: unexpected shape")
            total = (page.get("pageInfo") or {}).get("results")
            if not isinstance(total, int) or isinstance(total, bool):
                raise ApiError("seerr: unexpected shape")
            rows = [u for u in page["results"] if isinstance(u, dict)]
            for u in rows:
                if u.get("id") in seen:
                    raise ApiError("seerr: user list has repeats")
                seen.add(u.get("id"))
                out.append({k: u.get(k) for k in ("id", "plexId", "displayName", "plexUsername", "username")})
            if len(out) >= total:
                return out
            if not rows:
                raise ApiError(f"seerr: user list stopped at {len(out)} of {total}")

    def quota(self, user_id: int) -> dict:
        """`{movie: {limit, days, used, remaining, restricted}, tv: {...}}` for one user (the admin key may read it)."""
        body = self._read(f"/api/v1/user/{_user_id(user_id)}/quota")
        if not isinstance(body, dict):
            raise ApiError("seerr: unexpected shape")
        return body

    def media(self, media_type: str, tmdb_id: int) -> dict:
        """Seerr's page for a title, reduced to what a status needs: `mediaInfo` (status, ratingKey, seasons, and
        requests with status, is4k and seasons only: no people) and, for shows, TMDB's seasons. {} when Seerr
        doesn't know the id (404); a 200 that isn't an object raises (never read as "not here")."""
        if media_type not in ("movie", "tv"):
            raise ValueError("media_type must be movie or tv")
        try:
            body = self._read(f"/api/v1/{media_type}/{int(tmdb_id)}")
        except ApiError as e:
            if e.status == 404:
                return {}
            raise
        if not isinstance(body, dict):
            raise ApiError("seerr: unexpected shape")
        return _reduce_media(body)

    def user_requests(self, user_id: int, take: int = 10) -> list[dict]:
        """The user's latest requests, newest first, reduced to {id, status, media_type, tmdb_id, media_status,
        seasons, created_at (epoch seconds or None)}. Rows not requested by that user are dropped (the filter comes from
        the link, never from text). A body that isn't the expected shape raises."""
        uid = _user_id(user_id)
        body = self._read("/api/v1/request", user_id=uid, requestedBy=uid, take=int(take), sort="added", filter="all")
        if not isinstance(body, dict) or not isinstance(body.get("results"), list):
            raise ApiError("seerr: unexpected shape")      # never read a changed shape as "no requests"
        out = []
        for r in body["results"]:
            by, m = (r.get("requestedBy"), r.get("media")) if isinstance(r, dict) else (None, None)
            if not isinstance(by, dict) or by.get("id") != uid or not isinstance(m, dict):
                continue                                  # someone else's, or malformed: skipped
            tmdb = m.get("tmdbId")
            if m.get("mediaType") not in ("movie", "tv") or not isinstance(tmdb, int) or isinstance(tmdb, bool) or tmdb <= 0:
                continue
            out.append({"id": r.get("id"), "status": r.get("status"), "media_type": m["mediaType"],
                        "tmdb_id": tmdb, "media_status": m.get("status"), "created_at": _epoch(r.get("createdAt")),
                        "seasons": sorted(s.get("seasonNumber") for s in r.get("seasons") or []
                                          if isinstance(s, dict) and isinstance(s.get("seasonNumber"), int))})
        return out

    def create_request(self, seerr_user_id: int, media_type: str, tmdb_id: int,
                       seasons: list[int] | None = None) -> RequestOutcome:
        """File one request as `seerr_user_id`. Raises ValueError, before anything is sent, unless the user id is a
        positive int and the title is well formed. Never retried; every answer maps to a `RequestOutcome`."""
        uid = _user_id(seerr_user_id)
        if media_type not in ("movie", "tv") or not isinstance(tmdb_id, int) or isinstance(tmdb_id, bool) or tmdb_id <= 0:
            raise ValueError("bad title")
        body: dict[str, Any] = {"mediaType": media_type, "mediaId": tmdb_id, "is4k": False}
        if media_type == "tv":
            if not seasons or not all(isinstance(s, int) and not isinstance(s, bool) and s > 0 for s in seasons):
                raise ValueError("a show request needs an explicit list of seasons")
            body["seasons"] = sorted(set(seasons))
        elif seasons:
            raise ValueError("a movie request has no seasons")
        try:
            r = self.http.post("/api/v1/request", json=body, headers={"X-Api-User": str(uid)})
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return RequestOutcome("failed", "unreachable")          # nothing was sent
        except httpx.HTTPError:
            return RequestOutcome("unknown", "timeout")             # sent, or we can't tell: it may exist
        return _outcome(r, uid)


def _epoch(v: Any) -> float | None:
    if not isinstance(v, str):
        return None
    try:
        import datetime as _dt
        d = _dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=_dt.timezone.utc)).timestamp()   # Seerr stores UTC
    except ValueError:
        return None


def _reduce_media(body: dict) -> dict:
    mi = body.get("mediaInfo") if isinstance(body.get("mediaInfo"), dict) else None
    out: dict[str, Any] = {"id": body.get("id"),
                           "seasons": [{k: s.get(k) for k in ("seasonNumber", "episodeCount", "airDate")}
                                       for s in body.get("seasons") or [] if isinstance(s, dict)],
                           "mediaInfo": None}
    if mi is not None:
        def season(s: Any) -> dict | None:
            return {"seasonNumber": s.get("seasonNumber"), "status": s.get("status")} if isinstance(s, dict) else None
        out["mediaInfo"] = {
            "status": mi.get("status"), "ratingKey": mi.get("ratingKey"),
            "seasons": [x for x in map(season, mi.get("seasons") or []) if x],
            "requests": [{"status": r.get("status"), "is4k": r.get("is4k"),
                          "seasons": [x for x in map(season, r.get("seasons") or []) if x]}
                         for r in mi.get("requests") or [] if isinstance(r, dict)]}
    return out


def _user_id(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
        raise ValueError("a Seerr user id must be a positive int")
    return v


def _outcome(r: httpx.Response, uid: int) -> RequestOutcome:
    s = r.status_code
    if s == 201:
        try:
            body = r.json()
        except ValueError:
            return RequestOutcome("unknown", "unreadable", status=s)    # created, but we can't read how
        if not isinstance(body, dict):
            return RequestOutcome("unknown", "unreadable", status=s)
        rid = body.get("id") if isinstance(body.get("id"), int) and not isinstance(body.get("id"), bool) else None
        by = body.get("requestedBy")
        if not isinstance(by, dict) or by.get("id") != uid:
            return RequestOutcome("failed", "wrong_user", rid, s)       # it exists, as someone else: the owner is told
        if body.get("status") == REQUEST_APPROVED:
            return RequestOutcome("filed_approved", None, rid, s)
        return RequestOutcome("filed_pending", None, rid, s)        # pending, or anything else: never "on its way"
    if s == 202:
        return RequestOutcome("skipped", "nothing_left", status=s)
    if s == 409:
        return RequestOutcome("skipped", "already_requested", status=s)
    if s == 401:
        return RequestOutcome("failed", "user_unusable", status=s)
    if s == 403:
        return RequestOutcome("refused", _refusal(r), status=s)
    if s == 504:
        return RequestOutcome("unknown", "timeout", status=s)           # a proxy gave up: it may have been filed
    if s >= 500:
        return RequestOutcome("failed", "server_error", status=s)
    if r.is_redirect:
        return RequestOutcome("failed", "rejected", status=s)           # not followed: nothing was processed
    return RequestOutcome("failed", "rejected", status=s)


def _refusal(r: httpx.Response) -> str:
    try:
        msg = str((r.json() or {}).get("message") or "").lower()
    except (ValueError, AttributeError):
        msg = ""
    if "quota" in msg:
        return "quota"
    if "blocklist" in msg or "blacklist" in msg:
        return "blocked"
    if "permission" in msg:
        return "permission"
    return "refused"
