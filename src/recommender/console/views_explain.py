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
- `POST …/explanation/rewrite`: Rewrite (a unit like any other: the daily limit applies, one per pick at a time).

T11 (plan §2.7): `POST /explanations/{id}/flag` (part, optional one-line note ≤ 500 chars; the why flag goes on
the row whose why text is shown, the About flag on the latest row), `POST /explanations/about` (the switch),
`POST /explanations/write-missing` (the backfill button) and `GET /explanations` (usage, follow-ups, X1, X2,
X2b). These write only the v6 tables and `kv.explain_about` (E6.3).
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

from fastapi import Form, HTTPException, Path, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ..db import DB
from ..explain import explain
from ..explainer import render, store
from ..explainer.facts import UNTITLED, based_on, build_facts
from ..swap import swapped_sql
from ..explainer.labels import UNKNOWN as UNKNOWN_LABEL
from ..explainer.service import OUR_SIDE
from ..feedback.schedule import TZ
from ..feedback.store import is_busy
from .views_picks import MAX_ID

log = logging.getLogger(__name__)

POLL_S = 75                                         # the page stops polling after this (the unit carries on)
NOTE_MAX = 500
RATES_DAYS = 28                                     # X2 / X2b over the last four weeks
X1_HOURS = 2
X2B_WARN = 0.2                                      # above 1 in 5 About parts flagged: consider turning About off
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
    payload = _loads(row.get("based_on"))
    seeds = isinstance(payload, dict) and any(isinstance(s, dict) and s.get("title") not in (None, "", UNTITLED)
                                              for s in payload.get("seeds") or [])
    # v1 About rows had no overviews and no comparison; the fixed "no description" sentence compares nothing
    v2 = (row.get("prompt_version") or 0) >= 2 and row["about_status"] == "ok"
    basis = ("from TMDB's overviews and the model's general knowledge" if v2 else "from the model's general knowledge")
    web = payload.get("about_web") if isinstance(payload, dict) and row["about_status"] == "ok" else None
    sites = [s for s in (web or {}).get("sites") or [] if isinstance(s, str)] if isinstance(web, dict) else []
    if web:                                       # usage tuning 5: written from a web search
        basis = "from a web search" + (f" ({', '.join(sites)})" if sites else "") + " and TMDB's overviews"
    return {"text": row["about_text"], "compares": v2 and seeds, "web": bool(web),
            "label": _label(row.get("about_label"), row["created_at"], basis)}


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
    if row is not None and job is not None and job.origin == "rewrite" and not s["stale"] and e["state"] is None:
        if job.state == "no_answer":                    # say a Rewrite failed (and whose side); the old text stays
            e["state"] = "rewrite_not_saved" if job.detail in OUR_SIDE else "rewrite_failed"
        elif job.state == "limit" and job.detail == str(store.day_start(now)):
            e["state"], e["can_rewrite"] = "rewrite_limited", False   # refused by the limit: no dead button today
    flags = {}
    ids = [i for i in (row["id"] if row else None, why_row["id"] if why_row else None) if i is not None]
    if ids:
        flags = {(f[0], f[1]) for f in db.conn.execute(
            f"SELECT explanation_id, part FROM explanation_flag WHERE explanation_id IN ({','.join('?' * len(ids))})", ids)}
    if e["why"] is not None:
        e["why"]["flagged"] = (why_row["id"], "why") in flags
        e["why"]["id"] = why_row["id"]
    if e["about"] is not None:
        e["about"]["flagged"] = (row["id"], "about") in flags
        e["about"]["id"] = row["id"]
    e["marks"] = {"why": why_row is not None and e["why"] is not None and why_row.get("first_shown_at") is None,
                  "about": row is not None and e["about"] is not None and row.get("about_shown_at") is None}
    return e


def clean_note(note: str | None) -> str | None:
    """One line, at most 500 characters (E6.1); empty means no note."""
    text = " ".join((note or "").split())[:NOTE_MAX]
    return text or None


