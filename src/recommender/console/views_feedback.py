"""Console page: feedback health by week (M1.9, M6.14), the numbers behind S2–S6. Read-only.

Weeks run Monday 00:00 to Monday 00:00, Chicago time. Per week:

- DMs: **sent** = prompts claimed for sending that week (the claim comes first, so a crash can't
  double-DM); **delivered** = Discord accepted them (recorded `sent_at`, the same rule as dm.py's
  first contact); **undeliverable** = Discord refused (M5.9); **unknown** = the send's outcome never
  came back (still `sending` after 10 minutes, or expired without ever being marked sent; counted
  against the cap, never retried); **answered** = delivered prompts with an answer. S2 = answered / delivered.
- Stops: S3 = viewers who got a DM this week or last and tapped Stop this week / viewers who got a DM
  this week or last (a Stop often answers last week's DM; this way it stays at or under 100%).
  "Not me" taps are shown beside it (they're identity problems, not cadence).
- Dropped: finishes that got no DM (cap, quiet hours, too old, …). The reasons are only in the
  console's logs (decision for T26: M1.9 doesn't ask for them, so `watch_event` gains no column).
- S4 violations: more than `dm_cap_per_7d` counted prompts to one person in any 7 days, a prompt sent
  inside the quiet hours (an unknown-outcome one counts by its claim time: it may have gone out), or a
  prompt about a kids title.
- Digests (M6.3, S6): posted or failed, and per digest the distinct responders (linked and not) and
  the answers per pick by type.
Viewers linked by week (S5): the hourly Seerr sync records the week's linked / active / share in kv
(`identity.record_weekly_coverage`); weeks before that started read "not recorded". Plus today's coverage.
"""

from __future__ import annotations

import datetime as dt
import json
from collections import defaultdict
from typing import Any

from fastapi import Request

from ..db import DB
from ..feedback.digest_render import ANSWERS as DIGEST_ANSWERS
from ..feedback.identity import COVERAGE_KEY, coverage
from ..feedback.schedule import TZ, week_start
from ..feedback.store import kv_get

WEEKS = 8
UNKNOWN_AFTER_S = 600            # a claim older than this with no outcome: the send's result never came back
COUNTED = ("sending", "sent", "expired")   # what the cap counts (T8: only a definite refusal isn't counted)


def _label(start: float) -> str:
    return "week of " + dt.datetime.fromtimestamp(start, TZ).strftime("%a %d %b %Y")


def _in_quiet(ts: float, quiet: list[str]) -> bool:
    t = dt.datetime.fromtimestamp(ts, TZ).time()
    a, b = (dt.time.fromisoformat(x) for x in quiet)
    return (a <= t or t < b) if a > b else (a <= t < b)


def _pct(n: int, d: int) -> float | None:
    return round(100 * n / d, 1) if d else None


