"""`/healthz` state: 200 when the console can serve, 503 with the reasons when it can't.

T2 checks that the DB answers. The Discord gateway, Tautulli poller and digest checks (plan §2.1,
G3) plug in here in T5. Without a bot token Discord is reported as "off", which is healthy.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ..db import DB
from ..feedback.store import FeedbackStore
from .supervisor import Supervisor


@dataclass
class Health:
    db: DB
    supervisor: Supervisor
    store: FeedbackStore | None = None
    discord_enabled: bool = False

    def _identity_problems(self) -> list[str]:
        try:
            row = self.db.conn.execute("SELECT value FROM kv WHERE key = 'identity_sync_last'").fetchone()
            last = json.loads(row[0]) if row else {}
        except Exception:  # noqa: BLE001 - the DB check above reports DB trouble
            return []
        out = []
        if last.get("held"):
            out.append(f"identity sync: {last['held']} links kept for users missing from Seerr (check Seerr)")
        if last.get("unreadable"):
            out.append(f"identity sync: {last['unreadable']} users' Seerr settings couldn't be read")
        return out

    def check(self) -> tuple[bool, dict[str, Any]]:
        problems: list[str] = []
        try:
            schema = self.db.conn.execute("PRAGMA user_version").fetchone()[0]
        except Exception as e:  # noqa: BLE001 - reported, not raised
            schema = None
            problems.append(f"db: {type(e).__name__}")
        if self.store is not None:
            problems += self.store.problems()
        problems += self._identity_problems()
        body = {
            "status": "ok" if not problems else "unhealthy",
            "problems": problems,
            "schema": schema,
            "discord": "on" if self.discord_enabled else "off",
            "loops": {n: s.as_dict() for n, s in self.supervisor.states().items()},
            "feedback_queue": ({"pending": self.store.pending(), "refused": self.store.refused,
                                "failed": self.store.failed} if self.store else None),
        }
        return not problems, body
