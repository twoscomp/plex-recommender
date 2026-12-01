"""Phase 1: gather every input the engine needs into one JSON-serializable snapshot."""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections import Counter
from dataclasses import dataclass

from .clients.arr import Radarr, Sonarr
from .clients.plex import Plex, PlexProvider, external_ids
from .clients.seerr import Seerr
from .clients.tautulli import Tautulli
from .clients.tmdb import Tmdb
from .config import Config, Secrets
from .db import DB
from .ids import Resolver, norm_title

log = logging.getLogger(__name__)

YEAR_SUFFIX = re.compile(r"\s*\((\d{4})\)\s*$")
KIDS_LABEL = "maintainerr_keep_kids"
ROLE_MEDIA = {"movies": "movie", "anime_movies": "movie", "tv": "tv", "anime": "tv"}


@dataclass
class Clients:
    tautulli: Tautulli
    plex: Plex
    provider: PlexProvider
    seerr: Seerr
    radarr: Radarr
    sonarr: Sonarr
    tmdb: Tmdb

    @classmethod
    def build(cls, cfg: Config, secrets: Secrets, db: DB) -> "Clients":
        u = cfg.urls
        return cls(
            tautulli=Tautulli(u.tautulli, secrets.tautulli_api_key),
            plex=Plex(u.plex, secrets.plex_token),
            provider=PlexProvider(secrets.plex_token),
            seerr=Seerr(u.seerr, secrets.seerr_api_key),
            radarr=Radarr(u.radarr, secrets.radarr_api_key),
            sonarr=Sonarr(u.sonarr, secrets.sonarr_api_key),
            tmdb=Tmdb(secrets.tmdb_api_key, db),
        )


def _tmdb_of(ext: dict[str, str]) -> int | None:
    return int(ext["tmdb"]) if ext.get("tmdb", "").isdigit() else None


def collect_kids(cfg: Config, plex: Plex, resolver: Resolver | None = None) -> tuple[dict | None, str | None]:
    """The kids-labelled titles (M3.6): ({"keys": [[media_type, tmdb_id], ...], "unresolved": n}, None), or
    (None, error type) if Plex can't list them. Each item is resolved the way its plays are
    (`Resolver.resolve_item`), so a show Plex knows only by TVDB id is still matched; an item whose lookup
    fails counts as unresolved, never dropping the whole list. Fail open (G1): without the list the run goes
    on without the kids rule and the report says so; an empty list means "checked, none", never "unknown"."""
    keys: set[tuple[str, int]] = set()
    unresolved = 0
    try:
        for sid, role in sorted(cfg.plex_sections.items()):
            mt = ROLE_MEDIA.get(role)
            if mt is None:
                continue
            for it in plex.labelled_items(sid, KIDS_LABEL):
                tid = _tmdb_of(external_ids(it))
                if tid is None and resolver is not None:
                    try:
                        r = resolver.resolve_item(it, mt)
                        tid = r.tmdb_id if r else None
                    except Exception as e:  # noqa: BLE001 - one item, not the list
                        log.warning("kids item lookup failed (%s)", type(e).__name__)
                if tid is None:
                    unresolved += 1               # can't be matched to plays: reported
                else:
                    keys.add((mt, tid))
    except Exception as e:  # noqa: BLE001 - fail open, reported
        log.warning("kids labels not read (%s): the run goes on without the kids rule", type(e).__name__)
        return None, type(e).__name__
    log.info("kids labels: %d titles (%d without a TMDB id)", len(keys), unresolved)
    return {"keys": sorted([list(k) for k in keys]), "unresolved": unresolved}, None


