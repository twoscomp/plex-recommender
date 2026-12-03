"""pick-explainer tuning (prompt v2): the `{sources}` placeholder and taking typed placeholder words back as
placeholders (`prompt.adopt_tokens`). Every first answer in the 2026-12-03 backfill typed the words a
placeholder stands for; these tests pin the code-side fix. No network: a mock transport."""

import copy
import json

from test_explain_check import NAMES, facts
from test_explain_client import Recorder, chat, llm

from recommender.explain import SOURCE_WORDS
from recommender.explainer import check, generate, prompt, render
from recommender.explainer.facts import UNTITLED

# What the desktop model actually wrote for a pick (the backfill's pattern), on the test facts.
TYPED = {"main": "The Quiet Harbour is recommended from a seed title, and it was picked mainly for TMDB recommendation "
                 "links from seed titles.",
         "lineage": "The Quiet Harbour is recommended from Paper Lanterns on TMDB, and it shares Drama and Mystery "
                    "with Paper Lanterns.",
         "selection": "It was ranked 9th of 41 in Movies and became the 2nd Movies pick, in the regular slot.",
         "gaps": None}


def test_prompt_version_bumped_and_sources_placeholder_offered():
    assert prompt.PROMPT_VERSION == 2
    view = prompt.why_view(facts("multi_source"))
    assert view["placeholders"]["{sources}"] == "is recommended from a seed title, trending this week and suggested by the LLM"
    sys_prompt = prompt.why_messages(facts("lineage"))[0]["content"]
    assert "never the words it stands for" in sys_prompt and '"{pick} {sources}"' in sys_prompt
    for example in (prompt.EXAMPLE_SEEDS, prompt.EXAMPLE_NO_SEEDS, prompt.EXAMPLE_GAPS):
        assert "{pick} {sources}" in example


def test_sources_token_renders_every_source_and_satisfies_the_check():
    p = facts("multi_source")
    segs = render.token("sources", p)
    assert segs == [("code", "is recommended from a seed title, trending this week and suggested by the LLM")]
    fields = {"main": "{pick} {sources}.", "lineage": "{pick} {seed1_link}.", "selection": None, "gaps": None}
    assert "source_missing" not in check.check_why(fields, p, NAMES)
    q = copy.deepcopy(p)
    q["sources"] = []
    assert render.token("sources", q) is None                      # no sources recorded: the token is absent
    assert "token_absent" in check.check_why({"main": "{pick} {sources}."}, q, NAMES)


def test_typed_placeholder_words_are_taken_back():
    p = facts("lineage")
    adopted = prompt.adopt_tokens(TYPED, p)
    assert adopted == {"main": "{pick} {sources}, and it was picked mainly for {top_factor}.",
                       "lineage": "{pick} {seed1_link}, and it {seed1_shared}.",
                       "selection": "It was {rank} and became {order}, in {slot}.", "gaps": None}
    assert check.check_why(TYPED, p, NAMES)                        # as typed, the checks withhold it
    assert check.check_why(adopted, p, NAMES) == []                # taken back, it passes
    assert render.plain(render.render_why(adopted, p)) == render.plain(render.render_why(TYPED, p)).replace(
        render.plain(render.viewer_lines(p)), "") + render.plain(render.viewer_lines(p))   # same words on the page


def test_titles_written_as_placeholders_inside_typed_words():
    p = facts("diversity")                                         # one higher-ranked title, Salt and Ember
    f = {"main": "{pick} {sources}.", "selection": "It was {rank}, ahead of a higher-ranked title, {runner1}.",
         "lineage": "{pick} is recommended from {seed1} on TMDB, and it shares Drama and Mystery with {seed1}."}
    a = prompt.adopt_tokens(f, p)
    assert a["selection"] == "It was {rank}, {higher_ranked}."
    assert a["lineage"] == "{pick} {seed1_link}, and it {seed1_shared}."


def test_near_copies_are_not_taken_back_and_still_fail():
    p = facts("lineage")
    f = {"main": "{pick} {sources}.", "lineage": None, "gaps": None,
         "selection": "It was ranked 9th out of 41 in Movies, in the regular slot."}
    a = prompt.adopt_tokens(f, p)
    assert a["selection"] == "It was ranked 9th out of 41 in Movies, in {slot}."
    assert "digit" in check.check_why(a, p, NAMES)


