"""Usage tuning 2 (plan docs/team/usage-tuning/plan.md): picks that won't download are swapped for the lane's
next candidate instead of holding a slot.

- 2a: picks the lifecycle pass found failed (no file after the grace period) are already unmonitored and
  retagged; their lanes get that many replacements in this run (at most `replace_failed_per_lane`).
- 2b: after the adds, wait (at most `grab_check_minutes` for the whole run) for each new entry's search to
  finish. A search that finished without a grab (nothing in the queue, delay-pending included, no `grabbed`
  history event) for a title that is out means no release: unmonitor and retag it, mark it `failed_download`
  and add the lane's next candidate (at most `grab_retries_per_lane`).

Never swapped: a title not released yet (Radarr `isAvailable` false, no aired episode of season 1) or released
less than `download_grace_days` ago (its web release may not be on the indexers yet; the backstop counts from
the release), an owner pin, a search that failed or was still running at the time limit, and nothing at all in
an app (Radarr or Sonarr) where no pick of the run got a grab (an indexer or download-client outage there looks
the same as "no release"; the 7-day backstop catches real duds).
Arr first, then the row: an Arr call that fails leaves the pick `added`. Live runs only."""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections import defaultdict
from typing import Any, Callable

from .act import FAILED_TAG, add_one, retire_failed
from .clients.base import ApiError
from .config import Config
from .db import DB

log = logging.getLogger(__name__)

GRABBED, NO_RELEASE, UNKNOWN = "grabbed", "no_release", "unknown"
# the event detail of a pick swapped in its own run; the digest leaves these out (they were never coming)
NO_RELEASE_DETAIL = f"no release found when added; unmonitored, tagged {FAILED_TAG}"
assert "'" not in NO_RELEASE_DETAIL                 # inlined as an SQL literal below


def swapped_sql(alias: str) -> str:
    """SQL: the `recommendation` row (alias) was swapped in its own run. The digest, the scoreboard and the
    explainer's batch leave these out: they were never coming. Keyed on the event's exact detail."""
    return (f"({alias}.status = 'failed_download' AND EXISTS (SELECT 1 FROM recommendation_event sw"
            f" WHERE sw.rec_id = {alias}.id AND sw.status = 'failed_download' AND sw.detail = '{NO_RELEASE_DETAIL}'))")


POLL_S = 15.0
MAX_LOOKUPS_PER_SLOT = 5          # candidates tried for one replacement (already in the Arr, not on TVDB, refused)
_ENDED_BADLY = {"failed", "aborted", "cancelled", "orphaned"}
_RUNNING = {"queued", "started"}


def _search_state(cmds: list[dict], app: str, arr_id: int) -> str | None:
    """'completed' | 'failed' | None (none seen yet, or one still queued or running) for the entry's searches."""
    states = set()
    for c in cmds:
        if "Search" not in (c.get("name") or ""):
            continue
        b = c.get("body") or {}
        if app == "radarr":
            hit = arr_id in (b.get("movieIds") or [])
        else:
            hit = b.get("seriesId") == arr_id or arr_id in (b.get("seriesIds") or [])
        if hit:
            states.add(c.get("status"))
    if not states or states & _RUNNING:
        return None
    return "completed" if "completed" in states else "failed" if states & _ENDED_BADLY else None


def _ts(iso: Any) -> float | None:
    try:
        return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() if isinstance(iso, str) else None
    except ValueError:
        return None


def _out_long_enough(app_name: str, app: Any, arr_id: int, grace_days: float, now: float) -> str | None:
    """None if a search finding nothing means no release; else why not: not released yet (movie), nothing of
    season 1 aired (show), or released less than `grace_days` ago (digital/physical release, or the first air
    date): the web release may not be on the indexers yet."""
    if app_name == "radarr":
        m = app.movie(arr_id)
        if m.get("isAvailable") is False:
            return "not released yet"
        dates = [t for t in (_ts(m.get("digitalRelease")), _ts(m.get("physicalRelease"))) if t]
        released = min(dates) if dates else None
    else:
        s = app.one(arr_id)
        s1 = next((x for x in s.get("seasons") or [] if x.get("seasonNumber") == 1), None)
        if not s1 or not ((s1.get("statistics") or {}).get("episodeCount") or 0) > 0:
            return "season 1 not aired yet"
        released = _ts(s.get("firstAired"))
    if released and now - released < grace_days * 86400:
        return "released too recently to judge"
    return None


