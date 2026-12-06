"""Resurfacing (spec docs/team/resurface/spec.md; plan §2.4-2.5): each weekly run may also bring back one good
title that's already on Plex and that nobody has started. Pure: reads the snapshot, the run's inputs and TMDB
through the given client (the run's recorder, so replay sees the same responses); writes nothing, calls no Arr.

- `eligible(...)`: the pool per library with a count per rule (R1), cheapest rules first. A missing input
  that a rule guarantees (collections, kids labels, owner blocks) turns the whole slot off for the week.
- `score_pool(...)`: each eligible title scored like an owner pin, with its library lane's own profile and
  normalization constants (`LaneResult.norms`), so no other title's score moves (R2.3, R-S4).
- `choose(...)`: the 7-week library rotation (3 movie / 2 tv / 1 anime / 1 anime movie), skipping a library
  with nothing eligible, never the same title or TMDB collection as one of this run's new picks (R2.2-R2.5).
- `select(...)`: all three, returning an `Outcome` the caller records and (live, switch on) marks.
"""

from __future__ import annotations

import datetime as dt
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from typing import Any, Iterable

from .config import Config
from .profile import year_of
from .resurface_store import CandidateRow
from .score import (Scored, _reverse_affinity, _score, keyword_drop, pin_candidate, quality_drop_cheap,
                    runtime_drop, season1_aired)

ROLE_LANE = {"movies": "movie", "tv": "tv", "anime": "anime_tv", "anime_movies": "anime_movie"}
LANE_MEDIA = {"movie": "movie", "anime_movie": "movie", "tv": "tv", "anime_tv": "tv"}
LIBRARY_NAMES = {"movie": "Movies", "tv": "TV", "anime_tv": "Anime", "anime_movie": "Anime Movies"}
ENGINE_TAGS = ("recommended", "recommended-past")
DECLINED = 3                                   # Seerr request status


@dataclass
class Eligible:
    lane: str
    media_type: str
    tmdb_id: int
    title: str
    year: int | None
    rating_keys: list[str]
    added_at: float | None
    arr_id: int
    source: str                                # request | pmm | other
    requesters: list[int] = field(default_factory=list)   # Plex user ids, request order
    maintainerr: str = "unprotected"           # kept_label | kept_collection | unprotected
    tvdb_id: int | None = None
    details: dict = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, int]:
        return (self.media_type, self.tmdb_id)


@dataclass
class Pool:
    outcome: str | None                        # None = evaluated; else inputs_missing | kids_unknown | blocks_unknown
    by_lane: dict[str, list[Eligible]] = field(default_factory=dict)
    counts: dict[str, dict[str, Any]] = field(default_factory=dict)   # lane -> {arr_managed, eligible, drops}

    def summary(self) -> dict[str, Any]:
        return {lane: {"arr_managed": c["arr_managed"], "eligible": c["eligible"], "drops": dict(c["drops"])}
                for lane, c in sorted(self.counts.items())}


@dataclass
class Ctx:
    """The run's inputs eligibility needs beyond the snapshot."""
    cfg: Config
    run_ts: float                              # the run's start (seconds)
    recommended: set[tuple[str, int]]          # every recommendation row, both kinds (what the cycle used)
    resurfaced: set[tuple[str, int]] = field(default_factory=set)   # of those, the resurfaced ones
    blocks: set[tuple[str, int]] | None = frozenset()               # None = owner rules unknown (fail closed)


def _started(snap: dict, pct: int) -> set[tuple[str, int]]:
    out = {(p["media_type"], int(p["tmdb_id"])) for p in snap.get("plays", [])
           if (p.get("percent_complete") or 0) >= pct and p.get("tmdb_id") is not None}
    out |= {(m, int(t)) for m, t in snap.get("started_before_window", [])}
    return out


def _members(snap: dict, kinds: Iterable[str]) -> dict[str, set[str]]:
    """section id -> rating keys that are members of a collection of one of `kinds`."""
    kinds = set(kinds)
    mem = snap.get("collection_members", {})
    out: dict[str, set[str]] = defaultdict(set)
    for sid, cols in (snap.get("collections") or {}).items():
        for c in cols:
            if c["kind"] in kinds:
                out[sid] |= set(mem.get(c["rating_key"], []))
    return out


