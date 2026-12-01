Task: T28    Date: 2026-12-01    Result: FAIL
Suite: 1086/1090 passed  (command: uv run pytest -q); 4 failures, all one new test, all a source bug (below)

New/changed tests (all in tests/test_rules.py, 93 added cases across 33 test functions; the 5 tests the task names already existed):
- test_normalise_refusals_say_why (17 cases): every refusal path in normalise, message asserted (unknown kind, media type, tmdb id 0/negative/float/None, title empty/301, genre on title rule, note 501, lane on block/seed, lane/id on genre rule, unknown/None genre)
- test_boundary_lengths_accepted_and_normalised: title 300 and note 500 accepted, stripped; blank note -> None
- test_wrong_typed_json_values_are_refused_not_crashes (6 cases): FAILS 4/6, see Failures
- test_every_profile_genre_name_is_accepted (24, from GENRE_NAMES) / test_near_miss_genre_names_refused (case, whitespace, "Sci-Fi", "Other", empty) (M3.4)
- test_pins_exactly_at_cap_ok_one_over_refused (4 lanes, caps 3/2/1/1); test_other_lanes_and_non_pins_dont_count_toward_the_cap; test_removed_pin_frees_a_cap_slot (M3.2)
- test_pin_in_each_lane_with_matching_or_mismatched_media_type (4 lanes x 2 types); test_mismatch_message_names_both_sides; test_pin_without_lane_or_empty_lane_refused
- test_tvdb_tristate (False / None / int in have_tvdb / int not in / 0); test_tvdb_value_is_ignored_for_movies_and_for_non_pins; test_tvdb_false_is_not_confused_with_zero_in_have_tvdb
- test_pin_of_already_recommended_title_refused_per_media_type; test_have_is_keyed_by_media_type; test_refusal_precedence_is_stable_have_before_recommended_before_kids
- test_same_id_across_media_types_never_conflicts; test_same_id_same_media_type_conflicts_both_ways_with_reason (message names the earlier rule)
- test_removed_rule_no_longer_blocks_a_new_one; test_consumed_pin_no_longer_blocks_a_block_or_a_new_pin_of_the_same_title; test_remove_rule_on_consumed_pin_changes_nothing; test_all_rules_newest_first_and_includes_removed_and_consumed; test_refused_save_writes_nothing_and_rule_roundtrips (M3.5)
- test_v5_is_purely_additive_existing_table_definitions_unchanged (v4 tables/indexes byte-identical; v5 adds exactly owner_rule, owner_rule_active, run_rule)
- test_v4_era_queries_still_work_on_a_v5_db (v4-column inserts/selects, start_run, recommended_keys on a migrated DB)
- test_code_with_four_schemas_leaves_a_v5_db_alone (monkeypatched SCHEMA[:4]: user_version stays 5, rows intact, no pre-v6 copy, no new files besides WAL/SHM)
- test_pre_v5_copy_is_a_v4_snapshot_with_the_data_and_is_not_overwritten; test_fresh_db_makes_no_premigration_copy
- test_run_rule_primary_key_is_run_and_rule; test_owner_rule_required_columns

Failures:
- tests/test_rules.py::test_wrong_typed_json_values_are_refused_not_crashes[bad0, bad1, bad4, bad5]
  - {"kind":"seed_genre","genre":["Drama"]} and genre={"a":1}: TypeError unhashable (`genre not in GENRES`, a frozenset) at src/recommender/rules.py:129
  - title=5: AttributeError 'int' has no 'strip' at rules.py:117 ((new.get("title") or "").strip())
  - note=5: AttributeError at rules.py:111 ((new.get("note") or "").strip())
  - Cause: normalise assumes strings. Console input is JSON/form data, so a wrong type becomes a 500 instead of a RuleRefused with a reason (spec M3.4: every refusal says why). Fix: check isinstance(..., str) before strip/membership (also media_type/kind lists are already safe because they test against tuples). Tests are correct; not weakened.

Mutation check: changed `len(pins) >= cap` to `> cap` in rules.py:164; 12 tests failed (the cap tests above plus test_pins_over_lane_cap_refused). Restored from a backup; `git diff --stat src` identical to before, and the file byte-identical.

Untested criteria (and why):
- T28 "rules config section goes into lineage.ENGINE_SECTIONS": no rules section was added to Config (rules live in the DB), and the existing classification test (tests/test_lineage.py:378) passes. Nothing to add unless a config section appears.
- Concurrency of two saves (write_now transaction): add_rule is called in the caller's transaction; that FeedbackStore.write_now wiring isn't in T28 (T33). Only the stale-list case is tested.
- Applying rules (block/pin/seed effects, kids keys, consumption, run_rule rows) is T29-T31.

## Re-run after review fixes (main session)
Result: PASS. Suite 1061/1061. The tester's wrong-typed-input failures are fixed (type checks before membership tests and `.strip()`). `rules.py` reworked per the review: title rules require TMDB details (no details = unknown title; the title comes from TMDB, collapsed to one line); a pin's lane is `lanes.lane_of_details` (a different chosen lane is refused, naming the right one); the hard rules match score.py (adult, on the server or requested, Radarr/Sonarr exclusion lists with their own reason, recommended before, kids, a usable TVDB id; falsy = none); genre exclusions stored as TMDB ids (`owner_rule.genre_id`); `tmdb_id < 2**31`; explicit column list. `tests/test_rules.py` adapted to the new API, keeping the tester's schema, removal and old-engine tests; new: writes through the real `FeedbackStore.write_now` (commit, rollback, a second connection), context from the newest of two snapshots, a later column added to `owner_rule`.
Re-run after the reviewer's re-check (main session): PASS, 86 rules tests; full suite above.
