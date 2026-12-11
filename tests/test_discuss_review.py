"""ask-discuss: tests for the review's findings (docs/team/ask-discuss/review.md). Fakes only. No network."""

import json
import re
import sqlite3

import pytest
from ask_tmdb_fake import FakeTmdb
from discuss_fixtures import catalog
from test_ask_answer import LINKED, Seerr
from test_ask_bot import Interaction, asks, run, service
from test_ask_requests import capture_followups  # noqa: F401 - autouse: records follow-up views
from test_ask_share import Channel, share
from test_discuss_client import turn
from test_discuss_loop import DOC_ANSWER, HAPPY, PARSE, Q, ask, call, deps, final
from test_discuss_samename import REQ, parse
from test_explain_client import chat

from recommender.ask import answer as A
from recommender.ask import discuss as D
from recommender.ask import render, texts
from recommender.ask.model import clean_paragraph
from recommender.ask.resolve import Resolver
from recommender.db import DB


def discuss_service(tmp_path, bodies, seerr=None):
    svc, db, _, _ = service(tmp_path)
    svc.deps, rec, tm = deps(tmp_path, bodies, db=db, seerr=seerr)
    return svc, db, rec, tm


# --- no writes anywhere ----------------------------------------------------------------------------------------
def test_full_discuss_run_sends_only_gets(tmp_path):
    seerr = Seerr()
    svc, db, rec, tm = discuss_service(tmp_path, HAPPY, seerr=seerr)
    run(svc.on_slash(Interaction(), Q))
    assert asks(db)[-1]["outcome"] == "answered"
    assert tm.methods and set(tm.methods) == {"GET"}
    assert seerr.fake.seen and {s["method"] for s in seerr.fake.seen} == {"GET"}


# --- the command opens engine.db read-only ---------------------------------------------------------------------
def test_cli_refuses_missing_db(tmp_path):
    from recommender import cli
    with pytest.raises(SystemExit, match="no engine.db"):
        cli.open_readonly(tmp_path / "nope.db")
    assert not (tmp_path / "nope.db").exists()


def test_cli_never_migrates_or_writes(tmp_path):
    from recommender import cli
    p = tmp_path / "engine.db"
    DB(p).conn.execute("PRAGMA user_version = 9")                   # as prod before the deploy
    db = cli.open_readonly(p)
    assert db.conn.execute("PRAGMA user_version").fetchone()[0] == 9
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        db.conn.execute("INSERT INTO identity (plex_user_id, plex_name, source) VALUES (1, 'x', 'seerr')")
    assert not list(tmp_path.glob("*.pre-v*"))                     # no migration backup copy either


def test_cli_refuses_a_db_without_ask_tables(tmp_path):
    from recommender import cli
    p = tmp_path / "other.db"
    sqlite3.connect(p).execute("CREATE TABLE t (x)")
    with pytest.raises(SystemExit, match="discord-ask"):
        cli.open_readonly(p)


def test_cli_tmdb_cache_untouched():
    from recommender import cli
    c = cli._NoCache()
    c.cache_put("k", {"a": 1})
    assert c.cache_get("k", None) is None and c.get_id("k") is None


# --- the viewer-name guard drops sentences, never the answer ----------------------------------------------------
def test_common_word_viewer_name_never_wedges():
    p = clean_paragraph("Coraline is spooky but most kids around 7 enjoy it. Watch it together.", ["Kids", "Family"])
    assert p == "Coraline is spooky but most kids around 7 enjoy it. Watch it together."


def test_cast_first_name_allowed_when_in_tmdb_text():
    tool = json.dumps({"title": "Broken Eyes", "directors": ["Dana Conroy"]})
    assert clean_paragraph("Directed by Dana Conroy. It's sharp.", ["Dana"], [tool]) == "Directed by Dana Conroy. It's sharp."


def test_viewer_named_sentence_dropped_rest_kept():
    p = clean_paragraph("It's a sharp documentary. Priya watched it last week. Worth it if you're curious.", ["Priya"])
    assert p == "It's a sharp documentary. Worth it if you're curious."
    assert clean_paragraph("Priya would love it.", ["Priya"]) is None             # nothing left: no answer


def test_viewer_name_in_its_own_paragraph():
    p = clean_paragraph("First part.\n\nSam Viewer liked this one. Second part.", ["Sam Viewer"])
    assert p == "First part.\n\nSecond part."


