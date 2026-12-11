"""Discord views for discord-ask (plan §2.8, spec A3.4, A4, A6.2, A6.6, A6.8, A8.5).

Every reply is one Components V2 `LayoutView`: the acknowledgement, the answer, the confirm step, the results and
the fixed replies. Order of an answer (A4.5): the target line, the warnings that change how to read it (new title,
target not found, Seerr down, not personalised), the AI label, the groups, then dropped / unchecked / "+N more",
the link and request lines, and the quota line; then the select and the buttons.

All text from outside (TMDB titles and collection names, the model's notes, Seerr's display name, what the asker
typed) is escaped (`escape_markdown` + `escape_mentions`) and has its URL schemes broken, so nothing becomes a
link: the only links are Watch on Plex, built by code (A8.5). Budgets are counted after escaping: TEXT_MAX per
`TextDisplay` and TOTAL_MAX in all; notes go first, then the least relevant rows (counted in "+N more"). The select
offers only titles that are drawn. Custom ids are `ak:<ask_id>:<action>[:<arg>]`, at most 100 characters.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Iterable

import discord

from . import texts
from .answer import Answer, Row, _quota_line
from .status import Quota, season_range

TEXT_MAX = 3800
TOTAL_MAX = 3900                      # Discord counts at most 4,000 across a message's Text Displays
MAX_COMPONENTS = 40
SELECT_MAX = 25
NOTE_MAX = 120
TITLE_MAX = 90
GROUP_MAX = 80
MAX_GROUPS = 8                        # header + groups + lines + 2 action rows stay far under 40 components
LINE_MAX = 600                        # one fixed or count line
CARD_OVERVIEWS = (300, 150, 0)        # ask-discuss §2.6: card overviews shrink after the mentions are cut
PARAGRAPH_MAX = 1100                  # the label and the cleaned paragraph (≤ 1,000) together
DETAIL_MAX = 220                      # B5.1's line under a same-name row

SOURCE = {"target": "", "collection": "TMDB collection", "model": "Model's pick", "history": "From your viewing",
          "lookup": "TMDB match", "card": "", "mention": ""}
STATUS = texts.STATUS
UNKNOWN_STATUS = texts.UNKNOWN_STATUS
TOP_LINES = {texts.NEW_TITLE, texts.NEW_TITLE_TV, texts.TARGET_NOT_FOUND, texts.SEERR_DOWN,
             *texts.NOT_PERSONALISED.values()}
_COUNT_LINE = re.compile(r"^\d+ (suggestions?|titles? the model named) (couldn't be matched|couldn't be checked)")


def safe(text: str) -> str:
    """One line, escaped, with every `scheme://` broken by a zero-width space so Discord never links it."""
    s = discord.utils.escape_mentions(discord.utils.escape_markdown(" ".join(str(text).split())))
    return s.replace("://", ":\u200b//")          # whatever comes before it ("_https://", "éhttps://")


def safe_cut(text: str, n: int) -> str:
    """`safe`, at most `n` characters after escaping (the raw text is cut, so no escape is split)."""
    t = " ".join(str(text).split())
    if len(safe(t)) <= n:
        return safe(t)
    lo, hi = 0, len(t)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(safe(t[:mid].rstrip()) + "…") <= n:
            lo = mid
        else:
            hi = mid - 1
    return safe(t[:lo].rstrip()) + "…"


def _title(r: object) -> str:
    year = getattr(r, "year", None)
    return safe_cut(getattr(r, "title", "?") or "?", TITLE_MAX) + (f" ({year})" if year else "")


def _kind(media_type: str) -> str:
    return "Movie" if media_type == "movie" else "Show"


def status_text(r: Row) -> str:
    s = r.status
    if s is None:
        return UNKNOWN_STATUS
    out = f"On Plex: {season_range(s)}" if s.status == "partial" else STATUS.get(s.status, UNKNOWN_STATUS)
    if r.watch and s.status in ("available", "partial"):
        out += f" · [Watch on Plex]({r.watch})"
    return out


def cost_text(r: Row) -> str:
    seasons = r.cost[1]
    return "1 movie" if r.media_type == "movie" else f"{seasons} season{'s' if seasons != 1 else ''}"


def _left_text(r: Row, quota: Quota | None) -> str:
    """"6 seasons, 3 left this week" (A6.8)."""
    if quota is None:
        return f"{cost_text(r)}, more than you have left"
    left = quota.movie_left if r.media_type == "movie" else quota.tv_left
    days = (quota.days.get("movie" if r.media_type == "movie" else "tv") or 7)
    period = "this week" if days == 7 else f"in {days} days"
    return f"{cost_text(r)}, {left if left is not None else 0} left {period}"


def _reason(r: Row, quota: Quota | None) -> str | None:
    if r.requestable:
        return cost_text(r)
    if r.over == "too_many_seasons":
        return "too many seasons to request here; pick seasons in Seerr"
    if r.over == "over_quota":
        return _left_text(r, quota)
    return None


def row_line(r: Row, *, note: bool = True, label: bool = True, quota: Quota | None = None) -> str:
    parts = [f"**{_title(r)}**", _kind(r.media_type), status_text(r)]
    if label and SOURCE.get(r.source):
        parts.append(SOURCE[r.source])
    if r.finished_by:
        parts.append(f"finished by {r.finished_by} people here")
    why = _reason(r, quota)
    if why:
        parts.append(why)
    line = " · ".join(parts)
    if note and r.note:
        line += f"\n  “{safe_cut(r.note, NOTE_MAX)}”"
    if getattr(r, "detail", None):
        line += f"\n-# {safe_cut(r.detail, DETAIL_MAX)}"
    return line


def safe_paragraph(text: str) -> str:
    """The discuss paragraph for Discord (B3.6): paragraph breaks kept, everything escaped and unlinkable, then the
    balanced `||spoiler||` bars `clean_paragraph` left are turned back into spoiler tags."""
    paras = [discord.utils.escape_mentions(discord.utils.escape_markdown(" ".join(p.split())))
             for p in str(text).split("\n\n") if p.strip()]
    out = "\n\n".join(paras).replace("://", ":\u200b//")
    out = re.sub(r"<(?=[@#][!&]?\d)", "<\u200b", out)   # no <@id>/<#id> survives, even past clean_paragraph
    return re.sub(r"\\\|\\\|(.+?)\\\|\\\|", r"||\1||", out, flags=re.S)


def paragraph_block(text: str, n: int = PARAGRAPH_MAX) -> str:
    """The label line and the escaped paragraph, at most `n` characters after escaping. The raw text is cut (never
    an escape), and a spoiler the cut would open is dropped from its bars on, so its words never show in the clear
    (B3.4; review: budget escaped text by its escaped length)."""
    head = f"-# {texts.DISCUSS_LABEL}\n"

    def cut(raw: str) -> str:
        if raw.count("||") % 2:
            raw = raw[:raw.rfind("||")]
        return raw.rstrip(" ,;:-–—\n")

    whole = head + safe_paragraph(text)
    if len(whole) <= n:
        return whole
    t = str(text)
    lo, hi = 0, len(t)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(head + safe_paragraph(cut(t[:mid]) + "…")) <= n:
            lo = mid
        else:
            hi = mid - 1
    return head + safe_paragraph(cut(t[:lo]) + "…")


def card_text(r: Row, facts: object, quota: Quota | None, overview: int = CARD_OVERVIEWS[0]) -> str:
    """One discuss card (B4.1): the row line, TMDB's facts, the new-title warning and TMDB's overview. Every
    value is TMDB's, escaped (B4.4)."""
    f = facts
    head = [f"**{_title(r)}**", _kind(r.media_type), status_text(r)]
    why = _reason(r, quota)
    if why:
        head.append(why)
    bits = []
    if f.genres:
        bits.append(", ".join(f.genres[:3]))
    if r.media_type == "tv" and f.seasons:
        bits.append(f"{f.seasons} season{'s' if f.seasons != 1 else ''}")
    elif f.runtime:
        bits.append(f"{f.runtime} min")
    when = _date(f.title.release_date)
    if when:
        bits.append(when)
    if f.certification:
        bits.append(f.certification)
    if f.people:
        bits.append(("Directed by " if r.media_type == "movie" else "Created by ") + ", ".join(f.people[:2]))
    if f.cast:
        bits.append("With " + ", ".join(f.cast[:3]))
    lines = [" · ".join(head)]
    if bits:
        lines.append(safe_cut(" · ".join(bits), 300))
    if f.new:
        lines.append(texts.NEW_TITLE_TV if r.media_type == "tv" else texts.NEW_TITLE)
    if overview and f.overview:
        lines.append("From TMDB: " + safe_cut(f.overview, overview))
    return "\n".join(lines)


