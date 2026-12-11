"""The discuss lookups (ask-discuss plan §2.1, spec B2): the tools the model may call while answering an open
film/TV question, and `ToolBox`, which runs them.

Every lookup is read-only: TMDB through the `Resolver`, the server status through an injected `status_of`, and the
asker's own viewing through an injected `viewing` (None for an unlinked or flagged asker). Nothing here can
request, write, or read another viewer's data (spec §5): the box gets no Seerr client and no identity map.

`ToolBox.run(name, arguments)` takes the model's raw JSON arguments and always returns a dict: the result, or
`{"error": ...}` for an unknown lookup or bad arguments (B2.3), so the model can carry on. Results are slim and
capped at RESULT_CHARS once serialised (overviews cut first, then list items). Every title a lookup returns is
recorded in `seen`: only those can become cards or rows (B4.3). `Unavailable` (TMDB down) is raised to the
caller, which answers "couldn't reach TMDB" like every other kind (A7.6).

web-search (W1-W6): with a `WebSearch`, `web_search` is offered too (`specs()`), at most MAX_WEB per answer, each
one a lookup. A query naming a viewer is refused before anything is sent. Web text never joins `public` (the name
guard's allow list), and web results never add to `seen`: only TMDB titles become rows. Each search's record
(query, URLs, status) is kept in `web` for the ask's row.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable

from ..profile import GENRE_NAMES
from . import texts
from .model import _names_in, viewer_names
from .resolve import Facts, Resolver, Title, Unavailable
from .web import WEB_CHARS, norm_query

log = logging.getLogger(__name__)

RESULT_CHARS = 2000
OVERVIEW_SEARCH = 160
OVERVIEW_DETAILS = 400
QUERY_CHARS = 120
MAX_LOOKUPS = 16                      # per answer, across rounds: a backstop beside the round limit
MAX_WEB = 3                           # web searches per answer (web-search W2), within MAX_LOOKUPS

Key = tuple[str, int]

TYPE_ENUM = {"type": "string", "enum": ["movie", "tv"]}
TOOL_SPECS: list[dict[str, Any]] = [
    {"type": "function", "function": {
        "name": "search",
        "description": "Search TMDB for films and TV shows by title. Returns candidates (id, type, title, year, "
                       "genres, a short overview), the most popular first.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "the title, as the person wrote it or its official name"},
            "year": {"type": "integer", "description": "release year, only if known"},
            "type": {"type": "string", "enum": ["movie", "tv", "any"]}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "details",
        "description": "TMDB facts for one title: overview, release date, runtime or seasons, genres, US rating, "
                       "director or creator, top cast, keywords, collection, and its status on this Plex server.",
        "parameters": {"type": "object", "properties": {"type": TYPE_ENUM, "id": {"type": "integer"}},
                       "required": ["type", "id"]}}},
    {"type": "function", "function": {
        "name": "person",
        "description": "Find a person (actor, director, writer) by name and list their best-known films and shows "
                       "with ids, years and roles.",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "collection",
        "description": "The films in a TMDB collection (a franchise), in release order. The id comes from details.",
        "parameters": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}}},
    {"type": "function", "function": {
        "name": "my_viewing",
        "description": "The asking person's own recent viewing on this server (titles only). Use it only when the "
                       "question is about their own taste, like 'would I like X'.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "final_answer",
        "description": "Give your answer to the person. Call it once, last.",
        "parameters": {"type": "object", "properties": {
            "answer": {"type": "string", "description": "your answer, sized to the question (at most about 350 words)"},
            "about": {"type": "array", "description": "the titles the answer is about, most relevant first (at most 3)",
                      "items": {"type": "object", "properties": {"type": TYPE_ENUM, "id": {"type": "integer"}},
                                "required": ["type", "id"]}},
            "mentions": {"type": "array", "description": "other titles the answer mentions (at most 5)",
                         "items": {"type": "object", "properties": {"type": TYPE_ENUM, "id": {"type": "integer"}},
                                   "required": ["type", "id"]}}},
            "required": ["answer"]}}},
]
LOOKUPS = {"search", "details", "person", "collection", "my_viewing"}
FINAL = "final_answer"
WEB = "web_search"
WEB_SPEC: dict[str, Any] = {"type": "function", "function": {
    "name": WEB,
    "description": "Search the web for what TMDB doesn't have: reception, reviews, awards, box office, production "
                   "history, how an adaptation differs from its source, news. Returns text from a few sources "
                   "(site, title, date). Not for a title's basic facts: use the TMDB tools for those.",
    "parameters": {"type": "object", "properties": {
        "query": {"type": "string", "description": "a web search query, with the title and year when it's about one"}},
        "required": ["query"]}}}

_WS = re.compile(r"\s+")


def _text(v: Any, limit: int) -> str | None:
    if not isinstance(v, str):
        return None
    s = _WS.sub(" ", v).strip()
    return s[:limit] if s else None


def _int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, str) and v.strip().isdigit() and v.strip().isascii():
        v = int(v.strip())
    return v if isinstance(v, int) and 0 < v < 10**9 else None


def _cut(s: str, n: int) -> str:
    s = _WS.sub(" ", s or "").strip()
    return s if len(s) <= n else s[:n].rstrip() + "…"


def parse_args(arguments: str) -> dict[str, Any] | None:
    try:
        data = json.loads(arguments or "{}")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def fit(result: dict[str, Any], limit: int = RESULT_CHARS) -> dict[str, Any]:
    """The result, shrunk until it serialises to at most `limit` characters: overviews shortened, then the last
    list items dropped. A result that still doesn't fit becomes an error (never cut mid-JSON)."""
    def size(r: dict) -> int:
        return len(json.dumps(r, ensure_ascii=False))
    if size(result) <= limit:
        return result
    r = json.loads(json.dumps(result))
    for item in [r] + [x for v in r.values() if isinstance(v, list) for x in v if isinstance(x, dict)]:
        if isinstance(item.get("overview"), str):
            item["overview"] = _cut(item["overview"], 80)
    for k in [k for k, v in r.items() if isinstance(v, list)]:
        while size(r) > limit and r[k]:
            r[k].pop()
    return r if size(r) <= limit else {"error": "result too large"}


