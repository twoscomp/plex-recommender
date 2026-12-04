"""discord-ask T9: Discord rendering (plan §2.8, spec A3.4, A4, A6.2, A6.6, A8.5). Real discord.py objects. No network."""

import datetime as dt
import re

import discord
import pytest

from recommender.ask import render as R
from recommender.ask import texts
from recommender.ask.answer import Answer, Header, Row
from recommender.ask.resolve import Title
from recommender.ask.status import Quota, TitleStatus

TODAY = dt.date(2026, 12, 9)
MACHINE = "c" * 40


def row(tid, title, year, src="collection", status="not_here", mt="movie", note=None, seasons=(), requestable=False,
        watch=None, over=None, rel=None):
    st = None if status is None else TitleStatus(status, seasons=tuple(seasons), media_type=mt, rating_key="5")
    return Row(mt, tid, title, year, rel or (f"{year}-01-01" if year else None), src, note, st, watch=watch,
               requestable=requestable, over=over, shown=True)


def mockup_answer():
    target = row(1003596, "Avengers: Doomsday", 2026, "target", rel="2026-12-16", requestable=True)
    coll = [row(24428, "The Avengers", 2012, status="available", watch=f"https://app.plex.tv/desktop/#!/server/{MACHINE}/details?key=%2Flibrary%2Fmetadata%2F5"),
            row(99861, "Avengers: Age of Ultron", 2015, status="available"),
            row(299536, "Avengers: Infinity War", 2018, status="approved"),
            row(299534, "Avengers: Endgame", 2019, requestable=True)]
    model = [row(617126, "The Fantastic Four: First Steps", 2025, "model",
                 note="introduces the Fantastic Four before they join the Avengers", requestable=True),
             row(986056, "Thunderbolts*", 2025, "model", status="available", note="sets up the newest team in the lineup")]
    a = Answer("list", header=Header(Title("movie", 1003596, "Avengers: Doomsday", 2026, "2026-12-16"), "Post Production",
                                     True, row=target),
               groups=[("TMDB collection: The Avengers Collection", coll), ("Model's suggestion", model)],
               rows=[target] + coll + model, dropped=["Made Up"], controls=True, model_label=True,
               lines=[texts.NEW_TITLE, texts.DROPPED[1], "Your Seerr quota: 5 of 7 movies and 3 of 7 seasons left in the last 7 days."])
    return a


def texts_of(view):
    return [c.content for c in view.walk_children() if isinstance(c, discord.ui.TextDisplay)]


def selects_of(view):
    return [c for c in view.walk_children() if isinstance(c, discord.ui.Select)]


def buttons_of(view):
    return [c for c in view.walk_children() if isinstance(c, discord.ui.Button)]


def test_mockup_shape():
    v = R.answer_view(mockup_answer(), 42, TODAY)
    t = "\n".join(texts_of(v))
    assert t.startswith("Catching up for **Avengers: Doomsday (2026)** · out 16 Dec 2026 · Not on Plex · 1 movie")
    assert texts.MODEL_LABEL in t and texts.NEW_TITLE in t
    assert "**TMDB collection: The Avengers Collection**" in t and "**Model's suggestion**" in t
    assert "**The Avengers (2012)** · Movie · On Plex · [Watch on Plex](" in t
    assert "Requested: on its way" in t
    assert "“introduces the Fantastic Four before they join the Avengers”" in t
    assert "Made Up" not in t and texts.DROPPED[1] in t
    sel = selects_of(v)[0]
    assert {o.value for o in sel.options} == {"m1003596", "m299534", "m617126"} and sel.custom_id == "ak:42:sel"
    assert [b.label for b in buttons_of(v)] == ["Wrong?"]


def test_layout_fits_discord_limits():
    many = [row(i, "Long " * 30 + "*_@" * 20, 2000 + i % 20, "model", note="note " * 40, requestable=True)
            for i in range(1, 40)]
    a = Answer("recommend", groups=[("Model's suggestion", many)], rows=many, controls=True, model_label=True,
               lines=["x" * 300])
    v = R.answer_view(a, 123456789, TODAY)
    assert R.component_count(v) <= R.MAX_COMPONENTS
    parts = texts_of(v)
    assert all(len(p) <= R.TEXT_MAX for p in parts) and sum(map(len, parts)) <= R.TOTAL_MAX
    sel = selects_of(v)
    assert not sel or len(sel[0].options) <= R.SELECT_MAX
    for c in v.walk_children():
        cid = getattr(c, "custom_id", None)
        assert cid is None or len(cid) <= 100


