"""The model step of discord-ask (plan §2.4.2, §2.4.4, spec A2.5, A3.5, A8.3-A8.6, A10.2).

`AskModel.parse(question, deadline)` and `AskModel.suggest(payload, deadline)` call `home-ai` through the shared
`LiteLlm` (one model name, no fallback in our code) and validate the answer strictly:
- parse → `Parsed` (a kind string outside the fixed set is `off_topic`; a target title, year and type, a franchise,
  media, wants), or None with a no-answer kind, also when the answer isn't the schema (no `kind` string: `bad_json`).
- suggest → at most 15 `Suggestion`s; an invalid entry is dropped, never repaired, and counted in the log; an answer
  without a `titles` list is None (`bad_json`), never an empty list.
Notes are cleaned to one plain line of at most 15 words and NOTE_CHARS characters; a note naming a known viewer, or
holding an "@", is dropped (the title stays). Validation is by hand (plan §2.4.4 asked for pydantic with
`extra="ignore"`; the behaviour is the same: unknown fields ignored, nothing repaired). The deadline is shared: each call gets only the time left of the question's `timeout_s`.
Nothing here decides who asks, which Seerr user, or what can be requested: the model's output is only names to
resolve on TMDB.
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from . import prompt

MAX_TITLES = 15
TITLE_CHARS = 150
WANTS_CHARS = 80
NOTE_WORDS = 15
NOTE_CHARS = 120
MIN_CALL_S = 2.0                      # less time than this left: don't start the parse call
MIN_SUGGEST_S = 15.0                  # a 15-title suggest won't finish in less: say "no answer" straight away

log = logging.getLogger(__name__)

_clock: Callable[[], float] = time.monotonic   # patched in tests

_URL = re.compile(r"(https?://|www\.)\S+|<[^>]*>"
                  r"|\b[\w-]+(\.[\w-]+)*\.(com|net|org|gg|io|co|tv|me|xyz|app|ly|link|uk|de|ru|info|biz|sh|to)\b(/\S*)?"
                  r"|\S+\.\S+/\S*", re.I)                   # scheme-less links too: Discord autolinks them
_INVISIBLE = re.compile(r"[\u00ad\u200b-\u200f\u2028-\u202e\u2060-\u2064\ufeff]")
_BRACKETS = re.compile(r"[\[\]()<>]")
_MDLINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_DISCORD = re.compile(r"<[@#][!&]?\d+>|<a?:\w+:\d+>")
_EMPH = re.compile(r"[*_~`|>#]+")
_WS = re.compile(r"\s+")


@dataclass(frozen=True)
class Target:
    title: str
    year: int | None
    media_type: str | None


@dataclass(frozen=True)
class Parsed:
    kind: str
    target: Target | None
    franchise: str | None
    media: str                       # movie | tv | any
    wants: str


@dataclass(frozen=True)
class Suggestion:
    title: str
    year: int | None
    media_type: str | None
    note: str | None


@dataclass(frozen=True)
class Call:
    kind: str                        # ok, or the LiteLLM no-answer kind (timeout, unreachable, ...), or "no_time"
    label: str = ""
    model: str | None = None
    ms: int = 0
    made: bool = False               # a call was attempted (counts toward model_calls; an unreachable one too, on the
                                     # safe side for the daily cap)


def _line(v: Any, limit: int) -> str | None:
    if not isinstance(v, str):
        return None
    s = _WS.sub(" ", v).strip()
    return s[:limit].strip() if s else None


def _year(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, str) and re.fullmatch(r"\d{4}", v.strip(), re.ASCII):   # not "²" or "¹⁹⁹⁹" (isdigit says yes)
        v = int(v.strip())
    return v if isinstance(v, int) and 1900 <= v <= 2100 else None


def _type(v: Any) -> str | None:
    return v if v in ("movie", "tv") else None


def _names_in(text: str, names: Iterable[str]) -> bool:
    spaced = text.replace("_", " ")
    for n in names:
        n = _WS.sub(" ", unicodedata.normalize("NFKC", _INVISIBLE.sub("", n or ""))).strip()
        if len(n) < 2:
            continue
        for form in {n, n.replace("_", " ")}:
            pat = rf"(?<!\w){re.escape(form)}(?!\w)"
            if re.search(pat, text, re.I) or re.search(pat, spaced, re.I):
                return True
    return False


def clean_note(note: Any, names: Iterable[str]) -> str | None:
    """One plain line, at most NOTE_WORDS words: no links, mentions, markdown emphasis. None when it names a known
    viewer or holds an "@" (after cleaning, so a mention is never shown)."""
    if not isinstance(note, str):
        return None
    names = list(names)                  # walked twice
    s = unicodedata.normalize("NFKC", _INVISIBLE.sub("", note))   # "＠"→"@", no zero-width tricks inside names
    if "@" in s:
        return None
    s = _WS.sub(" ", s)
    if _names_in(s, names):              # before stripping, so "viewer_two" is still seen
        return None
    for _ in range(3):                   # nested links: "[a [b](x)](y)"
        s = _MDLINK.sub(r"\1", s)
    s = _DISCORD.sub("", s)
    s = _URL.sub("", s)
    s = _BRACKETS.sub("", s)
    s = _EMPH.sub("", s)
    s = _WS.sub(" ", s).strip(" -–—:;,.")
    if not s or _names_in(s, names):     # and after, so "*Sam* Viewer" is seen as "Sam Viewer"
        return None
    words = s.split()
    if len(words) > NOTE_WORDS:
        s = " ".join(words[:NOTE_WORDS]) + "…"
    if len(s) > NOTE_CHARS:
        s = s[:NOTE_CHARS].rstrip() + "…"
    return s


def validate_parse(data: dict[str, Any]) -> Parsed | None:
    """None when the answer isn't the schema (no `kind` string): a no-answer, not an off-topic reply."""
    if not isinstance(data.get("kind"), str):
        return None
    kind = data["kind"] if data["kind"] in prompt.KINDS else "off_topic"
    t = data.get("target")
    target = None
    if isinstance(t, dict):
        title = _line(t.get("title"), TITLE_CHARS)
        if title:
            target = Target(title, _year(t.get("year")), _type(t.get("type")))
    media = data.get("media") if data.get("media") in ("movie", "tv", "any") else "any"
    return Parsed(kind, target, _line(data.get("franchise"), TITLE_CHARS), media, _line(data.get("wants"), WANTS_CHARS) or "")


