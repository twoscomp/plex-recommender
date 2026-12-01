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
    Radarr/Sonarr exclusion lists, the titles recommended before, the snapshot's kids-labelled keys and
    each lane's cap. `kids_known` False (the snapshot couldn't read the labels, or predates them): pins
    are refused, since a kids title can't be ruled out (missing kids data fails closed)."""
    have: set[tuple[str, int]] = field(default_factory=set)
    have_tvdb: set[int] = field(default_factory=set)
    excluded: set[tuple[str, int]] = field(default_factory=set)
    excluded_tvdb: set[int] = field(default_factory=set)
    recommended: set[tuple[str, int]] = field(default_factory=set)
    kids: frozenset[tuple[str, int]] = frozenset()
    caps: dict[str, int] = field(default_factory=dict)
    kids_known: bool = True
    today: Any = None                   # dt.date for the release check (None in unit tests: not checked)
    grace_days: int = 0


def context_from(db, cfg) -> Context:
    import datetime as dt

    from .score import build_exclusions
    caps = {name: lane.cap for name, lane in cfg.output.lanes.items()}
    recommended = db.recommended_keys()
    row = db.conn.execute("SELECT run_id FROM snapshot ORDER BY run_id DESC LIMIT 1").fetchone()
    if row is None:
        return Context(recommended=recommended, caps=caps, kids_known=False, today=dt.date.today(),
                       grace_days=cfg.filters.theatrical_grace_days)
    snap = db.load_snapshot(row["run_id"])
    kids_keys = _kids_keys(snap)
    ex = build_exclusions(snap, recommended, cfg.filters.watched_pct)
    lists = snap.get("exclusions") or {}
    excluded = {("movie", t) for t in lists.get("movie", [])}
    excluded_tvdb = set(lists.get("tv_tvdb", []))
    return Context(have=set(ex.have) - excluded, have_tvdb=set(ex.have_tvdb) - excluded_tvdb, excluded=excluded,
                   excluded_tvdb=excluded_tvdb, recommended=recommended, kids=frozenset(kids_keys or ()), caps=caps,
                   kids_known=kids_keys is not None, today=dt.date.today(),
                   grace_days=cfg.filters.theatrical_grace_days)


def _kids_keys(snap: dict) -> list[tuple[str, int]] | None:
    """The snapshot's kids-labelled keys, or None when unknown (not read, predates T29, or malformed)."""
    kids = snap.get("kids")
    if not isinstance(kids, dict) or not isinstance(kids.get("keys"), list):
        return None
    try:
        return [(str(m), int(t)) for m, t in kids["keys"]]
    except (TypeError, ValueError):
        return None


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
    code = pin_refusal(key, lane, details, have=ctx.have, have_tvdb=ctx.have_tvdb, recommended=ctx.recommended,
                       kids=ctx.kids if ctx.kids_known else None, excluded=ctx.excluded,
                       excluded_tvdb=ctx.excluded_tvdb, today=ctx.today, grace_days=ctx.grace_days)
    if code:
        raise RuleRefused(PIN_REFUSALS[code])
    return r


PIN_REFUSALS = {
    "tmdb_missing": "TMDB doesn't know this title",
    "adult": "TMDB marks this title adult: it's never picked",
    "lane_mismatch": "the title no longer belongs in this lane",
    "owner_block": "an owner rule blocks this title",
    "excluded": "on the Radarr/Sonarr exclusion list: remove it there first",
    "already_have": "already on the server, or requested in Seerr",
    "recommended_before": "already recommended before",
    "kids": "labelled maintainerr_keep_kids: kids titles are never picked",
    "kids_unknown": "the kids labels are unknown in the latest snapshot, so a kids title can't be ruled out: "
                    "try again after the next collect",
    "no_tvdb_id": "TMDB has no TVDB id for this show, so Sonarr can't add it",
    "not_released": "not released yet: Radarr/Sonarr couldn't get it, and it would show as a failed pick",
}


def pin_refusal(key: tuple[str, int], lane: str, details: dict | None, *, have, have_tvdb, recommended,
                kids, blocked=frozenset(), excluded=frozenset(), excluded_tvdb=frozenset(),
                today=None, grace_days: int = 0) -> str | None:
    """The engine's hard rules for a pin, shared by save time (`validate`) and run time (`score.score_pins`):
    the first one it fails (a PIN_REFUSALS key), or None. `kids` None = the labels are unknown (refused).
    Soft filters (votes, ratings, genres, runtime, watched, franchise) don't apply to a pin; release does
    (a movie must be released, a show's season 1 must have aired), when `today` is given."""
    from .score import movie_released, season1_aired
    mt = key[0]
    if not details:
        return "tmdb_missing"
    tvdb = (details.get("external_ids") or {}).get("tvdb_id") if mt == "tv" else None
    tvdb = tvdb if isinstance(tvdb, int) and not isinstance(tvdb, bool) and tvdb > 0 else None
    if details.get("adult"):
        return "adult"
    if lane_of_details(mt, details) != lane:
        return "lane_mismatch"
    if key in blocked:
        return "owner_block"
    if key in excluded or (tvdb is not None and tvdb in excluded_tvdb):
        return "excluded"
    if key in have or (tvdb is not None and tvdb in have_tvdb):
        return "already_have"
    if key in recommended:
        return "recommended_before"
    if kids is None:
        return "kids_unknown"
    if key in kids:
        return "kids"
    if mt == "tv" and tvdb is None:
        return "no_tvdb_id"
    if today is not None and not (movie_released(details, today, grace_days) if mt == "movie"
                                  else season1_aired(details)):
        return "not_released"
    return None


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


