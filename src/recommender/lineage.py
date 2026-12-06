"""Persist a cycle's lineage (M2.1, M2.2): what each run saw, chose and why, in one short transaction.

Written for live runs and dry runs, after the cycle:
- `run`: trigger (schedule | manual | topoff; NULL for dry runs), the snapshot it used, lineage = native;
- `run_input`: the effective config (and its hash) and every non-snapshot input the cycle used:
  the `recommended` keys and `today` it actually used (`LaneResult.inputs`, never re-read after
  this run added its own picks), and for every enabled lane the full resolved LLM suggestions
  (TMDB result + why) and the LLM stats, so a replay or preview doesn't depend on the LLM cache;
- `profile`, `seed`, `seed_user` (viewers, never the owner-rating pseudo-user);
- `candidate` for every candidate the lane saw (picked, ranked or dropped with its reason), and
  `candidate_seed` edges in both directions.

Recording a run again replaces its rows (one transaction). Recording lineage must never fail a run: `record_lineage` logs a failure and returns a message
for the report ("lineage not recorded: …") instead of raising.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from typing import Any

from .config import Config
from .db import DB
from .feedback.store import FeedbackStore

log = logging.getLogger(__name__)


# run_rule (T31) too: re-recording a run clears its rule effects, which are written after the lineage
LINEAGE_TABLES = ("profile", "seed", "seed_user", "candidate", "candidate_seed", "run_rule")


def config_json(cfg: Config) -> str:
    """The effective config as canonical JSON (no secrets live in Config)."""
    return json.dumps(cfg.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))


# The config sections that decide picks. The hash covers only these, so console-only or deployment
# settings (discord, console, summaries, feedback, explain, ask, data_dir, dry_run, urls) don't look like a change.
ENGINE_SECTIONS = ("plex_sections", "history", "llm", "discover", "filters", "scoring", "output", "lifecycle",
                   "resurface")
# Everything else in Config, deliberately left out of the hash (a new top-level field must be put in one list).
NON_ENGINE_SECTIONS = ("dry_run", "data_dir", "urls", "schedule", "console", "discord", "summaries", "feedback",
                       "explain", "ask")


def config_hash(cfg: Config) -> str:
    full = cfg.model_dump(mode="json")
    engine = {k: full[k] for k in ENGINE_SECTIONS}
    return hashlib.sha256(json.dumps(engine, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def run_inputs(results: list[Any]) -> dict:
    """The non-snapshot inputs of a cycle, as stored in `run_input.inputs`."""
    shared = dict(results[0].inputs) if results else {}
    out = {
        "v": 1,                               # v2 adds seed exclusions (T29); later: pins/blocks, multipliers
        "today": shared.get("today"),
        "recommended": [list(k) for k in shared.get("recommended", [])],
        "lanes": [r.lane for r in results],
        "llm": {r.lane: {"suggestions": list(r.suggestions), "stats": dict(r.llm)} for r in results},
    }
    if "seed_exclusions" in shared:           # rules.SeedExclusions.to_inputs(): replays apply the same ones
        out["v"] = 2
        for k in ("seed_exclusions", "kids", "rules", "rule_notes"):
            if k in shared:
                out[k] = shared[k]
    if "owner_rules" in shared:               # v3: blocks and pins (rules.PickRules.to_inputs(), T30)
        out["v"] = 3
        out["owner_rules"] = shared["owner_rules"]
    return out


def persist_cycle(db: DB, run_id: int, results: list[Any], *, cfg: Config, snapshot_run_id: int | None,
                  trigger: str | None, lineage: str = "native", gaps: list[str] | tuple = (),
                  before=None, after=None, busy_ms: int | None = None) -> dict[str, int]:
    """Write the cycle's lineage in one `write_now` transaction. Returns row counts.
    `before(conn)` runs first and `after(conn)` last inside the same transaction (the backfill's
    re-check and corrections); either may raise to roll everything back."""
    inputs = json.dumps(run_inputs(results), sort_keys=True)
    cfg_json, cfg_hash = config_json(cfg), config_hash(cfg)

    def write(c: sqlite3.Connection) -> dict[str, int]:
        n = {"seed": 0, "seed_user": 0, "candidate": 0, "candidate_seed": 0}
        if before is not None:
            before(c)
        for table in LINEAGE_TABLES:          # re-recording a run replaces it (backfill, retries)
            c.execute(f"DELETE FROM {table} WHERE run_id = ?", (run_id,))
        c.execute("UPDATE run SET run_trigger = ?, snapshot_run_id = ?, lineage = ?, lineage_gaps = ?"
                  " WHERE id = ?", (trigger, snapshot_run_id, lineage, json.dumps(list(gaps)), run_id))
        c.execute("INSERT INTO run_input (run_id, config, config_hash, inputs) VALUES (?, ?, ?, ?)"
                  " ON CONFLICT (run_id) DO UPDATE SET config = excluded.config,"
                  " config_hash = excluded.config_hash, inputs = excluded.inputs",
                  (run_id, cfg_json, cfg_hash, inputs))
        for r in results:
            p = r.profile
            c.execute("INSERT OR REPLACE INTO profile (run_id, lane, body) VALUES (?, ?, ?)",
                      (run_id, r.lane, json.dumps(p.to_dict(), sort_keys=True)))
            for rank, s in enumerate(p.seeds, 1):
                c.execute("INSERT INTO seed (run_id, lane, media_type, tmdb_id, title, year, rank, strength,"
                          " rank_score, finishers, engagers, genres, excluded_by)"
                          " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                          (run_id, r.lane, s.media_type, s.tmdb_id, s.title, s.year, rank, s.strength,
                           s.rank_score, s.finishers, s.engagers, json.dumps(s.genres)))
                n["seed"] += 1
                for v in s.viewers:
                    c.execute("INSERT INTO seed_user (run_id, lane, media_type, tmdb_id, plex_user_id, user_name,"
                              " engagement, finished, share, display_name) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                              (run_id, r.lane, s.media_type, s.tmdb_id, v.plex_user_id, v.user_name,
                               v.engagement, int(v.finished), v.share, v.display_name))
                    n["seed_user"] += 1
            for e in getattr(p, "excluded", []):   # seeds left out, with why (M1.8; no rank, no viewers)
                c.execute("INSERT INTO seed (run_id, lane, media_type, tmdb_id, title, year, rank, strength,"
                          " rank_score, finishers, engagers, genres, excluded_by)"
                          " VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, NULL, '[]', ?)",
                          (run_id, r.lane, e["media_type"], e["tmdb_id"], e["title"], e["year"], e["excluded_by"]))
                n["seed"] += 1
            for cand, outcome, sc in r.outcomes():
                c.execute(
                    "INSERT INTO candidate (run_id, lane, media_type, tmdb_id, title, year, sources, outcome,"
                    " drop_reason, score, base_score, rank, features, multipliers, mmr_penalty, new_release, reason,"
                    " pick_rank, slot, main_genre, genres)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)",
                    (run_id, r.lane, cand.media_type, cand.tmdb_id, cand.title, cand.year,
                     json.dumps(sorted(cand.sources)), outcome, cand.drop_reason,
                     sc.score if sc else None, sc.score if sc else None, sc.rank if sc else None,
                     json.dumps(sc.features, sort_keys=True) if sc else None,
                     sc.mmr_penalty if sc else None, int(sc.new_release) if sc else None,
                     sc.reason if sc else None, sc.pick_rank if sc else None, sc.slot if sc else None,
                     sc.main_genre if sc else None, json.dumps(sc.genres) if sc else None))
                n["candidate"] += 1
                for direction, weights in (("forward", cand.seeds_fwd), ("reverse", cand.seeds_rev)):
                    for seed_id, w in weights.items():
                        c.execute("INSERT INTO candidate_seed (run_id, lane, media_type, cand_tmdb_id, seed_tmdb_id,"
                                  " direction, weight) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                  (run_id, r.lane, cand.media_type, cand.tmdb_id, seed_id, direction, w))
                        n["candidate_seed"] += 1
        if after is not None:
            after(c)
        return n

    return FeedbackStore(db).write_now(write, busy_ms=busy_ms)


def record_lineage(db: DB, run_id: int, results: list[Any], *, cfg: Config, snapshot_run_id: int | None,
                   trigger: str | None) -> str | None:
    """`persist_cycle`, but a failure is logged and returned (for the report), never raised."""
    try:
        counts = persist_cycle(db, run_id, results, cfg=cfg, snapshot_run_id=snapshot_run_id, trigger=trigger)
    except Exception as e:  # noqa: BLE001 - the run itself succeeded; lineage is best effort
        log.exception("lineage for run %s not recorded", run_id)
        try:                                  # at least mark the gap, so explain says so
            # never downgrade a run whose earlier recording (native or backfill) is complete
            FeedbackStore(db).write_now(lambda c: c.execute(
                "UPDATE run SET run_trigger = ?, snapshot_run_id = ?, lineage = 'none', lineage_gaps = ?"
                " WHERE id = ? AND (lineage IS NULL OR lineage = 'none')",
                (trigger, snapshot_run_id, json.dumps(["lineage not recorded"]), run_id)), busy_ms=2000)
        except Exception:  # noqa: BLE001 - nothing more to do; the log has the first error
            log.warning("couldn't mark run %s as missing lineage", run_id)
        return f"lineage not recorded: {type(e).__name__}: {e}"[:300]
    log.info("lineage for run %s: %s", run_id, counts)
    return None


def summary_lanes(db, run_id: int) -> dict | None:
    """The `lanes` dict of a run's summary JSON, or None."""
    row = db.conn.execute("SELECT summary FROM run WHERE id = ?", (run_id,)).fetchone()
    summary = json.loads(row["summary"]) if row and row["summary"] else {}
    lanes = summary.get("lanes") if isinstance(summary, dict) else None
    return lanes if isinstance(lanes, dict) and lanes else None


