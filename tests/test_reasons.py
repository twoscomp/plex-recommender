"""T18: display reasons with names (M6.6, owner answers 8 and S-Q4)."""

import pytest

from recommender.reasons import display_reason, names_phrase


def seed(title, finished=(), watched=None, weight=0.1):
    return {"title": title, "weight": weight, "finished_by": list(finished),
            "engaged_by": list(watched if watched is not None else [])}


@pytest.mark.parametrize("names,out", [
    (["Sam"], "Sam"), (["Sam", "Priya"], "Sam and Priya"), (["Sam", "Priya", "Kai"], "Sam, Priya and Kai"),
    (["Sam", "Priya", "Kai", "Lee"], "Sam, Priya and 2 others"),
    (["Sam", "Priya", "Kai", "Lee", "Ana", "Bo"], "Sam, Priya and 4 others")])
def test_names_two_plus_others(names, out):
    assert names_phrase(names) == out


def test_reason_from_the_top_seed_by_weight():
    """The top seed decides, as in the engine's own reason: a minor seed with a finisher doesn't win
    over a heavy seed that was only watched (e.g. a long-running show nobody has finished)."""
    seeds = [seed("Fleabag", finished=["Kai"], weight=0.02),
             seed("The Office", finished=[], watched=["Sam", "Priya", "Kai", "Lee", "Ana", "Bo"], weight=0.5)]
    assert display_reason(seeds, "stored") == "stored"             # no finishers on the top seed: nobody named
    seeds[1]["finished_by"] = ["Ana"]
    assert display_reason(seeds, "stored") == "Because Ana finished The Office"


def test_nobody_named_when_nobody_finished_the_top_seed():
    """Engagement without a finish may be only a Seerr request: never "Because Sam watched Dune"."""
    assert display_reason([seed("Dune", finished=[], watched=["Sam"])], "Because 2 people watched Dune") == \
        "Because 2 people watched Dune"


@pytest.mark.parametrize("seeds", [None, [], "seed weights not recorded for this run", [seed("X", finished=[], watched=[])]])
def test_fallback_to_stored_reason(seeds):
    assert display_reason(seeds, "Because 2 people watched Your Name. (and 1 other favourite)") == \
        "Because 2 people watched Your Name. (and 1 other favourite)"
    assert display_reason(seeds, None) == ""


@pytest.mark.parametrize("names", [["Alexandrina", "Bartholomew", "Constantine", "Dmitri"], ["Alexandrina"]])
@pytest.mark.parametrize("title", ["Knives Out", "The Lord of the Rings: The Fellowship of the Ring (Extended Edition) Remastered"])
def test_reason_truncated_80(names, title):
    out = display_reason([seed(title, finished=names)], None)
    assert len(out) <= 80 and out.startswith("Because ")
    if len(f"Because {names[0]} finished {title}") <= 80:
        assert title in out                                      # shortens names before the title
    long = "Because " + "x" * 200
    assert len(display_reason(None, long)) <= 80 and display_reason(None, long).endswith("…")


def test_pick_reason_uses_lineage_then_stored(tmp_path):
    """End to end on a recorded run: the reason names the viewers who finished the top seed."""
    import time

    from test_replay import recorded_run

    from recommender.reasons import pick_reason
    d, run, _ = recorded_run(tmp_path)
    c = d.conn.execute("SELECT c.* FROM candidate c JOIN candidate_seed s ON s.run_id = c.run_id AND s.lane = c.lane"
                       " AND s.cand_tmdb_id = c.tmdb_id WHERE c.run_id = ? AND c.outcome = 'picked' LIMIT 1", (run,)).fetchone()
    rid = d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, reason,"
                         " features, added_at, status) VALUES (?, ?, ?, ?, ?, 0.5, '[]', 'stored reason', '{}', ?, 'added')",
                         (run, c["lane"], c["media_type"], c["tmdb_id"], c["title"], time.time())).lastrowid
    out = pick_reason(d, rid)
    assert out.startswith("Because ") and len(out) <= 80 and out != "stored reason"
    assert any(name in out for name in ("alex", "jo", "kai", "priya", "remy")), out   # a fixture viewer is named
    old = d.start_run("run")                                      # a pick without lineage
    rid2 = d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources, reason,"
                          " features, added_at, status) VALUES (?, 'movie', 'movie', 9, 'Old', 0.5, '[]', 'stored reason',"
                          " '{}', ?, 'added')", (old, time.time())).lastrowid
    assert pick_reason(d, rid2) == "stored reason"


# ---- first-pass additions (tester) ----

def test_seed_without_title_is_skipped_then_falls_back():
    s = {"title": None, "weight": 0.9, "finished_by": ["Sam"], "engaged_by": []}
    assert display_reason([s, seed("Dune", finished=["Kai"], weight=0.1)], "stored") == "stored"   # the top seed decides
    assert display_reason([s], "stored") == "stored"


