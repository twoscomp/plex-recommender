"""T18: the digest renderer, layout A (plan §2.6; M6.2, M6.4–M6.6, M6.11, M6.12)."""

import datetime as dt

import discord

from recommender.console.bot import DigestSelect
from recommender.feedback.digest_render import (DigestContent, DigestPick, build_digest, counts_text, plex_url,
                                                text_length)

MON = dt.date(2026, 12, 7)
CLOSE = dt.date(2026, 12, 21)
MACHINE = "a" * 40


def pick(rec_id, lane, score, title=None, **kw):
    return DigestPick(rec_id=rec_id, lane=lane, title=title or f"Title {rec_id}", year=2024, score=score,
                      reason=kw.pop("reason", f"Because Sam finished Seed {rec_id}"), **kw)


def week(n_extra=0, **kw):
    picks = [pick(1, "movie", .5), pick(2, "movie", .7), pick(3, "movie", .6), pick(4, "tv", .4), pick(5, "tv", .9),
             pick(6, "anime_movie", .3), pick(7, "anime_tv", .35)]
    picks += [pick(100 + i, "movie", .1 - i / 100) for i in range(n_extra)]
    return DigestContent(digest_id=12, run_date=MON, scheduled=True, picks=picks, closes_on=CLOSE, **kw)


def texts(view):
    return [i.content for i in view.walk_children() if isinstance(i, discord.ui.TextDisplay)]


def selects(view):
    return [i for i in view.walk_children() if isinstance(i, DigestSelect)]


def test_group_order_and_header_footer():
    v = build_digest(week())
    t = texts(v)
    assert t[0] == "**twosclub picks** · week of Mon 7 Dec · 7 new titles"
    headings = [x.split("\n")[0] for x in t[1:-1] if x.startswith("### ")]
    assert headings == ["### Movies", "### TV", "### Anime", "### Anime Movies"]   # fixed order, each once
    order = [s.item.custom_id for s in selects(v)]
    assert order == [f"dg:12:{r}" for r in (2, 3, 1, 5, 4, 7, 6)]                  # score order within groups
    footer = t[-1].split("\n")
    assert len(footer) <= 2 and "Mon 21 Dec" in t[-1]
    manual = build_digest(DigestContent(digest_id=1, run_date=dt.date(2026, 12, 10), scheduled=False,
                                        picks=[pick(1, "tv", .5)], closes_on=CLOSE))
    assert texts(manual)[0] == "**twosclub picks** · Thu 10 Dec · 1 new title"
    assert [x.split("\n")[0] for x in texts(manual)[1:-1]] == ["### TV"]           # empty groups omitted


def test_each_pick_at_most_3_lines_plus_heading():
    for x in texts(build_digest(week()))[1:-1]:
        lines = [ln for ln in x.split("\n") if not ln.startswith("### ")]
        assert 2 <= len(lines) <= 3


def test_top8_by_score_plus_more():
    v = build_digest(week(n_extra=4))                              # 11 picks
    assert len(selects(v)) == 8
    shown = {int(s.item.custom_id.split(":")[2]) for s in selects(v)}
    assert shown == {1, 2, 3, 4, 5, 6, 7, 100}                     # the 8 highest scores
    assert "+3 more in The twosclub Collection on Plex" in texts(v)
    assert texts(v)[0].endswith("11 new titles")
    assert not any("more in" in x for x in texts(build_digest(week())))


def test_counts_zero_omitted_no_names():
    assert counts_text({"seen": 2, "want": 3, "not_for_me": 1}) == "seen 2 · want 3 · not for me 1"
    assert counts_text({"seen": 0, "want": 1}) == "want 1"
    assert counts_text({}) == ""
    p = pick(1, "movie", .5, counts={"seen": 2, "not_for_me": 0})
    line = [x for x in texts(build_digest(DigestContent(1, MON, True, [p], CLOSE)))[1].split("\n")][-1]
    assert line == "On its way · seen 2"
    nobody = texts(build_digest(DigestContent(1, MON, True, [pick(2, "movie", .5)], CLOSE)))[1].split("\n")[-1]
    assert nobody == "On its way"


