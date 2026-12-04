"""The facts behind a pick, for the why page and (from T5) the explainer's prompt.

`build_facts` (T5, plan §2.3): the allowlisted facts payload sent to the model, its version (`facts_hash`,
the engine part only) and the "Based on" list (E3.2).

`what_it_is`: the "From TMDB" section (E1.1–E1.3): TMDB's overview verbatim, the year, genres, runtime
(movie) or season count (show) and the original language by name. Read from the cache only
(`clients.tmdb.cached_details`, any age): a page view never fetches (G2).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
from typing import Any

from ..explain import NO_SEEDS
from ..feedback.schedule import TZ
from ..rules import LANE_WORDS

from ..clients.tmdb import cached_details
from ..profile import GENRE_NAMES, genres_of, year_of

log = logging.getLogger(__name__)

LANGUAGES = {
    "en": "English", "ja": "Japanese", "ko": "Korean", "zh": "Chinese", "cn": "Cantonese", "fr": "French",
    "es": "Spanish", "de": "German", "it": "Italian", "pt": "Portuguese", "hi": "Hindi", "ta": "Tamil",
    "te": "Telugu", "ml": "Malayalam", "th": "Thai", "id": "Indonesian", "tl": "Tagalog", "vi": "Vietnamese",
    "ru": "Russian", "pl": "Polish", "sv": "Swedish", "da": "Danish", "no": "Norwegian", "nb": "Norwegian",
    "fi": "Finnish", "nl": "Dutch", "tr": "Turkish", "ar": "Arabic", "he": "Hebrew", "fa": "Persian",
    "el": "Greek", "cs": "Czech", "hu": "Hungarian", "ro": "Romanian", "uk": "Ukrainian", "is": "Icelandic",
    "xx": "No language",                                                   # TMDB's code for wordless films
}
NO_DETAILS = "No TMDB description stored for this title."                 # spec E1.3, word for word


def language_name(code: str | None) -> str | None:
    if not code:
        return None
    return LANGUAGES.get(code, code)


def what_it_is(db: Any, media_type: str, tmdb_id: int) -> dict[str, Any]:
    """{"overview", "year", "genres", "runtime" | "seasons", "language"} from the cached details, or
    {"missing": message} when the cache has nothing (or TMDB doesn't know the title)."""
    try:
        return _what_it_is(cached_details(db, media_type, tmdb_id), media_type)
    except (TypeError, ValueError, KeyError, AttributeError) as e:   # a malformed stored body: the page still renders
        log.warning("stored TMDB details for %s %s can't be read (%s)", media_type, tmdb_id, type(e).__name__)
        return {"missing": "TMDB's stored details for this title can't be read."}


def _what_it_is(d: Any, media_type: str) -> dict[str, Any]:
    if not d:
        return {"missing": NO_DETAILS if d is None else "TMDB doesn't know this title any more."}
    out: dict[str, Any] = {
        "overview": (d.get("overview") or "").strip() or None,
        "year": year_of(d),
        "genres": [GENRE_NAMES.get(g, str(g)) for g in genres_of(d)],
        "language": language_name(d.get("original_language")),
    }
    if media_type == "movie":
        out["runtime"] = d.get("runtime") or None
    else:
        out["seasons"] = d.get("number_of_seasons") or len([s for s in d.get("seasons") or [] if s.get("season_number")]) or None
    parts = [str(out["year"]) if out["year"] else None, ", ".join(out["genres"]) or None,
             f"{out['runtime']} min" if out.get("runtime") else None,
             (f"{out['seasons']} season" + ("s" if out["seasons"] != 1 else "")) if out.get("seasons") else None,
             out["language"]]
    out["line"] = " · ".join(p for p in parts if p)                # the muted line, without stray separators
    return out


# --- the facts payload (T5, plan §2.3.1–2.3.2) -----------------------------------------------------------

RUN_WORDS = {"run": "live run", "dry-run": "dry run", "preview": "preview"}
TRIGGER_WORDS = {"schedule": "the weekly scheduled run", "manual": "a manual run", "topoff": "a one-time top-off"}
LINK_WORDS = {"forward": "recommended from it on TMDB", "reverse": "its TMDB recommendations include it",
              "both": "recommended from it on TMDB, and its TMDB recommendations include it"}
UNTITLED = "an untitled title"                  # never a TMDB id in the payload (plan §2.3.1)
LLM_NOTE_MAX = 300
NAMES_SHOWN = 3                                 # up to 4 names in full; 5 or more: 3, then "and N others" (E3.2)
# NOTE: every word map above (and explain's FEATURE/SLOT/SOURCE words, rules.effect_words) is in the engine part,
# so a wording edit changes every facts_hash: every stored explanation is marked older and requeued (plan §2.3.2).


def _round(v: Any, n: int = 2) -> Any:
    return round(v, n) if isinstance(v, (int, float)) and not isinstance(v, bool) else v


def _llm_note(db: Any, run_id: int, lane: str, tmdb_id: int) -> str:
    row = db.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run_id,)).fetchone()
    try:
        sugg = json.loads(row[0])["llm"][lane]["suggestions"] if row else []
    except (ValueError, KeyError, TypeError):
        sugg = []
    for s in sugg if isinstance(sugg, list) else []:
        res = s.get("result") if isinstance(s, dict) else None
        if isinstance(res, dict) and res.get("id") == tmdb_id and s.get("why"):
            note = " ".join(str(s["why"]).split())
            return note if len(note) <= LLM_NOTE_MAX else note[:LLM_NOTE_MAX - 1].rstrip() + "…"
    return "not recorded"


