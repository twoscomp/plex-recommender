"""discord-ask T6: the deterministic router and the fixed lines (plan §2.4.1, spec A2, A6.11, A7.4, A10.3). No network."""

import pytest

from recommender.ask import texts
from recommender.ask.router import MAX_CHARS, Routed, clean, route

NAMES = ["Sam", "Priya", "Max", "Will", "Jordan Lee"]


def test_too_long_500():
    assert route("a" * MAX_CHARS) is None or route("a" * MAX_CHARS).kind != "too_long"
    assert route("a" * (MAX_CHARS + 1)).kind == "too_long"
    spaced = "word " * 99 + "end" + " " * 400               # 498 characters once whitespace is collapsed
    assert len(clean(spaced)) <= MAX_CHARS and (route(spaced) is None or route(spaced).kind != "too_long")


def test_empty_and_help():
    assert route("").kind == "empty" and route("   ").kind == "empty"
    for q in ("help", "HELP", "help?", "what can you do", "?"):
        assert route(q).kind == "help", q


def test_help_text_covers_kinds_ai_tmdb_linking_limits_owner_sees():
    h = texts.help_text(5, 20, 30)
    for must in ("Recommendations", "Title lists", "Is it here", "Requests", "Your requests",       # the five kinds
                 "Anything else about films and TV",                                                # + discuss (B6.6)
                 "AI model", "TMDB", "link", "Seerr", "5 questions per 10 minutes", "20 a day",
                 "owner can see", "30 days"):
        assert must in h, must
    assert h.count("•") == 6


@pytest.mark.parametrize("q,title,year", [
    ("request Paddington 2", "Paddington 2", None),
    ("Request Severance.", "Severance", None),
    ("please request Harbour Lights (1987)", "Harbour Lights", 1987),
    ("can you request \"Paper Lanterns\"?", "Paper Lanterns", None),
    ("request Blade Runner 2049", "Blade Runner 2049", None),            # a bare year in the title stays the title
])
def test_request_x_without_model(q, title, year):
    assert route(q) == Routed("request", title, year)


def test_add_isnt_a_request():
    assert route("add more horror to the list") is None                  # goes to the model, not a title lookup


@pytest.mark.parametrize("q,title", [
    ("is Severance on Plex?", "Severance"), ("Is Paper Lanterns on plex", "Paper Lanterns"),
    ("do we have Quiet Orbit?", "Quiet Orbit"), ("Do you have Lantern Street on Plex", "Lantern Street"),
    ("is Harbour Lights available", "Harbour Lights"), ("is there Salt and Ember here?", "Salt and Ember"),
])
def test_status_x_forms(q, title):
    r = route(q)
    assert r.kind == "status" and r.title == title


def test_status_with_year():
    assert route("is Harbour Lights (1987) on Plex?") == Routed("status", "Harbour Lights", 1987)


@pytest.mark.parametrize("q", ["my requests", "My requests?", "show my requests", "what are my requests",
                               "what have I requested", "what did i request", "all my requests"])
def test_my_requests_forms(q):
    assert route(q).kind == "my_requests"


@pytest.mark.parametrize("q", ["request those", "Request them!", "request all of them", "add these", "get both",
                               "request the first two", "please request it", "download all"])
def test_pronoun_request_points_to_buttons(q):
    assert route(q).kind == "pointer"


@pytest.mark.parametrize("q", ["what does <@123456789012345678> watch?", "recommend for Priya",
                               "something for Sam", "what does Sam watch", "films like Jordan Lee likes",
                               "what is Priya watching", "show me Sam's history", "hey @everyone"])
def test_other_person_line(q):
    assert route(q, NAMES).kind == "other_person"


@pytest.mark.parametrize("q", ["is Mad Max on Plex?", "what will I like tonight?", "something like Fury Road",
                               "recommend a heist film", "request Max", "films with Sam Neill"])
def test_other_person_no_false_hit_on_titles(q):
    r = route(q, NAMES)
    assert r is None or r.kind != "other_person", q


