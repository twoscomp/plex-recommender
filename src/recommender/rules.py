"""Owner rules (M3): the model, save-time validation and soft removal (T28). Applying them is T29–T31.

Four kinds, stored in `owner_rule` (v5):
- `block` a title: never picked in any lane while the rule exists (M3.1a);
- `pin` a title for the next live run: takes the lowest-scored slot in the title's lane, never adds one
  (M3.2); used up by the next live run with trigger schedule or manual, used or not;
- `seed_title` / `seed_genre`: the title, or every title of the genre, stops shaping the taste profile
  (M3.1c, d). They don't stop it being recommended; that's what block is for.
The standing kids rule (`maintainerr_keep_kids`) isn't a row: it's code (M3.6, T29).

Validation at save (M3.4, M3.2), so nothing is discovered on Monday:
- a title rule needs the title's TMDB details, fetched by the caller before the write (the console's
  cache-first TMDB client). No details = an unknown title, refused. The stored title comes from the
  details, never from the form. A genre is a TMDB genre id from `profile.GENRE_NAMES`.
- duplicates, a pin and a block on the same title, and two pins of one title are refused;
- a pin's lane is the engine's own (`lanes.lane_of_details`): a chosen lane that differs is refused
  with the right one named; pins can't exceed the lane's cap;
- a pin must pass the engine's hard rules (score.py): not adult, not already on the server or requested,
  not on a Radarr/Sonarr exclusion list, not recommended before, not kids-labelled, and a show needs a
  TVDB id. They're checked again at run time (T30), since the server changes in between.
Every refusal says why. Removal is soft (`removed_at`): removed rules stay in the history (M3.5).
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from .lanes import lane_of_details, media_type_of
from .profile import GENRE_NAMES

KINDS = ("block", "pin", "seed_title", "seed_genre")
TITLE_KINDS = ("block", "pin", "seed_title")
MEDIA_TYPES = ("movie", "tv")
MAX_TITLE, MAX_NOTE = 300, 500
MAX_TMDB_ID = 2 ** 31                  # far above any TMDB id; keeps SQLite's integer range out of reach
KIND_WORDS = {"block": "block", "pin": "pin", "seed_title": "seed exclusion", "seed_genre": "genre exclusion"}
LANE_WORDS = {"movie": "Movies", "tv": "TV", "anime_movie": "Anime Movies", "anime_tv": "Anime"}
COLUMNS = ("id", "kind", "media_type", "tmdb_id", "genre_id", "lane", "title", "note", "created_at", "removed_at",
           "consumed_run_id")
_SPACE = re.compile(r"\s+")


class RuleRefused(ValueError):
    """A rule that can't be saved; the message is the reason, shown to the owner."""


@dataclass(frozen=True)
class Rule:
    id: int
    kind: str
    media_type: str | None
    tmdb_id: int | None
    genre_id: int | None
    lane: str | None
    title: str | None
    note: str | None
    created_at: float
    removed_at: float | None = None
    consumed_run_id: int | None = None

    @property
    def key(self) -> tuple[str, int] | None:
        return (self.media_type, self.tmdb_id) if self.tmdb_id is not None else None

    @property
    def genre(self) -> str | None:
        return GENRE_NAMES.get(self.genre_id) if self.genre_id is not None else None

    @property
    def active(self) -> bool:
        return self.removed_at is None and self.consumed_run_id is None


@dataclass
class Context:
    """What a rule is validated against: the latest snapshot's server contents (plus requests), the
    Radarr/Sonarr exclusion lists, the titles recommended before, the kids-labelled keys (empty until
    T29 records them) and each lane's cap."""
    have: set[tuple[str, int]] = field(default_factory=set)
    have_tvdb: set[int] = field(default_factory=set)
    excluded: set[tuple[str, int]] = field(default_factory=set)
    excluded_tvdb: set[int] = field(default_factory=set)
    recommended: set[tuple[str, int]] = field(default_factory=set)
    kids: frozenset[tuple[str, int]] = frozenset()
    caps: dict[str, int] = field(default_factory=dict)