def test_label_whenever_model_titles():
    a = mockup_answer()
    assert texts.MODEL_LABEL in "\n".join(texts_of(R.answer_view(a, 1, TODAY)))
    a.model_label = False
    assert texts.MODEL_LABEL not in "\n".join(texts_of(R.answer_view(a, 1, TODAY)))


def test_source_label_per_row():
    t = "\n".join(texts_of(R.answer_view(mockup_answer(), 1, TODAY)))
    assert "Infinity War (2018)** · Movie · Requested: on its way\n" in t     # a list: the group heading labels it
    rec = mockup_answer()
    rec.kind = "recommend"
    t2 = "\n".join(texts_of(R.answer_view(rec, 1, TODAY)))
    assert "Thunderbolts\\* (2025)** · Movie · On Plex · Model's pick" in t2   # mixed sources: per-row labels
    h = row(5, "Quiet Orbit", 2017, "history", status="available")
    assert "From your viewing" in R.row_line(h)


def test_plus_n_more():
    a = mockup_answer()
    a.more = 3
    a.lines.append(texts.MORE.format(n=3))
    t = "\n".join(texts_of(R.answer_view(a, 1, TODAY)))
    assert t.count("+3 more") == 1


def test_mentions_escaped_budgeted():
    nasty = row(7, "@everyone **bold** _x_ " * 30, 2001, "model", note="<@123> @here " * 5)
    a = Answer("recommend", groups=[("Model's suggestion", [nasty])], rows=[nasty], model_label=True)
    t = "\n".join(texts_of(R.answer_view(a, 1, TODAY)))
    assert "@everyone" not in t.replace("@​everyone", "") and "@here" not in t.replace("@​here", "")
    assert "\\*\\*bold\\*\\*" in t
    assert all(len(p) <= R.TEXT_MAX for p in texts_of(R.answer_view(a, 1, TODAY)))


def test_only_bot_built_links():
    evil = row(8, "[click](https://evil.example)", 2001, "model", note="https://evil.example see")
    a = Answer("recommend", groups=[("Model's suggestion", [evil])], rows=[evil], model_label=True)
    t = "\n".join(texts_of(R.answer_view(a, 1, TODAY)))
    links = re.findall(r"(?<!\\)\[[^\]]*\]\(([^)]+)\)", t)
    assert links == []                                         # the title's markdown link is escaped
    good = "\n".join(texts_of(R.answer_view(mockup_answer(), 1, TODAY)))
    assert all(u.startswith("https://app.plex.tv/desktop/#!/server/") for u in re.findall(r"\]\((https?://[^)]+)\)", good))


def test_confirm_text_request_as_quota_warning_seasons():
    rows = [row(1, "Paper Lanterns", 2019), row(2, "Salt and Ember", 2021, mt="tv", seasons=(1, 2))]
    v = R.confirm_view(42, 7, rows, "Viewer One", Quota(7, 5, 7, 3, {"movie": 7, "tv": 7}))
    t = texts_of(v)[0]
    assert "Request as **Viewer One**:" in t and "Salt and Ember (2021) · Show · 2 seasons" in t
    assert "Paper Lanterns (2019) · Movie · 1 movie" in t and texts.CONFIRM_WARNING in t
    assert "5 of 7 movies and 3 of 7 seasons" in t
    assert [b.custom_id for b in buttons_of(v)] == ["ak:42:ok:7", "ak:42:no:7"]


def test_confirm_without_button_when_over_quota():
    rows = [row(2, "Salt and Ember", 2021, mt="tv", seasons=(1, 2, 3, 4, 5))]
    v = R.confirm_view(42, 7, rows, "Viewer One", Quota(7, 5, 7, 3, {"movie": 7, "tv": 7}))
    t = texts_of(v)[0]
    assert "That's 2 seasons more than you have left. Remove some titles." in t and texts.CONFIRM_WARNING not in t
    assert [b.label for b in buttons_of(v)] == ["Cancel"]