def eligible(snap: dict, ctx: Ctx, tmdb: Any, sections: dict[str, str]) -> Pool:
    """R1 over the snapshot. `sections`: Plex section id -> role (cfg.plex_sections)."""
    r = ctx.cfg.resurface
    if snap.get("resurface_inputs_error") or "collections" not in snap:
        return Pool("inputs_missing")
    if snap.get("kids") is None:
        return Pool("kids_unknown")
    if ctx.blocks is None:
        return Pool("blocks_unknown")
    kids = {(m, int(t)) for m, t in snap["kids"].get("keys", [])}
    kids_rks = set(snap["kids"].get("rating_keys", []))
    started = _started(snap, r.started_pct)
    leaving = _members(snap, ["leaving_soon"])
    personal = _members(snap, ["personal"])
    home = _members(snap, ["home"])
    exempt: dict[str, set[str]] = defaultdict(set)          # by title: a Home-pinned exempt collection still counts
    for sid, cols in (snap.get("collections") or {}).items():
        for c in cols:
            if c["title"] in r.exempt_collections:
                exempt[sid] |= set(snap.get("collection_members", {}).get(c["rating_key"], []))
    keep = set((snap.get("labels") or {}).get("keep", []))
    has_leaving = {sid for sid, cols in snap["collections"].items() if any(c["kind"] == "leaving_soon" for c in cols)}
    radarr = {m["tmdb_id"]: m for m in snap.get("radarr", [])}
    sonarr_tmdb = {s["tmdb_id"]: s for s in snap.get("sonarr", []) if s.get("tmdb_id")}
    sonarr_tvdb = {str(s["tvdb_id"]): s for s in snap.get("sonarr", []) if s.get("tvdb_id")}
    requests: dict[tuple[str, int], list[dict]] = defaultdict(list)
    for q in sorted(snap.get("requests", []), key=lambda q: str(q.get("created_at") or "")):
        if q.get("status") != DECLINED:
            requests[(q["media_type"], int(q["tmdb_id"]))].append(q)
    min_added = ctx.run_ts - r.min_days_on_server * 86400

    # one entry per title: the lowest section it's in, with every rating key it has (two sections: both checked)
    seen: dict[tuple[str, int], dict] = {}
    pool = Pool(None)
    lanes_of_sections = {sid: ROLE_LANE[role] for sid, role in sections.items() if role in ROLE_LANE}
    for lane in set(lanes_of_sections.values()):
        pool.counts[lane] = {"arr_managed": 0, "eligible": 0, "drops": Counter()}
        pool.by_lane[lane] = []
    for sid in sorted(lanes_of_sections, key=lambda x: (len(x), x)):
        lane = lanes_of_sections[sid]
        mt = LANE_MEDIA[lane]
        for it in snap["library"].get(sections[sid], []):
            tid = it.get("tmdb_id")
            arr = None
            if mt == "movie":
                arr = radarr.get(tid) if tid else None
            else:
                arr = (sonarr_tmdb.get(tid) if tid else None) or sonarr_tvdb.get(str(it.get("tvdb_id") or ""))
                if arr is not None and not tid:
                    tid = arr.get("tmdb_id")
            if not tid:
                pool.counts[lane]["drops"]["not_in_arr"] += 1
                continue
            key = (mt, int(tid))
            if key in seen:                                 # a title in two sections: keep the first (lowest)
                seen[key]["rating_keys"].append((sid, str(it["rating_key"])))
                continue
            seen[key] = {"lane": lane, "sid": sid, "item": it, "arr": arr, "rating_keys": [(sid, str(it["rating_key"]))]}

    for key, e in seen.items():
        lane, it, arr = e["lane"], e["item"], e["arr"]
        counts = pool.counts[lane]
        drop = counts["drops"]
        if arr is None:
            drop["not_in_arr"] += 1
            continue
        counts["arr_managed"] += 1
        mt = key[0]
        if mt == "movie" and not arr.get("has_file"):
            drop["no_file"] += 1; continue
        if mt == "tv" and not ((arr.get("s1_total") or 0) > 0 and (arr.get("s1_files") or 0) >= arr["s1_total"]):
            drop["s1_incomplete"] += 1; continue
        added = it.get("added_at")
        if added is None or float(added) > min_added:
            drop["too_new"] += 1; continue
        tags = set(arr.get("tags") or [])
        if key in ctx.resurfaced or tags & {r.tag, r.past_tag}:
            drop["resurfaced_before"] += 1; continue
        if key in ctx.recommended or tags & set(ENGINE_TAGS):
            drop["picked_before"] += 1; continue
        if key in started:
            drop["started"] += 1; continue
        rks = e["rating_keys"]
        if key in kids or any(rk in kids_rks for _, rk in rks):   # by Plex key too: an unresolved label still counts
            drop["kids"] += 1; continue
        if any(sid not in has_leaving for sid, _ in rks):   # R1.9 is a guarantee: unknown means no
            drop["leaving_soon_unknown"] += 1; continue
        if any(rk in leaving[sid] for sid, rk in rks):
            drop["leaving_soon"] += 1; continue
        if any(rk in personal[sid] for sid, rk in rks):
            drop["personal_collection"] += 1; continue
        if any(rk in home[sid] for sid, rk in rks):
            drop["on_home"] += 1; continue
        if key in ctx.blocks:
            drop["owner_block"] += 1; continue
        d = tmdb.details(mt, key[1])
        why = _quality(lane, key, d, ctx.cfg)
        if why:
            drop[why] += 1; continue
        reqs = requests.get(key, [])
        source = "request" if reqs else ("pmm" if "pmm" in tags else "other")
        main_rk = rks[0][1]
        maint = ("kept_label" if any(rk in keep for _, rk in rks) else
                 "kept_collection" if any(rk in exempt[sid] for sid, rk in rks) else "unprotected")
        pool.by_lane[lane].append(Eligible(
            lane=lane, media_type=mt, tmdb_id=key[1], title=it.get("title") or d.get("title") or d.get("name") or "?",
            year=it.get("year") or year_of(d), rating_keys=[main_rk] + [rk for _, rk in rks[1:]],
            added_at=float(added), arr_id=int(arr["id"]), source=source,
            requesters=list(dict.fromkeys(int(q["plex_id"]) for q in reqs if q.get("plex_id") is not None)),
            maintainerr=maint, tvdb_id=int(arr["tvdb_id"]) if mt == "tv" and arr.get("tvdb_id") else None, details=d))
        counts["eligible"] += 1
    for lane in pool.by_lane:
        pool.by_lane[lane].sort(key=lambda x: x.tmdb_id)
    return pool


