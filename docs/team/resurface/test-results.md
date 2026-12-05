# Test results: resurface

## Phase A (T1-T4) - 2026-12-05

Task: T1-T4    Date: 2026-12-05    Result: PASS
Suite: 3565/3566 passed, 1 xfailed (the pre-existing xfail)  (command: uv run pytest -q, 4:33)
Baseline at 520c8a5 was 3431 passed, 1 xfailed.

Named tests: every test named in tasks.md for T1-T4 exists or has an equivalent:
- T1: test_v8_to_v9_on_fixture_db (also asserts the `.pre-v9` copy is a v8 DB, which is `test_premigration_copy_pre_v9`), test_v9_idempotent, test_engine_v8_code_runs_on_v9, test_recommended_keys_include_resurfaced, test_cycle_start_from_latest_live_run, test_record_pick_and_rec_one_transaction, test_eligible_history_first_eligible_run; plus test_key_columns_not_null, test_v9_additive_no_checks.
- T2: all five named tests present in tests/test_resurface_config.py.
- T3: test_collections_list, test_collection_items_complete_with_guids, test_home_hubs_parsed, test_history_before_paged (+ stops_on_empty_page), test_plex_errors_raise_api_error_with_status / test_tautulli_error_raises_api_error (= test_errors_raise_api_error_without_body).
- T4: all eight named tests present in tests/test_resurface_collect.py.

New tests added this run (edge cases):
- tests/test_resurface_store.py::test_cycle_start_several_live_runs_same_day_latest_id_wins - same `started_at`, ordering by run id, not by write order or time; a later same-day shadow run is ignored (R2.2).
- tests/test_resurface_store.py::test_record_candidates_replace_same_key_not_duplicate - same (run, lane, type, tmdb) key replaces; another lane is a separate row (R6.4).
- tests/test_resurface_store.py::test_record_candidates_empty_and_does_not_delete_other_runs - empty input writes 0 and leaves other runs' rows.
- tests/test_resurface_config.py::test_per_week_zero_with_enabled_true_is_valid_and_hash_changes - `per_week: 0` with `enabled: true` validates; the section is in the config hash (R7.1).
- tests/test_resurface_collect.py::test_non_library_section_role_skipped_for_collections - a section whose role isn't a library gets no collections/home_hubs/labels reads (R1.8).
- tests/test_resurface_collect.py::test_title_in_two_collections_listed_in_each - members listed under each collection.
- tests/test_resurface_collect.py::test_leaving_soon_children_listing_fails_closed - a failing `collection_items` sets `resurface_inputs_error` and leaves no partial collections/members; rest of the snapshot intact (R1.6/R1.8).
- tests/test_resurface_collect.py::test_history_before_live_and_missing_percent - `live` rows, `percent_complete` None and absent are not "started".
- tests/test_resurface_collect.py::test_history_before_exact_threshold_counts - 10% with `started_pct` 10 counts.
- tests/test_resurface_collect.py::test_per_week_zero_enabled_true_reads_nothing - `per_week: 0` skips all resurface reads even when enabled.

Failures: none.

Observations (not failures, no xfail added):
- `record_candidates` is an upsert per key, not "replace the run's set": re-recording a run with fewer rows leaves the old rows. Fine if each run records once (plan §2.1 doesn't say otherwise); T10 should record once per run.
- `collect_resurface_inputs` calls `history_before` for every configured section, including non-library roles (same as the existing `history_after` loop). Harmless; plays of a non-resurfaceable section could only raise `started_before_window_unresolved`.
- The `.pre-v9` copy is asserted in test_v8_to_v9_on_fixture_db, not a separate test; equivalent coverage.

Untested criteria (and why): none for T1-T4. Real Plex/Tautulli response shapes (plan §6.1) are checked only through fixtures, never live.

## Phase A re-check after review fixes (main session, 2026-12-05)

Staged Phase A tree alone: `pytest -q` 3507 passed, 1 xfailed.