@pytest.mark.parametrize("outcome,reason,expect", [
    ("filed_approved", None, "Requested: on its way"), ("filed_pending", None, "Requested: waiting for approval"),
    ("skipped", "nothing_left", "Skipped: nothing left to request"), ("skipped", "already_requested", "Skipped: already requested"),
    ("skipped", "already_here", "Skipped: already on Plex or requested by now"),
    ("refused", "quota", "Not requested: quota reached"), ("refused", "permission", "can't request this"),
    ("refused", "blocked", "blocked in Seerr"), ("failed", "user_unusable", "The owner has been told."),
    ("failed", "wrong_user", "don't request it again"), ("failed", "server_error", "Failed: try again later"),
    ("unknown", "timeout", "check Seerr before trying again"), ("weird", "x", "check Seerr before trying again")])
def test_results_lines_per_outcome(outcome, reason, expect):
    line = R.result_line(row(1, "Paper Lanterns", 2019), outcome, reason)
    assert expect in line
    if outcome == "filed_pending":
        assert "on its way" not in line                      # pending is never "on its way"


def test_results_tv_seasons_and_quota_after():
    v = R.results_view([(row(2, "Salt and Ember", 2021, mt="tv", seasons=(1, 2)), "filed_approved", None)],
                       Quota(7, 5, 7, 1, {"movie": 7, "tv": 7}))
    t = texts_of(v)[0]
    assert "Requested (2 seasons): on its way" in t and "1 of 7 seasons" in t


def test_ack_view_is_components_v2():
    v = R.ack_view()
    assert isinstance(v, discord.ui.LayoutView) and texts_of(v)[0].removeprefix("🎬 ").split("\n")[0] in texts.LOADING
    assert v.has_components_v2()


def test_status_texts_and_fallback():
    assert R.status_text(row(1, "x", 2000, status=None)) == R.UNKNOWN_STATUS
    assert R.status_text(row(1, "x", 2000, status="weird_new")) == R.UNKNOWN_STATUS
    assert R.status_text(row(1, "x", 2000, status="requested")) == "Requested in Seerr"
    assert R.status_text(row(1, "x", 2000, status="declined")) == "Request declined"
    part = Row("tv", 3, "Show", 2020, None, "lookup", status=TitleStatus("partial", (1, 2), 4, media_type="tv"), shown=True)
    assert R.status_text(part) == "On Plex: seasons 1-2 of 4"


def test_fixed_texts_and_retry():
    v = R.answer_view(Answer("no_model", text=texts.NO_MODEL, retry=True, wrong=False), 9, TODAY)
    assert texts_of(v) == [texts.NO_MODEL] and [b.custom_id for b in buttons_of(v)] == ["ak:9:retry"]
    nf = R.answer_view(Answer("not_found", text=texts.NOT_FOUND.format(title="@everyone *x*"), wrong=False), 9, TODAY)
    assert "@everyone" not in texts_of(nf)[0].replace("@​everyone", "")
    assert R.text_view("hi").has_components_v2()


def test_over_quota_and_too_many_seasons_rows():
    assert "more than you have left" in R.row_line(row(1, "x", 2000, over="over_quota"))
    assert "pick seasons in Seerr" in R.row_line(row(1, "x", 2000, mt="tv", over="too_many_seasons"))


# --- T9 tester additions: budget edge cases and controls ---------------------------------------------------------

def _all_ids(v):
    return [c.custom_id for c in v.walk_children() if getattr(c, "custom_id", None)]


def _within_budget(v):
    parts = texts_of(v)
    assert all(len(p) <= R.TEXT_MAX for p in parts), [len(p) for p in parts]
    assert sum(map(len, parts)) <= 4000, sum(map(len, parts))


def test_safe_cut_escaping_that_doubles_length():
    s = "*" * 500
    out = R.safe_cut(s, 90)
    assert len(out) <= 90 and out.endswith("…")
    assert not out[:-1].endswith("\\")                   # no escape is split in half
    assert len(R.safe_cut("@everyone " * 50, 90)) <= 90


def test_titles_of_escape_characters_stay_in_budget():
    rows = [row(i, "*_~`|>" * 40, 2000, "model", note="*_~`" * 80, requestable=True) for i in range(1, 30)]
    a = Answer("recommend", groups=[("Model's suggestion", rows)], rows=rows, controls=True, model_label=True)
    v = R.answer_view(a, 1, TODAY)
    _within_budget(v)
    assert R.component_count(v) <= R.MAX_COMPONENTS


