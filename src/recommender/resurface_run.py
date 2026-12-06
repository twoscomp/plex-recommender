"""Running resurfacing inside a cycle (plan §2.10): select while the TMDB recorder is set, then record and,
on a live run with the switch on, mark. Every step is wrapped: a failure becomes an outcome, a report line and
a Kuma suffix, and never fails the run or blocks the new picks' adds (R7.4).

Outcomes recorded in `resurface_run` (only live runs whose outcome is chosen or none, with the switch on, move
the library rotation): chosen | none | shadow (switch off: chosen and reported, never marked) | inputs_missing
| kids_unknown | blocks_unknown | failed | mark_failed | marking (left only if the run died mid-mark).
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from . import resurface as rz
from . import resurface_store as rs

log = logging.getLogger(__name__)
FAILED = ("failed", "mark_failed")


@dataclass
class Result:
    outcome: str
    selected: rz.Outcome | None = None
    marks: list[dict] = field(default_factory=list)
    detail: str | None = None
    report: list[str] = field(default_factory=list)
    inputs: dict = field(default_factory=dict)          # what replay needs: today, run_ts, resurfaced before

    def summary(self) -> dict:
        return {"outcome": self.outcome, "detail": self.detail,
                "chosen": [{"title": c.eligible.title, "lane": c.eligible.lane, "tmdb_id": c.eligible.tmdb_id,
                            "source": c.eligible.source} for c in (self.selected.choices if self.selected else [])],
                "marks": [{k: (list(v) if isinstance(v, tuple) else v) for k, v in m.items()} for m in self.marks]}

    @property
    def kuma_suffix(self) -> str:
        return "; resurfacing failed" if self.outcome in FAILED else ""


def active(cfg: Any, trigger: str | None) -> bool:
    """Whether a run evaluates resurfacing at all: `per_week > 0` and not a top-off (R2.1)."""
    return cfg.resurface.per_week > 0 and trigger != "topoff"


def select(cfg: Any, db: Any, snap: dict, results: list, tmdb: Any, pick: Any, today: dt.date | None = None,
           run_ts: float | None = None) -> Result:
    """Eligibility, scoring, rotation. Never raises."""
    try:
        recommended = {tuple(k) for k in (results[0].inputs.get("recommended") or [])} if results else set()
        if not recommended:
            recommended = db.recommended_keys()
        resurfaced = {(r["media_type"], r["tmdb_id"]) for r in
                      db.conn.execute("SELECT media_type, tmdb_id FROM recommendation WHERE kind = 'resurfaced'")}
        ctx = rz.Ctx(cfg=cfg, run_ts=run_ts if run_ts is not None else time.time(), recommended=recommended | resurfaced, resurfaced=resurfaced,
                     blocks=None if pick is None else set(pick.blocks))
        start = rs.cycle_start(db.conn)
        day = today or dt.date.today()
        o = rz.select(snap, ctx, results, tmdb, cfg, day, start=start, sections=dict(cfg.plex_sections))
        return Result(o.outcome, selected=o, inputs={"today": day.isoformat(), "run_ts": ctx.run_ts,
                                                     "resurfaced": sorted([list(k) for k in resurfaced])})
    except Exception as e:  # noqa: BLE001 - never fails the run
        log.error("resurface: selection failed (%s)", type(e).__name__)
        return Result("failed", detail=type(e).__name__)


def finish(cfg: Any, db: Any, store: Any, run_id: int, res: Result, *, live: bool, radarr: Any = None,
           sonarr: Any = None, now: float | None = None) -> Result:
    """Record the evaluation and, live with the switch on, mark the choice. Never raises."""
    now = now or time.time()
    r = cfg.resurface
    o = res.selected
    try:
        start = o.cycle_start if o else rs.cycle_start(db.conn)
        outcome = res.outcome
        if outcome == "chosen" and not (live and r.enabled):
            outcome = "shadow" if live else "chosen"      # a dry run records what it would choose (never live)
        mark_now = live and r.enabled and res.outcome == "chosen"
        pool = o.pool.summary() if o and o.pool else {}
        inputs = {"cycle_start": start, "per_week": r.per_week, "rotation": list(r.rotation), **res.inputs}
        store.write_now(lambda c: (rs.record_run(c, run_id=run_id, enabled=r.enabled, per_week=r.per_week,
                                                 cycle_start=start, cycle_next=o.cycle_next if o else start,
                                                 outcome="marking" if mark_now else outcome, pool=pool, inputs=inputs,
                                                 detail=res.detail),
                                   rs.record_candidates(c, run_id, o.candidates if o else [])))
        res.outcome = outcome
        if mark_now:
            from .act import mark_resurfaced
            res.marks = mark_resurfaced(cfg, o, radarr, sonarr, store, run_id, now=now)
            ok = {m["key"] for m in res.marks if m["outcome"] == "marked"}
            # the next run starts at the first choice that wasn't marked (a failed week keeps its library's
            # turn), else where the rotation said; slot order, so a wrap past position 6 stays right
            failed = [ch for ch in o.choices if ch.key not in ok]
            nxt = failed[0].cycle_pos if failed else o.cycle_next
            res.outcome = "chosen" if ok else "mark_failed"
            res.detail = ", ".join(m["reason"] for m in res.marks if m.get("reason")) or None
            store.write_now(lambda c: rs.set_outcome(c, run_id, res.outcome, cycle_next=nxt, detail=res.detail))
    except Exception as e:  # noqa: BLE001 - never fails the run
        log.error("resurface: recording or marking failed (%s)", type(e).__name__)
        res.outcome, res.detail = "failed", type(e).__name__
        try:
            store.write_now(lambda c: rs.set_outcome(c, run_id, "failed", detail=res.detail))
        except Exception:  # noqa: BLE001
            pass
    try:
        res.report = report_lines(res, enabled=r.enabled, live=live, now=now)
    except Exception as e:  # noqa: BLE001 - a report problem never fails the run
        res.report = ["Resurfaced (already on Plex):", f"  {res.outcome} (report not rendered: {type(e).__name__})"]
    return res


def report_lines(res: Result, *, enabled: bool, live: bool, now: float) -> list[str]:
    if res.selected is None:
        return ["Resurfaced (already on Plex):", f"  none this week: {res.outcome} ({res.detail or 'see the log'})"]
    lines = rz.render_section(res.selected, enabled=enabled or not live, now=now,
                              marked=res.outcome == "chosen" and live and enabled)
    if res.outcome == "mark_failed":
        lines.append(f"  NOT marked: {res.detail or 'see the log'} (the title stays eligible)")
    elif res.outcome == "failed":
        lines.append(f"  resurfacing failed: {res.detail or 'see the log'}")
    if not live:
        lines.append("  (dry run: nothing marked)")
    for m in res.marks:
        if m.get("diff") == ["post_check_unavailable"]:
            lines.append(f"  note: {m['title']} was tagged; the check that nothing else changed couldn't run")
        elif m.get("diff"):
            lines.append(f"  WARNING: tagging {m['title']} changed more than its tags: {', '.join(m['diff'])}")
    return lines
