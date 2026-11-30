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
