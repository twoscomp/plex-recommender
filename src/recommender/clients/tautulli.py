from __future__ import annotations

from .base import ApiError, BaseClient


class Tautulli(BaseClient):
    name = "tautulli"

    def __init__(self, url: str, api_key: str, **kw):
        super().__init__(url, params={"apikey": api_key}, timeout=120, **kw)

    def cmd(self, cmd: str, **params):
        body = self.get("/api/v2", cmd=cmd, **params)["response"]
        if body.get("result") != "success":
            raise ApiError(f"tautulli {cmd}: {body.get('message')}")
        return body["data"]

    def history(self, section_id: str, after: str) -> list[dict]:
        """All plays in a library section since `after` (YYYY-MM-DD), oldest-agnostic, ungrouped."""
        rows, start, page = [], 0, 5000
        while True:
            data = self.cmd("get_history", section_id=section_id, after=after, grouping=0,
                            length=page, start=start, order_column="date", order_dir="desc")
            rows += data["data"]
            start += page
            if start >= data["recordsFiltered"]:
                return rows

    def recent_history(self, section_id: str, after: str, page: int = 1000) -> list[dict]:
        """Plays in one section (ungrouped) started on or after `after` (YYYY-MM-DD), newest first.
        Rows carry `row_id` (increasing as sessions are written), `stopped`, `user_id` and
        `watched_status` (1 = past Tautulli's watched threshold, as the Activity Feed uses).
        Sessions still in progress are excluded (`include_activity=0`)."""
        rows, start = [], 0
        while True:
            data = self.cmd("get_history", section_id=section_id, after=after, grouping=0, include_activity=0,
                            length=page, start=start, order_column="date", order_dir="desc")
            rows += data["data"]
            start += page
            if start >= data["recordsFiltered"] or not data["data"]:
                return rows

    def history_before(self, section_id: str, before: str, page: int = 5000) -> list[dict]:
        """Plays in one section (ungrouped, no in-progress sessions) started before `before` (YYYY-MM-DD):
        the part of Tautulli's history older than the engine's window (resurface: "has anyone started it")."""
        rows, start = [], 0
        while True:
            data = self.cmd("get_history", section_id=section_id, before=before, grouping=0, include_activity=0,
                            length=page, start=start, order_column="date", order_dir="desc")
            rows += data["data"]
            start += page
            if start >= data["recordsFiltered"] or not data["data"]:
                return rows

    def show_history(self, user_id: int, grandparent_rating_key: str, page: int = 1000) -> list[dict]:
        """Every ended session (partial ones included: check `watched_status`) of one show by one Plex
        account, ungrouped, newest first. Used once per (person, show) pair the first time the console
        sees it (tv-feedback). Rows are re-checked against the filter, so a Tautulli that ignored it can't
        attribute someone's whole history to one show."""
        rows, start = [], 0
        key, uid = str(grandparent_rating_key), int(user_id)
        while True:
            data = self.cmd("get_history", user_id=int(user_id), grandparent_rating_key=str(grandparent_rating_key),
                            grouping=0, include_activity=0, length=page, start=start,
                            order_column="date", order_dir="desc")
            rows += data["data"]
            start += page
            if start >= data["recordsFiltered"] or not data["data"]:
                return [r for r in rows if str(r.get("grandparent_rating_key")) == key
                        and str(r.get("user_id")) == str(uid)]
