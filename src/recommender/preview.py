"""Before/after preview of an owner rule (M3.3, G2): what the next run would pick with the change.

Two cycles over the latest snapshot, the current `recommended` set and the rules in force: one as is,
one with the proposed change (a new rule, or a rule removed). That's "the next run on the latest data":
this week's picks are already in `recommended`, so a rule acts on what comes next, which is what the owner
decides about (decision for T32; the page says so and shows the snapshot's date). The LLM is held
constant: each lane's suggestions come from the latest live run's recorded inputs, because a changed
profile changes the LLM prompt, and a fresh answer would make LLM picks vanish spuriously. TMDB reads the
cache at any age and fetches only true misses (the 10 s budget can't absorb re-fetching aged rows).

The diff per lane: picks before → after; the runners-up (top 20) that moved, what the change removed
first, then the biggest moves, with the weighted feature behind each move; titles that only shifted
one place because another left are counted, not listed; the seeds the change leaves out (and K more);
notes (a lane whose taste profile becomes empty, a pin that would be skipped and why).

Only the proposed cycle is persisted, as a `kind='preview'` run, through `write_now` with short busy
waits; if the DB is busy the preview still returns its diff, unsaved, and says so. The diff is the run's
summary, kept; `prune_previews` drops a preview's lineage and inputs after 30 days. A preview never adds
anything and never uses up a pin.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import logging
import time
from typing import Any

from .db import DB
from .feedback.schedule import TZ
from .feedback.store import FeedbackStore, is_busy
from .lineage import persist_cycle
from .pipeline import run_cycle
from .rules import PIN_REFUSALS, PickRules, SeedExclusions, load_pick_rules, load_seed_exclusions

log = logging.getLogger(__name__)

TOP = 20
MAX_MOVERS = 10
PREVIEW_KEEP_DAYS = 30
BUSY_MS = 2000
LANE_WORDS = {"movie": "Movies", "tv": "TV", "anime_movie": "Anime Movies", "anime_tv": "Anime"}
PROPOSED_ID = 0                               # the rule being previewed has no id yet
PROPOSED = "the proposed rule"


def held_llm(db: DB) -> tuple[dict[str, list[dict]], str | None]:
    """Each lane's LLM suggestions from the latest live run (and its Chicago date), or ({}, None) when
    that run recorded none. Malformed entries are skipped."""
    row = db.conn.execute(
        "SELECT ri.inputs, r.started_at FROM run_input ri JOIN run r ON r.id = ri.run_id"
        " WHERE r.kind = 'run' AND r.status = 'ok' ORDER BY r.id DESC LIMIT 1").fetchone()
    if row is None:
        return {}, None
    try:
        llm = json.loads(row["inputs"]).get("llm") or {}
        sugg = {lane: [x for x in (v.get("suggestions") or []) if isinstance(x, dict)] for lane, v in llm.items()}
    except (ValueError, AttributeError, TypeError):
        return {}, None
    if not sum(map(len, sugg.values())):      # nothing recorded (e.g. the LLM failed in every lane)
        return {}, None
    return sugg, dt.datetime.fromtimestamp(row["started_at"], TZ).strftime("%a %d %b %Y")


def _reason(kind: str, genre: str | None = None) -> str:
    return f"{PROPOSED} (genre exclusion: {genre})" if kind == "seed_genre" else f"{PROPOSED} (seed exclusion)"


def with_change(excl: SeedExclusions, pick: PickRules | None, *, add: dict[str, Any] | None = None,
                remove_id: int | None = None) -> tuple[SeedExclusions, PickRules]:
    """The current exclusions and pick rules, plus a proposed rule (already validated by `rules.validate`)
    or minus an existing one."""
    from .profile import GENRE_NAMES
    from .rules import _without
    ex2, pick2 = (excl, pick or PickRules()) if remove_id is None else _without(remove_id, excl, pick or PickRules())
    ex2 = SeedExclusions(titles=dict(ex2.titles), genres=dict(ex2.genres), kids=ex2.kids,
                         rules=list(ex2.rules) if ex2.rules is not None else None, notes=list(ex2.notes))
    pick2 = PickRules(blocks=dict(pick2.blocks), pins=list(pick2.pins))
    if add:
        kind = add["kind"]
        key = (add["media_type"], add["tmdb_id"]) if add.get("tmdb_id") is not None else None
        if kind == "block":
            pick2.blocks[key] = PROPOSED_ID
        elif kind == "pin":
            pick2.pins.append((PROPOSED_ID, add["lane"], key))
        elif kind == "seed_title":
            ex2.titles.setdefault(key, _reason("seed_title"))
        elif kind == "seed_genre":
            gid = add["genre_id"]
            ex2.genres.setdefault(gid, _reason("seed_genre", GENRE_NAMES.get(gid, str(gid))))
    return ex2, pick2


def _why_moved(before, after, weights: dict[str, float]) -> str:
    """The weighted feature behind a move (weight x change), in owner words."""
    deltas = {k: weights.get(k, 0) * (after.features.get(k, 0) - before.features.get(k, 0)) for k in after.features}
    k, v = max(deltas.items(), key=lambda kv: abs(kv[1]), default=("score", 0.0))
    return f"{k.replace('_', ' ')} {'up' if v > 0 else 'down'}" if abs(v) >= 0.001 else "others moved"


def diff_cycles(cur: list, new: list, *, weights: dict[str, float] | None = None,
                change_reason: str | None = None, removed_reason: str | None = None) -> dict[str, Any]:
    """Per lane: picks before → after, the top-20 movers (what the change removed first, then the biggest
    moves; one-place shifts counted, not listed), the seeds the change leaves out, and notes."""
    weights = weights or {}
    lanes = {}
    for b in cur:
        a = next((r for r in new if r.lane == b.lane), None)
        if a is None:
            continue
        name = {s.c.key: s.c.title for s in b.ranked + a.ranked + b.picks + a.picks}
        before_picks, after_picks = [s.c.key for s in b.picks], [s.c.key for s in a.picks]
        all_b = {s.c.key: s for s in b.ranked}
        all_a = {s.c.key: s for s in a.ranked}
        top_b = {s.c.key: s.rank for s in b.ranked[:TOP]}
        top_a = {s.c.key: s.rank for s in a.ranked[:TOP]}
        movers, shifted = [], 0
        for key in list(top_b) + [k for k in top_a if k not in top_b]:
            rb, ra = top_b.get(key), top_a.get(key)
            if rb == ra or key in before_picks or key in after_picks:
                continue
            sb, sa = all_b.get(key), all_a.get(key)
            if sa is None:                     # no longer scored: dropped in the proposed cycle
                c = next((c for c in a.all_candidates if c.key == key), None)
                why = f"dropped ({c.drop_reason.replace('_', ' ')})" if c is not None and c.drop_reason else "left the top 20"
            elif sb is None:
                why = "newly scored"
            else:
                why = _why_moved(sb, sa, weights)
            if why == "others moved" and rb is not None and ra is not None and abs(rb - ra) == 1:
                shifted += 1                   # only shifted because another title left or entered
                continue
            movers.append({"key": list(key), "title": name.get(key, "?"), "rank_before": rb, "rank_after": ra,
                           "why": why})
        movers.sort(key=lambda m: (m["rank_after"] is not None,     # what left the top 20 (or was dropped) first
                                   -abs((m["rank_before"] or TOP + 1) - (m["rank_after"] or TOP + 1)),
                                   m["rank_after"] or 99))
        notes = []
        if not a.profile.seeds and b.profile.seeds:
            notes.append(f"The change leaves the {LANE_WORDS.get(a.lane, a.lane)} taste profile empty: "
                         "no title shapes it any more.")
        left_out, more = [], 0
        if change_reason:                     # seeds the proposed rule leaves out
            left_out = [e["title"] for e in getattr(a.profile, "excluded", []) if e["excluded_by"] == change_reason]
            more = getattr(a.profile, "excluded_counts", {}).get(change_reason, 0) - len(left_out)
        elif removed_reason:                  # seeds that come back when the rule goes
            left_out = [e["title"] for e in getattr(b.profile, "excluded", []) if e["excluded_by"] == removed_reason]
            more = getattr(b.profile, "excluded_counts", {}).get(removed_reason, 0) - len(left_out)
        for p in a.pins:
            if p.get("rule_id") == PROPOSED_ID and p.get("effect", "").startswith("skipped:"):
                code = p["effect"].split(":", 1)[1]
                if code != "lane_not_configured":
                    notes.append(f"The pin would be skipped: {PIN_REFUSALS.get(code, code.replace('_', ' '))}.")
        lanes[b.lane] = {
            "library": LANE_WORDS.get(b.lane, b.lane),
            "before": [{"key": list(k), "title": name.get(k, "?")} for k in before_picks],
            "after": [{"key": list(k), "title": name.get(k, "?")} for k in after_picks],
            "changed": set(before_picks) != set(after_picks),   # a reorder of the same picks isn't a change
            "movers": movers[:MAX_MOVERS], "more_movers": max(0, len(movers) - MAX_MOVERS), "shifted": shifted,
            "seeds": {"titles": left_out, "more": max(0, more),
                      "verb": "comes back" if removed_reason and not change_reason else "left out"},
            "notes": notes,
        }
    return lanes


class _SkipSlowWrites:
    """The client's cache for one preview: once a cache write has to wait for the lock (the engine's Monday
    run), later writes are skipped, so a busy DB costs one wait, not one per fetched miss."""

    def __init__(self, cache):
        self._cache, self.off = cache, False

    def __getattr__(self, name):
        return getattr(self._cache, name)

    def cache_put(self, key, value):
        if self.off:
            return
        t = time.monotonic()
        self._cache.cache_put(key, value)
        if time.monotonic() - t > 0.25:
            self.off = True


def _any_age(tmdb):
    """A copy of the caller's TMDB client that reads cached rows at any age, fetching only true misses,
    and stops writing to the cache once a write has waited for the lock."""
    t = copy.copy(tmdb)
    t.db = _SkipSlowWrites(tmdb.db)
    original = type(tmdb).cached

    def cached(path, max_age_s=None, **params):
        hit = t.db.cache_get(t.cache_key(path, **params), None)
        return hit if hit is not None else original(t, path, max_age_s, **params)
    t.cached = cached
    return t


def preview(db: DB, cfg, tmdb, *, add: dict[str, Any] | None = None, remove_id: int | None = None,
            persist: bool = True) -> dict[str, Any]:
    """The before/after of one rule change on the next run's picks. `add` is a rule dict as `rules.validate`
    returns it; `remove_id` an existing rule's id. Returns {lanes, snapshot, llm_held_from, notes, run_id,
    seconds, change}. Persisting is best effort: a busy DB leaves `run_id` None and a note."""
    t0 = time.monotonic()
    row = db.conn.execute("SELECT run_id FROM snapshot ORDER BY run_id DESC LIMIT 1").fetchone()
    if row is None:
        raise LookupError("no snapshot yet: the preview needs the engine's collected data")
    snap_run = row["run_id"]
    snap = db.load_snapshot(snap_run)
    recommended = db.recommended_keys()
    llm, held_from = held_llm(db)
    excl = load_seed_exclusions(db.conn, snap)
    pick = load_pick_rules(db.conn)
    ex2, pick2 = with_change(excl, pick, add=add, remove_id=remove_id)
    today = dt.date.fromisoformat(snap["collected_at"][:10])
    common = dict(today=today, recommended=recommended, llm_suggestions=llm)
    t = _any_age(tmdb) if tmdb is not None else tmdb
    from .rules import _quiet_cycle_logs
    with _quiet_cycle_logs():                 # a preview mustn't look like real cycles in the console log
        cur = run_cycle(cfg, snap, t, db, None, exclusions=excl, pick_rules=pick, **common)
        new = run_cycle(cfg, snap, t, db, None, exclusions=ex2, pick_rules=pick2, **common)
    change_reason = None
    if add and add["kind"] in ("seed_title", "seed_genre"):
        change_reason = next((w for w in list(ex2.titles.values()) + list(ex2.genres.values())
                              if w.startswith(PROPOSED)), None)
    removed_reason = None
    if remove_id is not None:
        tag = f"owner rule {remove_id} ("
        removed_reason = next((w for w in list(excl.titles.values()) + list(excl.genres.values())
                               if w.startswith(tag)), None)
    lanes = diff_cycles(cur, new, weights=cfg.scoring.weights, change_reason=change_reason,
                        removed_reason=removed_reason)
    notes = ([] if held_from else ["No live run has recorded LLM suggestions yet: the preview has none."]) + list(excl.notes)
    for p in (q for r in new for q in r.pins):
        if p.get("rule_id") == PROPOSED_ID and p.get("effect") == "skipped:lane_not_configured":
            notes.append(f"The pin would be skipped: the {LANE_WORDS.get(p.get('lane'), p.get('lane'))} lane isn't configured.")
    out = {"lanes": lanes, "snapshot": snap["collected_at"][:10], "llm_held_from": held_from, "run_id": None,
           "notes": notes, "seconds": round(time.monotonic() - t0, 2), "change": {"add": add, "remove_id": remove_id},
           "resurface": _resurface_change(db, cfg, snap, cur, new, t, pick, pick2, today)}
    if persist:
        out["run_id"], err = _persist(db, cfg, new, snap_run, out)
        if err:
            out["notes"].append(err)
    out["seconds"] = round(time.monotonic() - t0, 2)
    log.info("preview: %s lane(s) changed in %.1f s", sum(v["changed"] for v in lanes.values()), out["seconds"])
    return out


def _resurface_change(db: DB, cfg, snap: dict, cur: list, new: list, tmdb, pick, pick2, today) -> dict | None:
    """resurface R7.2: the resurfaced choice before and after the change (TMDB from the cache at any age; misses
    are fetched like the cycles' are). None when resurfacing is off (`per_week: 0`)."""
    from . import resurface_run as rzr
    if cfg.resurface.per_week <= 0:
        return None
    a = rzr.select(cfg, db, snap, cur, tmdb, pick, today=today)
    b = rzr.select(cfg, db, snap, new, tmdb, pick2, today=today)
    names = lambda r: [c.eligible.title for c in (r.selected.choices if r.selected else [])]
    return {"before": names(a) or [a.outcome.replace("_", " ")], "after": names(b) or [b.outcome.replace("_", " ")],
            "changed": names(a) != names(b) or a.outcome != b.outcome}


def _persist(db: DB, cfg, results: list, snap_run: int, out: dict) -> tuple[int | None, str | None]:
    """The preview run row, its lineage and summary, each through `write_now` with a short busy wait. On any
    failure the row is removed (best effort) and the diff is still returned, unsaved."""
    store = FeedbackStore(db)
    run_id = None
    try:
        run_id = store.write_now(lambda c: c.execute(
            "INSERT INTO run (started_at, kind, status) VALUES (?, 'preview', 'running')", (time.time(),)).lastrowid,
            busy_ms=BUSY_MS)
        summary = json.dumps({"preview": {k: v for k, v in out.items() if k != "run_id"}})
        persist_cycle(db, run_id, results, cfg=cfg, snapshot_run_id=snap_run, trigger=None, busy_ms=BUSY_MS,
                      after=lambda c: c.execute("UPDATE run SET finished_at = ?, status = 'ok', summary = ? WHERE id = ?",
                                                (time.time(), summary, run_id)))
        return run_id, None
    except Exception as e:  # noqa: BLE001 - the diff is still worth showing
        busy = is_busy(e)
        if busy:
            log.warning("preview not saved: the database was busy")
        else:
            log.exception("preview not saved")   # a bug, not contention: keep the traceback
        if run_id is not None:
            try:
                store.write_now(lambda c: c.execute("DELETE FROM run WHERE id = ? AND status = 'running'", (run_id,)),
                                busy_ms=BUSY_MS)
            except Exception:  # noqa: BLE001 - a stale 'running' row is the worst case; logged above
                pass
        return None, ("Preview not saved (the database was busy): the before/after above is still right." if busy else
                      "Preview couldn't be saved (see the console log): the before/after above is still right.")


def prune_previews(db: DB, older_than_days: float = PREVIEW_KEEP_DAYS, now: float | None = None) -> int:
    """After `older_than_days`, drop a preview's lineage and recorded inputs (candidates, seeds, profiles,
    run_input); its summary (the diff) stays, and its lineage gaps say why. Returns candidate rows removed."""
    cutoff = (now if now is not None else time.time()) - older_than_days * 86400

    def write(c) -> int:
        ids = [r[0] for r in c.execute("SELECT id FROM run WHERE kind = 'preview' AND started_at < ?"
                                       " AND IFNULL(lineage_gaps, '') NOT LIKE '%pruned%'", (cutoff,))]
        n = 0
        for rid in ids:
            n += c.execute("DELETE FROM candidate WHERE run_id = ?", (rid,)).rowcount
            for table in ("candidate_seed", "seed_user", "seed", "profile", "run_input", "resurface_candidate",
                          "resurface_run"):
                c.execute(f"DELETE FROM {table} WHERE run_id = ?", (rid,))
            c.execute("UPDATE run SET lineage_gaps = ? WHERE id = ?",
                      (json.dumps([f"preview details pruned after {int(older_than_days)} days"]), rid))
        return n

    return FeedbackStore(db).write_now(write)
