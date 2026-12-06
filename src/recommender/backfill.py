"""`backfill-lineage` (M2.4): lineage for runs recorded before lineage existed, from a backup engine.db.

For each given run, the cycle is replayed **cache-only** from the backup (opened `?immutable=1`, so
nothing can write to it), with the inputs that run had:
- the snapshot it collected, and `today` = that snapshot's collection date (as the old engine did);
- the TMDB and LLM answers in the backup, each judged as of the run: a row older than its max age
  when the run started was re-fetched by the run, so the backup's copy isn't what it read (a miss);
  a row fetched after the run finished replaced what it read (a gap);
- `recommended` = the picks of earlier runs;
- the configured caps (a topoff's caps = its recorded pick count per lane: it raised caps in memory
  only; MMR is greedy and the new-release slot comes first, so the first k picks equal a run with a
  larger cap);
- no LLM suggestions for a lane whose LLM call failed or was off in the run (its summary says so).
The replayed picks are compared, in order, with the recorded ones (the run summary's pick list;
`recommendation` rows if the summary has none). The result is written into the target DB as
`lineage='backfill'`, with the bodies used archived (so the run becomes exactly replayable) and
every gap listed in `lineage_gaps`.

A recorded pick the replay doesn't reproduce keeps only its stored data (its candidate rows are
removed, so explain never shows it as "ranked" next to an added status) and is named in the gaps.
A replayed pick that wasn't recorded is stored as ranked, not picked.

Decisions: a `recommendations` list missing from the backup is a TMDB 404 (the live client never
cached 404s and returned []); a missing `details` row is an unknown title ({}), as the live client
cached 404s; a missing discover/trending/search row or LLM answer means the backup doesn't hold the
run's inputs, and that run fails with a clear message (nothing written).
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from . import archive
from .clients.base import ApiError
from .clients.tmdb import Tmdb
from .config import Config
from .db import DB
from .lineage import persist_cycle, recorded_picks, recorded_titles, summary_lanes
from .llm import LlmSource
from .pipeline import run_cycle

log = logging.getLogger(__name__)
TRIGGERS = ("manual", "topoff", "schedule")
LATE_SLACK_S = 5          # a row written in the run's last seconds is still the run's own


class BackfillError(Exception):
    """This run can't be backfilled; the message says why. Nothing was written for it."""


