"""discord-ask follow-up (plan §2.10, minus K8, which is deferred): requests whose outcome isn't known.

A request that timed out after it was sent (`unknown`), or whose outcome couldn't be written (`filing` for more than
FILING_STALE_S), may exist in Seerr. `reconcile` looks for it among the asker's own Seerr requests (Seerr reads
only, filtered by the asker's Seerr user): a request for the same title, created at or after the attempt (CLOCK_SKEW_S
allowed), covering the seasons sent, and not already recorded on another row. Found → `filed_approved` /
`filed_pending`, `refused` (declined) or `failed` (failed in Seerr) with its id; not found after UNKNOWN_GIVE_UP_S →
`failed` (`unconfirmed`). An older request for the same title (seasons requested months ago, a movie deleted and
re-requested) never matches. Rows older than WINDOW_DAYS are left alone. `finish_request`'s guard means a row reconciled once is never overwritten. Logs carry counts only.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from . import store as st

log = logging.getLogger(__name__)

FILING_STALE_S = 600
UNKNOWN_GIVE_UP_S = 24 * 3600
CLOCK_SKEW_S = 120
WINDOW_DAYS = 120


@dataclass
class Reconciled:
    checked: int = 0
    filed: int = 0
    failed: int = 0
    unreadable: int = 0


def reconcile(db: Any, store: Any, seerr: Any, now: float | None = None) -> Reconciled:
    now = time.time() if now is None else now
    rows = db.conn.execute(
        "SELECT id, at, seerr_user_id, media_type, tmdb_id, seasons, outcome FROM ask_request"
        " WHERE at > ? AND (outcome = 'unknown' OR (outcome = 'filing' AND at < ?)) ORDER BY id",
        (now - WINDOW_DAYS * 86400, now - FILING_STALE_S)).fetchall()
    rep = Reconciled()
    seen: dict[int, list[dict] | None] = {}
    used = {r[0] for r in db.conn.execute("SELECT seerr_request_id FROM ask_request WHERE seerr_request_id IS NOT NULL")}
    for r in rows:
        rep.checked += 1
        uid = r["seerr_user_id"]
        if uid not in seen:
            try:
                seen[uid] = seerr.user_requests(uid, take=50)
            except Exception as e:                     # noqa: BLE001 - Seerr down: try again next pass
                log.warning("ask follow-up: Seerr requests unreadable (%s)", type(e).__name__)
                seen[uid] = None
        reqs = seen[uid]
        if reqs is None:
            rep.unreadable += 1
            continue
        same = [q for q in reqs if q["media_type"] == r["media_type"] and q["tmdb_id"] == r["tmdb_id"]]
        if same and all(q.get("created_at") is None for q in same):
            rep.unreadable += 1                        # Seerr's dates unreadable: stall, never give up on a guess
            continue
        sent = set(json.loads(r["seasons"])) if r["seasons"] else set()
        match = next((q for q in reqs if q["media_type"] == r["media_type"] and q["tmdb_id"] == r["tmdb_id"]
                      and q.get("id") not in used and q.get("created_at") is not None
                      and q["created_at"] >= r["at"] - CLOCK_SKEW_S and sent <= set(q.get("seasons") or [])), None)
        if match is not None:
            used.add(match.get("id"))
            status = match.get("status")
            # Seerr's request statuses: 1 pending, 2 approved, 3 declined, 4 failed, 5 completed
            outcome, reason = {2: ("filed_approved", None), 5: ("filed_approved", None), 3: ("refused", "refused"),
                               4: ("failed", "seerr_failed")}.get(status, ("filed_pending", None))
            store.write_now(lambda c, rid=r["id"], o=outcome, why=reason, sid=match.get("id"):
                            st.finish_request(c, rid, o, why, sid if isinstance(sid, int) else None), 5000)
            rep.filed += 1
        elif now - r["at"] > UNKNOWN_GIVE_UP_S:
            store.write_now(lambda c, rid=r["id"]: st.finish_request(c, rid, "failed", "unconfirmed"), 5000)
            rep.failed += 1
    if rep.checked:
        log.info("ask follow-up: %d checked, %d found in Seerr, %d given up, %d unreadable",
                 rep.checked, rep.filed, rep.failed, rep.unreadable)
    return rep
