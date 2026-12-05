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


## Phase B (T4-T5)

Task: T4, T5    Date: 2026-12-05    Result: PASS
Suite: 3358 passed, 1 xfailed (pre-existing), 0 failed  (command: uv run pytest -q, about 4m30s)

Named tests in tasks.md: all present or covered by an equivalent (tests/test_watch.py, "tv-feedback T4/T5" section).
- T4: `test_first_sight_reads_pair_history_once` (= `test_first_sight_reads_pair_history`), `test_rewatch_and_rescan_count_once`, `test_specials_live_partial_ignored`, `test_threshold_fixed_at_first_sight`, `test_past_threshold_at_launch_never_prompted_but_finishes_recorded` (= `test_past_threshold_at_launch_state`), `test_season_final_and_last_aired` (= `test_season_finish_writes_quiet_signal_not_watch_event`), `test_pre_launch_rows_count_but_record_nothing`, `test_go_live_boundary`, `test_go_live_sets_kv_and_switchover_once`, `test_tautulli_outage_on_first_sight_stops_cursor_no_partial_progress`, `test_busy_db_no_half_write`, `test_movies_unchanged_by_tv_rules` (= `test_movies_unchanged`).
- T5: `test_threshold_creates_season0_event`, `test_non_pick_show_prompts`, `test_crossing_threshold_after_launch_prompts`, `test_old_season_prompt_blocks`, `test_old_dropped_event_blocks`, `test_pending_old_event_blocks_show_prompt` (covered by the new test below), `test_show_event_dropped_by_cap_never_recreated`, `test_household_accounts_independent`, `test_comeback_withdraws_and_follows_flag` (= both comeback tests, parametrized on the flag), `test_kids_show_event_ineligible`, `test_reflag_marks_progress_signals_and_show_event` (= `test_reflag_marks_progress_and_signals`).

New tests (tests/test_watch.py, end of file)
- `test_several_pairs_and_shows_in_one_pass` - 2 users x 2 shows in one pass: right episode counts, three prompts, one lookup per new pair (4), a below-threshold pair stays `watching`.
- `test_first_sight_same_timestamp_history_counts_each_play_once` - history plays with the same `stopped` as the pass's row count once each; one event.
- `test_same_timestamp_rows_in_one_pass_one_event_no_double_count` - three rows with identical timestamps: 3 episodes, one event, one prompt in the report.
- `test_show_readded_under_new_plex_key_makes_no_second_lookup` - re-added show under a new library key resolves to the same pair; no second Tautulli lookup, counts continue, prompt still raised.
- `test_pending_old_season1_event_at_go_live_blocks_show_prompt` - a `new` season-1 event at the switchover blocks the season-0 prompt; the finish is copied as a switchover signal.
- `test_kids_label_added_after_season0_event_prompted_keeps_event_flags_progress` - a label added after the event was DM'd (`prompted`) leaves the event alone and flags `show_progress.kids`.
- `test_two_users_sharing_a_plex_key_history_is_per_user` - same show key, two users: history is looked up per user and doesn't leak plays across them.
- `test_failed_busy_pass_leaves_next_report_counting_once` - busy DB after a row's prompt was counted in the report: nothing persisted, the retry's report counts episodes, new pairs and prompts once.
- `test_transient_failure_midpass_keeps_earlier_rows_and_counts_later_once` - TMDB 503 on row 3: rows 1-2 saved, cursor at 2, the retry makes no second lookup and prompts once.

Failures: none. No xfail added; no source bugs found.

Observations (not bugs):
- With identical timestamps on several rows of one new pair, the first-sight history (`<= stopped`) already includes the later same-timestamp rows. The prompt then fires at the first row of the pass (its `tautulli_row_id`), with the same `finished_at`. Harmless, pinned only by count and one-event assertions.
- A `prompted` season-0 event is not re-flagged as kids (REFLAG only touches `new`), consistent with the existing movie rule; the progress row is flagged.
- `rep` is lost when a pass raises, so counters can't leak into a retry; the tests above pin that the retry's report is clean.

