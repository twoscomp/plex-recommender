"""pick-explainer T5: the facts payload, its version and the Based-on list. Synthetic data only."""

import copy
import json

import pytest
from test_replay import recorded_run

from recommender.clients.tmdb import Tmdb
from recommender.explain import explain
from recommender.explainer.facts import LINK_WORDS, based_on, build_facts, engine_part, facts_hash


def put(d, mt, tid, body):
    d.conn.execute("INSERT OR REPLACE INTO http_cache (key, body, fetched_at) VALUES (?, ?, 1)",
                   (Tmdb.details_key(mt, tid), json.dumps(body)))
    d.conn.commit()


@pytest.fixture
def env(tmp_path):
    d, run, live = recorded_run(tmp_path)
    movie = next(r for r in live if r.lane == "movie")
    pick = next(p for p in movie.picks if p.c.seeds)               # a pick with seed titles
    return d, run, live, pick.c


def facts(d, run, c):
    return build_facts(d, explain(d, run_id=run, media_type=c.media_type, tmdb_id=c.tmdb_id))


def test_payload_allowlist_no_feedback_ids_notes(env):
    d, run, live, c = env
    rec = d.conn.execute(
        "INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources, reason, features,"
        " added_at, status) VALUES (?, 'movie', ?, ?, ?, 2020, 0.5, '[]', 'r', '{}', 1, 'added')",
        (run, c.media_type, c.tmdb_id, c.title)).lastrowid
    d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, plex_user_id, answer, created_at, updated_at)"
                   " VALUES ('digest', 1, ?, '111122223333444455', 4242424, 'not_for_me', 1, 1)", (rec,))
    d.conn.execute("INSERT INTO owner_rule (id, kind, media_type, tmdb_id, title, note, created_at)"
                   " VALUES (7, 'seed_title', ?, ?, 'X', 'SECRET OWNER NOTE', 1796000000)", (c.media_type, c.tmdb_id))
    d.conn.execute("INSERT INTO run_rule (run_id, rule_id, effect) VALUES (?, 7, 'applied_no_change')", (run,))
    cfg = json.loads(d.conn.execute("SELECT config FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])
    cfg["distinctive_marker"] = "CONFIG-0.987654"
    d.conn.execute("UPDATE run_input SET config = ? WHERE run_id = ?", (json.dumps(cfg), run))
    d.conn.commit()
    x = explain(d, run_id=run, media_type=c.media_type, tmdb_id=c.tmdb_id)
    assert x["rec_id"] == rec and isinstance(x["feedback"], list) and x["feedback"][0]["answer"] == "not_for_me"
    assert x["added"] and not isinstance(x["added"], str) or "added" in str(x["added"])   # present in explain's dict
    f = build_facts(d, x)
    blob = json.dumps(f["payload"])
    for banned in ("SECRET OWNER NOTE", "not_for_me", "111122223333444455", "4242424", "CONFIG-0.987654",
                   f'"{c.tmdb_id}"', '"tmdb_id"', '"plex_user_id"', '"config"', '"feedback"', '"added"',
                   '"rec_id"', '"viewer"'):
        assert banned not in blob, banned
    import re
    assert not re.search(rf"[:\[,] ?{c.tmdb_id}[,\]}}]", blob)     # never the id as a value (titles may contain digits)
    assert f["payload"]["rules"] == [{"kind": "seed exclusion", "date": f["payload"]["rules"][0]["date"],
                                      "effect": "applied, no change to the picks"}]


def _with_llm(d, run, c, why):
    x = explain(d, run_id=run, media_type=c.media_type, tmdb_id=c.tmdb_id)
    x["sources"] = list(x["sources"]) + [{"source": "llm", "meaning": "suggested by the LLM"}]
    inputs = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])
    sugg = [{"title": c.title, "why": why, "result": {"id": c.tmdb_id}}] if why else []
    inputs["llm"][x["lane"]]["suggestions"] = sugg
    d.conn.execute("UPDATE run_input SET inputs = ? WHERE run_id = ?", (json.dumps(inputs), run))
    d.conn.commit()
    return build_facts(d, x)


def test_llm_note_from_run_input(env):
    d, run, live, c = env
    f = _with_llm(d, run, c, "a slow-burn heist for fans of the seeds")
    assert {"source": "suggested by the LLM", "llm_note": "a slow-burn heist for fans of the seeds"} in f["payload"]["sources"]


