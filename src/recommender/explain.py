"""`replay` (M2.3) and `explain` (M1.4, M1.5): what a recorded run would pick again, and why a pick was made.

`replay(db, run_id)` rebuilds the cycle from the run's snapshot, its `run_input` (the engine config it
ran with, `today`, the `recommended` keys and every lane's LLM suggestions) and its response archive,
with no network: `ArchiveTmdb` refuses anything the run didn't read. It compares the picks with the
recorded ones. Runs that can't be replayed say why (`ReplayUnavailable`): no lineage, no archive,
inputs missing or from a newer format.

`explain(...)` returns the one dict the CLI (`recommender explain --json`) and the console's why page
use. Every field is either a value or an explicit gap message ("seed weights not recorded for this
run"), never blank.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from . import archive
from .archive import ArchiveMiss, ArchiveTmdb
from .config import Config
from .db import DB
from .feedback.schedule import TZ
from .lineage import ENGINE_SECTIONS, display_names, recorded_picks, viewer_name
from .rules import PickRules, SeedExclusions
from .pipeline import run_cycle
from .lanes import LANES

INPUTS_VERSIONS = (1, 2, 3)    # 2 adds the seed exclusions (T29), 3 blocks and pins (T30)
# The seeds message when lineage was recorded and no seed title led to the pick (the explainer's facts tell
# this apart from "seed weights not recorded", T5 review).
NO_SEEDS = "no seed titles led here"
NO_LINEAGE_GAPS = ["seed weights not recorded for this run", "runners-up not recorded for this run",
                   "drop reasons not recorded for this run"]
SOURCE_WORDS = {"seed_recs": "recommended from a seed title", "discover": "highly rated in a favourite genre",
                "new_release": "a new release", "trending": "trending this week", "llm": "suggested by the LLM",
                "anticipated": "admitted as an anticipated sequel", "pin": "pinned by the owner",
                "resurface": "already on Plex: resurfaced"}
# The only label maps for features and slots: the why page, the explainer's facts and its checker use these.
# Each label names what is measured, true at any value: never a claim ("well reviewed"), never the verbs the
# explainer's checks forbid ("similar", "watched", "finished": TMDB links are collaborative, seeds come from
# engaged viewers, E2.4/E2.5).
FEATURE_WORDS = {
    "seed_affinity": "TMDB recommendation links from seed titles",
    "taste": "fit with the household's genres and languages",
    "quality": "vote-weighted TMDB rating",
    "breadth": "how many viewers engaged with its seed titles",
    "freshness": "how recent it is",
    "discovery": "rating relative to how few votes it has",
    "saturation": "how widely known it already is",
}
SLOT_WORDS = {"new_release": "new-release slot", "mmr": "regular slot", "pin": "pinned by the owner",
              "replacement": "replacement slot"}   # usage tuning 2: in place of a pick with no release


class ReplayUnavailable(Exception):
    """This run can't be replayed exactly; the message says why."""


@dataclass
class ReplayResult:
    run_id: int
    identical: bool
    lanes: dict[str, dict[str, list]] = field(default_factory=dict)   # lane -> {recorded, replayed}
    resurface: dict[str, list] | str = "not recorded for this run"     # {recorded, replayed} chosen keys (R2.6)

    def diff(self) -> list[str]:
        out = []
        for lane, v in self.lanes.items():
            if v["recorded"] != v["replayed"]:
                out.append(f"{lane}: recorded {v['recorded']} != replayed {v['replayed']}")
        if isinstance(self.resurface, dict) and self.resurface["recorded"] != self.resurface["replayed"]:
            out.append(f"resurfaced: recorded {self.resurface['recorded']} != replayed {self.resurface['replayed']}")
        return out


