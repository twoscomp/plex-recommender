"""pick-explainer T6: token rendering and the grounding checks. Invented names and titles only."""

import copy
import json
from pathlib import Path

import pytest

from recommender.explain import SLOT_WORDS, SOURCE_WORDS
from recommender.explainer import check, render
from recommender.explainer.facts import LINK_WORDS

FIX = Path(__file__).parent / "fixtures" / "explainer" / "outputs"
WHY = json.loads((FIX / "why.json").read_text())
ABOUT = json.loads((FIX / "about.json").read_text())
NAMES = {"Marisol", "Teodor", "Juniper", "Okonkwo", "Bea", "Linnea", "Ferdinand", "Rosalind"}


def base() -> dict:
    return {
        "pick": {"title": "The Quiet Harbour", "year": 2021, "kind": "film", "library": "Movies", "reason": "r",
                 "overview": "o", "genres": ["Drama", "Mystery"], "language": "English"},
        "run": {"kind": "live run", "trigger": "the weekly scheduled run", "date": "2026-12-07"},
        "selection": {"rank": "9 of 41", "pick_order": 2, "slot": SLOT_WORDS["mmr"], "diversity_penalty": 0.0,
                      "chosen_over_higher_ranked": [], "top_factor": "TMDB recommendation links from seed titles",
                      "top_features": []},
        "sources": [{"source": SOURCE_WORDS["seed_recs"]}],
        "seeds": [
            {"ref": "S1", "title": "Paper Lanterns", "year": 2019, "weight": 0.4, "link": LINK_WORDS["forward"],
             "finished_by": ["Marisol", "Teodor", "Juniper", "Okonkwo", "Bea"], "engaged_by": ["Linnea"],
             "overview": "x", "genres": ["Drama", "Mystery"], "shared_genres": ["Drama", "Mystery"]},
            {"ref": "S2", "title": "Midnight Orchard", "year": 2018, "weight": 0.2, "link": LINK_WORDS["reverse"],
             "finished_by": [], "engaged_by": ["Ferdinand"], "overview": "y", "genres": ["Comedy"], "shared_genres": []},
        ],
        "seeds_others": 0, "seeds_recorded": True,
        "runners_up": [{"ref": "R1", "title": "Salt and Ember", "rank": 3}, {"ref": "R2", "title": "The Glass Meridian", "rank": 12}],
        "rules": [], "multipliers": "feedback multipliers not active yet", "gaps": [],
    }


def _no_seeds(p, source_key, note=None):
    p["seeds"], p["sources"] = [], [{"source": SOURCE_WORDS[source_key]}]
    p["seeds_note"] = note or f"no seed titles led here: found by {SOURCE_WORDS[source_key]}"
    return p


def facts(variant: str) -> dict:
    p = base()
    sel = p["selection"]
    if variant == "lineage":
        pass
    elif variant in ("new_release", "new_release_ahead"):
        _no_seeds(p, "new_release")
        sel["slot"], sel["top_factor"] = SLOT_WORDS["new_release"], "how recent it is"
        if variant == "new_release_ahead":
            sel["chosen_over_higher_ranked"] = ["R1"]
    elif variant == "diversity":
        sel["rank"], sel["chosen_over_higher_ranked"], sel["diversity_penalty"] = "14 of 41", ["R1"], 0.12
    elif variant == "llm":
        _no_seeds(p, "llm")
        p["sources"] = [{"source": SOURCE_WORDS["llm"], "llm_note": "a slow-burn coastal mystery"}]
    elif variant in ("discover", "trending", "anticipated"):
        _no_seeds(p, variant)
    elif variant == "pin":
        _no_seeds(p, "pin")
        sel.update(rank="not ranked: pinned by an owner rule (it wasn't among the scored titles)", pick_order=1,
                   slot=SLOT_WORDS["pin"], top_factor=None)
        p["rules"] = [{"kind": "pin", "date": "2026-12-02", "effect": "pinned into this run"}]
    elif variant == "multi_source":
        p["sources"] += [{"source": SOURCE_WORDS["trending"]},
                         {"source": SOURCE_WORDS["llm"], "llm_note": "fans of harbour mysteries"}]
    elif variant == "title_it":
        p["pick"]["title"] = "It"
    elif variant == "lineage_skipped_pin":
        p["rules"] = [{"kind": "pin", "date": "2026-12-02",
                       "effect": "skipped: already picked (it was picked anyway, as an ordinary pick)"}]
    elif variant == "partial_lineage":
        p["seeds"], p["seeds_recorded"] = [], False
        p["seeds_note"] = "seed weights not recorded for this run"
        p["gaps"] = ["seed weights not recorded for this run"]
        sel["top_factor"], sel["features_note"] = None, "feature weights not recorded for this run"
    else:
        raise KeyError(variant)
    return p



