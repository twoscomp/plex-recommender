"""Phase 4: add picks to Radarr/Sonarr (design §4.6). Nothing here runs in a dry run."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from .clients.arr import Radarr, Sonarr
from .clients.base import ApiError
from .config import Config
from .db import DB
from .pipeline import LaneResult, quality_profile
from .profile import ASIAN, lang_bucket

log = logging.getLogger(__name__)
PAST_TAG = "recommended-past"
FAILED_TAG = "recommended-failed"     # a pick that never downloaded: unmonitored, kept (owner decision D1)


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
        tags[name] = {t: app.tag_id(t) for t in [*cfg.output.tags, PAST_TAG, FAILED_TAG, "asia"]}
    return {"profiles": profiles, "tags": tags}


def add_picks(cfg: Config, results: list[LaneResult], radarr: Radarr, sonarr: Sonarr, db: DB,
              run_id: int, pre: dict) -> list[dict]:
    added = []
    for r in results:
        for s in r.picks:
            a = add_one(cfg, r.lane, s, radarr, sonarr, db, run_id, pre)
            if a:
                added.append(a)
    return added


def add_one(cfg: Config, lane_name: str, s: Any, radarr: Radarr, sonarr: Sonarr, db: DB, run_id: int,
            pre: dict, *, slot: str | None = None) -> dict | None:
    """Add one scored title to its lane's Arr (searching at once) and record it. None if it was skipped
    (already there, not on TVDB) or the Arr refused. `slot` marks a replacement in the added list."""
    lane = cfg.output.lanes[lane_name]
    tagmap = pre["tags"][lane.app]
    d = s.details
    tags = [tagmap[t] for t in cfg.output.tags]
    if not lane_name.startswith("anime") and lang_bucket(d) in ASIAN:
        tags.append(tagmap["asia"])
    profile_id = pre["profiles"][lane.app][quality_profile(cfg, s)]
    tvdb = (d.get("external_ids") or {}).get("tvdb_id")
    try:
        if lane.app == "radarr":
            body = radarr.lookup(s.c.tmdb_id)
            if body.get("id"):
                log.warning("skip %s: already in Radarr", s.c.title)
                return None
            body.update(qualityProfileId=profile_id, rootFolderPath=lane.root, monitored=True,
                        minimumAvailability="released", tags=tags,
                        addOptions={"searchForMovie": True})
            res = radarr.add(body)
        else:
            body = sonarr.lookup(tvdb)
            if body is None or body.get("id"):
                log.warning("skip %s: %s", s.c.title, "not on TVDB" if body is None else "already in Sonarr")
                return None
            body.update(qualityProfileId=profile_id, rootFolderPath=lane.root, monitored=True,
                        seriesType=lane.series_type or "standard", seasonFolder=True, tags=tags,
                        addOptions={"monitor": lane.monitor or "firstSeason",
                                    "searchForMissingEpisodes": True})
            res = sonarr.add(body)
    except ApiError as e:
        log.error("could not add %s (%s): %s", s.c.title, lane_name, e)
        return None
    cur = db.conn.execute(
        """INSERT OR IGNORE INTO recommendation
           (run_id, lane, media_type, tmdb_id, tvdb_id, title, year, score, sources, reason, features,
            added_at, arr_id, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'added')""",
        (run_id, lane_name, s.c.media_type, s.c.tmdb_id, tvdb, s.c.title, s.c.year, s.score,
         json.dumps(sorted(s.c.sources)), s.reason, json.dumps(s.features), time.time(), res["id"]))
    db.conn.commit()
    # an ignored insert (the title was recorded before) gets no rec_id: the grab check never judges it
    rec_id = cur.lastrowid if cur.rowcount == 1 else None
    log.info("added %s (%s) to %s as id %s%s", s.c.title, s.c.year, lane.app, res["id"],
             f" ({slot})" if slot else "")
    out = {"lane": lane_name, "media_type": s.c.media_type, "tmdb_id": s.c.tmdb_id, "title": s.c.title,
           "year": s.c.year, "app": lane.app, "id": res["id"],
           "profile": quality_profile(cfg, s), "rec_id": rec_id}
    if slot:
        out["slot"] = slot
    return out


def retire_failed(cfg: Config, app: Radarr | Sonarr, arr_id: int) -> None:
    """A pick that never downloaded: unmonitor its entry (no more searches) and move it from the engine's tags
    to `recommended-failed`. Nothing is deleted (D1). Raises ApiError; the caller keeps the row `added` then."""
    app.set_monitored([arr_id], False)
    app.edit_tags([arr_id], [app.tag_id(t) for t in cfg.output.tags], "remove")
    app.edit_tags([arr_id], [app.tag_id(FAILED_TAG)], "add")


# --- resurface (plan §2.6): tag an existing entry, never add, search or change anything else -----------------

def _season1_ok(series: dict) -> bool:
    for s in series.get("seasons") or []:
        if s.get("seasonNumber") == 1:
            st = s.get("statistics") or {}
            total = st.get("totalEpisodeCount") or 0
            return total > 0 and (st.get("episodeFileCount") or 0) >= total
    return False


def _shape(entry: dict) -> dict:
    """What tagging must not change (R3.2): monitoring, quality profile, path, season monitoring."""
    return {"monitored": entry.get("monitored"), "qualityProfileId": entry.get("qualityProfileId"),
            "path": entry.get("path"), "rootFolderPath": entry.get("rootFolderPath"),
            "seasons": sorted((s.get("seasonNumber"), bool(s.get("monitored"))) for s in entry.get("seasons") or [])}


def mark_resurfaced(cfg: Config, outcome: Any, radarr: Radarr, sonarr: Sonarr, store: Any, run_id: int,
                    now: float | None = None) -> list[dict]:
    """Live runs only, after `add_picks`: for each chosen title, re-check its Arr entry (still there, same
    title, still playable, no engine tag), add the `resurfaced` tag with the editor endpoint (only ids, tags
    and applyTags are sent), read it back and compare what must not change, then record the recommendation.
    Arr first, then one DB write. A failure leaves the title unrecorded (eligible again later) and the run
    goes on. Returns one result per choice: {key, outcome: marked | mark_failed, reason, diff, rec_id}."""
    from . import resurface_store as rs
    now = now or time.time()
    r = cfg.resurface
    results: list[dict] = []
    for ch in outcome.choices:
        e = ch.eligible
        movie = e.media_type == "movie"
        app = radarr if movie else sonarr
        get = radarr.movie if movie else sonarr.one
        res: dict = {"key": e.key, "title": e.title, "outcome": "mark_failed", "reason": None, "diff": None,
                     "rec_id": None}
        tagged = False
        try:
            try:
                before = get(e.arr_id)
            except ApiError as ex:
                if ex.status == 404:
                    res["reason"] = "entry_gone"
                    results.append(res)
                    continue
                raise
            labels = app.tags()
            names = {labels.get(t, str(t)) for t in before.get("tags") or []}
            same = before.get("tmdbId") == e.tmdb_id or (not movie and e.tvdb_id and before.get("tvdbId") == e.tvdb_id)
            if not same:
                res["reason"] = "entry_gone"
            elif not (before.get("hasFile") if movie else _season1_ok(before)):
                res["reason"] = "no_file"
            elif names & {"recommended", "recommended-past", r.tag, r.past_tag}:
                res["reason"] = "tagged"
            if res["reason"]:
                results.append(res)
                continue
            tid = app.tag_id(r.tag, create=True)
            app.edit_tags([e.arr_id], [tid], "add")
            tagged = True
            try:
                after = get(e.arr_id)
            except ApiError:                  # the tag went on: record it, say the check couldn't run
                after = None
                res["diff"] = ["post_check_unavailable"]
                log.warning("resurface: %s tagged, but the read-back failed; recorded without the check", e.title)
            if after is not None:
                diff = {k: (v, _shape(after)[k]) for k, v in _shape(before).items() if _shape(after)[k] != v}
                if set(after.get("tags") or []) != set(before.get("tags") or []) | {tid}:
                    diff["tags"] = (sorted(before.get("tags") or []), sorted(after.get("tags") or []))
                if diff:                      # reported loudly; the tag stays (undoing it could do more harm)
                    log.error("resurface: tagging %s changed more than its tags: %s", e.title, sorted(diff))
                    res["diff"] = sorted(diff)
        except ApiError as ex:
            res["reason"] = f"api_error:{ex.status or 'transport'}"     # never str(ex): it can carry a body
            log.warning("resurface: marking %s failed (%s)", e.title, res["reason"])
            results.append(res)
            continue
        except (KeyError, TypeError, AttributeError) as ex:
            if not tagged:
                res["reason"] = f"shape:{type(ex).__name__}"
                log.warning("resurface: marking %s failed (unexpected response shape)", e.title)
                results.append(res)
                continue
            res["diff"] = ["post_check_unavailable"]   # the tag is on: record it rather than leave an orphan
            log.warning("resurface: %s tagged, but the read-back was unexpected; recorded without the check", e.title)
        s = ch.scored
        pick = rs.Pick(run_id=run_id, lane=e.lane, media_type=e.media_type, tmdb_id=e.tmdb_id, title=e.title,
                       score=s.score, reason=s.reason, features=dict(s.features), arr_id=e.arr_id,
                       cycle_pos=ch.cycle_pos, lane_wanted=ch.lane_wanted, source=e.source, marked_at=now,
                       tvdb_id=e.tvdb_id, year=e.year, requested_by=list(e.requesters),
                       plex_rating_key=e.rating_keys[0] if e.rating_keys else None, plex_added_at=e.added_at,
                       maintainerr=e.maintainerr)
        try:
            res["rec_id"] = store.write_now(lambda c, p=pick: rs.record_pick(c, p))
            res["outcome"] = "marked"
        except Exception as ex:  # noqa: BLE001 - the tag is on; the orphan sweep reports it next run
            res["reason"] = f"db:{type(ex).__name__}"
            log.error("resurface: %s tagged but not recorded (%s); the next run's sweep reports it", e.title,
                      type(ex).__name__)
        results.append(res)
    return results
