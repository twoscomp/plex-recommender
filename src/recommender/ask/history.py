"""The asker's own viewing, for recommendations (plan §2.4.3, spec A5, A10.2).

- `snapshot_index(db)`: per snapshot (cached on the DB object, like `identity.active_viewers`): each viewer's
  engagement per title, the distinct finishers per title, the library and the kids-labelled titles.
- `asker_view(db, idx, plex_user_id)`: the asker's finished and engaged titles, the same rules as `profile.py`
  (a movie at 50 % or more, a show at 80 % or more of aired episodes), plus newer `watch_event` finishes.
  Kids-labelled titles (the snapshot's labels, and `watch_event.kids` whenever the poller set it) are left out of the
  taste (A5.3). When the kids labels couldn't be read, no history is used and the view says it isn't personalised
  (fail closed); so does a view with no snapshot or no qualifying plays.
- `shortlist(idx, view, media_type, details)`: library titles of that type the asker hasn't finished and that
  aren't in their history, ranked by overlap with their history's genres times the vote quality the engine uses.
  Kids-labelled titles stay in this pool: they're not taste, but a parent asking for family titles gets them (A5.3).
- `warm_details(idx, have, fetch)`: once per snapshot, the library titles with no cached details, fetched into memory
  as slim dicts (`slim`), with an attempt cap; it stops on repeated failures and says so.
- `finish(idx, details)` then `finished_count(idx, key)`: "finished by N people here", only when N ≥ 3 (A5.4); never
  names. Call `finish` after the warm pass (show finishes need details); before it, counts are None.

Only the asker's own rows are read into a view: other viewers appear only as counts of 3 or more.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

from ..profile import episodes_aired, genres_of
from ..score import bayes

HISTORY_MAX = 25
SHORTLIST_MAX = 30
MIN_COUNT = 3
ROLES = {"movies": "movie", "anime_movies": "movie", "tv": "tv", "anime": "tv"}
BAYES_M, BAYES_PRIOR = 50, 6.8

Key = tuple[str, int]
Details = Callable[[str, int], "dict | None"]


@dataclass
class SnapshotIndex:
    run_id: int
    newest_play: float
    # plex_user_id -> key -> (best movie percent, last play, distinct episodes at 50 %+)
    engagement: dict[int, dict[Key, list]]
    library: dict[Key, dict]                 # key -> {"title", "year"}
    kids: set[Key] | None                    # None: the labels couldn't be read
    finishers: dict[Key, int] | None = None   # None until `finish` has run (after the warm pass)
    facts: dict[Key, tuple[list[int], float]] = field(default_factory=dict)   # memo: genres, quality per title


@dataclass(frozen=True)
class AskerView:
    personalised: bool
    history: list[Key]                       # newest first, at most HISTORY_MAX, kids titles left out
    finished: frozenset[Key]                 # everything the asker finished (kids titles included: never suggest them)
    reason: str | None = None                # why not personalised: unlinked | no_snapshot | kids_unknown | no_history


def _index(db: Any, run_id: int) -> SnapshotIndex:
    snap = db.load_snapshot(run_id)
    plays = snap.get("plays") or []
    eng: dict[int, dict[Key, list]] = defaultdict(dict)
    for p in plays:
        uid, mt, tid = p.get("user_id"), p.get("media_type"), p.get("tmdb_id")
        if uid is None or mt not in ("movie", "tv") or not tid:
            continue
        e = eng[uid].setdefault((mt, int(tid)), [0, 0.0, set()])
        pct = p.get("percent_complete") or 0
        if mt == "movie":
            e[0] = max(e[0], pct)
            e[1] = max(e[1], p.get("date") or 0.0)
        elif pct >= 50 and p.get("episode_key"):        # profile.py: a show is dated by its episodes at 50 %+
            e[2].add(p["episode_key"])
            e[1] = max(e[1], p.get("date") or 0.0)
    library: dict[Key, dict] = {}
    for role, items in (snap.get("library") or {}).items():
        mt = ROLES.get(role)
        for it in items or []:
            if mt and it.get("tmdb_id"):
                library[(mt, int(it["tmdb_id"]))] = {"title": it.get("title") or "", "year": it.get("year")}
    kids_raw = snap.get("kids")
    kids = {(k[0], int(k[1])) for k in kids_raw.get("keys") or []} if isinstance(kids_raw, dict) else None
    newest = max((p.get("date") or 0.0 for p in plays), default=0.0)
    return SnapshotIndex(run_id, newest, dict(eng), library, kids)


def snapshot_index(db: Any) -> SnapshotIndex | None:
    """The latest snapshot's index, built once per snapshot and cached on the DB object. None without a snapshot."""
    row = db.conn.execute("SELECT run_id FROM snapshot ORDER BY run_id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    rid = row[0]
    cached = db.__dict__.get("_ask_index")
    if cached is not None and cached.run_id == rid:
        return cached
    idx = _index(db, rid)
    db.__dict__["_ask_index"] = idx         # replaced whole: threads never see it half-built
    return idx


def _finished(key: Key, e: list, details: Details) -> bool:
    mt, tid = key
    if mt == "movie":
        return e[0] >= 50
    d = details(mt, tid)
    return bool(d) and len(e[2]) / episodes_aired(d) >= 0.8


def finish(idx: SnapshotIndex, details: Details) -> None:
    """Fill the distinct-finisher counts (show finishes need details for the 80 % rule). Run after the warm pass;
    running it again later recomputes with whatever details exist then."""
    counts: dict[Key, int] = defaultdict(int)
    for per_user in idx.engagement.values():
        for key, e in per_user.items():
            if _finished(key, e, details):
                counts[key] += 1
    idx.finishers = dict(counts)


def finished_count(idx: SnapshotIndex, key: Key) -> int | None:
    """N ≥ 3 distinct finishers (the asker may be one of them), else None; None too before `finish` has run."""
    if idx.finishers is None:
        return None
    n = idx.finishers.get(key, 0)
    return n if n >= MIN_COUNT else None


def _watch_events(db: Any, plex_user_id: int, after: float) -> list[tuple[Key, float]]:
    rows = db.conn.execute("SELECT media_type, tmdb_id, finished_at FROM watch_event"
                           " WHERE plex_user_id = ? AND finished_at > ?", (plex_user_id, after)).fetchall()
    return [((r[0], int(r[1])), float(r[2])) for r in rows if r[0] in ("movie", "tv")]


def _kids_flagged(db: Any, plex_user_id: int) -> set[Key]:
    """Titles the poller flagged kids for this viewer, whenever (it re-flags old rows when a label is added)."""
    rows = db.conn.execute("SELECT DISTINCT media_type, tmdb_id FROM watch_event WHERE plex_user_id = ? AND kids = 1",
                           (plex_user_id,)).fetchall()
    return {(r[0], int(r[1])) for r in rows}


def asker_view(db: Any, idx: SnapshotIndex | None, plex_user_id: int | None, details: Details) -> AskerView:
    if plex_user_id is None:
        return AskerView(False, [], frozenset(), "unlinked")
    mine = (idx.engagement.get(plex_user_id, {}) if idx else {})
    finished: set[Key] = set()
    last: dict[Key, float] = {}
    for key, e in mine.items():
        if _finished(key, e, details):
            finished.add(key)
        # the engine's rule: a movie at 50 %+; a show with episodes at 50 %+ and known details
        if (key[0] == "movie" and e[0] < 50) or (key[0] == "tv" and (not e[2] or not details(*key))):
            continue
        last[key] = e[1]
    for key, at in _watch_events(db, plex_user_id, idx.newest_play if idx else 0.0):
        last[key] = max(last.get(key, 0.0), at)
        if key[0] == "movie":
            finished.add(key)
    if idx is None:
        return AskerView(False, [], frozenset(finished), "no_snapshot")
    if idx.kids is None:
        return AskerView(False, [], frozenset(finished), "kids_unknown")
    kids = idx.kids | _kids_flagged(db, plex_user_id)
    taste = [k for k in sorted(last, key=lambda k: (-last[k], k)) if k not in kids]
    if not taste:
        return AskerView(False, [], frozenset(finished), "no_history")
    return AskerView(True, taste[:HISTORY_MAX], frozenset(finished))


def shortlist(idx: SnapshotIndex, view: AskerView, media_type: str, details: Details,
              limit: int = SHORTLIST_MAX) -> list[dict]:
    """[{media_type, tmdb_id, title, year, genres, score}] best first: library titles of the type the asker hasn't
    finished and that aren't in their history, with known details."""
    hist_genres: dict[int, int] = defaultdict(int)
    for mt, tid in view.history:
        for g in genres_of(details(mt, tid) or {}):
            hist_genres[g] += 1
    total = sum(hist_genres.values()) or 1
    seen = set(view.history) | set(view.finished)
    out = []
    for key, item in idx.library.items():
        if key[0] != media_type or key in seen:
            continue                          # kids-labelled titles stay in the pool (A5.3: family questions)
        fact = idx.facts.get(key)
        if fact is None:
            d = details(*key)
            if not d:
                continue
            fact = (genres_of(d), bayes(d.get("vote_average") or 0.0, d.get("vote_count") or 0, BAYES_M, BAYES_PRIOR) / 10)
            idx.facts[key] = fact             # once per title per index: no JSON parse per question
        genres, quality = fact
        overlap = sum(hist_genres.get(g, 0) for g in genres) / total if genres else 0.0
        out.append({"media_type": key[0], "tmdb_id": key[1], "title": item["title"], "year": item["year"],
                    "genres": genres, "score": round((0.25 + overlap) * quality, 6)})
    out.sort(key=lambda r: (-r["score"], r["tmdb_id"]))
    return out[:limit]


SLIM_KEYS = ("genres", "vote_average", "vote_count", "number_of_episodes", "status", "release_date",
             "first_air_date", "title", "name")
WARM_GIVE_UP = 3                              # consecutive failures that mean TMDB is down, not one bad title
GONE = (404, 410, 422)                        # TMDB's answer for a merged or deleted id


def slim(d: dict) -> dict:
    """What history and the shortlist need from a TMDB details body (a few hundred bytes, not tens of KB)."""
    out = {k: d[k] for k in SLIM_KEYS if k in d}
    if isinstance(d.get("seasons"), list):
        out["seasons"] = [{"season_number": s.get("season_number"), "episode_count": s.get("episode_count")}
                          for s in d["seasons"] if isinstance(s, dict)]
    last = d.get("last_episode_to_air")
    if isinstance(last, dict):
        out["last_episode_to_air"] = {"season_number": last.get("season_number"),
                                      "episode_number": last.get("episode_number")}
    return out


@dataclass(frozen=True)
class Warmed:
    details: dict[Key, dict]                  # slim bodies for the caller's memory cache; {} = TMDB doesn't know the id
    attempted: int
    failed: int
    gave_up: bool                             # stopped on repeated failures: retry the pass later


def warm_details(idx: SnapshotIndex, have: Details, fetch: Callable[[str, int], Any], limit: int = 500) -> Warmed:
    """Library titles with no cached details (`have` returns None; `{}` is TMDB's cached "unknown id" and isn't
    fetched again), fetched once into memory, never into engine.db. At most `limit` attempts; it gives up after
    WARM_GIVE_UP failures in a row, so an outage stalls the pass instead of silently trying every title."""
    got: dict[Key, dict] = {}
    attempted = failed = streak = 0
    for key in idx.library:
        if attempted >= limit:
            break
        if have(*key) is not None:
            continue
        attempted += 1
        try:
            d = fetch(*key)
        except Exception as e:                # noqa: BLE001 - classified: a gone id vs one bad title vs an outage
            if getattr(e, "status", None) in GONE:
                got[key] = {}                 # TMDB doesn't know it: remembered, not retried, not an outage
                streak = 0
                continue
            failed += 1
            streak += 1
            if streak >= WARM_GIVE_UP:
                return Warmed(got, attempted, failed, True)
            continue
        streak = 0
        if d:
            got[key] = slim(d)
    return Warmed(got, attempted, failed, False)