def test_model_questions_route_to_none():
    for q in ("what do I need to watch before Avengers: Doomsday?", "something cosy for tonight",
              "all the Mission Impossible films in order", "recommend a show like Severance"):
        assert route(q, NAMES) is None, q


def test_fixed_lines_are_present():
    assert texts.OTHER_PERSON == "I can only use your own viewing."
    assert "Seerr's notification settings" in texts.LINK_HINT and "owner" in texts.NO_SEERR
    assert texts.NOT_MEMBER.startswith("This bot only answers members")
    assert "{at}" in texts.LIMITED_AT and "{title}" in texts.NOT_FOUND


# ---- tester probes (T6 first pass) ----

@pytest.mark.parametrize("q,kind,title", [
    ("is Good Will Hunting on Plex?", "status", "Good Will Hunting"),        # a name inside a title
    ("do we have Will & Grace?", "status", "Will & Grace"),
    ("request Good Will Hunting", "request", "Good Will Hunting"),
    ("Is Al Capone on Plex", "status", "Al Capone"),
    ("is Dune: Part Two on Plex?", "status", "Dune: Part Two"),
    ("is the matrix on plex", "status", "the matrix"),
    ("Is Paddington on Plex??", "status", "Paddington"),
])
def test_titles_with_names_or_common_words(q, kind, title):
    r = route(q, NAMES + ["Al"])
    assert r is not None and (r.kind, r.title) == (kind, title)


@pytest.mark.parametrize("q", ["something for Sam", "what would Max like", "Sam's favourites",
                               "what about Priya's taste", "FOR PRIYA", "what does <@!123> like", "<@&99> picks"])
def test_other_person_more_phrasings(q):
    assert route(q, NAMES).kind == "other_person", q


def test_mention_wins_over_request_and_status():
    assert route("request <@123456789012345678>", NAMES).kind == "other_person"
    assert route("is @everyone on plex", NAMES).kind == "other_person"


def test_names_ignored_when_none_known_and_short_names_skipped():
    assert route("something for Sam") is None
    assert route("something for A", ["A", ""]) is None


def test_whitespace_collapsed_before_matching():
    assert route("  request \n  Paddington   2 ").title == "Paddington 2"
    assert route("MY   REQUESTS").kind == "my_requests"


def test_year_only_stripped_in_parentheses():
    assert route("request Blade Runner 2049").year is None      # bare number stays in the title
    assert route("request Heat (1995)") == Routed("request", "Heat", 1995)


@pytest.mark.parametrize("q", ["add Paddington", "download Paddington", "get me something scary", "request", "request ?",
                               "help me find a film", "status of Paddington", "what's on Plex"])
def test_not_a_title_command_goes_to_model(q):
    assert route(q, NAMES) is None, q


# Router gaps the T6 tester found; fixed after the T6 review.
@pytest.mark.parametrize("q", ["is it on plex?", "is that on plex", "do we have it", "have you got that"])
def test_pronoun_status_is_not_a_title_lookup(q):
    r = route(q)
    assert r is None or r.kind == "pointer"


@pytest.mark.parametrize("q", ["is there anything scary on plex", "do we have any horror films", "is there a good heist film",
                               "do you have any recommendations", "are there any new films on plex",
                               "have we got anything funny"])
def test_generic_availability_question_goes_to_model(q):
    r = route(q)
    assert r is None or r.open                    # open hint: the model when usable (T6 second review)


@pytest.mark.parametrize("q", ["Request those please", "request those two", "request both of those please"])
def test_pointer_with_trailing_words(q):
    assert route(q).kind == "pointer"


@pytest.mark.parametrize("q,title", [("can you request Paddington 2 for me", "Paddington 2"),
                                     ("please request Severance for me", "Severance")])
def test_request_for_me_suffix_stripped(q, title):
    assert route(q).title == title


@pytest.mark.parametrize("q", ["show me my requests", "my requests please", "list my requests please"])
def test_my_requests_polite_forms(q):
    assert route(q).kind == "my_requests"


