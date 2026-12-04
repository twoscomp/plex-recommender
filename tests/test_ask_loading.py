"""discord-ask T20: the acknowledgement is a random loading-screen line (owner request 2026-12-04). No network."""

import random

import discord

from recommender.ask import render, texts
from recommender.config import Ask


def test_list_is_deep_unique_short_and_free_of_internals():
    L = texts.LOADING
    assert len(L) >= 150 and len(set(L)) == len(L)
    assert all(0 < len(x) <= 60 and x.endswith("…") for x in L)
    for word in ("model", "wake", "llm", "gpu", "server is", "loading the model", "desktop"):
        assert not any(word in x.lower() for x in L), word


def test_repeats_are_rare():
    rng = random.Random(7)
    picks = [texts.ack_text(rng) for _ in range(20)]
    assert len(set(picks)) >= 18                       # 20 questions in a row: at most a couple of repeats


def test_ack_view_uses_a_loading_line():
    seen = set()
    for _ in range(30):
        v = render.ack_view()
        t = "\n".join(c.content for c in v.walk_children() if isinstance(c, discord.ui.TextDisplay))
        assert t.startswith("🎬 ") and t.removeprefix("🎬 ") in texts.LOADING and "\n" not in t
        seen.add(t)
    assert len(seen) > 1


def test_dm_hint_switch_defaults_off():
    assert Ask().dm_hint is False


def test_no_near_duplicates_ignoring_case_and_punctuation():
    import re
    norm = [re.sub(r"[^a-z0-9]+", " ", x.lower()).strip() for x in texts.LOADING]
    assert len(set(norm)) == len(norm)


def test_every_line_short_and_ends_with_ellipsis():
    for x in texts.LOADING:
        assert len(x) <= 45, (len(x), x)
        assert x.endswith("…") and not x.endswith("……") and x == x.strip()


def test_no_fixed_ack_and_no_wait_line():
    assert not hasattr(texts, "ACK") and not hasattr(texts, "ACK_WAIT")                   # the fixed line is gone: every ack is a loading line


def test_review_swaps_are_out():
    for bad in ("Turning it off and on again…", "Downloading more popcorn…"):
        assert bad not in texts.LOADING
    assert not any(x.lower().startswith("waking") for x in texts.LOADING)