def _quality(lane: str, key: tuple[str, int], d: dict, cfg: Config) -> str | None:
    """R1.7: the new picks' quality filters, in their order (watched/already_have/lane rules don't apply)."""
    if not d:
        return "tmdb_missing"
    if d.get("adult"):
        return "adult"
    c = pin_candidate(lane, key[0], key[1], d)
    why = quality_drop_cheap(c, lane, cfg)
    if why:
        return why
    why = keyword_drop(d, cfg)
    if why:
        return why
    if key[0] == "movie":
        return runtime_drop(d, cfg)
    return None if season1_aired(d) else "not_released"


# --- scoring and choice (R2) ---------------------------------------------------------------------------

@dataclass
class Choice:
    eligible: Eligible
    scored: Scored
    lane_wanted: str
    cycle_pos: int

    @property
    def key(self) -> tuple[str, int]:
        return self.eligible.key


@dataclass
class Outcome:
    outcome: str                               # chosen | none | inputs_missing | kids_unknown | blocks_unknown
    cycle_start: int
    cycle_next: int
    choices: list[Choice] = field(default_factory=list)
    pool: Pool | None = None
    candidates: list[CandidateRow] = field(default_factory=list)
    ranked: dict[str, list[tuple[Eligible, Scored]]] = field(default_factory=dict)


def score_pool(pool: Pool, lanes: list[Any], tmdb: Any, cfg: Config, today: dt.date) -> dict[str, list[tuple[Eligible, Scored]]]:
    """Each eligible title scored with its library lane's profile and norms, like an owner pin: a copy of the
    lane's own candidate if the cycle saw it (keeping its forward seed edges), else a fresh one. Nothing in
    the lane results is mutated. A library whose lane this config doesn't run is empty."""
    by_lane = {lr.lane: lr for lr in lanes}
    out: dict[str, list[tuple[Eligible, Scored]]] = {}
    for lane, items in pool.by_lane.items():
        lr = by_lane.get(lane)
        if lr is None or not lr.norms:
            out[lane] = []
            continue
        seen = {c.key: c for c in lr.all_candidates}
        seed_rank = {(s.media_type, s.tmdb_id): s.rank_score for s in lr.profile.seeds}
        scored = []
        for e in items:
            orig = seen.get(e.key)
            if orig is None:
                c = pin_candidate(lane, e.media_type, e.tmdb_id, e.details)
            else:
                c = replace(orig, seeds=dict(orig.seeds), seeds_fwd=dict(orig.seeds_fwd), seeds_rev=dict(orig.seeds_rev),
                            drop_reason=None)
            c.sources = {"resurface"}
            _reverse_affinity(c, tmdb, seed_rank)
            s = _score(c, e.details, lr.norms, lr.profile, cfg, today)
            if not s.reason:                   # R4.4: never empty; never "new", "trending" or about being unwatched
                decade = f"{c.year // 10 * 10}s " if c.year else ""
                s.reason = f"Highly rated {s.main_genre or ''} from the {decade}".replace("  ", " ").strip()
            scored.append((e, s))
        scored.sort(key=lambda p: (-p[1].score, p[0].tmdb_id))
        for i, (_, s) in enumerate(scored, 1):
            s.rank = i
        out[lane] = scored
    return out


def _collection(d: dict) -> int | None:
    coll = d.get("belongs_to_collection")
    return int(coll["id"]) if isinstance(coll, dict) and coll.get("id") else None


