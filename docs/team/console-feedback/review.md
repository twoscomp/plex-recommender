# Review: T6 Tautulli watch poller and kids set

**Final verdict: PASS** (fourth review; tester PASS 291/291)

## Third re-review: PASS
All four minors fixed correctly, no new issues. Accepted trade-offs: a burst of more than 3 permanently bad rows keeps the loop 503 until they leave the 2-day lookback (no data lost); a row is lost only if a section-fetch race, a restart and a gap of more than about 10 min coincide. T8 carries the compare-and-set claim and the in-memory kids check (in tasks.md).

## Second re-review: PASS, four minors (fixed)

- `_last_pass_start` advanced on failed passes, so an outage could move the re-check window past a missed row. **Fixed:** it moves only after a successful pass; after a restart the window starts 10 min back. Test: `test_race_miss_survives_a_tautulli_outage`.
- Re-checked rows were counted again (errors, new_rows). **Fixed:** only rows past the cursor are counted and logged. Test: `test_bad_rows_in_the_rescan_window_arent_counted_twice`.
- A systematic data error (200 responses in an unexpected shape) still moved the cursor past skipped rows. **Fixed:** above `MAX_ROW_ERRORS` the cursor stops at the first skipped row. Test: `test_systematic_errors_stall_the_cursor_instead_of_discarding`.
- `key` shadowed in `_kids_tmdb`: renamed `results_key`.

`test_cursor_resumes_after_restart` now runs the restarted poller an hour later (outside the 10-min re-check after a restart, by design).

## Re-review: CHANGES REQUESTED (all fixed)

1. **[major] 401/403 were treated as row-specific**, so an expired Plex token or revoked TMDB key skipped every finish for good while `/healthz` stayed 200. **Fixed:** only HTTP 400/404/410/422 and data errors skip a row; everything else (incl. 401/403) stops the cursor and fails the pass; more than 3 skipped rows in one pass also fail it. Tests: `test_expired_credentials_stop_the_cursor_and_fail_the_pass` (provider and `tv_status`), `test_many_row_errors_in_one_pass_fail_it`.
2. **[minor] A row written between per-section fetches could be skipped.** **Fixed** without relying on a `section_id` field in Tautulli rows (unverified): rows that finished since 10 min before the previous pass are re-checked; `watch_event`'s key makes that harmless, and already-recorded events don't trigger a write. Test: `test_row_written_between_section_fetches_isnt_skipped`.
3. **[minor] Key-only kids items were never re-flagged.** **Fixed:** mapped to TMDB via the snapshot library or `id_map` (`plexshow-of:`). Test: `test_key_only_kids_item_labelled_later_is_reflagged`.
4. **[minor] A refresh landing mid-poll could lose its re-flag.** **Fixed:** generation counter; the poll uses one consistent kids set. Test: `test_reflag_kept_pending_if_a_refresh_lands_mid_poll`.
5. **[minor] A failing kids refresh had no alert, and one item's TMDB failure failed the whole refresh.** **Fixed:** `kids_refresh` in `LOOP_MAX_AGE` (13 h); a per-item lookup failure falls back to Plex-key matching (and the item's previous TMDB id). Tests: `test_kids_tmdb_lookup_failure_keeps_plex_key_matching`, `test_kids_refresh_silence_alerts`.

T8 note updated as asked (compare-and-set claim; check the in-memory kids sets). `test_lookback_boundary_and_cursor_never_moves_back` now asserts nothing is recorded twice (rows are re-checked, by design).

## First review: CHANGES REQUESTED

1. **[major] Cache writes outside `write_now` could leave a worker thread's connection mid-transaction.** `DB.put_id`/`cache_put` use an implicit BEGIN; a 30 s busy timeout under the old engine's lock left it open, so every later `write_now` on that thread raised `OpenTransaction` (feedback retry, identity sync, the poller, T8) until a restart. **Fixed:** `ConsoleCacheView` writes are best-effort (1 s busy wait, rollback and skip on failure); `poll` rolls back any stray transaction first. Test: `test_real_lock_during_poll_leaves_the_connection_usable` (a real second connection holding the lock).
2. **[major] The kids flag was fixed when the event was recorded**, so a title labelled later (Kometa runs at 03:15/15:15, refresh every 6 h) stayed `new` and DM-eligible (M5.2). **Fixed:** after each refresh, the next poll re-flags `new` events of labelled titles as `ineligible`. T7/T8 notes added (only `new` is eligible; re-check right before sending). Test: `test_kids_set_refreshes_and_changes_midlife` (updated).
3. **[major] Labelled items without a `tmdb://` Guid dropped out of the kids set (fail open).** **Fixed:** kids are matched by Plex rating key too, and TVDB/IMDb/legacy GUIDs are resolved to TMDB. Test: `test_kids_item_without_tmdb_guid_still_counts`.
4. **[major] `get_history` without `include_activity`** may return in-progress sessions with `row_id` NULL (crash every evening) or count a 90% session early. **Fixed:** `include_activity=0` and rows without `row_id` skipped. Test: `test_activity_rows_without_row_id_are_skipped`; the fake asserts the parameter.
5. **[minor] Unconfigured sections were read.** **Fixed:** history is read per configured section, as the engine does. Test: `test_unconfigured_sections_are_never_read`.
6. **[minor] A row failing the same way every time stalled the poller for 2 days.** **Fixed:** only transient errors (ApiError status None/429/5xx, SQLite OperationalError) stop the cursor; others skip the row and are counted. Test: `test_non_transient_row_error_is_skipped_not_stalling`.
7. **[minor] A write every pass even with nothing to write.** **Fixed.** Test: `test_no_write_when_nothing_changed`.
8. **[minor] An unknown show wasn't counted.** **Fixed** (counted as unresolved). Test: `test_unknown_show_counted`.
9. **[minor] The engine-cache guard relied on wiring.** **Fixed:** `WatchPoller` refuses a TMDB client not built over `ConsoleCacheView`. Test: `test_poller_refuses_a_tmdb_client_on_engine_cache`.

Also added: `test_recent_history_pages_and_stops_on_empty_page`; a warning when Tautulli's newest row is below the cursor (DB restore). The plex.py trailing blank line was removed.

Notes accepted: no engine-key writes found in the poller's paths; `id_map` in the view agreed; specials excluded, `>=` and the 2-day lookback acceptable (T7 handles events recorded before DMs are enabled via the 24 h rule).

Earlier, the tester's first run was FAIL: `tv_status` didn't handle TMDB 404s and wedged the poller. Fixed before review (404 cached as `{}`; a failing row stops the cursor just before it).