def _run(db: DB, run_id: int) -> sqlite3.Row:
    row = db.conn.execute("SELECT * FROM run WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise ReplayUnavailable(f"run {run_id} doesn't exist")
    return row


def replay_inputs(db: DB, run_id: int) -> tuple[Config, dict, dict, dict[str, Any]]:
    """(engine config, inputs, snapshot, archive bodies) for a recorded run, or ReplayUnavailable.

    Every reason a stored run can't be replayed becomes ReplayUnavailable (exit 2), never a traceback
    (which would exit 1, the code for "picks differ")."""
    run = _run(db, run_id)
    if run["lineage"] not in ("native", "backfill"):
        why = "; ".join(json.loads(run["lineage_gaps"] or "[]")) or "recorded before lineage existed"
        raise ReplayUnavailable(f"run {run_id} has no lineage ({why})")
    ri = db.conn.execute("SELECT * FROM run_input WHERE run_id = ?", (run_id,)).fetchone()
    if ri is None:
        raise ReplayUnavailable(f"run {run_id} has no recorded inputs")
    inputs = json.loads(ri["inputs"])
    v = inputs.get("v")
    if v not in INPUTS_VERSIONS:
        raise ReplayUnavailable(f"run {run_id}: inputs format {v!r} not understood (expected one of {INPUTS_VERSIONS})")
    if v == 2 and not isinstance(inputs.get("seed_exclusions"), dict):
        raise ReplayUnavailable(f"run {run_id}: inputs format 2 without its seed exclusions")
    if v == 3 and not isinstance(inputs.get("owner_rules"), dict):
        raise ReplayUnavailable(f"run {run_id}: inputs format 3 without its owner rules")
    for key in ("today", "recommended", "lanes", "llm"):
        if inputs.get(key) is None:
            raise ReplayUnavailable(f"run {run_id}: recorded inputs lack {key!r} (a recording bug)")
    if not db.conn.execute("SELECT 1 FROM run_response WHERE run_id = ? LIMIT 1", (run_id,)).fetchone():
        raise ReplayUnavailable(f"no archive for run {run_id}")
    if run["snapshot_run_id"] is None:
        raise ReplayUnavailable(f"run {run_id} has no snapshot recorded")
    stored = json.loads(ri["config"])
    try:
        base = Config.model_validate({"urls": stored.get("urls") or {"tautulli": "", "plex": "", "seerr": "",
                                                                      "radarr": "", "sonarr": ""}})
        cfg = Config.model_validate({**base.model_dump(mode="json"),
                                     **{k: stored[k] for k in ENGINE_SECTIONS if k in stored}})
        today = dt.date.fromisoformat(inputs["today"])
    except (ValidationError, TypeError, ValueError) as e:
        raise ReplayUnavailable(f"run {run_id}: its stored config or date no longer loads ({type(e).__name__})") from None
    cfg.dry_run = True                       # a replay never acts, whatever the stored config said
    cfg.data_dir = Path(db.path).parent      # never the stored (deployment) data_dir
    # every lane this config runs must have its suggestions recorded; else the replay would treat
    # them as "none" and report a spurious difference
    missing = [lane for lane in LANES if (lc := cfg.output.lanes.get(lane)) and lc.cap > 0 and lane not in inputs["llm"]]
    if missing:
        raise ReplayUnavailable(f"run {run_id}: no recorded LLM suggestions for lane(s) {', '.join(missing)}")
    try:
        snap = db.load_snapshot(run["snapshot_run_id"])
    except KeyError:
        raise ReplayUnavailable(f"run {run_id}: its snapshot (run {run['snapshot_run_id']}) is gone") from None
    try:                                      # v2: the seed exclusions the run applied (T29)
        excl = SeedExclusions.from_inputs(inputs) if "seed_exclusions" in inputs else None
        pick = PickRules.from_inputs(inputs) if "owner_rules" in inputs else None
    except (TypeError, ValueError, KeyError) as e:
        raise ReplayUnavailable(f"run {run_id}: its recorded seed exclusions or owner rules don't load "
                                f"({type(e).__name__})") from None
    inputs = {**inputs, "today": today, "_exclusions": excl, "_pick_rules": pick}
    return cfg, inputs, snap, archive.load(db, run_id)


def replay(db: DB, run_id: int) -> ReplayResult:
    cfg, inputs, snap, bodies = replay_inputs(db, run_id)
    try:
        results = run_cycle(cfg, snap, ArchiveTmdb(bodies), db, None, today=inputs["today"],
                            recommended={(m, int(t)) for m, t in inputs["recommended"]},
                            llm_suggestions={lane: v["suggestions"] for lane, v in inputs["llm"].items()},
                            exclusions=inputs["_exclusions"], pick_rules=inputs["_pick_rules"])
    except ArchiveMiss as e:
        raise ReplayUnavailable(f"run {run_id}: the archive lacks a response the replay needed ({e})") from None
    out = ReplayResult(run_id=run_id, identical=True)
    replayed = {r.lane: [p.c.tmdb_id for p in r.picks] for r in results}
    backfilled = _run(db, run_id)["lineage"] == "backfill"
    # a backfilled run is compared with what the run itself recorded (its summary's picks), not with
    # the candidate rows the backfill wrote from its own replay (that would be circular)
    original = recorded_picks(db, run_id) if backfilled else {}
    for lane in sorted(set(inputs["lanes"]) | set(replayed) | set(original)):
        if backfilled:
            recorded = original.get(lane, [])
        else:
            recorded = [r[0] for r in db.conn.execute(
                "SELECT tmdb_id FROM candidate WHERE run_id = ? AND lane = ? AND outcome IN ('picked', 'pinned')"
                " ORDER BY pick_rank",
                (run_id, lane))]
        out.lanes[lane] = {"recorded": recorded, "replayed": replayed.get(lane, [])}
        if recorded != replayed.get(lane, []):
            out.identical = False
    try:
        out.resurface = _replay_resurface(db, run_id, cfg, inputs, snap, bodies, results)
    except ArchiveMiss as e:
        raise ReplayUnavailable(f"run {run_id}: the archive lacks a response resurfacing needed ({e})") from None
    if isinstance(out.resurface, dict) and out.resurface["recorded"] != out.resurface["replayed"]:
        out.identical = False
    return out


def _replay_resurface(db: DB, run_id: int, cfg: Config, inputs: dict, snap: dict, bodies: dict,
                      results: list) -> dict[str, list] | str:
    """Re-run the resurfaced choice from the run's own inputs (R2.6); "not recorded" before v9 or when the run
    didn't evaluate resurfacing."""
    from . import resurface as rz
    rr = db.conn.execute("SELECT * FROM resurface_run WHERE run_id = ?", (run_id,)).fetchone()
    if rr is None:
        return "not recorded for this run"
    if rr["outcome"] in ("topoff", "off", "failed"):          # nothing was chosen to compare with
        return f"not evaluated ({rr['outcome']})"
    try:
        stored = json.loads(rr["inputs"] or "{}")
        stored["resurfaced"] = [list(k) for k in stored.get("resurfaced", [])] if "resurfaced" in stored else None
        int(stored.get("cycle_start", rr["cycle_start"]))
    except (ValueError, TypeError, KeyError) as e:
        raise ReplayUnavailable(f"run {run_id}: its recorded resurfacing inputs don't load ({type(e).__name__})") from None
    if stored["resurfaced"] is None:
        del stored["resurfaced"]
    before = ({(m, int(t)) for m, t in stored["resurfaced"]} if "resurfaced" in stored else
              {(m, int(t)) for m, t in db.conn.execute(
                  "SELECT media_type, tmdb_id FROM recommendation WHERE kind = 'resurfaced' AND run_id < ?", (run_id,))})
    pick = inputs.get("_pick_rules")
    blocks = set(pick.blocks) if pick is not None else (None if rr["outcome"] == "blocks_unknown" else set())
    started = stored.get("run_ts") or db.conn.execute("SELECT started_at FROM run WHERE id = ?", (run_id,)).fetchone()[0]
    ctx = rz.Ctx(cfg=cfg, run_ts=started, recommended={(m, int(t)) for m, t in inputs["recommended"]} | before,
                 resurfaced=before, blocks=blocks)
    o = rz.select(snap, ctx, results, ArchiveTmdb(bodies), cfg, inputs["today"],
                  start=int(stored.get("cycle_start", rr["cycle_start"])), sections=dict(cfg.plex_sections))
    recorded = [[r[0], r[1]] for r in db.conn.execute(
        "SELECT media_type, tmdb_id FROM resurface_candidate WHERE run_id = ? AND outcome = 'chosen'"
        " ORDER BY media_type, tmdb_id", (run_id,))]
    return {"recorded": recorded, "replayed": sorted([list(c.key) for c in o.choices])}


# --- explain --------------------------------------------------------------------------------------
# The dict contract (the CLI's --json and the console's why page, T23): always exactly KEYS. A value
# is real data, or a plain message saying why there's none ("not recorded for this run", "not
# picked"); never "" and never None, except `rec_id` (None = no recommendation row). Always plain
# values: run_id, run_kind, run_started, lineage, gaps (list), media_type, tmdb_id, outcome. A value or
# a message string: title, year, lane, score, drop_reason ("not dropped"), reason, main_genre,
# run_trigger, and the list/dict fields other_lanes, sources, features, rank, pick, genres, seeds,
# runners_up, added, feedback, rules, multipliers. Times are ISO 8601 with their UTC offset. A blank
# that slips through (a bug) is replaced by a message and named in `gaps`, so a page never fails on it.

KEYS = ("run_id", "run_kind", "run_trigger", "run_started", "lineage", "gaps", "media_type", "tmdb_id", "rec_id",
        "title", "year", "lane", "other_lanes", "outcome", "drop_reason", "reason", "score", "sources", "features",
        "rank", "pick", "main_genre", "genres", "seeds", "runners_up", "added", "feedback", "rules", "multipliers",
        "resurface")


def _iso(ts: float | None) -> str | None:
    return dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="minutes") if ts is not None else None