# --- the paragraph's budget is its escaped length ----------------------------------------------------------------
def test_long_paragraph_with_trailing_spoiler_stays_hidden():
    body = ("a_b_c_d_e_f_g " * 160).strip() + ". ||the narrator was dead all along, revealed at the end||."
    p = clean_paragraph(body, [])
    assert p.endswith("||.") and len(render.safe_paragraph(p)) > render.PARAGRAPH_MAX
    for block, n in ((render.paragraph_block(p), render.PARAGRAPH_MAX), (render.paragraph_block(p, 400), 400)):
        assert len(block) <= n and "narrator" not in block and block.endswith("…")
        assert block.count("||") % 2 == 0                         # the cut spoiler went from its bars on


def test_paragraph_block_fits_in_answer_and_share():
    p = clean_paragraph(("Escapes_like_this *and* ~~that~~ " * 40) + "||secret||", [])
    ans = A.Answer("discuss", paragraph=p, rounds=1, lookups=0)
    t = "\n".join(c.content for c in render.answer_view(ans, 0, A.dt.date(2026, 12, 10)).walk_children()
                  if hasattr(c, "content"))
    block = t[t.index("Escapes"):]
    assert len(block.split("\n\n-# ")[0]) <= render.PARAGRAPH_MAX
    s = "\n".join(c.content for c in render.share_view("V", "q", [], kind="discuss", paragraph=p).walk_children()
                  if hasattr(c, "content"))
    assert s.count("||") % 2 == 0


# --- same-named mentions and the hint pick ------------------------------------------------------------------------
def test_same_named_mentions_get_detail_lines(tmp_path):
    bodies = [chat(PARSE), turn(None, [call("search", query="Broken Eyes")]),
              turn(None, [final(mentions=(("movie", 1197845), ("movie", 1451984)))])]
    d, _, _ = deps(tmp_path, bodies)
    ans = ask(Q, d)
    rows = {r.tmdb_id: r for r in ans.rows}
    assert rows[1197845].detail and rows[1451984].detail and rows[1197845].detail != rows[1451984].detail
    assert [r.tmdb_id for r in ans.rows] == [1268062, 1197845, 1451984]         # card first: never reordered


def test_hint_pick_waits_for_every_dupe(tmp_path, monkeypatch):
    d, _, _ = deps(tmp_path, [parse(hints="2023")])
    real = Resolver.facts

    def flaky(self, mt, tid):
        if tid == 1451984:
            raise RuntimeError("boom")
        return real(self, mt, tid)
    monkeypatch.setattr(Resolver, "facts", flaky)
    ans = ask(REQ, d)
    assert ans.hint_pick is None and ans.preselect is None          # 1451984 is 2023 too, for all we know


def test_film_hint_orders_toward_movies(tmp_path):
    from recommender.ask.answer import _hint_score
    from recommender.ask.resolve import Facts, Title
    f = Facts(Title("movie", 1, "X", 2020, "2020-01-01"), "", None, None, None, (), None, (), (), (), (), None, False)
    assert _hint_score("the film", f) == 1


# --- recorded as discuss whatever the router thought ---------------------------------------------------------------
def test_routed_status_falling_through_to_discuss_recorded_as_discuss(tmp_path):
    bodies = [chat({**PARSE, "target": {"title": "Nowhere Film", "year": None, "type": None}})] + HAPPY[1:]
    svc, db, _, _ = discuss_service(tmp_path, bodies)
    run(svc.on_slash(Interaction(), "is nowhere film on plex?"))           # a closed status capture, no match
    a = asks(db)[-1]
    assert a["kind"] == "discuss" and a["rounds"] == 3
    db.conn.execute("UPDATE ask SET used_viewing = 1 WHERE id = ?", (a["id"],))
    db.conn.commit()
    ch = Channel()
    it = share(svc, a["id"], ch)
    assert ch.sent == [] and it.response.sent[0][0] == texts.NOT_SHAREABLE_VIEWING


# --- the meter, the clock and the loop's counts ------------------------------------------------------------------
def test_failed_discuss_records_model_calls(tmp_path, monkeypatch):
    svc, db, _, _ = discuss_service(tmp_path, HAPPY[:3] + [turn(None, [final()])])
    real = D.ToolBox.facts_for

    def boom(self, mt, tid):
        raise ValueError("odd")
    monkeypatch.setattr(D.ToolBox, "facts_for", boom)                 # fails after the model has answered
    it = Interaction()
    run(svc.on_slash(it, Q))
    a = asks(db)[-1]
    assert a["outcome"] == "failed" and a["model_calls"] == 4         # parse + 3 rounds, all billed
    monkeypatch.setattr(D.ToolBox, "facts_for", real)