def test_llm_note_missing_says_not_recorded(env):
    d, run, live, c = env
    f = _with_llm(d, run, c, None)
    assert {"source": "suggested by the LLM", "llm_note": "not recorded"} in f["payload"]["sources"]


def test_top3_seeds_others_count_and_refs(env):
    d, run, live, c = env
    x = explain(d, run_id=run, media_type=c.media_type, tmdb_id=c.tmdb_id)
    f = build_facts(d, x)
    seeds = f["payload"]["seeds"]
    assert [s["ref"] for s in seeds] == [f"S{i}" for i in range(1, len(seeds) + 1)] and len(seeds) <= 3
    assert f["payload"]["seeds_others"] == max(0, len(x["seeds"]) - 3)
    assert [s["title"] for s in seeds] == [s["title"] for s in x["seeds"][:3]]       # top by weight, explain's order
    assert all(s["link"] for s in seeds)


def test_shared_genres_computed(env):
    d, run, live, c = env
    x = explain(d, run_id=run, media_type=c.media_type, tmdb_id=c.tmdb_id)
    seed = x["seeds"][0]
    put(d, c.media_type, c.tmdb_id, {"genres": [{"id": 18}, {"id": 80}], "overview": "pick text"})
    put(d, c.media_type, seed["tmdb_id"], {"genres": [{"id": 80}, {"id": 35}], "overview": "seed text"})
    s1 = build_facts(d, x)["payload"]["seeds"][0]
    assert s1["shared_genres"] == ["Crime"] and s1["overview"] == "seed text"


def test_chosen_over_higher_ranked_from_ranks(env):
    d, run, live, c = env
    x = explain(d, run_id=run, media_type=c.media_type, tmdb_id=c.tmdb_id)
    x = copy.deepcopy(x)
    x["rank"] = {"rank": 4, "of": 50}
    x["runners_up"] = [{"tmdb_id": 1, "title": "A", "rank": 2, "score": 0.5}, {"tmdb_id": 2, "title": "B", "rank": 3, "score": 0.4},
                       {"tmdb_id": 3, "title": "C", "rank": 6, "score": 0.3}]
    sel = build_facts(d, x)["payload"]["selection"]
    assert sel["chosen_over_higher_ranked"] == ["R1", "R2"] and sel["rank"] == "4 of 50"


def test_partial_lineage_gaps_carried(env):
    d, run, live, c = env
    d.conn.execute("UPDATE run SET lineage = 'backfill', lineage_gaps = ? WHERE id = ?",
                   (json.dumps(["seed weights not recorded for this run"]), run))
    d.conn.commit()
    f = facts(d, run, c)
    assert "seed weights not recorded for this run" in f["payload"]["gaps"]
    assert any(line.startswith("Not recorded:") for line in f["based_on"])


def test_hash_changes_with_rule_effects_not_feedback_or_tmdb_text(env):
    d, run, live, c = env
    h0 = facts(d, run, c)["facts_hash"]
    d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, answer, created_at, updated_at)"
                   " VALUES ('digest', 1, 1, '1', 'want', 1, 1)")
    put(d, c.media_type, c.tmdb_id, {"overview": "new TMDB text", "genres": [{"id": 18}]})
    d.conn.commit()
    assert facts(d, run, c)["facts_hash"] == h0                     # feedback and TMDB text don't change the version
    d.conn.execute("INSERT INTO owner_rule (id, kind, media_type, tmdb_id, title, created_at)"
                   " VALUES (9, 'block', ?, ?, 'Y', 1796000000)", (c.media_type, c.tmdb_id))
    d.conn.execute("INSERT INTO run_rule (run_id, rule_id, effect) VALUES (?, 9, 'applied_no_change')", (run,))
    d.conn.commit()
    assert facts(d, run, c)["facts_hash"] != h0                     # a rule effect recorded later does


def test_hash_stable_across_key_order(env):
    d, run, live, c = env
    p = facts(d, run, c)["payload"]
    reordered = json.loads(json.dumps(p, sort_keys=True))
    reordered = {k: reordered[k] for k in reversed(list(reordered))}
    assert facts_hash(reordered) == facts_hash(p)
    assert "overview" not in engine_part(p)["pick"] and all("overview" not in s for s in engine_part(p)["seeds"])


