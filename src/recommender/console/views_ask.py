"""Console page `/ask`: what people ask the Discord bot and what it requested (discord-ask plan §2.11, spec A9.1, A9.2,
A9.5, A10.5). Read-only (no POST routes).

- Numbers by week (Monday 00:00 Chicago): questions, distinct askers (linked / unlinked, and other than the owner,
  K7); the share of model-named titles that matched TMDB (K2, "review" below 85 % once there are 20 or more); the
  Wrong? rate of answers (K4, "consider narrowing" above 1 in 5); the median and 90th-percentile answer time of
  model answers and the no-answer count (K6); questions past the daily cap (`error = 'capped'`, or a capped question
  never finished); K2 counts the model's own titles only (matched vs not) and flags "review" from 20 titles on, from
  week 1 (deliberate: the owner watches it from launch); K4's denominator is answers that showed Wrong?;
  requests by outcome. K8 (watch rate of bot requests) is deferred (owner 2026-12-03).
- Questions: newest first, paged; the asker by friendly name (linked) or Discord name ("unlinked"); the question text
  and the names that didn't match only while they're kept (30 days).
- Requests (the audit, kept indefinitely): who, which title, seasons, the question it came from, the outcome and
  Seerr's reason in fixed words; requests by person; rows still unresolved a day later.
No Discord ids are ever shown. Integer parameters are bounded (422 otherwise).
"""

from __future__ import annotations

import datetime as dt
import json
import statistics
from collections import Counter, defaultdict
from typing import Any

from fastapi import Query, Request

from ..ask.web import site
from ..db import DB
from ..feedback.schedule import TZ, week_start
from ..lineage import display_names
from .views_picks import MAX_ID

WEEKS = 8
PAGE = 50
K2_REVIEW = 85.0
K2_MIN = 20
K4_NARROW = 20.0
WRONG_KINDS = ("list", "recommend", "status", "request", "discuss")   # the answers that show the Wrong? button
KD1_REVIEW = 20                    # ask-discuss KD1: owner reviews above 1 in 5 discuss answers flagged
OUTCOMES = ("started", "answered", "no_answer", "limited", "capped", "off", "not_allowed", "not_member", "failed")
REQUEST_OUTCOMES = ("filing", "filed_pending", "filed_approved", "refused", "skipped", "failed", "unknown")
NOT_COUNTED = ("limited", "off", "not_allowed", "not_member")
REASON = {None: "", "quota": "quota reached", "permission": "the Seerr account can't request this",
          "blocked": "blocked in Seerr", "refused": "refused by Seerr", "nothing_left": "nothing left to request",
          "already_requested": "already requested", "already_here": "already on Plex or requested by then",
          "unchecked": "couldn't check it in Seerr", "user_unusable": "the Seerr account couldn't be used",
          "wrong_user": "filed as a different Seerr user", "unreachable": "Seerr unreachable",
          "server_error": "Seerr error", "rejected": "rejected by Seerr", "timeout": "no reply from Seerr",
          "unreadable": "Seerr's reply unreadable", "db": "not sent (database busy)",
          "seerr_failed": "failed in Seerr", "unconfirmed": "never found in Seerr"}
OUTCOME = {"filing": "sending", "filed_pending": "requested, waiting for approval", "filed_approved": "requested",
           "refused": "refused", "skipped": "skipped", "failed": "failed", "unknown": "outcome unknown"}


def _when(ts: float, now: float | None = None) -> str:
    d = dt.datetime.fromtimestamp(ts, TZ)
    this_year = dt.datetime.fromtimestamp(now, TZ).year if now is not None else d.year
    return d.strftime("%a %d %b %H:%M" if d.year == this_year else "%a %d %b %Y %H:%M")


def _label(start: float) -> str:
    return "week of " + dt.datetime.fromtimestamp(start, TZ).strftime("%a %d %b %Y")


def _pct(n: int, d: int) -> float | None:
    return round(100 * n / d, 1) if d else None


def _p90(values: list[int]) -> int | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(round(0.9 * (len(s) - 1))))]


