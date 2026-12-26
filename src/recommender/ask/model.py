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
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from typing import Any, Callable, Iterable

from . import prompt
from .resolve import _latin
from .router import _COMMON

MAX_TITLES = 15
TITLE_CHARS = 150
WANTS_CHARS = 80
HINTS_CHARS = 60
HINTS_WORDS = 8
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
    hints: str = ""                  # ask-discuss B5.2: words that tell same-named titles apart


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


PARAGRAPH_WORDS = 400                 # B3.1 (2026-12-10): up to about 350; a little slack before the cut
PARAGRAPH_CHARS = 2400                # with the cards, still under Discord's 4,000 per message
_SENTENCE_END = re.compile(r"[.!?…][\"'”’)]*(?=\s|$)")
_HEADING = re.compile(r"^[ \t]{0,3}(#{1,6}|>+|[-*•][ \t])[ \t]*", re.M)
_MARKS = re.compile(r"\*+|~~|`+|(?<!\w)_+|_+(?!\w)")    # emphasis, strike, code; "_" only at word edges
_SPACES = re.compile(r"[ \t\u00a0]+")


def _drop_named(s: str, names: list[str]) -> tuple[str, int]:
    """Each sentence that names a viewer removed; paragraph breaks kept. Returns the text and how many went."""
    if not names or not _names_in(s, names):
        return s, 0
    gone, paras = 0, []
    for para in re.split(r"(\n\s*\n)", s):
        if not para.strip() or not _names_in(para, names):
            paras.append(para)
            continue
        cuts = [0] + [m.end() for m in _SENTENCE_END.finditer(para)] + [len(para)]
        keep = []
        for a, b in zip(cuts, cuts[1:]):
            if para[a:b].strip() and _names_in(para[a:b], names):
                gone += 1
                if para[a:b].count("||") % 2:      # it held one bar of a spoiler: the rest would pair wrongly
                    paras.append("".join(keep))   # (Discord pairs bars left to right), so the text ends here and
                    return "".join(paras), gone   # clean_paragraph's odd-bar rule removes the open spoiler
            else:
                keep.append(para[a:b])
        paras.append("".join(keep))
    return "".join(paras), gone


def viewer_names(names: Iterable[str], allowed: Iterable[str] = ()) -> list[str]:
    """The names the paragraph guard looks for: not the router's ordinary words ("kids", "family"), and not a name
    that this answer's own TMDB facts contain (a viewer called Dana and a director called Dana Conroy)."""
    public = " | ".join(a for a in allowed if a)
    out = []
    for n in names:
        n = (n or "").strip()
        if len(n) >= 2 and n.lower() not in _COMMON and not (public and _names_in(public, [n])):
            out.append(n)
    return out


def clean_paragraph(text: Any, names: Iterable[str], allowed: Iterable[str] = ()) -> str | None:
    """The discuss paragraph as it may be shown (ask-discuss plan §2.4, B3.6): plain text with paragraph breaks
    and `||spoiler||` bars kept; mentions, "@", links, markdown links, headings, list bullets and emphasis removed;
    cut to PARAGRAPH_WORDS words / PARAGRAPH_CHARS characters at a sentence end where possible. A sentence naming
    a known viewer (A10.1) is removed (review: never the whole answer, which a viewer called "Dana" or "Kids"
    would wedge); `allowed` is this answer's public TMDB text, whose names don't count. None when nothing is left.
    Markdown that remains is escaped at render."""
    if not isinstance(text, str):
        return None
    names = viewer_names(names, allowed)
    s = unicodedata.normalize("NFKC", _INVISIBLE.sub("", text)).replace("\r", "")
    s, gone = _drop_named(s, names)
    for _ in range(3):
        s = _MDLINK.sub(r"\1", s)
    s = _DISCORD.sub("", s)
    s = _URL.sub("", s)
    s = s.replace("@", "")
    s = _HEADING.sub("", s)
    s = _MARKS.sub("", s)
    s = _SPACES.sub(" ", s)
    paras = [p.strip() for p in re.split(r"\n\s*\n", s)]
    s = "\n\n".join(" ".join(p.split()) for p in paras if p.strip())
    s, more = _drop_named(s, names)
    if gone + more:
        log.info("ask: discuss paragraph lost %d sentence(s) naming a viewer", gone + more)
        s = "\n\n".join(" ".join(p.split()) for p in re.split(r"\n\s*\n", s) if p.strip())
    if not s:
        return None
    full = s
    words = s.split(" ")
    if len(words) > PARAGRAPH_WORDS:
        s = " ".join(words[:PARAGRAPH_WORDS])
    if len(s) > PARAGRAPH_CHARS:
        s = s[:PARAGRAPH_CHARS]
    if s != full:                            # it was cut
        ends = [m.end() for m in _SENTENCE_END.finditer(s)]
        s = s[:ends[-1]] if ends and ends[-1] > len(s) // 2 else s.rstrip(" ,;:-–—") + "…"
    if s.count("||") % 2:                    # an unmatched spoiler bar (the cut, a dropped sentence, the model):
        s = s[:s.rfind("||")].rstrip(" ,;:-–—")   # the text goes from it on, so a spoiler never shows in the clear
        if s and s[-1] not in ".!?…":
            s += "…"
    return s.strip() or None