def _run_day(db: Any, run_id: int) -> str | None:
    """The run's day in Chicago (the engine's zone), whatever the process's zone: the facts version must not
    change with a container's TZ."""
    row = db.conn.execute("SELECT started_at FROM run WHERE id = ?", (run_id,)).fetchone()
    return dt.datetime.fromtimestamp(row[0], TZ).strftime("%Y-%m-%d") if row and row[0] else None


def _top_factor(feats: list[dict]) -> str | None:
    """The biggest factor *for* the pick: the first row with a positive contribution. None when the weights
    weren't recorded (the gaps say so): a raw value isn't a reason, and a penalty never is (E2.7)."""
    for f in feats:
        if isinstance(f.get("contribution"), (int, float)) and f["contribution"] > 0:
            return f["label"]
    return None


def _link(db: Any, run_id: int, lane: str, mt: str, tid: int, seed_id: int) -> str:
    """Which edges exist, from the rows themselves (a 0.0 or NULL weight is still an edge)."""
    dirs = {r[0] for r in db.conn.execute(
        "SELECT direction FROM candidate_seed WHERE run_id = ? AND lane = ? AND media_type = ? AND cand_tmdb_id = ?"
        " AND seed_tmdb_id = ?", (run_id, lane, mt, tid, seed_id))}
    return LINK_WORDS["both" if {"forward", "reverse"} <= dirs else "forward" if "forward" in dirs else "reverse"]


