"""Console: the why page's written explanation (pick-explainer T10, plan §2.6).

The why page renders instantly from `explain()`, the TMDB cache and the stored explanation row (E4.1): stored,
current text is in the first response. When nothing is current, the area is a fragment that POSTs `…/write` on
load (queueing a unit; nothing waits on the model) and then polls `GET …/explanation` every 3 s for at most 75 s.
GETs never queue anything; their only write is `first_shown_at` / `about_shown_at` (best-effort, 1 s busy).

Routes, for live picks (`/picks/{rec_id}/explanation…`) and for dry-run and preview picks
(`/runs/{run}/why/{mt}/{tmdb}/explanation…`):
- `GET …/explanation`: the fragment's current state (`?t=` = when polling started);
- `POST …/explanation/write`: on load: queue a unit if there's no current explanation (`open_pick`);
- `POST …/explanation/again`: Try again: a rewrite when the shown explanation is current (a withheld one), else
  a fresh unit (an on-demand request bypasses the 10-minute hold after a model failure);
- `POST …/explanation/rewrite`: Rewrite (T11 limits how often).
Only picks of their run get an explanation (`is_pick`); anything else is a 404 (an error fragment, which the
page's htmx config swaps in). With the explainer off there's no explanation area and these routes are 404 (the
why page's order changed for everyone: the template reason now sits under "What viewers see", E3.3).

Viewers: the model's paragraph is shown as written; the viewer sentences (code's, `render.viewer_lines`) are a
separate line under it, headed "From the viewing records" (it holds "finished" and "started or requested"
sentences alike, so the heading claims neither; plan §8 option A).

Never a broken page (G2): any error building the area leaves the why page as it is without the explainer, and
a fragment route answers with an error fragment, never a 500. When to queue on opening is the service's one
rule (`ExplainService.opening`). A stored text is re-rendered from its template and the facts it was written
from; if that no longer reproduces the checked text (`why_text`, e.g. render.py's wording changed), it's shown
as written from older facts and replaced.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import sqlite3
from typing import Any

from fastapi import HTTPException, Path, Request
from fastapi.responses import HTMLResponse

from ..db import DB
from ..explain import explain
from ..explainer import render, store
from ..explainer.facts import based_on, build_facts
from ..explainer.labels import UNKNOWN as UNKNOWN_LABEL
from ..explainer.service import OUR_SIDE
from ..feedback.schedule import TZ
from ..feedback.store import is_busy
from .views_picks import MAX_ID

log = logging.getLogger(__name__)

POLL_S = 75                                         # the page stops polling after this (the unit carries on)
SHOWN_BUSY_MS = 1000
WITHHELD = "An explanation was written but withheld: it mentioned something not in the records."
UNAVAILABLE = "Explanation unavailable: the model didn't answer. The facts below are the full record."
ABOUT_HEADING = "About the film: the model's own description, not checked against the records"


def _day(ts: float | None) -> str:
    return dt.datetime.fromtimestamp(ts, TZ).strftime("%-d %b %Y") if ts else "date not recorded"


def _label(label: str | None, at: float | None, basis: str) -> str:
    return f"Written by home-ai · {label or UNKNOWN_LABEL} · {_day(at)} · {basis}"


def _loads(v: Any) -> Any:
    if v is None or not isinstance(v, str):
        return v
    try:
        return json.loads(v)
    except ValueError:
        return None


def _why_part(row: dict[str, Any], stale: bool) -> dict[str, Any] | None:
    """The stored why part, rendered from the template and the facts it was written from (`based_on`)."""
    template, payload = _loads(row["why_template"]), _loads(row["based_on"])
    if row["why_status"] != "ok" or not isinstance(template, dict) or not isinstance(payload, dict) \
            or not (isinstance(template.get("main"), str) and template["main"].strip()):
        return None
    try:
        segs = render.render_why(template, payload)
        viewers = render.viewer_lines(payload)
        basis = based_on(payload)
    except (KeyError, TypeError, ValueError, AttributeError):   # an older payload shape: show the facts instead
        log.warning("explainer: stored explanation %s can't be rendered", row.get("id"))
        return None
    model = segs[:len(segs) - len(viewers)] if viewers else segs
    drifted = row.get("why_text") is not None and render.plain(segs) != row["why_text"]
    return {"segments": model, "viewers": viewers[1:] if viewers and viewers[0] == ("code", " ") else viewers,
            "label": _label(row.get("why_label"), row["created_at"], "from the recorded facts"),
            "stale": stale or drifted, "drifted": drifted, "based_on": basis}


def _about_part(row: dict[str, Any], on: bool) -> dict[str, Any] | None:
    if not on or row["about_status"] not in ("ok", "unknown_film") or not row["about_text"]:
        return None
    return {"text": row["about_text"],
            "label": _label(row.get("about_label"), row["created_at"], "from the model's general knowledge")}


def explanation_context(db: DB, svc: Any, x: dict[str, Any], *, base: str, now: float, t0: float | None = None,
                        just_queued: bool = False) -> dict[str, Any] | None:
    """The explanation area's state for one pick (None: no area: the explainer is off or it isn't a pick)."""
    if svc is None:
        return None
    key = (x["run_id"], x["media_type"], x["tmdb_id"])
    if not svc.is_pick(*key):
        return None
    facts = build_facts(db, x)
    s = svc.shown(*key, facts["facts_hash"])
    row, why_row, job = s["row"], s["why_row"], s["job"]
    e: dict[str, Any] = {"base": base, "state": None, "why": None, "about": None, "poll": False, "write": False,
                         "t0": t0 or now, "ahead": 0, "limit": svc.cfg.explain.daily_limit, "can_rewrite": False}
    if why_row is not None:
        e["why"] = _why_part(why_row, s["why_stale"])
        if why_row["why_status"] == "withheld":
            e["state"] = "withheld"
    if row is not None:
        e["about"] = _about_part(row, svc.about_on())
        e["ids"] = {"row": row["id"], "why_row": why_row["id"] if why_row else None}
        e["can_rewrite"] = True
    if row is not None and row["why_status"] != "ok" and why_row is not None and why_row["id"] != row["id"]:
        e["state"] = "rewrite_withheld"                 # the earlier text is shown; say the rewrite failed
    decision = svc.opening(s, now)
    if decision == "active":
        if now - e["t0"] > POLL_S:
            e["state"] = "slow"                         # stop polling; the unit finishes in the background
        else:
            e["state"], e["poll"], e["ahead"] = "writing", True, svc.ahead(*key)
    elif decision == "limit":
        e["state"] = "limit"
    elif decision == "held":
        e["state"] = "no_answer"
    elif decision == "skipped":
        e["state"] = "skipped"
    elif decision == "queue" and not just_queued:
        e["write"] = True                               # the fragment POSTs …/write on load (never a GET side effect)
        if job is not None and job.state == "no_answer" and job.detail in OUR_SIDE:
            e["state"] = e["state"] or "not_saved"
        e["state"] = e["state"] or "writing"
    e["marks"] = {"why": why_row is not None and e["why"] is not None and why_row.get("first_shown_at") is None,
                  "about": row is not None and e["about"] is not None and row.get("about_shown_at") is None}
    return e


def mark_shown(svc: Any, e: dict[str, Any] | None, now: float) -> None:
    """Best-effort: the first time a stored part is rendered (rates, X2b)."""
    if not e or not e.get("ids"):
        return
    parts = []
    if e["marks"].get("why"):                       # only parts not marked yet: no write lock on every view
        parts.append(("why", e["ids"]["why_row"]))
    if e["marks"].get("about"):
        parts.append(("about", e["ids"]["row"]))
    if not parts:
        return
    try:
        svc.store.write_now(lambda c: [store.mark_shown(c, i, now, (p,)) for p, i in parts], busy_ms=SHOWN_BUSY_MS)
    except sqlite3.OperationalError as err:
        if not is_busy(err):
            raise
        log.info("explainer: database busy; first-shown time not recorded this view")


def register(app, templates, db: DB, clock) -> None:

    def service(request: Request):
        svc = getattr(request.app.state, "explainer", None)
        if svc is None:
            raise HTTPException(404, "the explainer is off")
        return svc

    def from_rec(rec_id: int) -> tuple[dict[str, Any], str]:
        r = db.conn.execute("SELECT id FROM recommendation WHERE id = ?", (rec_id,)).fetchone()
        if r is None:
            raise HTTPException(404, "no such pick")
        return explain(db, rec_id=rec_id), f"/picks/{rec_id}"

    def from_run(run_id: int, media_type: str, tmdb_id: int) -> tuple[dict[str, Any], str]:
        if media_type not in ("movie", "tv"):
            raise HTTPException(404, "no such title")
        try:
            x = explain(db, run_id=run_id, media_type=media_type, tmdb_id=tmdb_id)
        except LookupError:
            raise HTTPException(404, "no such run") from None
        return x, f"/runs/{run_id}/why/{media_type}/{tmdb_id}"

    def error(request: Request, message: str, status: int = 200):
        return templates.TemplateResponse(request, "_explanation.html",
                                          {"e": {"state": "error", "message": message, "base": ""}}, status_code=status)

    def fragment(request: Request, svc, x, base, *, t0=None, just_queued=False):
        now = clock()
        if t0 is None or not math.isfinite(t0):
            t0 = None
        else:
            t0 = min(t0, now)                           # a future or odd ?t= can't keep it polling
        try:
            e = explanation_context(db, svc, x, base=base, now=now, t0=t0, just_queued=just_queued)
        except Exception:                               # never a 500: the facts below are still the full record
            log.exception("explainer: the explanation area failed for run %s %s %s", x["run_id"], x["media_type"],
                          x["tmdb_id"])
            return error(request, "The explanation can't be shown right now; the facts below are the full record.")
        if e is None:
            return error(request, "This title isn't a pick of its run, so it has no explanation.", 404)
        try:
            mark_shown(svc, e, now)
        except Exception:
            log.exception("explainer: first-shown time not recorded")
        return templates.TemplateResponse(request, "_explanation.html", {"e": e})

    def act(request: Request, x, base, action: str):
        svc = service(request)
        key = (x["run_id"], x["media_type"], x["tmdb_id"])
        if not svc.is_pick(*key):
            return error(request, "This title isn't a pick of its run, so it has no explanation.", 404)
        try:
            facts = build_facts(db, x)
        except Exception:                               # the same as the GET path: a fragment, never a 500
            log.exception("explainer: facts failed for run %s %s %s", *key)
            return error(request, "The explanation can't be written right now; the facts below are the full record.")
        if action == "write":
            svc.open_pick(*key, facts["facts_hash"])
        elif action == "again":
            s = svc.shown(*key, facts["facts_hash"])
            svc.request(*key, "rewrite" if s["row"] is not None and not s["stale"] else "on_demand")
        else:
            svc.request(*key, "rewrite")
        return fragment(request, svc, x, base, t0=clock(), just_queued=True)

    @app.get("/picks/{rec_id}/explanation", response_class=HTMLResponse)
    def rec_fragment(request: Request, rec_id: int = Path(ge=1, le=MAX_ID), t: float | None = None) -> Any:
        svc = service(request)
        x, base = from_rec(rec_id)
        return fragment(request, svc, x, base, t0=t)

    @app.get("/runs/{run_id}/why/{media_type}/{tmdb_id}/explanation", response_class=HTMLResponse)
    def run_fragment(request: Request, media_type: str, run_id: int = Path(ge=1, le=MAX_ID),
                     tmdb_id: int = Path(ge=1, le=MAX_ID), t: float | None = None) -> Any:
        svc = service(request)
        x, base = from_run(run_id, media_type, tmdb_id)
        return fragment(request, svc, x, base, t0=t)

    def routes(action: str):
        # built per action by a factory: a default argument would become a query parameter in FastAPI
        def rec_post(request: Request, rec_id: int = Path(ge=1, le=MAX_ID)) -> Any:
            x, base = from_rec(rec_id)
            return act(request, x, base, action)

        def run_post(request: Request, media_type: str, run_id: int = Path(ge=1, le=MAX_ID),
                     tmdb_id: int = Path(ge=1, le=MAX_ID)) -> Any:
            x, base = from_run(run_id, media_type, tmdb_id)
            return act(request, x, base, action)
        return rec_post, run_post

    for action in ("write", "again", "rewrite"):
        rec_post, run_post = routes(action)
        app.add_api_route(f"/picks/{{rec_id}}/explanation/{action}", rec_post, methods=["POST"],
                          response_class=HTMLResponse, name=f"explanation_{action}_rec")
        app.add_api_route(f"/runs/{{run_id}}/why/{{media_type}}/{{tmdb_id}}/explanation/{action}", run_post,
                          methods=["POST"], response_class=HTMLResponse, name=f"explanation_{action}_run")