def check(entries: list[dict], apps: dict[str, Any], *, budget_s: float, grace_days: float = 7,
          poll_s: float = POLL_S, clock: Callable[[], float] = time.monotonic,
          sleep: Callable[[float], None] = time.sleep, now: Callable[[], float] = time.time) -> dict[int, tuple[str, str]]:
    """rec_id -> (grabbed | no_release | unknown, why) for each added entry ({rec_id, app, id, title})."""
    deadline = clock() + budget_s
    out: dict[int, tuple[str, str]] = {}
    pending = list(entries)
    while pending:
        cmds: dict[str, list[dict] | None] = {}
        for name in {e["app"] for e in pending}:
            try:
                cmds[name] = apps[name].commands()
            except ApiError as e:
                log.warning("grab check: %s commands unreadable (HTTP %s)", name, e.status)
                cmds[name] = None
        still = []
        for e in pending:
            app = apps[e["app"]]
            try:
                state = _search_state(cmds[e["app"]], e["app"], e["id"]) if cmds[e["app"]] is not None else None
                if app.queue_for(e["id"]) or app.grabbed(e["id"]):     # after the commands: a finished search's
                    out[e["rec_id"]] = (GRABBED, "grabbed")              # grab is already visible
                elif state == "failed":
                    out[e["rec_id"]] = (UNKNOWN, "search failed")
                elif state == "completed":
                    why = _out_long_enough(e["app"], app, e["id"], grace_days, now())
                    out[e["rec_id"]] = (UNKNOWN, why) if why else (NO_RELEASE, "search found nothing")
                else:
                    still.append(e)
            except ApiError as ex:
                log.warning("grab check: %s %s unreadable (HTTP %s)", e["app"], e["id"], ex.status)
                still.append(e)
        pending = still
        if not pending:
            break
        left = deadline - clock()
        if left <= 0:
            break
        sleep(min(poll_s, left))
    for e in pending:
        out[e["rec_id"]] = (UNKNOWN, "search still running at the time limit")
    return out


def _next(cfg: Config, r: Any, tried: set, radarr: Any, sonarr: Any, db: DB, run_id: int, pre: dict,
          slot_for: str) -> dict | None:
    """Add the lane's best-scored remaining candidate (score order; MMR isn't re-run for one title)."""
    lookups = 0
    for s in sorted(r.ranked, key=lambda x: (-x.score, x.c.tmdb_id)):
        if s.c.key in tried:
            continue
        tried.add(s.c.key)
        lookups += 1
        a = add_one(cfg, r.lane, s, radarr, sonarr, db, run_id, pre, slot="replacement")
        if a:
            s.slot = "replacement"
            s.pick_rank = len(r.picks) + len(r.replacements) + 1
            s.mmr_penalty = None
            r.replacements.append(s)
            a["replaces"] = slot_for
            return a
        if lookups >= MAX_LOOKUPS_PER_SLOT:
            break
    return None


def _mark_no_release(db: DB, rec_id: int, now: float) -> None:
    with db.conn:                              # the status and its event in one commit (lifecycle._transition)
        db.conn.execute("UPDATE recommendation SET status = 'failed_download' WHERE id = ? AND status = 'added'",
                        (rec_id,))
        db.conn.execute("INSERT INTO recommendation_event (rec_id, at, status, detail) VALUES (?, ?, ?, ?)",
                        (rec_id, now, "failed_download", NO_RELEASE_DETAIL))


def run(cfg: Config, results: list[Any], added: list[dict], radarr: Any, sonarr: Any, db: DB, run_id: int,
        pre: dict, *, owed: dict[str, int] | None = None, clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep, now: Callable[[], float] = time.time) -> dict:
    """2a then 2b for a live run's adds. Appends replacements to `added` and each lane's `replacements`.
    Returns the run summary's `swaps`: per lane what was replaced and why, and run-wide notes."""
    lc = cfg.lifecycle
    apps = {"radarr": radarr, "sonarr": sonarr}
    by_lane = {r.lane: r for r in results}
    tried = {r.lane: {s.c.key for s in r.picks} for r in results}
    lanes: dict[str, dict] = defaultdict(lambda: {"replaced_failed": 0, "no_release": [], "unknown": [],
                                                   "replacements": [], "short": 0})
    out: dict[str, Any] = {}

    def replace(lane: str, why: str) -> dict | None:
        a = _next(cfg, by_lane[lane], tried[lane], radarr, sonarr, db, run_id, pre, why)
        if a:
            added.append(a)
            lanes[lane]["replacements"].append(f"{a['title']} ({a['year']})")
        else:
            lanes[lane]["short"] += 1
        return a

    try:
        _run(cfg, db, lc, apps, by_lane, added, owed, lanes, out, replace, clock, sleep, now)
    except Exception as e:  # noqa: BLE001 - what was done so far is reported; the caller logs and goes on
        log.exception("swap: stopped part way")
        out["error"] = type(e).__name__
        if db.conn.in_transaction:
            db.conn.rollback()
    out["lanes"] = {k: v for k, v in lanes.items()}
    owed_total = sum(min(n, lc.replace_failed_per_lane) for lane, n in (owed or {}).items() if lane in by_lane)
    made = sum(v["replaced_failed"] for v in lanes.values())
    if owed_total > made:
        out["owed_not_made"] = owed_total - made
    return out