def recorded_picks(db, run_id: int) -> dict[str, list[int]]:
    """Per lane, what a run picked, in pick order: its summary's list (every pick, added or skipped as
    already in Radarr/Sonarr), else its `recommendation` rows (added picks only). `db` has `.conn`."""
    lanes = summary_lanes(db, run_id)
    if lanes:
        return {lane: [int(p["tmdb_id"]) for p in (v.get("picks") or [])] for lane, v in lanes.items()}
    out: dict[str, list[int]] = {}
    for r in db.conn.execute("SELECT lane, tmdb_id FROM recommendation WHERE run_id = ? AND kind = 'new' ORDER BY id",
                             (run_id,)):
        out.setdefault(r["lane"], []).append(r["tmdb_id"])
    return out


def recorded_titles(db, run_id: int) -> dict[tuple[str, int], str]:
    """(lane, tmdb_id) -> title for a run's recorded picks (summary, then recommendation rows)."""
    out = {(r["lane"], r["tmdb_id"]): r["title"] for r in db.conn.execute(
        "SELECT lane, tmdb_id, title FROM recommendation WHERE run_id = ? AND kind = 'new'", (run_id,))}
    for lane, v in (summary_lanes(db, run_id) or {}).items():
        for p in v.get("picks") or []:
            if p.get("title"):
                out[(lane, int(p["tmdb_id"]))] = p["title"]
    return out