def _date(d: str | None) -> str:
    try:
        x = dt.date.fromisoformat((d or "")[:10])
    except ValueError:
        return ""
    return f"{x.day} {x:%b %Y}"


def header_text(a: Answer, today: dt.date) -> str:
    lines = []
    h = a.header
    if h is not None:
        when = _date(h.title.release_date)
        out = ""
        if when:
            out = f"out {when}" if (h.title.release_date or "")[:10] > today.isoformat() else f"released {when}"
        bits = [f"Catching up for **{_title(h.title)}**"] + ([out] if out else [])
        if h.row is not None:
            bits.append(status_text(h.row))
            why = _reason(h.row, a.quota)
            if why:
                bits.append(why)
        lines.append(" · ".join(bits))
    lines += [l for l in a.lines if l in TOP_LINES]
    if a.model_label and a.kind != "discuss":          # discuss: its own label sits on the paragraph (B3.5)
        lines.append(texts.MODEL_LABEL)
    return "\n".join(lines)


def _bottom_lines(a: Answer, more: int) -> list[str]:
    rest = [l for l in a.lines if l not in TOP_LINES and not l.startswith("+")]
    counts = [l for l in rest if _COUNT_LINE.match(l)]             # dropped / unchecked (texts.DROPPED*, UNCHECKED)
    other = [l for l in rest if l not in counts]
    quota = [l for l in other if l.startswith("Your Seerr")]
    other = [l for l in other if l not in quota]
    mid = [texts.MORE.format(n=more)] if more else []
    return counts + mid + other + [f"-# {l}" for l in quota]


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _texts(a: Answer, notes: bool, groups: list[tuple[str, list[Row]]], more: int, today: dt.date,
           overview: int = CARD_OVERVIEWS[0]) -> list[str]:
    out = []
    head = header_text(a, today)
    if head:
        out.append(_clip(head, TEXT_MAX))
    for r, facts in a.cards:                           # discuss: TMDB's cards, then the labelled paragraph
        out.append(_clip(card_text(r, facts, a.quota, overview), TEXT_MAX))
    if a.paragraph:
        out.append(paragraph_block(a.paragraph))
    label = a.kind == "recommend"          # grouped lists are labelled by their group heading (A3.4)
    for name, rows in groups:
        if rows:
            out.append("\n".join([f"**{safe_cut(name, GROUP_MAX)}**"] +
                                 [row_line(r, note=notes, label=label, quota=a.quota) for r in rows]))
    bottom = [_clip(l, LINE_MAX) for l in _bottom_lines(a, more)]
    if bottom:
        out.append(_clip("\n".join(bottom), TEXT_MAX))
    return out