Untested criteria (and why): none known.

## Phase B re-check after review fixes (main session, 2026-12-05)

`uv run pytest -q`: 3395 passed, 1 xfailed (pre-existing). The working tree also holds the Phase C code (T6–T8, not yet gated). New Phase B tests: `test_pending_old_event_blocks_show_prompt`, `test_late_in_pass_finale_not_swallowed_by_first_sight_history`, `test_rewatch_in_first_sight_pass_has_no_live_effects`, `test_episode_row_never_makes_a_watch_event_via_finish`, `test_full_pass_logs_carry_no_ids_or_titles`; `test_go_live_boundary` tightened (`finished_at == LIVE`).

## Phase C (T6–T8)

Task: T6, T7, T8    Date: 2026-12-05    Result: PASS
Suite: 3402 passed, 1 xfailed (pre-existing), 0 failed  (command: uv run pytest -q, about 4m37s)

Named tests in tasks.md: all present or covered by an equivalent.
- T6: `test_show_prompt_text`, `test_show_buttons_present_tense_same_ids`, `test_movie_and_old_season_text_unchanged`, `test_first_contact_and_ask_hint_unchanged_on_show_prompt`, `test_show_prompt_sent_answered_and_closed_with_show_labels` (= `test_answer_note_and_closing_note_use_show_labels`), `test_claim_guard_drops_second_show_prompt` (parametrized, both orders), `test_asklog_show_answer_label`.
- T7: all listed tests present in tests/test_quiet.py (`test_tv_season_cached_and_404_empty` is covered by `test_season_list_cached_a_day` plus the new 404 test below; `test_not_abandoned_if_caught_up_unknown_season_falls_back` = `test_season_unknown_uses_literal_rule`).
- T8: `test_quiet_inputs_one_finish_per_show`, `test_quiet_inputs_withdrawn_excluded_and_abandoned_zero`, `test_quiet_inputs_answer_wins`, `test_quiet_inputs_scope_linked`; graph and ask-history tests exist (tests/test_graph.py, tests/test_ask_history.py, tv-feedback sections).

New tests
- tests/test_dm.py::test_claim_guard_old_season_after_show_prompt_answered - show prompt sent and answered, a later season-2 event for the same show is dropped, one prompt total (TF2.1/TF7.2).
- tests/test_ask_log.py::test_feedback_stream_season0_show_answer_uses_show_label_no_s0 - #ask-log feedback stream: season-0 TV answer reads "Loving it" with no "S0"; a season-2 answer keeps "Loved it" and "S2" (TF6.4).
- tests/test_shows_store.py::test_quiet_inputs_withdrawn_abandoned_plus_finish_same_show - the withdrawn abandoned signal is excluded, the finish for the same show remains (TF3.4/TF4.2).
- tests/test_quiet.py::test_tv_season_404_is_empty_and_cached - 404 gives {} and a second call makes no request.
- tests/test_quiet.py::test_episodes_without_air_date_means_no_clock - next episode with null/missing air_date: waiting, no signal.
- tests/test_quiet.py::test_season_404_then_literal_rule_and_cached - season 404 through a QuietPass: literal 21-day rule applies, season fetched once across passes.
- tests/test_quiet.py::test_candidate_without_plex_key_is_abandoned_without_plex_call - NULL plex_key: no Plex check, not counted as gone, still abandoned.

Failures: none. No xfail added; no source bugs found.

Untested criteria: none known.

## Phase C re-check after review fixes (main session, 2026-12-05)