def why(fields, p, names=NAMES):
    """check_why for a test about one rule: when the facts have seeds and the text names none, a neutral seed
    line is added (as in the fixtures), so the source-coverage rule doesn't mask the rule under test."""
    if isinstance(fields, dict) and p["seeds"] and "lineage" not in fields and all(isinstance(v, (str, type(None))) for v in fields.values()):
        seed_titles = {s["title"] for s in p["seeds"]}
        segs = render.render_why(fields, p)
        segs = segs[:len(segs) - len(render.viewer_lines(p))]     # code's viewer lines aren't the model's text
        if not any(k == "title" and t in seed_titles for k, t in segs):
            fields = {**fields, "lineage": "{pick} {seed1_link}."}
    return check.check_why(fields, p, names)

GOOD = {c["name"]: c for c in WHY["good"]}


@pytest.mark.parametrize("name", ["lineage", "new_release", "diversity", "llm", "discover", "trending", "anticipated",
                                  "pin", "multi_source", "partial_lineage"])
def test_good_outputs_pass(name):
    c = GOOD[name]
    p = facts(c["facts"])
    assert check.check_why(c["fields"], p, NAMES) == []
    text = render.plain(render.render_why(c["fields"], p))
    assert "{" not in text and "}" not in text and text.strip()


@pytest.mark.parametrize("case", WHY["bad"], ids=[c["name"] for c in WHY["bad"]])
def test_bad_outputs_withheld_with_their_codes(case):
    assert check.check_why(case["fields"], facts(case["facts"]), NAMES) == case["expect"]


@pytest.mark.parametrize("case", ABOUT["good"], ids=[c["name"] for c in ABOUT["good"]])
def test_good_about_passes(case):
    assert check.check_about(case["answer"], year=case["year"], names=NAMES) == []


@pytest.mark.parametrize("case", ABOUT["bad"], ids=[c["name"] for c in ABOUT["bad"]])
def test_bad_about_withheld(case):
    assert check.check_about(case["answer"], year=case["year"], names=NAMES) == case["expect"]


def test_corpus_covers_every_code():
    """Every code has a failing fixture whose result is exactly that code set (non-vacuous: the good corpus
    passes, so each code is earned by its own fixture)."""
    seen = {code for c in WHY["bad"] + ABOUT["bad"] for code in c["expect"]}
    assert seen == set(check.CODE_WORDS)
    assert all(c["expect"] for c in WHY["bad"] + ABOUT["bad"])


def test_fields_joined_in_order():
    p = facts("lineage")
    fields = {"gaps": None, "selection": "It was {rank}.", "lineage": "{pick} {seed2_link}.", "main": "{pick} came first."}
    assert render.plain(render.render_why(fields, p)) == (
        "The Quiet Harbour came first. The Quiet Harbour lists Midnight Orchard among its TMDB recommendations."
        " It was ranked 9th of 41 in Movies."
        # code's viewer sentences come last, after everything the model wrote (T6 re-review)
        " Marisol, Teodor, Juniper and 2 others finished Paper Lanterns. Linnea started or requested Paper Lanterns."
        " Ferdinand started or requested Midnight Orchard.")


def test_no_seed_fixed_sentence():
    p = facts("new_release")
    fields = {"main": "{pick} filled {slot}.", "lineage": "Anything at all.", "selection": "It was {rank}."}
    text = render.plain(render.render_why(fields, p))
    assert text == ("The Quiet Harbour filled the new-release slot. It wasn't picked because of anything people here"
                    " watched. It was ranked 9th of 41 in Movies.")
    assert check.check_why(fields, p, NAMES) == []                  # the dropped lineage isn't checked or shown
    partial = facts("partial_lineage")                              # seeds not recorded: never the fixed sentence
    text = render.plain(render.render_why({"main": "{pick} was {rank}."}, partial))
    assert render.NO_SEED_SENTENCE not in text


def test_viewer_name_in_free_text_withheld():
    p = facts("lineage")
    assert "viewer_free" in why({"main": "{pick} is a good one for Teodor."}, p, NAMES)
    assert "viewer_free" in why({"main": "{pick} is a good one for Rosalind."}, p, NAMES)   # not in the payload
    assert why({"main": "{pick} {seed1_link}."}, p, NAMES) == []          # names come only in code's closing lines
    assert why({"main": "{pick} {seed1_link}.", "lineage": "{seed1_finished}."}, p, NAMES) == ["token_unknown"]
    p2 = facts("llm")
    p2["sources"][0]["llm_note"] = "one for Rosalind"                # a name in code text (the LLM note)
    assert why({"main": "{pick} was suggested by the LLM: {llm_note}."}, p2, NAMES) == ["viewer_free"]


