"""Phase 4: add picks to Radarr/Sonarr (design §4.6). Nothing here runs in a dry run."""

from __future__ import annotations

import json
import logging
import time

from .clients.arr import Radarr, Sonarr
from .clients.base import ApiError
from .config import Config
from .db import DB
from .pipeline import LaneResult, quality_profile
from .profile import ASIAN, lang_bucket

log = logging.getLogger(__name__)
PAST_TAG = "recommended-past"


class Preflight(RuntimeError):
    pass


def preflight(cfg: Config, radarr: Radarr, sonarr: Sonarr) -> dict:
    """Check every configured root folder and profile exists before anything is added."""
    apps = {"radarr": radarr, "sonarr": sonarr}
    profiles = {name: app.quality_profiles() for name, app in apps.items()}
    roots = {name: app.root_folders() for name, app in apps.items()}
    problems = []
    for lane, l in cfg.output.lanes.items():
        if l.cap <= 0:
            continue
        if l.profile not in profiles[l.app]:
            problems.append(f"{lane}: {l.app} has no quality profile '{l.profile}'")
        if l.root.rstrip("/") not in roots[l.app]:
            problems.append(f"{lane}: {l.app} has no root folder '{l.root}'")
    if cfg.output.uhd_shows and cfg.output.uhd_show_profile not in profiles["sonarr"]:
        problems.append(f"sonarr has no quality profile '{cfg.output.uhd_show_profile}'")
    if problems:
        raise Preflight("; ".join(problems))
    tags = {}
    for name, app in apps.items():
        tags[name] = {t: app.tag_id(t) for t in [*cfg.output.tags, PAST_TAG, "asia"]}
    return {"profiles": profiles, "tags": tags}


def add_picks(cfg: Config, results: list[LaneResult], radarr: Radarr, sonarr: Sonarr, db: DB,
              run_id: int, pre: dict) -> list[dict]:
    added = []
    for r in results:
        lane = cfg.output.lanes[r.lane]
        app = radarr if lane.app == "radarr" else sonarr
        tagmap = pre["tags"][lane.app]
        for s in r.picks:
            d = s.details
            tags = [tagmap[t] for t in cfg.output.tags]
            if not r.lane.startswith("anime") and lang_bucket(d) in ASIAN:
                tags.append(tagmap["asia"])
            profile_id = pre["profiles"][lane.app][quality_profile(cfg, s)]
            tvdb = (d.get("external_ids") or {}).get("tvdb_id")
            try:
                if lane.app == "radarr":
                    body = radarr.lookup(s.c.tmdb_id)
                    if body.get("id"):
                        log.warning("skip %s: already in Radarr", s.c.title)
                        continue
                    body.update(qualityProfileId=profile_id, rootFolderPath=lane.root, monitored=True,
                                minimumAvailability="released", tags=tags,
                                addOptions={"searchForMovie": True})
                    res = radarr.add(body)
                else:
                    body = sonarr.lookup(tvdb)
                    if body is None or body.get("id"):
                        log.warning("skip %s: %s", s.c.title, "not on TVDB" if body is None else "already in Sonarr")
                        continue
                    body.update(qualityProfileId=profile_id, rootFolderPath=lane.root, monitored=True,
                                seriesType=lane.series_type or "standard", seasonFolder=True, tags=tags,
                                addOptions={"monitor": lane.monitor or "firstSeason",
                                            "searchForMissingEpisodes": True})
                    res = sonarr.add(body)
            except ApiError as e:
                log.error("could not add %s (%s): %s", s.c.title, r.lane, e)
                continue
            db.conn.execute(
                """INSERT OR IGNORE INTO recommendation
                   (run_id, lane, media_type, tmdb_id, tvdb_id, title, year, score, sources, reason, features,
                    added_at, arr_id, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'added')""",
                (run_id, r.lane, s.c.media_type, s.c.tmdb_id, tvdb, s.c.title, s.c.year, s.score,
                 json.dumps(sorted(s.c.sources)), s.reason, json.dumps(s.features), time.time(), res["id"]))
            db.conn.commit()
            log.info("added %s (%s) to %s as id %s", s.c.title, s.c.year, lane.app, res["id"])
            added.append({"lane": r.lane, "title": s.c.title, "year": s.c.year, "app": lane.app, "id": res["id"],
                          "profile": quality_profile(cfg, s)})
    return added