def display_names(db) -> dict[int, str]:
    """Plex user id -> the name to show (owner decision 2026-12-01). One precedence everywhere:
    Tautulli's friendly name, else the username the viewer's plays were recorded under, else the
    identity map's (Seerr) name, which only people without plays (responders, watchers) reach.
    "Latest" follows the data's age (the snapshot a run used), not the run id: a dry run over an old
    snapshot can't bring back an old name. Older runs and backfills get later names this way."""
    out: dict[int, str] = {}
    for r in db.conn.execute("SELECT plex_user_id, plex_name FROM identity WHERE plex_name IS NOT NULL"):
        out[r[0]] = r[1]
    # one ordered pass per column (oldest data first, so the latest overwrites): linear, no subqueries
    for col in ("user_name", "display_name"):               # usernames over Seerr, friendly names over both
        for r in db.conn.execute(
                f"SELECT DISTINCT su.plex_user_id, su.{col}, COALESCE(r.snapshot_run_id, r.id) AS age, r.id"
                f" FROM seed_user su JOIN run r ON r.id = su.run_id"
                f" WHERE su.plex_user_id IS NOT NULL AND su.{col} IS NOT NULL ORDER BY age, r.id, su.{col}"):
            out[r[0]] = r[1]
    return out


def viewer_name(names: dict[int, str], plex_user_id: int | None, recorded: str | None) -> str:
    """How a seed viewer is shown: `display_names`' answer for that Plex id (friendly name, else the
    latest username, else Seerr's), else the name recorded with this play."""
    if plex_user_id is not None and plex_user_id in names:
        return names[plex_user_id]
    return recorded or "a Plex account (name unknown)"


BASELINE_KEY = "baseline_watch_rate"
BASELINE_EVERY_S = 6 * 86400