def _fit(a: Answer, today: dt.date) -> tuple[list[str], list[Row]]:
    """The texts within the budgets, and the rows drawn: notes go first, then the least relevant rows (the last
    shown rows of `a.rows`, the order relevance was cut in), never the target."""
    groups = [(n, list(rows)) for n, rows in a.groups[:MAX_GROUPS]]
    more_groups = sum(len(rows) for _, rows in a.groups[MAX_GROUPS:])
    drawn = [r for _, rows in groups for r in rows]
    removable = [r for r in a.rows if r.shown and r.source != "target" and r in drawn]
    more = a.more + more_groups
    overviews = list(CARD_OVERVIEWS) if a.cards else [CARD_OVERVIEWS[0]]
    for notes in (True, False):
        while True:
            parts = _texts(a, notes, groups, more, today, overviews[0])
            if sum(map(len, parts)) <= TOTAL_MAX and all(len(p) <= TEXT_MAX for p in parts):
                return parts, [r for _, rows in groups for r in rows]
            if notes:
                break
            if not removable and len(overviews) > 1:   # discuss: mentions went first, now the card overviews
                overviews.pop(0)
                continue
            if not removable:                          # only fixed text is left: clip it to the total
                kept, total = [], 0
                for p in parts:
                    if TOTAL_MAX - total < 2:
                        break
                    p = _clip(p, min(TEXT_MAX, TOTAL_MAX - total))
                    kept.append(p)
                    total += len(p)
                return kept, [r for _, rows in groups for r in rows]
            victim = removable.pop()
            groups = [(n, [r for r in rows if r is not victim]) for n, rows in groups]
            more += 1
    raise AssertionError("unreachable")