def validate_suggest_counted(data: dict[str, Any], names: Iterable[str]) -> tuple[list[Suggestion] | None, int, int]:
    """(suggestions, entries dropped, notes dropped); suggestions None when there's no `titles` list."""
    names = list(names)
    items = data.get("titles")
    if not isinstance(items, list):
        return None, 0, 0
    out: list[Suggestion] = []
    bad = notes = 0
    for it in items:
        if len(out) >= MAX_TITLES:
            bad += 1
            continue
        title = _line(it.get("title"), TITLE_CHARS) if isinstance(it, dict) else None
        if not title:
            bad += 1
            continue
        note = clean_note(it.get("note"), names)
        if note is None and isinstance(it.get("note"), str) and it["note"].strip():
            notes += 1
        out.append(Suggestion(title, _year(it.get("year")), _type(it.get("type")), note))
    return out, bad, notes


def validate_suggest(data: dict[str, Any], names: Iterable[str]) -> list[Suggestion] | None:
    return validate_suggest_counted(data, names)[0]


class AskModel:
    def __init__(self, llm: Any, names: Callable[[], Iterable[str]] = lambda: (), slots: Any = None):
        """`llm` is a `LiteLlm` built with `model: home-ai` and label "ask"; `names` gives the known viewer names
        (display names, Plex usernames, Seerr names) used to drop notes that name someone."""
        self.llm = llm
        self.names = names
        self.slots = slots                   # a threading semaphore: `ask.concurrency` model calls at once (plan §2.3)

    def _call(self, messages: list[dict[str, str]], deadline: float, floor: float = MIN_CALL_S):
        left = deadline - _clock()
        if left < floor:
            return None, Call("no_time")
        if self.slots is not None:
            if not self.slots.acquire(timeout=max(0.0, left - floor)):   # the wait for a slot is inside the deadline
                return None, Call("no_time")
            left = deadline - _clock()
        try:
            if left < floor:
                return None, Call("no_time")
            t = _clock()
            ans = self.llm.ask(messages, timeout_s=left)
            ms = int((_clock() - t) * 1000)
            return ans, Call(ans.kind, ans.label, ans.model, ms, made=True)
        finally:
            if self.slots is not None:
                self.slots.release()

    def parse(self, question: str, deadline: float) -> tuple[Parsed | None, Call]:
        ans, call = self._call(prompt.parse_messages(question), deadline)
        if ans is None or not ans.ok:
            return None, call
        parsed = validate_parse(ans.data or {})
        if parsed is None:
            log.warning("ask: the model's parse answer isn't the schema")
            return None, Call("bad_json", call.label, call.model, call.ms, made=True)
        return parsed, call

    def suggest(self, payload: dict[str, Any], deadline: float) -> tuple[list[Suggestion] | None, Call]:
        ans, call = self._call(prompt.suggest_messages(payload), deadline, MIN_SUGGEST_S)
        if ans is None or not ans.ok:
            return None, call
        got, bad, notes = validate_suggest_counted(ans.data or {}, self.names())
        if got is None:
            log.warning("ask: the model's suggest answer isn't the schema")
            return None, Call("bad_json", call.label, call.model, call.ms, made=True)
        if bad or notes:
            log.info("ask: suggest kept %d titles, dropped %d entries and %d notes", len(got), bad, notes)
        return got, call