class SourceDB:
    """A backup engine.db, read-only and immutable: the backfill can't change it, even by accident.

    `as_of(started, finished)` makes cache reads answer as the run saw them (see the module doc)."""

    def __init__(self, path: str | Path):
        p = Path(path).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"no backup at {p}")
        if Path(str(p) + "-wal").exists():
            # immutable=1 ignores a WAL file, so rows still in it would silently be missing
            raise ValueError(f"{p} has a -wal file; use a `.backup` or `VACUUM INTO` copy, not a raw file copy")
        self.path = str(p)
        self.conn = sqlite3.connect(p.as_uri() + "?immutable=1", uri=True)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA query_only = ON")
        self.as_of(None, None)

    def as_of(self, started_at: float | None, finished_at: float | None) -> None:
        self.started_at, self.finished_at = started_at, finished_at
        self.stale: list[str] = []
        self.late: list[str] = []

    def cache_get(self, key: str, max_age_s: float | None = None) -> Any | None:
        row = self.conn.execute("SELECT body, fetched_at FROM http_cache WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        if self.started_at is not None and max_age_s is not None and self.started_at - row["fetched_at"] > max_age_s:
            self.stale.append(key)            # the run re-fetched this; its answer isn't in the backup
            return None
        if self.finished_at is not None and row["fetched_at"] > self.finished_at + LATE_SLACK_S:
            self.late.append(key)             # refreshed after the run: may not be what it read
        return json.loads(row["body"])

    def cache_put(self, key: str, value: Any) -> None:
        """Never writes (a 404 branch in the client would otherwise try to cache {})."""

    def load_snapshot(self, run_id: int) -> dict:
        row = self.conn.execute("SELECT body FROM snapshot WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise BackfillError(f"the backup has no snapshot for run {run_id}")
        return json.loads(row["body"])

    def recommended_keys(self) -> set[tuple[str, int]]:
        raise AssertionError("the backfill passes `recommended` explicitly")


class CacheOnlyTmdb(Tmdb):
    """Tmdb over a SourceDB that never fetches: a cache miss is answered as a TMDB 404, and counted.

    It reuses `Tmdb.cached` (so the archive recorder sees exactly what the cycle read, 404s included)
    and every endpoint's own 404 handling."""

    def __init__(self, db: SourceDB):
        super().__init__("cache-only", db, retries=0)
        self.misses: list[str] = []

    def get(self, path: str, **params) -> Any:
        self.misses.append(path)
        raise ApiError(f"cache-only: GET {path}: HTTP 404 (not in the backup)", status=404)


class _LlmMiss(Exception):
    pass


LEGACY_LLM_MODELS = ("qwen3.6-35b-a3b",)          # llm.model before T12 (backups from runs made under it)


class CacheOnlyLlm(LlmSource):
    """LlmSource that never calls the model: cached answers only. A lane whose LLM call failed or was
    off in the recorded run (`lane_errors` from its summary) gets no suggestions, as it did then."""

    def __init__(self, *a, lane_errors: dict[str, str] | None = None, **k):
        super().__init__(*a, **k)
        self.lane_errors = lane_errors or {}

    def suggestions(self, lane, profile):
        err = self.lane_errors.get(lane)
        if err in ("unavailable", "disabled"):
            return [], {"lane": lane, "asked": self.cfg.llm.suggestions, "returned": 0, "resolved": 0,
                        "error": err, "source": "as recorded"}
        return super().suggestions(lane, profile)

    def cache_keys(self, prompt: str) -> list[str]:
        """Today's model first, then the models older runs were made under (T12: the default moved to home-ai,
        so a backup from before the switch holds its answers under the old name)."""
        keys = super().cache_keys(prompt)
        return keys + ["llm:" + hashlib.sha256((m + prompt).encode()).hexdigest()
                       for m in LEGACY_LLM_MODELS if m != self.cfg.llm.model]

    def _chat(self, prompt: str) -> dict:
        raise _LlmMiss("an LLM answer the run used isn't in the backup")


def _miss_kind(path: str) -> str:
    if path.endswith("/recommendations"):
        return "recommendations"
    if path.startswith(("/movie/", "/tv/")):
        return "details"
    return "other"


def _lane_llm_errors(src: SourceDB, run_id: int) -> dict[str, str]:
    """Per lane, the LLM error the run's summary recorded (unavailable, disabled, ...), if any."""
    out = {}
    for lane, v in (summary_lanes(src, run_id) or {}).items():
        err = ((v or {}).get("llm") or {}).get("error")
        if err:
            out[lane] = err
    return out


def backfill_run(src: SourceDB, target, run_id: int, trigger: str, cfg: Config, *,
                 dry_run: bool = False) -> dict:
    """Replay one recorded run from the backup and (unless dry_run) write its lineage into target.
    `target` is a DB (or, for a dry run, anything with a read-only `.conn`)."""
    if trigger not in TRIGGERS:
        raise BackfillError(f"run {run_id}: trigger must be one of {', '.join(TRIGGERS)}")
    s_run = src.conn.execute("SELECT * FROM run WHERE id = ?", (run_id,)).fetchone()
    if s_run is None or s_run["kind"] != "run":
        raise BackfillError(f"run {run_id} isn't a live run in the backup")
    if s_run["status"] != "ok":
        raise BackfillError(f"run {run_id} didn't finish ok in the backup (status {s_run['status']}); nothing to backfill")
    t_run = target.conn.execute("SELECT * FROM run WHERE id = ?", (run_id,)).fetchone()
    if t_run is None or t_run["kind"] != "run" or abs(t_run["started_at"] - s_run["started_at"]) > 1:
        raise BackfillError(f"run {run_id} in the target isn't the backup's run {run_id} (different database?)")
    if "lineage" in t_run.keys() and t_run["lineage"] == "native":
        raise BackfillError(f"run {run_id} already has native lineage; a backfill would replace better data")
    t_snap = target.conn.execute("SELECT body FROM snapshot WHERE run_id = ?", (run_id,)).fetchone()
    if t_snap is None:
        raise BackfillError(f"the target has no snapshot for run {run_id} (replay needs it)")
    snap = src.load_snapshot(run_id)
    if json.loads(t_snap["body"]) != snap:
        raise BackfillError(f"run {run_id}: the target's snapshot differs from the backup's (different database?)")
    s_recs = {(r[0], r[1]) for r in src.conn.execute(
        "SELECT media_type, tmdb_id FROM recommendation WHERE run_id = ? AND kind = 'new'", (run_id,))}
    t_recs = {(r[0], r[1]) for r in target.conn.execute(
        "SELECT media_type, tmdb_id FROM recommendation WHERE run_id = ? AND kind = 'new'", (run_id,))}
    if s_recs != t_recs:
        raise BackfillError(f"run {run_id}: the target's picks differ from the backup's (different database?)")

    recorded = recorded_picks(src, run_id)
    titles = recorded_titles(src, run_id)
    recommended = {(r[0], r[1]) for r in src.conn.execute(
        "SELECT media_type, tmdb_id FROM recommendation WHERE run_id < ?", (run_id,))}

    gaps: list[str] = []
    run_cfg = cfg.model_copy(deep=True)
    for lane, lane_cfg in run_cfg.output.lanes.items():
        n = len(recorded.get(lane, []))
        if trigger == "topoff":
            lane_cfg.cap = n                  # a topoff's caps lived in memory only: its pick counts
        elif n > lane_cfg.cap:
            gaps.append(f"lane {lane}: {n} picks recorded, more than its cap {lane_cfg.cap} (config changed since?)")
        elif n < lane_cfg.cap:
            gaps.append(f"lane {lane}: {n} picks recorded, fewer than its cap {lane_cfg.cap}")

    src.as_of(s_run["started_at"], s_run["finished_at"])
    tmdb = CacheOnlyTmdb(src)
    rec = archive.Recorder()
    tmdb.recorder = rec
    llm = CacheOnlyLlm(run_cfg, "backfill", src, tmdb, recorder=rec, lane_errors=_lane_llm_errors(src, run_id))
    try:
        # today=None: the cycle takes the snapshot's collection date, exactly as the old engine's run did
        results = run_cycle(run_cfg, snap, tmdb, src, llm, recommended=recommended)
    except _LlmMiss as e:
        raise BackfillError(f"run {run_id}: {e}") from None
    except ApiError as e:
        raise BackfillError(f"run {run_id}: the backup lacks a response the run read ({e})") from None
    finally:
        tmdb.recorder = None
        stale, late = list(src.stale), list(src.late)
        src.as_of(None, None)

    kinds: dict[str, int] = {}
    for path in tmdb.misses:
        kinds[_miss_kind(path)] = kinds.get(_miss_kind(path), 0) + 1
    if kinds.get("details"):
        gaps.append(f"{kinds['details']} title details missing from the backup (treated as unknown titles)")
    if late:
        gaps.append(f"{len(late)} cached responses were refreshed after the run (they may differ from what it read)")

    report: dict[str, Any] = {"run_id": run_id, "trigger": trigger, "lanes": {},
                              "missing_recommendation_lists": kinds.get("recommendations", 0),
                              "stale_rows": len(stale), "late_rows": len(late), "written": False}
    replayed = {r.lane: [p.c.tmdb_id for p in r.picks] for r in results}
    unmatched: dict[str, set[int]] = {}
    extra: dict[str, set[int]] = {}
    for r in results:
        for c in r.all_candidates:
            titles.setdefault((r.lane, c.tmdb_id), c.title)
    for lane in sorted(set(recorded) | set(replayed)):
        want, got = recorded.get(lane, []), replayed.get(lane, [])
        unmatched[lane] = set(want) - set(got)
        extra[lane] = set(got) - set(want)
        report["lanes"][lane] = {"recorded": len(want), "matched": len(set(want) & set(got)),
                                 "unmatched": sorted(unmatched[lane]), "extra": sorted(extra[lane]),
                                 "same_order": want == got}
        for tid in sorted(unmatched[lane]):
            gaps.append(f"pick {titles.get((lane, tid)) or tid} ({lane}) not reproduced: "
                        "seed weights not recorded for this pick")
        for tid in sorted(extra[lane]):
            gaps.append(f"{titles.get((lane, tid)) or tid} ({lane}) picked by the replay but not by the run; "
                        "stored as ranked")
        if want != got and not unmatched[lane] and not extra[lane]:
            gaps.append(f"lane {lane}: same picks as the run, in a different order")
    report["gaps"] = gaps
    report["matched_all"] = all(v["same_order"] for v in report["lanes"].values())
    if dry_run:
        return report

    def guard(c: sqlite3.Connection) -> None:     # re-checked inside the write (check-then-act)
        row = c.execute("SELECT lineage FROM run WHERE id = ?", (run_id,)).fetchone()
        if row and row[0] == "native":
            raise BackfillError(f"run {run_id} got native lineage meanwhile; not overwritten")

    archived: dict[str, int] = {}

    def adjust(c: sqlite3.Connection) -> None:
        for lane in unmatched:
            for tid in unmatched[lane]:          # stored data only: explain falls back to the recommendation row
                c.execute("DELETE FROM candidate WHERE run_id = ? AND lane = ? AND tmdb_id = ?", (run_id, lane, tid))
                c.execute("DELETE FROM candidate_seed WHERE run_id = ? AND lane = ? AND cand_tmdb_id = ?",
                          (run_id, lane, tid))
            for tid in extra[lane]:
                c.execute("UPDATE candidate SET outcome = 'ranked', pick_rank = NULL, slot = NULL, mmr_penalty = NULL"
                          " WHERE run_id = ? AND lane = ? AND tmdb_id = ?", (run_id, lane, tid))
        archived.update(archive.write(c, run_id, rec))   # same transaction: lineage and archive, or neither

    persist_cycle(target, run_id, results, cfg=run_cfg, snapshot_run_id=run_id, trigger=trigger,
                  lineage="backfill", gaps=gaps, before=guard, after=adjust)
    report["archive"] = archived
    report["written"] = True
    return report


def parse_runs(spec: str) -> list[tuple[int, str]]:
    """"1:manual,3:topoff" -> [(1, 'manual'), (3, 'topoff')]."""
    out = []
    for part in spec.split(","):
        rid, sep, trig = part.strip().partition(":")
        if not sep or not rid.isdigit() or trig not in TRIGGERS:
            raise ValueError(f"--runs: expected RUN:TRIGGER pairs like 1:manual,3:topoff (triggers "
                             f"{', '.join(TRIGGERS)}), got {part.strip()!r}")
        out.append((int(rid), trig))
    return out
