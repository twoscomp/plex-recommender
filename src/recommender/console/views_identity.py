"""Console page: who each Plex account is on Discord (M4.2, M4.3, M4.5, M5.6). The owner's only write page.

- The list: every identity row plus every viewer active in the latest snapshot (365 days), so viewers
  who never used Seerr can be linked too. Names follow `lineage.display_names`; the Plex account name
  is shown beside a friendly name, because that's what a DM names. Discord IDs are shown masked
  (last 4 digits) and never logged; the only full ID is a search result's Link form value.
- Needs your attention: rows with a flag ("Not me" from a DM, or a Seerr sync problem), and links whose
  Discord user's DMs are off because of a "Not me" (e.g. Seerr linked them again after a release).
- Link: the owner searches the twosclub server's members (REST prefix search: no privileged intent),
  and picks one. One Discord user per Plex account and the reverse (M4.4): a Discord user already
  linked elsewhere must be unlinked there first. A manual link or unlink sets `manual_lock`, so the
  hourly Seerr sync never undoes it (M4.3), and clears the row's flags (the owner has decided).
  Linking a Discord user whose DMs were stopped by "Not me" lifts that opt-out and records a 'relink'
  dm_event: "Not me" meant "wrong link", and dm.py treats every DM before a relink as never sent, so
  the next DM is a first contact again, with "Not me" on it (plan §2.2, M5.6), also for the same pair.
  A member already linked to this account is shown as such, never with a Link button. A "Stop" is never
  lifted by the owner. A busy DB (the engine's Monday lifecycle) shows a notice; nothing is half-written.
- "Let Seerr manage it again" clears the lock on an account the owner unlinked by hand.
Writes go through `FeedbackStore.write_now` (one short transaction); every POST passes the CSRF middleware.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import sqlite3
from typing import Any, Callable

from fastapi import Form, HTTPException, Path, Query, Request
from fastapi.responses import RedirectResponse

from ..clients.base import ApiError
from ..db import DB
from ..feedback.identity import DISCORD_ID, SEERR_FLAG, active_viewers, coverage
from ..feedback.schedule import TZ
from ..feedback.store import FeedbackStore, is_busy, kv_get, record_dm_event
from ..lineage import display_names
from .views_picks import MAX_ID

log = logging.getLogger(__name__)

NOT_ME = "not_me"
DONE = {"linked": "Linked.", "unlinked": "Unlinked; Seerr won't link this account again until you allow it.",
        "released": "Seerr manages this account again (from its next hourly sync).",
        "taken": "That Discord member is linked to another account: unlink them there first.",
        "unknown_member": "That isn't a Discord member ID.", "not_unlinked": "Only an account unlinked by hand can go back to Seerr.",
        "busy": "The database is busy (probably the Monday run): nothing was changed. Try again in a minute."}


def _mask(did: str | None) -> str | None:
    return f"…{did[-4:]}" if did else None


def _flag_text(flag: str) -> str:
    if flag == NOT_ME:
        return "Said “Not me” to a DM: this link was probably wrong"
    return flag.removeprefix(SEERR_FLAG).strip() if flag.startswith(SEERR_FLAG) else flag


def identity_context(db: DB, *, search_for: int | None = None, q: str = "",
                     member_search: Callable[[str], list[dict[str, Any]]] | None = None) -> dict[str, Any]:
    names = display_names(db)
    got = active_viewers(db)
    active = got[1] if got else {}
    optouts = {r[0]: r[1] for r in db.conn.execute("SELECT discord_user_id, reason FROM discord_optout")}
    ids = {r["plex_user_id"]: dict(r) for r in db.conn.execute("SELECT * FROM identity")}
    holder = {r["discord_user_id"]: pid for pid, r in ids.items() if r["discord_user_id"]}
    rows = []
    for pid in set(ids) | set(active):
        r = ids.get(pid, {})
        did = r.get("discord_user_id")
        account = r.get("plex_name") or active.get(pid, {}).get("account") or ""
        if did:
            status = "linked by hand" if r.get("source") != "seerr" else "linked from Seerr"
        elif r.get("manual_lock"):
            status = "unlinked by hand"
        else:
            status = "not linked"
        flags = [_flag_text(f) for f in (r.get("flagged") or "").split(" | ") if f]
        if did and optouts.get(did) == "not_me" and NOT_ME not in (r.get("flagged") or "").split(" | "):
            flags.append("DMs are off because this Discord user said \u201cNot me\u201d: check this link")
        rows.append({"plex_user_id": pid, "name": names.get(pid, account or f"Plex account {pid}"), "account": account,
                     "plays": active.get(pid, {}).get("plays", 0), "active": pid in active, "status": status,
                     "discord": _mask(did), "optout": optouts.get(did) if did else None,
                     "flags": flags, "manual_lock": bool(r.get("manual_lock"))})
    rows.sort(key=lambda r: (not r["flags"], r["status"].startswith("linked"), -r["plays"], r["name"].lower()))
    results, search_error = [], None
    if search_for is not None and q.strip():
        if member_search is None:
            search_error = "Member search needs the bot token and discord.guild_id in the console's config."
        else:
            try:
                found = member_search(q)
                results = [{**m, "masked": _mask(m["id"]), "this_one": holder.get(m["id"]) == search_for,
                            "taken_by": _holder_name(holder.get(m["id"]), search_for, names, ids)} for m in found]
            except ApiError as e:                 # the message can carry the URL: only the status is shown
                log.warning("member search failed: status %s", e.status)
                search_error = f"Discord search failed (status {e.status or 'unknown'}); try again."
                results = []
            except Exception as e:  # noqa: BLE001 - an unexpected answer: no detail on the page
                log.warning("member search failed: %s", type(e).__name__)
                search_error = "Discord search gave an unexpected answer; try again."
                results = []
    try:
        last = json.loads(kv_get(db.conn, "identity_sync_last") or "null")
    except ValueError:
        last = None
    if isinstance(last, dict) and last.get("at"):
        last = {**last, "when": dt.datetime.fromtimestamp(last["at"], TZ).strftime("%a %d %b %Y %H:%M Chicago time")}
    return {"rows": rows, "attention": [r for r in rows if r["flags"]], "coverage": coverage(db), "sync": last,
            "search_for": search_for, "q": q, "results": results, "search_error": search_error,
            "search_on": member_search is not None}


def _holder_name(other: int | None, search_for: int, names: dict[int, str], ids: dict[int, dict]) -> str | None:
    if other is None or other == search_for:
        return None
    return names.get(other) or ids[other]["plex_name"] or f"Plex account {other}"


# --- writes (each one `write_now` transaction) ---------------------------------------------------

def _owner_flags(flagged: str | None) -> str | None:
    """The owner has decided: drop "Not me" and the sync's flags (the sync re-adds a problem that persists)."""
    keep = [f for f in (flagged or "").split(" | ") if f and f != NOT_ME and not f.startswith(SEERR_FLAG)]
    return " | ".join(keep) or None


