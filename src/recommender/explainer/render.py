"""Rendering the model's answer (plan §2.3.3): the why fields joined in order, with code's tokens filled in.

The model writes plain words plus tokens (`{pick}`, `{seed1_finished}`, `{rank}`...). Every title, name,
number and verb that states a fact comes from a token, rendered here from the facts payload (T5): the model
never types a title, a viewer's name or a number itself, and the checks (`check.py`) withhold any text that
does. A rendered answer is a list of segments `(kind, text)`:

- "free": the model's own words;
- "title": a title from the facts (the page shows it in italics);
- "viewers": names, always with the verb their record has for that seed ("finished", "started or requested");
- "note": the engine's recorded LLM note, quoted;
- "code": any other text code renders from the facts.

Viewers are never a model token (T6 re-review): free words next to "Marisol finished *X*" can always extend
it ("…and *Y* too"). Code appends the viewer sentences (`viewer_lines`) after everything the model wrote, so
nothing the model writes can follow or qualify them. They are E2.2 (b)'s "who finished them", in code's words.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from typing import Any

from ..explain import SOURCE_WORDS
from .facts import LINK_WORDS, UNTITLED

TOKEN = re.compile(r"\{([A-Za-z0-9_]*)\}")
FIELDS = ("main", "lineage", "selection", "gaps")
NO_SEED_SENTENCE = "It wasn't picked because of anything people here watched."
ABOUT_UNKNOWN = "The model has no description of this title."
NAMES_SHOWN = 3
_SEED = re.compile(r"seed([1-9])(?:_(finished|engaged|link|shared))?")
_RUNNER = re.compile(r"runner([1-9])")
_RULE = re.compile(r"rule([1-9])")
_RANK = re.compile(r"(\d+) of (\d+)")
_LINK_KIND = {v: k for k, v in LINK_WORDS.items()}
# `{slot}` as a noun phrase that reads after "in" whatever the slot ("in {slot}"), T6 review
SLOT_PHRASE = {"new-release slot": "the new-release slot", "regular slot": "the regular slot",
               "pinned by the owner": "the owner's pin slot"}

Segment = tuple[str, str]
UNKNOWN = object()                               # not a token code knows (vs None: a token whose fact is absent)


def normalise(text: str) -> str:
    """NFKC (fullwidth letters, circled digits, fraction forms), no invisible format characters. The checks and
    the renderer both work on this form, so what was checked is what is shown."""
    return "".join(ch for ch in unicodedata.normalize("NFKC", text) if unicodedata.category(ch) != "Cf")


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def join_words(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def names_text(names: list[str]) -> str:
    """At most 3 names, then "and N others" (the count is code's, so it always matches the facts)."""
    if len(names) <= NAMES_SHOWN:
        return join_words(names)
    return ", ".join(names[:NAMES_SHOWN]) + f" and {len(names) - NAMES_SHOWN} others"


def _day(iso: str | None) -> str:
    try:
        d = dt.date.fromisoformat(iso or "")
    except ValueError:
        return "date not recorded"
    return f"{d.day} {d.strftime('%b')}"


def no_seeds(payload: dict[str, Any]) -> bool:
    return not payload["seeds"]


def no_seed_sentence(payload: dict[str, Any]) -> bool:
    """The fixed sentence only when lineage was recorded and no seed title led here (T5 review): a pick whose
    seeds weren't recorded never gets it."""
    return no_seeds(payload) and bool(payload.get("seeds_recorded"))


def llm_note(payload: dict[str, Any]) -> str | None:
    for s in payload["sources"]:
        if s["source"] == SOURCE_WORDS["llm"] and s.get("llm_note") not in (None, "not recorded"):
            return s["llm_note"]
    return None


def recorded_gaps(payload: dict[str, Any]) -> list[str]:
    """What the records say is missing, in their own words (rendered by `{gaps}`; the model never words a gap)."""
    out = list(payload["gaps"]) if isinstance(payload["gaps"], list) else ([payload["gaps"]] if payload["gaps"] else [])
    notes = [payload.get("seeds_note") if not payload.get("seeds_recorded", True) else None,
             payload.get("sources_note"), payload["selection"].get("features_note")]
    if "not recorded" in str(payload.get("runners_up_note") or ""):
        notes.append(payload["runners_up_note"])
    for n in notes:
        if n and n not in out:
            out.append(n)
    return out


def token(name: str, payload: dict[str, Any]) -> list[Segment] | None | object:
    """A token's segments; None when its fact doesn't exist (`token_absent`); UNKNOWN for no such token."""
    sel, seeds, runners = payload["selection"], payload["seeds"], payload["runners_up"]
    library = payload["pick"]["library"]
    if name == "pick":
        return [("title", payload["pick"]["title"])]
    if name == "sources":                           # reads after "{pick} ": every source, in the records' words
        words = [s["source"] for s in payload["sources"]]
        return [("code", "is " + join_words(words))] if words else None
    if m := _SEED.fullmatch(name):
        i, part = int(m.group(1)), m.group(2)
        if part in ("finished", "engaged"):
            return UNKNOWN                              # viewers are code's sentences, never the model's tokens
        if i > len(seeds):
            return None
        s = seeds[i - 1]
        title = ("title", s["title"])
        if part is None:
            return [title]
        if part == "shared":
            return [("code", f"shares {join_words(s['shared_genres'])} with "), title] if s["shared_genres"] else None
        # every form reads after "{pick} " (the model can't know which one it gets), T6 review
        kind = _LINK_KIND.get(s["link"], "reverse")
        forward = [("code", "is recommended from "), title, ("code", " on TMDB")]
        reverse = [("code", "lists "), title, ("code", " among its TMDB recommendations")]
        both = [("code", "is recommended from "), title, ("code", " on TMDB and lists it among its own TMDB recommendations")]
        return forward if kind == "forward" else reverse if kind == "reverse" else both
    if m := _RUNNER.fullmatch(name):
        i = int(m.group(1))
        return [("title", runners[i - 1]["title"])] if i <= len(runners) else None
    if m := _RULE.fullmatch(name):
        i, rules = int(m.group(1)), payload["rules"]
        if not isinstance(rules, list) or i > len(rules):
            return None
        r = rules[i - 1]
        return [("code", f"{r['effect']} (owner rule: {r['kind']}, {_day(r['date'])})")]
    if name == "rank":
        m = _RANK.fullmatch(str(sel["rank"]))
        return [("code", f"ranked {ordinal(int(m.group(1)))} of {m.group(2)} in {library}")] if m else None
    if name == "order":
        o = sel["pick_order"]
        return [("code", f"the {ordinal(o)} {library} pick")] if isinstance(o, int) else None
    if name == "top_factor":
        return [("code", sel["top_factor"])] if sel["top_factor"] else None
    if name == "slot":
        return [("code", SLOT_PHRASE.get(sel["slot"], sel["slot"]))] if isinstance(sel["pick_order"], int) else None
    if name == "gaps":
        g = recorded_gaps(payload)
        return [("code", "; ".join(g))] if g else None
    if name == "higher_ranked":
        refs = sel["chosen_over_higher_ranked"]
        if not refs:
            return None
        first = next((r["title"] for r in runners if r["ref"] == refs[0]), UNTITLED)
        if len(refs) == 1:
            return [("code", "ahead of a higher-ranked title, "), ("title", first)]
        return [("code", f"ahead of {len(refs)} higher-ranked titles, such as "), ("title", first)]
    if name == "llm_note":
        note = llm_note(payload)
        return [("code", "the LLM's note said: "), ("note", f"“{note}”")] if note else None
    return UNKNOWN


def viewer_lines(payload: dict[str, Any]) -> list[Segment]:
    """Who finished, and who started or requested, each listed seed: one sentence each, from the records (at
    most 3 names, then "and N others")."""
    out: list[Segment] = []
    for s in payload["seeds"]:
        for names, verb in ((s["finished_by"], " finished "), (s["engaged_by"], " started or requested ")):
            if names:
                out += [("code", " "), ("viewers", names_text(names) + verb), ("title", s["title"])]
                out += [] if s["title"].endswith((".", "!", "?")) else [("code", ".")]   # "Your Name." has its own
    return out


def field_segments(text: str, payload: dict[str, Any]) -> list[Segment]:
    text = normalise(text)
    out: list[Segment] = []
    pos = 0
    def free(t: str) -> None:                       # "…with Your Name." + "." would show two full stops
        if out and out[-1][0] == "title" and out[-1][1].endswith((".", "!", "?")) and t.startswith("."):
            t = t[1:]
        if t:
            out.append(("free", t))
    for m in TOKEN.finditer(text):
        if m.start() > pos:
            free(text[pos:m.start()])
        value = token(m.group(1), payload)
        if isinstance(value, list):
            out += value
        pos = m.end()
    if pos < len(text):
        free(text[pos:])
    return out


def used_fields(fields: dict[str, Any], payload: dict[str, Any]) -> list[tuple[str, str]]:
    """The fields that are shown, in order: `lineage` is dropped when the facts have no seeds."""
    out = []
    for f in FIELDS:
        v = fields.get(f)
        if f == "lineage" and no_seeds(payload):
            continue
        if isinstance(v, str) and v.strip():
            out.append((f, v.strip()))
    return out


def render_why(fields: dict[str, Any], payload: dict[str, Any]) -> list[Segment]:
    """The why part: main, lineage (or the fixed no-seed sentence), selection, gaps, joined in that order."""
    parts: list[list[Segment]] = []
    shown = dict(used_fields(fields, payload))
    for f in FIELDS:
        if f == "lineage" and no_seed_sentence(payload):
            parts.append([("code", NO_SEED_SENTENCE)])
        elif f in shown:
            parts.append(field_segments(shown[f], payload))
    out: list[Segment] = []
    for i, p in enumerate(parts):
        if i:
            out.append(("code", " "))
        out += p
    return out + viewer_lines(payload)              # last: nothing the model writes follows them


def plain(segments: list[Segment]) -> str:
    return "".join(t for _, t in segments)


def render_about(answer: dict[str, Any]) -> str:
    if not answer.get("known"):
        return ABOUT_UNKNOWN
    return " ".join(str(answer.get("about") or "").split())