def test_status_lines_and_never_a_broken_link():
    good = pick(1, "movie", .5, status="playable", plex=(MACHINE, "4242"))
    bad = pick(2, "movie", .4, status="playable", plex=("not-hex", "4242"))
    gone = pick(3, "movie", .3, status="not_coming")
    t = texts(build_digest(DigestContent(1, MON, True, [good, bad, gone], CLOSE)))
    assert t[1].endswith(f"[Watch on Plex]({plex_url((MACHINE, '4242'))})")
    assert "%2Flibrary%2Fmetadata%2F4242" in t[1]
    assert t[2].endswith("On its way") and "Watch on Plex" not in t[2]          # malformed IDs: no link
    assert t[3].endswith("Not coming after all")
    assert plex_url((MACHINE, "12; DROP")) is None and plex_url(None) is None


def test_reason_truncated_80():
    p = pick(1, "movie", .5, reason="Because " + "x" * 200, title="T" * 150)
    body = texts(build_digest(DigestContent(1, MON, True, [p], CLOSE)))[1].split("\n")
    assert len(body[2]) <= 80 and body[2].endswith("…")
    assert body[1].startswith("**" + "T" * 89 + "…**")             # title cut at 90


def test_mentions_escaped_allowed_none():
    evil = pick(1, "movie", .5, title="@everyone **bold** <@123456789012345678>",
                reason="Because @here and <@&123456789012345678> finished `x`")
    t = texts(build_digest(DigestContent(1, MON, True, [evil], CLOSE)))[1]
    assert "@everyone" not in t and "@here" not in t                # zero-width break after @
    assert "<@123456789012345678>" not in t and "<@&123456789012345678>" not in t
    assert "\\*\\*bold\\*\\*" in t and "\\`x\\`" in t               # markdown escaped, so it can't restyle the post
    from recommender.console.bot import ConsoleBot, BotState
    assert ConsoleBot(BotState(enabled=False)).allowed_mentions.to_dict() == discord.AllowedMentions.none().to_dict()


def test_closed_variant_no_controls():
    v = build_digest(week(closed=True))
    assert selects(v) == [] and not [i for i in v.walk_children() if isinstance(i, discord.ui.ActionRow)]
    assert texts(v)[-1] == "-# Responses closed Mon 21 Dec"
    assert len(texts(v)) == 1 + 7 + 1                               # counts and statuses still shown


def test_select_options_and_custom_ids():
    s = selects(build_digest(week()))[0]
    assert [(o.label, o.value) for o in s.item.options] == [("Seen it", "seen"), ("Want it", "want"),
                                                            ("Not for me", "not_for_me")]
    assert s.item.placeholder == "Your take…" and len(s.item.custom_id) <= 100


def test_worst_case_8_picks_within_40_components_4000_chars():
    reason = "Because Alexandrina, Bartholomew and 9 others finished The Longest Seed Title Ever"[:80]
    lanes = ["movie", "movie", "movie", "tv", "tv", "anime_tv", "anime_movie", "anime_movie"]
    picks = [DigestPick(rec_id=10 ** 9 + i, lane=lanes[i], title="W" * 200, year=2026, score=1 - i / 10,
                        reason=reason + "x" * 50, status="playable", plex=(MACHINE, "9" * 12),
                        counts={"seen": 99, "want": 99, "not_for_me": 99}) for i in range(8)]
    picks += [DigestPick(rec_id=i, lane="movie", title="extra", year=None, score=0, reason="") for i in range(30)]
    v = build_digest(DigestContent(digest_id=10 ** 9, run_date=MON, scheduled=True, picks=picks, closes_on=CLOSE))
    assert v.total_children_count <= 40, v.total_children_count     # discord.py's own count (raises above 40)
    assert text_length(v) <= 4000, text_length(v)
    assert len(selects(v)) == 8
    assert all(len(s.item.custom_id) <= 100 for s in selects(v))


# ---- first-pass additions (tester) ----

def body(p, **kw):
    return texts(build_digest(DigestContent(1, MON, True, [p], CLOSE, **kw)))[1]


def test_newlines_in_title_or_reason_keep_three_lines():
    p = pick(1, "movie", .5, title="Line one\nline two\n### Injected", reason="Because\nSam\n\nfinished X")
    lines = [ln for ln in body(p).split("\n") if not ln.startswith("### Movies")]
    assert len(lines) <= 3, lines


def test_heading_or_quote_injection_from_text_is_neutralised():
    p = pick(1, "movie", .5, title="# Big", reason="# Because Sam finished X")
    lines = body(p).split("\n")
    assert not any(ln.startswith("#") and not ln.startswith("### Movies") for ln in lines[1:]), lines