def test_based_on_list(env):
    d, run, live, c = env
    f = facts(d, run, c)
    lines = f["based_on"]
    assert lines[0].startswith("S1 ") and "weight" in lines[0] and "finished by" in lines[0]
    assert any(l.startswith("Sources: ") for l in lines) and any(l.startswith("Slot: ") for l in lines)
    assert lines == based_on(f["payload"])


# --- first-pass probes (tester) -----------------------------------------------------------------------

def _x(d, run, c):
    return copy.deepcopy(explain(d, run_id=run, media_type=c.media_type, tmdb_id=c.tmdb_id))


def test_no_seeds_message_and_no_runners_up(env):
    d, run, live, c = env
    x = _x(d, run, c)
    x["seeds"] = "no seed titles led here: found by trending"
    x["runners_up"] = "no runners-up in this lane (every ranked title was picked)"
    f = build_facts(d, x)
    p = f["payload"]
    assert p["seeds"] == [] and p["seeds_others"] == 0 and p["runners_up"] == []
    assert p["seeds_recorded"] is True and p["seeds_note"].startswith("no seed titles led here")
    assert p["runners_up_note"].startswith("no runners-up")
    assert p["selection"]["chosen_over_higher_ranked"] == []
    assert not any(l.startswith("S1") or "more seed titles" in l for l in f["based_on"])
    assert f["based_on"][0] == "Seeds: no seed titles led here: found by trending"


def test_seeds_not_recorded_is_not_no_seeds(env):
    """"seed weights not recorded" must not read as "no seed title led here" (T6 would then claim nothing
    people watched led to it)."""
    d, run, live, c = env
    x = _x(d, run, c)
    x["seeds"], x["sources"] = "seed weights not recorded for this run", "sources not recorded"
    p = build_facts(d, x)["payload"]
    assert p["seeds"] == [] and p["seeds_recorded"] is False and p["seeds_note"] == "seed weights not recorded for this run"
    assert p["sources"] == [] and p["sources_note"] == "sources not recorded"


def test_based_on_no_seeds_real_candidate(env):
    d, run, live, c = env
    d.conn.execute("DELETE FROM candidate_seed WHERE run_id = ?", (run,))
    d.conn.commit()
    f = facts(d, run, c)
    assert f["payload"]["seeds"] == [] and all("weight" not in l for l in f["based_on"])
    assert any(l.startswith("Slot: ") for l in f["based_on"])


def test_pinned_pick_not_ranked(env):
    d, run, live, c = env
    x = _x(d, run, c)
    x["outcome"] = "pinned"
    x["rank"] = "not ranked: pinned by an owner rule (it wasn't among the scored titles)"
    x["pick"] = {"order": 1, "slot": "pin", "slot_words": "pinned by the owner", "diversity_penalty": 0.0}
    f = build_facts(d, x)
    sel = f["payload"]["selection"]
    assert sel["rank"].startswith("not ranked: pinned") and sel["chosen_over_higher_ranked"] == []
    assert sel["slot"] == "pinned by the owner"
    assert any("rank not ranked: pinned" in l for l in f["based_on"])


def test_unpicked_pick_message_does_not_crash(env):
    d, run, live, c = env
    x = _x(d, run, c)
    x["pick"] = "not picked: ranked 4 of 9"
    f = build_facts(d, x)
    assert f["payload"]["selection"]["pick_order"] is None and f["payload"]["selection"]["slot"] == "not picked: ranked 4 of 9"
    assert "pick order not picked" in f["based_on"][-1]


@pytest.mark.parametrize("kind,trigger_word,kind_word", [("dry-run", "dry run", "dry run"), ("preview", "preview", "preview")])
def test_dry_run_and_preview_words(env, kind, trigger_word, kind_word):
    d, run, live, c = env
    d.conn.execute("UPDATE run SET kind = ?, run_trigger = NULL WHERE id = ?", (kind, run))
    d.conn.commit()
    r = facts(d, run, c)["payload"]["run"]
    assert r["kind"] == kind_word
    assert r["trigger"] == f"none ({kind_word})" or r["trigger"] == "not recorded" or "none" in str(r["trigger"])


