"""Console pages: the picks list, the why page and the run page (M1.2–M1.5, M1.10, M6.14). Read-only.

- `/picks`: every pick ever. Live picks are what was actually added (`recommendation`, joined so a
  candidate marked `picked` that wasn't added never shows as added); dry runs and previews are their
  `candidate` picks, browsable under "not live" and marked so. Filters: library and status.
- `/picks/<rec_id>` and `/runs/<run>/why/<media_type>/<tmdb_id>`: the why page renders `explain.KEYS`
  as is (the same dict `recommender explain --json` prints), gaps included, responders with names.
- `/runs/<run>`: the run's facts, its picks with what was added, and its digest outcome. The raw
  `run_input.config` is never shown (it holds the DM allowlist and Discord ids).
Every function here returns a plain context dict; the routes only render it.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from typing import Any

from fastapi import HTTPException, Path, Query, Request

from ..db import DB
from ..explain import SOURCE_WORDS, explain
from ..explainer.facts import what_it_is
from ..feedback.schedule import TZ
from ..feedback.shows_store import quiet_rows
from ..lineage import display_names

LIBRARIES = {"movie": "Movies", "tv": "TV", "anime_tv": "Anime", "anime_movie": "Anime Movies"}
STATUSES = ("added", "imported", "converted", "not_converted", "failed_download")
NOT_LIVE_KINDS = ("dry-run", "preview")
log = logging.getLogger(__name__)

# The picks list's order, also used by the why page's Previous / Next (E8.1): one constant each, so they agree.
# Callers must use the aliases r (run), rec (recommendation) and c (candidate).
LIVE_ORDER = "r.started_at DESC, rec.lane, rec.score DESC, rec.id"
NOT_LIVE_ORDER = "r.started_at DESC, c.run_id, c.lane, c.pick_rank, c.tmdb_id"
PAGE = 500                                           # a year of live picks is ~400 rows; older ones page on
MAX_ID = 2 ** 63 - 1                                 # SQLite's integer range (larger ids are a 422, not a 500)


def _day(ts: float | None) -> str:
    return dt.datetime.fromtimestamp(ts, TZ).strftime("%a %d %b %Y") if ts else ""


def _sources(raw: str | None) -> list[str]:
    try:
        return [SOURCE_WORDS.get(s, s) for s in json.loads(raw or "[]")]
    except ValueError:
        return []


def picks_context(db: DB, *, lane: str = "", status: str = "", live: bool = True, now: float,
                  page: int = 1, kind: str = "") -> dict[str, Any]:
    lane = lane if lane in LIBRARIES else ""
    status = status if status in STATUSES and live else ""
    rows: list[dict[str, Any]] = []
    if live:
        sql = ("SELECT rec.id, rec.run_id, rec.lane, rec.title, rec.year, rec.score, rec.sources, rec.reason,"
               " rec.status, rec.imported_at, r.started_at, rec.kind FROM recommendation rec JOIN run r ON r.id = rec.run_id"
               " WHERE 1 = 1")
        args: list[Any] = []
        if kind in ("new", "resurfaced"):     # resurface R6.1: filter by kind
            sql += " AND rec.kind = ?"
            args.append(kind)
        if lane:
            sql += " AND rec.lane = ?"
            args.append(lane)
        if status:
            sql += " AND rec.status = ?"
            args.append(status)
        for r in db.conn.execute(sql + f" ORDER BY {LIVE_ORDER} LIMIT ? OFFSET ?",
                                 (*args, PAGE + 1, (page - 1) * PAGE)):
            rows.append({"href": f"/picks/{r['id']}", "week": _day(r["started_at"]), "run_id": r["run_id"],
                         "library": LIBRARIES.get(r["lane"], r["lane"]), "title": r["title"], "year": r["year"],
                         "score": r["score"], "sources": _sources(r["sources"]), "reason": r["reason"] or "",
                         "status": r["status"].replace("_", " "), "kind": "live",
                         "resurfaced": r["kind"] == "resurfaced",
                         "days": int((now - r["imported_at"]) // 86400) if r["imported_at"] else None})
    else:
        sql = ("SELECT c.run_id, c.lane, c.media_type, c.tmdb_id, c.title, c.year, c.score, c.sources, c.reason,"
               " r.kind, r.started_at FROM candidate c JOIN run r ON r.id = c.run_id"
               f" WHERE c.outcome IN ('picked', 'pinned') AND r.kind IN ({','.join('?' * len(NOT_LIVE_KINDS))})")
        args = list(NOT_LIVE_KINDS)
        if lane:
            sql += " AND c.lane = ?"
            args.append(lane)
        for r in db.conn.execute(sql + f" ORDER BY {NOT_LIVE_ORDER}"
                                       " LIMIT ? OFFSET ?",
                                 (*args, PAGE + 1, (page - 1) * PAGE)):
            rows.append({"href": f"/runs/{r['run_id']}/why/{r['media_type']}/{r['tmdb_id']}",
                         "week": _day(r["started_at"]), "run_id": r["run_id"],
                         "library": LIBRARIES.get(r["lane"], r["lane"]), "title": r["title"], "year": r["year"],
                         "score": r["score"], "sources": _sources(r["sources"]), "reason": r["reason"] or "",
                         "status": "not live", "kind": r["kind"], "days": None, "resurfaced": False})
    more = len(rows) > PAGE                          # one extra row fetched: is there a next page?
    return {"rows": rows[:PAGE], "lane": lane, "status": status, "live": live, "libraries": LIBRARIES,
            "statuses": STATUSES, "page": page, "more": more, "kind": kind if kind in ("new", "resurfaced") else ""}


def why_context(db: DB, *, rec_id: int | None = None, run_id: int | None = None, media_type: str | None = None,
                tmdb_id: int | None = None) -> dict[str, Any]:
    """`explain`'s dict, untouched (KEYS), plus `not_live` for dry runs and previews, the library's name and
    `tmdb` ("From TMDB", read from the cache only)."""
    d = explain(db, rec_id=rec_id, run_id=run_id, media_type=media_type, tmdb_id=tmdb_id)
    return {"x": d, "not_live": d["run_kind"] in NOT_LIVE_KINDS,
            "library": LIBRARIES.get(d["lane"], d["lane"]),
            "tmdb": what_it_is(db, d["media_type"], d["tmdb_id"]),      # "From TMDB": cache only, never a fetch
            "nav": neighbours(db, d),
            "quiet_signals": pick_quiet(db, d["media_type"], d["tmdb_id"])}   # owner-only, not in `explain`


def pick_quiet(db: DB, media_type: str | None, tmdb_id: int | None) -> list[dict[str, Any]]:
    """tv-feedback TF8.2: this title's quiet signals, listed apart from answers. Kept out of `explain()`'s
    dict on purpose, so nothing built from it (the explainer's facts, reason lines) can carry them."""
    if media_type != "tv" or tmdb_id is None:
        return []
    rows = quiet_rows(db.conn, media_type="tv", tmdb_id=tmdb_id)[:200]
    names = display_names(db) if rows else {}
    return [{"viewer": names.get(r["plex_user_id"], "a Plex account (name unknown)"),
             "kind": "abandoned" + (" (came back)" if r["withdrawn_at"] else "") if r["kind"] == "abandoned"
             else f"finished season {r['season']}",
             "when": dt.datetime.fromtimestamp(r["at"], TZ).strftime("%a %d %b %Y")} for r in rows]


def neighbours(db: DB, d: dict[str, Any]) -> dict[str, Any] | None:
    """Previous / Next within the pick's run, in the picks list's order (E8.1, E8.2): a live pick's neighbours are
    the run's `recommendation` rows (LIVE_ORDER); a dry-run or preview pick's are the run's candidate picks
    (NOT_LIVE_ORDER). Plain links; the label says where this pick sits ("Movies · run 12 · 3 of 7")."""
    run_id = d["run_id"]
    if d["run_kind"] not in NOT_LIVE_KINDS:
        if d.get("rec_id") is None:
            return None                                # a live pick that wasn't added isn't in the picks list
        rows = [(r["id"], f"/picks/{r['id']}", r["lane"], r["title"] or "unknown title") for r in db.conn.execute(
            f"SELECT rec.id, rec.lane, rec.title FROM recommendation rec JOIN run r ON r.id = rec.run_id"
            f" WHERE rec.run_id = ? ORDER BY {LIVE_ORDER}", (run_id,))]
        me = d["rec_id"]
    else:
        rows = [((c["lane"], c["media_type"], c["tmdb_id"]), f"/runs/{run_id}/why/{c['media_type']}/{c['tmdb_id']}",
                 c["lane"], c["title"] or "unknown title")
                for c in db.conn.execute(
                    f"SELECT c.media_type, c.tmdb_id, c.lane, c.title FROM candidate c JOIN run r ON r.id = c.run_id"
                    f" WHERE c.run_id = ? AND c.outcome IN ('picked', 'pinned') ORDER BY {NOT_LIVE_ORDER}", (run_id,))]
        me = (d["lane"], d["media_type"], d["tmdb_id"])
    ids = [r[0] for r in rows]
    if me not in ids:
        return None                                    # not a pick of this run (a runner-up or dropped title)
    i = ids.index(me)
    link = lambda k: {"href": rows[k][1], "title": rows[k][3]}                     # noqa: E731
    return {"prev": link(i - 1) if i > 0 else None, "next": link(i + 1) if i + 1 < len(rows) else None,
            "label": f"{LIBRARIES.get(rows[i][2], rows[i][2])} · run {run_id} · {i + 1} of {len(rows)}"}


def run_context(db: DB, run_id: int) -> dict[str, Any] | None:
    run = db.conn.execute("SELECT id, kind, status, started_at, finished_at, run_trigger, lineage, lineage_gaps,"
                          " snapshot_run_id FROM run WHERE id = ?", (run_id,)).fetchone()
    if run is None:
        return None
    ri = db.conn.execute("SELECT config_hash FROM run_input WHERE run_id = ?", (run_id,)).fetchone()
    picks = []
    for c in db.conn.execute(
            "SELECT c.lane, c.media_type, c.tmdb_id, c.title, c.year, c.score, c.pick_rank, rec.id AS rec_id,"
            " rec.status AS rec_status FROM candidate c LEFT JOIN recommendation rec ON rec.run_id = c.run_id"
            " AND rec.lane = c.lane AND rec.media_type = c.media_type AND rec.tmdb_id = c.tmdb_id"
            " WHERE c.run_id = ? AND c.outcome IN ('picked', 'pinned', 'replacement') ORDER BY c.lane, c.pick_rank", (run_id,)):
        picks.append({"library": LIBRARIES.get(c["lane"], c["lane"]), "title": c["title"], "year": c["year"],
                      "score": c["score"],
                      "added": c["rec_status"].replace("_", " ") if c["rec_status"] else
                      ("not live" if run["kind"] in NOT_LIVE_KINDS else "not added (see the run report)"),
                      "href": f"/picks/{c['rec_id']}" if c["rec_id"] else
                      f"/runs/{run_id}/why/{c['media_type']}/{c['tmdb_id']}"})
    # every title actually added is listed, also without a candidate row: a run recorded before lineage,
    # or a backfill pick it couldn't reproduce (its candidate rows are removed on purpose)
    shown = {p["href"] for p in picks}
    for r in db.conn.execute("SELECT id, lane, title, year, score, status, kind FROM recommendation WHERE run_id = ?"
                             " ORDER BY lane, score DESC", (run_id,)):
        if f"/picks/{r['id']}" not in shown:
            picks.append({"library": LIBRARIES.get(r["lane"], r["lane"]), "title": r["title"], "year": r["year"],
                          "score": r["score"], "href": f"/picks/{r['id']}",
                          "added": "already on Plex (resurfaced)" if r["kind"] == "resurfaced"
                          else r["status"].replace("_", " ")})
    rr = db.conn.execute("SELECT outcome, detail FROM resurface_run WHERE run_id = ?", (run_id,)).fetchone()
    digest = db.conn.execute("SELECT status, detail FROM run_followup WHERE run_id = ? AND kind = 'digest'",
                             (run_id,)).fetchone()
    explained = db.conn.execute("SELECT status, detail FROM run_followup WHERE run_id = ? AND kind = 'explain'",
                                (run_id,)).fetchone()
    try:
        gaps = json.loads(run["lineage_gaps"] or "[]")
    except ValueError:
        gaps = ["lineage gaps unreadable"]
    return {"run": {"id": run["id"], "kind": run["kind"], "status": run["status"],
                    "started": _day(run["started_at"]), "trigger": run["run_trigger"] or "none",
                    "lineage": run["lineage"] or "none (recorded before lineage)", "gaps": gaps,
                    "snapshot": run["snapshot_run_id"], "config_hash": (ri["config_hash"][:12] if ri else None)},
            "not_live": run["kind"] in NOT_LIVE_KINDS, "picks": picks,
            # a posted digest's detail is its Discord message id: not shown on this LAN page
            "digest": ({"status": digest["status"],
                        "detail": None if digest["status"] == "posted" else digest["detail"]} if digest else None),
            # the explainer's follow-up (pick-explainer T9): "5 of 7 written; 2 not: ..."
            "explained": dict(explained) if explained else None,
            # resurface R6.4: the week's outcome (chosen, none, shadow, off, failed), never a response body
            "resurfaced": ({"outcome": rr["outcome"].replace("_", " "), "detail": rr["detail"]} if rr else None)}


def register(app, templates, db: DB, clock) -> None:
    """GET routes only: these pages change nothing (M1.10), apart from an explanation's first-shown time."""

    def _with_explanation(request: Request, ctx: dict[str, Any], base: str) -> None:
        """The written explanation (pick-explainer T10): stored text rendered now; nothing waits on the model."""
        from .views_explain import explanation_context, mark_shown
        svc = getattr(request.app.state, "explainer", None)
        now = clock()
        try:                                    # never a broken why page (G2): without the area, it's as before
            ctx["exp"] = explanation_context(db, svc, ctx["x"], base=base, now=now)
            mark_shown(svc, ctx["exp"], now)
        except Exception:
            log.exception("explainer: the explanation area failed; the why page renders without it")
            ctx["exp"] = None

    @app.get("/picks")
    def picks(request: Request, lane: str = "", status: str = "", live: int = 1,
              page: int = Query(1, ge=1, le=MAX_ID // PAGE), kind: str = "") -> Any:
        ctx = picks_context(db, lane=lane, status=status, live=bool(live), now=clock(), page=page, kind=kind)
        return templates.TemplateResponse(request, "picks.html", ctx)

    @app.get("/picks/{rec_id}")
    def why(request: Request, rec_id: int = Path(ge=1, le=MAX_ID)) -> Any:
        try:
            ctx = why_context(db, rec_id=rec_id)
        except LookupError:
            raise HTTPException(404, "no such pick") from None
        _with_explanation(request, ctx, f"/picks/{rec_id}")
        return templates.TemplateResponse(request, "picks_why.html", ctx)

    @app.get("/runs/{run_id}/why/{media_type}/{tmdb_id}")
    def why_in_run(request: Request, media_type: str, run_id: int = Path(ge=1, le=MAX_ID),
                   tmdb_id: int = Path(ge=1, le=MAX_ID)) -> Any:
        if media_type not in ("movie", "tv"):
            raise HTTPException(404, "no such title")
        try:
            ctx = why_context(db, run_id=run_id, media_type=media_type, tmdb_id=tmdb_id)
        except LookupError:
            raise HTTPException(404, "no such run") from None
        if ctx["x"]["outcome"] == "unknown" and ctx["x"]["rec_id"] is None:
            raise HTTPException(404, "that title isn't in this run")
        _with_explanation(request, ctx, f"/runs/{run_id}/why/{media_type}/{tmdb_id}")
        return templates.TemplateResponse(request, "picks_why.html", ctx)

    @app.get("/runs/{run_id}")
    def run_page(request: Request, run_id: int = Path(ge=1, le=MAX_ID)) -> Any:
        ctx = run_context(db, run_id)
        if ctx is None:
            raise HTTPException(404, "no such run")
        return templates.TemplateResponse(request, "run.html", ctx)
