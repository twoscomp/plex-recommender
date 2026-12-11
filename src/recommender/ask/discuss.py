"""The discuss answer (ask-discuss plan §2.3-§2.4, spec B2-B4): a bounded tool loop against `home-ai`.

`run_discuss(question, asker, deps, deadline, meter)` gives the model the read-only lookups of `tools.ToolBox` for
at most `deps.discuss_rounds` rounds (and at most MAX_CALLS_PER_ROUND lookups a round). When the rounds are used up
or the deadline is near, the model is told to answer with what it has. Its `final_answer` (or, failing that, plain
text) becomes the paragraph, cleaned by `clean_paragraph`. The titles it lists become cards (`about`, at most 3) and
"Mentioned" rows (`mentions`, at most 5), but only ids that came back from this answer's lookups (B4.3). Other ids
are dropped and counted, never shown. Card facts are TMDB's, from the resolver, never the model's text (B4.4).

Every round counts as one model call (B6.1). An answer is complete or not shown (A7.5): any failure gives the usual
"no answer" reply with Try again. TMDB down raises `Unavailable`, which `build_answer` turns into the TMDB line.
Nothing here writes, requests, or reads another viewer's data.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from . import history as hist
from . import prompt
from .model import MIN_CALL_S, clean_paragraph
from .people import Asker
from .resolve import Facts, Title
from .status import title_status
from .tools import FINAL, ToolBox, parse_args

log = logging.getLogger(__name__)

MAX_CALLS_PER_ROUND = 4
MAX_ABOUT = 3
MAX_MENTIONS = 5
LOOKUP_S = 22.0                       # one lookup's worst case: details = TMDB 5 s + Seerr status 15 s; search
                                      # with its year retry = 2 TMDB searches. None starts closer than this + MIN_CALL_S
FORCE_S = 30.0                        # less than this left: ask for the answer (above LOOKUP_S + MIN_CALL_S, so no
                                      # round is spent on lookups that would only be skipped). ask.timeout_s is 175 s
WRAP_UP = ("No more lookups. Call final_answer now with what you found; say what you couldn't find.")
_clock: Callable[[], float] = time.monotonic   # patched in tests


@dataclass
class Discussed:
    """What the loop produced, before rows and statuses are built by the answer builder."""
    paragraph: str | None
    about: list[Facts]
    mentions: list[Title]             # rows only: no facts fetched for them
    dropped: list[str]                # "movie:123" for ids the model named that weren't looked up
    rounds: int
    lookups: int
    used_viewing: bool
    error: str | None = None          # the no-answer kind when paragraph is None
    wrapped: bool = False             # the round limit or the clock forced the wrap-up (KD5)
    web: list[dict[str, Any]] = field(default_factory=list)   # web-search W7: one record per web_search call


def _viewing(deps: Any, asker: Asker) -> Callable[[], list[dict[str, Any]]] | None:
    """The asker's own recent titles (A5's view), read only if the model asks for them; None without a usable link."""
    if asker.viewer_id is None or deps.db is None:
        return None

    def read() -> list[dict[str, Any]]:
        idx = hist.snapshot_index(deps.db)
        view = hist.asker_view(deps.db, idx, asker.viewer_id, deps.details)
        if not view.personalised:
            return []
        out = []
        for key in view.history:
            item = (idx.library.get(key) if idx else None) or {}
            d = deps.details(*key) or {}
            title = item.get("title") or d.get("title") or d.get("name")
            if title:
                out.append({"title": title, "year": item.get("year"), "type": key[0]})
        return out
    return read


def _status_of(deps: Any) -> Callable[[str, int], str | None]:
    def status(media_type: str, tmdb_id: int) -> str | None:
        try:
            return title_status(deps.seerr.media(media_type, tmdb_id), media_type, deps.today()).status
        except Exception as e:                       # noqa: BLE001 - unknown, never guessed
            log.info("ask: discuss status unreadable (%s)", type(e).__name__)
            return None
    return status


def _assistant(turn: Any) -> dict[str, Any]:
    """The model's turn as sent back. Arguments that aren't a JSON object are replayed as "{}" (the tool result
    already says they were unreadable): LiteLLM's Anthropic conversion parses them and would fail the next round."""
    return {"role": "assistant", "content": turn.content or "",
            "tool_calls": [{"id": c.id, "type": "function",
                            "function": {"name": c.name,
                                         "arguments": c.arguments if parse_args(c.arguments) is not None else "{}"}}
                           for c in turn.calls]}


def _ids(v: Any, limit: int) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for it in v if isinstance(v, list) else []:
        if not isinstance(it, dict):
            continue
        mt, tid = it.get("type"), it.get("id")
        if isinstance(tid, str) and tid.strip().isdigit() and tid.strip().isascii():
            tid = int(tid.strip())
        if mt in ("movie", "tv") and isinstance(tid, int) and not isinstance(tid, bool) and tid > 0:
            if (mt, tid) not in out:
                out.append((mt, tid))
        if len(out) >= limit * 3:                    # a model listing hundreds of ids: the rest aren't read
            break
    return out


_YEAR_AFTER = re.compile(r"\s*[(,]?\s*((?:18|19|20)\d\d)\b")


