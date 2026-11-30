"""Finished movies and seasons, from Tautulli, as `watch_event` rows (M5.1, M5.2, M5.4).

Every 10 minutes the console reads recent Tautulli history (the last 2 days, so a long session
that's written late is still seen) and takes the rows past its `row_id` cursor:

- a movie counts when Tautulli marks it watched (`watched_status` 1, the Activity Feed's threshold);
- a TV/anime episode counts when it's watched and it's the season's last episode, or the last aired
  one if the season is still airing (TMDB, at most a day old). Specials (season 0) don't count;
- only finishes after the launch time (`kv` dm_launch_at, set on the first pass): no backfill;
- one event per person per movie or season, ever (`watch_event`'s key);
- titles labelled `maintainerr_keep_kids` are recorded as kids and never prompted. They're matched
  by TMDB id and by Plex rating key (so a labelled item without a TMDB Guid still counts). The
  label list is refreshed every 6 h, and events recorded before a title got its label are
  re-flagged then; until the list has loaded once, nothing is recorded (fail closed);
- picks get `rec_id` from the existing `recommendation` table.

Plays are resolved to TMDB IDs by the engine's resolver over the latest snapshot's library and
Arr titles; the console's caches never write under engine keys (`ConsoleCacheView`). A play that
can't be resolved is skipped and counted, never written with a missing ID. If a row hits a
transient error (TMDB or Plex down, DB busy), the finishes before it are saved, the cursor stops
just before it, and the pass fails, so it's retried and `/healthz` reports a lasting outage; a
row that fails for any other reason is skipped and counted, so one bad row can't stall everyone.
Only configured sections are read, without in-progress sessions.
"""

from __future__ import annotations

import datetime as dt
import logging
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..clients.base import ApiError
from ..clients.plex import Plex, PlexProvider, external_ids
from ..clients.tautulli import Tautulli
from ..clients.tmdb import ConsoleCacheView, Tmdb
from ..db import DB
from ..collect import YEAR_SUFFIX
from ..ids import LEGACY, Resolver, norm_title
from .store import FeedbackStore, kv_get, kv_set, record_watch

log = logging.getLogger(__name__)

KIDS_LABEL = "maintainerr_keep_kids"
LOOKBACK_DAYS = 2
RESCAN_MARGIN_S = 600
CURSOR_KEY = "tautulli_row_cursor"
LAUNCH_KEY = "dm_launch_at"
MOVIE_ROLES = {"movies", "anime_movies"}


@dataclass
class PollReport:
    rows: int = 0
    new_rows: int = 0
    finishes: int = 0
    recorded: int = 0
    kids: int = 0
    unresolved: int = 0
    before_launch: int = 0
    errors: int = 0
    reflagged: int = 0
    cursor: int = 0

    def summary(self) -> str:
        return (f"{self.new_rows} new history rows: {self.finishes} finishes, {self.recorded} recorded "
                f"({self.kids} kids), {self.unresolved} unresolved, {self.before_launch} before launch, "
                f"{self.errors} skipped on errors, {self.reflagged} re-flagged as kids")


def season_finished(details: dict[str, Any], season: int, episode: int) -> bool:
    """Is (season, episode) the season's final episode, or its last aired one if still airing?"""
    last = details.get("last_episode_to_air") or {}
    last_season, last_episode = last.get("season_number"), last.get("episode_number")
    if last_season is None:
        return False
    if season == last_season:
        target = last_episode
    elif season < last_season:
        counts = {s.get("season_number"): s.get("episode_count") for s in details.get("seasons") or []}
        target = counts.get(season)
    else:
        return False
    return bool(target) and episode >= target