# --- seed exclusions for a run (T29: M3.1 c, d; M3.6; G1) ---------------------------------------------

KIDS_REASON = "standing kids rule (maintainerr_keep_kids)"


@dataclass
class SeedExclusions:
    """What a run leaves out of the taste profile: titles and genres, each with the reason shown on the
    taste page and the why page (`seed.excluded_by`). `kids` is None when the kids rule wasn't applied,
    `rules` None when the owner rules weren't (a load failure: the run goes on without them and `notes`
    says so in the report and the Kuma message, G1)."""
    titles: dict[tuple[str, int], str] = field(default_factory=dict)
    genres: dict[int, str] = field(default_factory=dict)
    kids: list[tuple[str, int]] | None = None
    rules: list[int] | None = None
    notes: list[str] = field(default_factory=list)

    def reason(self, key: tuple[str, int], genre_ids) -> str | None:
        if key in self.titles:
            return self.titles[key]
        for g in genre_ids:
            if g in self.genres:
                return self.genres[g]
        return None

    def to_inputs(self) -> dict[str, Any]:
        """For `run_input.inputs` (v2): enough to apply exactly the same exclusions in a replay. `kids` and
        `rules` appear only when they were applied (the taste page reads `kids` that way)."""
        out: dict[str, Any] = {"seed_exclusions": {
            "titles": sorted([m, t, why] for (m, t), why in self.titles.items()),
            "genres": sorted([g, why] for g, why in self.genres.items())}}
        if self.kids is not None:
            out["kids"] = sorted([m, t] for m, t in self.kids)
        if self.rules is not None:
            out["rules"] = sorted(self.rules)
        if self.notes:
            out["rule_notes"] = list(self.notes)
        return out

    @classmethod
    def from_inputs(cls, inputs: dict[str, Any]) -> "SeedExclusions":
        """A recorded run's exclusions; none for runs recorded before T29 (inputs v1)."""
        se = inputs.get("seed_exclusions") or {}
        return cls(titles={(m, int(t)): why for m, t, why in se.get("titles", [])},
                   genres={int(g): why for g, why in se.get("genres", [])},
                   kids=[(m, int(t)) for m, t in inputs["kids"]] if "kids" in inputs else None,
                   rules=list(inputs["rules"]) if "rules" in inputs else None,
                   notes=list(inputs.get("rule_notes", [])))


def load_seed_exclusions(conn: sqlite3.Connection, snap: dict) -> SeedExclusions:
    """The live run's exclusions: the snapshot's kids keys and the active seed rules, each part failing
    open on its own with a note."""
    ex = SeedExclusions()
    keys = _kids_keys(snap)
    if keys is not None:
        ex.kids = keys
        for k in ex.kids:
            ex.titles[k] = KIDS_REASON
        unresolved = snap["kids"].get("unresolved")
        if isinstance(unresolved, int) and unresolved > 0:
            ex.notes.append(f"{unresolved} kids-labelled titles couldn't be matched to TMDB and weren't left out")
    else:
        why = snap.get("kids_error") or ("the snapshot predates kids labels" if "kids" not in snap else "unknown")
        ex.notes.append(f"kids rule NOT applied: Plex labels couldn't be read ({why})")
    try:
        rules = [r for r in active_rules(conn) if r.kind in ("seed_title", "seed_genre")]
    except Exception as e:  # noqa: BLE001 - fail open (G1), reported
        ex.notes.append(f"owner rules NOT applied: they couldn't be loaded ({type(e).__name__})")
        return ex
    ex.rules = [r.id for r in rules]
    for r in rules:
        if r.kind == "seed_title":
            ex.titles.setdefault(r.key, f"owner rule {r.id} (seed exclusion)")
        elif r.genre_id is not None:
            ex.genres.setdefault(r.genre_id, f"owner rule {r.id} (genre exclusion: {r.genre or r.genre_id})")
    return ex


# --- blocks and pins for a run (T30) -------------------------------------------------------------------

@dataclass
class PickRules:
    """The run's blocks and pins. Loaded strictly: if the rules can't be read the caller adds nothing
    (a blocked title could otherwise be added: blocks fail closed, unlike seed exclusions)."""
    blocks: dict[tuple[str, int], int] = field(default_factory=dict)        # key -> rule id
    pins: list[tuple[int, str, tuple[str, int]]] = field(default_factory=list)   # (rule id, lane, key)

    def pins_for(self, lane: str) -> list[tuple[int, tuple[str, int]]]:
        return [(rid, key) for rid, l, key in sorted(self.pins) if l == lane]

    def to_inputs(self) -> dict[str, Any]:
        return {"owner_rules": {"blocks": sorted([m, t, rid] for (m, t), rid in self.blocks.items()),
                                "pins": sorted([rid, lane, m, t] for rid, lane, (m, t) in self.pins)}}

    @classmethod
    def from_inputs(cls, inputs: dict[str, Any]) -> "PickRules":
        o = inputs["owner_rules"]
        return cls(blocks={(m, int(t)): int(rid) for m, t, rid in o["blocks"]},
                   pins=[(int(rid), lane, (m, int(t))) for rid, lane, m, t in o["pins"]])


def load_pick_rules(conn: sqlite3.Connection, *, with_pins: bool = True) -> PickRules:
    """The active blocks and (unless `with_pins` is False: topoff ignores pins) the active pins. Raises if
    the rules can't be read."""
    out = PickRules()
    for r in active_rules(conn):
        if r.kind == "block":
            out.blocks[r.key] = r.id
        elif r.kind == "pin" and with_pins and r.lane:
            out.pins.append((r.id, r.lane, r.key))
    return out