def test_run_date_is_day_only_in_chicago(env, monkeypatch):
    import time as _time
    d, run, live, c = env
    day = facts(d, run, c)["payload"]["run"]["date"]
    assert len(day) == 10 and day[4] == "-" and day[7] == "-"
    d.conn.execute("UPDATE run SET started_at = ? WHERE id = ?", (1796189400, run))   # 2026-12-02 05:30 UTC
    d.conn.commit()
    monkeypatch.setenv("TZ", "UTC")
    _time.tzset()
    try:
        assert facts(d, run, c)["payload"]["run"]["date"] == "2026-12-01"           # 23:30 in Chicago
    finally:
        monkeypatch.undo()
        _time.tzset()


def test_backfill_partial_lineage_no_candidate(env):
    d, run, live, c = env
    d.conn.execute("DELETE FROM candidate WHERE run_id = ?", (run,))
    d.conn.execute("UPDATE run SET lineage = 'backfill' WHERE id = ?", (run,))
    d.conn.commit()
    x = explain(d, run_id=run, media_type=c.media_type, tmdb_id=c.tmdb_id)
    assert isinstance(x["seeds"], str)
    f = build_facts(d, x)
    assert f["payload"]["seeds"] == [] and f["payload"]["gaps"]
    assert f["based_on"] and f["facts_hash"]
    assert any(l.startswith("Not recorded: ") for l in f["based_on"])


def test_tv_pick_facts(tmp_path):
    d, run, live = recorded_run(tmp_path)
    lane = next((r for r in live if r.lane == "tv" and r.picks), None)
    if lane is None:
        pytest.skip("fixture has no tv pick")
    c = lane.picks[0].c
    put(d, "tv", c.tmdb_id, {"name": "T", "overview": "show text", "genres": [{"id": 18}], "original_language": "ja"})
    p = facts(d, run, c)["payload"]
    assert p["pick"]["kind"] == "series" and p["pick"]["library"] == "TV" and p["pick"]["language"] == "Japanese"


def test_tv_kind_and_anime_library_words(env):
    d, run, live, c = env
    x = _x(d, run, c)
    x["media_type"], x["lane"] = "tv", "anime_tv"
    p = build_facts(d, x)["payload"]["pick"]
    assert p["kind"] == "series" and p["library"] == "Anime"


def test_seeds_engaged_only_and_finishers(env):
    d, run, live, c = env
    x = _x(d, run, c)
    edges = [(1, "forward", 0.0), (2, "reverse", 0.2), (3, "forward", None), (3, "reverse", 0.1)]
    for sid, direction, w in edges:
        d.conn.execute("INSERT OR REPLACE INTO candidate_seed (run_id, lane, media_type, cand_tmdb_id, seed_tmdb_id, direction,"
                       " weight) VALUES (?, ?, ?, ?, ?, ?, ?)", (run, x["lane"], c.media_type, c.tmdb_id, sid, direction, w))
    d.conn.commit()
    x["seeds"] = [{"tmdb_id": 1, "title": "A", "weight": 0.5, "forward": 0.0, "reverse": None, "finished_by": [], "engaged_by": ["Ann"]},
                  {"tmdb_id": 2, "title": "B", "weight": 0.25, "forward": None, "reverse": 0.2,
                   "finished_by": ["Bo", "Cy", "Di", "Ed", "Flo"], "engaged_by": []},
                  {"tmdb_id": 3, "title": "C", "weight": 0.1, "forward": None, "reverse": 0.1, "finished_by": ["Di"], "engaged_by": ["Ed"]}]
    f = build_facts(d, x)
    s = f["payload"]["seeds"]
    assert s[0]["engaged_by"] == ["Ann"] and s[0]["link"] == LINK_WORDS["forward"]       # a 0.0 forward edge is still forward
    assert s[1]["link"] == LINK_WORDS["reverse"]
    assert s[2]["link"] == LINK_WORDS["both"]                                           # a NULL-weight forward edge counts
    assert "no one recorded as finishing it" in f["based_on"][0]
    assert "finished by Bo, Cy, Di and 2 others" in f["based_on"][1]


def test_renamed_viewer_changes_hash(env):
    d, run, live, c = env
    x = _x(d, run, c)
    names = {n for s in x["seeds"] for n in s["finished_by"] + s["engaged_by"]}
    assert names, "fixture has viewers"
    h0 = build_facts(d, x)["facts_hash"]
    d.conn.execute("UPDATE seed_user SET display_name = 'Renamed Viewer' WHERE run_id = ?", (run,))
    d.conn.commit()
    x2 = _x(d, run, c)
    assert any("Renamed Viewer" in s["finished_by"] + s["engaged_by"] for s in x2["seeds"])
    assert build_facts(d, x2)["facts_hash"] != h0