def resolver_from_snapshot(db: DB, view: ConsoleCacheView, provider: PlexProvider, tmdb: Tmdb) -> Resolver:
    """The engine's resolver over the latest snapshot's library and Arr titles (as `collect` builds it)."""
    library: dict[str, dict[str, str]] = {}
    arr_titles: dict[tuple[str, str, int | None], int] = {}
    row = db.conn.execute("SELECT run_id FROM snapshot ORDER BY run_id DESC LIMIT 1").fetchone()
    if row is not None:
        snap = db.load_snapshot(row["run_id"])
        for items in snap.get("library", {}).values():
            for it in items:
                ext = {}
                if it.get("tmdb_id"):
                    ext["tmdb"] = str(it["tmdb_id"])
                if it.get("tvdb_id"):
                    ext["tvdb"] = str(it["tvdb_id"])
                library[str(it["rating_key"])] = ext
        for m in snap.get("radarr", []):
            arr_titles[("movie", norm_title(m["title"]), m.get("year"))] = m["tmdb_id"]
        for s in snap.get("sonarr", []):
            if s.get("tmdb_id"):
                arr_titles[("tv", norm_title(YEAR_SUFFIX.sub("", s["title"])), None)] = s["tmdb_id"]
                arr_titles[("tv", norm_title(s["title"]), None)] = s["tmdb_id"]
    return Resolver(view, provider, tmdb, library, arr_titles)  # type: ignore[arg-type]


ROW_SPECIFIC_STATUS = {400, 404, 410, 422}   # this row's data is bad; everything else is the service
MAX_ROW_ERRORS = 3                          # more skipped rows than this in one pass: something systematic


def _transient(e: BaseException) -> bool:
    """Worth retrying the same row later? Services down, rate limits, expired or revoked credentials
    (401/403: the owner must fix them, and /healthz should say so) and a busy DB all are; only
    errors about this row's own data are not."""
    if isinstance(e, ApiError):
        return e.status not in ROW_SPECIFIC_STATUS
    return isinstance(e, sqlite3.OperationalError)


REFLAG = ("UPDATE watch_event SET kids = 1, state = 'ineligible'"
          " WHERE state = 'new' AND media_type = ? AND tmdb_id = ?")


