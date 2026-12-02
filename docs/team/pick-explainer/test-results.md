Task: T5    Date: 2026-12-02    Result: PASS
Suite: 1451/1451 passed  (command: uv run pytest -q)   [was 1430; 21 new tests in tests/test_explain_facts.py: 31 there]

New/changed tests (all in tests/test_explain_facts.py; existing T5 tests untouched):
- test_no_seeds_message_and_no_runners_up — seeds/runners-up as strings: empty lists, 0 others, no S1 or "more seeds" line (E2.10, E3.2)
- test_based_on_no_seeds_real_candidate — real DB with candidate_seed rows deleted: no seed lines, Slot line present (E3.2)
- test_pinned_pick_not_ranked — rank is a string: "not ranked: pinned", no chosen-over refs, slot words kept
- test_unpicked_pick_message_does_not_crash — pick is a string: pick_order None, "pick order not picked"
- test_dry_run_and_preview_words[dry-run, preview] — run kind words (assertion on trigger is loose, see notes)
- test_run_date_is_day_only — YYYY-MM-DD only, None when missing (§5)
- test_backfill_partial_lineage_no_candidate — backfill run, no candidate row: seeds [], gaps carried, "Not recorded:" line, hash present (E2.10)
- test_tv_pick_facts, test_tv_kind_and_anime_library_words — series / TV / Anime, language by name
- test_seeds_engaged_only_and_finishers — engaged-only seed, finishers, forward/reverse/both link words, "finished by nobody"
- test_renamed_viewer_changes_hash — display_names change (seed_user.display_name) changes facts_hash (E5.4)
- test_tmdb_overview_change_does_not_change_hash_rule_effect_does — payload overview moves, hash does not; a rule effect changes it (E5.4, E5.5)
- test_hash_changes_with_reason_and_seed_weight — hash sensitive to engine facts
- test_payload_excludes_ids_when_present_in_explain_and_db — feedback row with Discord and Plex ids in the DB: ids and answer absent from payload and based_on; no tmdb_id/rec_id/run_id/feedback/config/note/score/added keys at any depth (§5)
- test_llm_note_matched_by_id_not_title — same title with another id is ignored; the entry matched by result.id wins
- test_llm_note_malformed_run_input_not_recorded[5 cases] — bad JSON, missing llm, non-list suggestions, non-dict entries: "not recorded", no exception

Mutation check: changed `_llm_note` to match on the entry's title instead of `res.get("id") == tmdb_id`; test_llm_note_matched_by_id_not_title failed (1 failed, 30 passed). Restored; sha256 of src/recommender/explainer/facts.py identical before and after (b235bd30...6881), cmp identical.

Failures: none.

Notes for the reviewer (not failures):
- facts.py passes `x["multipliers"]` through verbatim. Today it is the fixed message "feedback multipliers not active yet". When the feedback multipliers (T35) become real data in explain(), this field will carry feedback-derived content into the payload and the hash; it needs an allowlist then. My payload test deliberately does not ban the word "feedback" in values for this reason; it bans it as a key.
- test_dry_run_and_preview_words asserts the run kind word strictly but the trigger loosely: with run_trigger NULL, explain() gives "none (dry run)" and facts.py's TRIGGER_WORDS falls through to str(...). So the payload says "none (dry run)", fine, but the loose assertion would not catch a regression there.
- `run.trigger` for an unknown trigger string is passed through raw (str(x["run_trigger"])), harmless today.

Untested criteria (and why):
- E2.3 facts side beyond the existing tests: grounding of tokens is T6.
- "Rule effect worded with the run-aware name" (T2 carried note): facts.py does not word effects itself, it uses explain()['rules'][i]['effect']; covered by the allowlist test (effect "applied, no change to the picks"). No test for a rule that names another title, since that wording belongs to explain/rules (T2 tests).

Heads-up: during my run, src/recommender/explain.py (5 lines) and facts.py (hash now 6c117ab4...) changed on disk that I did not touch (my mutation was restored byte-identical at the time). Likely the main session editing in parallel; the 1451-pass run may predate those edits, so the main session's re-run is the authority.
Re-run after review fixes (main session): PASS, 1457/1457. seeds_recorded + seeds/sources/runners_up/features notes; top factor = first positive contribution (None without weights); links from the edge rows (0.0/NULL weights); untitled seeds/runners never show ids; run day in Chicago from started_at; gaps prefix; LANE_WORDS shared; compact names; llm_note capped. Tests: the allowlist test is now non-vacuous (a real recommendation row with feedback, present in explain()'s dict, absent from the payload; a config marker absent); three tester tests updated to the new behaviour; the owner's real Plex id replaced by a synthetic one in test data.
