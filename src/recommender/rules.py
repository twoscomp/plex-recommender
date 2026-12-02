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


# --- rule effects and pin expiry (T31: M2.2, M3.2, M3.5) ---------------------------------------------

EFFECT_BUDGET_S = 60.0


def _without(rule_id: int, exclusions: SeedExclusions | None, pick: PickRules | None):
    """The run's exclusions and pick rules minus one owner rule (the kids rule isn't a rule row)."""
    tag = f"owner rule {rule_id} ("
    ex2 = None if exclusions is None else SeedExclusions(
        titles={k: v for k, v in exclusions.titles.items() if not v.startswith(tag)},
        genres={g: v for g, v in exclusions.genres.items() if not v.startswith(tag)},
        kids=exclusions.kids, rules=[r for r in exclusions.rules or [] if r != rule_id] if exclusions.rules is not None else None,
        notes=list(exclusions.notes))
    pick2 = None if pick is None else PickRules(blocks={k: r for k, r in pick.blocks.items() if r != rule_id},
                                                pins=[p for p in pick.pins if p[0] != rule_id])
    return ex2, pick2


def compute_effects(cfg, snap: dict, db, results: list, *, exclusions: SeedExclusions | None,
                    pick: PickRules | None, bodies: dict[str, Any], budget_s: float = EFFECT_BUDGET_S,
                    clock=None) -> dict[int, tuple[str, str | None]]:
    """What each owner rule in force did this run (M2.2): rule id -> (effect, detail JSON or None).
    Effects: changed_outcome | applied_no_change | skipped:<code> | not_computed.
    Pins come straight from the pin step. A block or seed rule that touched nothing (no candidate blocked,
    no seed left out with its reason) is applied_no_change without more work. Otherwise one counterfactual
    cycle without that rule, offline: this run's archived responses first, then the cache (any age), never
    the network, LLM suggestions held as recorded. A response neither has, or the budget spent (60 s in
    all), gives not_computed. Runs after the picks are added, so it can't change or delay them."""
    import datetime as dt
    import json
    import time

    from .archive import ArchiveMiss, ArchiveTmdb
    from .pipeline import run_cycle
    clock = clock or time.monotonic
    effects: dict[int, tuple[str, str | None]] = {}
    if not results:
        return effects
    actual = {r.lane: [list(p.c.key) for p in r.picks] for r in results}
    for r in results:
        for p in r.pins:
            eff, key = p.get("effect") or f"skipped:{p.get('skip')}", list(p["key"])
            if eff == "pinned":
                effects[p["rule_id"]] = ("changed_outcome", json.dumps(
                    {"lane": r.lane, "pinned": key, "displaced": list(p["displaced"]) if p.get("displaced") else None}))
            elif eff == "already_pick":
                effects[p["rule_id"]] = ("applied_no_change", None)
            else:
                still = any(key in v for v in actual.values())
                effects[p["rule_id"]] = (eff, json.dumps({"still_picked": True}) if still else None)
    touched_blocks = {c.key for r in results for c in r.all_candidates if c.drop_reason == "owner_block"}
    left_out = [why for r in results for why, n in getattr(r.profile, "excluded_counts", {}).items() if n]   # uncapped
    todo: list[int] = []
    for key, rid in sorted((pick.blocks if pick else {}).items(), key=lambda kv: kv[1]):
        (todo.append(rid) if key in touched_blocks else effects.__setitem__(rid, ("applied_no_change", None)))
    for rid in sorted((exclusions.rules or []) if exclusions else []):
        hit = any(w.startswith(f"owner rule {rid} (") for w in left_out)
        (todo.append(rid) if hit else effects.__setitem__(rid, ("applied_no_change", None)))
    inputs = results[0].inputs
    tmdb = _CacheThenArchive(bodies, db, ArchiveTmdb, ArchiveMiss)
    start = clock()

    def cycle(ex2, pick2):
        with _quiet_cycle_logs():             # counterfactuals mustn't look like real cycles in the log
            return run_cycle(cfg, snap, tmdb, db, None, today=dt.date.fromisoformat(inputs["today"]),
                             recommended={tuple(k) for k in inputs["recommended"]},
                             llm_suggestions={r.lane: list(r.suggestions) for r in results},
                             exclusions=ex2, pick_rules=pick2)

    def lane_sets(res) -> dict[str, set]:
        return {r.lane: {tuple(p.c.key) for p in r.picks} for r in res}

    if todo:                                  # faithfulness: offline, with every rule, it must reproduce the run
        why = None
        try:
            if lane_sets(cycle(exclusions, pick)) != {l: {tuple(k) for k in v} for l, v in actual.items()}:
                why = "the offline re-run doesn't reproduce this run"
        except ArchiveMiss:
            why = "a TMDB answer it needs isn't cached"
        except Exception as e:  # noqa: BLE001
            why = type(e).__name__
        if why:
            for rid in todo:
                effects[rid] = ("not_computed", json.dumps({"why": why}))
            return effects
    for rid in todo:
        if clock() - start > budget_s:
            effects[rid] = ("not_computed", json.dumps({"why": "time budget spent"}))
            continue
        ex2, pick2 = _without(rid, exclusions, pick)
        try:
            cf = cycle(ex2, pick2)
        except ArchiveMiss:                   # offline by design: no fetch just to explain a rule
            effects[rid] = ("not_computed", json.dumps({"why": "a TMDB answer it needs isn't cached"}))
            continue
        except Exception as e:  # noqa: BLE001 - anything else: reported, never fatal
            effects[rid] = ("not_computed", json.dumps({"why": type(e).__name__}))
            continue
        without = {r.lane: [list(p.c.key) for p in r.picks] for r in cf}
        names = {f"{p.c.key[0]}:{p.c.key[1]}": p.c.title for r in cf for p in r.picks}
        diff = {}
        for lane in sorted(set(actual) | set(without)):
            w, wo = actual.get(lane, []), without.get(lane, [])
            if {tuple(k) for k in w} != {tuple(k) for k in wo}:     # sets: a reorder of the same picks isn't a change
                diff[lane] = {"with": w, "without": wo,
                              "titles": {f"{k[0]}:{k[1]}": names.get(f"{k[0]}:{k[1]}") for k in wo if k not in w}}
        effects[rid] = ("changed_outcome", json.dumps(diff)) if diff else ("applied_no_change", None)
    return effects