def test_row_that_alone_exceeds_a_budget_still_fits():
    big = row(1, "x" * 5000, 2001, "model", note="y" * 5000, requestable=True)
    a = Answer("recommend", groups=[("Model's suggestion", [big])], rows=[big], controls=True, model_label=True)
    v = R.answer_view(a, 1, TODAY)
    _within_budget(v)
    assert len(R.row_line(big)) < 600


def test_overlong_lines_stay_within_budget():
    r = row(1, "Quiet Orbit", 2017, "model", requestable=True)
    a = Answer("recommend", groups=[("Model's suggestion", [r])], rows=[r], controls=True, lines=["z" * 6000])
    _within_budget(R.answer_view(a, 1, TODAY))


def test_many_rows_are_cut_with_plus_n_more_and_options_follow():
    rows = [row(i, f"Title number {i} " + "w" * 60, 2000, "model", note="n" * 110, requestable=True) for i in range(1, 60)]
    a = Answer("recommend", groups=[("Model's suggestion", rows)], rows=rows, controls=True, model_label=True)
    v = R.answer_view(a, 1, TODAY)
    _within_budget(v)
    t = "\n".join(texts_of(v))
    shown = t.count("Title number")
    assert 0 < shown < 59
    assert f"+{59 - shown} more" in t
    assert len(selects_of(v)[0].options) <= R.SELECT_MAX
    # every option is a row still on screen
    for o in selects_of(v)[0].options:
        assert f"Title number {o.value[1:]} " in t


def test_many_groups_stay_within_component_limit():
    groups = [(f"Group {i}", [row(i, f"Title {i}", 2000, "collection", requestable=True)]) for i in range(1, 60)]
    rows = [r for _, rs in groups for r in rs]
    a = Answer("list", groups=groups, rows=rows, controls=True)
    v = R.answer_view(a, 1, TODAY)
    _within_budget(v)
    assert R.component_count(v) <= R.MAX_COMPONENTS


def test_select_labels_and_descriptions_capped_at_100():
    rows = [row(i, "L" * 300 + "*", 2001, "model", mt="tv", seasons=(1, 2, 3), requestable=True) for i in range(1, 4)]
    a = Answer("recommend", groups=[("g", rows)], rows=rows, controls=True)
    for o in selects_of(R.answer_view(a, 1, TODAY))[0].options:
        assert 0 < len(o.label) <= 100 and len(o.description) <= 100 and len(o.value) <= 100
    empty = row(9, "", None, "model", requestable=True)
    a2 = Answer("recommend", groups=[("g", [empty])], rows=[empty], controls=True)
    assert selects_of(R.answer_view(a2, 1, TODAY))[0].options[0].label


def test_select_offers_at_most_25_and_unique_values():
    rows = [row(i, f"T{i}", 2000, "model", requestable=True) for i in range(1, 31)]
    a = Answer("recommend", groups=[("g", rows)], rows=rows, controls=True)
    sel = selects_of(R.answer_view(a, 1, TODAY))[0]
    assert len(sel.options) <= 25 and len({o.value for o in sel.options}) == len(sel.options)
    assert sel.max_values == len(sel.options) and sel.min_values == 1


def test_no_select_without_controls_or_requestable():
    r = row(1, "T", 2000, "model", requestable=True)
    a = Answer("recommend", groups=[("g", [r])], rows=[r], controls=False)
    assert selects_of(R.answer_view(a, 1, TODAY)) == []


def test_custom_ids_with_huge_ask_id():
    big = 10 ** 40
    r = row(1, "T", 2000, "model", requestable=True)
    a = Answer("recommend", groups=[("g", [r])], rows=[r], controls=True, retry=True, wrong=True)
    ids = _all_ids(R.answer_view(a, big, TODAY))
    assert ids and all(len(i) <= 100 for i in ids)
    cv = R.confirm_view(big, big, [r], "V", None)
    assert all(len(i) <= 100 for i in _all_ids(cv))
    assert all(len(i) <= 100 for i in _all_ids(R.text_view("x", big, retry=True)))


def test_components_count_with_every_control():
    rows = [row(i, f"T{i}", 2000, "model", requestable=True) for i in range(1, 30)]
    target = row(99, "Target", 2026, "target", requestable=True)
    a = Answer("list", header=Header(Title("movie", 99, "Target", 2026, "2026-12-16"), "Released", True, row=target),
               groups=[("a", rows[:10]), ("b", rows[10:20]), ("c", rows[20:])], rows=[target] + rows, controls=True,
               model_label=True, retry=True, wrong=True, lines=["l1", "Your Seerr quota: 1 of 7 movies left."])
    v = R.answer_view(a, 5, TODAY)
    assert R.component_count(v) <= R.MAX_COMPONENTS
    assert len(selects_of(v)) == 1 and {b.label for b in buttons_of(v)} == {"Try again", "Wrong?"}
    assert v.has_components_v2()