(Full-suite result appended below.) New tests: `test_candidate_without_usable_plex_key_is_skipped` (replaces the tester's fail-open test, per review finding 2), `test_gone_shows_cost_no_tmdb_call`, `test_plex_check_failure_fails_the_pass_even_with_waiting_rows`, `test_not_abandoned_after_finishing_a_season`, `test_not_abandoned_if_caught_up_known_season`, `test_quiet_inputs_abandoned_dropped_when_a_season_was_finished`, `test_once_per_show_drop_is_counted`; the guard test also asserts there's no prompt row for the drop.
`uv run pytest -q`: 3416 passed, 1 xfailed (the tree also holds the T9 console-page code, gated next).

## T9 (owner console pages)

Task: T9    Date: 2026-12-05    Result: PASS
Suite: 3423 passed, 1 xfailed (pre-existing), 0 failed  (command: uv run pytest -q, about 4m30s)

Named tests in tasks.md: all present. `test_feedback_week_show_columns`, `test_median_first_episode_to_prompt_post_launch_only`, `test_quiet_list_labelled_not_answers`, `test_pages_no_raw_ids` (tests/test_feedback_views.py); `test_pick_page_quiet_signals_separate` (tests/test_web_picks.py); `test_quiet_signals_never_reach_discord` (tests/test_shows_store.py) is a static source check (Discord-side modules never mention `quiet_signal`, `quiet_rows` or `quiet_inputs`), an equivalent of the "renders identical with and without rows" wording, not a behavioural render comparison.

New tests (tests/test_feedback_views.py unless noted)
- test_show_weeks_dst_boundaries - fall-back (Sun 1 Nov 2026) and spring-forward (Sun 8 Mar 2026): late Sunday and early Monday fall into different weeks, labels stay distinct Mondays.
- test_show_prompt_without_show_progress_row - LEFT JOIN miss: counted as sent, no median, no crash.
- test_tv_launch_key_missing_still_counts - no `tv_feedback_launch_at`: no median, page still 200.
- test_empty_db_show_sections - 8 zero weeks, "None in the last 30 days.".
- test_quiet_list_html_in_title_and_name_is_escaped - script/img tags in viewer name and show title are escaped.
- test_quiet_list_limit_200_newest_first - 230 signals: 200 shown, newest first, page renders.
- tests/test_web_picks.py::test_pick_page_quiet_html_escaped_and_empty - TV pick with no signals hides the section; HTML in viewer name is escaped on the pick page.

Failures: none. No xfail added; no source bugs found.

Notes (not bugs): `quiet_rows`' title subquery matches `show_progress` on tmdb_id only (no viewer filter, any viewer's title; fine since titles are per show). The 200-row limit is silent (no "showing newest 200" note on the page).

Untested criteria: the behavioural "Discord renders identical with and without quiet rows" is covered only by the static check.

## T9 re-check after review fixes (main session, 2026-12-05)

`uv run pytest -q`: 3429 passed, 1 xfailed (pre-existing). New tests:
- `test_quiet_list_title_falls_back_to_tmdb_cache_and_prefers_own_row`
- `test_switchover_rows_stay_off_the_30_day_list`
- `test_finished_bucketed_by_play_time_not_recorded_time`
- `test_show_table_ignores_old_season_prompts_and_events`
- `test_show_answered_counts_delivered_only`
- `test_pick_page_no_raw_plex_ids`

Changed tests:
- the limit test asserts "and 30 more not shown";
- the pick-page test compares `explain()` with and without quiet rows;
- the static privacy guard names the console helpers, covers lineage/score/pipeline/profile and fails on empty globs.

## Hotfix: quiet_rows on production's SQLite (main session, 2026-12-05)

Console 1036e4a gave a 500 on `/feedback`: `no such column: q.plex_user_id`. Production's SQLite (3.46.1) rejects an outer column in a correlated subquery's ORDER BY; dev's 3.54.1 accepts it. Fixed with COALESCE over two subqueries that use outer columns only in WHERE. Added `test_quiet_title_fallback_order`.
- Dev (3.54.1): tests/test_feedback_views.py, 40 passed.
- Production image (SQLite 3.46.1), whole repo: the 11 tv-feedback-related test files, 542 passed. The full in-image suite run follows.
- Reviewer: PASS. The tester wasn't run: a regression test can't fail on dev's SQLite, so the in-image run is the test.
- Full suite inside the production image (SQLite 3.46.1, whole repo at afdcfeb): 3431 passed, 1 xfailed.
