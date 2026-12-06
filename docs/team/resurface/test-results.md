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

## T5-T10 (first pass)    Date: 2026-12-05    Result: PASS for T5-T10 (suite red from unrelated in-progress edits, see below)

Suite: 3597 passed, 44 failed, 1 xfailed (3642 collected)  (command: uv run pytest -q, 4m42s). The golden fixture was not touched.
Resurface-only files: all pass (tests/test_resurface_*.py, including the new edges file: 22 passed).

Failures (none in T5-T10 code or tests):
- tests/test_web_picks.py (38), tests/test_web_explain.py (4), tests/test_web_perf.py (2): `jinja2.exceptions.UndefinedError: 'dict object' has no attribute 'resurface'`. The working tree has uncommitted edits outside T5-T10 (`console/templates/picks_why.html`, `explain.py`, `explainer/check.py`, `reasons.py`, `feedback/digest*.py`) that read a `resurface` key which the picks-page fixtures and context builders do not supply. Likely cause: a half-finished later task (explain/console). Re-run the suite once those edits are done; if they stay red, those templates need `.get('resurface')` or the fixtures need the key.

Named tests: T5, T6, T8 (all), T7 and T9 already had equivalents. Missing names were added in tests/test_resurface_edges.py:
- T6 `test_requesters_ids_in_request_order`.
- T10 `test_one_per_run_default_and_manual_run_resurfaces`, `test_dry_run_makes_no_arr_calls_at_all`, `test_select_inside_recorder_window`, `test_mark_crash_isolated`, `test_withdraw_crash_isolated`, `test_kuma_suffix`, `test_report_resurfaced_section_chosen_none_off_failed` (chosen, none, off, failed), `test_summary_json_has_resurface`.
- Equivalents exist for `test_select_crash_isolated` (test_selection_exception_is_an_outcome), `test_shadow_when_disabled`, `test_per_week_zero_computes_nothing`, `test_topoff_never_resurfaces`.

New edge-case tests (tests/test_resurface_edges.py):
- `test_per_week_2_only_one_library_has_a_title`, `..._one_library_two_titles_takes_both_skipping_empty_turns`, `test_per_week_2_run_once_only_one_library_has_a_title`: one choice, no duplicate, cycle_next 1; marks once.
- `test_rotation_wraps_past_position_6`: start 6 with two slots gives positions 6 then 0; empty slot 6 wraps to 0; start 13 is mod 7.
- `test_second_slot_same_tmdb_collection_as_first_choice_skipped`, `test_new_pick_collection_blocks_every_member_in_pool` (the new-pick collection case already existed in test_resurface_choose).
- `test_withdraw_row_with_kids_and_block_counted_once_as_kids`: kids wins, each id moved once, unmarked_why kids/block.
- `test_rotate_resurfaced_rows_in_two_lanes`: one Radarr and one Sonarr retire, both rows get unmarked_at, other lanes untouched.
- `test_show_without_season_1_in_list_not_marked` (season 0 and 2 only, empty, missing): no_file, zero Arr writes, nothing recorded.
- `test_add_picks_raises_after_selection_nothing_marked`: run_once re-raises the same error, run row failed with {"error": ...}, no Arr writes, no recommendation, no resurface_run row, rotation unchanged.
- `test_topoff_makes_no_resurface_reads_through_run_once`: real `collect` over fakes; top-off makes no `collections` or `history_before` calls, and a control schedule run does.

Source bugs found: none in T5-T10. (Test-side slip fixed during the run: my rotate test first put a new pick in the same lane, which correctly rotated three rows.)
Untested criteria: none of the named ones. R-S4 golden equality is covered by the existing `test_cycle_identical_on_off_matches_golden`.

## T5–T10 re-check after review fixes (main session, 2026-12-05)