def _viewer(names: dict[int, str], plex_user_id: int | None) -> str:
    """A responder's name (T24b precedence via `display_names`), else unknown."""
    if plex_user_id is None:
        return "someone (not linked)"
    return names.get(plex_user_id, "a Plex account (name unknown)")


def _feedback(db: DB, rec_id: int | None) -> list[dict] | str:
    if rec_id is None:
        return "no feedback: not a recommendation"
    rows = db.conn.execute("SELECT source, answer, plex_user_id, updated_at FROM feedback WHERE rec_id = ?"
                           " ORDER BY updated_at, id", (rec_id,)).fetchall()
    names = display_names(db) if any(r["plex_user_id"] is not None for r in rows) else {}   # once per page
    return [{"source": r["source"], "answer": r["answer"], "viewer": _viewer(names, r["plex_user_id"]),
             "at": _iso(r["updated_at"])} for r in rows] or "no feedback yet"


def explain(db: DB, *, rec_id: int | None = None, run_id: int | None = None, media_type: str | None = None,
            tmdb_id: int | None = None) -> dict:
    """Why a title was (or wasn't) picked. Pass a recommendation id, or (run, media_type, tmdb_id)."""
    rec = None
    if rec_id is not None:
        rec = db.conn.execute("SELECT * FROM recommendation WHERE id = ?", (rec_id,)).fetchone()
        if rec is None:
            raise LookupError(f"no recommendation {rec_id}")
        run_id, media_type, tmdb_id = rec["run_id"], rec["media_type"], rec["tmdb_id"]
    elif None in (run_id, media_type, tmdb_id):
        raise ValueError("pass rec_id, or run_id + media_type + tmdb_id")
    else:
        rec = db.conn.execute("SELECT * FROM recommendation WHERE run_id = ? AND media_type = ? AND tmdb_id = ?",
                              (run_id, media_type, tmdb_id)).fetchone()
    run = db.conn.execute("SELECT * FROM run WHERE id = ?", (run_id,)).fetchone()
    if run is None:
        raise LookupError(f"no run {run_id}")
    # the same title can be a candidate in two lanes: a recommendation's own lane only (another lane's
    # "dropped" must never sit beside its added status); else prefer picked, then ranked, then dropped
    if rec is not None:
        cand = db.conn.execute("SELECT * FROM candidate WHERE run_id = ? AND media_type = ? AND tmdb_id = ?"
                               " AND lane = ?", (run_id, media_type, tmdb_id, rec["lane"])).fetchone()
    else:
        cand = db.conn.execute(
            "SELECT * FROM candidate WHERE run_id = ? AND media_type = ? AND tmdb_id = ?"
            " ORDER BY CASE outcome WHEN 'picked' THEN 0 WHEN 'pinned' THEN 0 WHEN 'replacement' THEN 0"
            " WHEN 'ranked' THEN 1 ELSE 2 END, lane",
            (run_id, media_type, tmdb_id)).fetchone()
    has_lineage = run["lineage"] in ("native", "backfill")
    gaps = list(json.loads(run["lineage_gaps"] or "[]")) if run["lineage"] else []
    nr = "not recorded for this run"
    out: dict[str, Any] = {
        "run_id": run_id, "run_kind": run["kind"],
        "run_trigger": run["run_trigger"] or ({"dry-run": "none (dry run)", "preview": "none (preview)"}.get(run["kind"]) or nr),
        "run_started": _iso(run["started_at"]), "lineage": run["lineage"] or "none", "gaps": gaps,
        "media_type": media_type, "tmdb_id": tmdb_id, "rec_id": rec["id"] if rec else None,
        "title": "unknown title", "year": "year unknown", "lane": "unknown lane", "other_lanes": [],
        "outcome": "unknown", "drop_reason": "not dropped", "reason": "no reason recorded",
        "score": "not scored", "sources": "sources not recorded", "features": f"feature scores {nr}", "rank": nr,
        "pick": "not picked", "main_genre": nr, "genres": nr, "seeds": f"seed weights {nr}",
        "runners_up": f"runners-up {nr}", "added": "not added (not picked, or a dry run)",
        "feedback": _feedback(db, rec["id"] if rec else None),
        "rules": "no owner rules yet",                       # T28-T31
        "multipliers": "feedback multipliers not active yet",  # T35
        "resurface": "not resurfaced",
    }
    if rec is not None and "kind" in rec.keys() and rec["kind"] == "resurfaced":   # never the cycle's candidate rows
        return _checked(_resurfaced(db, run_id, rec, out))
    if rec is not None:
        out["added"] = {"status": rec["status"], "added_at": _iso(rec["added_at"])}
    if cand is None:                            # no lineage for this title: what the stored data allows (M1.5)
        if not has_lineage:
            out["gaps"] = gaps + [g for g in NO_LINEAGE_GAPS if g not in gaps]
        if rec is None:
            out["gaps"] = out["gaps"] + ["this title isn't in the run's records"]
            return _checked(out)
        feats = json.loads(rec["features"] or "{}")
        if feats:
            out["gaps"] = out["gaps"] + ["feature weights not recorded for this run"]
        lanes_seen = [r[0] for r in db.conn.execute(
            "SELECT lane FROM candidate WHERE run_id = ? AND media_type = ? AND tmdb_id = ? ORDER BY lane",
            (run_id, media_type, tmdb_id))] if has_lineage else None
        out.update(title=rec["title"], lane=rec["lane"], outcome="picked", score=rec["score"],
                   other_lanes=lanes_seen if lanes_seen is not None else f"other lanes {nr}",
                   sources=_sources(json.loads(rec["sources"] or "[]")), pick=f"picked; pick order {nr}",
                   features=_features(feats, None) if feats else out["features"])
        if rec["year"] is not None:
            out["year"] = rec["year"]
        if rec["reason"]:
            out["reason"] = rec["reason"]
        return _checked(out)
    weights = _weights(db, run_id)
    if weights is None:
        out["gaps"] = out["gaps"] + ["feature weights not recorded for this run"]
    feats = json.loads(cand["features"]) if cand["features"] else None
    lane = cand["lane"]
    outcome = cand["outcome"]
    ranked_total = db.conn.execute("SELECT COUNT(*) FROM candidate WHERE run_id = ? AND lane = ? AND rank IS NOT NULL",
                                   (run_id, lane)).fetchone()[0]
    dropped = f"dropped ({cand['drop_reason']})"
    out.update(
        title=cand["title"] or out["title"], lane=lane, outcome=outcome,
        sources=_sources(json.loads(cand["sources"] or "[]")),
        features=_features(feats, weights) if feats else f"not scored: {dropped}",
        rank={"rank": cand["rank"], "of": ranked_total} if cand["rank"] else (
            "not ranked: pinned by an owner rule (it wasn't among the scored titles)" if outcome == "pinned"
            else f"not ranked: {dropped}"),
        main_genre=cand["main_genre"] or ("none" if feats else f"not scored: {dropped}"),
        genres=(json.loads(cand["genres"]) or "none") if cand["genres"] else ("none" if feats else f"not scored: {dropped}"),
        seeds=_seeds(db, run_id, lane, media_type, tmdb_id),
        runners_up=[{"tmdb_id": r["tmdb_id"], "title": r["title"], "rank": r["rank"], "score": r["score"]}
                    for r in db.conn.execute(
                        "SELECT tmdb_id, title, rank, score FROM candidate WHERE run_id = ? AND lane = ?"
                        " AND outcome = 'ranked' ORDER BY rank LIMIT 5", (run_id, lane))],
        other_lanes=[r[0] for r in db.conn.execute(
            "SELECT lane FROM candidate WHERE run_id = ? AND media_type = ? AND tmdb_id = ? AND lane != ? ORDER BY lane",
            (run_id, media_type, tmdb_id, lane))],
    )
    if cand["year"] is not None:
        out["year"] = cand["year"]
    if cand["score"] is not None:
        out["score"] = cand["score"]
    if cand["drop_reason"]:
        out["drop_reason"] = cand["drop_reason"]
    reason = cand["reason"] or (rec["reason"] if rec else None)
    if reason:
        out["reason"] = reason
    elif outcome == "dropped":
        out["reason"] = f"no reason: {dropped}"
    elif outcome == "ranked":
        out["reason"] = "no reason: ranked but not picked"
    if outcome in ("picked", "pinned", "replacement"):
        out["pick"] = {"order": cand["pick_rank"], "slot": cand["slot"] or "mmr",
                       "slot_words": SLOT_WORDS.get(cand["slot"] or "mmr", cand["slot"] or "mmr"),
                       "diversity_penalty": cand["mmr_penalty"] if cand["mmr_penalty"] is not None else 0.0}
        if rec is None and run["kind"] not in ("dry-run", "preview"):   # previews are "not live" too
            out["added"] = "not added (see the run report)"
    elif outcome == "ranked":
        out["pick"] = f"not picked: ranked {cand['rank']} of {ranked_total}"
    else:
        out["pick"] = f"not picked: {dropped}"
    out["rules"] = _rules(db, run_id, (media_type, tmdb_id), lane)
    if not out["seeds"]:                        # never blank (M1.5): say why there are none
        src = out["sources"]
        out["seeds"] = NO_SEEDS + ": found by " + (
            ", ".join(x["meaning"] for x in src) if isinstance(src, list) else "an unrecorded source")
    if not out["runners_up"]:
        out["runners_up"] = "no runners-up in this lane (every ranked title was picked)"
    return _checked(out)