def test_header_row_is_selectable_even_though_not_in_groups():
    target = row(99, "Target", 2026, "target", requestable=True)
    a = Answer("list", header=Header(Title("movie", 99, "Target", 2026, "2026-12-16"), "Released", True, row=target),
               groups=[], rows=[target], controls=True)
    v = R.answer_view(a, 1, TODAY)
    assert [o.value for o in selects_of(v)[0].options] == ["m99"]
    assert "Target" in texts_of(v)[0]


@pytest.mark.parametrize("status,link", [("available", True), ("partial", True), ("approved", False), ("pending", False),
                                         ("requested", False), ("declined", False), ("blocked", False),
                                         ("not_here", False), (None, False), ("weird", False)])
def test_watch_link_only_for_available_or_partial(status, link):
    url = f"https://app.plex.tv/desktop/#!/server/{MACHINE}/details?key=%2Flibrary%2Fmetadata%2F5"
    r = row(1, "x", 2000, status=status, watch=url, seasons=(1,) if status == "partial" else ())
    if status == "partial":
        r.status = TitleStatus("partial", (1,), 3, media_type="movie", rating_key="5")
    assert (url in R.row_line(r)) is link


@pytest.mark.parametrize("status,text", [("declined", "Request declined"), ("blocked", "Not requestable (blocked in Seerr)"),
                                         ("requested", "Requested in Seerr")])
def test_declined_blocked_requested_in_header_and_rows(status, text):
    target = row(99, "Target", 2026, "target", status=status)
    a = Answer("list", header=Header(Title("movie", 99, "Target", 2026, "2026-12-16"), "Released", True, row=target),
               rows=[target])
    assert text in texts_of(R.answer_view(a, 1, TODAY))[0]
    assert text in R.row_line(row(5, "y", 2001, status=status))


def test_unknown_status_header_falls_back_safely():
    target = row(99, "Target", 2026, "target", status="mystery")
    a = Answer("list", header=Header(Title("movie", 99, "Target", 2026, "2026-12-16"), None, False, row=target), rows=[target])
    assert R.UNKNOWN_STATUS in texts_of(R.answer_view(a, 1, TODAY))[0]


def test_header_out_or_released_wording():
    t = Title("movie", 1, "T", 2026, "2026-12-16")
    assert " · out 16 Dec 2026" in R.header_text(Answer("list", header=Header(t, None, True)), TODAY)
    t2 = Title("movie", 1, "T", 2020, "2020-01-02")
    assert "released 2 Jan 2020" in R.header_text(Answer("list", header=Header(t2, None, True)), TODAY)
    t3 = Title("movie", 1, "T", None, None)
    assert "out" not in R.header_text(Answer("list", header=Header(t3, None, True)), TODAY)


def test_confirm_over_quota_math_movies():
    rows = [row(i, f"M{i}", 2000) for i in range(1, 5)]
    v = R.confirm_view(1, 2, rows, "V", Quota(7, 2, 7, 3, {}))
    t = texts_of(v)[0]
    assert "That's 2 movies more than you have left" in t and texts.CONFIRM_WARNING not in t
    assert [b.label for b in buttons_of(v)] == ["Cancel"]
    one = R.confirm_view(1, 2, rows[:3], "V", Quota(7, 2, 7, 3, {}))
    assert "That's 1 movie more than you have left" in texts_of(one)[0]


def test_confirm_over_quota_math_mixed_and_exact_fit():
    rows = [row(1, "M", 2000), row(2, "S", 2001, mt="tv", seasons=(1, 2, 3, 4))]
    t = texts_of(R.confirm_view(1, 2, rows, "V", Quota(7, 0, 7, 3, {})))[0]
    assert "That's 1 movie and 1 season more than you have left" in t
    ok = R.confirm_view(1, 2, rows, "V", Quota(7, 1, 7, 4, {}))
    assert [b.label for b in buttons_of(ok)] == ["Confirm", "Cancel"] and texts.CONFIRM_WARNING in texts_of(ok)[0]