def test_tmdb_overview_change_does_not_change_hash_rule_effect_does(env):
    d, run, live, c = env
    x = _x(d, run, c)
    p0 = build_facts(d, x)
    put(d, c.media_type, c.tmdb_id, {"overview": "completely different", "genres": [{"id": 99}], "original_language": "fr"})
    p1 = build_facts(d, x)
    assert p1["payload"]["pick"]["overview"] == "completely different"      # payload moved
    assert p1["facts_hash"] == p0["facts_hash"]                              # version did not
    x["rules"] = [{"kind": "block", "created": "2026-12-01", "effect": "kept it out of the picks"}]
    assert build_facts(d, x)["facts_hash"] != p0["facts_hash"]


def test_hash_changes_with_reason_and_seed_weight(env):
    d, run, live, c = env
    x = _x(d, run, c)
    h0 = build_facts(d, x)["facts_hash"]
    y = copy.deepcopy(x)
    y["reason"] = "something else"
    assert build_facts(d, y)["facts_hash"] != h0
    z = copy.deepcopy(x)
    z["seeds"][0]["weight"] = z["seeds"][0]["weight"] + 0.5
    assert build_facts(d, z)["facts_hash"] != h0


def test_payload_excludes_ids_when_present_in_explain_and_db(env):
    d, run, live, c = env
    d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, plex_user_id, answer, created_at, updated_at)"
                   " VALUES ('digest', 1, 1, '987654321098765432', 4242424, 'loved', 1, 1)")
    d.conn.commit()
    x = _x(d, run, c)
    f = build_facts(d, x)
    blob = json.dumps(f["payload"]) + "\n".join(f["based_on"])
    for banned in ("987654321098765432", "4242424", "loved", "plex_user_id", "discord", "run_input", "scoring"):
        assert banned not in blob, banned

    def keys(o):
        if isinstance(o, dict):
            for k, v in o.items():
                yield k
                yield from keys(v)
        elif isinstance(o, list):
            for v in o:
                yield from keys(v)
    assert not {"tmdb_id", "rec_id", "run_id", "feedback", "config", "note", "score", "added"} & set(keys(f["payload"]))


def test_llm_note_matched_by_id_not_title(env):
    d, run, live, c = env
    x = _x(d, run, c)
    x["sources"] = [{"source": "llm", "meaning": "suggested by the LLM"}]
    inputs = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])
    inputs["llm"][x["lane"]]["suggestions"] = [
        {"title": c.title, "why": "WRONG same title other id", "result": {"id": c.tmdb_id + 1}},
        {"title": "Some Other Title", "why": "RIGHT matched by id", "result": {"id": c.tmdb_id}}]
    d.conn.execute("UPDATE run_input SET inputs = ? WHERE run_id = ?", (json.dumps(inputs), run))
    d.conn.commit()
    assert build_facts(d, x)["payload"]["sources"][0]["llm_note"] == "RIGHT matched by id"


@pytest.mark.parametrize("inputs", ["not json", "{}", '{"llm": null}', '{"llm": {"movie": {"suggestions": "x"}}}',
                                    '{"llm": {"movie": {"suggestions": [1, {"result": 5}]}}}'])
def test_llm_note_malformed_run_input_not_recorded(env, inputs):
    d, run, live, c = env
    x = _x(d, run, c)
    x["sources"] = [{"source": "llm", "meaning": "suggested by the LLM"}]
    d.conn.execute("UPDATE run_input SET inputs = ? WHERE run_id = ?", (inputs, run))
    d.conn.commit()
    assert build_facts(d, x)["payload"]["sources"][0]["llm_note"] == "not recorded"


def _feat(label, value, contribution):
    return {"feature": label, "label": label, "value": value, "weight": None, "contribution": contribution}


def test_top_factor_is_first_positive_contribution_or_none(env):
    d, run, live, c = env
    x = _x(d, run, c)
    x["features"] = [_feat("how widely known it already is", 0.9, -0.09), _feat("genre match", 0.5, 0.05)]
    assert build_facts(d, x)["payload"]["selection"]["top_factor"] == "genre match"   # a penalty is never the reason
    x["features"] = [_feat("freshness", 1.0, None), _feat("genre match", 0.5, None)]   # weights not recorded
    assert build_facts(d, x)["payload"]["selection"]["top_factor"] is None
    x["features"] = "feature scores not recorded for this run"
    sel = build_facts(d, x)["payload"]["selection"]
    assert sel["top_factor"] is None and sel["features_note"] == "feature scores not recorded for this run"


