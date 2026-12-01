"""Display reasons with viewer names (M6.6, owner answers 8 and S-Q4): one short line per pick.

"Because Sam, Priya and 4 others finished Knives Out" names the viewers who **finished** the pick's
top seed (by weight, as the engine's own reason uses). Finishing only ever comes from plays; other
engagement can be a partial watch or just a Seerr request (lineage doesn't say which), so nobody is
ever named as having "watched" something. When the top seed has no finishers, or the pick has no
lineage, the engine's stored reason is used (it gives counts, not names). Used by the digest, the
Plex summaries and the console; the engine's stored `reason` is never changed. Text here is plain;
`measure` lets a caller budget by the length the text will have once escaped (the digest does).
"""

from __future__ import annotations

ELLIPSIS = "…"


def names_phrase(names: list[str], shown: int = 2) -> str:
    """'Sam', 'Sam and Priya', 'Sam, Priya and Kai', 'Sam, Priya and 4 others' ('' for no names)."""
    names = [" ".join(str(n).split()) for n in names if n and str(n).strip()]
    if not names:
        return ""
    if len(names) <= shown + 1:                 # "and 1 other" reads worse than the name itself
        return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return ", ".join(names[:shown]) + f" and {len(names) - shown} others"


def _shorten(text: str, max_len: int, measure=len) -> str:
    """At most `max_len` by `measure`, ending on a word when that loses little, with "…"."""
    if measure(text) <= max_len:
        return text
    lo, hi = 0, len(text)                         # the longest prefix that fits with the ellipsis
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if measure(text[:mid].rstrip() + ELLIPSIS) <= max_len:
            lo = mid
        else:
            hi = mid - 1
    cut = text[:lo].rstrip()
    space = cut.rfind(" ")
    if space >= lo // 2:
        cut = cut[:space].rstrip(" ,")
    return cut + ELLIPSIS


def _clean(text) -> str:
    return " ".join(str(text or "").split())


def _top_seed(seeds) -> tuple[str, list[str]] | None:
    """(title, finisher names) of the pick's top seed by weight, or None if it has no finishers or
    no real title (explain shows "seed <id>" when the seed row is missing)."""
    if not isinstance(seeds, list):
        return None
    ranked = sorted((s for s in seeds if isinstance(s, dict)), key=lambda s: -(s.get("weight") or 0))
    if not ranked:
        return None
    top = ranked[0]
    title = _clean(top.get("title"))
    if not title or title == f"seed {top.get('tmdb_id')}":
        return None
    names = [_clean(n) for n in (top.get("finished_by") or []) if _clean(n)]
    return (title, names) if names else None


def display_reason(seeds, stored: str | None, *, max_len: int = 80, measure=len) -> str:
    """The reason line for a pick, on one line and at most `max_len` by `measure`. `seeds` is
    explain's `seeds` (a list, or a gap message string); `stored` is the engine's reason, the fallback."""
    fits = lambda t: measure(t) <= max_len
    top = _top_seed(seeds)
    if top is None:
        return _shorten(_clean(stored), max_len, measure)
    title, names = top
    # most detail first, then fewer names, then a shortened title, so the line always fits
    for shown in (2, 1, 0):
        who = names_phrase(names, shown) if shown else (names[0] if len(names) == 1 else f"{len(names)} people")
        text = f"Because {who} finished {title}"
        if fits(text):
            return text
    who = names[0] if len(names) == 1 else f"{len(names)} people"
    head = f"Because {who} finished "
    if measure(head) + 8 <= max_len:
        return head + _shorten(title, max_len - measure(head), measure)
    return _shorten(f"{head}{title}", max_len, measure)      # an extreme name: shorten the whole line


def pick_reason(db, rec_id: int, *, max_len: int = 80, measure=len) -> str:
    """The display reason for a recommendation, from its lineage (explain) or its stored reason."""
    from .explain import explain
    d = explain(db, rec_id=rec_id)
    stored = d["reason"] if not str(d["reason"]).startswith(("no reason", "not recorded")) else None
    return display_reason(d["seeds"], stored, max_len=max_len, measure=measure)