def test_confirm_unlimited_keeps_confirm_unknown_quota_fails_closed():
    rows = [row(1, "M", 2000), row(2, "S", 2001, mt="tv", seasons=(1, 2, 3))]
    assert [b.label for b in buttons_of(R.confirm_view(1, 2, rows, "V", Quota(None, None, None, None, {})))] == \
        ["Confirm", "Cancel"]
    v = R.confirm_view(1, 2, rows, "V", None)
    assert [b.label for b in buttons_of(v)] == ["Cancel"] and texts.QUOTA_DOWN in texts_of(v)[0]


def test_confirm_text_is_escaped_and_warning_survives_many_rows():
    rows = [row(i, "*_@everyone " * 20, 2000, mt="tv", seasons=(1, 2)) for i in range(1, 26)]
    v = R.confirm_view(1, 2, rows, "@everyone *Name*", Quota(None, None, None, None, {}))
    t = texts_of(v)[0]
    assert "@everyone" not in t.replace("@​everyone", "") and len(t) <= R.TEXT_MAX
    assert texts.CONFIRM_WARNING in t, "the warning was cut off the end of a long confirm"
    assert "ak:1:ok:2" in _all_ids(v)


def test_results_view_pending_never_on_its_way_and_no_quota_line_when_unknown():
    r = row(1, "T", 2000)
    v = R.results_view([(r, "filed_pending", None), (r, "unknown", "timeout")], None)
    t = texts_of(v)[0]
    assert "on its way" not in t and "quota" not in t.lower()
    assert texts_of(R.results_view([], None)) == ["Nothing was requested."]


def test_results_every_known_pair_has_a_line():
    r = row(1, "T", 2000)
    for (outcome, reason), expect in R.RESULT.items():
        line = R.result_line(r, outcome, reason)
        assert line.startswith("• T (2000): ") and (expect in line or outcome == "filed_approved")


def test_fixed_text_with_overlong_lines_is_capped():
    v = R.answer_view(Answer("capped", text="hello", lines=["q" * 9000]), 1, TODAY)
    _within_budget(v)



# --- T9 review fixes ---------------------------------------------------------------------------------------


def test_answer_order_matches_the_mockup():
    v = R.answer_view(mockup_answer(), 1, TODAY)
    t = "\n".join(texts_of(v))
    order = [t.index(x) for x in ("Catching up for", texts.NEW_TITLE, texts.MODEL_LABEL, "**TMDB collection",
                                  "**Model's suggestion**", texts.DROPPED[1], "Your Seerr quota")]
    assert order == sorted(order)
    kinds = [type(c).__name__ for c in v.children]
    assert kinds[-2:] == ["ActionRow", "ActionRow"] and selects_of(v) and buttons_of(v)[-1].label == "Wrong?"


def test_seerr_down_and_not_personalised_lines_on_top():
    a = mockup_answer()
    a.lines = [texts.SEERR_DOWN, texts.NOT_PERSONALISED["unlinked"], texts.LINK_HINT]
    t = "\n".join(texts_of(R.answer_view(a, 1, TODAY)))
    assert t.index(texts.SEERR_DOWN) < t.index("**TMDB collection") < t.index(texts.LINK_HINT)
    assert t.index(texts.NOT_PERSONALISED["unlinked"]) < t.index("**TMDB collection")


def test_select_only_offers_drawn_titles_after_budget_cuts():
    many = [row(i, f"Title {i} " + "x" * 80, 2000, "model", note="n " * 40, requestable=True) for i in range(1, 40)]
    a = Answer("recommend", groups=[("Model's suggestion", many)], rows=many, controls=True, model_label=True)
    v = R.answer_view(a, 1, TODAY)
    t = "\n".join(texts_of(v))
    opts = selects_of(v)[0].options
    drawn = [r for r in many if f"Title {r.tmdb_id} " in t]
    assert len(drawn) < len(many)                                       # something was cut
    assert {o.value for o in opts} == {f"m{r.tmdb_id}" for r in drawn}
    assert f"+{len(many) - len(drawn)} more" in t


def test_target_once_in_header_and_in_select():
    v = R.answer_view(mockup_answer(), 1, TODAY)
    t = "\n".join(texts_of(v))
    assert t.count("Avengers: Doomsday (2026)") == 1
    assert selects_of(v)[0].options[0].value == "m1003596"            # screen order: the header first


