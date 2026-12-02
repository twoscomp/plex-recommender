"""The facts behind a pick, for the why page and (from T5) the explainer's prompt.

`what_it_is`: the "From TMDB" section (E1.1–E1.3): TMDB's overview verbatim, the year, genres, runtime
(movie) or season count (show) and the original language by name. Read from the cache only
(`clients.tmdb.cached_details`, any age): a page view never fetches (G2).
"""

from __future__ import annotations

import logging
from typing import Any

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