def test_unknown_lane_still_shown_last_with_other_heading():
    v = build_digest(DigestContent(1, MON, True, [pick(1, "movie", .5), pick(2, "podcast", .9)], CLOSE))
    assert [s.item.custom_id for s in selects(v)] == ["dg:1:1", "dg:1:2"]
    assert "### Other" in texts(v)[2]


def test_year_missing_has_no_parens():
    p = DigestPick(rec_id=1, lane="movie", title="Untitled", year=None, score=.5, reason="r")
    assert "(None)" not in body(p) and "()" not in body(p) and "**Untitled**\n" in body(p)


def test_more_line_boundaries_8_and_9():
    for n, more in ((8, False), (9, True)):
        picks = [pick(i, "movie", 1 - i / 100) for i in range(n)]
        v = build_digest(DigestContent(1, MON, True, picks, CLOSE))
        assert len(selects(v)) == 8
        assert any(x.startswith("+1 more") for x in texts(v)) is more


def test_score_ties_deterministic_by_rec_id():
    picks = [pick(i, "movie", .5) for i in (9, 3, 7, 1, 8, 2, 6, 5, 4, 10)]
    ids = [s.item.custom_id for s in selects(build_digest(DigestContent(1, MON, True, picks, CLOSE)))]
    assert ids == [f"dg:1:{i}" for i in range(1, 9)]


def test_closed_variant_with_more_line_and_no_controls():
    v = build_digest(week(n_extra=4, closed=True))
    assert selects(v) == [] and any(x.startswith("+3 more") for x in texts(v))
    assert texts(v)[-1].startswith("-# Responses closed")


def test_dates_at_month_and_year_boundary():
    c = DigestContent(1, dt.date(2026, 12, 28), True, [pick(1, "movie", .5)], dt.date(2027, 1, 11))
    t = texts(build_digest(c))
    assert "week of Mon 28 Dec" in t[0] and "Mon 11 Jan" in t[-1]
    closed = DigestContent(1, dt.date(2026, 12, 28), True, [pick(1, "movie", .5)], dt.date(2027, 1, 11), closed=True)
    assert texts(build_digest(closed))[-1] == "-# Responses closed Mon 11 Jan"


def test_zero_picks_renders_header_and_footer():
    t = texts(build_digest(DigestContent(1, MON, True, [], CLOSE)))
    assert t[0].endswith("0 new titles") and len(t) == 2


def test_worst_case_with_markdown_heavy_text_still_in_limits():
    """Escaping can double characters; the 4,000 budget must hold for adversarial titles and reasons."""
    picks = [DigestPick(rec_id=10 ** 9 + i, lane=["movie", "tv", "anime_tv", "anime_movie"][i % 4], title="*" * 200,
                        year=2026, score=1 - i / 10, reason="*" * 200, status="playable", plex=(MACHINE, "9" * 12),
                        counts={"seen": 99, "want": 99, "not_for_me": 99}) for i in range(8)]
    v = build_digest(DigestContent(10 ** 9, MON, True, picks, CLOSE))
    assert text_length(v) <= 4000, text_length(v)



# --- T18 review fixes -----------------------------------------------------------------------------
def test_serialized_payload_through_the_library():
    """What discord.py actually sends: TD (10) and ActionRow (1) top level, each row one select (3)."""
    v = build_digest(week())
    comps = v.to_components()
    assert [c["type"] for c in comps] == [10] + [10, 1] * 7 + [10]
    for row in [c for c in comps if c["type"] == 1]:
        (sel,) = row["components"]
        assert sel["type"] == 3 and sel["custom_id"].startswith("dg:12:") and sel["placeholder"] == "Your take…"
        assert [o["value"] for o in sel["options"]] == ["seen", "want", "not_for_me"]
    closed = build_digest(week(closed=True)).to_components()
    assert {c["type"] for c in closed} == {10}


def test_reason_starting_with_a_number_isnt_a_list():
    t = texts(build_digest(DigestContent(1, MON, True, [pick(1, "movie", .5, reason="1. Great pick\n2. Also")], CLOSE)))
    reason = t[1].split("\n")[2]
    assert reason.startswith("1\\. Great pick 2. Also")


def test_footer_promises_counts_not_names():
    f = texts(build_digest(week()))[-1]
    assert "counts, not names" in f and "Only you see" not in f and len(f.split("\n")) == 2


def test_over_limit_text_is_refused_not_sent(monkeypatch):
    import pytest

    from recommender.feedback import digest_render
    monkeypatch.setattr(digest_render, "MAX_TEXT", 100)
    with pytest.raises(ValueError, match="limit 100"):
        build_digest(week())