def test_never_inside_braces_and_case_sensitive():
    p = facts("lineage")
    p["runners_up"][0]["title"] = "Order"                          # a title that is also a placeholder's name
    p["pick"]["title"] = "Harbour Lights"
    f = {"main": "{pick} {sources}.", "selection": "It became {order}; harbour lights and order.", "lineage": None}
    a = prompt.adopt_tokens(f, p)
    assert a["selection"] == "It became {order}; harbour lights and order."   # lower case: ordinary words
    assert prompt.adopt_tokens({"main": "Order {order}."}, p)["main"] == "{runner1} {order}."


def test_short_words_and_non_fields_left_alone():
    p = facts("title_it")                                          # the pick is titled "It"
    f = {"main": "It is recommended from a seed title.", "extra": "The Quiet Harbour", "gaps": None}
    a = prompt.adopt_tokens(f, p)
    assert a["main"] == "It {sources}."                            # "It" (2 letters) is never taken as {pick}
    assert a["extra"] == "The Quiet Harbour" and a["gaps"] is None
    assert prompt.adopt_tokens("not a dict", p) == "not a dict"
    assert prompt.adopt_tokens({"main": 5}, p) == {"main": 5}


def test_adoption_never_creates_a_viewer_token():
    p = facts("lineage")
    words = prompt._adoptable(p)
    assert not any("finished" in t or "engaged" in t for t in words.values())
    assert not any(n in w for w in words for n in NAMES)


def test_write_why_passes_typed_words_in_one_call():
    rec = Recorder((200, chat(TYPED)))
    w = generate.write_why(llm(rec), facts("lineage"), NAMES, timeout_s=5)
    assert w.status == "ok" and w.calls == 1 and not w.codes
    assert w.fields["main"] == "{pick} {sources}, and it was picked mainly for {top_factor}."   # stored as tokens


def test_title_ending_in_a_full_stop():
    p = facts("lineage")
    p["seeds"][0]["title"] = "Your Name."
    f = prompt.adopt_tokens({"main": "{pick} {sources}.", "lineage": "{pick} {seed1_link}, and it shares Drama and "
                                                                      "Mystery with Your Name.", "selection": None}, p)
    assert f["lineage"].endswith("{seed1_shared}")
    assert "shape" not in check.check_why(f, p, NAMES)             # the title's own full stop ends the sentence
    assert "Your Name.." not in render.plain(render.viewer_lines(p))
    assert "finished Your Name. Linnea started or requested Your Name. Ferdinand" in render.plain(render.viewer_lines(p))
    assert "shape" in check.check_why({"main": "{pick} {sources}", "lineage": None}, facts("lineage"), NAMES)


def test_every_source_word_reads_after_is():
    p = facts("lineage")
    for words in SOURCE_WORDS.values():
        p["sources"] = [{"source": words}]
        assert render.plain(render.token("sources", p)) == f"is {words}"


# --- the About part: prose, grounded in TMDB overviews, compared with the seed titles (owner, 2026-12-03) ---

def test_about_facts_compare_with_two_seeds_grounded_in_overviews(monkeypatch):
    p = facts("lineage")
    p["seeds"].append({**copy.deepcopy(p["seeds"][1]), "ref": "S3", "title": "Third One"})
    monkeypatch.setattr(prompt, "cached_details", lambda db, mt, tid: {})
    af = prompt.about_facts(None, "movie", 1, "The Quiet Harbour", 2021, payload=p)
    assert af["overview"] == "o" and af["genres"] == ["Drama", "Mystery"]
    assert [c["title"] for c in af["compare_with"]] == ["Paper Lanterns", "Midnight Orchard"]   # heaviest two
    assert af["compare_with"][0] == {"title": "Paper Lanterns", "year": 2019, "overview": "x", "genres": ["Drama", "Mystery"]}
    blob = prompt.about_messages(af)[1]["content"]
    for banned in NAMES | {"9 of 41", "weight", "finished", "recommended from", "reason"}:
        assert banned not in blob, banned


