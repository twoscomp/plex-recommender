"""The explainer's prompts (plan §2.3.3, E1.4–E1.6, E2.1). `PROMPT_VERSION` is stored with every explanation.

**Why** (`why_messages`): the model gets a *view* of the facts payload (T5), not the payload itself:
- every placeholder that exists for this pick, with the exact words it becomes (so it can build sentences that
  read well, and never needs to type a title, a number or a slot itself);
- the sources, the slot, whether a variety claim is allowed, whether lineage was recorded, the pick's kind,
  library, genres and language.
Left out on purpose: the template reason ("Because Sam and 4 others finished X": names and a verb the checks
withhold; the page shows it anyway), viewer names (code writes the viewer sentences), overviews, years, dates
and ids. The rules in the system prompt are the ones `check.py` enforces.

**About** (`about_messages`): title, original title, year and kind only: no facts, no names, no overview, so
the model describes the film from its general knowledge, or says it doesn't know it.

**Retry** (`retry_messages`): the first answer plus what was withheld and why, in plain words with the
offending words (`check.describe_findings`). One retry, to `home-ai` again.
"""

from __future__ import annotations

import json
from typing import Any

from ..clients.tmdb import cached_details
from ..explain import SLOT_WORDS, SOURCE_WORDS
from . import render

PROMPT_VERSION = 1                                  # stored with every explanation (explanation.prompt_version INT)
MAX_RULES = 3

# Every word in NEVER_USE is withheld by check.py (a test keeps the two in step); the two source phrases that
# contain one ("trending this week", "highly rated in a favourite genre") are exempt there and here.
NEVER_USE = ("people, viewers, audience, household, family, friends, everyone, anyone, someone, they, them, their, who, "
             "you, your, we, our, here, crowd, following; watched, finished, started, requested, saw, seen, viewed, "
             "played, streamed, loved, liked, enjoyed, favourite (except in \"highly rated in a favourite genre\"); "
             "first, second, last, once, twice, top-ranked, recently, this week (except in \"trending this week\"), "
             "today; too, also, again, both, same, plus, as well, either; missing, not recorded; similar, like, alike, "
             "echoes; directed, starring, cast, stars, award, classic, cult, critics")

EXAMPLE_SEEDS = ('{"main": "{pick} was picked mainly for {top_factor}.", "lineage": "{pick} {seed1_link}, and it '
                 '{seed1_shared}.", "selection": "It was {rank} and became {order}, in {slot}.", "gaps": null}')
EXAMPLE_NO_SEEDS = ('{"main": "{pick} is trending this week.", "lineage": null, "selection": "It was {rank} and became '
                    '{order}, in {slot}.", "gaps": null}')
EXAMPLE_GAPS = '{"main": "{pick} was {rank}.", "lineage": null, "selection": null, "gaps": "The records say: {gaps}."}'

WHY_SYSTEM = f"""You explain, in a few plain sentences, why one film or series was picked for a shared Plex library. You work only from the recorded facts you are given.

Return one JSON object: {{"main": "...", "lineage": "..." or null, "selection": "..." or null, "gaps": "..." or null}}

How to write:
- Your own words only connect placeholders. Every title, rank, order, slot, link, shared genre, rule and missing record comes from a placeholder in the "placeholders" list. Copy placeholders exactly, with their braces, e.g. {{pick}}. Use only the placeholders listed; each is shown with the words it becomes, so write sentences that read well with those words.
- Name every source in "sources" with its exact words, e.g. "It is trending this week." or "It is highly rated in a favourite genre."; don't reword them.
- Never type a title, a name, a number, a date or a capitalised word other than a genre, a language, a library name, TMDB or LLM.
- Never write about people. The page adds who finished the seed titles itself.
- No outside knowledge: nothing about directors, actors, plot or reputation.
- Only say "variety" or "diverse" if "variety_allowed" is true. Only say "pinned" if "pinned_by_the_owner" is true. Only say "mainly" or "mostly" about {{top_factor}} or {{seed1}}.
- Never use these words: {NEVER_USE}.

The fields:
- main: one sentence with the main reason. If {{top_factor}} is listed you may name it; name no other scoring factor.
- lineage: how the seed titles connect to the pick, as "{{pick}} {{seed1_link}}." and "It {{seed1_shared}}.". If there are no {{seedN}} placeholders, lineage is null and you never write "seed" or "lineage" or say what didn't lead to it (the page adds that sentence).
- selection: where it ranked and how it was chosen, using {{rank}}, {{order}}, "in {{slot}}", {{higher_ranked}}. null if none are listed.
- gaps: only when {{gaps}} is listed, exactly "The records say: {{gaps}}." Otherwise null. Never say anywhere else what is missing or not recorded.

Each field is complete sentences ending with a full stop. No line breaks, lists, headings, quotes or emphasis. At most 120 words in total.

Examples (the placeholders differ for each pick):
{EXAMPLE_SEEDS}
{EXAMPLE_NO_SEEDS}
{EXAMPLE_GAPS}"""