def context_from(db, cfg, kids: frozenset[tuple[str, int]] = frozenset()) -> Context:
    from .score import build_exclusions
    caps = {name: lane.cap for name, lane in cfg.output.lanes.items()}
    recommended = db.recommended_keys()
    row = db.conn.execute("SELECT run_id FROM snapshot ORDER BY run_id DESC LIMIT 1").fetchone()
    if row is None:
        return Context(recommended=recommended, kids=kids, caps=caps)
    snap = db.load_snapshot(row["run_id"])
    ex = build_exclusions(snap, recommended, cfg.filters.watched_pct)
    lists = snap.get("exclusions") or {}
    excluded = {("movie", t) for t in lists.get("movie", [])}
    excluded_tvdb = set(lists.get("tv_tvdb", []))
    return Context(have=set(ex.have) - excluded, have_tvdb=set(ex.have_tvdb) - excluded_tvdb, excluded=excluded,
                   excluded_tvdb=excluded_tvdb, recommended=recommended, kids=kids, caps=caps)


def _row(r: sqlite3.Row) -> Rule:
    return Rule(*(r[c] for c in COLUMNS))


_SELECT = f"SELECT {', '.join(COLUMNS)} FROM owner_rule"   # explicit columns: a later column can't break old code


def all_rules(conn: sqlite3.Connection) -> list[Rule]:
    """Every rule ever saved, newest first (the console's history, M3.5)."""
    return [_row(r) for r in conn.execute(f"{_SELECT} ORDER BY created_at DESC, id DESC")]


def active_rules(conn: sqlite3.Connection) -> list[Rule]:
    """Rules in force: not removed, and (pins) not used up by a live run."""
    return [_row(r) for r in conn.execute(f"{_SELECT} WHERE removed_at IS NULL AND consumed_run_id IS NULL ORDER BY id")]


def _describe(r: Rule) -> str:
    what = r.genre if r.kind == "seed_genre" else (r.title or f"{r.media_type} {r.tmdb_id}")
    return f"the {KIND_WORDS[r.kind]} of {what} (saved earlier)"


def _line(v: Any, what: str, limit: int) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str):
        raise RuleRefused(f"the {what} must be text")
    v = _SPACE.sub(" ", v).strip()                # one line: rules appear as single lines in the run report
    if len(v) > limit:
        raise RuleRefused(f"the {what} is longer than {limit} characters")
    return v or None


def normalise(new: dict[str, Any]) -> dict[str, Any]:
    """Shape checks only: the fields a kind needs, of the right types, and nothing it doesn't."""
    kind = new.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise RuleRefused(f"unknown rule type {kind!r}")
    out: dict[str, Any] = {"kind": kind, "media_type": None, "tmdb_id": None, "genre_id": None, "lane": None,
                           "title": None, "note": _line(new.get("note"), "note", MAX_NOTE)}
    if kind in TITLE_KINDS:
        mt, tid = new.get("media_type"), new.get("tmdb_id")
        if not isinstance(mt, str) or mt not in MEDIA_TYPES:
            raise RuleRefused("choose the title from the search results (movie or show)")
        if isinstance(tid, bool) or not isinstance(tid, int) or not 0 < tid < MAX_TMDB_ID:
            raise RuleRefused("choose the title from the search results (no TMDB id)")
        if new.get("genre_id") is not None:
            raise RuleRefused("a title rule has no genre")
        out.update(media_type=mt, tmdb_id=tid)
    else:
        gid = new.get("genre_id")
        if isinstance(gid, bool) or not isinstance(gid, int) or gid not in GENRE_NAMES:
            raise RuleRefused(f"unknown genre {gid!r}: choose one from the list")
        if new.get("tmdb_id") is not None or new.get("lane") is not None:
            raise RuleRefused("a genre exclusion has no title or lane")
        out["genre_id"] = gid
    lane = new.get("lane")
    if kind == "pin":
        if lane is not None and (not isinstance(lane, str) or lane not in LANE_WORDS):
            raise RuleRefused(f"unknown lane {lane!r}")
        out["lane"] = lane
    elif lane is not None:
        raise RuleRefused(f"a {KIND_WORDS[kind]} applies to every lane: no lane")
    return out