def test_about_prompt_grounds_story_and_names_no_one():
    sys_prompt = prompt.ABOUT_SYSTEM
    for must in ("compare_with", "overview", "Name no real person", "Never invent", "why it was chosen", "100 words"):
        assert must in sys_prompt, must


def test_about_year_of_a_compared_title_is_allowed():
    text = {"known": True, "about": "Where the 2019 one is quiet, this one is loud."}
    assert check.check_about(text, year=2021, names=NAMES) == ["about_year"]
    assert check.check_about(text, year=2021, names=NAMES, other_years=(2019,)) == []


def test_write_about_passes_the_compared_years():
    af = {"title": "T", "year": 2021, "kind": "film", "overview": None, "genres": [],
          "compare_with": [{"title": "Paper Lanterns", "year": 2019, "overview": None, "genres": []}]}
    rec = Recorder((200, chat({"known": True, "about": "Unlike the 2019 Paper Lanterns, it is brisk."})))
    a = generate.write_about(llm(rec), af, NAMES, timeout_s=5)
    assert a.status == "ok"


def test_about_untitled_and_not_recorded_overviews_left_out(monkeypatch):
    p = facts("lineage")
    p["seeds"][0]["title"], p["pick"]["overview"] = UNTITLED, "not recorded"
    monkeypatch.setattr(prompt, "cached_details", lambda db, mt, tid: {})
    af = prompt.about_facts(None, "movie", 1, "T", 2021, payload=p)
    assert af["overview"] is None and [c["title"] for c in af["compare_with"]] == ["Midnight Orchard"]



# --- T15 edge cases (tester) ---

import random
import re

import pytest
from test_explain_service import env, make, picks  # noqa: F401  (env is a fixture)

from recommender.explainer import service as service_mod

AWKWARD = ["Re:ZERO -Starting Life in Another World- Memory Snow", "Fate/strange Fake", "Cats (2019) [Remastered]",
           "Who? What? Where?", "C++ Primer", "Cost $5 Million", "Back\\Slash", "A|B Group", "Dot.Star.*Plus^Caret",
           "{Brace} Title", "Caf\u00e9 Noir", "100% Wolf"]


def _with_titles(pick, seed, runner):
    p = facts("diversity")                                        # has seed1 and runner1 / higher_ranked
    p["pick"]["title"], p["seeds"][0]["title"], p["runners_up"][0]["title"] = pick, seed, runner
    return p


def _fields_for(p):
    return {"main": "{pick} {sources}, and it was picked mainly for {top_factor}.",
            "lineage": "{pick} {seed1_link}, and it {seed1_shared}.", "selection": None, "gaps": None}


@pytest.mark.parametrize("title", AWKWARD)
def test_awkward_titles_round_trip_through_adopt(title):
    p = _with_titles(title, "Paper Lanterns", "Salt and Ember")
    typed = {k: v for k, v in _fields_for(p).items()}
    typed["main"] = f"{title} " + render.plain(render.token("sources", p)) + "."
    typed["lineage"] = f"{title} " + render.plain(render.token("seed1_link", p)) + "."
    a = prompt.adopt_tokens(typed, p)                              # must not raise on regex specials
    assert a["main"] == "{pick} {sources}." and a["lineage"] == "{pick} {seed1_link}."
    if "{" not in title:                                           # a typed brace is itself a (dropped) token
        assert render.plain(render.render_why(a, p)) == render.plain(render.render_why(typed, p))
    else:                                                          # adopted, the title shows whole
        assert render.plain(render.render_why(a, p)).startswith(title + " is recommended from a seed title.")


@pytest.mark.parametrize("title", AWKWARD)
def test_awkward_seed_title_inside_typed_link_words(title):
    p = _with_titles("The Quiet Harbour", title, "Salt and Ember")
    typed = {"main": "{pick} {sources}.",
             "lineage": f"{{pick}} is recommended from {title} on TMDB, and it shares Drama and Mystery with {title}."}
    a = prompt.adopt_tokens(typed, p)
    assert a["lineage"] == "{pick} {seed1_link}, and it {seed1_shared}."