@dataclass
class WatchPoller:
    db: DB
    store: FeedbackStore
    tautulli: Tautulli
    plex: Plex
    provider: PlexProvider
    tmdb: Tmdb                       # must be built over a ConsoleCacheView
    sections: dict[str, str]         # Plex section id -> role (cfg.plex_sections)
    clock: Callable[[], float] = time.time
    kids: set[tuple[str, int]] | None = None     # (media_type, tmdb_id) of kids-labelled titles
    kids_keys: set[str] = field(default_factory=set)   # their Plex rating keys (no TMDB id needed)
    resolver: Resolver | None = None
    view: ConsoleCacheView = field(init=False)
    _reflag: bool = False
    _kids_gen: int = 0                                  # bumped by each refresh (refresh and poll may overlap)
    _kid_tmdb_by_key: dict[str, tuple[str, int]] = field(default_factory=dict)
    _last_pass_start: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(getattr(self.tmdb, "db", None), ConsoleCacheView):
            raise TypeError("the console's TMDB client must use a ConsoleCacheView (never engine cache rows)")
        self.view = ConsoleCacheView(self.db)

    # --- every 6 h ------------------------------------------------------------------------------
    def refresh(self) -> int:
        """Reload the kids label set and rebuild the resolver from the latest snapshot. Events
        already recorded for titles that are now labelled are re-flagged by the next poll."""
        kids: set[tuple[str, int]] = set()
        keys: set[str] = set()
        by_key: dict[str, tuple[str, int]] = {}
        items = 0
        resolver = resolver_from_snapshot(self.db, self.view, self.provider, self.tmdb)
        for sid, role in sorted(self.sections.items()):
            media_type = "movie" if role in MOVIE_ROLES else "tv"
            for it in self.plex.labelled_items(sid, KIDS_LABEL):   # Plex failing fails the refresh: old set kept
                items += 1
                key = str(it["ratingKey"]) if it.get("ratingKey") is not None else None
                if key:
                    keys.add(key)
                try:
                    tmdb_id = self._kids_tmdb(it, media_type, resolver, key)
                except Exception as e:  # noqa: BLE001 - one item's lookup mustn't drop the whole list
                    log.warning("kids item %r: TMDB lookup failed (%s); matching by Plex key", it.get("title"),
                                type(e).__name__)
                    known = self._kid_tmdb_by_key.get(key or "")
                    tmdb_id = known[1] if known and known[0] == media_type else None
                if tmdb_id:
                    kids.add((media_type, tmdb_id))
                    if key:
                        by_key[key] = (media_type, tmdb_id)
                else:
                    log.warning("kids-labelled item without a TMDB match in section %s (matched by Plex key "
                                "only): %s", sid, it.get("title"))
        self.kids, self.kids_keys, self._kid_tmdb_by_key = kids, keys, by_key
        self.resolver = resolver
        self._kids_gen += 1
        self._reflag = True
        log.info("kids label set: %d titles", items)
        return items

    def _kids_tmdb(self, it: dict[str, Any], media_type: str, resolver: Resolver, key: str | None) -> int | None:
        ext = external_ids(it)
        if not ext and key:              # no Guids on the item: what the snapshot/engine know of it
            ext = dict(resolver.library.get(key) or {})
            if not ext and media_type == "tv":
                row = self.view.get_id(f"plexshow-of:{key}")
                if row is not None and row["tmdb_id"]:
                    return int(row["tmdb_id"])
        if not ext.get("tmdb") and (m := LEGACY.search(it.get("guid") or "")):
            ext[{"themoviedb": "tmdb", "thetvdb": "tvdb"}.get(m.group(1), m.group(1))] = m.group(2)
        if ext.get("tmdb", "").isdigit():
            return int(ext["tmdb"])
        results_key = "tv_results" if media_type == "tv" else "movie_results"
        if media_type == "tv" and ext.get("tvdb", "").isdigit():
            hits = self.tmdb.find_by_tvdb(ext["tvdb"]).get(results_key) or []
            if hits:
                return int(hits[0]["id"])
        if ext.get("imdb", "").startswith("tt"):
            hits = self.tmdb.find_by_imdb(ext["imdb"]).get(results_key) or []
            if hits:
                return int(hits[0]["id"])
        return None

    # --- every 10 min ---------------------------------------------------------------------------
    def poll(self) -> PollReport:
        if self.kids is None or self.resolver is None:
            self.refresh()               # raises if Plex can't be read: nothing recorded without it
        now = self.clock()
        conn = self.db.conn
        if conn.in_transaction:          # never let a stray transaction break this thread's writes
            conn.rollback()
        launch_raw = kv_get(conn, LAUNCH_KEY)
        if launch_raw is None:
            self.store.write_now(lambda c: kv_set(c, LAUNCH_KEY, repr(now)))
            launch = now
            log.info("watch poller: first run; finishes from now on count (no backfill)")
        else:
            launch = float(launch_raw)
        cursor = int(kv_get(conn, CURSOR_KEY) or 0)
        gen, kids = self._kids_gen, self.kids          # one consistent view for this pass
        # Sections are fetched one after another, so a row written between two fetches can have a
        # row_id below the new cursor. Rows that finished since just before the previous pass are
        # looked at again; watch_event's key makes that harmless.
        # (`_last_pass_start` moves only after a successful pass, so an outage can't carry the window
        # past a missed row; after a restart the window starts 10 min back, which is harmless.)
        rescan_from = (self._last_pass_start if self._last_pass_start is not None else now) - RESCAN_MARGIN_S

        after = dt.date.fromtimestamp(now - LOOKBACK_DAYS * 86400).isoformat()
        rows = [r for sid in sorted(self.sections) for r in self.tautulli.recent_history(sid, after)
                if r.get("row_id")]      # configured sections only, as the engine reads them
        rep = PollReport(rows=len(rows), cursor=cursor)
        if rows and max(int(r["row_id"]) for r in rows) < cursor:
            log.warning("watch poller: Tautulli's newest row is below the cursor (%d); was its DB restored?", cursor)
        def wanted(r: dict[str, Any]) -> bool:
            return int(r["row_id"]) > cursor or float(r.get("stopped") or 0) >= rescan_from

        new = sorted((r for r in rows if wanted(r)), key=lambda r: int(r["row_id"]))
        rep.new_rows = sum(1 for r in new if int(r["row_id"]) > cursor)   # re-checked rows aren't new
        events: list[dict[str, Any]] = []
        new_cursor, failure, first_skipped = cursor, None, None
        for r in new:
            fresh = int(r["row_id"]) > cursor
            try:
                ev = self._finish(r, launch, rep)
            except Exception as e:  # noqa: BLE001 - classified below
                if _transient(e):        # keep what's done; retry from this row next pass
                    failure = e
                    new_cursor = min(new_cursor, int(r["row_id"]) - 1) if int(r["row_id"]) > cursor else new_cursor
                    break
                ev = None                # this row will fail every time: skip it, don't stall everyone
                if fresh:                # (a re-checked row was already counted and logged)
                    rep.errors += 1
                    first_skipped = first_skipped or int(r["row_id"])
                    log.warning("watch poller: skipping history row %s (%s: %s)", r.get("row_id"),
                                type(e).__name__, str(e)[:200])
            if ev and not self._recorded(ev):
                events.append(ev)
            new_cursor = max(new_cursor, int(r["row_id"]))

        if rep.errors > MAX_ROW_ERRORS and first_skipped is not None:
            new_cursor = min(new_cursor, first_skipped - 1)   # systematic: stall like an outage, don't discard
        reflag = self._reflag
        if events or new_cursor != cursor or reflag:
            def write(c: Any) -> None:
                for ev in events:
                    if record_watch(c, **ev):
                        rep.recorded += 1
                        rep.kids += int(ev["kids"])
                if reflag:
                    before = c.total_changes
                    c.executemany(REFLAG, sorted(kids or ()))
                    rep.reflagged = c.total_changes - before
                kv_set(c, CURSOR_KEY, str(new_cursor))

            self.store.write_now(write)
            if reflag and self._kids_gen == gen:   # a refresh meanwhile keeps its own re-flag pending
                self._reflag = False
        rep.cursor = new_cursor
        if failure is not None:          # the cursor stops just before the failing row: retried next pass
            raise failure
        if rep.errors > MAX_ROW_ERRORS:
            raise RuntimeError(f"watch poller: {rep.errors} history rows failed this pass (see the log)")
        self._last_pass_start = now
        if rep.new_rows or rep.reflagged:
            log.info("watch poller: %s", rep.summary())
        return rep

    def _recorded(self, ev: dict[str, Any]) -> bool:
        return self.db.conn.execute(
            "SELECT 1 FROM watch_event WHERE plex_user_id = ? AND media_type = ? AND tmdb_id = ? AND season = ?",
            (ev["plex_user_id"], ev["media_type"], ev["tmdb_id"], ev["season"])).fetchone() is not None

    def _finish(self, r: dict[str, Any], launch: float, rep: PollReport) -> dict[str, Any] | None:
        """The watch_event for a history row, or None if it isn't a counted finish."""
        if r.get("live") or r.get("watched_status") != 1 or r.get("media_type") not in ("movie", "episode"):
            return None
        season = 0
        if r["media_type"] == "episode":
            season = int(r.get("parent_media_index") or 0)
            if season == 0:              # specials: not a season anyone "finishes"
                return None
        finished_at = float(r.get("stopped") or r.get("date") or 0)
        if finished_at < launch:
            rep.before_launch += 1
            return None
        assert self.resolver is not None and self.kids is not None
        res = self.resolver.resolve_play(r)
        if res is None:
            rep.unresolved += 1
            return None
        if r["media_type"] == "episode":
            details = self.tmdb.tv_status(res.tmdb_id)
            if not details:              # TMDB doesn't know the show (any more)
                rep.unresolved += 1
                return None
            if not season_finished(details, season, int(r.get("media_index") or 0)):
                return None
        rep.finishes += 1
        rec = self.db.conn.execute("SELECT id FROM recommendation WHERE media_type = ? AND tmdb_id = ?",
                                   (res.media_type, res.tmdb_id)).fetchone()
        plex_key = str(r.get("rating_key") if r["media_type"] == "movie" else r.get("grandparent_rating_key"))
        kids = (res.media_type, res.tmdb_id) in self.kids or plex_key in self.kids_keys
        return {"plex_user_id": int(r["user_id"]), "media_type": res.media_type, "tmdb_id": res.tmdb_id,
                "season": season, "finished_at": finished_at, "tautulli_row_id": int(r["row_id"]),
                "rec_id": rec["id"] if rec else None, "kids": kids,
                "state": "ineligible" if kids else "new"}