def _resurfaced(db: DB, run_id: int, rec: sqlite3.Row, out: dict) -> dict:
    """A resurfaced title (resurface R6.1): its `resurface_candidate` row and `resurface_pick`, never `candidate`."""
    from .resurface import LIBRARY_NAMES
    rc = db.conn.execute("SELECT * FROM resurface_candidate WHERE run_id = ? AND media_type = ? AND tmdb_id = ?",
                         (run_id, rec["media_type"], rec["tmdb_id"])).fetchone()
    rp = db.conn.execute("SELECT * FROM resurface_pick WHERE rec_id = ?", (rec["id"],)).fetchone()
    names = display_names(db)
    req = [names.get(i, "a Plex account (name unknown)") for i in json.loads((rp["requested_by"] if rp else None) or "[]")]
    out["added"] = {"status": rec["status"], "added_at": _iso(rec["added_at"])}
    out.update(title=rec["title"], lane=rec["lane"], outcome="resurfaced", score=rec["score"],
               sources=_sources(["resurface"]), other_lanes=[],
               pick="resurfaced: already on Plex, tagged for the collection (nothing downloaded)")
    if rec["year"] is not None:
        out["year"] = rec["year"]
    if rec["reason"]:
        out["reason"] = rec["reason"]
    days = round((rp["marked_at"] - rp["plex_added_at"]) / 86400) if rp and rp["plex_added_at"] else None
    out["resurface"] = {
        "source": rp["source"] if rp else "not recorded", "requested_by": req,
        "days_on_server": days if days is not None else "not recorded",
        "maintainerr": (rp["maintainerr"] if rp and rp["maintainerr"] else "not recorded"),
        "library": LIBRARY_NAMES.get(rec["lane"], rec["lane"]),
        "library_wanted": LIBRARY_NAMES.get(rp["lane_wanted"], rp["lane_wanted"]) if rp else "not recorded",
        "unmarked": (rp["unmarked_why"] if rp and rp["unmarked_at"] else None)}
    if rc is None:
        out["gaps"] = out["gaps"] + ["the resurfaced pool for this run isn't recorded"]
        return out
    weights = _weights(db, run_id)
    feats = json.loads(rc["features"] or "{}")
    total = db.conn.execute("SELECT COUNT(*) FROM resurface_candidate WHERE run_id = ? AND lane = ?",
                            (run_id, rc["lane"])).fetchone()[0]
    out.update(features=_features(feats, weights) if feats else out["features"],
               rank={"rank": rc["rank"], "of": total} if rc["rank"] else out["rank"],
               main_genre=rc["main_genre"] or "none", genres=json.loads(rc["genres"] or "[]") or "none",
               seeds=_seed_rows(db, run_id, rc["lane"], _edges(json.loads(rc["seeds"] or "[]"))),
               runners_up=[{"tmdb_id": r["tmdb_id"], "title": r["title"], "rank": r["rank"], "score": r["score"]}
                           for r in db.conn.execute("SELECT tmdb_id, title, rank, score FROM resurface_candidate WHERE"
                                                    " run_id = ? AND lane = ? AND outcome = 'eligible' ORDER BY rank LIMIT 5",
                                                    (run_id, rc["lane"]))])
    if rc["reason"] and not rec["reason"]:
        out["reason"] = rc["reason"]
    if not out["seeds"]:
        out["seeds"] = NO_SEEDS + ": resurfaced on its quality and the library's taste"
    if not out["runners_up"]:
        out["runners_up"] = "no other eligible title in this library this week"
    return out