def _option(r: Row) -> discord.SelectOption:
    value = ("m" if r.media_type == "movie" else "t") + str(r.tmdb_id)
    label = (f"{r.title} ({r.year})" if r.year else r.title)[:100] or "?"
    return discord.SelectOption(label=label, value=value, description=f"{_kind(r.media_type)} · {cost_text(r)}"[:100])


SHARE_KINDS = ("list", "recommend", "status", "request", "discuss")


def answer_view(a: Answer, ask_id: int, today: dt.date, share: bool = False) -> discord.ui.LayoutView:
    """`share`: offer Share to channel (a `/ask` answer of a shareable kind with titles, A2.2b)."""
    view = discord.ui.LayoutView(timeout=None)
    if a.text and not a.rows:
        # fixed texts are ours (help uses markdown); NOT_FOUND carries what the asker typed: escaped whole
        main = _clip(safe(a.text) if a.kind == "not_found" else a.text, TEXT_MAX)
        view.add_item(discord.ui.TextDisplay(main))
        if a.lines:
            view.add_item(discord.ui.TextDisplay(_clip("\n".join(_clip(l, LINE_MAX) for l in a.lines),
                                                       max(2, TOTAL_MAX - len(main)))))
        _buttons(view, a, ask_id)
        return view
    parts, drawn = _fit(a, today)
    if a.kind in ("recommend", "list") and not drawn and a.header is None and not any(r.shown for r in a.rows):
        parts.insert(0, texts.NOTHING)              # a suggestion answer that ended with no titles
    for p in parts:
        view.add_item(discord.ui.TextDisplay(p))
    order = ([a.header.row] if a.header is not None and a.header.row is not None else []) + \
        [r for r, _ in a.cards] + drawn
    allowed = {r.key for r in a.requestable}
    options = [_option(r) for r in order if r.key in allowed][:SELECT_MAX]   # drawn and requestable, screen order
    if options:
        view.add_item(discord.ui.ActionRow(discord.ui.Select(
            custom_id=f"ak:{ask_id}:sel", placeholder="Select titles to request", min_values=1,
            max_values=len(options), options=options)))
    _buttons(view, a, ask_id, share)
    return view


def _buttons(view: discord.ui.LayoutView, a: Answer, ask_id: int, share: bool = False) -> None:
    buttons = []
    shareable = (a.paragraph is not None and not a.used_viewing) if a.kind == "discuss" else \
        any(r.shown and r.source != "history" for r in a.rows)            # B6.4: not if it used the asker's viewing
    if share and a.kind in SHARE_KINDS and shareable:
        buttons.append(discord.ui.Button(label="Share to channel", style=discord.ButtonStyle.secondary,
                                         custom_id=f"ak:{ask_id}:share"))
    if a.retry:
        buttons.append(discord.ui.Button(label="Try again", style=discord.ButtonStyle.primary, custom_id=f"ak:{ask_id}:retry"))
    if a.wrong:
        buttons.append(discord.ui.Button(label="Wrong?", style=discord.ButtonStyle.secondary, custom_id=f"ak:{ask_id}:wrong"))
    if buttons:
        view.add_item(discord.ui.ActionRow(*buttons))