@pytest.mark.parametrize("q", ["recommend for Sam tonight", "something Sam would like", "is Sam watching Severance"])
def test_other_person_with_trailing_words(q):
    assert route(q, NAMES).kind == "other_person"



# --- T6 review fixes ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("q", ["is there anything good to watch tonight?", "do you have any recommendations?",
                               "are there any good comedies on Plex?", "can you request something like Arrival",
                               "do we have anything like Arrival", "is there a sequel to Dune here",
                               "are the Skyfall Guardians films on the server?"])
def test_open_questions_go_to_the_model(q):
    r = route(q, NAMES)
    assert r is None or r.open, q


def test_names_checked_before_status():
    assert route("do we have anything for Priya?", NAMES).kind == "other_person"


@pytest.mark.parametrize("q,title,year", [("request The Last Duel", "The Last Duel", None),
                                          ("request The Last Kingdom", "The Last Kingdom", None),
                                          ("request The First Purge", "The First Purge", None),
                                          ("request It (2017)", "It", 2017),
                                          ("request Severance please", "Severance", None),
                                          ("request Good Will Hunting", "Good Will Hunting", None)])
def test_real_titles_not_taken_for_pronouns(q, title, year):
    assert route(q, NAMES) == Routed("request", title, year)


def test_first_last_counts_are_pointers():
    for q in ("request the first two", "request the last three films", "request the top 5", "request those two"):
        assert route(q).kind == "pointer", q


@pytest.mark.parametrize("q", ["something like Max", "a film for kids"])
def test_like_name_and_common_word_names_not_people(q):
    assert route(q, NAMES + ["Kids"]) is None or route(q, NAMES + ["Kids"]).kind != "other_person"


def test_curly_apostrophe():
    assert route("show me Sam’s history", NAMES).kind == "other_person"
    assert route("what’s my requests").kind == "my_requests"


@pytest.mark.parametrize("names", [["C.J."], ["Max (TV)"], ["a+b"], ["[x]"]])
def test_name_metacharacters_escaped(names):
    assert route(f"recommend for {names[0]}", names).kind == "other_person"
    assert route("recommend for CXJX", names) is None


def test_worst_case_500_chars_is_fast():
    import time
    many = [f"Name{i}" for i in range(300)]
    for q in ("is " + "x " * 248 + "?", "?!" * 250, "request " + "a " * 245, "do we have " + "the " * 120):
        t = time.monotonic()
        route(q, many)
        assert time.monotonic() - t < 0.5, q[:20]


@pytest.mark.parametrize("q", ["is Dune on Plex yet?", "is Severance on Plex now", "is Arrival on plex or not"])
def test_status_with_when_suffix(q):
    assert route(q).kind == "status"



@pytest.mark.parametrize("q,real", [("is There Will Be Blood on Plex?", "There Will Be Blood"),
                                    ("is Everything Everywhere All at Once on Plex?", "Everything Everywhere All at Once"),
                                    ("is What We Do in the Shadows on plex", "What We Do in the Shadows"),
                                    ("is A Minecraft Movie on Plex?", "A Minecraft Movie"),
                                    ("request Some Like It Hot", "Some Like It Hot"),
                                    ("request A Man for All Seasons", "A Man for All Seasons")])
def test_real_titles_with_stoplist_words_still_reach_a_lookup(q, real):
    """With the model down, the answer builder tries each capture: the real title is among them (A7.4)."""
    r = route(q, NAMES)
    assert r.kind in ("status", "request") and real in r.alts


def test_is_there_capture_both_ways():
    r = route("is there Salt and Ember here?")
    assert r.title == "Salt and Ember" and not r.open and "there Salt and Ember" in r.alts


def test_request_for_a_name_is_the_askers_request():
    assert route("request Paddington for Sam", NAMES) == Routed("request", "Paddington", None)
    assert route("request Dune for me please", NAMES) == Routed("request", "Dune", None)



def test_pronoun_in_any_capture_is_the_pointer():
    assert route("is it available on Plex?").kind == "pointer"
    assert route("is It (2017) available on Plex?").kind == "status"