def _edges(rows: list[dict]) -> dict[int, dict[str, float]]:
    edges: dict[int, dict[str, float]] = {}
    for e in rows:
        edges.setdefault(int(e["seed_tmdb_id"]), {})[e["direction"]] = e["weight"]
    return edges


def _checked(out: dict) -> dict:
    """Enforce the contract: exactly KEYS, nothing blank (a blank becomes a message and a named gap)."""
    assert set(out) == set(KEYS), set(out) ^ set(KEYS)   # a code bug; tests cover every branch
    for k in KEYS:
        v = out[k]
        if k not in ("rec_id", "gaps") and (v is None or v == "" or v == []) and k != "other_lanes":
            out[k] = "not recorded for this run"
            out["gaps"] = out["gaps"] + [f"explain: {k} was blank (a bug; please report)"]
    return {k: out[k] for k in KEYS}


def _weights(db: DB, run_id: int) -> dict[str, float] | None:
    """The run's scoring weights (from its recorded config), or None if not recorded."""
    row = db.conn.execute("SELECT config FROM run_input WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        return None
    try:
        return Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                      **{k: v for k, v in json.loads(row[0]).items() if k == "scoring"}}).scoring.weights
    except ValidationError:
        return None


def _rules(db: DB, run_id: int, pick_key: tuple, lane: str) -> list[dict] | str:
    """The owner rules whose effect in this run concerns this pick (`rules.touches`), worded like the run
    report (`rules.effect_words`), never the owner's note; else a message saying why there are none."""
    from .rules import KIND_WORDS, effect_words, touches
    from .profile import GENRE_NAMES
    try:
        rows = db.conn.execute(
            "SELECT rr.effect, rr.detail, r.kind, r.title, r.genre_id, r.media_type, r.tmdb_id, r.created_at"
            " FROM run_rule rr JOIN owner_rule r ON r.id = rr.rule_id WHERE rr.run_id = ? ORDER BY r.id", (run_id,)).fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):     # only a DB from before v5; anything else is a real error
            raise
        return "owner rule effects not recorded for this run"
    titles = {(c["media_type"], c["tmdb_id"]): c["title"] for c in db.conn.execute(
        "SELECT media_type, tmdb_id, title FROM candidate WHERE run_id = ?", (run_id,))}

    def name(key):
        return titles.get(tuple(key)) or "a title not in this run"      # never a TMDB id in the facts
    out = []
    for r in rows:
        key = (r["media_type"], r["tmdb_id"]) if r["tmdb_id"] is not None else None
        if not touches(key, r["effect"], r["detail"], pick_key, lane):
            continue
        target = (GENRE_NAMES.get(r["genre_id"]) or f"genre {r['genre_id']}") if r["kind"] == "seed_genre" else r["title"]
        out.append({"kind": KIND_WORDS.get(r["kind"], r["kind"]), "target": target,
                    "created": dt.datetime.fromtimestamp(r["created_at"], TZ).strftime("%Y-%m-%d"),
                    "effect": effect_words(r["effect"], r["detail"], name)})
    if out:
        return out
    if rows:
        return "no owner rule touched this pick in this run"
    # no run_rule rows: say "none in force" only when the run's inputs show none were active (previews and
    # runs whose effect recording failed have rules but no rows)
    ri = db.conn.execute("SELECT r.kind, ri.inputs FROM run r LEFT JOIN run_input ri ON ri.run_id = r.id"
                         " WHERE r.id = ?", (run_id,)).fetchone()
    try:
        inputs = json.loads(ri["inputs"]) if ri and ri["inputs"] else {}
    except ValueError:
        inputs = {}
    o = inputs.get("owner_rules") if isinstance(inputs, dict) else None
    if isinstance(o, dict) and not o.get("blocks") and not o.get("pins") and not inputs.get("rules"):
        return "no owner rules in force for this run"
    if ri and ri["kind"] == "preview":
        return "rule effects aren't recorded for previews"
    return "owner rule effects not recorded for this run"