class ToolBox:
    def __init__(self, resolver: Resolver, status_of: Callable[[str, int], str | None],
                 viewing: Callable[[], list[dict[str, Any]]] | None, web: Any = None,
                 names: Callable[[], list[str]] | None = None):
        """`status_of(media_type, tmdb_id)`: the title's Seerr status key (`available`, `not_here`, ...) or None
        when unknown; `viewing()`: the asker's own titles, or None when the asker has no usable link."""
        self.resolver = resolver
        self.status_of = status_of
        self.viewing = viewing
        self.seen: dict[Key, Title] = {}
        self.facts: dict[Key, Facts] = {}
        self.lookups = 0
        self.used_viewing = False
        self.public: list[str] = []      # TMDB's titles, people and overviews seen: the name guard's allow list
        self.web_search = web            # a WebSearch, or None: no web lookup offered
        self.names = names or (lambda: [])
        self.web: list[dict[str, Any]] = []   # one record per web_search call (W7, W10)

    def specs(self) -> list[dict[str, Any]]:
        """The tools offered to the model: web_search only when there's a WebSearch (W9)."""
        if self.web_search is None:
            return TOOL_SPECS
        return TOOL_SPECS[:-1] + [WEB_SPEC, TOOL_SPECS[-1]]

    # --- the entry point ----------------------------------------------------------------------------------
    def run(self, name: str, arguments: str) -> dict[str, Any]:
        web = self.web_search is not None
        if name not in LOOKUPS and not (web and name == WEB):
            return {"error": f"unknown tool {name[:40]!r}; use search, details, person, collection, my_viewing, "
                             + ("web_search " if web else "") + "or final_answer"}
        if self.lookups >= MAX_LOOKUPS:
            return {"error": "lookup limit reached: give your final_answer now"}
        args = parse_args(arguments)
        if args is None:
            return {"error": "arguments must be a JSON object"}
        self.lookups += 1
        try:
            return fit(getattr(self, "_" + name)(args), WEB_CHARS if name == WEB else RESULT_CHARS)
        except Unavailable:
            raise                                       # TMDB down: the whole answer says so (tmdb_down)
        except Exception as e:                          # noqa: BLE001 - one odd lookup never loses the answer
            log.info("ask: discuss %s failed (%s)", name, type(e).__name__)
            return {"error": "that lookup failed; try another or answer with what you have"}

    def _see(self, t: Title) -> None:
        if (t.media_type, t.tmdb_id) not in self.seen:
            self.seen[(t.media_type, t.tmdb_id)] = t
            self.public.append(t.title)

    # --- lookups --------------------------------------------------------------------------------------------
    def _search(self, a: dict[str, Any]) -> dict[str, Any]:
        q = _text(a.get("query"), QUERY_CHARS)
        if not q:
            return {"error": "search needs a query"}
        mt = a.get("type") if a.get("type") in ("movie", "tv") else None
        year = _int(a.get("year"))
        year = year if year and 1870 <= year <= 2100 else None
        hits = self.resolver.search_titles(q, year, mt)
        if not hits and year is not None:
            hits = self.resolver.search_titles(q, None, mt)      # the model's year was a guess
        out = []
        for t, r in hits:
            self._see(t)
            out.append({"type": t.media_type, "id": t.tmdb_id, "title": t.title, "year": t.year,
                        "genres": [GENRE_NAMES[g] for g in r.get("genre_ids") or [] if g in GENRE_NAMES][:3],
                        "overview": _cut(r.get("overview") or "", OVERVIEW_SEARCH)})
        return {"results": out} if out else {"results": [], "note": "no matches on TMDB"}

    def _details(self, a: dict[str, Any]) -> dict[str, Any]:
        mt, tid = a.get("type"), _int(a.get("id"))
        if mt not in ("movie", "tv") or tid is None:
            return {"error": "details needs type (movie or tv) and a numeric id"}
        f = self.facts_for(mt, tid)
        if f is None:
            return {"error": "TMDB doesn't know that id"}
        st = self.status_of(mt, tid)
        return {"type": mt, "id": tid, "title": f.title.title, "release_date": f.title.release_date,
                "tmdb_status": f.status, "runtime_minutes": f.runtime, "seasons": f.seasons, "genres": list(f.genres),
                "us_rating": f.certification, ("director" if mt == "movie" else "created_by"): list(f.people),
                "cast": list(f.cast), "keywords": list(f.keywords), "countries": list(f.countries),
                "collection": {"id": f.collection[0], "name": f.collection[1]} if f.collection else None,
                "new_or_unreleased": f.new, "overview": _cut(f.overview, OVERVIEW_DETAILS),
                "on_this_server": texts.STATUS.get(st, texts.UNKNOWN_STATUS) if st else texts.UNKNOWN_STATUS}

    def _person(self, a: dict[str, Any]) -> dict[str, Any]:
        name = _text(a.get("name"), QUERY_CHARS)
        if not name:
            return {"error": "person needs a name"}
        people = self.resolver.person_search(name)
        if not people:
            return {"people": [], "note": "no one by that name on TMDB"}
        top = people[0]
        self.public.extend(p["name"] for p in people if p.get("name"))
        credits = []
        for t, role in self.resolver.person_credits(top["id"]):
            self._see(t)
            credits.append({"type": t.media_type, "id": t.tmdb_id, "title": t.title, "year": t.year,
                            "role": _cut(role, 80)})
        return {"person": top["name"], "known_for": top["known_for"], "credits": credits,
                "others_with_similar_names": [p["name"] for p in people[1:]]}

    def _collection(self, a: dict[str, Any]) -> dict[str, Any]:
        cid = _int(a.get("id"))
        if cid is None:
            return {"error": "collection needs a numeric id"}
        got = self.resolver.collection(cid)
        if got is None:
            return {"error": "TMDB doesn't know that collection"}
        name, parts = got
        for t in parts:
            self._see(t)
        return {"collection": name, "films": [{"type": t.media_type, "id": t.tmdb_id, "title": t.title,
                                               "year": t.year} for t in parts]}

    def _my_viewing(self, a: dict[str, Any]) -> dict[str, Any]:
        if self.viewing is None:
            return {"error": "not available: this person's account isn't linked to the server"}
        items = self.viewing() or []
        recent = [{"title": i.get("title"), "year": i.get("year"), "type": i.get("type")}
                  for i in items if isinstance(i, dict) and i.get("title")]
        self.used_viewing = self.used_viewing or bool(recent)   # only titles sent make the answer personal
        return {"recent": recent}

    def _web_search(self, a: dict[str, Any]) -> dict[str, Any]:
        if len(self.web) >= MAX_WEB:
            return {"error": f"web search limit reached ({MAX_WEB} per answer): answer with what you have"}
        q = a.get("query")
        qn = norm_query(q) if isinstance(q, str) else None
        if qn is None:
            return {"error": "web_search needs a query"}
        names = viewer_names(self.names(), self.public)
        if _names_in(q, names) or _names_in(qn, names):  # W6: never sent; checked as typed and as Brave would get it
                                                          # (review: invisibles, markdown, full-width letters)
            self.web.append({"query": None, "urls": [], "status": "refused", "ms": 0, "cached": 0})
            log.info("ask: discuss web query named a viewer; refused")
            return {"error": "that query names someone on this server; search without personal names"}
        result, record = self.web_search.search(qn)
        self.web.append(record)
        return result

    # --- for the answer builder -------------------------------------------------------------------------------
    def facts_for(self, media_type: str, tmdb_id: int) -> Facts | None:
        key = (media_type, tmdb_id)
        if key not in self.facts:
            f = self.resolver.facts(media_type, tmdb_id)
            if f is None:
                return None
            self.facts[key] = f
            self._see(f.title)
            self.public.extend([*f.people, *f.cast, f.overview or ""])
        return self.facts[key]
