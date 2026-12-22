"""Each run, before picking (design §4.7): import tracking, conversion, TV promotion, collection rotation."""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections import defaultdict
from typing import Any

from .act import FAILED_TAG, PAST_TAG, retire_failed
from .baseline import first_import
from .clients.arr import Radarr, Sonarr
from .clients.base import ApiError
from .config import Config
from .db import DB

log = logging.getLogger(__name__)
DAY = 86400


def _ts(iso: str | None) -> float | None:
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() if iso else None


def _transition(db: DB, rid: int, status: str, sql: str, params: tuple, *, at: float, detail: str | None = None,
                dry_run: bool = False) -> None:
    """A status change and its `recommendation_event` row, in one commit. The events are
    an append-only status history; today only `_event` reads them back (to skip a repeat). No console page
    shows them yet.
    Committed at once: never hold the write lock across the Arr calls in this loop. A dry run computes
    and reports everything but writes neither."""
    if dry_run:
        return
    with db.conn:                                  # commit both, or roll both back (never leave the lock held)
        db.conn.execute(sql, params)
        db.conn.execute("INSERT INTO recommendation_event (rec_id, at, status, detail) VALUES (?, ?, ?, ?)",
                        (rid, at, status, detail))


def _event(db: DB, rid: int, status: str, *, at: float, detail: str, dry_run: bool = False) -> None:
    """An event without a status change (`promotion_failed`: a promotion that will be retried).
    Written only when it says something new: not if the row's latest event already says the same."""
    if dry_run:
        return
    last = db.conn.execute("SELECT status, detail FROM recommendation_event WHERE rec_id = ? ORDER BY at DESC, rowid DESC"
                           " LIMIT 1", (rid,)).fetchone()
    if last and tuple(last) == (status, detail):
        return
    with db.conn:
        db.conn.execute("INSERT INTO recommendation_event (rec_id, at, status, detail) VALUES (?, ?, ?, ?)",
                        (rid, at, status, detail))


