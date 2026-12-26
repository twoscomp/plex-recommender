"""A franchise question's target is kept only when the question names that title (model.target_named; owner's
Charlie Brown questions, 2026-12-25, and the review's false drops). No network."""

import httpx
import pytest
from test_explain_client import KEY, Recorder, chat

from recommender.ask import model as m
from recommender.ask.model import AskModel, target_named
from recommender.explainer.client import LiteLlm


@pytest.mark.parametrize("question,title,franchise", [
    ("what do I nee dto watch before Avengers: Doomsday?", "Avengers: Doomsday", "Avengers"),   # stored (prod)
    ("as a dune superfan ... is there any other content I can watch before part 3 comes out?", "Dune: Part Three",
     "Dune"),
    ("Charlie Brown Christmas special and anything related", "A Charlie Brown Christmas", "Peanuts"),
    ("before doomsady?", "Avengers: Doomsday", "The Avengers Collection"),                     # a typo
    ("before Endgame", "Avengers: Endgame", "Avengers"),                                       # one part
    ("before the new Dune", "Dune: Part Three", "Dune"),                                       # sequel marker
    ("is Dune 2 any good", "Dune: Part Two", "Dune"),
    ("is the office on plex", "The Office (US)", "The Office"),                                # a qualifier
    ("before empire strikes back", "Star Wars: Episode V - The Empire Strikes Back", "Star Wars"),
    ("watch before deathly hallows part two", "Harry Potter and the Deathly Hallows: Part 2", "Harry Potter"),
    ("what to watch before spiderman no way home", "Spider-Man: No Way Home", "Spider-Man"),   # run together
    ("before toy story 4", "Toy Story 4", "Toy Story"),
    ("its the great pumpkin charlie brown", "It's the Great Pumpkin, Charlie Brown", "Peanuts"),
    ("ドラゴンボールZの前に何を見ればいい", "Dragon Ball Z", "Dragon Ball"),                      # another script
    ("is the great pumpkin charlie brown on plex", "It's the Great Pumpkin, Charlie Brown", "Peanuts"),
    ("what should I watch before the latest John Wick", "John Wick: Chapter 4", "John Wick"),
])
def test_named(question, title, franchise):
    assert target_named(question, title, franchise)


@pytest.mark.parametrize("question,title,franchise", [
    ("what are the popular Charlie Brown holiday specials? I want to request them", "Happy Anniversary, Charlie Brown!",
     "Peanuts"),
    ("all the Charlie Brown holiday specials", "Happy Anniversary, Charlie Brown!", "Peanuts"),
    ("what are all the Avengers films? I want to request them", "Avengers: Doomsday", "Avengers"),
    ("before avatar 3", "Avatar: Fire and Ash", "Avatar"),          # accepted: answered as the Avatar list instead
    ("what are the best toy story films", "Toy Story 4", "Toy Story"),
    ("popular rocky movies I can request", "Rocky IV", "Rocky"),
    ("popular john wick movies", "John Wick: Chapter 4", "John Wick"),
])
def test_not_named(question, title, franchise):
    assert not target_named(question, title, franchise)


def _model(answer):
    rec = Recorder((200, chat(answer)))
    return AskModel(LiteLlm("http://litellm.test/v1/", KEY, "home-ai", transport=httpx.MockTransport(rec), label="ask"))


def test_parse_drops_an_unnamed_target_and_keeps_the_rest():
    answer = {"kind": "request", "target": {"title": "Happy Anniversary, Charlie Brown!", "year": 1976, "type": "tv"},
              "franchise": "Peanuts", "media": "tv", "wants": "popular holiday specials"}
    parsed, _ = _model(answer).parse("what are the popular Charlie Brown holiday specials? I want to request them",
                                     m._clock() + 60)
    assert parsed.target is None and (parsed.kind, parsed.franchise, parsed.wants) == ("request", "Peanuts",
                                                                                        "popular holiday specials")


def test_parse_without_franchise_never_drops():
    answer = {"kind": "status", "target": {"title": "WALL·E", "year": 2008, "type": "movie"}, "franchise": None,
              "media": "any", "wants": ""}
    parsed, _ = _model(answer).parse("do we have that pixar robot movie?", m._clock() + 60)
    assert parsed.target is not None and parsed.target.title == "WALL·E"