def named_in(paragraph: str, seen: dict[tuple[str, int], Title]) -> list[tuple[str, int]]:
    """Looked-up titles the paragraph names, in the paragraph's order, for an answer that listed no ids (B4.3 as
    amended at T11: a backstop; ids still come only from lookups). A name counts where it's written as the title
    (case and word edges, so "Enemy" isn't "an enemy"), not inside a longer looked-up title ("Dune" in "Dune: Part
    Two"), and not contradicted by a year written right after it. Short one-word titles ("It", "Up", "Heat") and
    one-word titles opening a sentence count only with their year right after. When several looked-up titles share
    the name, only the one whose year follows."""
    by_name: dict[str, list[Title]] = {}
    for t in seen.values():
        if len(t.title) >= 2:
            by_name.setdefault(t.title, []).append(t)
    spans = {n: [m.span() for m in re.finditer(rf"(?<!\w){re.escape(n)}(?!\w)", paragraph)] for n in by_name}
    every = [(a, b) for ss in spans.values() for a, b in ss]
    found: list[tuple[int, tuple[str, int]]] = []
    for name, ts in by_name.items():
        one_word = len(name.split()) == 1
        for start, end in spans[name]:
            if any(a2 <= start and end <= b2 and b2 - a2 > end - start for a2, b2 in every):
                continue                                  # part of a longer title
            m = _YEAR_AFTER.match(paragraph, end)
            year = int(m.group(1)) if m else None
            opens = not paragraph[:start].strip() or paragraph[:start].rstrip()[-1] in ".!?…\"'“‘("
            if year is None and one_word and (len(name) < 5 or opens):
                continue                                  # "It is…", "Heat": too likely an ordinary word
            pick = [t for t in ts if t.year == year] if year is not None else ts
            if len(pick) != 1:
                continue                                  # wrong year, or same-named titles without a year
            found.append((start, (pick[0].media_type, pick[0].tmdb_id)))
            break
    return [k for _, k in sorted(found)][:MAX_MENTIONS]


def loop(question: str, asker: Asker, deps: Any, deadline: float, meter: Any) -> Discussed:
    model = deps.model
    box = ToolBox(deps.resolver, _status_of(deps), _viewing(deps, asker), web=getattr(deps, "web", None),
                  names=model.names)
    if isinstance(getattr(meter, "web", None), list):
        box.web = meter.web                           # the service's meter keeps them past a timeout or failure
    messages = prompt.discuss_messages(question, box.viewing is not None, web=box.web_search is not None)
    rounds, final, wrapped = 0, None, False

    def done(error: str) -> Discussed:
        return Discussed(None, [], [], [], rounds, box.lookups, box.used_viewing, error, wrapped, box.web)

    while final is None:
        if not wrapped and (rounds >= deps.discuss_rounds or deadline - _clock() < FORCE_S):
            messages.append({"role": "user", "content": WRAP_UP})
            wrapped = True
        if deadline - _clock() < MIN_CALL_S:
            return done("timeout")
        turn, call = model.chat_round(messages, box.specs(), deadline)
        meter.add(call)
        if call is None or call.made:
            rounds += 1                               # a round the clock stopped before sending isn't one
        if turn is None:
            return done("timeout" if call.kind == "no_time" else call.kind)
        fin = next((c for c in turn.calls if c.name == FINAL), None)
        if fin is not None:
            final = parse_args(fin.arguments)
            if final is None:
                return done("bad_json")
            break
        if not turn.calls:
            if (turn.content or "").strip():
                final = {"answer": turn.content}      # answered in plain text: a paragraph with no titles
                break
            return done("bad_json")
        if wrapped:
            return done("rounds")                     # still looking things up after being told to answer
        messages.append(_assistant(turn))
        for i, c in enumerate(turn.calls):
            if i >= MAX_CALLS_PER_ROUND:
                result: dict[str, Any] = {"error": f"skipped: at most {MAX_CALLS_PER_ROUND} lookups per round"}
            elif deadline - _clock() < LOOKUP_S + MIN_CALL_S:   # a lookup now would eat the answer's time
                result = {"error": "skipped: out of time"}
            else:
                result = box.run(c.name, c.arguments)
            messages.append({"role": "tool", "tool_call_id": c.id, "content": json.dumps(result, ensure_ascii=False)})

    # TMDB's own titles, people and overviews: a viewer's name inside them is the film's, not the viewer's.
    # Never error text (it echoes the model), roles or the asker's own titles.
    paragraph = clean_paragraph(final.get("answer"), model.names(), box.public)
    if paragraph is None:
        return done("bad_answer")
    about_ids, mention_ids = _ids(final.get("about"), MAX_ABOUT), _ids(final.get("mentions"), MAX_MENTIONS)
    if not about_ids and not mention_ids:
        mention_ids = named_in(paragraph, box.seen)    # it named titles but listed no ids (plain text, live check)
    dropped: list[str] = []
    about: list[Facts] = []
    mentions: list[Title] = []
    taken: set[tuple[str, int]] = set()
    for key in about_ids:
        if key not in box.seen:
            dropped.append(f"{key[0]}:{key[1]}")
        elif len(about) < MAX_ABOUT and key not in taken and (facts := box.facts_for(*key)) is not None:
            about.append(facts)
            taken.add(key)
    for key in mention_ids:
        if key not in box.seen:
            dropped.append(f"{key[0]}:{key[1]}")
        elif len(mentions) < MAX_MENTIONS and key not in taken:
            mentions.append(box.seen[key])
            taken.add(key)
    return Discussed(paragraph, about, mentions, dropped, rounds, box.lookups, box.used_viewing, wrapped=wrapped,
                     web=box.web)
