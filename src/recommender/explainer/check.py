"""Grounding checks for the model's answer (plan §2.3.4, spec E2.8). Any failure withholds the whole why part.

The principle (T6 review): the model's own words only connect tokens. Every statement about people, titles,
numbers, sources, slots, rules and gaps comes from a token that code renders from the facts. So the free text
is checked against what it may *not* contain (people words, viewing verbs, capitalised words outside a short
allowlist, numbers, additive and time words, claim words without their fact). Viewers are not a model token
at all: code appends the viewer sentences after the model's text (`render.viewer_lines`), so no free word can
extend "Marisol finished *X*" to another title or a time (T6 re-review). Every field ends a sentence, and the
sentence-level checks (similarity, strength, title-only fragments) run on the joined text in render order.

The checks run on the model's fields (free words, with tokens taken out; NFKC-normalised, invisible
characters removed) and again on the rendered segments (`render.py`: names only inside viewers segments,
each source named, word count). Each failure has a code; `findings_why` also returns the words that caused
it, for the corrective retry (T7) and the owner's view; `CODE_WORDS` says each code in plain words.

`llm_note` (decided in T6): the engine's own recorded LLM note, shown verbatim in quotes as the LLM's claim
(E2.3). It's code text, so the free-text checks don't apply; the viewer-name check does.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from ..explain import FEATURE_WORDS, SLOT_WORDS, SOURCE_WORDS
from ..lineage import display_names
from ..profile import GENRE_NAMES
from ..rules import LANE_WORDS
from . import render
from .facts import LANGUAGES, UNTITLED

CODE_WORDS = {
    "token_unknown": "it used a placeholder that doesn't exist (viewers are added by code), or a stray brace",
    "token_absent": "it used a placeholder for a fact these records don't have",
    "digit": "it typed a number instead of using a placeholder",
    "number_word": "it wrote a number, an order or a rank as a word instead of using a placeholder",
    "viewer_free": "it named a viewer (the page adds who finished the seed titles; never name anyone)",
    "people": "it talked about people (the page adds who finished the seed titles; don't mention people at all)",
    "verb": "it used a viewing or feeling verb (finish, watch, love, enjoy...) in its own words",
    "title_free": "it wrote a title, a name or outside knowledge itself (titles come only from placeholders)",
    "claim": "it claimed a source, slot, pin, rule, variety, strength, time or 'too/also' these records don't have",
    "similarity": "it called titles similar without the shared-genres placeholder for that title",
    "raw_key": "it used an internal key name",
    "main_factor": "the main reason named a scoring factor that isn't the top one",
    "shape": "it was too long, empty, a field didn't end a sentence, or it used line breaks, headings or bullets",
    "no_seed": "it tied a pick with no seed titles to seeds",
    "gap": "it described missing records in its own words (use the gaps placeholder) or when nothing is missing",
    "source_missing": "it didn't mention every source this pick came from",
    "about_viewer": "the About part named a viewer",
    "about_engine": "the About part talked about the engine, the picks or the people here",
    "about_shape": "the About part was too long, empty or used placeholders",
    "about_year": "the About part gave a year that doesn't match the title (perhaps a different film)",
    "about_person": "the About part named a director, creator, writer or actor (it names no real person)",
}
WHY_MAX_WORDS = 130
ABOUT_MAX_WORDS = 115
CASELESS_MIN = 5          # name parts this long also match in any case ("marisol"); shorter ones (Will, May) only as written
PART_MIN = 3              # each part of a multi-word name ("Marisol" of "Marisol Vega") counts as the name

_TENS = "thirty forty fifty sixty seventy eighty ninety"
_NUMBER_WORDS = ("two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen"
                 " seventeen eighteen nineteen twenty " + _TENS + " hundreds? thousands? dozens? couple once twice"
                 " thrice first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth"
                 " thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth"
                 " last").split()
_NUMBER = re.compile(r"\b(" + "|".join(_NUMBER_WORDS) + r")\b|\b(top|highest|best|lowest)[- ]ranked\b"
                     r"|\branked (first|highest|top)\b|\bnumber one\b", re.I)
_VERB = re.compile(r"\b(finish(es|ed|ing)?|watch(es|ed|ing)?|start(s|ed|ing)?|request(s|ed|ing)?|lov(e|es|ed|ing)"
                   r"|liked|likes|enjoy(s|ed|ing)?|ador(e|es|ed|ing)|fans?|hooked|favou?rites?|saw|seen|view(s|ed|ing)?"
                   r"|bing(e|es|ed|ing)|re-?watch\w*|tun(e|ed) in|caught|stream(s|ed|ing)?|play(s|ed|ing)?|tried"
                   r"|devour\w*|checked out|gave it a go|got into)\b", re.I)
_ADDITIVE = re.compile(r"\b(too|also|as well|again|likewise|both|either|neither|plus|same|ditto)\b", re.I)
_TIME = re.compile(r"\b(recently|lately|ago|earlier|yesterday|today|tonight|tomorrow|(this|last|next) (week|month|year"
                   r"|weekend)|nowadays|these days)\b", re.I)
_TRENDING_PHRASE = re.compile(r"\btrending this week\b", re.I)
_CONNECTIVES = re.compile(r"\b(and|or|but|then|so|with|plus)\b|[,:()\-–—]", re.I)
_TITLE_TOKEN = re.compile(r"\{(pick|seed[1-9]|runner[1-9])\}")
_OTHER_TITLE_TOKEN = re.compile(r"\{(runner[1-9]|higher_ranked)\}")
_DISCOVER_PHRASE = re.compile(r"\bhighly rated in a favou?rite genre\b", re.I)
_PEOPLE = re.compile(r"\b(they|them|their|theirs|who|whom|whose|people|persons?|group|households?|famil(y|ies)"
                     r"|friends?|everyone|everybody|anyone|anybody|someone|somebody|no one|nobody|viewers?|audiences?|here|crowds?"
                     r"|staples?|following"
                     r"|members?|we|us|our|you|your|he|she|him|her|his|hers)\b", re.I)
_SIMILAR = re.compile(r"\b(similar\w*|alike|like|resembl\w*|echo(es|ed|ing)?|reminiscent|evok\w*|recall(s|ed)?"
                      r"|comparable|kin|same tone|in the vein|in the spirit|along the lines|cut from the same)\b", re.I)
_STRENGTH = re.compile(r"\b(most|mostly|mainly|chiefly|primarily|largely|strongest|biggest|above all|especially)\b", re.I)
_KNOWLEDGE = re.compile(r"\b(direct(ed|or|ors)|starring|stars?|cast|actors?|actress(es)?|novel|book|adaptation|adapted"
                        r"|remake|franchise|studio|acclaim\w*|awards?|award-winning|critics?|critical\w*|classic|cult"
                        r"|box office|oscars?)\b", re.I)
_GAP_WORDS = re.compile(r"\b(not recorded|unrecorded|(were|was)n['’]?t recorded|(is|are) missing|missing|no record"
                        r"|weren['’]t kept|lost)\b", re.I)
_SNAKE = re.compile(r"\b[a-z]+_[a-z0-9_]+\b")
_RAW_WORDS = re.compile(r"\b(mmr|seed_recs|pick_rank|tmdb_id)\b", re.I)
_MARKUP = re.compile(r"[“”\"*`‘«»„‹›]|(?:^|\s)['_]\w")
_BULLET = re.compile(r"^\s*(#|[-*•]|\d+[.)])\s")
_SEED_WORDS = re.compile(r"\b(seeds?|lineage)\b", re.I)
_ABOUT_ENGINE = re.compile(r"\b(seeds?|pick(s|ed)?|server|recommend\w*|scores?|rank\w*|slots?|rules?|pin(s|ned)?|trending"
                           r"|engine|viewers?|people here|finished|household|friends|group|plex|llm)\b", re.I)
# Who made it or is in it, never a character's job or an ordinary word ("a struggling writer", "under the stars")
_ABOUT_PERSON = re.compile(r"\b(directed by|written by|created by|produced by|from (the )?(director|creator|writer|showrunner)s?"
                           r"|director|screenwriter|showrunner|starring|stars \w+( \w+)? as|co-?stars?)\b", re.I)
_YEAR = re.compile(r"\b(1[89]\d\d|20\d\d)\b")
_SENTENCES = re.compile(r"[^.!?;]+")
_SEED_TOKEN = re.compile(r"\{seed([1-9])(?:_(link|shared))?\}")
# Tokens that render as a predicate about the pick ("is trending this week", "is recommended from X on TMDB",
# "shares Drama with X"): each must follow "{pick} " or "it "/"It ", with no other title earlier in its sentence,
# so they can never be said of another title ("{runner1} {sources}", "{seed2}, and it {sources}"; T15 review).
_PREDICATE = re.compile(r"\{(sources|seed[1-9]_link|seed[1-9]_shared)\}")
_AFTER_PICK = re.compile(r"(?:\{pick\}|\b[Ii]t)\s$")
_OTHER_TITLE = re.compile(r"\{(seed[1-9]|runner[1-9]|higher_ranked)\}")
PLACEHOLDER = "\x00"
# No months or weekdays (T6 re-review): the model has no dates of its own; a rule's date comes from {ruleN}.


def _words(*groups) -> set[str]:
    return {w for g in groups for name in g for w in re.split(r"[\s-]+", name) if w}


ALLOWED_CAPS = _words(GENRE_NAMES.values(), LANGUAGES.values(), LANE_WORDS.values(), ["TMDB", "LLM", "TV", "I", "Plex"])
# Words a name part may never be (a username like "drama queen" or "the dude" must not withhold everything):
# the allowlist, the engine's own words and common short English words.
_NOT_NAMES = {w.lower() for w in ALLOWED_CAPS} | {w.lower() for g in (FEATURE_WORDS.values(), SOURCE_WORDS.values(),
                                                                      SLOT_WORDS.values()) for t in g for w in t.split()} \
    | set("the a an and or but of to in on at by for with from it its is was are be this that these those not no new old "
          "big little good great best top one man men boy girl king queen lord lady fan fans movie movies film films show "
          "shows anime tv series night day dark light love life".split())
normalise = render.normalise


def _fold(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", normalise(text)) if not unicodedata.combining(ch))


def known_names(db: Any, run_id: int) -> set[str]:
    """Every viewer name the checks must keep out of free text: display names (friendly, username, Seerr)
    plus the names recorded with this run's seeds."""
    out = set(display_names(db).values())
    for r in db.conn.execute("SELECT user_name, display_name FROM seed_user WHERE run_id = ?", (run_id,)):
        out.update(n for n in r if n)
    return {n for n in out if len(n.strip()) >= 2}