def _features(feats: dict[str, float], weights: dict[str, float] | None) -> list[dict]:
    rows = []
    for name, value in feats.items():
        # scoring treats a weight missing from the dict as 0 (score.py); None only when nothing was recorded
        w = weights.get(name, 0.0) if weights is not None else None
        rows.append({"feature": name, "label": FEATURE_WORDS.get(name, name.replace("_", " ")), "value": value, "weight": w,
                     "contribution": round(w * value, 5) if w is not None else None})
    if weights is not None:                     # biggest contributor first
        return sorted(rows, key=lambda r: (-abs(r["contribution"]), r["feature"]))
    return sorted(rows, key=lambda r: (-abs(r["value"]), r["feature"]))   # values only, no weights to apply


def _sources(sources: list[str]) -> list[dict] | str:
    return [{"source": s, "meaning": SOURCE_WORDS.get(s, s)} for s in sources] or "sources not recorded"


def _seeds(db: DB, run_id: int, lane: str, media_type: str, tmdb_id: int) -> list[dict]:
    edges: dict[int, dict[str, float]] = {}
    for r in db.conn.execute("SELECT seed_tmdb_id, direction, weight FROM candidate_seed WHERE run_id = ? AND lane = ?"
                             " AND media_type = ? AND cand_tmdb_id = ?", (run_id, lane, media_type, tmdb_id)):
        edges.setdefault(r["seed_tmdb_id"], {})[r["direction"]] = r["weight"]
    return _seed_rows(db, run_id, lane, edges)


