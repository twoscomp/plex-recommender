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
from .score import Scored, apply_pins, build_exclusions, score_lane, score_pins, select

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
    # owner pins of this lane and what each did (T30; T31 records the effects): rule_id, key, effect, ...
    pins: list[dict] = field(default_factory=list)
    # observation only (resurface T5): the lane's normalization constants from `score_lane`, so a title scored
    # outside the candidate pool (a resurfaced one) uses the same scale and moves no other title's score
    norms: dict = field(default_factory=dict)
    # usage tuning 2: titles added after `select` in place of picks that couldn't be downloaded (`swap`); kept
    # apart from `picks` so a replay (which re-runs `select`) still matches what the run picked
    replacements: list[Scored] = field(default_factory=list)

    def outcomes(self) -> list[tuple[Candidate, str, Scored | None]]:
        """(candidate, picked | pinned | replacement | ranked | dropped, its Scored if it survived the filters
        or was pinned)."""
        scored = {s.c.key: s for s in self.ranked}
        picks = {s.c.key: s for s in self.picks}
        pinned = {p["key"] for p in self.pins if p.get("effect") == "pinned"}
        swapped_in = {s.c.key: s for s in self.replacements}
        out = []
        for c in self.all_candidates:
            if c.key in picks:
                out.append((c, "pinned" if c.key in pinned else "picked", picks[c.key]))
            elif c.key in swapped_in:
                out.append((c, "replacement", swapped_in[c.key]))
            else:
                s = scored.get(c.key)
                out.append((c, "ranked" if s else "dropped", s))
        return out


def run_cycle(cfg: Config, snap: dict, tmdb: Tmdb, db: DB, llm: LlmSource | None,
              today: dt.date | None = None, *, recommended: set[tuple[str, int]] | None = None,
              llm_suggestions: dict[str, list[dict]] | None = None, exclusions=None,
              pick_rules=None) -> list[LaneResult]:
    """One cycle over a snapshot. Inputs that would otherwise come from live state can be passed
    explicitly, so a replay of an old run uses that run's inputs: `recommended` (keys picked before;
    default: the DB's) and `llm_suggestions` (resolved suggestions per lane; default: ask `llm`).
    `exclusions` (rules.SeedExclusions): seeds left out (kids rule, owner seed rules); None = none, as
    for runs recorded before T29. Live runs pass `rules.load_seed_exclusions`, a replay the recorded ones.
    `pick_rules` (rules.PickRules): blocks dropped in scoring, pins applied after `select` (T30); None = none."""
    today = today or dt.date.fromisoformat(snap["collected_at"][:10])
    h = cfg.history
    profiles = build_profiles(snap, tmdb, half_life_days=h.half_life_days, user_cap=h.user_cap,
                              seeds_per_lane=h.seeds_per_lane, exclusions=exclusions)
    recommended = db.recommended_keys() if recommended is None else {tuple(k) for k in recommended}
    ex = build_exclusions(snap, recommended, cfg.filters.watched_pct)
    inputs = {"today": today.isoformat(), "recommended": sorted(recommended)}
    if exclusions is not None:
        inputs.update(exclusions.to_inputs())
    if pick_rules is not None:
        inputs.update(pick_rules.to_inputs())
    blocked = frozenset(pick_rules.blocks) if pick_rules is not None else frozenset()
    kids = set(exclusions.kids) if exclusions is not None and exclusions.kids is not None else None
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
        norms: dict = {}
        ranked, drops = score_lane(lane, cands, profile, tmdb, ex, cfg, today, blocked=blocked, out_norms=norms)
        picks = select(ranked, lane_cfg.cap, cfg.scoring.diversity_lambda, lane_cfg.new_release_slots)
        pins: list[dict] = []
        if pick_rules is not None and pick_rules.pins_for(lane):
            pins = score_pins(lane, pick_rules.pins_for(lane), ranked, cands + overflow, profile, tmdb, ex, cfg, today,
                              norms, blocked=blocked, kids=kids)
            picks = apply_pins(picks, pins, lane_cfg.cap)
            overflow += [p["scored"].c for p in pins if p.get("new") and p.get("effect") == "pinned"]
            for p in pins:                    # a soft-dropped title that was pinned is no longer a drop
                if p.get("effect") == "pinned" and p.get("was_dropped"):
                    drops[p["was_dropped"]] -= 1
                    if drops[p["was_dropped"]] <= 0:
                        del drops[p["was_dropped"]]
        llm_stats["survived_filters"] = sum("llm" in s.c.sources for s in ranked)
        llm_stats["picked"] = sum("llm" in s.c.sources for s in picks)
        log.info("lane %s: %d candidates -> %d after filters -> %d picks", lane, len(cands), len(ranked), len(picks))
        results.append(LaneResult(lane, profile, picks, ranked, dict(drops), len(cands), llm_stats,
                                  all_candidates=cands + overflow, suggestions=sugg, inputs=inputs,
                                  pins=[{k: v for k, v in p.items() if k not in ("scored", "orig")} for p in pins],
                                  norms=norms))
    if pick_rules is not None and results:  # pins of a lane this config doesn't run: reported, never silent
        ran = {r.lane for r in results}
        for rid, pin_lane, key in sorted(pick_rules.pins):
            if pin_lane not in ran:
                results[0].pins.append({"rule_id": rid, "key": key, "lane": pin_lane, "skip": "lane_not_configured",
                                        "effect": "skipped:lane_not_configured", "new": False})
    return results


def quality_profile(cfg: Config, s: Scored) -> str:
    lane = cfg.output.lanes[s.c.lane]
    if lane.app == "sonarr" and s.c.tmdb_id in cfg.output.uhd_shows:
        return cfg.output.uhd_show_profile
    return lane.profile