def explanations_context(db: DB, svc: Any, now: float) -> dict[str, Any]:  # noqa: C901
    """/explanations: today's units, per live run the follow-up line and X1, X2 and X2b over 4 weeks, the About
    switch and the Write-missing count."""
    since = now - RATES_DAYS * 86400
    r = store.rates(db.conn, since)
    units = r["units"]
    withheld = units.get("withheld", 0)
    written = withheld + units.get("ok", 0)             # X2's denominator: units that wrote something (T11 review)
    no_answer = units.get("no_answer", 0) + units.get("not_saved", 0)
    first = db.conn.execute("SELECT MIN(created_at) FROM explanation").fetchone()[0]
    runs = []
    for run in db.conn.execute(
            "SELECT id, finished_at FROM run r WHERE kind = 'run' AND status = 'ok' AND finished_at IS NOT NULL"
            " AND EXISTS (SELECT 1 FROM recommendation rec WHERE rec.run_id = r.id)"
            " ORDER BY finished_at DESC LIMIT 8"):
        picks = db.conn.execute("SELECT COUNT(*) FROM recommendation rec WHERE run_id = ? AND kind = 'new'"
                                f" AND NOT {swapped_sql('rec')}", (run["id"],)).fetchone()[0]
        ready = db.conn.execute(
            "SELECT COUNT(DISTINCT rec.id) FROM recommendation rec JOIN explanation e ON e.run_id = rec.run_id"
            " AND e.media_type = rec.media_type AND e.tmdb_id = rec.tmdb_id"
            f" WHERE rec.run_id = ? AND e.why_status = 'ok' AND e.created_at <= ? AND NOT {swapped_sql('rec')}",
            (run["id"], run["finished_at"] + X1_HOURS * 3600)).fetchone()[0]
        live = svc.followup(run["id"]) if svc is not None else None   # computed now, for every run (T11 review)
        stored = db.conn.execute("SELECT detail FROM run_followup WHERE run_id = ? AND kind = 'explain'",
                                 (run["id"],)).fetchone()
        line = live[1] if live else (stored[0] if stored else "no follow-up line (the explainer is off)")
        before = first is None or run["finished_at"] + X1_HOURS * 3600 < first
        runs.append({"id": run["id"], "day": _day(run["finished_at"]), "picks": picks, "ready": ready,
                     "x1": round(100 * ready / picks), "before": before, "line": line})

    def share(a: int, b: int) -> str:
        return f"{a} of {b}" + (f" ({round(100 * a / b)}%)" if b else "")
    about_rate = r["about_flagged"] / r["about_shown"] if r["about_shown"] else 0.0
    return {"on": svc is not None,
            "today": store.units_today(db.conn, now), "limit": svc.cfg.explain.daily_limit if svc else None,
            "runs": runs,
            "x2_withheld": share(withheld, written), "no_answer": no_answer,
            "x2_flagged": share(r["why_flagged"], r["why_shown"]),
            "x2b": share(r["about_flagged"], r["about_shown"]),
            "x2b_warn": r["about_shown"] >= 5 and about_rate > X2B_WARN and bool(svc and svc.about_on()),
            "about_on": svc.about_on() if svc else None,
            "flags": [dict(f) for f in db.conn.execute(
                "SELECT f.part, f.note, f.created_at, e.run_id, e.media_type, e.tmdb_id FROM explanation_flag f"
                " JOIN explanation e ON e.id = f.explanation_id WHERE f.created_at >= ? ORDER BY f.id DESC LIMIT 20",
                (since,))],
            "missing": svc.missing_count() if svc else None, "days": RATES_DAYS}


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

    def fragment(request: Request, svc, x, base, *, t0=None, just_queued=False, notice=None):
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
        e["notice"] = notice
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

    # --- T11: flags, the About switch, write missing, the page ------------------------------------------

    def pick_base(run_id: int, media_type: str, tmdb_id: int) -> tuple[dict[str, Any], str]:
        rec = db.conn.execute("SELECT id FROM recommendation WHERE run_id = ? AND media_type = ? AND tmdb_id = ?",
                              (run_id, media_type, tmdb_id)).fetchone()
        return from_rec(rec[0]) if rec else from_run(run_id, media_type, tmdb_id)

    @app.post("/explanations/{explanation_id}/flag", response_class=HTMLResponse)
    def flag(request: Request, explanation_id: int = Path(ge=1, le=MAX_ID), part: str = Form(...),
             note: str = Form("")) -> Any:
        svc = service(request)
        if part not in ("why", "about"):
            raise HTTPException(422, "part must be why or about")
        row = db.conn.execute("SELECT id, run_id, media_type, tmdb_id, why_status, about_status FROM explanation"
                              " WHERE id = ?", (explanation_id,)).fetchone()
        if row is None or (part == "why" and row["why_status"] != "ok") or \
                (part == "about" and row["about_status"] not in ("ok", "unknown_film")):
            return error(request, "That part isn't shown, so it can't be flagged.", 404)
        text = clean_note(note)
        x, base = pick_base(row["run_id"], row["media_type"], row["tmdb_id"])
        try:
            svc.store.write_now(lambda c: store.add_flag(c, explanation_id, part, text, clock()), busy_ms=2000)
        except sqlite3.OperationalError as err:
            if not is_busy(err):
                raise
            # the text and the form stay; nothing was saved (checklist T32)
            return fragment(request, svc, x, base,
                            notice="The database is busy (probably the Monday run): the flag wasn't saved. Try again.")
        log.info("explainer: owner flagged the %s part of explanation %s", part, explanation_id)
        return fragment(request, svc, x, base)

    @app.post("/explanations/about")
    def about_switch(request: Request, on: str = Form(...)) -> Any:
        svc = service(request)
        if on not in ("on", "off"):
            raise HTTPException(422, "on or off")
        try:
            svc.set_about(on == "on")
        except sqlite3.OperationalError as err:
            if not is_busy(err):
                raise
            return RedirectResponse("/explanations?done=busy", status_code=303)
        return RedirectResponse(f"/explanations?done=about_{on}", status_code=303)

    @app.post("/explanations/write-missing")
    def write_missing(request: Request) -> Any:
        svc = service(request)
        r = svc.write_missing()
        log.info("explainer: owner queued %s missing explanations (%s over today's limit)", r["queued"], r["over_limit"])
        return RedirectResponse(f"/explanations?done=queued&n={r['queued']}&over={r['over_limit']}", status_code=303)

    DONE = {"about_on": "The About part is on. Picks written while it was off get one when rewritten or when their"
                        " facts change.", "about_off": "The About part is off (stored ones are hidden too).",
            "busy": "The database is busy (probably the Monday run): nothing was changed. Try again in a minute."}

    @app.get("/explanations")
    def explanations_page(request: Request, done: str = "", n: int = Query(0, ge=0, le=MAX_ID),
                          over: int = Query(0, ge=0, le=MAX_ID)) -> Any:
        svc = getattr(request.app.state, "explainer", None)
        ctx = explanations_context(db, svc, clock())
        if done == "queued":
            ctx["done"] = f"Queued {n} explanation(s)." + (f" {over} more are over today's limit." if over else "")
        else:
            ctx["done"] = DONE.get(done)
        return templates.TemplateResponse(request, "explanations.html", ctx)