def _seed_rows(db: DB, run_id: int, lane: str, edges: dict[int, dict[str, float]]) -> list[dict]:
    names = display_names(db)
    out = []
    for seed_id, w in edges.items():
        s = db.conn.execute("SELECT title, year, rank FROM seed WHERE run_id = ? AND lane = ? AND tmdb_id = ?",
                            (run_id, lane, seed_id)).fetchone()
        viewers = db.conn.execute("SELECT user_name, finished, plex_user_id FROM seed_user WHERE run_id = ? AND lane = ?"
                                  " AND tmdb_id = ? ORDER BY engagement DESC, user_name", (run_id, lane, seed_id)).fetchall()
        # one person once, by Plex id (a renamed Plex user has two usernames with one id); finished if any
        # of their rows for this title is (still proven for this title: the T18 rule)
        people: dict[Any, dict[str, Any]] = {}
        for v in viewers:
            key = ("id", v["plex_user_id"]) if v["plex_user_id"] is not None else ("name", v["user_name"])
            p = people.setdefault(key, {"name": viewer_name(names, v["plex_user_id"], v["user_name"]), "finished": False})
            p["finished"] = p["finished"] or bool(v["finished"])
        # `finished` only ever comes from plays. Other viewers engaged by a partial watch *or a Seerr
        # request* (seed_user doesn't say which), so they're "engaged", never "watched"
        # forward + reverse = the seed's share of seed_affinity (Candidate.seeds), so the sum is meaningful
        out.append({"tmdb_id": seed_id, "title": (s["title"] if s and s["title"] else f"seed {seed_id}"),
                    "seed_rank": s["rank"] if s else None,
                    "weight": round(sum(x or 0.0 for x in w.values()), 6),
                    "forward": w.get("forward"), "reverse": w.get("reverse"),
                    "finished_by": [p["name"] for p in people.values() if p["finished"]],
                    "engaged_by": [p["name"] for p in people.values() if not p["finished"]]})
    return sorted(out, key=lambda x: (-x["weight"], x["tmdb_id"]))