def test_no_clickable_links_from_outside_text():
    url = "https://evil.example/x"
    r_ = row(9, f"Film {url}", 2001, "model", note=f"see <{url}>")
    a = Answer("list", groups=[(f"TMDB collection: {url}", [r_])], rows=[r_], model_label=True)
    t = "\n".join(texts_of(R.answer_view(a, 1, TODAY)))
    assert "https://" not in t
    nf = R.answer_view(Answer("not_found", text=texts.NOT_FOUND.format(title=url), wrong=False), 1, TODAY)
    assert "https://" not in texts_of(nf)[0]
    c = R.confirm_view(1, 2, [r_], url, Quota(7, 5, 7, 3, {"movie": 7, "tv": 7}))
    assert "https://" not in texts_of(c)[0]
    good = "\n".join(texts_of(R.answer_view(mockup_answer(), 1, TODAY)))
    assert re.findall(r"https://[^)\s]+", good) == [f"https://app.plex.tv/desktop/#!/server/{MACHINE}/details?key=%2Flibrary%2Fmetadata%2F5"]


def test_over_quota_row_says_what_is_left():
    a = Answer("status", rows=[], quota=Quota(7, 0, 7, 3, {"movie": 7, "tv": 7}))
    tv = row(2, "Salt and Ember", 2021, mt="tv", seasons=tuple(range(1, 7)), over="over_quota")
    assert "6 seasons, 3 left this week" in R.row_line(tv, quota=a.quota)
    target = mockup_answer()
    target.header.row.requestable, target.header.row.over = False, "too_many_seasons"
    assert "pick seasons in Seerr" in texts_of(R.answer_view(target, 1, TODAY))[0]


def test_more_line_right_after_the_titles():
    a = mockup_answer()
    a.more = 2
    a.lines.append(texts.LINK_HINT)
    t = "\n".join(texts_of(R.answer_view(a, 1, TODAY)))
    assert t.index(texts.DROPPED[1]) < t.index("+2 more") < t.index(texts.LINK_HINT) < t.index("Your Seerr quota")


def test_empty_answer_has_a_line():
    v = R.answer_view(Answer("recommend", model_label=False), 1, TODAY)
    assert texts.NOTHING in "\n".join(texts_of(v))


def test_empty_seerr_name_and_combined_over_quota():
    rows = [row(1, "M", 2000), row(2, "S", 2001, mt="tv", seasons=(1, 2, 3, 4, 5))]
    t = texts_of(R.confirm_view(1, 2, rows, "  ", Quota(7, 0, 7, 3, {"movie": 7, "tv": 7})))[0]
    assert "Request as **your Seerr account**" in t and "1 movie and 2 seasons more than you have left" in t


@pytest.mark.parametrize("o,why,expect", [("unknown", "unreadable", "check Seerr"), ("failed", "unreachable", "Failed"),
                                          ("failed", "rejected", "Failed"), ("failed", "db", "Failed"),
                                          ("refused", "refused", "refused by Seerr")])
def test_more_result_lines(o, why, expect):
    assert expect in R.result_line(row(1, "x", 2000), o, why)
    assert "try again" not in R.result_line(row(1, "x", 2000), "failed", "wrong_user").lower().replace("trying again", "")
    tv = R.result_line(row(2, "S", 2001, mt="tv", seasons=(1,)), "filed_pending", None)
    assert "on its way" not in tv


def test_blocked_renders():
    assert R.status_text(row(1, "x", 2000, status="blocked")) == "Not requestable (blocked in Seerr)"



@pytest.mark.parametrize("line", [texts.LINK_HINT, texts.NO_SEERR, texts.SEERR_DOWN, texts.REQUESTS_UNREADABLE])
def test_lines_only_answers_have_no_nothing_line(line):
    t = "\n".join(texts_of(R.answer_view(Answer("my_requests", lines=[line], wrong=False), 1, TODAY)))
    assert texts.NOTHING not in t and line in t


@pytest.mark.parametrize("raw", ["_https://evil.example/x", "éhttps://evil.example/x", "x://y", "a1http://b.c"])
def test_scheme_broken_after_any_character(raw):
    assert "://" not in R.safe(raw)


def test_count_lines_matched_by_their_texts():
    for line in (texts.DROPPED[1], texts.DROPPED_MANY.format(n=3), texts.UNCHECKED.format(n=2)):
        assert R._COUNT_LINE.match(line)