def _payload_names(payload: dict[str, Any]) -> set[str]:
    return {n for s in payload["seeds"] for n in s["finished_by"] + s["engaged_by"]}


def _name_forms(names: set[str], parts: bool = True) -> set[str]:
    """A name, plus (with `parts`) each whitespace-separated part of 3+ characters that isn't a common word."""
    forms = set()
    for n in names:
        n = _fold(n).strip()
        if n.lower() not in _NOT_NAMES:
            forms.add(n)
        if parts:
            forms.update(p for p in n.split() if len(p) >= PART_MIN and p.lower() not in _NOT_NAMES)
    return {f for f in forms if f}


def _name_found(text: str, names: set[str], parts: bool = True) -> str | None:
    """Long forms (5+) match in any case; short ones only as written or in capitals ("Will", never "will")."""
    t = _fold(text)
    for f in sorted(_name_forms(names, parts), key=len, reverse=True):
        flags = re.I if len(f) >= CASELESS_MIN else 0
        if re.search(r"(?<!\w)" + re.escape(f) + r"(?!\w)", t, flags) or \
                (len(f) < CASELESS_MIN and re.search(r"(?<!\w)" + re.escape(f.upper()) + r"(?!\w)", t)):
            return f
    return None


def _titles(payload: dict[str, Any]) -> set[str]:
    ts = {payload["pick"]["title"]} | {s["title"] for s in payload["seeds"]} | {r["title"] for r in payload["runners_up"]}
    return {t for t in ts if t and t != UNTITLED}