def choose(ranked: dict[str, list[tuple[Eligible, Scored]]], rotation: list[str], start: int, per_week: int,
           new_picks: list[Scored]) -> tuple[list[Choice], int]:
    """The rotation (R2.2): for each slot, positions start, start+1, ... (mod 7); the first library with a
    title that isn't one of this run's new picks, nor in the same TMDB collection as one (R2.4) or as the other
    slot's choice, wins, and the next slot starts after it. Returns the choices and the next start."""
    taken_keys = {s.c.key for s in new_picks}
    taken_colls = {c for s in new_picks if (c := _collection(s.details)) is not None}
    choices: list[Choice] = []
    pos = start % 7
    for _ in range(per_week):
        found = None
        for step in range(7):
            p = (pos + step) % 7
            lane = rotation[p]
            for e, s in ranked.get(lane, []):
                if e.key in taken_keys or (_collection(e.details) in taken_colls and _collection(e.details) is not None):
                    continue
                found = Choice(e, s, lane_wanted=rotation[pos % 7], cycle_pos=p)
                break
            if found:
                break
        if not found:
            break
        choices.append(found)
        taken_keys.add(found.key)
        if (cl := _collection(found.eligible.details)) is not None:
            taken_colls.add(cl)
        pos = (found.cycle_pos + 1) % 7
    return choices, (pos if choices else start % 7)


def select(snap: dict, ctx: Ctx, lanes: list[Any], tmdb: Any, cfg: Config, today: dt.date, *, start: int,
           sections: dict[str, str]) -> Outcome:
    """Eligibility, scoring and the rotation for one run. The caller records it and, on a live run with the
    switch on, marks the choice; this function never writes."""
    r = cfg.resurface
    pool = eligible(snap, ctx, tmdb, sections)
    if pool.outcome:
        return Outcome(pool.outcome, start, start, pool=pool)
    ranked = score_pool(pool, lanes, tmdb, cfg, today)
    new_picks = [s for lr in lanes for s in lr.picks]
    choices, nxt = choose(ranked, r.rotation, start, r.per_week, new_picks)
    chosen = {c.key for c in choices}
    rows = []
    for lane, items in sorted(ranked.items()):
        for e, s in items:
            rows.append(CandidateRow(
                lane=lane, media_type=e.media_type, tmdb_id=e.tmdb_id, outcome="chosen" if e.key in chosen else "eligible",
                source=e.source, title=e.title, year=e.year, score=s.score, rank=s.rank, plex_added_at=e.added_at,
                features=dict(s.features), reason=s.reason, main_genre=s.main_genre, genres=list(s.genres),
                seeds=[{"seed_tmdb_id": k, "direction": d, "weight": round(w, 6)}
                       for d, ws in (("forward", s.c.seeds_fwd), ("reverse", s.c.seeds_rev)) for k, w in sorted(ws.items())]))
    return Outcome("chosen" if choices else "none", start, nxt if choices else start, choices=choices, pool=pool,
                   candidates=rows, ranked=ranked)


def render_section(o: Outcome, *, enabled: bool, now: float | None = None, marked: bool = False) -> list[str]:
    """The run report's "Resurfaced" section (R6.4): the choice, or why none, with the pool per library."""
    now = now or time.time()
    lines = ["Resurfaced (already on Plex):"]
    if o.outcome in ("inputs_missing", "kids_unknown", "blocks_unknown"):
        lines.append(f"  none this week: {o.outcome.replace('_', ' ')} (nothing is resurfaced without it)")
    elif not o.choices:
        lines.append("  none this week: no library had an eligible title")
    for c in o.choices:
        e, s = c.eligible, c.scored
        days = int((now - e.added_at) / 86400) if e.added_at else None
        prefix = "  " if (enabled and marked) else "  switch off: would have resurfaced " if not enabled else "  "
        lines.append(f"{prefix}{e.title} ({e.year or '?'}) · {LIBRARY_NAMES.get(e.lane, e.lane)} · {s.reason}"
                     f" · source {e.source} · {days if days is not None else '?'} days on the server · {e.maintainerr}"
                     + ("" if e.lane == c.lane_wanted else f" (the rotation asked for {LIBRARY_NAMES.get(c.lane_wanted)})"))
    if o.pool is not None and o.pool.counts:
        for lane, cnt in sorted(o.pool.counts.items()):
            drops = ", ".join(f"{k} {v}" for k, v in sorted(cnt["drops"].items()))
            lines.append(f"  {LIBRARY_NAMES.get(lane, lane)}: {cnt['eligible']} eligible of {cnt['arr_managed']}"
                         f" in Radarr/Sonarr" + (f"; dropped: {drops}" if drops else ""))
    return lines