def test_more_than_three_seeds_cut_with_others_count(env):
    d, run, live, c = env
    x = _x(d, run, c)
    x["seeds"] = [{"tmdb_id": 100 + i, "title": f"T{i}", "weight": 1 - i / 10, "forward": 0.1, "reverse": None,
                   "finished_by": [], "engaged_by": []} for i in range(5)]
    p = build_facts(d, x)["payload"]
    assert [s["ref"] for s in p["seeds"]] == ["S1", "S2", "S3"] and p["seeds_others"] == 2


def test_untitled_seed_and_runner_never_show_ids(env):
    d, run, live, c = env
    x = _x(d, run, c)
    x["seeds"] = [{"tmdb_id": 987654, "title": "seed 987654", "weight": 0.5, "forward": 0.5, "reverse": None,
                   "finished_by": [], "engaged_by": []}]
    x["runners_up"] = [{"tmdb_id": 876543, "title": None, "rank": 2, "score": 0.4}]
    blob = json.dumps(build_facts(d, x)["payload"])
    assert "987654" not in blob and "876543" not in blob and "an untitled title" in blob


def test_gaps_as_text_keep_the_prefix(env):
    d, run, live, c = env
    x = _x(d, run, c)
    x["gaps"] = "everything below is a backfill"
    assert "Not recorded: everything below is a backfill" in build_facts(d, x)["based_on"]


def test_llm_note_is_capped_and_one_line(env):
    d, run, live, c = env
    f = _with_llm(d, run, c, "word " * 200 + "\nsecond line")
    note = next(s["llm_note"] for s in f["payload"]["sources"] if "llm_note" in s)
    assert len(note) <= 300 and "\n" not in note and note.endswith("…")


def test_names_never_say_and_1_others():
    from recommender.explainer.facts import names_text as _names
    assert _names([]) == ""
    assert _names(["Bo"]) == "Bo"
    assert _names(["Bo", "Cy"]) == "Bo and Cy"
    assert _names(["Bo", "Cy", "Di"]) == "Bo, Cy and Di"
    assert _names(["Bo", "Cy", "Di", "Ed"]) == "Bo, Cy, Di and Ed"       # not "Bo, Cy, Di and 1 others"
    assert _names(["Bo", "Cy", "Di", "Ed", "Flo"]) == "Bo, Cy, Di and 2 others"
    for n in range(1, 12):
        assert " 1 others" not in _names([f"P{i}" for i in range(n)])


def test_four_finishers_listed_in_full_end_to_end_and_check_still_guards_all_four(env):
    from recommender.explainer import check
    d, run, live, c = env
    x = _x(d, run, c)
    four = ["Bo", "Cy", "Di", "Ed"]
    x["seeds"] = [{"tmdb_id": 1, "title": "A", "weight": 0.5, "forward": 0.5, "reverse": None,
                   "finished_by": list(four), "engaged_by": []}]
    f = build_facts(d, x)
    line = f["based_on"][0]
    assert "finished by Bo, Cy, Di and Ed)" in line and "others" not in line
    # the check takes viewer names from the payload, not from the shortened display: all four stay barred
    # from free model text (even the 4th, which the old "and 1 others" wording hid), and clean text passes.
    ok = {"main": "{pick} {sources}.", "lineage": None, "selection": None, "gaps": None}
    assert "viewer_free" not in check.check_why(ok, f["payload"], set())
    for n in four:
        bad = {"main": f"{{pick}} is liked by {n}.", "lineage": None, "selection": None, "gaps": None}
        assert "viewer_free" in check.check_why(bad, f["payload"], set()), n



def test_viewer_lines_never_say_and_1_others():
    """The viewer sentence under each why paragraph (render.viewer_lines) shares facts.names_text."""
    from recommender.explainer import render
    from recommender.explainer.facts import names_text
    assert render.names_text is names_text
    assert render.names_text(["A", "B", "C", "D"]) == "A, B, C and D"
    assert render.names_text(["A", "B", "C", "D", "E"]) == "A, B, C and 2 others"