def _sentence_start(text: str, i: int) -> bool:
    """True at the start of the field or after . ! ? (not after ; or :, and a token right before the word makes it
    mid-sentence). A one-word outside name opening a sentence is a known gap (plan §2.3.4)."""
    before = text[:i].rstrip(" \t")
    return not before or before[-1] in ".!?"


def _title_found(free: str, titles: set[str]) -> str | None:
    t = _fold(free)
    for title in titles:
        ft = _fold(title)
        if len(ft.split()) > 1:                        # multi-word titles: anywhere, any case
            if re.search(r"(?<!\w)" + re.escape(ft) + r"(?!\w)", t, re.I):
                return title
        else:                                          # one-word titles (It, Up, Us): as written, mid-sentence only
            for m in re.finditer(r"(?<!\w)" + re.escape(ft) + r"(?!\w)", t):
                if not _sentence_start(t, m.start()):
                    return title
    return None


def _caps_found(free: str) -> str | None:
    """A capitalised word (any script, accents folded) that isn't the first word of a sentence and isn't in the
    allowlist."""
    free = _fold(free)
    for m in re.finditer(r"[^\W\d_][\w'’-]*", free):
        if not m.group(0)[0].isupper() or (m.start() and free[m.start() - 1].isalnum()):
            continue
        if _sentence_start(free, m.start()):
            continue
        word = m.group(0).strip("'’-")
        if word.endswith(("'s", "’s")):
            word = word[:-2]
        if not all(w in ALLOWED_CAPS for w in word.split("-") if w):
            return m.group(0)
    return None