def restyle(view: discord.ui.LayoutView, custom_id: str, label: str) -> bool:
    """T21: the button `custom_id` on an answer becomes a disabled, grey `label` ("Shared ✓"): the click's own
    feedback, on the message itself instead of a new one. False when the view has no such button."""
    for item in view.walk_children():
        if isinstance(item, discord.ui.Button) and item.custom_id == custom_id:
            item.label, item.disabled, item.style = label, True, discord.ButtonStyle.secondary
            return True
    return False


SHARE_GROUPS = (("target", None), ("card", None), ("collection", "TMDB collection"), ("lookup", "TMDB matches"),
                ("model", "Model's suggestion"), ("mention", "Mentioned"))
STORED_STATUS = {**STATUS, "partial": "On Plex: some seasons"}


def share_view(sharer: str, question: str | None, rows: list[dict], *, kind: str = "list",
               as_of: str | None = None, paragraph: str | None = None) -> discord.ui.LayoutView:
    """The public copy of an answer (A2.2b), from its stored title set: who shared it, the question, the target line,
    the titles with their statuses and the AI label. Never the quota, controls, the Seerr account, rows from the
    asker's own viewing or Watch links; no notes on recommendations (the model saw the asker's viewing when it wrote
    them). Statuses are as of the answer (`as_of`), said in a footer."""
    from types import SimpleNamespace
    notes = kind != "recommend"
    shown = [SimpleNamespace(**{**r, "note": r.get("note") if notes else None})
             for r in rows if r.get("shown") and r.get("source") != "history"]
    lines = [f"**{safe_cut(sharer, 60)}** shared an answer from `/ask`:"]
    if question:
        lines.append(f"> {safe_cut(question, 300)}")
    target = [r for r in shown if r.source == "target"]
    if target:
        t = target[0]
        lines.append(f"Catching up for **{_title(t)}** · {STORED_STATUS.get(t.status, UNKNOWN_STATUS)}")
    if kind != "discuss" and any(r.source == "model" or r.note for r in shown):
        lines.append(texts.MODEL_LABEL)
    parts = ["\n".join(lines)]
    cards = [r for r in shown if r.source == "card"]
    if cards:                                          # discuss (B6.4): the card titles, then the labelled paragraph
        parts.append("\n".join(f"**{_title(r)}** · {_kind(r.media_type)} · {STORED_STATUS.get(r.status, UNKNOWN_STATUS)}"
                               for r in cards))
    if kind == "discuss" and paragraph:
        parts.append(paragraph_block(paragraph))
    for source, heading in SHARE_GROUPS[2:]:
        group = [r for r in shown if r.source == source]
        if source == "model" and kind == "list":
            group.sort(key=lambda r: (r.year is None, r.year or 0, r.tmdb_id))   # drawn in release order (A4.4)
        if not group:
            continue
        body = [f"**{heading}**"]
        for r in group:
            line = f"**{_title(r)}** · {_kind(r.media_type)} · {STORED_STATUS.get(r.status, UNKNOWN_STATUS)}"
            if r.note:
                line += f"\n  “{safe_cut(r.note, NOTE_MAX)}”"
            body.append(line)
        parts.append("\n".join(body))
    if as_of:
        parts.append(f"-# Statuses as of {as_of} (Chicago).")
    view = discord.ui.LayoutView(timeout=None)
    total = 0
    for p in parts:
        p = _clip(p, min(TEXT_MAX, TOTAL_MAX - total))
        if len(p) < 2:
            break
        view.add_item(discord.ui.TextDisplay(p))
        total += len(p)
    return view


def text_view(text: str, ask_id: int | None = None, retry: bool = False) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.TextDisplay(text[:TEXT_MAX]))
    if retry and ask_id is not None:
        view.add_item(discord.ui.ActionRow(discord.ui.Button(
            label="Try again", style=discord.ButtonStyle.primary, custom_id=f"ak:{ask_id}:retry")))
    return view


def ack_view() -> discord.ui.LayoutView:
    return text_view(f"🎬 {texts.ack_text()}")      # fun lines only (owner, 2026-12-04): answers come fast


# --- confirm and results (A6.2, A6.6, A6.8) -------------------------------------------------------------------


