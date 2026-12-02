"""Console pages: owner rules (M3.3–M3.6, M1.10). The owner's write page for the engine's picks.

- `/rules`: the standing kids rule (built in: it can't be removed, M3.6), the rules in force with when
  they were saved, their note and which live runs they changed (M3.5), the history (removed and used-up
  rules stay listed), and the add form: a title chosen from TMDB search results (never free text) or a
  genre from the list (M3.4).
- `POST /rules/preview`: validates the proposed rule against the latest data (`rules.validate`, with the
  title's TMDB details fetched first) and shows the before/after (`preview.preview`) of the next run on
  the latest data. One preview at a time (a lock). Refusals and a TMDB outage are shown, never a 500.
- `POST /rules/save` saves it (`rules.add_rule` re-validates inside the write); `POST /rules/<id>/remove`
  removes one in one action (soft: it stays in the history).
Every POST passes the CSRF middleware; writes go through `FeedbackStore.write_now` with a short wait.
"""

from __future__ import annotations

import datetime as dt
import logging
import sqlite3
import threading
from typing import Any

from fastapi import Form, Path, Request
from fastapi.responses import RedirectResponse

from ..clients.base import ApiError
from ..db import DB
from ..feedback.schedule import TZ
from ..feedback.store import FeedbackStore, is_busy
from ..profile import GENRE_NAMES
from ..rules import (KIND_WORDS, LANE_WORDS, RuleRefused, active_rules, add_rule, affected_runs, all_rules,
                     context_from, normalise, remove_rule, validate)
from .views_picks import MAX_ID

log = logging.getLogger(__name__)

BUSY_MS = 2000
SEARCH_MAX_AGE_S = 86400                       # interactive search: a day-old answer at most (new titles show up)
PREVIEW_WAIT_S = 20
DONE = {"saved": "Saved. It takes effect at the next Monday run.", "removed": "Removed. It stays in the history below.",
        "not_found": "That rule isn't in force (already removed or used up).",
        "busy": "The database is busy (probably the Monday run): nothing was changed. Try again in a minute."}


def _day(ts: float | None) -> str:
    return dt.datetime.fromtimestamp(ts, TZ).strftime("%a %d %b %Y") if ts else ""


def _target(r) -> str:
    if r.kind == "seed_genre":
        return r.genre or f"genre {r.genre_id}"
    kind = "movie" if r.media_type == "movie" else "show"
    return f"{r.title} ({kind})"


def rules_context(db: DB, *, q: str = "", media_type: str = "movie", kind: str = "block", results=None,
                  search_error: str | None = None) -> dict[str, Any]:
    rows = []
    for r in all_rules(db.conn):
        runs = affected_runs(db.conn, r.id)
        rows.append({"id": r.id, "kind": KIND_WORDS[r.kind], "target": _target(r),
                     "lane": LANE_WORDS.get(r.lane, "") if r.lane else "", "note": r.note or "",
                     "saved": _day(r.created_at), "active": r.active,
                     "ended": ("removed " + _day(r.removed_at)) if r.removed_at else
                              (f"used up by run {r.consumed_run_id}" if r.consumed_run_id else ""),
                     "affected": [{"run_id": a["run_id"], "when": _day(a["started_at"])} for a in runs[:5]],
                     "affected_n": len(runs)})
    return {"active": [r for r in rows if r["active"]], "history": [r for r in rows if not r["active"]],
            "genres": sorted(GENRE_NAMES.items(), key=lambda kv: kv[1]), "kinds": KIND_WORDS,
            "q": q, "media_type": media_type, "kind": kind, "results": results or [], "search_error": search_error}


def _int(v: str | None) -> int | None:
    """A form field as an int, or None: ASCII digits only, at most 19 (never a 500 on junk, T23 checklist)."""
    v = (v or "").strip()
    return int(v) if v.isascii() and v.isdecimal() and len(v) <= 19 else None


def _proposal(kind: str, media_type: str, tmdb_id: str, genre_id: str, lane: str, note: str) -> dict[str, Any]:
    """Form fields as `rules.validate` takes them: empty fields are None, ids are ints (T28 review)."""
    out: dict[str, Any] = {"kind": kind, "note": note or None}
    if kind == "seed_genre":
        out["genre_id"] = _int(genre_id) if _int(genre_id) is not None else genre_id or None
    else:
        out["media_type"] = media_type or None
        out["tmdb_id"] = _int(tmdb_id) if _int(tmdb_id) is not None else tmdb_id or None
        if kind == "pin":
            out["lane"] = lane or None
    return out


