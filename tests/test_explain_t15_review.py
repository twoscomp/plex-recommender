"""pick-explainer T15 review fixes: pick-only predicate tokens, fields that end on a title's own full stop,
the conditional {sources} rule, the About label and the About person rule. No network."""

import pytest
from test_explain_check import NAMES, facts
from test_explain_client import Recorder, chat, llm

from recommender.explainer import check, generate, prompt, render
from recommender.console import views_explain


@pytest.mark.parametrize("fields", [
    {"main": "{seed1} {sources}."},
    {"main": "{runner1} {sources}."},
    {"main": "{pick} {sources}.", "lineage": "{seed2} {seed1_link}."},
    {"main": "{pick} {sources}.", "lineage": "{pick} {seed1_link}, while {seed2} {seed1_shared}."},
    {"main": "{pick} {sources}, and {runner1} {sources}."},
])
def test_predicate_tokens_only_describe_the_pick(fields):
    assert "claim" in check.check_why(fields, facts("lineage"), NAMES)


@pytest.mark.parametrize("fields", [
    {"main": "{pick} {sources}.", "lineage": "{pick} {seed1_link}, and it {seed1_shared}."},
    {"main": "It {sources}.", "lineage": "It {seed1_link}. It {seed1_shared}."},
    {"main": "{pick} {sources}, and it was picked mainly for {top_factor}.", "lineage": "{pick} {seed1_link}."},
])
def test_predicate_tokens_after_pick_or_it_pass(fields):
    assert check.check_why(fields, facts("lineage"), NAMES) == []


def test_typed_source_for_a_runner_is_withheld_through_write_why():
    p = facts("trending")
    typed = {"main": "Salt and Ember is trending this week.", "lineage": None, "selection": None, "gaps": None}
    assert prompt.adopt_tokens(typed, p)["main"] == "{runner1} {sources}."
    w = generate.write_why(llm(Recorder((200, chat(typed)), (200, chat(typed)))), p, NAMES, timeout_s=5)
    assert w.status == "withheld" and "claim" in w.codes and "claim" in w.retry_codes


def test_a_field_ending_on_a_titles_full_stop_still_ends_its_sentence():
    p = facts("lineage")
    p["seeds"][0]["title"] = "Your Name."
    frag = {"main": "{pick} {sources}.", "lineage": "{pick} {seed1_link}, and it {seed1_shared}", "selection": "{seed2}."}
    assert "claim" in check.check_why(frag, p, NAMES)              # "{seed2}." is a fragment again
    sim = {"main": "{pick} {sources}.", "lineage": "{pick} {seed1_link}, and it {seed1_shared}",
           "selection": "It is like {seed2}."}
    assert "similarity" in check.check_why(sim, p, NAMES)          # seed 1's shared genres don't vouch for seed 2


def test_no_doubled_full_stop_after_a_title_in_a_model_field():
    p = facts("lineage")
    p["seeds"][0]["title"] = "Your Name."
    shown = render.plain(render.render_why({"main": "{pick} {sources}.", "lineage": "It {seed1_shared}."}, p))
    assert "Your Name.." not in shown and "with Your Name. " in shown
    p["seeds"][0]["title"] = "Airplane!"
    assert render.plain(render.field_segments("It {seed1_shared}.", p)).endswith("with Airplane!")
    p["seeds"][0]["title"] = "Paper Lanterns"
    assert render.plain(render.field_segments("It {seed1_shared}.", p)).endswith("with Paper Lanterns.")


def test_sources_rule_is_conditional_and_no_sources_still_passes():
    assert 'If {sources} is listed' in prompt.WHY_SYSTEM
    p = facts("lineage")
    p["sources"] = []
    assert "{sources}" not in prompt.why_view(p)["placeholders"]
    fields = {"main": "{pick} was {rank}.", "lineage": "{pick} {seed1_link}.", "selection": None, "gaps": None}
    assert "token_absent" not in check.check_why(fields, p, NAMES)


@pytest.mark.parametrize("text", ["Directed by Someone Else, it is calm.", "From the creator of a hit show.",
                                  "It is starring an ensemble.", "Written by a novelist, it drifts.",
                                  "The director keeps it quiet."])
def test_about_naming_a_person_is_withheld(text):
    assert "about_person" in check.check_about({"known": True, "about": text}, year=2021, names=NAMES)


def test_about_label_promises_a_comparison_only_with_seeds_on_v2():
    base = {"about_status": "ok", "about_text": "A calm film.", "about_label": "the desktop model (Qwen 3.6)",
            "created_at": 1_764_000_000.0}
    with_seeds = '{"seeds": [{"title": "Paper Lanterns"}]}'
    a = views_explain._about_part({**base, "prompt_version": 2, "based_on": with_seeds}, True)
    assert a["compares"] and "TMDB's overviews" in a["label"]
    assert not views_explain._about_part({**base, "prompt_version": 2, "based_on": '{"seeds": []}'}, True)["compares"]
    v1 = views_explain._about_part({**base, "prompt_version": 1, "based_on": with_seeds}, True)
    assert not v1["compares"] and "TMDB's overviews" not in v1["label"]
    assert not views_explain._about_part({**base, "prompt_version": 2, "based_on": "not json"}, True)["compares"]


@pytest.mark.parametrize("text", ["A struggling writer drifts through a harbour town.", "They sleep under the stars.",
                                  "An ageing actor returns home.", "A filmmaker loses her nerve."])
def test_about_character_jobs_and_ordinary_words_pass(text):
    assert check.check_about({"known": True, "about": text.replace("They", "Two drifters")}, year=2021, names=NAMES) == []


def test_about_label_untitled_seeds_and_unknown_film():
    from recommender.explainer.facts import UNTITLED
    base = {"about_status": "ok", "about_text": "A calm film.", "about_label": "x", "created_at": 1_764_000_000.0,
            "prompt_version": 2}
    untitled = '{"seeds": [{"title": "%s"}]}' % UNTITLED
    assert not views_explain._about_part({**base, "based_on": untitled}, True)["compares"]
    unknown = views_explain._about_part({**base, "about_status": "unknown_film",
                                         "based_on": '{"seeds": [{"title": "Paper Lanterns"}]}'}, True)
    assert not unknown["compares"] and "TMDB's overviews" not in unknown["label"]