def _claim_found(free: str, payload: dict[str, Any]) -> str | None:
    """The first claim word in `free` whose fact the records don't have (E2.3, E2.8)."""
    sources = {s["source"] for s in payload["sources"]}
    sel = payload["selection"]
    rules = payload["rules"] if isinstance(payload["rules"], list) else []
    penalty = sel["diversity_penalty"] if isinstance(sel["diversity_penalty"], (int, float)) else 0
    pinned = SOURCE_WORDS["pin"] in sources or sel["slot"] == SLOT_WORDS["pin"]   # a pin *rule* alone isn't a pin
    need = [
        (r"\bpin(s|ned)?\b|\bhand[- ]?picked\b", pinned),
        (r"\bowner\b", pinned or bool(rules)),
        (r"\bnew[- ]releases?\b|\bjust (came|come) out\b|\bbrand[- ]new\b|\bnewly released\b|\brecently released\b"
         r"|\bjust released\b|\bfresh release", sel["slot"] == SLOT_WORDS["new_release"] or SOURCE_WORDS["new_release"] in sources),
        (r"\btrending\b|\bpopular\b|\bbuzz\w*|\bhot right now\b|\bviral\b", SOURCE_WORDS["trending"] in sources),
        (r"\bllm\b|\bsuggest\w*|\bnominat\w*|(?-i:\bAI\b)|\bthe model\b|\blanguage model\b|\bchatbot\b", SOURCE_WORDS["llm"] in sources),
        (r"\bvariet(y|ies)\b|\bdivers(e|ity|ify)\b|\bmix things up\b|\bbreak(s)? up\b", sel["slot"] == SLOT_WORDS["mmr"]
         and (bool(sel["chosen_over_higher_ranked"]) or penalty > 0)),
        (r"\bhigher[- ]ranked\b|\bjump(ed|s)? ahead\b|\bpassed over\b|\bskipped over\b", bool(sel["chosen_over_higher_ranked"])),
        (r"\banticipated\b|\bsequels?\b|\bfollow[- ]up\b|\bnext chapter\b|\bcontinuation\b", SOURCE_WORDS["anticipated"] in sources),
        (r"\bhighly rated\b|\bwell[- ]rated\b|\bfavou?rite genres?\b", SOURCE_WORDS["discover"] in sources),
        (r"\brecommended from\b", bool(payload["seeds"]) or SOURCE_WORDS["seed_recs"] in sources),
        (r"\brules?\b|\bblock(s|ed)?\b|\bexclu(ded|sion|sions)\b", bool(rules)),
    ]
    for pattern, ok in need:                           # case-insensitive, except "AI" (not the word "ai")
        m = re.search(pattern, free, re.I)
        if m and not ok:
            return m.group(0)
    return None


def _has_gaps(payload: dict[str, Any]) -> bool:
    return bool(render.recorded_gaps(payload))


def _similarity_found(text: str) -> str | None:
    """Per sentence: a similarity word needs a `{seedN_shared}` for every seed N named in that sentence (and at
    least one), so a shared-genres fact for one seed can't vouch for another (E2.5)."""
    for sent in _SENTENCES.findall(text):
        m = _SIMILAR.search(render.TOKEN.sub(PLACEHOLDER, sent))
        if not m:
            continue
        named = {int(t.group(1)) for t in _SEED_TOKEN.finditer(sent)}
        shared = {int(t.group(1)) for t in _SEED_TOKEN.finditer(sent) if t.group(2) == "shared"}
        if not shared or not named <= shared or _OTHER_TITLE_TOKEN.search(sent):   # runners never share genres
            return m.group(0)
    return None