_NUMBERS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty".split())}
_NUMBERS.update({r: str(i) for i, r in enumerate("ii iii iv v vi vii viii ix x xi xii".split(), start=2)})
_NUMBERS.update({"first": "1", "second": "2", "third": "3", "fourth": "4", "fifth": "5"})
_SKIP = {"a", "an", "the", "of", "and", "in", "on", "at", "to", "for", "it", "its", "is", "dont", "cant", "youre", "im"}
_LATEST = {"new", "newest", "latest", "next", "upcoming"}
_MARKERS = {"part", "pt", "vol", "volume", "chapter", "episode", "season", "book", "new"}
_SEGMENTS = re.compile(r"\s*(?::|\(|\)|\s[-\u2013\u2014]\s)\s*")


def _words(text: str) -> list[str]:
    folded = "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c))
    return [_NUMBERS.get(w, w) for w in re.sub(r"[^a-z0-9]+", " ", folded.lower().replace("'", "")).split()]


def _same_word(a: str, b: str) -> bool:
    if a == b or (min(len(a), len(b)) >= 4 and a.rstrip("s") == b.rstrip("s")):
        return True
    return len(a) >= 5 and len(b) >= 5 and SequenceMatcher(None, a, b).ratio() >= 0.8    # a typo ("doomsady")


def target_named(question: str, title: str, franchise: str) -> bool:
    """Whether a question about a franchise names this one title of it. The model sometimes picks one title for a
    question about many, against its prompt ("the popular Charlie Brown specials" → "Happy Anniversary, Charlie
    Brown"). Named when the whole title, or one part of it that isn't only the franchise's name ("Avengers:
    Doomsday" → "Doomsday"), is in the question, or when every word that sets the title apart is: the franchise's
    words, sequel markers and numbers ("Dune: Part Three" for "the new Dune"), a bracketed qualifier ("The Office
    (US)") and one- or two-letter words are optional there. Words match allowing a typo, a plural, number words and
    run-together names ("spiderman"). A title or question in another script can't be checked and counts as named."""
    if not (_latin(title) and _latin(question)):
        return True
    asked = _words(question)
    joined = "".join(asked)
    fran = {w for w in _words(franchise) if w not in _SKIP and w != "collection"}

    def present(words: list[str]) -> bool:
        together = "".join(words)
        return all(any(_same_word(w, q) for q in asked) for w in words) or (len(together) >= 6 and together in joined)
    parts = [title] + [p for p in _SEGMENTS.split(title) if p and p != title]
    for i, part in enumerate(parts):
        need = [w for w in _words(part) if w not in _SKIP]
        if need and not (i and set(need) <= fran) and present(need):
            return True
    apart = [w for w in _words(re.sub(r"\([^)]*\)", " ", title))
             if w not in _SKIP and w not in fran and w not in _MARKERS and not w.isdigit() and len(w) > 2]
    if apart:
        return present(apart)
    # only the franchise and a number are left ("Toy Story 4"): the number too, unless they ask for the newest one
    numbers = [w for w in _words(title) if w.isdigit()]
    latest = bool(_LATEST & set(asked))
    return (present(sorted(fran)) if fran else True) and (not numbers or latest or present(numbers))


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
    hints = " ".join((_line(data.get("hints"), HINTS_CHARS) or "").split()[:HINTS_WORDS])
    return Parsed(kind, target, _line(data.get("franchise"), TITLE_CHARS), media, _line(data.get("wants"), WANTS_CHARS) or "",
                  hints)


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

    def chat_round(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], deadline: float,
                   floor: float = MIN_CALL_S) -> tuple[Any, Call]:
        """One round of the discuss loop (ask-discuss §2.3) under the same deadline and concurrency slot as `_call`:
        (the `ChatTurn` or None, the call). A round that isn't ok returns None with its no-answer kind."""
        left = deadline - _clock()
        if left < floor:
            return None, Call("no_time")
        if self.slots is not None:
            if not self.slots.acquire(timeout=max(0.0, left - floor)):
                return None, Call("no_time")
            left = deadline - _clock()
        try:
            if left < floor:
                return None, Call("no_time")
            t = _clock()
            turn = self.llm.chat(messages, tools=tools, timeout_s=left)
            call = Call(turn.kind, turn.label, turn.model, int((_clock() - t) * 1000), made=True)
            return (turn if turn.ok else None), call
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
        if parsed.target is not None and parsed.franchise and not target_named(question, parsed.target.title,
                                                                                parsed.franchise):
            log.info("ask: parse target dropped, the question names its franchise, not it")   # answered as a list
            parsed = replace(parsed, target=None)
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