def test_title_equal_to_a_source_phrase():
    p = facts("lineage")
    p["runners_up"][0]["title"] = "trending this week"
    words = prompt._adoptable(p)
    f = {"main": "{pick} is recommended from a seed title and trending this week.", "lineage": None}
    a = prompt.adopt_tokens(f, p)
    # the whole `{sources}` words win (longest first); the title never splits them
    assert a["main"] == "{pick} {sources}." or "{runner1}" in a["main"]
    assert render.plain(render.render_why(a, p)) == render.plain(render.render_why(f, p))
    assert all(v.startswith("{") and v.endswith("}") for v in words.values())


def test_title_substring_of_another_placeholders_words():
    # runner1 is "Harbour"; the rank words "ranked 9th of 41 in Movies" and link words contain other titles
    p = facts("lineage")
    p["runners_up"][0]["title"] = "Movies"                         # inside the `{rank}` words
    p["seeds"][0]["title"] = "Paper"                               # inside nothing, but a prefix of nothing either
    f = {"main": "{pick} {sources}.", "selection": "It was ranked 9th of 41 in Movies and became the 2nd Movies pick."}
    a = prompt.adopt_tokens(f, p)
    assert a["selection"] == "It was {rank} and became {order}."   # the longer placeholder words win over "Movies"
    assert render.plain(render.render_why(a, p)) == render.plain(render.render_why(f, p))


def test_overlapping_values_longest_first_and_no_partial_word_hits():
    p = _with_titles("Harbour Lights", "Harbour Lights Returns", "Salt and Ember")
    f = {"main": "Harbour Lights Returns and Harbour Lights and Harbour Lights Returning.", "lineage": None}
    a = prompt.adopt_tokens(f, p)
    # whole words only: "Returning" is not "Returns", but "Harbour Lights" followed by a space is a whole-word hit
    assert a["main"] == "{seed1} and {pick} and {pick} Returning."


def test_two_placeholders_with_the_same_words_first_wins():
    p = _with_titles("Same Title", "Same Title", "Salt and Ember")
    a = prompt.adopt_tokens({"main": "Same Title"}, p)
    assert a["main"] == "{pick}"


def test_adopt_is_idempotent_and_never_touches_existing_tokens():
    p = facts("lineage")
    once = prompt.adopt_tokens(TYPED, p)
    assert prompt.adopt_tokens(once, p) == once
    keep = {"main": "{pick} {sources}.", "selection": "It was {rank}, in {slot}."}
    assert prompt.adopt_tokens(keep, p) == keep


@pytest.mark.parametrize("variant", ["lineage", "diversity", "multi_source", "llm", "pin", "new_release_ahead", "title_it"])
def test_adopt_never_makes_viewer_tokens_or_changes_rendered_words(variant):
    p = facts(variant)
    shown = prompt.placeholders(p)
    rng = random.Random(variant)
    pieces = list(shown.values()) + list(shown) + ["and", "with", "It was", ".", "Drama", "{", "}", "{x", "ahead"]
    for _ in range(150):
        text = " ".join(rng.choice(pieces) for _ in range(rng.randint(1, 8)))
        f = {"main": text, "lineage": None, "selection": None, "gaps": None}
        a = prompt.adopt_tokens(f, p)
        assert not re.search(r"\{seed\d_(finished|engaged)\}", a["main"])
        if text.count("{") == text.count("}") == 0 or all(t not in text for t in ("{", "}")):
            assert render.plain(render.render_why(a, p)) == render.plain(render.render_why(f, p)), text


def test_adopt_property_with_awkward_titles():
    rng = random.Random(7)
    plain_titles = [t for t in AWKWARD if "{" not in t]            # stray braces are out of scope for the property
    for title in plain_titles:
        p = _with_titles(title, rng.choice(plain_titles), rng.choice(plain_titles))
        shown = prompt.placeholders(p)
        pieces = list(shown.values()) + ["and", "in", "the", "Movies"]
        for _ in range(40):
            text = " ".join(rng.choice(pieces) for _ in range(rng.randint(1, 6)))
            f = {"main": text, "lineage": None, "selection": None, "gaps": None}
            a = prompt.adopt_tokens(f, p)
            assert render.plain(render.render_why(a, p)) == render.plain(render.render_why(f, p)), (title, text)