class _quiet_cycle_logs:
    """Raise the pipeline's loggers to WARNING for the duration of a counterfactual."""
    NAMES = ("recommender.pipeline", "recommender.discover", "recommender.score", "recommender.profile")

    def __enter__(self):
        import logging
        self.saved = [(logging.getLogger(n), logging.getLogger(n).level) for n in self.NAMES]
        for lg, _ in self.saved:
            lg.setLevel(logging.WARNING)

    def __exit__(self, *exc):
        for lg, level in self.saved:
            lg.setLevel(level)


def _CacheThenArchive(bodies, db, ArchiveTmdb, ArchiveMiss):
    """A TMDB client for counterfactuals: the run's archive first, then the cache at any age; never fetches."""

    class CacheThenArchive(ArchiveTmdb):
        def cached(self, path, max_age_s=None, **params):
            key = self.cache_key(path, **params)
            if key not in self.bodies:
                from .clients.tmdb import CONSOLE_PREFIX
                hit = db.cache_get(key, None)
                if hit is None:               # what the console fetched (rule save, preview): read-only
                    hit = db.cache_get(CONSOLE_PREFIX + key, None)
                if hit is None:
                    raise ArchiveMiss(key)
                return hit
            return super().cached(path, max_age_s, **params)

    return CacheThenArchive(bodies)


def record_effects(conn: sqlite3.Connection, run_id: int, effects: dict[int, tuple[str, str | None]]) -> None:
    """`run_rule` rows for one run (inside the caller's write transaction); re-recording replaces them."""
    conn.execute("DELETE FROM run_rule WHERE run_id = ?", (run_id,))
    for rid, (effect, detail) in sorted(effects.items()):
        conn.execute("INSERT INTO run_rule (run_id, rule_id, effect, detail) VALUES (?, ?, ?, ?)",
                     (run_id, rid, effect, detail))


def pins_to_use_up(pick: "PickRules | None", results: list) -> list[int]:
    """The pins a live run uses up: every pin it loaded, used or not (M3.2), except one skipped because the
    kids labels couldn't be read: that's our outage, not the owner's choice, so it applies next run."""
    if pick is None:
        return []
    kept = {p["rule_id"] for r in results for p in r.pins if p.get("effect") == "skipped:kids_unknown"}
    return [p[0] for p in pick.pins if p[0] not in kept]


def consume_pins(conn: sqlite3.Connection, run_id: int, pin_ids: list[int]) -> int:
    """A live schedule/manual run uses up the pins it loaded at its start, used or not (M3.2). A pin removed,
    or already used up, meanwhile is left alone."""
    n = 0
    for rid in pin_ids:
        n += conn.execute("UPDATE owner_rule SET consumed_run_id = ? WHERE id = ? AND kind = 'pin'"
                          " AND removed_at IS NULL AND consumed_run_id IS NULL", (run_id, rid)).rowcount
    return n