def link(conn, *, plex_user_id: int, account: str, discord_user_id: str, now: float) -> str:
    other = conn.execute("SELECT plex_user_id FROM identity WHERE discord_user_id = ? AND plex_user_id != ?",
                         (discord_user_id, plex_user_id)).fetchone()
    if other is not None:
        return "taken"
    row = conn.execute("SELECT flagged FROM identity WHERE plex_user_id = ?", (plex_user_id,)).fetchone()
    flags = _owner_flags(row[0]) if row else None
    conn.execute(
        "INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source, manual_lock, flagged, updated_at)"
        " VALUES (?, ?, ?, 'manual', 1, ?, ?) ON CONFLICT (plex_user_id) DO UPDATE SET"
        " discord_user_id = excluded.discord_user_id, source = 'manual', manual_lock = 1, flagged = excluded.flagged,"
        " updated_at = excluded.updated_at", (plex_user_id, account or None, discord_user_id, flags, now))
    if conn.execute("DELETE FROM discord_optout WHERE discord_user_id = ? AND reason = 'not_me'",
                    (discord_user_id,)).rowcount:
        record_dm_event(conn, discord_user_id=discord_user_id, plex_user_id=plex_user_id, prompt_id=None,
                        kind="relink", at=now)
    return "linked"


def unlink(conn, *, plex_user_id: int, account: str, now: float) -> str:
    row = conn.execute("SELECT flagged FROM identity WHERE plex_user_id = ?", (plex_user_id,)).fetchone()
    flags = _owner_flags(row[0]) if row else None
    conn.execute(
        "INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source, manual_lock, flagged, updated_at)"
        " VALUES (?, ?, NULL, 'manual', 1, ?, ?) ON CONFLICT (plex_user_id) DO UPDATE SET discord_user_id = NULL,"
        " source = 'manual', manual_lock = 1, flagged = excluded.flagged, updated_at = excluded.updated_at",
        (plex_user_id, account or None, flags, now))
    return "unlinked"