def test_adopt_leaves_other_fields_and_non_strings_alone():
    p = facts("lineage")
    f = {"main": "{pick} {sources}.", "lineage": None, "selection": 7, "gaps": ["x"], "known": True}
    assert prompt.adopt_tokens(f, p) == f


def test_write_why_adopts_on_the_retry_path():
    first = {"main": "Nonsense about Marisol.", "lineage": None, "selection": None, "gaps": None}   # withheld
    rec = Recorder((200, chat(first)), (200, chat(TYPED)))
    w = generate.write_why(llm(rec), facts("lineage"), NAMES, timeout_s=5)
    assert w.status == "ok" and w.calls == 2 and w.codes
    assert w.fields["main"] == "{pick} {sources}, and it was picked mainly for {top_factor}."
    assert w.fields["selection"] == "It was {rank} and became {order}, in {slot}."


def test_write_why_retry_near_copy_still_withheld():
    first = {"main": "Nonsense about Marisol.", "lineage": None, "selection": None, "gaps": None}
    near = {"main": "{pick} {sources}.", "lineage": None, "gaps": None,
            "selection": "It was ranked 9th out of 41 in Movies."}
    rec = Recorder((200, chat(first)), (200, chat(near)))
    w = generate.write_why(llm(rec), facts("lineage"), NAMES, timeout_s=5)
    assert w.status == "withheld" and w.retry_codes


def test_about_facts_never_hold_viewers_ranks_or_scores(monkeypatch):
    p = facts("lineage")
    p["seeds"][0]["overview"] = "A lighthouse keeper."
    monkeypatch.setattr(prompt, "cached_details", lambda db, mt, tid: {"original_title": "Orig"})
    af = prompt.about_facts(None, "movie", 1, "The Quiet Harbour", 2021, payload=p)
    assert set(af) == {"title", "original_title", "year", "kind", "overview", "genres", "compare_with"}
    for c in af["compare_with"]:
        assert set(c) == {"title", "year", "overview", "genres"}
    blob = prompt.about_messages(af)[1]["content"]
    for banned in NAMES | {"finished_by", "engaged_by", "weight", "score", "rank", "shared_genres", "link", "ref"}:
        assert banned not in blob, banned
    assert "9 of 41" not in blob


def test_about_facts_without_payload_and_malformed_seed_fields(monkeypatch):
    monkeypatch.setattr(prompt, "cached_details", lambda db, mt, tid: None)
    af = prompt.about_facts(None, "tv", 1, "T", None)
    assert af["compare_with"] == [] and af["overview"] is None and af["kind"] == "series" and af["genres"] == []
    p = facts("lineage")
    p["seeds"][0].update(year="2019", overview=" ", genres=None)
    af = prompt.about_facts(None, "movie", 1, "T", 2021, payload=p)
    assert af["compare_with"][0]["year"] is None and af["compare_with"][0]["overview"] is None
    assert af["compare_with"][0]["genres"] == []


def test_service_passes_payload_to_about_facts(env, monkeypatch):  # noqa: F811
    d, run, live = env
    seen = []
    real = service_mod.prompt.about_facts

    def spy(db, mt, tid, title, year, payload=None):
        seen.append(payload)
        return real(db, mt, tid, title, year, payload=payload)

    monkeypatch.setattr(service_mod.prompt, "about_facts", spy)
    svc, model = make(d)
    mt, tid = picks(live, 1)[0]
    svc.request(run, mt, tid)
    assert svc.work_pass() == 1
    [payload] = seen
    assert isinstance(payload, dict) and "seeds" in payload and payload["pick"]["title"]
    about_bodies = [b for b in model.requests if '"known"' in b["messages"][0]["content"]]
    assert len(about_bodies) == 1
    sent = json.loads(about_bodies[0]["messages"][1]["content"])
    assert "compare_with" in sent and len(sent["compare_with"]) <= prompt.ABOUT_COMPARE_MAX
    assert [c["title"] for c in sent["compare_with"]] == [
        s["title"] for s in payload["seeds"] if s["title"] != UNTITLED][:2]
    for banned in ("finished_by", "engaged_by", "chosen_over", "diversity"):
        assert banned not in about_bodies[0]["messages"][1]["content"]
