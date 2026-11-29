"""One cycle: profile -> discover -> score -> select, per lane. Phase 3 stops before adding anything."""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass

from .clients.tmdb import Tmdb
from .config import Config
from .db import DB
from .discover import discover_lane
from .lanes import LANES
from .llm import LlmSource
from .profile import TasteProfile, build_profiles
from .score import Scored, build_exclusions, score_lane, select

log = logging.getLogger(__name__)


@dataclass
class LaneResult:
    lane: str
    profile: TasteProfile
    picks: list[Scored]
    ranked: list[Scored]
    drops: dict
    candidates: int
    llm: dict


def run_cycle(cfg: Config, snap: dict, tmdb: Tmdb, db: DB, llm: LlmSource | None,
              today: dt.date | None = None) -> list[LaneResult]:
    today = today or dt.date.fromisoformat(snap["collected_at"][:10])
    h = cfg.history
    profiles = build_profiles(snap, tmdb, half_life_days=h.half_life_days, user_cap=h.user_cap,
                              seeds_per_lane=h.seeds_per_lane)
    ex = build_exclusions(snap, db.recommended_keys(), cfg.filters.watched_pct)
    results = []
    for lane in LANES:
        lane_cfg = cfg.output.lanes.get(lane)
        if lane_cfg is None or lane_cfg.cap <= 0:
            continue
        profile = profiles[lane]
        sugg, llm_stats = llm.suggestions(lane, profile) if llm else ([], {"error": "disabled"})
        cands = discover_lane(lane, profile, tmdb, cfg, sugg, today)
        ranked, drops = score_lane(lane, cands, profile, tmdb, ex, cfg, today)
        picks = select(ranked, lane_cfg.cap, cfg.scoring.diversity_lambda, lane_cfg.new_release_slots)
        llm_stats["survived_filters"] = sum("llm" in s.c.sources for s in ranked)
        llm_stats["picked"] = sum("llm" in s.c.sources for s in picks)
        log.info("lane %s: %d candidates -> %d after filters -> %d picks", lane, len(cands), len(ranked), len(picks))
        results.append(LaneResult(lane, profile, picks, ranked, dict(drops), len(cands), llm_stats))
    return results


def quality_profile(cfg: Config, s: Scored) -> str:
    lane = cfg.output.lanes[s.c.lane]
    if lane.app == "sonarr" and s.c.tmdb_id in cfg.output.uhd_shows:
        return cfg.output.uhd_show_profile
    return lane.profile