def test_viewer_lines_only_for_recorded_viewers():
    p = facts("lineage")
    assert render.token("seed1_finished", p) is render.UNKNOWN and render.token("seed2_engaged", p) is render.UNKNOWN
    lines = render.plain(render.viewer_lines(p))
    assert "finished Midnight Orchard" not in lines                 # seed 2 has no finishers
    assert "Linnea started or requested Paper Lanterns." in lines


def test_engaged_never_watched():
    segs = render.viewer_lines(facts("lineage"))
    text = render.plain(segs)
    assert "Ferdinand started or requested Midnight Orchard." in text and "watched" not in text
    assert ("viewers", "Ferdinand started or requested ") in segs


def test_sentiment_words_withheld():
    p = facts("lineage")
    for w in ("loved", "liked", "enjoyed", "adored", "hooked on", "a favourite of", "fans of"):
        assert "verb" in why({"main": f"{{pick}} is for those who {w} {{seed1}}."}, p, NAMES), w


def test_number_not_in_facts_withheld():
    p = facts("lineage")
    for text, code in (("{pick} came from 2 titles.", "digit"), ("{pick} was in the top 10.", "digit"),
                       ("{pick} came from four titles.", "number_word"), ("{pick} was third.", "number_word"),
                       ("{pick} was about a dozen places up.", "number_word")):
        assert why({"main": text}, p, NAMES) == [code], text
    assert why({"main": "{pick} is one more."}, p, NAMES) == []     # "one" is not a count claim


def test_unknown_title_withheld():
    p = facts("lineage")
    for text in ("{pick} follows Knives Out.", "{pick} is directed by Rian Johnson.", "{pick} follows Salt and Ember.",
                 "{pick} is a *slow* mystery.", "{pick} is a ‘slow’ mystery."):
        assert why({"main": text}, p, NAMES) == ["title_free"], text
    for text in ("{pick} is a Drama in English.", "{pick} joined the Movies library on TMDB.",
                 "{pick} mixes Science Fiction and Mystery."):
        assert why({"main": text}, p, NAMES) == [], text


CLAIMS = {"pin": "claim_pin", "new_release": "claim_new_release", "trending": "claim_trending", "llm": "claim_llm",
          "variety": "claim_variety", "anticipated": "claim_anticipated", "discover": "claim_discover",
          "seed_link": "claim_seed_link", "rule": "claim_rule"}
BAD = {c["name"]: c for c in WHY["bad"]}


@pytest.mark.parametrize("kind", list(CLAIMS))
def test_claim_without_fact_withheld(kind):
    c = BAD[CLAIMS[kind]]
    assert check.check_why(c["fields"], facts(c["facts"]), NAMES) == ["claim"]


def test_variety_needs_regular_slot_and_a_reason():
    p = facts("lineage")
    fields = {"main": "{pick} was chosen for variety."}
    assert why(fields, p) == ["claim"]
    p["selection"]["diversity_penalty"] = 0.05                    # a penalty alone is enough (spec E2.3)
    assert why(fields, p) == []
    p["selection"]["diversity_penalty"], p["selection"]["chosen_over_higher_ranked"] = 0.0, ["R1"]
    assert why(fields, p) == []
    assert check.check_why(BAD["claim_variety_slot"]["fields"], facts("new_release_ahead"), NAMES) == ["claim"]


def test_similarity_without_shared_genres_withheld():
    p = facts("lineage")
    assert why({"main": "{pick} resembles {seed1}."}, p, NAMES) == ["similarity"]
    assert why({"main": "{pick} is in the vein of {seed2}."}, p, NAMES) == ["similarity"]
    assert check.check_why(GOOD["similar_with_shared"]["fields"], p, NAMES) == []


def test_tmdb_link_wording():
    p = facts("lineage")
    assert render.plain(render.token("seed1_link", p)) == "is recommended from Paper Lanterns on TMDB"
    assert render.plain(render.token("seed2_link", p)) == "lists Midnight Orchard among its TMDB recommendations"
    p["seeds"][0]["link"] = LINK_WORDS["both"]
    assert render.plain(render.token("seed1_link", p)) == (
        "is recommended from Paper Lanterns on TMDB and lists it among its own TMDB recommendations")
    for kind in ("forward", "reverse", "both"):                     # every form reads after the title
        p["seeds"][0]["link"] = LINK_WORDS[kind]
        assert why({"main": "{pick} {seed1_link}."}, p) == []


def test_raw_keys_withheld():
    p = facts("lineage")
    for text in ("{pick} won on seed_affinity.", "{pick} won the mmr pass.", "{pick} had a high pick_rank."):
        assert why({"main": text}, p, NAMES) == ["raw_key"], text