def confirm_view(ask_id: int, confirm_id: int, rows: list[Row], seerr_name: str | None,
                 quota: Quota | None) -> discord.ui.LayoutView:
    """No quota (unreadable) means no Confirm: fail closed (A6.8)."""
    name = safe_cut(seerr_name, 80) if (seerr_name or "").strip() else "your Seerr account"
    lines = [f"Request as **{name}**:"]
    lines += [f"• {_title(r)} · {_kind(r.media_type)} · {cost_text(r)}" for r in rows]
    can_confirm = False
    if quota is None:
        lines.append(texts.QUOTA_DOWN)
    else:
        lines.append(_quota_line(quota))
        over = quota.over_by(sum(r.cost[0] for r in rows), sum(r.cost[1] for r in rows))
        if any(over):
            what = [f"{n} {w}{'s' if n != 1 else ''}" for n, w in zip(over, ("movie", "season")) if n]
            lines.append(f"That's {' and '.join(what)} more than you have left. Remove some titles.")
        else:
            lines.append(f"**{texts.CONFIRM_WARNING}**")
            can_confirm = True
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.TextDisplay("\n".join(lines)[:TEXT_MAX]))
    buttons = [discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary, custom_id=f"ak:{ask_id}:no:{confirm_id}")]
    if can_confirm:
        buttons.insert(0, discord.ui.Button(label="Confirm", style=discord.ButtonStyle.success,
                                            custom_id=f"ak:{ask_id}:ok:{confirm_id}"))
    view.add_item(discord.ui.ActionRow(*buttons))
    return view


_UNCONFIRMED = "Couldn't confirm with Seerr; check Seerr before trying again"
RESULT = {
    ("filed_approved", None): "Requested: on its way",
    ("filed_pending", None): "Requested: waiting for approval",
    ("skipped", "nothing_left"): "Skipped: nothing left to request",
    ("skipped", "already_requested"): "Skipped: already requested",
    ("skipped", "already_here"): "Skipped: already on Plex or requested by now",
    ("skipped", "unchecked"): "Skipped: couldn't check it in Seerr just now",
    ("refused", "quota"): "Not requested: quota reached",
    ("refused", "permission"): "Not requested: your Seerr account can't request this",
    ("refused", "blocked"): "Not requested: blocked in Seerr",
    ("refused", "refused"): "Not requested: refused by Seerr",
    ("failed", "user_unusable"): "Couldn't request: your Seerr account couldn't be used. The owner has been told.",
    ("failed", "wrong_user"): "Couldn't confirm whose account it was requested as. The owner has been told; "
                              "don't request it again.",
    ("failed", "unreachable"): "Failed: try again later",
    ("failed", "server_error"): "Failed: try again later",
    ("failed", "rejected"): "Failed: try again later",
    ("failed", "db"): "Failed: try again later",
    ("unknown", "timeout"): _UNCONFIRMED,
    ("unknown", "unreadable"): _UNCONFIRMED,
}


def result_line(row: Row, outcome: str, reason: str | None) -> str:
    """`row` is the row as re-checked at Confirm (its seasons are what was sent). An unexpected outcome reads as
    "couldn't confirm", never as a failure to retry (that could file twice)."""
    text = RESULT.get((outcome, reason)) or RESULT.get((outcome, None))
    if text is None:
        text = {"refused": "Not requested: refused by Seerr", "skipped": "Skipped"}.get(outcome, _UNCONFIRMED)
    if outcome == "filed_approved" and row.media_type == "tv":
        n = row.cost[1]
        text = f"Requested ({n} season{'s' if n != 1 else ''}): on its way"
    return f"• {_title(row)}: {text}"


def results_view(results: Iterable[tuple[Row, str, str | None]], quota_after: Quota | None) -> discord.ui.LayoutView:
    lines = [result_line(r, o, why) for r, o, why in results]
    if quota_after is not None:
        lines.append(_quota_line(quota_after))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.TextDisplay("\n".join(lines)[:TEXT_MAX] or "Nothing was requested."))
    return view


def component_count(view: discord.ui.LayoutView) -> int:
    return sum(1 for _ in view.walk_children())