def weekly(db: DB, now: float, owners: set[int], weeks: int = WEEKS) -> list[dict[str, Any]]:
    first = week_start(now)
    starts = [first]
    for _ in range(weeks - 1):
        starts.append(week_start(starts[-1] - 1))
    out = []
    marks = ",".join("?" * len(NOT_COUNTED))
    for i, start in enumerate(starts):
        end = starts[i - 1] if i else now + 1
        rows = [dict(r) for r in db.conn.execute(
            f"SELECT discord_user_id, plex_user_id, kind, outcome, error, resolved, dropped, wrong_at, answer_ms,"
            f" model_calls, rounds, wrapped FROM ask WHERE at >= ? AND at < ? AND outcome NOT IN ({marks}) ORDER BY id",
            (start, end, *NOT_COUNTED))]
        askers = {r["discord_user_id"]: r["plex_user_id"] for r in rows}
        named = [r for r in rows if r["rounds"] is None]           # K2: suggestion answers (discuss has KD2)
        resolved = sum(r["resolved"] or 0 for r in named)         # the model's titles that matched TMDB
        dropped = sum(r["dropped"] or 0 for r in named)           # the model's titles that didn't
        disc = [r for r in rows if r["rounds"] is not None]       # ask-discuss: KD1, KD2, KD5
        disc_answered = [r for r in disc if r["outcome"] == "answered" and r["kind"] == "discuss"]
        disc_rounds = [r["rounds"] for r in disc_answered]
        answered = [r for r in rows if r["outcome"] == "answered"]
        rated = [r for r in answered if r["kind"] in WRONG_KINDS]  # answers that showed Wrong?
        times = [r["answer_ms"] for r in answered if r["model_calls"] and r["answer_ms"] and r["rounds"] is None]
        # (K6 keeps its pre-discuss meaning: one or two model calls; discuss answers are timed in their own column)
        disc_times = [r["answer_ms"] for r in answered if r["rounds"] is not None and r["answer_ms"]]
        reqs = Counter(r[0] for r in db.conn.execute(
            "SELECT outcome FROM ask_request WHERE at >= ? AND at < ?", (start, end)))
        webs = Counter(r[0] for r in db.conn.execute(                   # web-search W10
            "SELECT status FROM ask_web WHERE at >= ? AND at < ?", (start, end)))
        k2 = _pct(resolved, resolved + dropped)
        flagged = sum(1 for r in rated if r["wrong_at"])
        k4 = _pct(flagged, len(rated))
        out.append({
            "label": _label(start), "questions": len(rows),
            "askers": len(askers), "linked": sum(1 for p in askers.values() if p is not None),
            "unlinked": sum(1 for p in askers.values() if p is None),
            "not_owner": sum(1 for p in askers.values() if p not in owners),
            "k2": k2, "k2_review": k2 is not None and resolved + dropped >= K2_MIN and k2 < K2_REVIEW,
            "k4": k4, "k4_narrow": bool(rated) and flagged / len(rated) > K4_NARROW / 100,
            "median_s": round(statistics.median(times) / 1000, 1) if times else None,
            "p90_s": round(_p90(times) / 1000, 1) if times else None,
            "no_answer": sum(1 for r in rows if r["outcome"] == "no_answer"),
            "capped": sum(1 for r in rows if r["error"] == "capped" or r["outcome"] == "capped"),
            "requests": [(OUTCOME.get(k, k), n) for k, n in sorted(reqs.items())],
            "discuss": len(disc_answered),
            "kd1": _pct(sum(1 for r in disc_answered if r["wrong_at"]), len(disc_answered)),
            "kd1_review": len(disc_answered) >= 5 and sum(1 for r in disc_answered if r["wrong_at"]) / len(disc_answered) > KD1_REVIEW / 100,
            "kd2": sum(r["dropped"] or 0 for r in disc_answered),
            "kd5": statistics.median(disc_rounds) if disc_rounds else None,
            "kd5_limit": sum(1 for r in disc if r["wrapped"] or r["error"] == "rounds"),   # forced to wrap up
            "kd_s": round(statistics.median(disc_times) / 1000, 1) if disc_times else None,
            "web": sum(webs.values()), "web_failed": webs["error"] + webs["limit"], "web_refused": webs["refused"],
        })
    return out