def test_main_reason_not_top_factor_withheld():
    p = facts("lineage")
    assert why({"main": "{pick} stood out on vote-weighted TMDB rating."}, p, NAMES) == ["main_factor"]
    assert why({"main": "{pick} stood out on {top_factor}."}, p, NAMES) == []
    p["selection"]["top_factor"] = None                            # weights not recorded: no factor to name
    assert why({"main": "{pick} stood out on {top_factor}."}, p, NAMES) == ["token_absent"]


def test_shape_length_newline_bullets():
    p = facts("lineage")
    # 3 title words + n + the 10-word seed line the helper adds (code's viewer lines don't count)
    assert why({"main": "{pick}" + " fits" * 117 + "."}, p, NAMES) == []
    assert why({"main": "{pick}" + " fits" * 118 + "."}, p, NAMES) == ["shape"]
    assert why({"main": "{pick} {seed1_link}"}, p, NAMES) == ["shape"]        # a field must end its sentence
    for text in ("{pick}.\nNext.", "# {pick}", "* {pick}", "1. {pick}"):
        assert "shape" in why({"main": text}, p, NAMES), text      # "*" is also emphasis markup
    assert check.check_why("not a dict", p, NAMES) == ["shape"]
    assert why({"lineage": "{seed1}."}, p, NAMES) == ["shape"]


def test_three_names_then_others():
    p = facts("lineage")
    assert "Marisol, Teodor, Juniper and 2 others finished Paper Lanterns." in render.plain(render.viewer_lines(p))
    p["seeds"][0]["finished_by"] = ["Marisol", "Teodor"]
    assert "Marisol and Teodor finished Paper Lanterns." in render.plain(render.viewer_lines(p))


def test_gap_wording_from_facts():
    assert check.check_why(GOOD["partial_lineage"]["fields"], facts("partial_lineage"), NAMES) == []
    assert check.check_why(BAD["gap_without_gaps"]["fields"], facts("lineage"), NAMES) == ["gap"]
    p = facts("partial_lineage")                                    # seeds not recorded: no "nothing people watched"
    assert render.NO_SEED_SENTENCE not in render.plain(render.render_why(GOOD["partial_lineage"]["fields"], p))


def test_about_names_viewer_withheld():
    assert check.check_about({"known": True, "about": "A mystery for Linnea."}, year=2021, names=NAMES) == ["about_viewer"]


def test_about_engine_words_withheld():
    for w in ("seed", "picked", "recommended", "score", "ranked", "rule", "pinned", "trending", "LLM", "viewers",
              "people here", "finished"):
        assert "about_engine" in check.check_about({"known": True, "about": f"A mystery, {w} here and there."},
                                                   year=2021, names=NAMES), w


def test_about_unknown_film_fixed_sentence():
    assert render.render_about({"known": False}) == "The model has no description of this title."
    assert check.check_about({"known": False}, year=2021, names=NAMES) == []
    assert render.render_about({"known": True, "about": "A  quiet\tdrama."}) == "A quiet drama."


def test_about_wrong_year_withheld():
    assert check.check_about({"known": True, "about": "A 1987 mystery."}, year=2021, names=NAMES) == ["about_year"]
    assert check.check_about({"known": True, "about": "A 2022 mystery."}, year=2021, names=NAMES) == []
    assert check.check_about({"known": True, "about": "A 1987 mystery."}, year=None, names=NAMES) == []


