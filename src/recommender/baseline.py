"""Watch rate of a group of Radarr movies, measured the way AI picks will be (design §6).

A movie counts once its file has been in the library for `window` days. It is *converted* if any
user played it to >= 50% within `window` days of the first import. The "ever" variant ignores the
window, which is what the 46% figure in the design doc measured.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections import defaultdict

from .clients.arr import Radarr
from .db import DB

log = logging.getLogger(__name__)

IMPORT_EVENTS = {"downloadFolderImported", "movieFolderImported"}


def _ts(iso: str) -> float:
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def first_import(radarr: Radarr, db: DB, movie: dict) -> float | None:
    key = f"radarr-first-import:{movie['id']}"
    hit = db.cache_get(key, None)
    if hit is not None:
        return hit
    events = [e for e in radarr.movie_history(movie["id"]) if e.get("eventType") in IMPORT_EVENTS]
    ts = min((_ts(e["date"]) for e in events), default=None)
    if ts is None and movie.get("file_added"):
        ts = _ts(movie["file_added"])  # history cleaned or manual import: best available
    if ts is not None:
        db.cache_put(key, ts)
    return ts


def watch_rate(movies: list[dict], plays: list[dict], radarr: Radarr, db: DB,
               window_days: int = 60, now: float | None = None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc).timestamp()
    window = window_days * 86400
    finishes = defaultdict(list)  # tmdb_id -> [(date, user)]
    for p in plays:
        if p["media_type"] == "movie" and p["percent_complete"] >= 50:
            finishes[p["tmdb_id"]].append((p["date"], p["user"]))

    resolved = conv = ever = 0
    never_imported = 0
    for m in movies:
        imp = first_import(radarr, db, m)
        if imp is None:
            never_imported += 1
            continue
        if now - imp < window:
            continue
        resolved += 1
        f = finishes.get(m["tmdb_id"], [])
        if any(imp <= d <= imp + window for d, _ in f):
            conv += 1
        if f:
            ever += 1
    return {
        "movies": len(movies), "resolved": resolved, "never_imported": never_imported,
        "converted_in_window": conv, "converted_ever": ever,
        "rate_in_window_pct": round(100 * conv / resolved, 1) if resolved else None,
        "rate_ever_pct": round(100 * ever / resolved, 1) if resolved else None,
        "window_days": window_days,
    }
