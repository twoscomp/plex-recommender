"""Finished movies, and TV/anime episode progress, from Tautulli (M5.1, M5.2, M5.4; tv-feedback TF1-TF4, TF7).

Every 10 minutes the console reads recent Tautulli history (the last 2 days, so a long session
that's written late is still seen) and takes the rows past its `row_id` cursor:

- a movie counts when Tautulli marks it watched (`watched_status` 1, the Activity Feed's threshold),
  only after the launch time (`kv` dm_launch_at, set on the first pass: no backfill), once per person
  per movie, ever (`watch_event`'s key);
- a TV/anime episode counts when it's watched (specials, live TV and partial plays don't). Each counted
  episode goes to `episode_watch`, and the person's `show_progress` for that show is recomputed. The
  first time a (person, show) pair is seen, one Tautulli call reads their earlier plays of it, so the
  starting season, the threshold (3, or 2 for a season of 6 or fewer: `shows.threshold`) and the count
  are right from the start. Plays before go-live (`kv` tv_feedback_launch_at) count toward progress only;
- reaching the threshold after go-live writes the show's one prompt event: a `watch_event` with
  season 0, unless the person already has any prompt or event for that show (`show_prompt_blocked`).
  A viewer already past the threshold at go-live is never asked (`past_at_launch`);
- finishing a season (its final episode, or its last aired one if still airing) after go-live writes a
  "finished a season" `quiet_signal` (owner-only), not a DM. On the first pass of this code, earlier
  season finishes are copied into `quiet_signal` (`switchover_copy`);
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
from . import shows
from . import shows_store as ss
from .store import FeedbackStore, kv_get, kv_set, record_watch

log = logging.getLogger(__name__)

KIDS_LABEL = "maintainerr_keep_kids"
LOOKBACK_DAYS = 2
RESCAN_MARGIN_S = 600
CURSOR_KEY = "tautulli_row_cursor"
LAUNCH_KEY = "dm_launch_at"
TV_LAUNCH_KEY = "tv_feedback_launch_at"     # go-live of per-show TV feedback (tv-feedback)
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
    episodes: int = 0          # counted TV/anime episode rows looked at
    new_pairs: int = 0         # (person, show) pairs seen for the first time (one Tautulli lookup each)
    season_finishes: int = 0   # finished-a-season signals recorded
    show_prompts: int = 0      # show-level prompt events recorded

    def summary(self) -> str:
        return (f"{self.new_rows} new history rows: {self.finishes} finishes, {self.recorded} recorded "
                f"({self.kids} kids), {self.unresolved} unresolved, {self.before_launch} before launch, "
                f"{self.errors} skipped on errors, {self.reflagged} re-flagged as kids; "
                f"{self.episodes} episodes, {self.new_pairs} new viewer-show pairs, "
                f"{self.season_finishes} season finishes, {self.show_prompts} show prompts")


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
REFLAG_PROGRESS = "UPDATE show_progress SET kids = 1 WHERE kids = 0 AND 'tv' = ? AND tmdb_id = ?"
REFLAG_QUIET = "UPDATE quiet_signal SET kids = 1 WHERE kids = 0 AND media_type = ? AND tmdb_id = ?"


@dataclass
class EpisodeRow:
    """A counted TV/anime episode play, resolved, with what the write step needs (no network there)."""
    plex_user_id: int
    tmdb_id: int
    season: int
    episode: int
    stopped: float
    row_id: int
    plex_key: str
    title: str | None
    threshold_if_new: dict[str, Any]          # the TMDB details, for the threshold at first sight
    finished: bool                            # the season's final (or last aired) episode
    rec_id: int | None
    kids: bool
    history: list[ss.Episode] | None = None   # first sight: the pair's earlier plays from Tautulli


def apply_episode(c: sqlite3.Connection, e: EpisodeRow, tv_launch: float, now: float, rep: "PollReport") -> None:
    """The write step for one episode play (inside the pass's `write_now`; plan §2.3 steps 2-5)."""
    this = ss.Episode(e.season, e.episode, e.stopped, e.row_id)
    prev = ss.get_progress(c, e.plex_user_id, e.tmdb_id)
    if prev is None and e.history:
        ss.add_episodes(c, e.plex_user_id, e.tmdb_id, e.history)
    # a rewatch counts once and has no live effects (no live_at, no finish signal): only a new episode does
    new_play = ss.add_episodes(c, e.plex_user_id, e.tmdb_id, [this]) == 1
    live = e.stopped >= tv_launch and new_play
    eps = c.execute("SELECT season, episode, watched_at FROM episode_watch WHERE plex_user_id = ? AND tmdb_id = ?",
                    (e.plex_user_id, e.tmdb_id)).fetchall()
    pre = sum(1 for r in eps if r[2] < tv_launch)          # after add_episodes: includes this row
    if prev is None:
        start = shows.start_season_of((r[0], r[1], r[2]) for r in eps) or e.season
        threshold = shows.threshold(e.threshold_if_new, start)
    else:
        start, threshold = prev["start_season"], prev["threshold"]
    row = ss.upsert_progress(c, plex_user_id=e.plex_user_id, tmdb_id=e.tmdb_id, start_season=start,
                             threshold=threshold, plex_key=e.plex_key, title=e.title, rec_id=e.rec_id, kids=e.kids,
                             live_at=e.stopped if live else None)
    step = shows.progress_step(state=prev["state"] if prev else None, episodes=row["episodes"],
                               threshold=row["threshold"], live=live, pre_launch_episodes=pre)
    if step.state == "past_at_launch" and row["state"] == "watching":
        ss.set_state(c, e.plex_user_id, e.tmdb_id, "past_at_launch", expect="watching")
    elif step.state == "reached" and (moved_from := ss.mark_reached(c, e.plex_user_id, e.tmdb_id, e.stopped)):
        prompt = shows.ASK_AFTER_COMEBACK if moved_from == "abandoned" else step.prompt
        if prompt and not ss.show_prompt_blocked(c, e.plex_user_id, e.tmdb_id):
            if record_watch(c, plex_user_id=e.plex_user_id, media_type="tv", tmdb_id=e.tmdb_id, season=0,
                            finished_at=e.stopped, tautulli_row_id=e.row_id, rec_id=e.rec_id, kids=e.kids,
                            state="ineligible" if e.kids else "new"):
                rep.show_prompts += 1
                rep.recorded += 1
                rep.kids += int(e.kids)
    if live and e.finished:
        if ss.record_quiet(c, plex_user_id=e.plex_user_id, tmdb_id=e.tmdb_id, kind=ss.FINISHED, season=e.season,
                           at=e.stopped, recorded_at=now, rec_id=e.rec_id, kids=e.kids):
            rep.season_finishes += 1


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
        tv_raw = kv_get(conn, TV_LAUNCH_KEY)
        if tv_raw is None:               # tv-feedback go-live: old season finishes become quiet signals
            copied = self.store.write_now(lambda c: (kv_set(c, TV_LAUNCH_KEY, repr(now)), ss.switchover_copy(c, now))[1])
            tv_launch = now
            log.info("watch poller: per-show TV feedback live; %d earlier season finishes kept as signals", copied)
        else:
            tv_launch = float(tv_raw)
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
        episodes: list[EpisodeRow] = []
        seen_pairs: set[tuple[int, int]] = set()
        pass_rows = {str(x["row_id"]) for x in new}     # rows this pass writes itself (never via history)
        new_cursor, failure, first_skipped = cursor, None, None
        for r in new:
            fresh = int(r["row_id"]) > cursor
            try:
                if r.get("media_type") == "episode":
                    ep = self._episode(r, rep, seen_pairs, pass_rows)
                    if ep is not None:
                        episodes.append(ep)
                    ev = None
                else:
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
        if events or episodes or new_cursor != cursor or reflag:
            def write(c: Any) -> None:
                for ev in events:
                    if record_watch(c, **ev):
                        rep.recorded += 1
                        rep.kids += int(ev["kids"])
                for ep in episodes:
                    apply_episode(c, ep, tv_launch, now, rep)
                if reflag:
                    before = c.total_changes
                    c.executemany(REFLAG, sorted(kids or ()))
                    rep.reflagged = c.total_changes - before
                    c.executemany(REFLAG_PROGRESS, sorted(kids or ()))
                    c.executemany(REFLAG_QUIET, sorted(kids or ()))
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
        if rep.new_rows or rep.reflagged or rep.show_prompts or rep.season_finishes:
            log.info("watch poller: %s", rep.summary())
        return rep

    def _recorded(self, ev: dict[str, Any]) -> bool:
        return self.db.conn.execute(
            "SELECT 1 FROM watch_event WHERE plex_user_id = ? AND media_type = ? AND tmdb_id = ? AND season = ?",
            (ev["plex_user_id"], ev["media_type"], ev["tmdb_id"], ev["season"])).fetchone() is not None

    def _episode(self, r: dict[str, Any], rep: PollReport, seen: set[tuple[int, int]],
                 pass_rows: set[str] = frozenset()) -> EpisodeRow | None:  # type: ignore[assignment]
        """A counted TV/anime episode play with what its write step needs, or None (plan §2.3 steps 1-2).
        Network calls (resolver, TMDB, the first-sight Tautulli lookup) happen here, outside the write."""
        if r.get("live") or r.get("watched_status") != 1:
            return None
        season, episode = int(r.get("parent_media_index") or 0), int(r.get("media_index") or 0)
        if season <= 0 or episode <= 0:  # specials; unmatched items without numbers
            return None
        assert self.resolver is not None and self.kids is not None
        res = self.resolver.resolve_play(r)
        if res is None:
            rep.unresolved += 1
            return None
        details = self.tmdb.tv_status(res.tmdb_id)
        if not details:                  # TMDB doesn't know the show (any more)
            rep.unresolved += 1
            return None
        user, stopped = int(r["user_id"]), float(r.get("stopped") or r.get("date") or 0)
        plex_key = str(r.get("grandparent_rating_key"))
        finished = season_finished(details, season, episode)
        history = None
        pair = (user, res.tmdb_id)
        known = pair in seen or ss.get_progress(self.db.conn, *pair) is not None
        if known and pair not in seen and self.db.conn.execute(
                "SELECT 1 FROM episode_watch WHERE plex_user_id = ? AND tmdb_id = ? AND season = ? AND episode = ?",
                (user, res.tmdb_id, season, episode)).fetchone():
            return None                  # a rescanned or repeated play already counted: nothing to write
        if not known:
            history = [ss.Episode(int(h.get("parent_media_index") or 0), int(h.get("media_index") or 0),
                                  float(h.get("stopped") or h.get("date") or 0), int(h["row_id"]) if h.get("row_id") else None)
                       for h in self.tautulli.show_history(user, plex_key)
                       if h.get("watched_status") == 1 and not h.get("live") and h.get("media_type") == "episode"
                       # only plays up to this one: later rows are counted when the pass reaches them, so the
                       # threshold is crossed (and dated) by the right episode
                       and float(h.get("stopped") or h.get("date") or 0) <= stopped
                       # rows of this pass get their own write step (and live effects) when the loop reaches them
                       and str(h.get("row_id")) not in pass_rows and str(h.get("row_id")) != str(r["row_id"])]
            rep.new_pairs += 1
        seen.add(pair)
        rep.episodes += 1
        rep.finishes += int(finished)
        rec = self.db.conn.execute("SELECT id FROM recommendation WHERE media_type = 'tv' AND tmdb_id = ?",
                                   (res.tmdb_id,)).fetchone()
        kids = ("tv", res.tmdb_id) in self.kids or plex_key in self.kids_keys
        return EpisodeRow(plex_user_id=user, tmdb_id=res.tmdb_id, season=season, episode=episode, stopped=stopped,
                          row_id=int(r["row_id"]), plex_key=plex_key, title=details.get("name"),
                          threshold_if_new=details, finished=finished, rec_id=rec["id"] if rec else None,
                          kids=kids, history=history)

    def _finish(self, r: dict[str, Any], launch: float, rep: PollReport) -> dict[str, Any] | None:
        """The watch_event for a movie history row, or None if it isn't a counted finish. Episodes go
        through `_episode` (tv-feedback): a finished season is a quiet signal, never a DM event."""
        if r.get("live") or r.get("watched_status") != 1 or r.get("media_type") != "movie":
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
        rep.finishes += 1
        rec = self.db.conn.execute("SELECT id FROM recommendation WHERE media_type = ? AND tmdb_id = ?",
                                   (res.media_type, res.tmdb_id)).fetchone()
        plex_key = str(r.get("rating_key"))
        kids = (res.media_type, res.tmdb_id) in self.kids or plex_key in self.kids_keys
        return {"plex_user_id": int(r["user_id"]), "media_type": res.media_type, "tmdb_id": res.tmdb_id,
                "season": 0, "finished_at": finished_at, "tautulli_row_id": int(r["row_id"]),
                "rec_id": rec["id"] if rec else None, "kids": kids,
                "state": "ineligible" if kids else "new"}