def _asker(r: dict, names: dict[int, str]) -> str:
    if r.get("plex_user_id") is not None:
        return names.get(r["plex_user_id"]) or f"Plex viewer {r['plex_user_id']}"
    return f"{r.get('discord_name') or 'someone'} (unlinked)"


def ask_context(db: DB, *, now: float, owners: set[int], page: int = 0, person: int | None = None,
                outcome: str = "", req_page: int = 0, req_person: int | None = None, req_outcome: str = "") -> dict[str, Any]:
    names = display_names(db)
    where, args = ["1 = 1"], []
    if person is not None:
        where.append("plex_user_id = ?")
        args.append(person)
    if outcome == "capped":                    # answered past the cap keeps error = 'capped'
        where.append("(outcome = 'capped' OR error = 'capped')")
    elif outcome in OUTCOMES:
        where.append("outcome = ?")
        args.append(outcome)
    qs = [dict(r) for r in db.conn.execute(
        f"SELECT id, at, discord_name, plex_user_id, via, question, kind, outcome, error, resolved, dropped,"
        f" dropped_names, model_ms, wrong_at, answer_text, rounds, lookups, wrapped FROM ask WHERE {' AND '.join(where)}"
        f" ORDER BY id DESC LIMIT ? OFFSET ?",
        (*args, PAGE + 1, page * PAGE))]
    web: dict[int, list[dict[str, Any]]] = {}
    ids = [q["id"] for q in qs[:PAGE]]
    if ids:
        for w in db.conn.execute(f"SELECT ask_id, query, urls, status FROM ask_web WHERE ask_id IN ({','.join('?' * len(ids))})"
                                 " ORDER BY ask_id, pos", ids):
            try:
                urls = json.loads(w["urls"]) if w["urls"] else []
            except ValueError:
                urls = []
            sites = [site(u) or "?" for u in urls if isinstance(u, str)]   # web.site never raises (review)
            web.setdefault(w["ask_id"], []).append({"query": w["query"], "status": w["status"], "sites": sites})
    questions = [{"id": q["id"], "when": _when(q["at"], now), "asker": _asker(q, names), "pid": q["plex_user_id"],
                  "via": q["via"],
                  "kind": q["kind"] or "", "outcome": q["outcome"] + (" (past the daily cap)" if q["error"] == "capped" else ""),
                  "resolved": q["resolved"], "dropped": q["dropped"],
                  "dropped_names": json.loads(q["dropped_names"]) if q["dropped_names"] else [],
                  "model_s": round(q["model_ms"] / 1000, 1) if q["model_ms"] else None,
                  "wrong": bool(q["wrong_at"]), "text": q["question"], "answer": q["answer_text"],
                  "rounds": q["rounds"], "lookups": q["lookups"], "wrapped": bool(q["wrapped"]),
                  "web": web.get(q["id"], [])} for q in qs[:PAGE]]
    rwhere, rargs = ["1 = 1"], []
    if req_person is not None:
        rwhere.append("r.plex_user_id = ?")
        rargs.append(req_person)
    if req_outcome == "stalled":                   # the "still unresolved a day later" line's own list
        rwhere.append("r.outcome IN ('unknown', 'filing') AND r.at < ?")
        rargs.append(now - 86400)
    elif req_outcome in REQUEST_OUTCOMES:
        rwhere.append("r.outcome = ?")
        rargs.append(req_outcome)
    rs = [dict(r) for r in db.conn.execute(
        f"SELECT r.id, r.at, r.ask_id, r.plex_user_id, r.seerr_user_id, r.media_type, r.tmdb_id, r.title, r.year,"
        f" r.seasons, r.source, r.outcome, r.reason, a.discord_name FROM ask_request r LEFT JOIN ask a ON a.id = r.ask_id"
        f" WHERE {' AND '.join(rwhere)} ORDER BY r.id DESC LIMIT ? OFFSET ?", (*rargs, PAGE + 1, req_page * PAGE))]
    requests = [{"id": r["id"], "when": _when(r["at"], now), "discord_name": r["discord_name"] or "",
                 "q_page": db.conn.execute("SELECT COUNT(*) FROM ask WHERE id > ?", (r["ask_id"],)).fetchone()[0] // PAGE,
                 "viewer": names.get(r["plex_user_id"]) or f"Plex viewer {r['plex_user_id']}",
                 "seerr_user": r["seerr_user_id"], "title": r["title"], "year": r["year"], "tmdb": r["tmdb_id"],
                 "type": "Movie" if r["media_type"] == "movie" else "Show",
                 "seasons": ", ".join(map(str, json.loads(r["seasons"]))) if r["seasons"] else "",
                 "ask_id": r["ask_id"], "source": r["source"], "outcome": OUTCOME.get(r["outcome"], r["outcome"]),
                 "reason": REASON.get(r["reason"], r["reason"] or "")} for r in rs[:PAGE]]
    by_person: dict[int, Counter] = defaultdict(Counter)
    for pid, o, n in db.conn.execute("SELECT plex_user_id, outcome, COUNT(*) FROM ask_request GROUP BY plex_user_id, outcome"):
        by_person[pid][o] += n
    people = sorted(({"viewer": names.get(pid) or f"Plex viewer {pid}", "pid": pid,
                      "filed": c["filed_approved"] + c["filed_pending"], "total": sum(c.values())}
                     for pid, c in by_person.items()), key=lambda p: (-p["total"], p["viewer"]))
    stalled = db.conn.execute("SELECT COUNT(*) FROM ask_request WHERE outcome IN ('unknown', 'filing') AND at < ?",
                              (now - 86400,)).fetchone()[0]
    abandoned = db.conn.execute("SELECT COUNT(*) FROM ask_request WHERE outcome IN ('unknown', 'filing') AND at < ?",
                                (now - 120 * 86400,)).fetchone()[0]
    state = {"page": page, "person": person, "outcome": outcome if outcome in OUTCOMES else "",
             "req_page": req_page, "req_person": req_person,
             "req_outcome": req_outcome if req_outcome in REQUEST_OUTCOMES + ("stalled",) else ""}

    def link(anchor: str, **change: Any) -> str:
        """The page's URL with every active filter kept and `change` applied (None, "" and page 0 are dropped)."""
        from urllib.parse import urlencode
        params = {k: v for k, v in {**state, **change}.items()
                  if v not in (None, "") and not (k in ("page", "req_page") and v == 0)}
        return "/ask" + ("?" + urlencode(params) if params else "") + anchor

    return {"weeks": weekly(db, now, owners), "questions": questions, "q_more": len(qs) > PAGE, "page": page,
            "person": person, "outcome": outcome if outcome in OUTCOMES else "", "outcomes": OUTCOMES,
            "requests": requests, "r_more": len(rs) > PAGE, "req_page": req_page, "req_person": req_person,
            "req_outcome": state["req_outcome"], "request_outcomes": REQUEST_OUTCOMES,
            "people": people, "stalled": stalled, "abandoned": abandoned, "k2_review": K2_REVIEW,
            "k4_narrow": K4_NARROW, "kd1_review": KD1_REVIEW, "link": link, "state": state}


def register(app, templates, db: DB, cfg, clock) -> None:
    @app.get("/ask")
    def ask_page(request: Request, page: int = Query(0, ge=0, le=10_000), person: int | None = Query(None, ge=1, le=MAX_ID),
                 outcome: str = Query("", max_length=20), req_page: int = Query(0, ge=0, le=10_000),
                 req_person: int | None = Query(None, ge=1, le=MAX_ID), req_outcome: str = Query("", max_length=20)):
        ctx = ask_context(db, now=clock(), owners=set(cfg.ask.owner_plex_ids), page=page, person=person,
                          outcome=outcome, req_page=req_page, req_person=req_person, req_outcome=req_outcome)
        return templates.TemplateResponse(request, "ask.html", ctx)
