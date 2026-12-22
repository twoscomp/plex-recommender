"""Console pages: the scoreboard (M1.7, M7.3) and the taste profile (M1.8). Read-only.

Scoreboard: the watch rate of live picks within the lifecycle's conversion window (60 days of import):
`converted / resolved`, where resolved = converted + not converted. Shown overall, per library, per
source (a pick counts under each of its sources) and for the new-release slot, beside the baseline (the
engine's weekly measurement of Kometa-added movies, "measured the same way"; the design's 40.6% until
the first one exists). Every rate shows its counts; under TOO_FEW resolved it reads "too few to read".
Unresolved picks show when they resolve ("pending until <date>"). Picks answered "Seen it" in the
digest that didn't convert are shown separately and aren't counted as misses (M7.3). Disk: the latest
snapshot's Radarr/Sonarr items tagged `recommended` / `recommended-past`, against the alert threshold.

Taste: the latest live run's profile per library: top seeds (with finishers and engaged viewers), genres, and any
seed left out (`seed.excluded_by`: owner rules, kids titles) with the reason.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

from fastapi import Request

from ..db import DB
from ..feedback.schedule import TZ
from ..act import PAST_TAG
from ..lineage import BASELINE_KEY
from ..swap import swapped_sql
from .views_picks import LIBRARIES, _sources

TOO_FEW = 10
DESIGN_BASELINE = {"rate_in_window_pct": 40.6, "resolved": None, "at": None, "source": "the design's measurement"}


def _day(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, TZ).strftime("%a %d %b %Y")


def _rate(group: dict[str, Any], now: float) -> dict[str, Any]:
    resolved = group["converted"] + group["not_converted"]
    out = {**group, "resolved": resolved,
           "rate": round(100 * group["converted"] / resolved, 1) if resolved else None,
           "too_few": resolved < TOO_FEW}
    dates = group["pending_dates"]
    out["pending_until"] = (_day(max(dates)) if max(dates) > now else "the next run") if dates else None
    out["next_resolves"] = (_day(min(dates)) if min(dates) > now else "the next run") if dates else None
    out.pop("pending_dates")
    return out


def _empty() -> dict[str, Any]:
    return {"converted": 0, "not_converted": 0, "seen": 0, "pending": 0, "failed": 0, "pending_dates": []}


def scoreboard_context(db: DB, *, now: float, window_days: int, disk_alert_tb: float,
                       tag: str = "recommended") -> dict[str, Any]:
    window = window_days * 86400
    seen = {r[0] for r in db.conn.execute(
        "SELECT DISTINCT rec_id FROM feedback WHERE source = 'digest' AND answer = 'seen' AND rec_id IS NOT NULL")}
    groups: dict[tuple[str, str], dict[str, Any]] = {}

    def add(kind: str, name: str, outcome: str, when: float | None) -> None:
        g = groups.setdefault((kind, name), _empty())
        if outcome == "pending":
            g["pending"] += 1
            if when:
                g["pending_dates"].append(when)
        else:
            g[outcome] += 1

    no_slot = 0
    for r in db.conn.execute(
            "SELECT rec.id, rec.lane, rec.media_type, rec.sources, rec.status, rec.added_at, rec.imported_at, rec.kind,"
            " (SELECT c.slot FROM candidate c WHERE c.run_id = rec.run_id AND c.lane = rec.lane"
            "  AND c.media_type = rec.media_type AND c.tmdb_id = rec.tmdb_id) AS slot,"
            " EXISTS (SELECT 1 FROM candidate c WHERE c.run_id = rec.run_id AND c.lane = rec.lane"
            "  AND c.media_type = rec.media_type AND c.tmdb_id = rec.tmdb_id) AS has_lineage"
            f" FROM recommendation rec WHERE NOT {swapped_sql('rec')}"):   # swapped at once: never coming
        status = r["status"]
        resurfaced = r["kind"] == "resurfaced"
        if status == "converted":
            outcome, when = "converted", None
        elif status == "not_converted":
            outcome, when = ("seen" if r["id"] in seen else "not_converted"), None   # M7.3: not a miss
        elif status == "failed_download":
            outcome, when = "failed", None
        elif status == "imported" and r["imported_at"]:
            outcome, when = "pending", r["imported_at"] + window
        else:                                       # added, not imported yet: resolves 60 days after import
            outcome, when = "pending", None
        if resurfaced:                              # resurface R6.2: their own rows, never in the engine's numbers
            add("resurfaced", "Already on Plex (resurfaced)", outcome, when)
            if r["media_type"] == "movie":
                add("resurfaced", "Already on Plex: movies only", outcome, when)
            continue
        add("overall", "All picks", outcome, when)
        add("library", LIBRARIES.get(r["lane"], r["lane"]), outcome, when)
        for src in _sources(r["sources"]):
            add("source", src, outcome, when)
        if r["slot"] == "new_release":
            # the baseline is movies measured by a 50 % finish, so only movie slot picks are compared to it
            if r["media_type"] == "movie":
                add("new_release", "New-release slot (movies)", outcome, when)
            else:
                add("new_release_tv", "New-release slot (TV)", outcome, when)
        elif not r["has_lineage"]:
            no_slot += 1
    rows = {k: _rate(v, now) for k, v in groups.items()}
    order = ("overall", "library", "new_release", "new_release_tv", "source", "resurfaced")
    table = [{"kind": k[0], "name": k[1], **v} for k, v in sorted(rows.items(), key=lambda kv: (order.index(kv[0][0]), kv[0][1]))]
    raw = db.conn.execute("SELECT value FROM kv WHERE key = ?", (BASELINE_KEY,)).fetchone()
    baseline = DESIGN_BASELINE
    try:
        measured = json.loads(raw[0]) if raw else None
        if isinstance(measured, dict) and measured.get("rate_in_window_pct") is not None:
            baseline = {**measured, "source": "the engine's weekly measurement",
                        "measured": _day(measured["at"]) if measured.get("at") else None,
                        "too_few": (measured.get("resolved") or 0) < TOO_FEW}
    except (ValueError, TypeError):
        pass
    return {"rows": table, "baseline": baseline, "too_few": TOO_FEW, "window_days": window_days,
            "no_slot": no_slot, "resurface_baseline": resurface_baseline_context(db, window_days),
            "disk": disk_context(db, disk_alert_tb, tag)}


RESURFACE_BASELINE_KEY = "resurface_baseline_concurrent"


def resurface_baseline_context(db: DB, window_days: int) -> dict[str, Any]:
    """R-S2 (owner decision 2: the concurrent baseline only): titles that were eligible but not chosen, each
    counted once at its first eligible live run, finished within the window by the conversion rules. Written
    weekly by the engine (kv); "pending" until enough have had their full window."""
    raw = db.conn.execute("SELECT value FROM kv WHERE key = ?", (RESURFACE_BASELINE_KEY,)).fetchone()
    first = db.conn.execute("SELECT MIN(r.started_at) FROM resurface_candidate c JOIN run r ON r.id = c.run_id"
                            " WHERE r.kind = 'run' AND r.run_trigger IN ('schedule', 'manual')").fetchone()[0]
    readable_from = _day(first + window_days * 86400) if first else None
    try:
        m = json.loads(raw[0]) if raw else None
    except ValueError:
        m = None
    if not isinstance(m, dict) or (m.get("resolved") or 0) < TOO_FEW:
        return {"pending": True, "readable_from": readable_from, "resolved": (m or {}).get("resolved", 0)}
    return {"pending": False, **m, "measured": _day(m["at"]) if m.get("at") else None}


def disk_context(db: DB, alert_tb: float, tag: str = "recommended") -> dict[str, Any]:
    row = db.conn.execute("SELECT run_id FROM snapshot ORDER BY run_id DESC LIMIT 1").fetchone()
    if row is None:
        return {"known": False, "note": "no snapshot yet"}
    snap = db.load_snapshot(row["run_id"])
    by_tag = {tag: 0, PAST_TAG: 0}
    total = 0
    for item in snap.get("radarr", []) + snap.get("sonarr", []):
        tags = set(item.get("tags") or [])
        size = int(item.get("size") or 0)
        hit = [t for t in by_tag if t in tags]
        for t in hit:
            by_tag[t] += size
        if hit:
            total += size                         # each item once, even if it carries both tags
    alert = alert_tb * 1e12
    return {"known": True, "collected": snap.get("collected_at", "")[:10],
            "by_tag": {k: round(v / 1e12, 3) for k, v in by_tag.items()}, "total_tb": round(total / 1e12, 3),
            "alert_tb": alert_tb, "pct": round(100 * total / alert, 1), "over": total >= alert}


def taste_context(db: DB) -> dict[str, Any]:
    run = db.conn.execute("SELECT r.id, r.started_at FROM run r WHERE r.kind = 'run' AND EXISTS"
                          " (SELECT 1 FROM profile p WHERE p.run_id = r.id) ORDER BY r.id DESC LIMIT 1").fetchone()
    if run is None:
        return {"lanes": [], "run": None, "note": "no live run with a recorded profile yet"}
    lanes = []
    for p in db.conn.execute("SELECT lane, body FROM profile WHERE run_id = ? ORDER BY lane", (run["id"],)):
        gaps = []
        try:
            body = json.loads(p["body"])
            genres = sorted(((str(g), float(w)) for g, w in (body.get("genres") or {}).items()), key=lambda kv: -kv[1])[:10]
            users = body.get("users_counted")
        except (ValueError, TypeError, AttributeError):
            genres, users = [], None
            gaps.append("this lane's profile couldn't be read")
        # seeds come from the seed table (typed columns), not the profile JSON
        seeds = [dict(r) for r in db.conn.execute(
            "SELECT title, year, strength, finishers, engagers FROM seed WHERE run_id = ? AND lane = ?"
            " AND excluded_by IS NULL ORDER BY rank LIMIT 15", (run["id"], p["lane"]))]
        excluded = [{"title": e["title"], "why": e["excluded_by"]} for e in db.conn.execute(
            "SELECT title, excluded_by FROM seed WHERE run_id = ? AND lane = ? AND excluded_by IS NOT NULL ORDER BY title",
            (run["id"], p["lane"]))]
        lanes.append({"lane": p["lane"], "library": LIBRARIES.get(p["lane"], p["lane"]), "seeds": seeds,
                      "genres": [{"name": g, "pct": round(100 * w, 1)} for g, w in genres], "excluded": excluded,
                      "users_counted": users, "gaps": gaps})
    return {"lanes": lanes, "run": {"id": run["id"], "started": _day(run["started_at"])},
            "kids_rule": _kids_rule(db, run["id"])}


def _kids_rule(db: DB, run_id: int) -> str:
    """Say what the run actually did about kids titles. Runs from T29 on record `kids` in their inputs only
    when the Plex labels were read and the rule applied (rules.SeedExclusions.to_inputs)."""
    row = db.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run_id,)).fetchone()
    try:
        inputs = json.loads(row[0]) if row is not None else {}
        inputs = inputs if isinstance(inputs, dict) else {}
    except ValueError:
        inputs = {}
    if isinstance(inputs.get("kids"), list):
        missed = [n for n in inputs.get("rule_notes") or [] if isinstance(n, str) and "kids-labelled" in n]
        return (f"Titles labelled maintainerr_keep_kids were left out of seeds (the standing rule; "
                f"{len(inputs['kids'])} labelled titles)." + (f" But {missed[0]}." if missed else ""))
    if "seed_exclusions" in inputs:
        return "Kids titles were NOT left out in this run: the Plex labels couldn't be read (see the run report)."
    return "This run predates the standing kids rule: kids titles (maintainerr_keep_kids) weren't left out of seeds."


def register(app, templates, db: DB, cfg, clock) -> None:
    @app.get("/scoreboard")
    def scoreboard(request: Request):
        ctx = scoreboard_context(db, now=clock(), window_days=cfg.lifecycle.conversion_window_days,
                                 disk_alert_tb=cfg.console.disk_alert_tb, tag=cfg.output.tags[0])
        return templates.TemplateResponse(request, "scoreboard.html", ctx)

    @app.get("/taste")
    def taste(request: Request):
        return templates.TemplateResponse(request, "taste.html", taste_context(db))