def _fragment_found(text: str) -> str | None:
    """A sentence made only of title tokens and connectives ("{seed2} too.", "And {pick}.") continues the
    sentence before it: it claims whatever was said there, for another title."""
    for sent in _SENTENCES.findall(text):
        if _TITLE_TOKEN.search(sent) and not _CONNECTIVES.sub("", render.TOKEN.sub(
                lambda m: "" if _TITLE_TOKEN.fullmatch(m.group(0)) else "x", sent)).strip():
            return sent.strip()
    return None


def _strength_found(text: str) -> str | None:
    """"mostly", "mainly"... next to a seed other than S1 (the heaviest seed is S1)."""
    for sent in _SENTENCES.findall(text):
        m = _STRENGTH.search(render.TOKEN.sub(PLACEHOLDER, sent))
        if m and any(int(t.group(1)) != 1 for t in _SEED_TOKEN.finditer(sent)):
            return m.group(0)
    return None


_SOURCE_MENTION = {
    "seed_recs": r"recommended from|tmdb recommendations|\bseed",
    "discover": r"highly rated|favou?rite genre",
    "new_release": r"new[- ]release",
    "trending": r"trending",
    "llm": r"\bllm\b",
    "anticipated": r"anticipated|sequel",
    "pin": r"\bpin",
    "resurface": r"already on plex|resurfac",     # explanations aren't written for resurfaced titles (yet)
}


def _sources_missing(segments: list[render.Segment], payload: dict[str, Any]) -> list[str]:
    """E2.3: a pick with several sources mentions each (a seed title in the text counts for seed_recs). Only the
    model's words and code's fact text count: never other titles or the quoted LLM note."""
    text = "".join(t for k, t in segments if k in ("free", "code")).lower()
    seed_titles = {s["title"] for s in payload["seeds"]}
    out = []
    for key, words in SOURCE_WORDS.items():
        if words not in {s["source"] for s in payload["sources"]}:
            continue
        if key == "seed_recs" and any(k == "title" and t in seed_titles for k, t in segments):
            continue
        if not re.search(_SOURCE_MENTION[key], text):
            out.append(words)
    return out


def findings_why(fields: Any, payload: dict[str, Any], names: set[str]) -> list[tuple[str, str]]:
    """(code, what caused it) for one why answer; empty: it may be shown. `names`: `known_names(db, run_id)`."""
    if not isinstance(fields, dict) or not isinstance(fields.get("main"), str) or not fields["main"].strip() \
            or any(fields.get(f) is not None and not isinstance(fields.get(f), str) for f in render.FIELDS):
        return [("shape", "the answer must be a main sentence plus optional text fields")]
    out: list[tuple[str, str]] = []
    add = lambda code, why: out.append((code, why))                     # noqa: E731
    names = set(names) | _payload_names(payload)
    titles = _titles(payload)
    labels = {v.lower() for v in FEATURE_WORDS.values()}
    top = (payload["selection"]["top_factor"] or "").lower()
    for f, raw in render.used_fields(fields, payload):
        text = normalise(raw)
        for m in render.TOKEN.finditer(text):
            value = render.token(m.group(1), payload)
            if value is render.UNKNOWN:
                add("token_unknown", m.group(0))
            elif value is None:
                add("token_absent", m.group(0))
        free = render.TOKEN.sub(PLACEHOLDER, text)
        shown = render.plain(render.field_segments(text, payload)).rstrip()   # a title may end the sentence ("Your Name.")
        checks = [
            ("token_unknown", re.search(r"[{}]", free)),
            ("shape", re.search(r"[\n\r]", raw) or _BULLET.search(raw)),
            ("digit", re.search(r"\d", free)),
            ("number_word", _NUMBER.search(free)),
            ("people", _PEOPLE.search(free)),
            ("verb", _VERB.search(_DISCOVER_PHRASE.sub(" ", free))),
            ("title_free", _MARKUP.search(free) or _KNOWLEDGE.search(free)),
            ("similarity", None), ("claim", None),
            ("raw_key", _SNAKE.search(free) or _RAW_WORDS.search(free)),
            ("gap", _GAP_WORDS.search(free)),
            ("claim", _ADDITIVE.search(free) or _TIME.search(_TRENDING_PHRASE.sub(" ", free))),
            ("shape", None if re.search(r"[.!?][)\]’”]?$", shown) else re.search(r".{0,12}$", shown)),
        ]
        for code, m in checks:
            if m:
                add(code, m.group(0))
        if (n := _name_found(free, names)):
            add("viewer_free", n)
        if (t := _title_found(free, titles) or _caps_found(free)):
            add("title_free", t)
        if (c := _claim_found(free, payload)):
            add("claim", c)
        if f == "main" and (lab := next((lab for lab in labels if lab != top and lab in free.lower()), None)):
            add("main_factor", lab)
        for m in _PREDICATE.finditer(text):
            sentence = re.split(r"[.!?]\s", text[:m.start()])[-1]
            own = re.match(r"seed([1-9])_", m.group(1))   # "{pick} is close to {seed1}: it {seed1_shared}" is fine
            others = [t for t in _OTHER_TITLE.findall(sentence) if not (own and t == f"seed{own.group(1)}")]
            if not _AFTER_PICK.search(sentence) or others:
                add("claim", text[max(0, m.start() - 30):m.end()].strip())
        if render.no_seed_sentence(payload) and (m := _SEED_WORDS.search(free)):
            add("no_seed", m.group(0))
        if f == "gaps" and not _has_gaps(payload):
            add("gap", "a gaps text when nothing is missing")
    # in render order; a field that ends on a title with its own full stop ("Your Name.") still ends a sentence
    joined = " ".join(t if re.search(r"[.!?][)\]’”]?$", t) else t + "."
                      for t in (normalise(t).rstrip() for _, t in render.used_fields(fields, payload)))
    for code, found in (("similarity", _similarity_found(joined)), ("claim", _strength_found(joined)),
                        ("claim", _fragment_found(joined))):
        if found:
            add(code, found)
    segs = render.render_why(fields, payload)          # again on the rendered text
    for kind, t in segs:                               # code's own text: whole names only (a part may be a word)
        if kind in ("code", "note") and (n := _name_found(t, names, parts=False)):
            add("viewer_free", n)
    model_segs = segs[:len(segs) - len(render.viewer_lines(payload))]   # code's viewer lines name no source
    for missing in _sources_missing(model_segs, payload):
        add("source_missing", missing)
    if len(render.plain(segs).split()) - len(render.plain(render.viewer_lines(payload)).split()) > WHY_MAX_WORDS:
        add("shape", f"over {WHY_MAX_WORDS} words")
    return out