def build_facts(db: Any, x: dict[str, Any]) -> dict[str, Any]:
    """The allowlisted facts for one pick, from `explain()`'s dict `x` + the TMDB cache (`what_it_is`, cache only)
    + run_input. Returns {"payload", "facts_hash", "based_on"}. Never feedback, outcomes, Plex/Discord/TMDB ids,
    rule notes or the run's config. Refs: S1–S3 for seeds, R1–R5 for runners-up.

    `seeds_recorded` tells "no seed title led here" (recorded, none: True with no seeds) from "seed weights not
    recorded" (False, with `seeds_note`); likewise `sources_note` and `runners_up_note`."""
    mt, tid, lane, run_id = x["media_type"], x["tmdb_id"], x["lane"], x["run_id"]
    tm = what_it_is(db, mt, tid)
    pick_genres = tm.get("genres") or []
    pick = {"title": x["title"], "year": x["year"] if isinstance(x["year"], int) else None,
            "kind": "film" if mt == "movie" else "series", "library": LANE_WORDS.get(lane, lane),
            "reason": x["reason"], "overview": tm.get("overview"), "genres": pick_genres, "language": tm.get("language")}
    run = {"kind": RUN_WORDS.get(x["run_kind"], x["run_kind"]),
           "trigger": TRIGGER_WORDS.get(x["run_trigger"], "not recorded" if not x["run_trigger"] else str(x["run_trigger"])),
           "date": _run_day(db, run_id)}
    p = x["pick"] if isinstance(x["pick"], dict) else None
    rank = x["rank"] if isinstance(x["rank"], dict) else None
    feats = x["features"] if isinstance(x["features"], list) else []
    runners = x["runners_up"] if isinstance(x["runners_up"], list) else []
    refs_r = [{"ref": f"R{i}", "title": r["title"] or UNTITLED, "rank": r["rank"]} for i, r in enumerate(runners[:5], 1)]
    selection = {
        "rank": f"{rank['rank']} of {rank['of']}" if rank else x["rank"],
        "pick_order": p["order"] if p else None,
        "slot": p["slot_words"] if p else x["pick"],
        "diversity_penalty": _round(p["diversity_penalty"], 3) if p else None,
        "chosen_over_higher_ranked": [r["ref"] for r in refs_r if rank and r["rank"] is not None and r["rank"] < rank["rank"]],
        "top_factor": _top_factor(feats),
        "top_features": [{"label": f["label"], "value": _round(f["value"]), "contribution": _round(f.get("contribution"))}
                         for f in feats[:3]],
    }
    if not isinstance(x["features"], list):
        selection["features_note"] = x["features"]
    sources = []
    for s in x["sources"] if isinstance(x["sources"], list) else []:
        item = {"source": s["meaning"]}
        if s["source"] == "llm":
            item["llm_note"] = _llm_note(db, run_id, lane, tid)
        sources.append(item)
    seeds_all = x["seeds"] if isinstance(x["seeds"], list) else []
    seeds = []
    for i, s in enumerate(seeds_all[:3], 1):
        st = what_it_is(db, mt, s["tmdb_id"])
        row = db.conn.execute("SELECT title, year FROM seed WHERE run_id = ? AND lane = ? AND tmdb_id = ?",
                              (run_id, lane, s["tmdb_id"])).fetchone()
        seed_genres = st.get("genres") or []
        seeds.append({"ref": f"S{i}", "title": (row["title"] if row and row["title"] else UNTITLED),
                      "year": row["year"] if row else None, "weight": _round(s["weight"], 3),
                      "link": _link(db, run_id, lane, mt, tid, s["tmdb_id"]),
                      "finished_by": list(s["finished_by"]), "engaged_by": list(s["engaged_by"]),
                      "overview": st.get("overview"), "genres": seed_genres,
                      "shared_genres": [g for g in pick_genres if g in seed_genres]})
    rules = [{"kind": r["kind"], "date": r["created"], "effect": r["effect"]} for r in x["rules"]] \
        if isinstance(x["rules"], list) else x["rules"]
    payload = {"pick": pick, "run": run, "selection": selection, "sources": sources,
               "seeds": seeds, "seeds_others": max(0, len(seeds_all) - 3),
               "seeds_recorded": isinstance(x["seeds"], list) or str(x["seeds"]).startswith(NO_SEEDS),
               "runners_up": refs_r, "rules": rules,
               "multipliers": x["multipliers"],     # TODO(T35): its own allowlist once multipliers are structured
               "gaps": list(x["gaps"]) if isinstance(x["gaps"], list) else x["gaps"]}
    for key in ("seeds", "sources", "runners_up"):
        if not isinstance(x[key], list):
            payload[f"{key}_note"] = x[key]
    return {"payload": payload, "facts_hash": facts_hash(payload), "based_on": based_on(payload)}


def engine_part(payload: dict[str, Any]) -> dict[str, Any]:
    """The payload without TMDB's text (overviews, genres, language), so a TMDB refresh doesn't mark a written
    explanation outdated; a rule effect, a corrected backfill or a renamed viewer does."""
    out = json.loads(json.dumps(payload))
    for k in ("overview", "genres", "language"):
        out["pick"].pop(k, None)
    for s in out.get("seeds", []):
        for k in ("overview", "genres", "shared_genres"):
            s.pop(k, None)
    return out


def facts_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(engine_part(payload), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def names_text(names: list[str]) -> str:
    """'A', 'A and B', 'A, B, C and D', then 'A, B, C and N others' (N >= 2: "and 1 other" reads worse than the
    name itself). The one formatter for viewer names in explanations: the Based on list and the viewer lines."""
    if not names:
        return ""
    if len(names) <= NAMES_SHOWN + 1:
        return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return ", ".join(names[:NAMES_SHOWN]) + f" and {len(names) - NAMES_SHOWN} others"



def based_on(payload: dict[str, Any]) -> list[str]:
    """The compact "Based on" list shown beside the why part (E3.2)."""
    out = []
    for s in payload["seeds"]:
        who = f"finished by {names_text(s['finished_by'])}" if s["finished_by"] else "no one recorded as finishing it"
        out.append(f"{s['ref']} {s['title']} (weight {s['weight']}; {who})")
    if payload["seeds_others"]:
        out.append(f"and {payload['seeds_others']} more seed titles")
    if not payload["seeds"]:
        out.append("Seeds: " + str(payload.get("seeds_note") or "none"))
    out.append("Sources: " + ("; ".join(s["source"] for s in payload["sources"]) if payload["sources"]
                              else str(payload.get("sources_note") or "none")))
    sel = payload["selection"]
    out.append(f"Slot: {sel['slot']}; rank {sel['rank']}; pick order {sel['pick_order'] or 'not picked'}")
    if isinstance(payload["rules"], list):
        out += [f"Rule: {r['kind']} ({r['date']}), {r['effect']}" for r in payload["rules"]]
    g = payload["gaps"]
    if g:
        out.append("Not recorded: " + ("; ".join(g) if isinstance(g, list) else str(g)))
    return out