def release(conn, *, plex_user_id: int, now: float) -> str:
    n = conn.execute("UPDATE identity SET manual_lock = 0, source = NULL, updated_at = ? WHERE plex_user_id = ?"
                     " AND manual_lock = 1 AND discord_user_id IS NULL", (now, plex_user_id)).rowcount
    return "released" if n else "not_unlinked"


def register(app, templates, db: DB, clock) -> None:
    def store(request: Request) -> FeedbackStore:
        return getattr(request.app.state, "store", None) or FeedbackStore(db)

    def known(pid: int) -> str:
        """The account's name for a new row; 404 for an account that's neither mapped nor active."""
        r = db.conn.execute("SELECT plex_name FROM identity WHERE plex_user_id = ?", (pid,)).fetchone()
        if r is not None:
            return r[0] or ""
        got = active_viewers(db)
        if got and pid in got[1]:
            return got[1][pid]["account"]
        raise HTTPException(404, "no such Plex account")

    def back(code: str, pid: int) -> RedirectResponse:
        return RedirectResponse(f"/identity?done={code}#p{pid}", status_code=303)

    def write(request: Request, fn, pid: int) -> RedirectResponse:
        try:
            return back(store(request).write_now(fn), pid)
        except sqlite3.OperationalError as e:      # busy after the 30 s wait: rolled back, nothing written
            if not is_busy(e):
                raise
            log.warning("identity change not saved: %s", type(e).__name__)
            return back("busy", pid)

    @app.get("/identity")
    def identity_page(request: Request, search_for: int | None = Query(None, ge=1, le=MAX_ID), q: str = "",
                      done: str = "") -> Any:
        # a sync route: FastAPI runs it in a worker thread, so the Discord search (retries=0) can't block the loop
        ctx = identity_context(db, search_for=search_for, q=q[:100],
                               member_search=getattr(request.app.state, "member_search", None))
        ctx["done"] = DONE.get(done)
        return templates.TemplateResponse(request, "identity.html", ctx)

    @app.post("/identity/{plex_user_id}/link")
    def link_route(request: Request, plex_user_id: int = Path(ge=1, le=MAX_ID),
                   discord_user_id: str = Form(...)) -> Any:
        if not DISCORD_ID.fullmatch(discord_user_id):
            return back("unknown_member", plex_user_id)
        account = known(plex_user_id)
        return write(request, lambda c: link(c, plex_user_id=plex_user_id, account=account,
                                             discord_user_id=discord_user_id, now=clock()), plex_user_id)

    @app.post("/identity/{plex_user_id}/unlink")
    def unlink_route(request: Request, plex_user_id: int = Path(ge=1, le=MAX_ID)) -> Any:
        account = known(plex_user_id)
        return write(request, lambda c: unlink(c, plex_user_id=plex_user_id, account=account, now=clock()),
                     plex_user_id)

    @app.post("/identity/{plex_user_id}/release")
    def release_route(request: Request, plex_user_id: int = Path(ge=1, le=MAX_ID)) -> Any:
        known(plex_user_id)
        return write(request, lambda c: release(c, plex_user_id=plex_user_id, now=clock()), plex_user_id)
