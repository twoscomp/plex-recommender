"""ask-discuss T8: rendering discuss answers and same-name rows (plan §2.6, spec B3.4-B3.6, B4.1, B4.5, B5.1,
B6.3, B6.4). Real discord.py objects. No network."""

import datetime as dt

import discord
from test_ask_render import buttons_of, row, selects_of, texts_of

from recommender.ask import render as R
from recommender.ask import texts
from recommender.ask.answer import Answer
from recommender.ask.resolve import Facts, Title

TODAY = dt.date(2026, 12, 10)
PARA = "Broken Eyes (2024) is a short, pointed documentary.\n\nIt's worth it if you're weighing ||the surgery||."


def facts(tid=1268062, title="Broken Eyes", year=2024, overview="What starts out as an attempt...", new=False, mt="movie"):
    return Facts(Title(mt, tid, title, year, f"{year}-04-14"), overview, "Released", 78, None, ("Documentary",), "PG-13",
                 ("Dana Conroy",), ("Dana Conroy",), ("loss of eyesight",), ("US",), None, new)


def discuss(cards=1, mentions=0, paragraph=PARA, used_viewing=False, overview="What starts out as an attempt...",
            requestable=True):
    card_rows = [(row(1268062 + i, "Broken Eyes", 2024, "card", requestable=requestable),
                  facts(1268062 + i, overview=overview)) for i in range(cards)]
    ment = [row(500 + i, f"Mention {i}", 2000 + i, "mention", requestable=requestable) for i in range(mentions)]
    return Answer("discuss", paragraph=paragraph, cards=card_rows, rows=[r for r, _ in card_rows] + ment,
                  groups=[("Mentioned", ment)] if ment else [], controls=requestable, model_label=True,
                  used_viewing=used_viewing)


def test_discuss_order_cards_label_paragraph_mentions():
    v = R.answer_view(discuss(mentions=2), 7, TODAY)
    t = texts_of(v)
    assert t[0].startswith("**Broken Eyes (2024)** · Movie · Not on Plex")
    assert "Documentary · 78 min · 14 Apr 2024 · PG-13 · Directed by Dana Conroy · With Dana Conroy" in t[0]
    assert "From TMDB: What starts out" in t[0]
    assert t[1].startswith(f"-# {texts.DISCUSS_LABEL}\n") and "pointed documentary" in t[1]
    assert t[2].startswith("**Mentioned**") and "Mention 0" in t[2]
    assert texts.MODEL_LABEL not in "\n".join(t)                       # the discuss label, not the list one


def test_label_always_with_paragraph():
    for a in (discuss(cards=0), discuss(cards=3, mentions=5)):
        t = "\n".join(texts_of(R.answer_view(a, 7, TODAY)))
        assert texts.DISCUSS_LABEL in t and t.index(texts.DISCUSS_LABEL) < t.index("pointed documentary")


def test_spoiler_tags_kept_balanced_only():
    assert R.safe_paragraph("a ||b|| c") == "a ||b|| c"
    assert R.safe_paragraph("a || b") == "a \\|\\| b"
    assert R.safe_paragraph("p1\n\np2") == "p1\n\np2"


def test_paragraph_escaped_no_links():
    t = R.safe_paragraph("*bold* http://x.example <@1> @everyone")
    assert "\\*bold\\*" in t and "://" not in t and "http:\u200b//" in t
    assert "<@1>" not in t and "@everyone" not in t


def test_new_title_card_warning():
    a = discuss()
    a.cards = [(a.cards[0][0], facts(new=True))]
    assert texts.NEW_TITLE in texts_of(R.answer_view(a, 7, TODAY))[0]


def test_worst_case_budget_and_components():
    long = "x" * 600
    a = discuss(cards=3, mentions=5, paragraph=("Word " * 199 + "end.")[:1000], overview=long)
    for r in a.rows:
        r.detail = "d" * 300
    v = R.answer_view(a, 7, TODAY, share=True)
    t = texts_of(v)
    assert sum(map(len, t)) <= R.TOTAL_MAX and all(len(x) <= R.TEXT_MAX for x in t)
    assert R.component_count(v) <= R.MAX_COMPONENTS
    assert any(texts.DISCUSS_LABEL in x for x in t) and sum("**Broken Eyes" in x for x in t) == 3   # cards kept


def test_select_offers_cards_then_mentions():
    v = R.answer_view(discuss(cards=2, mentions=1), 7, TODAY)
    opts = [o.value for o in selects_of(v)[0].options]
    assert opts == ["m1268062", "m1268063", "m500"]


def test_same_name_rows_drawn():
    r1 = row(1, "Broken Eyes", 2024, "lookup")
    r1.detail = "Documentary · 78 min · 14 Apr 2024 · From TMDB: What starts out"
    a = Answer("request", rows=[r1], groups=[("TMDB matches", [r1])])
    t = "\n".join(texts_of(R.answer_view(a, 7, TODAY)))
    assert "\n-# Documentary · 78 min · 14 Apr 2024 · From TMDB: What starts out" in t


def test_dropped_line_at_bottom():
    a = discuss()
    a.lines = [texts.DISCUSS_DROPPED[1]]
    t = texts_of(R.answer_view(a, 7, TODAY))
    assert t[-1] == texts.DISCUSS_DROPPED[1]


def test_share_discuss_and_refused_used_viewing():
    labels = lambda v: [b.label for b in buttons_of(v)]                                  # noqa: E731
    assert "Share to channel" in labels(R.answer_view(discuss(), 7, TODAY, share=True))
    assert "Share to channel" in labels(R.answer_view(discuss(cards=0), 7, TODAY, share=True))   # paragraph only
    assert "Share to channel" not in labels(R.answer_view(discuss(used_viewing=True), 7, TODAY, share=True))


def test_wrong_on_discuss():
    assert "Wrong?" in [b.label for b in buttons_of(R.answer_view(discuss(), 7, TODAY))]


def test_share_view_discuss():
    rows = [{"media_type": "movie", "tmdb_id": 1268062, "title": "Broken Eyes", "year": 2024, "source": "card",
             "status": "approved", "shown": 1, "note": None},
            {"media_type": "tv", "tmdb_id": 8001, "title": "Harbour Watch", "year": 2021, "source": "mention",
             "status": "available", "shown": 1, "note": None}]
    v = R.share_view("disc", "tell me about broken eyes", rows, kind="discuss", paragraph=PARA, as_of="10 Dec 14:00")
    t = texts_of(v)
    assert "**Broken Eyes (2024)** · Movie · Requested: on its way" in t[1]
    assert t[2].startswith(f"-# {texts.DISCUSS_LABEL}") and "||the surgery||" in t[2]
    assert t[3].startswith("**Mentioned**") and texts.MODEL_LABEL not in "\n".join(t)
