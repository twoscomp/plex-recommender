## Phase A (T1-T3)

Task: T1, T2, T3    Date: 2026-12-05    Result: PASS
Suite: 3299 passed, 1 xfailed (pre-existing xfail, not from this phase), 0 failed  (command: uv run pytest -q, about 4m20s)

Named tests in tasks.md: all present or covered by an equivalent.
- T1: `test_v7_to_v8_on_fixture_db`, `test_v8_idempotent`, `test_engine_v7_code_runs_on_v8`, `test_quiet_signal_unique_and_withdraw` (= `test_quiet_signal_unique`), `test_switchover_copies_tv_watch_events_once`, `test_show_prompt_blocked_any_prompt_or_event`, `test_add_episodes_rewatch_once_and_earliest_wins`, `test_upsert_progress_recomputes_counts_and_fixes_first_sight`. `test_premigration_copy_pre_v8` has no separate test; the `.pre-v8` copy is asserted at user_version 7 inside `test_v7_to_v8_on_fixture_db` and its mtime is checked in `test_v8_idempotent`.
- T2: all named tests present. `test_abandon_clock_last_episode_when_later` was missing and is added. `test_comeback_decision_follows_flag` is covered by `test_comeback_flag_documented` only. The flag is a bare constant with no decision function, so there is nothing to follow yet (T5).
- T3: `test_show_history_filters_and_pages`, `test_show_history_stops_on_empty_page`, `test_show_history_error_raises_api_error` present.

New tests (tests/test_shows.py)
- `test_abandon_clock_last_episode_when_later` - clock = last watch when it is later than the next air date.
- `test_abandon_clock_unsorted_episode_list` - TMDB list order doesn't matter; the lowest unwatched number decides.
- `test_abandon_clock_empty_list_means_nothing_pending`, `test_abandon_clock_bad_air_date_is_no_clock` (empty, None, garbage, impossible date), `test_abandon_clock_air_date_today_counts_as_aired`, `test_abandon_clock_episode_without_number_does_not_crash`.
- `test_threshold_season_with_zero_or_none_episode_count` (base threshold), `test_caught_up_false_when_zero_episodes_aired`, `test_threshold_empty_details_and_missing_keys`, `test_threshold_future_start_season_not_yet_aired_floors_at_min`, `test_threshold_airing_one_episode_aired_floors_at_two`, `test_threshold_short_season_boundary_six_vs_seven`, `test_start_season_ignores_specials_and_ties_pick_lowest_season`.

New tests (tests/test_shows_store.py)
- add_episodes: `test_add_episodes_tie_keeps_first_row_id` (equal time, first stays), `..._duplicates_within_one_batch_earliest_wins`, `..._earlier_play_with_no_row_id_clears_row_id`, `..._people_and_shows_independent`, `..._negative_season_and_empty_ignored`; `test_watched_episodes_scoped_to_season_and_pair`.
- Concurrency and failing safe: `test_upsert_progress_concurrent_writes_in_write_now` (two threads, 20 episodes, counts match, one progress row), `test_write_now_rolls_back_all_helper_writes_on_error`, `test_write_now_busy_raises_and_leaves_nothing` (a held write lock makes write_now raise and write nothing).
- Other: `test_upsert_progress_title_not_overwritten_and_kids_fixed_at_creation`, `test_upsert_progress_isolated_per_person`, `test_record_quiet_kind_and_season_distinct_and_withdraw_scoped`, `test_switchover_does_not_clobber_existing_signal`.

Failures: none. No xfail added; no source bugs found.

Observations (not bugs; for the reviewer or owner):
- `abandon_clock`: a TMDB episode row with no `episode_number` is treated as pending and sorts first (key 0), so its air date can set the clock. It doesn't crash. Unlikely in TMDB data; T7 may want to skip such rows.
- `threshold()` for a season with `episode_count` 0 or None returns the base 3 even if `last_episode_to_air` shows fewer episodes aired in that season. This matches the plan's "unknown season gets the base" and is pinned by a test.
- `upsert_progress` never updates `kids` after creation. Reflagging is T5's job (`REFLAG`); pinned by a test so T5 changes it deliberately.
- Full-suite run time is about 4m20s, over the default 2-minute tool timeout; run it in the background.

Untested criteria (and why):
- `ASK_AFTER_COMEBACK` driving a decision: no decision function exists until T5.
- TF1.5 end-to-end use of `show_history`: only its input contract is T3's scope; the poller is T4.

Addendum (same day): a second full run, started in the background while the main session was editing `shows_store.py`, `tautulli.py` and the test files, reported 4 failed / 3295 passed (`test_set_state_keeps_reached_at`, `test_upsert_progress_concurrent_writes_in_write_now`, `test_show_history_filters_and_pages`, `test_show_history_stops_on_empty_page`). Those files changed during the run, so I treat the failures as stale. A re-run of `tests/test_shows.py tests/test_shows_store.py tests/test_tautulli.py` against the files as they now stand gave 91 passed. The first full run, taken before those edits, was 3299 passed, 1 xfailed. The main session should re-run the full suite once on the final tree.

## Phase A re-check after review fixes (main session, 2026-12-05)

`uv run pytest -q`: 3324 passed, 1 xfailed (pre-existing `test_explain_check.py`). New tests: `test_comeback_decision_follows_flag` (12 cases), `mark_abandoned`/`mark_reached` interleavings, unmatched episode numbers, earliest live_at, special aired last, numberless TMDB entries, Chicago midnight across DST, Tautulli rows outside the filter, counting S1E1/S2E1/S2E2 through the store, engine (6) and rollback console (7) on v8.