def test_rule_and_ordinals_rendered():
    p = facts("pin")
    assert render.plain(render.token("rule1", p)) == "pinned into this run (owner rule: pin, 2 Dec)"
    assert [render.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 101, 111)] == [
        "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "101st", "111th"]
    q = facts("diversity")
    assert render.plain(render.token("higher_ranked", q)) == "ahead of a higher-ranked title, Salt and Ember"
    q["selection"]["chosen_over_higher_ranked"] = ["R1", "R2"]
    assert render.plain(render.token("higher_ranked", q)) == "ahead of 2 higher-ranked titles, such as Salt and Ember"


def test_titles_are_title_segments():
    segs = render.render_why({"main": "{pick} came from {seed1}."}, facts("lineage"))
    assert ("title", "The Quiet Harbour") in segs and ("title", "Paper Lanterns") in segs


def test_known_names_from_db(tmp_path):
    from test_replay import recorded_run
    d, run, live = recorded_run(tmp_path)
    names = check.known_names(d, run)
    recorded = {r[0] for r in d.conn.execute("SELECT user_name FROM seed_user WHERE run_id = ?", (run,))}
    assert recorded and recorded <= names


def test_describe_every_code():
    assert check.describe(sorted(check.CODE_WORDS)) and all(check.describe([c])[0] != c for c in check.CODE_WORDS)


def test_inputs_not_mutated():
    p, f = facts("lineage"), dict(GOOD["lineage"]["fields"])
    before = copy.deepcopy((p, f))
    check.check_why(f, p, NAMES)
    render.render_why(f, p)
    assert (p, f) == before


# ---- adversarial probes (tester pass on T6) -------------------------------------------------------------------

def _codes(text, payload=None, **kw):
    return why({"main": text, **kw}, payload or facts("lineage"), NAMES)


@pytest.mark.parametrize("text", ["{pick} is for Marisol.", "{pick} is for Marisol's household.",
                                  "{pick} suits Marisol’s taste.", "{pick} for Marisol-Ann.", "Okonkwo's pick.",
                                  "{pick} suits Marisol, Teodor and Bea."])
def test_viewer_names_possessive_and_punctuated_withheld(text):
    assert "viewer_free" in _codes(text)


def test_viewer_name_inside_a_longer_word_is_not_a_name():
    assert _codes("Marisolia is a fine word.") == []                # word-bounded: no false withhold


@pytest.mark.parametrize("text", ["{pick} is for marisol.", "{pick} is for MARISOL.", "{pick} suits Marísol.",
                                  "{pick} suits Mari​sol.", "{pick} suits Ｍarisol."])
def test_viewer_name_disguised_should_be_withheld(text):
    assert "viewer_free" in _codes(text)


@pytest.mark.parametrize("text", ["Rian Johnson directed {pick}.", "{pick} is by Rian Johnson.", "{pick} echoes Knives Out.",
                                  "{pick} follows PAPER LANTERNS.", "Paper Lanterns fits.", "the Quiet Harbour."])
def test_titles_and_names_in_free_text_withheld(text):
    assert "title_free" in _codes(text)


@pytest.mark.parametrize("text", ["{pick} is like paper lanterns.", "{pick} was directed by Villeneuve.",
                                  "Villeneuve directed {pick}.", "Rian directed this.", "{pick} is like Paper-Lanterns."])
def test_lowercase_title_or_single_name_should_be_withheld(text):
    assert "title_free" in _codes(text)


@pytest.mark.parametrize("text", ["It has twenty-one reasons.", "{pick} is twenty one.", "{pick} is a TWO.",
                                  "{pick} is third-best.", "{pick} is 𝟐 titles.", "{pick} is ٢ titles."])
def test_number_words_hyphens_and_unicode_digits_withheld(text):
    assert {"digit", "number_word"} & set(_codes(text))


@pytest.mark.parametrize("text", ["a couple of reasons.", "{pick} is thirty-one.", "{pick} hundred", "{pick} twice.",
                                  "{pick} is ② titles.", "{pick} is ½ way."])
def test_other_number_forms_should_be_withheld(text):
    assert {"digit", "number_word"} & set(_codes(text))


def test_order_words_are_number_claims_but_one_is_not():
    assert _codes("{pick} is the one to try.") == []
    for text in ("{pick} came in first.", "{pick} came once more."):    # an order or count: only {order}/{rank} say it
        assert _codes(text) == ["number_word"], text


@pytest.mark.xfail(strict=True, reason="a name split by a space (\"Mari sol\") isn't matched: recorded limit")
def test_name_split_by_a_space_is_a_known_limit():
    assert "viewer_free" in _codes("{pick} suits Mari sol.")


@pytest.mark.parametrize("text", ["{pick} is a „slow“ mystery.", "{pick} is a “slow” mystery.", "{pick} is a ‘slow’ one.",
                                  '{pick} is a "slow" one.', "{pick} is a `slow` one."])
def test_quote_marks_withheld(text):
    assert _codes(text) == ["title_free"]


@pytest.mark.parametrize("text", ["{pick} is a «slow» mystery.", "{pick} is a ＂slow＂ mystery."])
def test_other_quote_marks_should_be_withheld(text):
    assert _codes(text) == ["title_free"]


@pytest.mark.parametrize("text,code", [("{Pick} is good.", "token_unknown"), ("{PICK} is good.", "token_unknown"),
                                       ("{seed0} is good.", "token_unknown"), ("{seed10} is good.", "token_unknown"),
                                       ("{runner0} is good.", "token_unknown"), ("{runner9} is good.", "token_absent"),
                                       ("{seed3} is good.", "token_absent"), ("{seed1_nope} is good.", "token_unknown"),
                                       ("{rule1} is good.", "token_absent")])
def test_token_forms(text, code):
    assert _codes(text) == [code]


def test_valid_runner_token_passes_and_renders_a_title():
    assert _codes("{runner1} came close.") == []
    assert ("title", "Salt and Ember") in render.render_why({"main": "{runner1} came close."}, facts("lineage"))
    assert _codes("{runner1} was higher ranked.") == ["claim"]     # these facts record no title it was chosen over


def test_spaced_token_should_not_reach_the_page():
    fields = {"main": "{ pick } came first."}
    p = facts("lineage")
    assert check.check_why(fields, p, NAMES) or "{" not in render.plain(render.render_why(fields, p))


def test_field_that_is_only_a_token():
    p = facts("lineage")
    assert _codes("{pick}") == ["claim", "shape"]                   # no sentence end (and, ended, a fragment)
    assert _codes("{pick}.") == ["claim"]                           # a title alone is a fragment
    assert render.plain(render.render_why({"main": "{pick}"}, p)).startswith("The Quiet Harbour Marisol")
    assert _codes("{seed1_finished}.") == ["token_unknown"]         # viewers are code's lines, not tokens
    assert render.plain(render.render_why({"main": "{pick}", "selection": "{rank}"}, p)).startswith(
        "The Quiet Harbour ranked 9th of 41 in Movies Marisol")
    assert why({"main": "{pick} {seed3}."}, p, NAMES) == ["claim", "token_absent"]     # titles only: a fragment
    assert why({"main": "   "}, p, NAMES) == ["shape"]


def test_title_that_is_a_common_word_over_withholds_in_free_text():
    """Recorded, not fixed: the title check is a case-sensitive whole-word match, so a pick titled "Up" withholds
    free text with a capital "Up"; lowercase "up" is fine. The cost is a retry, by design (check.py docstring)."""
    p = facts("lineage")
    p["pick"]["title"] = "Up"
    assert _codes("{pick} is up next.", p) == []
    assert _codes("It went up.", p) == []
    assert _codes("Up next is {pick}.", p) == []                   # one-word titles: mid-sentence only (T6 review)
    assert _codes("{pick} moved Up a place.", p) == ["title_free"]
    p["pick"]["title"] = "It"
    assert _codes("It fits {seed1}.", p) == []


def test_seed_title_containing_a_viewer_name():
    p = facts("lineage")
    p["seeds"][0]["title"] = "Marisol and Teodor"
    assert _codes("{pick} {seed1_link}, and it {seed1_shared}.", p) == []   # the title in its token is fine
    assert "viewer_free" in _codes("{pick} is for Marisol.", p)
    assert "title_free" in _codes("{pick} came from Marisol and Teodor.", p)
    p["seeds"][0]["title"] = "Bea"
    assert _codes("{pick} came from {seed1}.", p) == []
    assert {"viewer_free", "title_free"} <= set(_codes("{pick} suits Bea.", p))


def test_no_seed_sentence_is_never_checked_as_model_text():
    p = facts("new_release")
    assert why({"main": "{pick} filled {slot}."}, p, NAMES) == []
    segs = render.render_why({"main": "{pick} filled {slot}."}, p)
    assert ("code", render.NO_SEED_SENTENCE) in segs
    # the sentence itself would trip no_seed, verb and the "people here" rule if it were model text
    assert {"people", "verb"} <= set(_codes(render.NO_SEED_SENTENCE, p))
    # the model's own lineage field is dropped, and so is never checked, whatever it says
    bad = {"main": "{pick} filled {slot}.", "lineage": "3 friends watched {seed1}. Teodor loved it."}
    assert check.check_why(bad, p, NAMES) == []
    assert "Teodor" not in render.plain(render.render_why(bad, p))
    # but the model's own no-seed talk in an *used* field is still withheld
    assert "no_seed" in _codes("{pick} filled {slot}, from seeds.", p)


def test_partial_lineage_never_gets_the_fixed_sentence_and_lineage_text_is_checked():
    p = facts("partial_lineage")
    assert render.NO_SEED_SENTENCE not in render.plain(render.render_why({"main": "{pick} was {rank}.",
                                                                           "lineage": "Seeds are missing."}, p))


MULTI_BAD = [
    ("{pick} was trending this week.", "mentions trending only; seed recs and the LLM are also sources"),
    ("{pick} was chosen.", "names no source at all"),
]


@pytest.mark.parametrize("text", [t for t, _ in MULTI_BAD], ids=["one_of_three", "none"])
def test_each_source_named_when_several(text):
    assert why({"main": text}, facts("multi_source"), NAMES)


def test_multi_source_good_output_names_each_and_passes():
    c = GOOD["multi_source"]
    text = " ".join(v for v in c["fields"].values() if v)
    assert "trending" in text.lower() and "LLM" in text and "{seed" in text
    assert check.check_why(c["fields"], facts("multi_source"), NAMES) == []


@pytest.mark.parametrize("text", [
    "{pick} is a Japanese drama.", "It's an anime.", "{pick} is a Korean Drama.",
    "It was selected as a mystery.", "{pick} is a slow-burn thriller.", "{pick} fits Drama and Mystery.",
    "It won on TMDB rating.", "A TV series.",
    "It's from the Movies library.", "Overall, it scored well.", "{pick} was recommended from {seed1}.",
    "{pick}'s a good one.", "{pick} (a drama).", "{pick}: a mystery.", "Next, {pick} fits."])
def test_reasonable_text_is_not_withheld(text):
    assert _codes(text) == []


@pytest.mark.parametrize("text,code", [("{pick} sits in the New Release slot.", "claim"),
                                       ("{pick} fits the household's genres.", "people"),
                                       ("{pick} showed up on Friday.", "title_free"),   # no dates of its own
                                       ("In March it appeared.", "title_free"), ("Picked this week.", "claim"),
                                       ("It fits Sci-Fi fans.", "verb"), ("Not a fan pick.", "verb")])
def test_withheld_for_the_right_reason(text, code):
    assert code in _codes(text)


def test_new_release_capitalised_is_also_title_free_on_a_new_release_pick():
    """Recorded over-withhold: "New Release" (capitalised, two words) isn't in the caps allowlist even where the
    new-release slot is real; lowercase "new release" passes."""
    p = facts("new_release")
    assert _codes("{pick} filled the new release slot.", p) == []
    assert _codes("{pick} filled the New Release slot.", p) == ["title_free"]


def test_llm_note_with_a_viewer_name_withheld_but_otherwise_not_text_checked():
    p = facts("llm")
    p["sources"][0]["llm_note"] = "in 2019 a film like Knives Out, with 3 twists"      # code text: no free-text checks
    assert why({"main": "{pick} was suggested by the LLM: {llm_note}."}, p, NAMES) == []
    p["sources"][0]["llm_note"] = "good for Teodor's evening"
    assert why({"main": "{pick} was suggested by the LLM: {llm_note}."}, p, NAMES) == ["viewer_free"]
    p["sources"][0]["llm_note"] = "not recorded"
    assert why({"main": "{llm_note}."}, p, NAMES) == ["source_missing", "token_absent"]   # the LLM goes unmentioned


def test_about_probes():
    assert check.check_about({"known": True, "about": "A drama set in the 1990s."}, year=2021, names=NAMES) == []   # no 4-digit year
    assert check.check_about({"known": True, "about": "A quiet drama."}, year=2021, names=NAMES) == []
    assert check.check_about({"known": True, "about": "A drama for {title}."}, year=2021, names=NAMES) == ["about_shape"]
    assert check.check_about({"known": True, "about": "x " * (check.ABOUT_MAX_WORDS + 1)}, year=2021, names=NAMES) == ["about_shape"]
    assert check.check_about({"known": "yes", "about": "x"}, year=2021, names=NAMES) == ["about_shape"]
    assert check.check_about({"known": True, "about": "  "}, year=2021, names=NAMES) == ["about_shape"]
    assert check.check_about({"known": True, "about": "Linnea's favourite."}, year=2021, names=NAMES) == ["about_viewer"]


# --- T6 review round ---------------------------------------------------------------------------------

def test_part_of_a_multi_word_name_is_the_name():
    names = {"Marisol Vega", "Al"}
    p = facts("lineage")
    assert "viewer_free" in why({"main": "{pick} is one for Marisol."}, p, names)
    assert "viewer_free" in why({"main": "{pick} is one for VEGA."}, p, names)
    assert "viewer_free" not in why({"main": "{pick} is al dente."}, p, names)     # short names: only as written
    assert check.check_about({"known": True, "about": "A drama Marisol would pick."}, year=2021, names=names) \
        == ["about_engine", "about_viewer"]


def test_present_tense_and_pronouns_withheld():
    p = facts("lineage")
    assert why({"main": "{pick} is for anyone who would enjoy {seed1}."}, p) == ["people", "verb"]
    for verb in ("loves", "likes", "watches", "finishes", "saw", "seen", "viewed", "binged", "rewatched"):
        assert "verb" in why({"main": f"{{pick}} was {verb} a lot."}, p), verb


def test_pin_slot_renders_exactly():
    p = facts("pin")
    assert render.plain(render.render_why({"main": "It sits in {slot}."}, p)).startswith("It sits in the owner's pin slot. ")
    assert render.plain(render.render_why({"main": "It sits in {slot}."}, facts("lineage"))).startswith("It sits in the regular slot. ")


def test_suggested_at_sentence_start_and_lowercase_llm():
    p = facts("lineage")
    assert why({"main": "Suggested for this week, {pick} {seed1_link}."}, p) == ["claim"]
    assert why({"main": "{pick} came via the llm."}, p) == ["claim"]
    assert why({"main": "{pick} {seed1_link}. AI chose it."}, p) == ["claim"]
    assert why({"main": "{pick} {seed1_link}, and the tai chi scene."}, p) == []    # "ai" inside words isn't AI


def test_partial_lineage_seed_recs_source_words_pass():
    """Old (backfilled) picks: SOURCE_WORDS verbatim must pass when the seed_recs source is recorded, even with
    no seed details (T6 review): the model still can't name a seed, a viewer or a verb."""
    p = facts("partial_lineage")
    assert why({"main": "{pick} was recommended from a seed title.", "gaps": "Not everything was kept: {gaps}."}, p) == []


def test_gaps_token_renders_the_recorded_gaps_only():
    p = facts("partial_lineage")
    text = render.plain(render.render_why({"main": "{pick} was {rank}.", "gaps": "Not everything was kept: {gaps}."}, p))
    assert text.endswith("Not everything was kept: seed weights not recorded for this run; feature weights not recorded for this run.")
    assert why({"main": "{pick} was {rank}.", "gaps": "{gaps}."}, facts("lineage")) == ["gap", "token_absent"]


def test_findings_name_the_words_for_the_retry():
    p = facts("lineage")
    found = check.findings_why({"main": "{pick} {seed1_link}, and Rian Johnson loved it."}, p, NAMES)
    lines = check.describe_findings(found)
    assert any("“loved”" in l for l in lines) and any("“Rian”" in l for l in lines)
    assert check.check_why({"main": "{pick} {seed1_link}, and Rian Johnson loved it."}, p, NAMES) == ["title_free", "verb"]


def test_about_people_words_withheld():
    for text in ("Popular with the household.", "A film the friends here like.", "On Plex since spring."):
        assert "about_engine" in check.check_about({"known": True, "about": text}, year=2021, names=NAMES), text


def test_every_code_has_plain_words():
    assert set(check.describe(sorted(check.CODE_WORDS))) == set(check.CODE_WORDS.values())


# --- T6 re-review ------------------------------------------------------------------------------------

@pytest.mark.parametrize("username", ["the.cool.dude", "movies_fan", "anime_lover", "drama queen", "The Dude"])
def test_ordinary_usernames_dont_withhold_everything(username):
    names = NAMES | {username}
    for case in WHY["good"]:
        assert check.check_why(case["fields"], facts(case["facts"]), names) == [], (username, case["name"])
    assert check.check_about(ABOUT["good"][0]["answer"], year=2021, names=names) == []


def test_a_username_typed_in_full_is_still_a_name():
    p = facts("lineage")
    assert "viewer_free" in why({"main": "{pick} suits the.cool.dude."}, p, NAMES | {"the.cool.dude"})
    assert "viewer_free" in why({"main": "{pick} suits movies_fan."}, p, NAMES | {"movies_fan"})


def test_rendered_text_is_the_checked_text():
    """Fullwidth braces or a zero-width space inside a token: checked as the token and shown as the title, never
    as literal braces (render and check both work on the normalised text)."""
    p = facts("lineage")
    for main in ("｛pick｝ {seed1_link}.", "{pi​ck} {seed1_link}."):
        assert check.check_why({"main": main}, p, NAMES) == []
        assert render.plain(render.render_why({"main": main}, p)).startswith("The Quiet Harbour is recommended")


def test_sources_not_satisfied_by_runner_titles_or_the_llm_note():
    p = facts("llm")
    p["sources"].append({"source": SOURCE_WORDS["anticipated"]})
    p["runners_up"] = [{"ref": "R1", "title": "Harbour Sequel", "rank": 3}]
    p["sources"][0]["llm_note"] = "an anticipated sequel"
    fields = {"main": "{pick} was suggested by the LLM: {llm_note}. {runner1} came close."}
    assert check.check_why(fields, p, NAMES) == ["source_missing"]


def test_viewer_lines_come_last_and_nothing_follows():
    segs = render.render_why({"main": "{pick} {seed1_link}.", "gaps": None}, facts("lineage"))
    assert segs[-1] == ("code", ".") and segs[-2] == ("title", "Midnight Orchard")


@pytest.mark.parametrize("text", ["{pick} {seed1_link}. {seed2} is a staple here.", "{pick} {seed1_link}. {seed2} drew a crowd.",
                                  "{pick} {seed1_link}. {seed2} has a following."])
def test_implied_audience_words_withheld(text):
    assert "people" in why({"main": text}, facts("lineage"))


def test_viewer_token_past_the_seeds_says_viewers_are_code():
    assert why({"main": "{pick} {seed1_link}.", "lineage": "{seed3_finished}."}, facts("lineage")) == ["token_unknown"]