def record_resurface_baseline(db, snap: dict, *, window_days: int, now: float | None = None) -> str | None:
    """R-S2, the concurrent baseline (owner decision 2): titles eligible but not chosen, each counted once at its
    first eligible live run; a hit = finished within `window_days` of that run by the conversion rules (movie:
    a play of 50 % or more; show: one viewer reached half of season 1). Titles resurfaced inside their window
    are left out. Recomputed after every live run (cheap); best effort: returns a message on failure, never raises."""
    import time

    from .console.metrics import RESURFACE_BASELINE_KEY
    from .resurface_store import eligible_history
    now = now or time.time()
    try:
        day = 86400
        marked = {(r["media_type"], r["tmdb_id"]): r["imported_at"] for r in db.conn.execute(
            "SELECT media_type, tmdb_id, imported_at FROM recommendation WHERE kind = 'resurfaced'")}
        s1 = {s["tmdb_id"]: s.get("s1_total") for s in snap.get("sonarr", []) if s.get("tmdb_id")}
        movie_plays: dict[int, list[float]] = {}
        ep_plays: dict[int, dict[str, set]] = {}
        for p in snap.get("plays", []):
            if (p.get("percent_complete") or 0) < 50:
                continue
            if p["media_type"] == "movie":
                movie_plays.setdefault(p["tmdb_id"], []).append(p["date"])
            elif p.get("season") == 1:
                ep_plays.setdefault(p["tmdb_id"], {}).setdefault(p["user"], set()).add((p.get("episode_key"), p["date"]))
        resolved = hits = m_resolved = m_hits = 0
        for h in eligible_history(db.conn):
            start, end = h["first_at"], h["first_at"] + window_days * day
            if end > now:
                continue
            at = marked.get((h["media_type"], h["tmdb_id"]))
            if at is not None and start <= at <= end:
                continue
            if h["media_type"] == "movie":
                hit = any(start <= d <= end for d in movie_plays.get(h["tmdb_id"], []))
            else:
                need = max(1, (s1.get(h["tmdb_id"]) or 2) // 2)
                hit = any(len({k for k, d in eps if start <= d <= end}) >= need
                          for eps in ep_plays.get(h["tmdb_id"], {}).values())
            resolved += 1
            hits += int(hit)
            if h["media_type"] == "movie":
                m_resolved += 1
                m_hits += int(hit)
        value = json.dumps({"at": now, "window_days": window_days, "resolved": resolved, "converted": hits,
                            "rate_in_window_pct": round(100 * hits / resolved, 1) if resolved else None,
                            "movies_resolved": m_resolved,
                            "movies_pct": round(100 * m_hits / m_resolved, 1) if m_resolved else None})
        FeedbackStore(db).write_now(lambda c: c.execute(
            "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (RESURFACE_BASELINE_KEY, value)), busy_ms=2000)
    except Exception as e:  # noqa: BLE001 - best effort
        if db.conn.in_transaction:
            db.conn.rollback()
        log.warning("resurface baseline not recorded: %s", type(e).__name__)
        return f"resurface baseline not recorded: {type(e).__name__}"
    return None


def record_baseline(db, snap: dict, radarr, *, window_days: int, now: float | None = None,
                    resurfaced_tags: tuple[str, ...] = ("resurfaced", "resurfaced-past")) -> str | None:
    """The scoreboard's baseline (M1.7): the watch rate of Kometa-added movies (`pmm` tag), measured
    the way picks are (within `window_days` of import). Weekly, best effort: a failure is logged and
    returned for the report, never raised (the run itself succeeded)."""
    import time

    from .baseline import watch_rate
    now = now or time.time()
    try:
        raw = db.conn.execute("SELECT value FROM kv WHERE key = ?", (BASELINE_KEY,)).fetchone()
        if raw and now - json.loads(raw[0]).get("at", 0) < BASELINE_EVERY_S:
            return None
        resurfaced_tags = set(resurfaced_tags)               # resurface R6.3: measured on their own
        pmm = [m for m in snap.get("radarr", []) if (m.get("has_file") or m.get("file_added")) and "pmm" in m.get("tags", [])]
        movies = [m for m in pmm if not resurfaced_tags & set(m.get("tags", []))]
        if not movies:
            return None
        r = watch_rate(movies, snap["plays"], radarr, db, window_days, now=now)
        value = json.dumps({"at": now, "group": "Kometa-added movies (pmm tag)", "window_days": window_days,
                            "resolved": r["resolved"], "converted": r["converted_in_window"],
                            "rate_in_window_pct": r["rate_in_window_pct"], "resurfaced_moved_out": len(pmm) - len(movies)})
        FeedbackStore(db).write_now(lambda c: c.execute(
            "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (BASELINE_KEY, value)), busy_ms=2000)
    except Exception as e:  # noqa: BLE001 - best effort
        if db.conn.in_transaction:            # e.g. first_import's cache write timed out mid-transaction
            db.conn.rollback()
        log.warning("baseline not recorded: %s", e)
        return f"baseline not recorded: {type(e).__name__}"
    return None