`uv run pytest -q`: 3665 passed, 1 xfailed before the three exact-dict kids tests were updated for the new `rating_keys` field, and those pass now. The tester's 44 web failures came from in-progress T11 edits (a new `resurface` explain key) and are gone. New file tests/test_resurface_review_bc.py (16 tests) covers:
- withdrawal leaves no open transaction after a failure;
- no orphan alarm after a rotation;
- kids matched by Plex key, in both eligibility and withdrawal;
- a failed rotate swap doesn't raise;
- requesters deduplicated;
- `cycle_next` after a wrap and partial failures;
- dry runs never advance the rotation;
- marking: a 404 is entry_gone, a failed read-back is recorded with a note, an unexpected shape is isolated;
- the real Radarr client's editor body;
- `cmd_dry_run` shows and records the resurfaced choice.

Staged T5–T10 tree alone (after the re-check minors): 3649 passed, 1 xfailed.

## T11–T16 first pass (tester, 2026-12-05)

Task: T11–T16    Date: 2026-12-05    Result: PASS
Suite: 3718/3719 (3718 passed, 1 xfailed)  (command: uv run pytest -q)

Named tests: all exist or have equivalents. Merged into tests/test_resurface_replay_explain.py, test_resurface_reasons.py, test_resurface_digest.py and test_resurface_console.py (for example `test_explain_keys_contract_and_new_pick_unchanged`, `test_scoreboard_excludes_resurfaced_and_has_own_rows`, and `test_kind_filter_every_reader` as the grep-backed reader list).

New file tests/test_resurface_probes_t11_16.py (23 tests, no network, golden fixture untouched):
- `test_digest_worst_case_real_reasons_two_resurfaced`: two resurfaced titles plus markdown/mention-laden long requester reasons from the real builder; <= 27 components, < 4,000 characters.
- `test_tv_resurfaced_why_page`, `test_tv_resurfaced_through_digest_service`: a resurfaced show on the why page and through the digest claim, content and render.
- `test_requester_names_unknown_ids`: unknown ids skipped, no pick row, NULL requested_by all give []/partial, and the reason drops the "Requested by" prefix.
- `test_baseline_tv_s1_half_rule` (6 cases: 8/4 hit, 8/3 miss, 7/3 hit, 7/2 miss, unknown total, total 1), `test_baseline_tv_half_rule_is_per_viewer`, `test_baseline_tv_low_percent_and_other_season_ignored`.
- `test_scoreboard_only_resurfaced_rows`: only the resurfaced rows appear (the overall row is omitted when empty); page renders.
- `test_picks_bad_kind_value` (6 values including SQL-ish text and 500 chars): 200, unfiltered.
- `test_replay_archive_missing_tmdb_body_is_unavailable`, `test_replay_archive_empty_is_unavailable`: ReplayUnavailable, no crash.
- `test_explain_resurfaced_missing_pick_row`, `test_why_page_resurfaced_missing_pick_row`: exact KEYS, "not recorded" fields, page renders.

Failures: none. Source bugs: none found.
Untested criteria: none of the named ones. Note: with no new rows the scoreboard omits the "overall" row rather than showing zeros (cosmetic; asserted either way).

## T19 rehearsal (read-only, main session, 2026-12-05 evening)

Image `rehearsal-f1a108f` (branch resurface-t11-t16) on nuc8-2, against a copy of engine.db in `/servarrData/plex-recommender-rehearsal` with `resurface.enabled: true`, `dry_run: true`, `--no-llm`, `--memory 256m`, on the swarm network:
- `dry-run --fresh`: exit 0 in 188 s; no errors; nothing marked.
- Plays: 98.7% of watch time resolved. Before the window: 587 titles started, 378 plays unresolved (titles mostly gone from the server).
- Would resurface *Leviticus* (2026): Movies, a request, 63 days on the server. Eligible: Movies 34 of 315, Anime Movies 26 of 72, TV 6 of 117, Anime 5 of 75. Close to plan §6.1.
- `replay 7` offline: identical, the resurfaced choice included. The replay command now prints a `resurfaced:` line (tested).