def test_one_failing_lookup_never_loses_the_answer(tmp_path, monkeypatch):
    d, rec, _ = deps(tmp_path, [chat(PARSE), turn(None, [("c1", "person", json.dumps({"name": "Rhea Director"}))]),
                                turn(None, [final(about=())])])
    monkeypatch.setattr(Resolver, "person_search", lambda self, name, limit=3: (_ for _ in ()).throw(ValueError("x")))
    ans = ask(Q, d)
    assert ans.outcome == "answered"
    assert "that lookup failed" in [m for m in rec.bodies()[2]["messages"] if m["role"] == "tool"][0]["content"]


def test_lookups_skipped_when_time_is_short(tmp_path, monkeypatch):
    base = A._clock()                                                 # the model's own clock stays real
    clock = {"t": base}
    monkeypatch.setattr(D, "_clock", lambda: clock["t"])
    d, rec, tm = deps(tmp_path, [turn(None, [call("search", query="Broken Eyes")]),       # the loop alone: no parse
                                 turn(None, [final(about=())])])
    real_round = d.model.chat_round

    def round_then_late(*a, **k):
        out = real_round(*a, **k)
        clock["t"] = deadline - (D.LOOKUP_S + D.MIN_CALL_S) + 0.5    # the model's reply came back late
        return out
    d.model.chat_round = round_then_late
    deadline = base + 60
    got = D.loop(Q, LINKED, d, deadline, A._Meter())
    tool = [m for m in rec.bodies()[1]["messages"] if m["role"] == "tool"][0]
    assert "out of time" in tool["content"] and got.lookups == 0 and got.wrapped


def test_wrapped_recorded_when_rounds_run_out(tmp_path):
    bodies = [chat(PARSE), turn(None, [call("search", query="Broken Eyes")]), turn(None, [final()])]
    svc, db, _, _ = discuss_service(tmp_path, bodies)
    svc.deps.discuss_rounds = 1
    run(svc.on_slash(Interaction(), Q))
    a = asks(db)[-1]
    assert a["outcome"] == "answered" and a["wrapped"] == 1 and a["rounds"] == 2
    (tmp_path / "b").mkdir()
    d, _, _ = deps(tmp_path / "b", HAPPY)
    assert ask(Q, d).wrapped is False


def test_no_time_round_not_counted(tmp_path):
    d, _, _ = deps(tmp_path, [chat(PARSE)])
    got = D.loop(Q, LINKED, d, A._clock() + D.MIN_CALL_S - 0.5, A._Meter())
    assert got.error == "timeout" and got.rounds == 0


def test_malformed_arguments_replayed_as_empty_object(tmp_path):
    bad = ("c1", "search", "{not json")
    d, rec, _ = deps(tmp_path, [chat(PARSE), turn(None, [bad]), turn(None, [final(about=())])])
    ans = ask(Q, d)
    assert ans.outcome == "answered"
    sent = [m for m in rec.bodies()[2]["messages"] if m["role"] == "assistant"][0]
    assert sent["tool_calls"][0]["function"]["arguments"] == "{}"
    assert "JSON object" in [m for m in rec.bodies()[2]["messages"] if m["role"] == "tool"][0]["content"]


def test_empty_viewing_keeps_answer_shareable():
    from recommender.ask.tools import ToolBox
    b = ToolBox(None, lambda mt, i: None, lambda: [])
    assert b.run("my_viewing", "{}") == {"recent": []} and b.used_viewing is False
    b2 = ToolBox(None, lambda mt, i: None, lambda: [{"title": "Mine", "year": 2001, "type": "movie"}])
    b2.run("my_viewing", "{}")
    assert b2.used_viewing is True


def test_person_credits_top_15_by_popularity(tmp_path):
    cat = catalog()
    cat["person"][0]["crew"] = [{"id": 9100 + i, "media_type": "movie", "title": f"Film {i}",
                                 "release_date": "2001-01-01", "popularity": float(i), "job": "Director"}
                                for i in range(20)]
    r = Resolver(FakeTmdb(cat).client(), today=lambda: A.dt.date(2026, 12, 10))
    got = r.person_credits(3001)
    ids = [t.tmdb_id for t, _ in got] if got and isinstance(got[0], tuple) else [t.tmdb_id for t in got]
    assert len(ids) == 15 and ids[0] == 9119 and 9100 not in ids