def validate(new: dict[str, Any], rules: list[Rule], ctx: Context, details: dict[str, Any] | None = None) -> dict[str, Any]:
    """The rule as it will be stored, or RuleRefused with the reason. `rules` are the active rules;
    `details` are the title's TMDB details (with external_ids and keywords), required for a title rule."""
    r = normalise(new)
    if r["kind"] in TITLE_KINDS:
        if not isinstance(details, dict) or not details or details.get("id") not in (None, r["tmdb_id"]):
            raise RuleRefused("TMDB doesn't know this title: choose it from the search results")
        title = details.get("title") or details.get("name")
        r["title"] = _line(title, "title", MAX_TITLE) if isinstance(title, str) else None
        if not r["title"]:
            raise RuleRefused("TMDB has no title for this: choose it from the search results")
    key = (r["media_type"], r["tmdb_id"]) if r["tmdb_id"] is not None else None
    for old in rules:
        same_target = (old.key == key) if key else (old.kind == "seed_genre" and old.genre_id == r["genre_id"])
        if not same_target:
            continue
        if old.kind == r["kind"]:
            raise RuleRefused(f"already saved: {_describe(old)}")
        if {old.kind, r["kind"]} == {"pin", "block"}:
            raise RuleRefused(f"contradicts {_describe(old)}: a title can't be both pinned and blocked")
    if r["kind"] != "pin":
        return r
    lane = lane_of_details(r["media_type"], details)            # the engine's own lane rule (score.py)
    if r["lane"] is not None and r["lane"] != lane:
        raise RuleRefused(f"{r['title']} belongs in {LANE_WORDS[lane]}, not {LANE_WORDS[r['lane']]}")
    if lane not in ctx.caps or media_type_of(lane) != r["media_type"]:
        raise RuleRefused(f"no {LANE_WORDS.get(lane, lane)} lane is configured")
    r["lane"] = lane
    pins = [o for o in rules if o.kind == "pin" and o.lane == lane]
    if len(pins) >= ctx.caps[lane]:
        raise RuleRefused(f"{LANE_WORDS[lane]} already has {len(pins)} pin(s), its weekly count: a pin takes a slot, "
                          f"never adds one")
    tvdb = (details.get("external_ids") or {}).get("tvdb_id") if r["media_type"] == "tv" else None
    tvdb = tvdb if isinstance(tvdb, int) and not isinstance(tvdb, bool) and tvdb > 0 else None
    if details.get("adult"):
        raise RuleRefused("TMDB marks this title adult: it's never picked")
    if key in ctx.excluded or (tvdb is not None and tvdb in ctx.excluded_tvdb):
        raise RuleRefused("on the Radarr/Sonarr exclusion list: remove it there first")
    if key in ctx.have or (tvdb is not None and tvdb in ctx.have_tvdb):
        raise RuleRefused("already on the server, or requested in Seerr")
    if key in ctx.recommended:
        raise RuleRefused("already recommended before")
    if key in ctx.kids:
        raise RuleRefused("labelled maintainerr_keep_kids: kids titles are never picked")
    if r["media_type"] == "tv" and tvdb is None:
        raise RuleRefused("TMDB has no TVDB id for this show, so Sonarr can't add it")
    return r


def add_rule(conn: sqlite3.Connection, new: dict[str, Any], ctx: Context, now: float,
             details: dict[str, Any] | None = None) -> int:
    """Validate against the rules in force at write time and insert, in the caller's transaction
    (`FeedbackStore.write_now`: BEGIN IMMEDIATE), so two saves can't both pass a check meant for one.
    Fetch `details` before the write (network calls never happen inside a transaction)."""
    r = validate(new, active_rules(conn), ctx, details)
    return conn.execute(
        "INSERT INTO owner_rule (kind, media_type, tmdb_id, genre_id, lane, title, note, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (r["kind"], r["media_type"], r["tmdb_id"], r["genre_id"], r["lane"], r["title"], r["note"], now)).lastrowid


def remove_rule(conn: sqlite3.Connection, rule_id: int, now: float) -> bool:
    """Soft removal; False if there's no such rule or it's already removed or used up."""
    return conn.execute("UPDATE owner_rule SET removed_at = ? WHERE id = ? AND removed_at IS NULL"
                        " AND consumed_run_id IS NULL", (now, rule_id)).rowcount == 1