def update(cfg: Config, db: DB, snap: dict, radarr: Radarr, sonarr: Sonarr, dry_run: bool, now: float | None = None) -> dict:
    now = now or time.time()
    lc = cfg.lifecycle
    rows = db.conn.execute("SELECT * FROM recommendation").fetchall()
    radarr_by_id = {m["id"]: m for m in snap["radarr"]}
    sonarr_by_id = {s["id"]: s for s in snap["sonarr"]}
    stats = defaultdict(int)
    found_imports: dict[int, float] = {}         # imports found this pass (a dry run doesn't write them)
    failed_by_lane: dict[str, int] = defaultdict(int)   # new picks failed this pass: their lanes get replacements
    pinned = {tuple(k) for k in db.conn.execute(          # owner pins keep the old rule: 30 days, left monitored
        "SELECT run_id, lane, media_type, tmdb_id FROM candidate WHERE outcome = 'pinned'")}

    # finishes per title: movie >= 50%; show: episode plays >= 50% grouped by season 1 episode
    movie_finish = defaultdict(list)
    s1_eps = defaultdict(lambda: defaultdict(set))  # tmdb -> user -> episode keys in S1
    for p in snap["plays"]:
        if p["media_type"] == "movie" and p["percent_complete"] >= 50:
            movie_finish[p["tmdb_id"]].append(p["date"])
        elif p["media_type"] == "tv" and p["percent_complete"] >= 50 and p.get("season") == 1:
            s1_eps[p["tmdb_id"]][p["user"]].add((p["episode_key"], p["date"]))

    for r in rows:
        rid, status = r["id"], r["status"]
        # 1. import tracking
        imported = None
        if r["imported_at"] is None:
            if r["media_type"] == "movie":
                m = radarr_by_id.get(r["arr_id"])
                if m and (m["has_file"] or m["file_added"]):
                    imported = first_import(radarr, db, m)
            else:
                s = sonarr_by_id.get(r["arr_id"])
                if s:
                    try:
                        files = sonarr.episode_files(r["arr_id"])
                    except ApiError:
                        files = []
                    dates = [_ts(f["dateAdded"]) for f in files if f.get("dateAdded")]
                    imported = min(dates) if dates else None
            if imported:
                _transition(db, rid, "imported", "UPDATE recommendation SET imported_at=?, status='imported' WHERE id=?",
                            (imported, rid), at=imported, detail="file imported", dry_run=dry_run)
                status = "imported"
                stats["newly_imported"] += 1
                found_imports[rid] = imported
            elif status == "added" and _overdue(r, radarr_by_id, sonarr_by_id, _grace(r, pinned, lc), now):
                # Arr first (unmonitor, retag), then the row: if Radarr/Sonarr refuses, the row stays `added`
                # and the next pass tries again. Resurfaced rows were never ours to monitor: no Arr call.
                entries = radarr_by_id if r["media_type"] == "movie" else sonarr_by_id
                pin = (r["run_id"], r["lane"], r["media_type"], r["tmdb_id"]) in pinned
                ours = (r["kind"] if "kind" in r.keys() else "new") == "new" and r["arr_id"] in entries and not pin
                app = radarr if r["media_type"] == "movie" else sonarr
                held_too_long = _overdue(r, radarr_by_id, sonarr_by_id, HOLD_LIMIT_DAYS, now)
                if ours and not held_too_long:         # still downloading, or a grab in the grace window: not yet
                    try:
                        since = dt.datetime.fromtimestamp(now - lc.download_grace_days * DAY, dt.timezone.utc)
                        busy = bool(app.queue_for(r["arr_id"])) or app.grabbed(
                            r["arr_id"], since.isoformat().replace("+00:00", "Z"))
                    except ApiError as e:
                        log.warning("could not read the queue for %s (HTTP %s); judged next run", r["title"], e.status)
                        stats["failed_check_error"] += 1
                        continue
                    if busy:
                        stats["failed_download_held"] += 1
                        continue
                detail = f"no file after {_grace(r, pinned, lc)} days" + ("; pinned: left monitored" if pin else "")
                if ours and held_too_long and _grace(r, pinned, lc) < HOLD_LIMIT_DAYS:
                    detail = f"no file after {HOLD_LIMIT_DAYS} days"
                retired = ours
                if ours and not dry_run:
                    try:
                        retire_failed(cfg, app, r["arr_id"])
                    except ApiError as e:
                        if e.status not in PERMANENT_STATUS:   # down or busy: the row stays `added`, next run retries
                            log.error("could not unmonitor failed pick %s (HTTP %s); retried next run", r["title"],
                                      e.status)
                            stats["failed_retire_error"] += 1
                            continue
                        retired = False                       # gone or refused: retrying won't help; say so once
                        log.error("could not unmonitor failed pick %s (HTTP %s); marked failed anyway", r["title"],
                                  e.status)
                        detail += f"; not unmonitored (Radarr/Sonarr HTTP {e.status})"
                if retired:
                    detail += f"; unmonitored, tagged {FAILED_TAG}"
                _transition(db, rid, "failed_download", "UPDATE recommendation SET status='failed_download' WHERE id=?",
                            (rid,), at=now, detail=detail, dry_run=dry_run)
                status = "failed_download"
                stats["failed_download"] += 1
                if ours:
                    failed_by_lane[r["lane"]] += 1
        imp = imported or r["imported_at"]   # carried locally: a dry run doesn't write it

        # 2. conversion within the window
        if imp and status == "imported":
            window_end = imp + lc.conversion_window_days * DAY
            if r["media_type"] == "movie":
                converted = any(imp <= d <= window_end for d in movie_finish.get(r["tmdb_id"], []))
                s1_total = None
            else:
                s1_total = _season1_size(sonarr, r["arr_id"])
                converted = any(
                    len({k for k, d in eps if imp <= d <= window_end}) >= max(1, (s1_total or 2) // 2)
                    for eps in s1_eps.get(r["tmdb_id"], {}).values())
            if converted:
                # promote before recording: if the process dies in between, or Sonarr refuses, the row
                # stays 'imported' and the next lifecycle pass promotes again
                detail = f"finished within {lc.conversion_window_days} days"
                resurfaced = (r["kind"] if "kind" in r.keys() else "new") == "resurfaced"
                if resurfaced and r["media_type"] == "tv":   # R-S3: resurfacing never monitors or searches
                    detail += "; not promoted: resurfaced titles are never promoted"
                if r["media_type"] == "tv" and not dry_run and not resurfaced:
                    if r["arr_id"] not in sonarr_by_id:
                        outcome = ("permanent", "series no longer in Sonarr")
                    else:
                        outcome = _promote(sonarr, r["arr_id"], r["title"])
                    if outcome is None:
                        stats["promoted"] += 1
                        detail += "; all seasons monitored"
                    elif outcome[0] == "transient":   # Sonarr down or busy: retried next pass
                        stats["promote_failed"] += 1
                        _event(db, rid, "promotion_failed", at=now, detail=f"retried next run: {outcome[1]}")
                        continue
                    else:                             # it won't work by retrying: converted, not promoted
                        stats["promote_skipped"] += 1
                        detail += f"; not promoted: {outcome[1]}"
                _transition(db, rid, "converted", "UPDATE recommendation SET status='converted' WHERE id=?", (rid,),
                            at=now, detail=detail, dry_run=dry_run)
                stats["converted"] += 1
            elif now > window_end:
                _transition(db, rid, "not_converted", "UPDATE recommendation SET status='not_converted' WHERE id=?",
                            (rid,), at=now, detail=f"no finish within {lc.conversion_window_days} days", dry_run=dry_run)
                stats["not_converted"] += 1

    stats.update(rotate(cfg, db, snap, radarr, sonarr, dry_run, found_imports, now=now))
    out = dict(stats)
    if failed_by_lane:
        out["failed_by_lane"] = dict(sorted(failed_by_lane.items()))
    return out


PIN_GRACE_DAYS = 30
HOLD_LIMIT_DAYS = 30      # a queue item or a recent grab holds a pick at most this long (a stalled torrent ends)


def _grace(r, pinned: set, lc) -> int:
    """An owner pin keeps the old 30-day rule and is never unmonitored (the owner asked for that title)."""
    pin = (r["run_id"], r["lane"], r["media_type"], r["tmdb_id"]) in pinned
    return max(lc.download_grace_days, PIN_GRACE_DAYS) if pin else lc.download_grace_days


def _overdue(r, radarr_by_id: dict, sonarr_by_id: dict, grace_days: int, now: float) -> bool:
    """No file `grace_days` after the pick was added, or after its home release if that came later. A movie
    Radarr says isn't available yet, or a show with nothing of season 1 aired, can't be overdue (nothing to
    grab). Missing fields (an older snapshot, an entry gone from the Arr) count from the add."""
    start = r["added_at"]
    if r["media_type"] == "movie":
        m = radarr_by_id.get(r["arr_id"]) or {}
        if m.get("available") is False:
            return False
        released = _ts(m.get("released"))
        if released and released > start:
            start = released
    else:
        if (sonarr_by_id.get(r["arr_id"]) or {}).get("s1_aired") == 0:
            return False
    return now - start > grace_days * DAY


def _season1_size(sonarr: Sonarr, series_id: int) -> int | None:
    try:
        s = sonarr.one(series_id)
    except ApiError:
        return None
    s1 = next((x for x in s.get("seasons", []) if x["seasonNumber"] == 1), None)
    return (s1 or {}).get("statistics", {}).get("totalEpisodeCount")


PERMANENT_STATUS = (400, 404, 410, 422)   # the series is gone or Sonarr refuses this request: retrying won't help


def _promote(sonarr: Sonarr, series_id: int, title: str) -> tuple[str, str] | None:
    """Season 1 converted: monitor every season and search. None on success, else (kind, reason):
    'transient' (no response, 401/403, 429, 5xx: the caller leaves the pick 'imported' and the next
    pass repeats it, which is harmless) or 'permanent' (404/410 gone, 400/422 refused, or a response
    of the wrong shape). The reason is short (no response body: the console shows it on the LAN)."""
    try:
        s = sonarr.one(series_id)
        for season in s["seasons"]:
            if season["seasonNumber"] > 0:
                season["monitored"] = True
        sonarr.update(s)
        sonarr.search_series(series_id)
    except ApiError as e:
        reason = f"Sonarr HTTP {e.status}" if e.status else "Sonarr not reachable"
        kind = "permanent" if e.status in PERMANENT_STATUS else "transient"
        log.error("could not promote %s (%s): %s", title, kind, e)
        return kind, reason
    except (KeyError, TypeError) as e:
        log.error("could not promote %s: unexpected Sonarr response (%s)", title, e)
        return "permanent", "unexpected Sonarr response"
    log.info("promoted %s: all seasons monitored", title)
    return None


def rotate(cfg: Config, db: DB, snap: dict, radarr: Radarr, sonarr: Sonarr, dry_run: bool,
           found_imports: dict[int, float] | None = None, now: float | None = None) -> dict:
    """Keep the newest N imported titles per library in the collection (new picks and resurfaced titles
    together, R3.4); older ones move to their kind's past tag: `recommended` -> `recommended-past`,
    `resurfaced` -> `resurfaced-past` (and `resurface_pick.unmarked_at`). Nothing is deleted.
    `found_imports` (id -> imported_at) adds imports found this pass, so a dry run reports what a live
    run would rotate (live runs have already written them)."""
    from . import resurface_store as rs
    tags = {"new": (cfg.output.tags[0], PAST_TAG), "resurfaced": (cfg.resurface.tag, cfg.resurface.past_tag)}
    have = {kind: {("movie", m["id"]) for m in snap["radarr"] if t[0] in m["tags"]} |
            {("tv", s["id"]) for s in snap["sonarr"] if t[0] in s["tags"]} for kind, t in tags.items()}
    found_imports = found_imports or {}
    rows = [{"id": r["id"], "lane": r["lane"], "media_type": r["media_type"], "arr_id": r["arr_id"], "title": r["title"],
             "kind": r["kind"], "imported_at": r["imported_at"] or found_imports.get(r["id"])}
            for r in db.conn.execute("SELECT id, lane, media_type, arr_id, title, imported_at, kind FROM recommendation")]
    rows = [r for r in rows if r["imported_at"] is not None]
    by_lane = defaultdict(list)
    for r in rows:
        by_lane[r["lane"]].append(r)
    retire: dict[tuple[str, str], list[int]] = defaultdict(list)    # (kind, app) -> arr ids
    unmark: dict[str, list[int]] = defaultdict(list)                 # app -> resurfaced rec ids retired
    for lane, items in by_lane.items():
        items.sort(key=lambda r: (-r["imported_at"], r["arr_id"] or 0))
        for r in items[cfg.output.collection_size:]:
            if (r["media_type"], r["arr_id"]) in have[r["kind"]]:
                retire[(r["kind"], "radarr" if r["media_type"] == "movie" else "sonarr")].append(r["arr_id"])
                if r["kind"] == "resurfaced":
                    unmark["radarr" if r["media_type"] == "movie" else "sonarr"].append(r["id"])
                log.info("rotating out of the collection: %s (%s)", r["title"], lane)
    resurfaced_error = None
    if not dry_run:
        for (kind, name), ids in sorted(retire.items()):
            app = radarr if name == "radarr" else sonarr
            if kind == "new":                 # as before: a failure here fails the run
                app.edit_tags(ids, [app.tag_id(tags[kind][0])], "remove")
                app.edit_tags(ids, [app.tag_id(tags[kind][1])], "add")
                continue
            try:                              # resurfaced swaps never fail the run: retried next run
                app.edit_tags(ids, [app.tag_id(tags[kind][0])], "remove")
                app.edit_tags(ids, [app.tag_id(tags[kind][1])], "add")
            except ApiError as e:
                resurfaced_error = f"{name}:{e.status or 'transport'}"
                log.error("resurface: rotating out in %s failed (HTTP %s); retried next run", name, e.status)
                unmark.pop(name, None)        # still tagged: not unmarked; the next run tries again
        if any(unmark.values()):
            at = now or time.time()
            with db.conn:
                for rid in (x for ids in unmark.values() for x in ids):
                    rs.mark_unmarked(db.conn, rid, at, "rotation")
    out = {"rotated_out": sum(len(v) for v in retire.values()),
           "resurfaced_rotated_out": sum(len(v) for (k, _), v in retire.items() if k == "resurfaced")}
    if resurfaced_error:
        out["resurfaced_rotation_error"] = resurfaced_error
    return out


def withdraw_resurfaced(cfg: Config, db: DB, snap: dict, radarr: Radarr, sonarr: Sonarr, *,
                        kids: set[tuple[str, int]] | None, blocks: set[tuple[str, int]] | None, dry_run: bool,
                        now: float | None = None, kids_rating_keys: set[str] | None = None) -> dict:
    """Every live run, whatever the switch says (R1.6, R7.3: "off" only stops new ones), after the rules load:
    - a currently resurfaced title that's now kids-labelled (by TMDB id or Plex key) or blocked by an owner rule
      moves to the past tag early (`unmarked_why` kids / block);
    - a recorded title whose Arr entry is gone is marked `entry_gone` (no Arr call);
    - an entry tagged `resurfaced` with no record at all (an orphan, e.g. a mark whose DB write failed) gets
      the tag removed, and is reported.
    Decisions first, then the Arr calls (each app on its own: one failing keeps the other's), then one DB
    write for what succeeded: no transaction is open during a network call. Unknown kids labels or blocks
    (None) withdraw nothing for that reason. A dry run only counts. Raises nothing it can report instead."""
    from . import resurface_store as rs
    r = cfg.resurface
    now = now or time.time()
    radarr_ids = {m["id"]: m for m in snap["radarr"]}
    sonarr_ids = {s["id"]: s for s in snap["sonarr"]}
    current = rs.resurfaced_rows(db.conn, current_only=True)
    every = rs.resurfaced_rows(db.conn)
    out: dict[str, Any] = {"withdrawn_kids": 0, "withdrawn_block": 0, "entry_gone": 0, "orphans": 0}
    gone: list[int] = []
    early: dict[str, list[tuple[int, int, str]]] = defaultdict(list)   # app -> [(rec id, arr id, why)]
    recorded = {("movie" if row["media_type"] == "movie" else "tv", row["arr_id"]) for row in every}
    krks = kids_rating_keys or set()
    # a title can be in two sections: a label on either Plex key counts (the pick stores only the first key)
    labelled = {(("movie" if role in ("movies", "anime_movies") else "tv"), it.get("tmdb_id"))
                for role, items in (snap.get("library") or {}).items() for it in items
                if str(it.get("rating_key")) in krks and it.get("tmdb_id")}
    for row in current:
        key = (row["media_type"], row["tmdb_id"])
        entries = radarr_ids if row["media_type"] == "movie" else sonarr_ids
        if row["arr_id"] not in entries:
            gone.append(row["id"])
            continue
        is_kids = kids is not None and (key in kids or (row["plex_rating_key"] or "") in krks or key in labelled)
        why = "kids" if is_kids else "block" if blocks is not None and key in blocks else None
        if why:
            early["radarr" if row["media_type"] == "movie" else "sonarr"].append((row["id"], row["arr_id"], why))
    orphans = {"radarr": [m["id"] for m in snap["radarr"] if r.tag in m["tags"] and ("movie", m["id"]) not in recorded],
               "sonarr": [s["id"] for s in snap["sonarr"] if r.tag in s["tags"] and ("tv", s["id"]) not in recorded]}
    out["entry_gone"] = len(gone)
    out["withdrawn_kids"] = sum(w == "kids" for v in early.values() for _, _, w in v)
    out["withdrawn_block"] = sum(w == "block" for v in early.values() for _, _, w in v)
    out["orphans"] = len(orphans["radarr"]) + len(orphans["sonarr"])
    if out["orphans"]:
        log.warning("resurface: %d entries carry the %s tag with no record; removing the tag", out["orphans"], r.tag)
    if dry_run:
        return out
    done: list[tuple[int, str]] = [(rid, "entry_gone") for rid in gone]
    errors = []
    for name, app in (("radarr", radarr), ("sonarr", sonarr)):
        try:
            ids = [a for _, a, _ in early[name]]
            if ids:
                app.edit_tags(ids, [app.tag_id(r.tag)], "remove")
                app.edit_tags(ids, [app.tag_id(r.past_tag)], "add")
                done += [(rid, why) for rid, _, why in early[name]]
            if orphans[name]:
                app.edit_tags(orphans[name], [app.tag_id(r.tag)], "remove")
        except ApiError as e:
            errors.append(f"{name}:{e.status or 'transport'}")
            log.error("resurface: withdrawal in %s failed (HTTP %s); retried next run", name, e.status)
    if done:
        with db.conn:
            for rid, why in done:
                rs.mark_unmarked(db.conn, rid, now, why)
    if errors:
        out["error"] = ", ".join(errors)
    return out
