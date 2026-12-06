"""The weekly digest post, layout A (plan §2.6; M6.4–M6.6, M6.8, M6.11, M6.12): pure rendering.

One Components V2 message: a header line; per pick (at most 8, highest score first within a fixed
library order) one Text Display of at most 3 lines (title (year), the reason, the status and counts)
followed by its "Your take…" select; a "+N more" line when the run added more than 8; a footer of
at most 2 lines. The library heading sits inside the first pick's Text Display of its group, so the
worst case is 1 + 8 × 3 + 1 + 1 = 27 components (limit 40) and about 3,300 characters (limit 4,000).
No posters (the plan's decision: they're what gives way). The closed variant has no controls.

All text from titles and reasons is escaped (markdown and mentions); the client and every send also
use `allowed_mentions=none`. Counts never carry names (M6.11).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

import discord

from ..console.bot import DigestChangeButton, DigestSelect

MAX_PICKS = 8
MAX_TEXT = 4000
TITLE_MAX = 90
REASON_MAX = 80
GROUPS = (("movie", "Movies"), ("tv", "TV"), ("anime_tv", "Anime"), ("anime_movie", "Anime Movies"))
ANSWERS = (("seen", "Seen it", "seen"), ("want", "Want it", "want"), ("not_for_me", "Not for me", "not for me"))
STATUS_TEXT = {"on_its_way": "On its way", "not_coming": "Not coming after all",
               "removed": "No longer on Plex"}          # removed: was playable, now gone (never a broken link)
_MACHINE = re.compile(r"[0-9a-f]{40}\Z")
_RATING_KEY = re.compile(r"[0-9]{1,12}\Z")


@dataclass
class DigestPick:
    rec_id: int
    lane: str
    title: str
    year: int | None
    score: float
    reason: str                                   # the display reason (reasons.py), plain text
    status: str = "on_its_way"                    # on_its_way | playable | not_coming | removed
    plex: tuple[str, str] | None = None           # (machineIdentifier, ratingKey) once playable
    counts: dict[str, int] = field(default_factory=dict)
    resurfaced: bool = False                      # resurface R5: already on Plex, its own last group


@dataclass
class DigestContent:
    digest_id: int
    run_date: dt.date
    scheduled: bool                               # "week of Mon 7 Dec"; a manual run uses its own date
    picks: list[DigestPick]                       # every pick the run added
    closes_on: dt.date
    closed: bool = False


def one_line(text: str) -> str:
    """Collapse every run of whitespace (newlines included) to one space: a pick keeps its 3 lines."""
    return " ".join(str(text).split())


def safe(text: str) -> str:
    return discord.utils.escape_mentions(discord.utils.escape_markdown(text))


def escaped_len(text: str) -> int:
    """The length `text` will have on the post (reasons are budgeted with this, so they're cut once)."""
    return len(safe(one_line(text)))


def safe_cut(text: str, n: int) -> str:
    """`text` on one line, escaped, and at most `n` characters *after* escaping (escapes can double
    markdown-heavy text). The raw text is cut before escaping, so an escape is never split."""
    t = one_line(text)
    if len(safe(t)) <= n:
        return safe(t)
    lo, hi = 0, len(t)                            # the longest raw prefix whose escaped form + "…" fits
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(safe(t[:mid].rstrip()) + "…") <= n:
            lo = mid
        else:
            hi = mid - 1
    return safe(t[:lo].rstrip()) + "…"


def _no_list(line: str) -> str:
    """escape_markdown leaves "1. " at a line start, which Discord renders as a list: escape the dot."""
    return re.sub(r"\A(\d+)\.(?=\s)", r"\1\\.", line)


def _day(d: dt.date) -> str:
    return f"{d:%a} {d.day} {d:%b}"


def plex_url(plex: tuple[str, str] | None) -> str | None:
    """The Watch on Plex link, or None when the IDs aren't well formed (never a broken link)."""
    if not plex:
        return None
    machine, key = plex
    if not (isinstance(machine, str) and _MACHINE.match(machine) and isinstance(key, str) and _RATING_KEY.match(key)):
        return None
    return f"https://app.plex.tv/desktop/#!/server/{machine}/details?key=%2Flibrary%2Fmetadata%2F{key}"


def counts_text(counts: dict[str, int]) -> str:
    """'seen 2 · want 3 · not for me 1', zeros omitted; '' when nobody answered. Never names."""
    return " · ".join(f"{label} {counts[k]}" for k, _, label in ANSWERS if counts.get(k, 0) > 0)


def status_line(p: DigestPick) -> str:
    url = plex_url(p.plex) if p.status == "playable" else None
    if url:
        status = f"[Watch on Plex]({url})"
    elif p.resurfaced and p.status == "playable":
        status = "On Plex"                        # R5.4: never "On its way" for a title that's already there
    else:
        status = STATUS_TEXT.get(p.status, STATUS_TEXT["on_its_way"])
    c = counts_text(p.counts)
    return f"{status} · {c}" if c else status


ALREADY = "Already on Plex"
LIBRARY = dict(GROUPS)


def shown_picks(picks: list[DigestPick]) -> tuple[list[tuple[str, DigestPick]], int]:
    """([(group heading or '', pick)], hidden count): every resurfaced title (at most 2) in a last group,
    "Already on Plex" (R5.3); the new picks fill the rest of the 8 by score, grouped in library order,
    highest score first within a group; the heading is on the first pick of each group."""
    again = sorted((p for p in picks if p.resurfaced), key=lambda p: (-p.score, p.rec_id))[:MAX_PICKS]
    new = [p for p in picks if not p.resurfaced]
    top = sorted(new, key=lambda p: (-p.score, p.rec_id))[:MAX_PICKS - len(again)]
    out: list[tuple[str, DigestPick]] = []
    for lane, heading in GROUPS:
        group = [p for p in top if p.lane == lane]
        for i, p in enumerate(group):
            out.append((heading if i == 0 else "", p))
    others = [p for p in top if p.lane not in dict(GROUPS)]       # an unknown lane still shows, last
    out += [("Other" if i == 0 else "", p) for i, p in enumerate(others)]
    out += [(ALREADY if i == 0 else "", p) for i, p in enumerate(again)]
    return out, len(picks) - len(top) - len(again)


def pick_text(heading: str, p: DigestPick) -> str:
    title = f"**{safe_cut(p.title or '?', TITLE_MAX) or '?'}**" + (f" ({p.year})" if p.year else "") + (
        f" · {LIBRARY.get(p.lane, 'Plex')}" if p.resurfaced else "")
    lines = ([f"### {heading}"] if heading else []) + [title]
    reason = _no_list(safe_cut(p.reason, REASON_MAX)) if one_line(p.reason) else ""
    if reason:
        lines.append(reason)
    lines.append(status_line(p))
    return "\n".join(lines)


def header_text(c: DigestContent) -> str:
    when = f"week of {_day(c.run_date)}" if c.scheduled else _day(c.run_date)
    n = sum(not p.resurfaced for p in c.picks)
    again = sum(p.resurfaced for p in c.picks)
    return f"**twosclub picks** · {when} · {n} new title{'s' if n != 1 else ''}" + (
        f" · {again} already on Plex" if again else "")


def footer_text(c: DigestContent) -> str:
    if c.closed:
        return f"-# Responses closed {_day(c.closes_on)}"
    return ("-# Pick **Your take…** under a title: seen it, want it, or not for me.\n"
            f"-# You can change it until {_day(c.closes_on)}. The post shows counts, not names.")


def select_options() -> list[discord.SelectOption]:
    return [discord.SelectOption(label=label, value=key) for key, label, _ in ANSWERS]


def build_digest(c: DigestContent) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.TextDisplay(header_text(c)))
    rows, hidden = shown_picks(c.picks)
    for heading, p in rows:
        view.add_item(discord.ui.TextDisplay(pick_text(heading, p)))
        if not c.closed:
            view.add_item(discord.ui.ActionRow(
                DigestSelect(f"{c.digest_id}:{p.rec_id}", options=select_options(), placeholder="Your take…")))
    if hidden > 0:
        view.add_item(discord.ui.TextDisplay(f"+{hidden} more in The twosclub Collection on Plex"))
    view.add_item(discord.ui.TextDisplay(footer_text(c)))
    # discord.py counts components (raises above 40) but only reports text length: check it here,
    # since an over-limit post would be refused. The per-field budgets keep it far below (≈3,300).
    if view.content_length() > MAX_TEXT:
        raise ValueError(f"digest text is {view.content_length()} characters (limit {MAX_TEXT})")
    return view