def check_why(fields: Any, payload: dict[str, Any], names: set[str]) -> list[str]:
    """The failure codes for one why answer (empty: it may be shown)."""
    return sorted({code for code, _ in findings_why(fields, payload, names)})


def check_about(answer: Any, *, year: int | None, names: set[str], other_years: tuple[int, ...] = ()) -> list[str]:
    """The failure codes for the About part. `{"known": false}` passes (it renders the fixed sentence).
    `names`: `known_names` plus the payload's names (T8). `other_years`: the compared titles' years, which the
    text may give for them (a year near none of them suggests a different film). The check can't tell which
    title a year is given for, so "this 2019 film" passes when a compared title is from 2019 (the prompt asks
    for no years at all)."""
    if not isinstance(answer, dict) or not isinstance(answer.get("known"), bool):
        return ["about_shape"]
    if not answer["known"]:
        return []
    text = answer.get("about")
    if not isinstance(text, str) or not text.strip():
        return ["about_shape"]
    text = normalise(text)
    codes: set[str] = set()
    if len(text.split()) > ABOUT_MAX_WORDS or "{" in text or "}" in text or "\n" in text:
        codes.add("about_shape")
    if _name_found(text, set(names)):
        codes.add("about_viewer")
    if _ABOUT_ENGINE.search(text):
        codes.add("about_engine")
    if _ABOUT_PERSON.search(text):
        codes.add("about_person")
    known_years = [y for y in (year, *other_years) if isinstance(y, int)]
    if isinstance(year, int) and any(all(abs(int(y) - k) > 1 for k in known_years) for y in _YEAR.findall(text)):
        codes.add("about_year")
    return sorted(codes)


def describe(codes: list[str]) -> list[str]:
    """The codes in plain words (for the owner's view)."""
    return [CODE_WORDS.get(c, c) for c in codes]


def describe_findings(found: list[tuple[str, str]]) -> list[str]:
    """Each failure in plain words with what caused it, for the corrective retry (T7): the model can fix the
    word, not just guess at the rule."""
    seen, out = set(), []
    for code, why in found:
        if (code, why) not in seen:
            seen.add((code, why))
            out.append(f"{CODE_WORDS.get(code, code)}: “{why}”")
    return out