def register(app, templates, db: DB, cfg) -> None:
    lock = threading.Lock()

    def store(request: Request) -> FeedbackStore:
        return getattr(request.app.state, "store", None) or FeedbackStore(db)

    def tmdb(request: Request):
        return getattr(request.app.state, "tmdb", None)

    def details(request: Request, new: dict) -> dict | None:
        """TMDB details for a title rule whose shape is already valid; nothing is fetched for a malformed or
        tampered form (rules.validate then refuses it with the reason)."""
        if tmdb(request) is None:
            return None
        try:
            r = normalise(new)
        except RuleRefused:
            return None
        if r["tmdb_id"] is None:
            return None
        try:
            return tmdb(request).details(r["media_type"], r["tmdb_id"])
        except ApiError as e:
            log.warning("rules: TMDB details failed: status %s", e.status)
            raise

    def page(request: Request, ctx: dict, done: str | None = None):
        ctx["done"] = DONE.get(done) if done else None
        return templates.TemplateResponse(request, "rules.html", ctx)

    @app.get("/rules")
    def rules_page(request: Request, q: str = "", media_type: str = "movie", kind: str = "block", done: str = "") -> Any:
        q, results, err = q.strip()[:100], [], None
        media_type = media_type if media_type in ("movie", "tv") else "movie"
        kind = kind if kind in KIND_WORDS else "block"
        if q and kind != "seed_genre":
            client = tmdb(request)
            if client is None:
                err = "TMDB search isn't available in this console."
            else:
                try:                          # a sync route: runs in a worker thread
                    found = client.search(media_type, q, max_age_s=SEARCH_MAX_AGE_S)
                    results = [{"tmdb_id": r["id"], "title": r.get("title") or r.get("name") or "?",
                                "year": (r.get("release_date") or r.get("first_air_date") or "")[:4]}
                               for r in found[:12] if isinstance(r.get("id"), int)]
                except ApiError as e:
                    log.warning("rules: TMDB search failed: status %s", e.status)
                    err = "TMDB is unreachable right now; try again."
        return page(request, rules_context(db, q=q, media_type=media_type, kind=kind, results=results,
                                           search_error=err), done)

    @app.post("/rules/preview")
    def rules_preview(request: Request, kind: str = Form(...), media_type: str = Form(""), tmdb_id: str = Form(""),
                      genre_id: str = Form(""), lane: str = Form(""), note: str = Form("")) -> Any:
        from ..preview import preview
        new = _proposal(kind, media_type, tmdb_id, genre_id, lane, note)
        ctx: dict[str, Any] = {"form": {"kind": kind, "media_type": media_type, "tmdb_id": tmdb_id,
                                        "genre_id": genre_id, "lane": lane, "note": note},
                               "error": None, "rule": None, "pv": None}
        try:
            d = details(request, new)
            r = validate(new, active_rules(db.conn), context_from(db, cfg), d)
        except ApiError:
            ctx["error"] = "TMDB is unreachable right now, so the title can't be checked; try again."
            return templates.TemplateResponse(request, "rules_preview.html", ctx)
        except RuleRefused as e:
            ctx["error"] = f"This rule can't be saved: {e}."
            return templates.TemplateResponse(request, "rules_preview.html", ctx)
        ctx["rule"] = {"kind": KIND_WORDS[r["kind"]], "target": r.get("title") or GENRE_NAMES.get(r.get("genre_id"), ""),
                       "lane": LANE_WORDS.get(r.get("lane"), "") if r.get("lane") else ""}
        ctx["form"]["lane"] = r.get("lane") or ""
        if tmdb(request) is None:
            ctx["error_soft"] = "No preview: TMDB isn't available in this console. The rule is valid and can still be saved."
            return templates.TemplateResponse(request, "rules_preview.html", ctx)
        if not lock.acquire(timeout=PREVIEW_WAIT_S):
            ctx["error_soft"] = "Another preview is running; the rule is valid, but the before/after isn't shown. Try again."
            return templates.TemplateResponse(request, "rules_preview.html", ctx)
        try:
            ctx["pv"] = preview(db, cfg, tmdb(request), add=r)
        except LookupError as e:
            ctx["error_soft"] = f"No preview: {e}."
        except ApiError:
            ctx["error_soft"] = "No preview: TMDB is unreachable right now. The rule is valid and can still be saved."
        finally:
            lock.release()
        return templates.TemplateResponse(request, "rules_preview.html", ctx)

    @app.post("/rules/save")
    def rules_save(request: Request, kind: str = Form(...), media_type: str = Form(""), tmdb_id: str = Form(""),
                   genre_id: str = Form(""), lane: str = Form(""), note: str = Form("")) -> Any:
        import time
        new = _proposal(kind, media_type, tmdb_id, genre_id, lane, note)
        try:
            d = details(request, new)
            ctx = context_from(db, cfg)
            rid = store(request).write_now(lambda c: add_rule(c, new, ctx, time.time(), d), busy_ms=BUSY_MS)
            log.info("rules: owner saved rule %s (%s)", rid, new.get("kind"))   # audit trail: id and kind only
        except ApiError:
            return templates.TemplateResponse(request, "rules_preview.html", {
                "form": {}, "rule": None, "pv": None,
                "error": "TMDB is unreachable right now, so the title can't be checked; nothing was saved. Try again."})
        except RuleRefused as e:                  # something changed since the preview (another rule saved)
            return templates.TemplateResponse(request, "rules_preview.html", {
                "form": {}, "rule": None, "pv": None, "error": f"This rule can't be saved: {e}."})
        except sqlite3.OperationalError as e:
            if not is_busy(e):
                raise
            return RedirectResponse("/rules?done=busy", status_code=303)
        return RedirectResponse("/rules?done=saved", status_code=303)

    @app.post("/rules/{rule_id}/remove")
    def rules_remove(request: Request, rule_id: int = Path(ge=1, le=MAX_ID)) -> Any:
        import time
        try:
            ok = store(request).write_now(lambda c: remove_rule(c, rule_id, time.time()), busy_ms=BUSY_MS)
            if ok:
                log.info("rules: owner removed rule %s", rule_id)
        except sqlite3.OperationalError as e:
            if not is_busy(e):
                raise
            return RedirectResponse("/rules?done=busy", status_code=303)
        return RedirectResponse(f"/rules?done={'removed' if ok else 'not_found'}", status_code=303)
