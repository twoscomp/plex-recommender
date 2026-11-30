"""Each run, before picking (design §4.7): import tracking, conversion, TV promotion, collection rotation."""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections import defaultdict

from .act import PAST_TAG
from .baseline import first_import
from .clients.arr import Radarr, Sonarr
from .clients.base import ApiError
from .config import Config
from .db import DB

log = logging.getLogger(__name__)
DAY = 86400


def _ts(iso: str | None) -> float | None:
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() if iso else None


def _write(db: DB, sql: str, params: tuple, dry_run: bool = False) -> None:
    """One statement, committed at once: never hold the write lock across the Arr calls in this loop.
    A dry run computes and reports everything but writes no status change."""
    if dry_run:
        return
    db.conn.execute(sql, params)
    db.conn.commit()


def update(cfg: Config, db: DB, snap: dict, radarr: Radarr, sonarr: Sonarr, dry_run: bool, now: float | None = None) -> dict:
    now = now or time.time()
    lc = cfg.lifecycle
    rows = db.conn.execute("SELECT * FROM recommendation").fetchall()
    radarr_by_id = {m["id"]: m for m in snap["radarr"]}
    sonarr_by_id = {s["id"]: s for s in snap["sonarr"]}
    stats = defaultdict(int)
    found_imports: dict[int, float] = {}         # imports found this pass (a dry run doesn't write them)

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
                _write(db, "UPDATE recommendation SET imported_at=?, status='imported' WHERE id=?", (imported, rid), dry_run)
                status = "imported"
                stats["newly_imported"] += 1
                found_imports[rid] = imported
            elif status == "added" and now - r["added_at"] > lc.download_grace_days * DAY:
                _write(db, "UPDATE recommendation SET status='failed_download' WHERE id=?", (rid,), dry_run)
                status = "failed_download"
                stats["failed_download"] += 1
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
                # promote before recording: if the process dies in between, the next run still promotes
                if r["media_type"] == "tv" and not dry_run:
                    _promote(sonarr, r["arr_id"], r["title"])
                    stats["promoted"] += 1
                _write(db, "UPDATE recommendation SET status='converted' WHERE id=?", (rid,), dry_run)
                stats["converted"] += 1
            elif now > window_end:
                _write(db, "UPDATE recommendation SET status='not_converted' WHERE id=?", (rid,), dry_run)
                stats["not_converted"] += 1

    stats.update(rotate(cfg, db, snap, radarr, sonarr, dry_run, found_imports))
    return dict(stats)


def _season1_size(sonarr: Sonarr, series_id: int) -> int | None:
    try:
        s = sonarr.one(series_id)
    except ApiError:
        return None
    s1 = next((x for x in s.get("seasons", []) if x["seasonNumber"] == 1), None)
    return (s1 or {}).get("statistics", {}).get("totalEpisodeCount")


def _promote(sonarr: Sonarr, series_id: int, title: str) -> None:
    """Season 1 converted: monitor every season and search."""
    try:
        s = sonarr.one(series_id)
        for season in s["seasons"]:
            if season["seasonNumber"] > 0:
                season["monitored"] = True
        sonarr.update(s)
        sonarr.search_series(series_id)
        log.info("promoted %s: all seasons monitored", title)
    except ApiError as e:
        log.error("could not promote %s: %s", title, e)


def rotate(cfg: Config, db: DB, snap: dict, radarr: Radarr, sonarr: Sonarr, dry_run: bool,
           found_imports: dict[int, float] | None = None) -> dict:
    """Keep the `recommended` tag on the newest N imported picks per library; older -> recommended-past.
    `found_imports` (id -> imported_at) adds imports found this pass, so a dry run reports what a live
    run would rotate (live runs have already written them)."""
    tag = cfg.output.tags[0]
    have_tag = {("movie", m["id"]) for m in snap["radarr"] if tag in m["tags"]} | \
               {("tv", s["id"]) for s in snap["sonarr"] if tag in s["tags"]}
    found_imports = found_imports or {}
    rows = [{"lane": r["lane"], "media_type": r["media_type"], "arr_id": r["arr_id"], "title": r["title"],
             "imported_at": r["imported_at"] or found_imports.get(r["id"])}
            for r in db.conn.execute("SELECT id, lane, media_type, arr_id, title, imported_at FROM recommendation")]
    rows = [r for r in rows if r["imported_at"] is not None]
    by_lane = defaultdict(list)
    for r in rows:
        by_lane[r["lane"]].append(r)
    retire = {"radarr": [], "sonarr": []}
    for lane, items in by_lane.items():
        items.sort(key=lambda r: (-r["imported_at"], r["arr_id"]))
        for r in items[cfg.output.collection_size:]:
            if (r["media_type"], r["arr_id"]) in have_tag:
                retire["radarr" if r["media_type"] == "movie" else "sonarr"].append(r["arr_id"])
                log.info("rotating out of the collection: %s (%s)", r["title"], lane)
    if not dry_run:
        for name, app in (("radarr", radarr), ("sonarr", sonarr)):
            if retire[name]:
                app.edit_tags(retire[name], [app.tag_id(tag)], "remove")
                app.edit_tags(retire[name], [app.tag_id(PAST_TAG)], "add")
    return {"rotated_out": len(retire["radarr"]) + len(retire["sonarr"])}