ABOUT_SYSTEM = """You describe one film or series in two or three plain sentences, from your general knowledge: what it is, what kind of story it tells, its tone, and its director or creator if you are sure.

Return one JSON object: {"known": true, "about": "..."} or, if you don't recognise this exact title and year, {"known": false, "about": null}. Never guess: a different film with the same title is worse than no description.

At most 60 words, one paragraph, no placeholders, braces, lists or headings. Mention no year except its release year. Avoid these words even in their everyday sense: recommend, pick, picked, score, rank, rule, pinned, finished, trending, server, slot, seed, household, friends, group, viewers, Plex, LLM, engine."""

RETRY_USER = """That answer was withheld, because:
{reasons}
Write it again from the same facts, following every rule. Return only the JSON object."""


def _candidate_tokens(payload: dict[str, Any]) -> list[str]:
    names = ["pick"]
    for i in range(1, len(payload["seeds"]) + 1):
        names += [f"seed{i}", f"seed{i}_link", f"seed{i}_shared"]
    names += [f"runner{i}" for i in range(1, len(payload["runners_up"]) + 1)]
    names += ["rank", "order", "top_factor", "slot", "higher_ranked", "llm_note", "gaps"]
    rules = payload["rules"] if isinstance(payload["rules"], list) else []
    names += [f"rule{i}" for i in range(1, min(len(rules), MAX_RULES) + 1)]
    return names


def placeholders(payload: dict[str, Any]) -> dict[str, str]:
    """Each placeholder that exists for this pick -> the words it becomes."""
    out = {}
    for name in _candidate_tokens(payload):
        value = render.token(name, payload)
        if isinstance(value, list):
            out["{" + name + "}"] = render.plain(value)
    return out


def why_view(payload: dict[str, Any]) -> dict[str, Any]:
    """What the model sees for the why part (see the module docstring for what's left out and why)."""
    sel = payload["selection"]
    penalty = sel["diversity_penalty"] if isinstance(sel["diversity_penalty"], (int, float)) else 0
    return {
        "placeholders": placeholders(payload),
        "sources": [s["source"] for s in payload["sources"]],
        "slot": sel["slot"] if isinstance(sel["pick_order"], int) else None,
        "variety_allowed": sel["slot"] == SLOT_WORDS["mmr"] and (bool(sel["chosen_over_higher_ranked"]) or penalty > 0),
        "pinned_by_the_owner": SOURCE_WORDS["pin"] in {s["source"] for s in payload["sources"]}
        or sel["slot"] == SLOT_WORDS["pin"],
        "seeds": [{"placeholder": "{" + f"seed{i}" + "}", "shared_genres": s["shared_genres"]}
                  for i, s in enumerate(payload["seeds"], 1)],
        "kind": payload["pick"]["kind"], "library": payload["pick"]["library"],
        "genres": payload["pick"]["genres"], "language": payload["pick"]["language"],
    }


def why_messages(payload: dict[str, Any]) -> list[dict[str, str]]:
    return [{"role": "system", "content": WHY_SYSTEM},
            {"role": "user", "content": json.dumps(why_view(payload), ensure_ascii=False, indent=1)}]


def about_facts(db: Any, media_type: str, tmdb_id: int, title: str, year: int | None) -> dict[str, Any]:
    """Title, original title, year and kind only (the original title from the TMDB cache, never a fetch)."""
    d = cached_details(db, media_type, tmdb_id) or {}
    original = d.get("original_title") or d.get("original_name") if isinstance(d, dict) else None
    return {"title": title, "original_title": original if original and original != title else None,
            "year": year, "kind": "film" if media_type == "movie" else "series"}


def about_messages(facts: dict[str, Any]) -> list[dict[str, str]]:
    return [{"role": "system", "content": ABOUT_SYSTEM},
            {"role": "user", "content": json.dumps(facts, ensure_ascii=False)}]


def retry_messages(messages: list[dict[str, str]], first_answer: str, reasons: list[str]) -> list[dict[str, str]]:
    return messages + [{"role": "assistant", "content": first_answer},
                       {"role": "user", "content": RETRY_USER.format(reasons="\n".join(f"- {r}" for r in reasons))}]
