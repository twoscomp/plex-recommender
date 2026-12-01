"""One cycle: profile -> discover -> score -> select, per lane. Phase 3 stops before adding anything."""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field

from .clients.tmdb import Tmdb
from .config import Config
from .db import DB
from .discover import Candidate, discover_lane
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
    # lineage: every candidate the lane saw (incl. those cut by the pool cap), and the LLM
    # suggestions used, so a run can be persisted and replayed (T12)
    all_candidates: list[Candidate] = field(default_factory=list)
    suggestions: list[dict] = field(default_factory=list)
    # the cycle-wide inputs actually used (shared by the cycle's lanes): persist these, don't re-read
    # them after the run (by then this run's own picks are in `recommendation`)
    inputs: dict = field(default_factory=dict)

    def outcomes(self) -> list[tuple[Candidate, str, Scored | None]]:
        """(candidate, picked | ranked | dropped, its Scored if it survived the filters)."""
        scored = {s.c.key: s for s in self.ranked}
        picked = {s.c.key for s in self.picks}
        out = []
        for c in self.all_candidates:
            s = scored.get(c.key)
            out.append((c, "picked" if c.key in picked else "ranked" if s else "dropped", s))
        return out


def run_cycle(cfg: Config, snap: dict, tmdb: Tmdb, db: DB, llm: LlmSource | None,
              today: dt.date | None = None, *, recommended: set[tuple[str, int]] | None = None,
              llm_suggestions: dict[str, list[dict]] | None = None, exclusions=None) -> list[LaneResult]:
    """One cycle over a snapshot. Inputs that would otherwise come from live state can be passed
    explicitly, so a replay of an old run uses that run's inputs: `recommended` (keys picked before;
    default: the DB's) and `llm_suggestions` (resolved suggestions per lane; default: ask `llm`).
    `exclusions` (rules.SeedExclusions): seeds left out (kids rule, owner seed rules); None = none, as
    for runs recorded before T29. Live runs pass `rules.load_seed_exclusions`, a replay the recorded ones."""
    today = today or dt.date.fromisoformat(snap["collected_at"][:10])
    h = cfg.history
    profiles = build_profiles(snap, tmdb, half_life_days=h.half_life_days, user_cap=h.user_cap,
                              seeds_per_lane=h.seeds_per_lane, exclusions=exclusions)
    recommended = db.recommended_keys() if recommended is None else {tuple(k) for k in recommended}
    ex = build_exclusions(snap, recommended, cfg.filters.watched_pct)
    inputs = {"today": today.isoformat(), "recommended": sorted(recommended)}
    if exclusions is not None:
        inputs.update(exclusions.to_inputs())
    results = []
    for lane in LANES:
        lane_cfg = cfg.output.lanes.get(lane)
        if lane_cfg is None or lane_cfg.cap <= 0:
            continue
        profile = profiles[lane]
        if llm_suggestions is not None:
            sugg = list(llm_suggestions.get(lane, []))
            llm_stats = {"lane": lane, "source": "given", "asked": len(sugg), "returned": len(sugg),
                         "resolved": len(sugg), "error": None}
        else:
            sugg, llm_stats = llm.suggestions(lane, profile) if llm else ([], {"error": "disabled"})
        overflow: list[Candidate] = []
        cands = discover_lane(lane, profile, tmdb, cfg, sugg, today, overflow=overflow)
        ranked, drops = score_lane(lane, cands, profile, tmdb, ex, cfg, today)
        picks = select(ranked, lane_cfg.cap, cfg.scoring.diversity_lambda, lane_cfg.new_release_slots)
        llm_stats["survived_filters"] = sum("llm" in s.c.sources for s in ranked)
        llm_stats["picked"] = sum("llm" in s.c.sources for s in picks)
        log.info("lane %s: %d candidates -> %d after filters -> %d picks", lane, len(cands), len(ranked), len(picks))
        results.append(LaneResult(lane, profile, picks, ranked, dict(drops), len(cands), llm_stats,
                                  all_candidates=cands + overflow, suggestions=sugg, inputs=inputs))
    return results


def quality_profile(cfg: Config, s: Scored) -> str:
    lane = cfg.output.lanes[s.c.lane]
    if lane.app == "sonarr" and s.c.tmdb_id in cfg.output.uhd_shows:
        return cfg.output.uhd_show_profile
    return lane.profile