def collect(cfg: Config, c: Clients, db: DB, today: dt.date | None = None) -> dict:
    today = today or dt.date.today()

    # --- library (what's in Plex now) --------------------------------------------
    library_ext: dict[str, dict[str, str]] = {}
    library: dict[str, list[dict]] = {}
    for sid, role in sorted(cfg.plex_sections.items()):
        items = c.plex.section_items(sid)
        library[role] = []
        for it in items:
            ext = external_ids(it)
            library_ext[str(it["ratingKey"])] = ext
            library[role].append({
                "rating_key": str(it["ratingKey"]), "title": it["title"], "year": it.get("year"),
                "tmdb_id": _tmdb_of(ext), "tvdb_id": ext.get("tvdb"),
                "user_rating": it.get("userRating"),  # owner's star rating (0-10), if any
            })
        log.info("plex section %s (%s): %d items", sid, role, len(items))

    # --- arr state ---------------------------------------------------------------
    rtags, stags = c.radarr.tags(), c.sonarr.tags()
    radarr = [{
        "id": m["id"], "tmdb_id": m["tmdbId"], "title": m["title"], "year": m.get("year"),
        "tags": sorted(rtags.get(t, str(t)) for t in m["tags"]), "added": m["added"],
        "has_file": m["hasFile"], "file_added": (m.get("movieFile") or {}).get("dateAdded"),
        "size": m.get("sizeOnDisk", 0),
    } for m in c.radarr.movies()]
    sonarr = [{
        "id": s["id"], "tmdb_id": s.get("tmdbId") or None, "tvdb_id": s["tvdbId"], "title": s["title"],
        "year": s.get("year"), "tags": sorted(stags.get(t, str(t)) for t in s["tags"]), "added": s["added"],
        "size": (s.get("statistics") or {}).get("sizeOnDisk", 0),
    } for s in c.sonarr.series()]
    exclusions = {
        "movie": sorted({e["tmdbId"] for e in c.radarr.exclusions() if e.get("tmdbId")}),
        "tv_tvdb": sorted({e["tvdbId"] for e in c.sonarr.exclusions() if e.get("tvdbId")}),
    }
    log.info("radarr %d movies, sonarr %d series, exclusions %d/%d",
             len(radarr), len(sonarr), len(exclusions["movie"]), len(exclusions["tv_tvdb"]))

    # --- seerr requests ------------------------------------------------------------
    requests = []
    for r in c.seerr.requests():
        media = r.get("media") or {}
        if not media.get("tmdbId"):
            continue
        by = r.get("requestedBy") or {}
        requests.append({
            "tmdb_id": media["tmdbId"], "media_type": "tv" if r["type"] == "tv" else "movie",
            "user": by.get("plexUsername") or by.get("displayName") or str(by.get("id")),
            "created_at": r["createdAt"], "status": r["status"],
        })
    log.info("seerr: %d requests", len(requests))

    # --- plays ---------------------------------------------------------------------
    arr_titles: dict[tuple[str, str, int | None], int] = {}
    for m in radarr:
        arr_titles[("movie", norm_title(m["title"]), m["year"])] = m["tmdb_id"]
    for s in sonarr:
        if s["tmdb_id"]:
            bare = YEAR_SUFFIX.sub("", s["title"])
            arr_titles[("tv", norm_title(bare), None)] = s["tmdb_id"]
            arr_titles[("tv", norm_title(s["title"]), None)] = s["tmdb_id"]
    resolver = Resolver(db, c.provider, c.tmdb, library_ext, arr_titles)

    after = (today - dt.timedelta(days=cfg.history.days)).isoformat()
    plays, unresolved = [], Counter()
    stats = Counter()
    for sid, role in sorted(cfg.plex_sections.items()):
        rows = c.tautulli.history(sid, after)
        log.info("tautulli section %s (%s): %d plays", sid, role, len(rows))
        for p in rows:
            if p.get("live"):
                continue
            weight = p.get("play_duration") or p.get("duration") or 0
            res = resolver.resolve_play(p)
            stats["plays"] += 1
            stats["seconds"] += weight
            if res is None:
                stats["unresolved_plays"] += 1
                stats["unresolved_seconds"] += weight
                unresolved[p["grandparent_title"] or p["title"]] += weight
                continue
            stats[f"via:{res.source}"] += 1
            plays.append({
                "user_id": p["user_id"], "user": p["user"], "role": role,
                "friendly_name": p.get("friendly_name") or None,     # Tautulli's display name (T24b)
                "tmdb_id": res.tmdb_id, "media_type": res.media_type,
                "date": p["date"], "percent_complete": p["percent_complete"],
                "watched_status": p.get("watched_status"),
                "season": p.get("parent_media_index") or None, "episode": p.get("media_index") or None,
                "episode_key": str(p["rating_key"]) if p["media_type"] == "episode" else None,
                "seconds": weight,
            })

    resolution = {
        "plays": stats["plays"],
        "resolved_pct_by_plays": round(100 * (1 - stats["unresolved_plays"] / max(1, stats["plays"])), 1),
        "resolved_pct_by_time": round(100 * (1 - stats["unresolved_seconds"] / max(1, stats["seconds"])), 1),
        "sources": {k[4:]: v for k, v in sorted(stats.items()) if k.startswith("via:")},
        "top_unresolved_by_time": [t for t, _ in unresolved.most_common(25)],
    }
    log.info("resolution: %s%% of watch time (%s%% of plays)",
             resolution["resolved_pct_by_time"], resolution["resolved_pct_by_plays"])

    kids, kids_error = collect_kids(cfg, c.plex, resolver)
    out = {
        "collected_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "history_after": after,
        "library": library,
        "radarr": radarr,
        "sonarr": sonarr,
        "exclusions": exclusions,
        "requests": requests,
        "plays": plays,
        "resolution": resolution,
        "kids": kids,                         # None = the labels couldn't be read (see kids_error)
    }
    if kids_error:
        out["kids_error"] = kids_error
    return out