def affected_runs(conn: sqlite3.Connection, rule_id: int) -> list[dict[str, Any]]:
    """The runs a rule changed the outcome of, newest first (the console's "has it affected a run", M3.5)."""
    return [dict(r) for r in conn.execute(
        "SELECT rr.run_id, r.kind, r.started_at, rr.detail FROM run_rule rr JOIN run r ON r.id = rr.run_id"
        " WHERE rr.rule_id = ? AND rr.effect = 'changed_outcome' AND r.kind = 'run'"   # live runs only (M3.5)
        " ORDER BY rr.run_id DESC", (rule_id,))]


EFFECT_WORDS = {"changed_outcome": "changed the picks", "applied_no_change": "applied, no change to the picks",
                "not_computed": "effect not computed"}


def effect_words(effect: str, detail: str | dict | None, name=None) -> str:
    """One rule effect in owner words: the run report and the why page both use this (one wording)."""
    import json
    d = (json.loads(detail) if isinstance(detail, str) else detail) if detail else {}
    name = name or (lambda key: f"{key[0]} {key[1]}")
    if effect.startswith("skipped:"):
        code = effect.split(":", 1)[1]
        reason = PIN_REFUSALS.get(code, code.replace("_", " "))
        if code == "kids_unknown":
            words = "skipped: the kids labels couldn't be read this run"
            return words + (" (it was picked anyway, as an ordinary pick; the pin is kept but will lapse next run)"
                            if d.get("still_picked") else ", so it's kept for the next run")
        return f"skipped: {reason}" + (" (it was picked anyway, as an ordinary pick)" if d.get("still_picked") else "")
    words = EFFECT_WORDS.get(effect, effect.replace("_", " "))
    if effect == "changed_outcome" and "pinned" in d:
        lane = LANE_WORDS.get(d.get("lane"), d.get("lane"))
        return words + f": pinned in {lane}" + (f", replacing {name(d['displaced'])}" if d.get("displaced") else "")
    if effect == "changed_outcome" and d:
        return words + ": " + "; ".join(
            f"{LANE_WORDS.get(lane, lane)} without it: " + ", ".join(
                (v.get("titles") or {}).get(f"{k[0]}:{k[1]}") or name(k) for k in v["without"] if k not in v["with"])
            for lane, v in d.items())
    if effect == "not_computed" and d.get("why"):
        return words + f" ({d['why']})"
    return words


def touches(rule_key: tuple | None, effect: str, detail: str | dict | None, pick_key: tuple, lane: str) -> bool:
    """Whether a rule's effect in a run concerns this pick: the rule's own title, the pick a pin displaced,
    or a title whose place in this lane's picks the rule changed (from run_rule.detail)."""
    import json
    d = (json.loads(detail) if isinstance(detail, str) else detail) if detail else {}
    pick = list(pick_key)
    if rule_key is not None and tuple(rule_key) == tuple(pick_key):
        return True
    if "pinned" in d:
        return d.get("displaced") == pick or d.get("pinned") == pick
    if effect == "changed_outcome" and isinstance(d.get(lane), dict):
        v = d[lane]
        return (pick in v.get("with", [])) != (pick in v.get("without", []))
    return False


def owner_rules_text(exclusions: SeedExclusions | None, pick: PickRules | None, rules_by_id: dict[int, Rule],
                     effects: dict[int, tuple[str, str | None]], titles: dict[tuple[str, int], str], *,
                     pins_used_up: int | None = None) -> str:
    """The run report's "Owner rules" section (M3.2, M2.2): the kids rule, every rule in force with what it
    did, and anything that wasn't applied."""
    out = ["", "## Owner rules", ""]
    if exclusions is not None and exclusions.kids is not None:
        out.append(f"- Standing kids rule: {len(exclusions.kids)} labelled titles left out of seeds.")
    else:
        out.append("- Standing kids rule: **NOT applied** this run.")
    if pick is None and (exclusions is None or exclusions.rules is None):
        out.append("- Owner rules: **NOT applied** this run.")
    ids = sorted(set(effects) | set(rules_by_id))
    if not ids:
        out.append("- No owner rules in force.")

    def name(key) -> str:
        key = tuple(key)
        return titles.get(key) or f"{key[0]} {key[1]}"

    for rid in ids:
        rule = rules_by_id.get(rid)
        what = (f"{KIND_WORDS[rule.kind]} of {rule.genre if rule.kind == 'seed_genre' else rule.title}"
                if rule else "a rule")
        effect, detail = effects.get(rid, ("not_computed", None))
        words = effect_words(effect, detail, name)
        out.append(f"- Rule {rid}, {what}: {words}.")
    if pins_used_up:
        out.append(f"- {pins_used_up} pin(s) used up by this run, used or not.")
    for n in (exclusions.notes if exclusions else []):
        out.append(f"\n**{n}**")
    return "\n".join(out) + "\n"