def render(d: dict) -> str:
    """Plain-text form of `explain` for the terminal (every KEYS shape)."""
    lines = [f"{d['title']} ({d['year']}) - run {d['run_id']} ({d['run_kind']}, {d['run_trigger']}, {d['run_started']}),"
             f" lane {d['lane']}: {d['outcome']}"]
    if d["drop_reason"] != "not dropped":
        lines.append(f"Dropped: {d['drop_reason']}")
    lines.append(f"Reason: {d['reason']}")
    f = d["features"]
    lines.append("Features: " + f if isinstance(f, str) else "Features (biggest first): " + ", ".join(
        f"{x['feature']} {x['value']:.2f} x {x['weight']} = {x['contribution']}" if x["weight"] is not None
        else f"{x['feature']} {x['value']:.2f}" for x in f))
    r = d["rank"]
    lines.append(f"Rank: {r['rank']} of {r['of']}" if isinstance(r, dict) else f"Rank: {r}")
    p = d["pick"]
    lines.append(f"Pick: order {p['order']}, {p.get('slot_words', p['slot'])}" if isinstance(p, dict) else f"Pick: {p}")
    if isinstance(d["seeds"], str):
        lines.append(f"Seeds: {d['seeds']}")
    else:
        for x in d["seeds"][:5]:
            lines.append(f"Seed: {x['title']} (weight {x['weight']:.4f}); finished by {', '.join(x['finished_by']) or 'nobody'}")
    ru = d["runners_up"]
    lines.append(f"Runners-up: {ru}" if isinstance(ru, str) else
                 "Runners-up: " + ", ".join(f"{x['title']} (#{x['rank']})" for x in ru))
    ol = d["other_lanes"]
    if ol:
        lines.append(f"Other lanes: {ol}" if isinstance(ol, str) else "Also a candidate in: " + ", ".join(ol))
    src = d["sources"]
    lines.append(f"Sources: {src}" if isinstance(src, str) else "Sources: " + ", ".join(x["meaning"] for x in src))
    a = d["added"]
    lines.append(f"Added: {a}" if isinstance(a, str) else f"Added: {a['status']} ({a['added_at']})")
    fb = d["feedback"]
    lines.append(f"Feedback: {fb}" if isinstance(fb, str) else
                 "Feedback: " + ", ".join(f"{x['viewer']}: {x['answer']} ({x['source']})" for x in fb))
    rules = d["rules"] if isinstance(d["rules"], str) else "; ".join(
        f"{r['kind']} {r['target']}: {r['effect']}" for r in d["rules"])
    lines.append(f"Rules: {rules}; multipliers: {d['multipliers']}")
    for g in d["gaps"]:
        lines.append(f"Gap: {g}")
    return "\n".join(lines)