def _pinned(r: Any) -> set:
    return {tuple(p["key"]) for p in getattr(r, "pins", []) or [] if p.get("effect") == "pinned" and p.get("key")}


def _run(cfg: Config, db: DB, lc: Any, apps: dict, by_lane: dict, added: list[dict], owed: dict | None,
         lanes: dict, out: dict, replace: Callable, clock: Callable, sleep: Callable, now: Callable) -> None:
    pins = {lane: _pinned(r) for lane, r in by_lane.items()}
    judge = []
    for a in added:
        if not a.get("rec_id"):
            continue
        if (a.get("media_type"), a.get("tmdb_id")) in pins.get(a["lane"], set()):
            lanes[a["lane"]]["unknown"].append(f"{a['title']}: pinned by the owner, not judged")
            continue                                   # the owner's pick: never swapped
        judge.append(a)
    for lane, n in sorted((owed or {}).items()):       # 2a: earlier picks that failed this pass
        if lane not in by_lane:
            continue                                   # a lane this config doesn't run (cap 0)
        for _ in range(min(n, lc.replace_failed_per_lane)):
            a = replace(lane, "failed_earlier")
            if a:
                lanes[lane]["replaced_failed"] += 1
                if a.get("rec_id"):
                    judge.append(a)
    if lc.grab_check_minutes <= 0 or not judge:
        return
    deadline = clock() + lc.grab_check_minutes * 60
    retries: dict[str, int] = defaultdict(int)
    grabbed_in: set[str] = set()                        # apps where some pick of this run got a grab
    while judge:
        left = deadline - clock()
        if left <= 0:
            for a in judge:
                lanes[a["lane"]]["unknown"].append(f"{a['title']}: not checked (time limit)")
            break
        verdicts = check(judge, apps, budget_s=left, grace_days=lc.download_grace_days, clock=clock, sleep=sleep,
                         now=now)
        grabbed_in |= {a["app"] for a in judge if verdicts[a["rec_id"]][0] == GRABBED}
        duds = []
        for a in judge:
            v, why = verdicts[a["rec_id"]]
            if v == UNKNOWN:
                lanes[a["lane"]]["unknown"].append(f"{a['title']}: {why}")
            elif v == NO_RELEASE and a["app"] not in grabbed_in:   # an outage in that app looks like this
                out.setdefault("no_grab_at_all", {}).setdefault(a["app"], 0)
                out["no_grab_at_all"][a["app"]] += 1
            elif v == NO_RELEASE:
                duds.append(a)
        if out.get("no_grab_at_all"):
            log.warning("grab check: no grab at all in %s; indexer or download-client trouble? not swapped there",
                        ", ".join(sorted(out["no_grab_at_all"])))
        nxt = []
        for a in duds:
            lane = a["lane"]
            try:
                retire_failed(cfg, apps[a["app"]], a["id"])
            except ApiError as e:
                log.error("grab check: could not unmonitor %s (HTTP %s); it stays, the backstop retries", a["title"],
                          e.status)
                lanes[lane]["unknown"].append(f"{a['title']}: unmonitor failed")
                continue
            _mark_no_release(db, a["rec_id"], now())
            lanes[lane]["no_release"].append(f"{a['title']} ({a['year']})")
            log.info("grab check: no release for %s (%s); swapping", a["title"], lane)
            if retries[lane] >= lc.grab_retries_per_lane:
                lanes[lane]["short"] += 1
                continue
            retries[lane] += 1
            b = replace(lane, "no_release")
            if b and b.get("rec_id"):
                nxt.append(b)
        judge = nxt


def report_lines(swaps: dict | None) -> list[str]:
    """The run report's lines for the swaps (empty when nothing happened)."""
    if not swaps:
        return []
    lines = []
    if swaps.get("error"):
        lines.append(f"- **The grab check stopped part way ({swaps['error']}).** What it did before that is below.")
    for app, n in sorted((swaps.get("no_grab_at_all") or {}).items()):
        lines.append(f"- No pick got a grab in {app.capitalize()} ({n} searched with nothing): indexer or "
                     f"download-client trouble? Nothing was swapped there.")
    if swaps.get("owed_not_made"):
        lines.append(f"- {swaps['owed_not_made']} replacement(s) for earlier picks that never downloaded were not "
                     f"made (no candidate left, or the check stopped).")
    for lane, v in sorted((swaps.get("lanes") or {}).items()):
        bits = []
        if v["replaced_failed"]:
            bits.append(f"{v['replaced_failed']} replacing earlier picks that never downloaded")
        if v["no_release"]:
            bits.append("no release, swapped: " + ", ".join(v["no_release"]))
        if v["replacements"]:
            bits.append("added instead: " + ", ".join(v["replacements"]))
        if v["unknown"]:
            bits.append("not judged: " + "; ".join(v["unknown"]))
        if v["short"]:
            bits.append(f"{v['short']} short this week")
        if bits:
            lines.append(f"- {lane}: " + "; ".join(bits))
    return lines
