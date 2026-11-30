Task: T6    Date: 2026-11-30    Result: FAIL
Suite: 268/269  (command: uv run pytest -q)

New/changed tests (all in tests/test_watch.py; the 8 named T6 tests and 7 more written by the author already existed and pass):
- test_string_row_ids_and_missing_stopped — `row_id`/`user_id` as strings are compared numerically; missing `stopped` falls back to `date`
- test_live_row_and_non_play_types_ignored — live, track and clip rows are not finishes (M5.1)
- test_movie_in_a_tv_section_branches_on_media_type — event type follows `media_type`, season 0 for movies (T3 note)
- test_several_users_finishing_same_title — one event per user per movie/season (M5.4 key)
- test_earlier_season_of_airing_show_uses_episode_count — S2 of a show airing S3 counts at its `episode_count`
- test_lookback_boundary_and_cursor_never_moves_back — `after` is date(now - 2 days); older/empty history never lowers the cursor
- test_finish_exactly_at_launch_counts_and_just_before_does_not — launch boundary (>= launch counts)
- test_kids_set_refreshes_and_changes_midlife — label added/removed after start; new events follow the set, old ones aren't rewritten
- test_kids_label_on_tv_section_keys_by_tv — TV section label gives ("tv", id) and `ineligible`
- test_busy_database_leaves_cursor_and_next_pass_has_no_duplicates — write_now raising "locked": no events, cursor unmoved; redo, then a full re-read adds no duplicates
- test_tmdb_404_for_tv_details_does_not_wedge_the_poller — TMDB 404 on /tv/{id} (see Failures)

Failures:
- tests/test_watch.py::test_tmdb_404_for_tv_details_does_not_wedge_the_poller — ApiError "tmdb: GET /tv/200: HTTP 404" propagates out of `WatchPoller.poll()`. Cause: `Tmdb.tv_status` (src/recommender/clients/tmdb.py, `tv_status`) calls `cached()` with no 404 handling, unlike `Tmdb.details`, which caches `{}`. `WatchPoller._finish` (src/recommender/feedback/watch.py, the `season_finished(self.tmdb.tv_status(...))` call) doesn't catch it. Effect: one finished episode of a show TMDB has merged or deleted raises on every pass, the cursor never moves, and all later finishes by everyone are blocked until the show leaves the 2-day window; the loop only shows as errors, then /healthz after 30 min. Suggested fix (not applied): in `tv_status`, catch ApiError with "HTTP 404", cache `{}` under the same key (the console view prefixes it) and return `{}`; `season_finished({})` is already False. The test also asserts that no non-`console:` http_cache row is written.

Untested criteria (and why):
- Real lock contention with the old engine (30 s busy timeout): simulated by making write_now raise OperationalError; a real second-connection lock would take 30 s. The BEGIN IMMEDIATE/rollback behaviour itself is covered by T3 tests and test_events_and_cursor_written_together.
- Console loop scheduling on a real clock and /healthz 503 after 30 min of silence: registration, interval and health max-age are checked (test_console_registers_poller_loops); the 503 behaviour is T5's.
- Pagination in `Tautulli.recent_history` beyond one page: the World fake serves slices, but all fixtures fit in one page of 1000. Not exercised.

---
Re-run after fixes (2026-11-30)    Result: PASS
Suite: 271/271  (command: uv run pytest -q)
- test_tmdb_404_for_tv_details_does_not_wedge_the_poller now passes (fix 1: tv_status caches {} on 404, nothing written under engine keys).
- Fix 2 (partial progress kept, cursor stops before the failing row, error re-raised) is covered by the author's test_tmdb_outage_keeps_earlier_finishes_and_retries_from_the_failing_row (TMDB 503 mid-pass).
- Added test_resolver_failure_mid_pass_and_failure_on_first_row: resolver/provider failure on row 2 keeps row 1 and cursor 1, retry completes; failure on the first new row records nothing, leaves the cursor, and still raises.
- Remaining untested: real lock contention (simulated) and multi-page recent_history, as above.

---
Re-run after review fixes (2026-11-30)    Result: PASS
Suite: 280/280  (command: uv run pytest -q)
Review findings and their tests (all present and passing):
1. stray transaction / best-effort cache writes: test_real_lock_during_poll_leaves_the_connection_usable (real second connection holds the lock)
2. kids re-flagged after refresh: test_kids_set_refreshes_and_changes_midlife (updated)
3. kids by rating key / non-TMDB GUIDs: test_kids_item_without_tmdb_guid_still_counts
4. include_activity=0, rows without row_id: test_activity_rows_without_row_id_are_skipped (fake asserts the parameter)
5. configured sections only: test_unconfigured_sections_are_never_read, test_lookback_boundary_and_cursor_never_moves_back (one call per section)
6. transient vs non-transient errors: test_non_transient_row_error_is_skipped_not_stalling, test_tmdb_outage_*, test_resolver_failure_mid_pass_*
7. no write when unchanged: test_no_write_when_nothing_changed
8. unknown show counted: test_unknown_show_counted
9. TMDB client must sit on the view: test_poller_refuses_a_tmdb_client_on_engine_cache
Also: test_recent_history_pages_and_stops_on_empty_page now covers multi-page paging, and test_real_lock_* covers real lock contention; both were listed as untested before.
Adapted tests: I checked that the adapted tests (kids midlife, resolver failure, lookback) still assert the original criteria and were not weakened.

---
Re-run after re-review fixes (2026-11-30)    Result: PASS
Suite: 288/288, three consecutive runs, no flakes  (command: uv run pytest -q)
Re-review findings and their tests (all present and passing):
1. 401/403 stop the cursor, >3 skipped rows fail the pass: test_expired_credentials_stop_the_cursor_and_fail_the_pass (provider and tv_status), test_many_row_errors_in_one_pass_fail_it; the skip side (400/404/data errors): test_non_transient_row_error_is_skipped_not_stalling, test_tmdb_404_for_tv_details_*
2. rescan margin, no duplicate write: test_row_written_between_section_fetches_isnt_skipped, test_no_write_when_nothing_changed, test_lookback_boundary_and_cursor_never_moves_back (now asserts recorded == 0; the change matches the new design and still checks the cursor never moves back)
3. key-only kids items: test_key_only_kids_item_labelled_later_is_reflagged
4. generation counter: test_reflag_kept_pending_if_a_refresh_lands_mid_poll
5. kids_refresh health + per-item TMDB failure: test_kids_refresh_silence_alerts, test_kids_tmdb_lookup_failure_keeps_plex_key_matching
No tests added this round. Untested: the exact 400/410/422 status values of the skip list (404 and data errors are exercised).

---
Re-run after second re-review minors (2026-11-30)    Result: PASS
Suite: 291/291, two consecutive runs  (command: uv run pytest -q)
- Three new tests by the author at the end of tests/test_watch.py cover the four minors; all pass.
- test_cursor_resumes_after_restart: the restarted poller now runs at NOW+3600, outside the post-restart re-check window. The change is needed by the new design and the test still proves row 101 behind the cursor is not re-read (its deleted event stays deleted). Not weakened.
