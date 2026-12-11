"""The deterministic router (plan §2.4.1 step 1, spec A2, A6.11, A7.4, A10.3): the questions answered without the
model. `route(text, names)` returns a `Routed`, or None when the question needs the model.

Kinds: `empty`/`help`, `too_long`, `my_requests`, `request` (a title), `status` (a title), `pointer` ("request
those": no memory, A2.3), `other_person` (a Discord mention, or a known viewer's name in a "for/like <name>" or
"what does <name> watch" phrase, A10.3). Titles are taken as typed and later resolved on TMDB with no model; a
trailing "(YYYY)" is the year. A captured "title" that reads like an open question ("anything good", "something like
Arrival", "any good comedies") comes back with `open=True`: the answer builder sends it to the model's parse call when
the model can be used, and otherwise tries the exact lookup (so a real title like *There Will Be Blood* still works
with the model down, A7.4). "request X for <name>" is a request filed as the asker.
A bare "request it/them/this/that" is the pointer: a film called *It* or *Them!* is requested with its year,
"request It (2017)".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

MAX_CHARS = 500

_WS = re.compile(r"\s+")
_MENTION = re.compile(r"<@[!&]?\d+>|@everyone|@here")
_YEAR = re.compile(r"^(?P<title>.+?)\s*\((?P<year>(19|20)\d\d)\)$")
_TAIL = re.compile(r"[\s?.!]+$")

_HELP = re.compile(r"^(help|\?|/help|commands|what can you do|how does this work|how do i use (this|you))$", re.I)
_MY_REQUESTS = re.compile(r"^(show me |show |list |what are |what's |whats |see )?(my|all my|all of my) requests?( please| pls)?$"
                          r"|^what (have|did) i request(ed)?$|^my requested (titles|films|movies|shows)$", re.I)
_COUNT = r"(one|two|three|four|five|six|seven|eight|nine|ten|few|\d+)"
_PRONOUN = re.compile(r"^(please |can you |could you )*(request|add|get|grab|download)\s+"
                      r"(those|these|them|it|that|this|all|all of them|both|everything"
                      rf"|the (first|last|top) {_COUNT}( ones| films| movies| shows| titles)?"
                      rf"|({_COUNT}|both|all|some) of (them|those|these)|(those|these|them|both|all) {_COUNT}?)"
                      r"( please| pls| for me| thanks)?$", re.I)
_REQUEST_TAIL = re.compile(r"\s+(please|pls|thanks|thank you|for me)\s*$", re.I)
_REQUEST = re.compile(r"^(please |can you |could you |pls )*request\s+(?P<title>.+)$", re.I)   # not "add": "add more horror"
_WHEN = r"( yet| now| already| or not| at the moment)?"
_STATUS = [
    re.compile(rf"^(is there|have we got|have you got)\s+(?P<title>.+?)( on plex| here)?{_WHEN}$", re.I),
    re.compile(rf"^(is|are)\s+(?P<title>.+?)\s+(on|in)\s+(plex|here|the server|the collection|twosclub){_WHEN}$", re.I),
    re.compile(rf"^(is|are)\s+(?P<title>.+?)\s+(available|here)( on plex)?{_WHEN}$", re.I),
    re.compile(rf"^do (we|you) have\s+(?P<title>.+?)( on plex| here)?{_WHEN}$", re.I),
]
# a "title" that is really an open question: goes to the model, never to a lookup
_OPEN_START = {"any", "anything", "something", "some", "more", "others", "there", "every", "everything",
               "recommendations", "suggestions", "anyone", "what", "which", "whatever"}   # not "good"/"new": titles
_OPEN_END = {"films", "movies", "shows", "series", "recommendations", "suggestions", "comedies", "dramas", "thrillers",
             "documentaries", "cartoons", "sequels", "prequels", "westerns", "musicals", "romcoms", "titles",
             "episodes", "seasons", "stuff", "tonight"}
_OPEN_ANY = re.compile(r"\b(like|similar to|sequel to|prequel to|for kids|for tonight|to watch|in order)\b", re.I)
_A_GENERIC = {"film", "movie", "show", "series", "documentary", "comedy", "drama", "thriller", "one", "cartoon",
              "miniseries", "anime"}   # "a good heist film" is a question; "A Quiet Place" is a title
# ask-discuss B1.5: a status capture holding these words is a discussion ("do we have Coraline and is it ok for
# kids"): sent to the model when it's usable, and still tried as an exact lookup when it isn't
_DISCUSS = re.compile(r"\b(any good|good for|worth (it|watching|seeing|a watch)|ok for|okay for|suitable for|"
                      r"scary|too (long|violent|dark)|tell me about|what is it about|what's it about)\b", re.I)
_PRONOUNS = {"it", "that", "this", "them", "those", "these", "they", "both"}
# viewer names that are also ordinary words never count as a person
_COMMON = {"kids", "family", "me", "us", "you", "everyone", "tonight", "today", "fun", "her", "him", "them", "it"}


@dataclass(frozen=True)
class Routed:
    kind: str
    title: str | None = None
    year: int | None = None
    open: bool = field(default=False, compare=False)   # every capture may be an open question: prefer the model when it's usable
    alts: tuple[str, ...] = field(default=(), compare=False)   # every title the patterns captured ("is There Will Be Blood on Plex" gives
                                      # "Will Be Blood" and "There Will Be Blood"): exact lookups tried in order,
                                      # each with `year` (every capture shares the one year typed at the end)


def clean(text: str) -> str:
    return _WS.sub(" ", (text or "").replace("’", "'").replace("‘", "'")).strip()


def _open_question(title: str) -> bool:
    words = title.lower().split()
    return (not words or words[0] in _OPEN_START or words[-1] in _OPEN_END or bool(_OPEN_ANY.search(title))
            or (words[0] in ("a", "an") and words[-1] in _A_GENERIC))


def _title(raw: str) -> tuple[str, int | None]:
    t = _TAIL.sub("", raw.strip().strip('"“”\'*_'))
    t = t.strip('"“”\'*_ ')
    m = _YEAR.match(t)
    if m:
        return m.group("title").strip('"“”\' '), int(m.group("year"))
    return t, None


def _names_pattern(names: Iterable[str]) -> re.Pattern | None:
    good = sorted({n.strip() for n in names if n and len(n.strip()) >= 2 and n.strip().lower() not in _COMMON},
                  key=len, reverse=True)
    if not good:
        return None
    alt = "|".join(re.escape(n) for n in good)
    # only phrases about a person: never a bare word that could be part of a title
    return re.compile(rf"\bfor\s+(?P<n0>{alt})(\s+(tonight|today|please|to watch))?\s*[?.!]*$"
                      rf"|\b(?P<n5>{alt})\s+(would|might|will|could)\s+(like|enjoy|watch|love)\b"
                      rf"|\b(is|was|has been)\s+(?P<n6>{alt})\s+(watching|into)\b"
                      rf"|\b(like|to|than)\s+(?P<n1>{alt})\s+(does|did|would|likes|liked|watches|watched)\b"
                      rf"|\b(does|did|has|would|will)\s+(?P<n2>{alt})\s+(watch|like|enjoy|want|see|watched|liked)\b"
                      rf"|^(what|which)\s+(is|are|was)\s+(?P<n3>{alt})\s+(watching|into)\b"
                      rf"|\b(?P<n4>{alt})'s\s+(history|taste|watchlist|plays|viewing|list|favou?rites)\b", re.I)


def route(text: str, names: Iterable[str] = ()) -> Routed | None:
    q = clean(text)
    if not q:
        return Routed("empty")
    if len(q) > MAX_CHARS:
        return Routed("too_long")
    bare = _TAIL.sub("", q)
    if not bare or _HELP.match(bare):
        return Routed("help")
    if _MENTION.search(q):
        return Routed("other_person")
    if _MY_REQUESTS.match(bare):
        return Routed("my_requests")
    if _PRONOUN.match(bare):
        return Routed("pointer")
    m = _REQUEST.match(bare)
    if m:
        raw = m.group("title")
        for _ in range(3):                    # "Dune for me please"
            raw = _REQUEST_TAIL.sub("", raw)
        raw = _strip_for_name(raw, names)     # filed as the asker anyway
        title, year = _title(raw)
        if title:
            return Routed("request", title, year, open=_open_question(title), alts=(title,))
    pat = _names_pattern(names)
    if pat is not None and pat.search(q):
        return Routed("other_person")
    found: list[tuple[str, int | None]] = []
    for pat in _STATUS:
        m = pat.match(bare)
        if m:
            title, year = _title(m.group("title"))
            if title and (title, year) not in found:
                found.append((title, year))
    if found:
        if any(t.lower() in _PRONOUNS and y is None for t, y in found):
            return Routed("pointer")                  # "is it (available) on plex?": no memory of what "it" is
        found.sort(key=lambda f: _open_question(f[0]))   # real-looking titles first; stable otherwise
        title, year = found[0]
        return Routed("status", title, year, open=all(_open_question(t) or _DISCUSS.search(t) for t, _ in found),
                      alts=tuple(t for t, _ in found))
    return None


def _strip_for_name(raw: str, names: Iterable[str]) -> str:
    good = [n.strip() for n in names if n and len(n.strip()) >= 2 and n.strip().lower() not in _COMMON]
    if not good:
        return raw
    alt = "|".join(re.escape(n) for n in sorted(set(good), key=len, reverse=True))
    return re.sub(rf"\s+for\s+({alt})\s*$", "", raw, flags=re.I)