def feedback_context(db: DB, *, now: float, cap: int, quiet: list[str], weeks: int = WEEKS) -> dict[str, Any]:
    first = week_start(now)
    starts = []
    s = first
    for _ in range(weeks):
        starts.append(s)
        s = week_start(s - 1)          # the Monday before (DST-safe: step back across midnight, then snap)
    oldest = starts[-1]
    rows = {st: {"label": _label(st), "sent": 0, "delivered": 0, "undeliverable": 0, "unknown": 0, "answered": 0,
                 "prompted": set(), "stoppers": set(), "not_me": 0, "dropped": 0,
                 "violations": 0} for st in starts}

    def bucket(ts: float | None) -> dict[str, Any] | None:
        return rows.get(week_start(ts)) if ts is not None and ts >= oldest else None

    answered = {r[0] for r in db.conn.execute("SELECT DISTINCT ref_id FROM feedback WHERE source = 'dm'")}
    prompts = db.conn.execute(
        "SELECT p.id, p.discord_user_id, p.status, p.sent_at, p.due_at, COALESCE(w.kids, 0) AS kids FROM prompt p"
        " LEFT JOIN watch_event w ON w.plex_user_id = p.plex_user_id AND w.media_type = p.media_type"
        " AND w.tmdb_id = p.tmdb_id AND w.season = p.season"
        " WHERE p.status IN ('sending', 'sent', 'expired', 'undeliverable')").fetchall()
    counted_by_user: dict[str, list[float]] = defaultdict(list)
    for p in prompts:
        at = p["sent_at"] if p["sent_at"] is not None else p["due_at"]
        if p["status"] in COUNTED and at is not None:
            counted_by_user[p["discord_user_id"]].append(at)
        b = bucket(at)
        if b is None:
            continue
        b["sent"] += 1
        delivered = p["status"] in ("sent", "expired") and p["sent_at"] is not None
        unknown = (p["status"] == "expired" and p["sent_at"] is None) or (
            p["status"] == "sending" and now - (p["due_at"] or now) > UNKNOWN_AFTER_S)
        if delivered:
            b["delivered"] += 1
            b["prompted"].add(p["discord_user_id"])
            if p["id"] in answered:
                b["answered"] += 1
        elif p["status"] == "undeliverable":
            b["undeliverable"] += 1
        elif unknown:
            b["unknown"] += 1
        # S4 quiet hours: what went out, or may have (an unknown outcome, by its claim time)
        if (delivered or unknown) and at is not None and _in_quiet(at, quiet):
            b["violations"] += 1
        if p["kids"]:
            b["violations"] += 1
    for times in counted_by_user.values():           # S4: the cap over any rolling 7 days
        times.sort()
        lo = 0
        for hi, t in enumerate(times):
            while t - times[lo] >= 7 * 86400:
                lo += 1
            if hi - lo + 1 > cap and (b := bucket(t)) is not None:
                b["violations"] += 1
    for e in db.conn.execute("SELECT discord_user_id, kind, at FROM dm_event WHERE at >= ?", (oldest,)):
        b = bucket(e["at"])
        if b is None:
            continue
        if e["kind"] == "stop":
            b["stoppers"].add(e["discord_user_id"])
        elif e["kind"] == "not_me":
            b["not_me"] += 1
    for w in db.conn.execute("SELECT finished_at FROM watch_event WHERE state = 'dropped' AND finished_at >= ?",
                             (oldest,)):
        if (b := bucket(w[0])) is not None:
            b["dropped"] += 1

    try:
        recorded = json.loads(kv_get(db.conn, COVERAGE_KEY) or "{}")
        recorded = recorded if isinstance(recorded, dict) else {}
    except ValueError:
        recorded = {}
    table = []
    for i, st in enumerate(starts):
        r = rows[st]
        before = rows[starts[i + 1]]["prompted"] if i + 1 < len(starts) else set()
        reach = r["prompted"] | before                    # got a DM this week or last
        stoppers = r["stoppers"] & reach
        cov = recorded.get(str(int(st)))
        table.append({**{k: v for k, v in r.items() if k not in ("prompted", "stoppers")},
                      "prompted": len(r["prompted"]), "stops": len(r["stoppers"]),
                      "s2": _pct(r["answered"], r["delivered"]), "s3": _pct(len(stoppers), len(reach)),
                      "linked": cov if isinstance(cov, dict) else None})
    linked = db.conn.execute("SELECT COUNT(*) FROM identity WHERE discord_user_id IS NOT NULL").fetchone()[0]
    return {"weeks": table, "linked": linked, "coverage": coverage(db), "digests": digests_context(db, oldest),
            "cap": cap, "quiet": quiet}


def digests_context(db: DB, since: float) -> list[dict[str, Any]]:
    """Digests of runs in the window, newest first: state, responders, answers per pick by type (M6.14)."""
    out = []
    for d in db.conn.execute(
            "SELECT d.id, d.run_id, d.state, d.posted_at, d.error, r.started_at FROM digest d JOIN run r ON r.id = d.run_id"
            " WHERE COALESCE(d.posted_at, r.started_at) >= ? ORDER BY r.started_at DESC, d.id DESC", (since,)):
        people = db.conn.execute(
            "SELECT COUNT(DISTINCT CASE WHEN plex_user_id IS NOT NULL THEN discord_user_id END),"
            " COUNT(DISTINCT CASE WHEN plex_user_id IS NULL THEN discord_user_id END), COUNT(DISTINCT discord_user_id)"
            " FROM feedback WHERE source = 'digest' AND ref_id = ?", (d["id"],)).fetchone()
        counts: dict[int, dict[str, int]] = defaultdict(dict)
        for f in db.conn.execute("SELECT rec_id, answer, COUNT(*) FROM feedback WHERE source = 'digest' AND ref_id = ?"
                                 " GROUP BY rec_id, answer", (d["id"],)):
            counts[f[0]][f[1]] = f[2]
        picks = [{"rec_id": p["rec_id"], "title": p["title"], "year": p["year"],
                  "answers": [(label, counts[p["rec_id"]].get(key, 0)) for key, label, _ in DIGEST_ANSWERS]}
                 for p in db.conn.execute(
                     "SELECT dp.rec_id, rec.title, rec.year FROM digest_pick dp JOIN recommendation rec ON rec.id = dp.rec_id"
                     " WHERE dp.digest_id = ? ORDER BY dp.position", (d["id"],))]
        out.append({"run_id": d["run_id"], "state": d["state"],
                    "when": dt.datetime.fromtimestamp(d["posted_at"] or d["started_at"], TZ).strftime("%a %d %b %Y"),
                    # a failure's text can carry API detail: shown only as "failed", the detail stays in the logs
                    "linked": people[0], "unlinked": people[1], "people": people[2], "picks": picks,
                    "seen": sum(dict(p["answers"]).get("Seen it", 0) for p in picks),
                    "answers": sum(n for p in picks for _, n in p["answers"])})
    return out


def register(app, templates, db: DB, cfg, clock) -> None:
    @app.get("/feedback")
    def feedback(request: Request):
        ctx = feedback_context(db, now=clock(), cap=cfg.discord.dm_cap_per_7d, quiet=cfg.discord.quiet_hours)
        return templates.TemplateResponse(request, "feedback.html", ctx)