def test_weight_ties_and_missing_weight_do_not_crash():
    a = {"title": "A", "finished_by": ["Sam"]}
    b = {"title": "B", "weight": None, "finished_by": ["Kai"]}
    assert display_reason([a, b], None).startswith("Because ")


def test_names_with_markdown_stay_plain_and_fit():
    out = display_reason([seed("X", finished=["@everyone", "**Bo**"])], None)
    assert "@everyone" in out and len(out) <= 80                  # escaping happens at send time


def test_names_phrase_ignores_empty_names():
    assert names_phrase(["", "Sam"]) == "Sam"


def test_many_names_huge_title_never_over_80():
    out = display_reason([seed("T" * 300, finished=[f"Name{i}" * 5 for i in range(30)])], None)
    assert len(out) <= 80



def test_blank_names_or_title_fall_back_to_stored():
    assert display_reason([seed("Dune", finished=["  ", "\n"])], "stored") == "stored"
    assert display_reason([seed("  ", finished=["Sam"])], "stored") == "stored"
    assert display_reason([seed("Dune\nPart Two", finished=["Sam\nLee"])], None) == "Because Sam Lee finished Dune Part Two"



# --- T18 review fixes -----------------------------------------------------------------------------
def test_placeholder_seed_title_is_never_shown():
    s = {"tmdb_id": 12345, "title": "seed 12345", "weight": 0.9, "finished_by": ["Sam"], "engaged_by": []}
    assert display_reason([s], "stored") == "stored"


@pytest.mark.parametrize("plex_user_id", [None, 7])
def test_request_only_viewer_is_never_named(tmp_path, plex_user_id):
    """A viewer engaged with the top seed only by a Seerr request (with or without a Plex id: someone
    who plays other titles has one) is never named, whatever their engagement."""
    from test_replay import recorded_run

    from recommender.explain import explain
    d, run, _ = recorded_run(tmp_path)
    c = d.conn.execute("SELECT c.lane, c.media_type, c.tmdb_id FROM candidate c WHERE c.run_id = ?"
                       " AND c.outcome = 'picked' AND EXISTS (SELECT 1 FROM candidate_seed s WHERE s.run_id = c.run_id"
                       " AND s.lane = c.lane AND s.cand_tmdb_id = c.tmdb_id) LIMIT 1", (run,)).fetchone()
    seeds = explain(d, run_id=run, media_type=c["media_type"], tmdb_id=c["tmdb_id"])["seeds"]
    top = seeds[0]                                                 # explain sorts by weight: the top seed
    d.conn.execute("UPDATE seed_user SET finished = 0 WHERE run_id = ? AND lane = ? AND tmdb_id = ?",
                   (run, c["lane"], top["tmdb_id"]))                # nobody finished it...
    d.conn.execute("INSERT OR REPLACE INTO seed_user (run_id, lane, media_type, tmdb_id, plex_user_id, user_name,"
                   " engagement, finished, share) VALUES (?, ?, ?, ?, ?, 'priya_r93', 99, 0, 0.9)",
                   (run, c["lane"], c["media_type"], top["tmdb_id"], plex_user_id))   # ...priya only requested it
    d.conn.commit()
    seeds = explain(d, run_id=run, media_type=c["media_type"], tmdb_id=c["tmdb_id"])["seeds"]
    top = next(x for x in seeds if x["tmdb_id"] == top["tmdb_id"])
    assert top is seeds[0] and top["finished_by"] == [] and "priya_r93" in top["engaged_by"]
    out = display_reason(seeds, "stored reason")
    assert out == "stored reason" and "priya" not in out and "watched" not in out


def test_an_extreme_name_still_fits():
    out = display_reason([seed("Dune", finished=["N" * 120])], None)
    assert len(out) <= 80 and out.endswith("…")
    out = display_reason([seed("D" * 120, finished=["N" * 70])], None)
    assert len(out) <= 80


def test_names_phrase_with_no_names():
    assert names_phrase([]) == "" and names_phrase(["", "  "]) == ""



def test_measure_budgets_the_escaped_length():
    """The digest budgets by escaped length, so a reason with underscores is cut once, by names first."""
    from recommender.feedback.digest_render import escaped_len, safe, safe_cut
    names = ["priya_r93", "sam_k_77", "jo_x"]
    title = "The Grand Budapest Hotel Extended Cut"
    out = display_reason([seed(title, finished=names)], None, measure=escaped_len)
    assert escaped_len(out) <= 80 and out.endswith(title)       # names dropped, the title kept whole
    assert safe_cut(out, 80) == safe(out)                         # the renderer doesn't cut it again
    plain = display_reason([seed(title, finished=names)], None)   # by raw length it would need a second cut
    assert escaped_len(plain) > 80 or plain == out