# --- re-check: spoilers cut before render, the lookup budget, the allow list -------------------------------------
def test_word_limit_cut_through_spoiler_drops_it():
    p = clean_paragraph(" ".join(["word"] * 390) + " and then ||the killer turns out to be the butler who did it||.", [])
    assert "killer" not in p and "butler" not in p and "||" not in p and p.endswith("…")


def test_dropped_sentence_holding_a_bar_drops_the_spoiler():
    p = clean_paragraph("Good film. The ending: ||the hero dies. Sam would cry|| at it.", ["Sam"])
    assert "hero dies" not in p and "||" not in p and p.startswith("Good film.")


def test_balanced_spoiler_kept():
    assert clean_paragraph("Good film. ||The hero dies.|| Worth it.", []) == "Good film. ||The hero dies.|| Worth it."


def test_lookup_budget_covers_tmdb_and_seerr_timeouts():
    from recommender.clients.seerr import SeerrAsk
    from recommender.clients.tmdb import interactive_tmdb
    seerr_s = SeerrAsk("http://seerr.test", "k").http.timeout.read
    tmdb_s = interactive_tmdb("k", cli_nocache()).http.timeout.read
    assert D.LOOKUP_S >= tmdb_s + seerr_s                            # details: one TMDB GET + one Seerr GET
    assert D.FORCE_S > D.LOOKUP_S + D.MIN_CALL_S                     # wrap-up before lookups would be skipped


def cli_nocache():
    from recommender import cli
    return cli._NoCache()


def test_name_allow_list_is_tmdb_text_only(tmp_path):
    bodies = [chat(PARSE), turn(None, [call("Priya_tool"), call("search", "c2", query="Broken Eyes")]),
              turn(None, [final(answer="Priya would love it. It's a sharp documentary.")])]
    d, _, _ = deps(tmp_path, bodies)
    ans = ask(Q, d)
    assert ans.paragraph == "It's a sharp documentary."               # the error echoing "Priya_tool" exempts nothing


def test_dropped_closing_bar_before_a_later_spoiler():
    p = clean_paragraph("The end: ||hero dies. Sam cries||. Later ||villain wins|| too.", ["Sam"])
    assert "villain" not in p and "hero dies" not in p and p.count("||") % 2 == 0


# --- live check T11: person questions -----------------------------------------------------------------------------
def test_person_credits_all_roles_and_no_self_appearances():
    cat = catalog()
    cat["person"][0]["cast"].append({"id": 7002, "media_type": "movie", "title": "Talk Night", "release_date": "2020-01-01",
                                     "popularity": 99.0, "character": "Self - Guest"})
    r = Resolver(FakeTmdb(cat).client(), today=lambda: A.dt.date(2026, 12, 10))
    got = {t.tmdb_id: role for t, role in r.person_credits(3001)}
    assert got[7001] == "Director, Writer" and got[8001] == "as Narrator" and 7002 not in got


def test_named_in_recovers_looked_up_titles_only():
    from recommender.ask.resolve import Title
    seen = {("movie", 1): Title("movie", 1, "Dune", 2021, None), ("movie", 2): Title("movie", 2, "Dune: Part Two", 2024, None),
            ("movie", 3): Title("movie", 3, "Enemy", 2013, None), ("movie", 4): Title("movie", 4, "Sicario", 2015, None),
            ("movie", 5): Title("movie", 5, "Sicario", 1994, None)}
    p = "He made Dune: Part Two (2024) and Sicario (2015), and fought an enemy."
    assert D.named_in(p, seen) == [("movie", 2), ("movie", 4)]           # not Dune, not "enemy", the 2015 Sicario
    assert D.named_in("Sicario is tense.", seen) == []                    # two Sicarios, no year: neither


def test_plain_text_answer_gets_mention_rows(tmp_path):
    bodies = [chat(PARSE), turn(None, [call("search", query="Broken Eyes")]),
              turn("Broken Eyes (2024) is a sharp documentary.", [])]
    d, _, _ = deps(tmp_path, bodies)
    ans = ask(Q, d)
    assert [r.tmdb_id for r in ans.rows] == [1268062] and ans.rows[0].source == "mention"


def _seen(*ts):
    from recommender.ask.resolve import Title
    return {(mt, i): Title(mt, i, name, y, None) for mt, i, name, y in ts}