def text_length(view: discord.ui.LayoutView) -> int:
    """Characters across all Text Displays (Discord's 4,000 limit counts these)."""
    return view.content_length()


# --- the private confirmation (M6.10) --------------------------------------------------------------
ANSWER_LABEL = {key: label for key, label, _ in ANSWERS}
UNLINKED_NOTE = ("-# Your answer is counted anonymously: this Discord account isn't linked to a Plex account. "
                 "To link it, save your Discord ID in Seerr (your profile, Settings, Notifications, Discord), "
                 "or ask the server owner.")


def confirmation_text(title: str, answer: str, closes_on: dt.date, *, linked: bool) -> str:
    """Only the responder sees this: the title, their answer, until when it can change. Never who
    else answered or how (M6.10)."""
    lines = [f"**{safe_cut(title or '?', TITLE_MAX)}** · your answer: **{ANSWER_LABEL.get(answer, answer)}**",
             f"You can change it until {_day(closes_on)}."]
    if not linked:
        lines.append(UNLINKED_NOTE)
    return "\n".join(lines)


def build_confirmation(digest_id: int, rec_id: int, title: str, answer: str, closes_on: dt.date, *,
                       linked: bool) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.TextDisplay(confirmation_text(title, answer, closes_on, linked=linked)))
    view.add_item(discord.ui.ActionRow(*[
        DigestChangeButton(f"{digest_id}:{rec_id}:{key}", label=label,
                           style=discord.ButtonStyle.primary if key == answer else discord.ButtonStyle.secondary)
        for key, label, _ in ANSWERS]))
    return view


def closed_text(closes_on: dt.date) -> str:
    return f"Responses for this digest closed on {_day(closes_on)}, so that answer wasn't saved."