def test_named_in_short_and_sentence_opening_titles_need_a_year():
    seen = _seen(("movie", 1, "It", 2017), ("movie", 2, "Heat", 1995), ("movie", 3, "Enemy", 2013))
    assert D.named_in("It is a long film. Heat is better. Enemy fire too.", seen) == []
    assert D.named_in("He loved It (2017) and Heat, 1995, and then Enemy.", seen) == [("movie", 1), ("movie", 2), ("movie", 3)]


def test_named_in_year_must_agree_and_later_occurrence_counts():
    seen = _seen(("movie", 1, "Dune", 1984), ("movie", 4, "Sicario", 2015), ("movie", 5, "Sicario", 1994))
    assert D.named_in("Villeneuve's Dune (2021) is great.", seen) == []           # only the 1984 one was looked up
    assert D.named_in("Then Sicario mattered; see Sicario (2015).", seen) == [("movie", 4)]
    assert D.named_in("He shot Sicario in 2015.", seen) == []                    # a year, but not right after


def test_named_in_special_characters_case_and_cap():
    seen = _seen(("movie", 1, "Mission: Impossible", 1996), ("movie", 2, "Airplane!", 1980),
                 ("movie", 3, "(500) Days of Summer", 2009), ("movie", 4, "Arrival", 2016),
                 ("movie", 5, "Prisoners", 2013), ("movie", 6, "Incendies", 2010), ("movie", 7, "Polytechnique", 2009))
    p = ("Try Polytechnique, Incendies, Prisoners, Arrival, (500) Days of Summer, Airplane! and "
         "Mission: Impossible, but not prisoners of war.")
    assert D.named_in(p, seen) == [("movie", 7), ("movie", 6), ("movie", 5), ("movie", 4), ("movie", 3)]
    assert D.named_in("the arrival of spring", seen) == []


def test_no_fallback_when_the_model_listed_ids(tmp_path):
    bodies = [chat(PARSE), turn(None, [call("search", query="Broken Eyes")]),
              turn(None, [final(answer="Broken Eyes (2024) and Broken Eyes (2023) differ.", about=(("movie", 99999),))])]
    d, _, _ = deps(tmp_path, bodies)
    ans = ask(Q, d)
    assert ans.rows == [] and ans.dropped == ["movie:99999"]                    # bad ids stay dropped, no recovery


def test_person_roles_key_jobs_first_and_self_kept_out():
    cat = catalog()
    cat["person"][0]["crew"] = [{"id": 7001, "media_type": "movie", "title": "Paper Lanterns", "release_date": "2019-04-12",
                                 "popularity": 9.0, "job": j} for j in ("Producer", "Executive Producer", "Story", "Editor",
                                                                        "Director")]
    cat["person"][0]["cast"] = [{"id": 7001, "media_type": "movie", "title": "Paper Lanterns", "release_date": "2019-04-12",
                                 "popularity": 9.0, "character": "Himself"},
                                {"id": 8001, "media_type": "tv", "name": "Harbour Watch", "first_air_date": "2021-03-01",
                                 "popularity": 7.0, "character": ""},
                                {"id": 7002, "media_type": "movie", "title": "Talk", "release_date": "2020-01-01",
                                 "popularity": 5.0, "character": "Herself"}]
    r = Resolver(FakeTmdb(cat).client(), today=lambda: A.dt.date(2026, 12, 10))
    got = {t.tmdb_id: role for t, role in r.person_credits(3001)}
    assert got[7001] == "Director, Producer, Executive Producer, Story" and got[8001] == "acting" and 7002 not in got


# --- 2026-12-10: no labels, longer answers --------------------------------------------------------------------------
def test_clip_never_slices_backwards():
    assert render._clip("abcdef", 0) == "" and render._clip("abcdef", -3) == "" and render._clip("abcdef", 1) == "…"


def test_long_paragraph_keeps_cards_and_mentions():
    """A ~350-word answer with 3 cards and 5 mentions: overviews shrink before any mention is dropped."""
    from test_discuss_render import discuss, texts_of, TODAY
    para = clean_paragraph(" ".join(["Sentence with words."] * 116), [])
    assert 330 <= len(para.split()) <= 400
    a = discuss(cards=3, mentions=5, paragraph=para, overview="An overview sentence. " * 20)
    t = texts_of(render.answer_view(a, 7, TODAY))
    assert sum(map(len, t)) <= render.TOTAL_MAX
    assert sum("**Broken Eyes" in x for x in t) == 3 and "Mention 4" in "\n".join(t) and para[:200] in "\n".join(t)
