Task: T4    Date: 2026-11-30    Result: PASS (after re-run, see bottom; first run was FAIL)
Suite: 161/162 passed  (command: uv run pytest -q)   [1 failed]

New/changed tests (tests/test_identity.py, added by the tester; the implementer's tests cover the four named in T4 and pass):
- test_three_way_claim_of_one_id_links_nobody: 3 claimants, earlier holder loses it, flags name the others; clears when two give it up (M4.4)
- test_conflict_with_a_manual_locked_claimant_leaves_the_lock_alone: manual holder keeps ID, row untouched; other claimants unlinked and flagged (M4.3/M4.4)
- test_manual_lock_row_gone_from_seerr_is_kept (M4.3)
- test_changed_plex_id_is_a_different_account: new plexId gets a new row, old link released (M4.1)
- test_discord_ids_not_in_flags_or_logs: no Discord ID in logs, flags, report text (owner-answers, R15)
- test_api_error_for_notifications_does_not_carry_secrets: 500 whose body echoes settings must not put tokens in the raised error (R15)  -- FAILS
- test_users_pagination_exactly_one_and_two_pages: 100, 101, 200 users -> right count and number of requests (M4.1)
- test_seerr_user_without_names_gets_fallback_name
- test_coverage_ignores_identity_rows_without_plays; test_coverage_uses_latest_snapshot_and_window_boundary (M4.5: exactly 365 days is active, 365 days + 1 s is not)

Failures:
- tests/test_identity.py::test_api_error_for_notifications_does_not_carry_secrets: str(ApiError) contains the pushbullet/pushover tokens. Cause: src/recommender/clients/base.py:46 puts r.text[:200] in the ApiError message; the supervisor logs it via log.exception (console/supervisor.py:87). Plan R15 says "never log bodies". Realistic trigger: a 5xx/4xx on GET /user/{id}/settings/notifications that echoes the settings. Fix options for the owner/main session: in Seerr.discord_ids catch ApiError and re-raise without the body (status only), or make the base client body excerpt opt-out per client/path. Source not changed.

Untested criteria (and why):
- Live Seerr 3.5.1 response shape: fixture only (no live calls allowed).
- Observation, not a failure and no test kept: Seerr.users() advances `skip` by the requested take (100), so a server that silently capped page size below 100 would skip users. Seerr honors take today, and requests() has the same pattern. A truncated list would unlink the missing users on the next sync, so a guard (advance by len(results), or abort if fewer users than pageInfo.results) is worth considering.

## Re-run after source fixes
Result: PASS
Suite: 165/165 passed  (command: uv run pytest -q)
- test_api_error_for_notifications_does_not_carry_secrets now passes (ApiError from discord_ids carries status only).
- test_settings_error_logged_with_traceback_has_no_secrets: logs the raised error with traceback; no tokens or Discord IDs in the log or message, `__cause__` is None (R15).
- test_users_complete_when_server_caps_page_size: server returns 50 per page, all 120 users returned.
- test_users_short_list_raises_instead_of_unlinking: empty page before the total raises "stopped at 50 of 120".
- Not covered: `requests()` has the old paging pattern (engine code, unchanged; noted for T17).

## Re-run after review fixes (six minors)
Result: PASS
Suite: 177/177 passed  (command: uv run pytest -q)
Fix -> test, all passing; no new tests needed:
- canonical IDs only: test_non_canonical_id_cant_pose_as_a_second_id
- abort without plexIds / refuse mass unlink: test_users_without_plex_ids_abort_instead_of_unlinking, test_mass_unlink_refused
- duplicate plexIds pooled, repeated users raise: test_duplicate_plex_id_in_seerr, test_users_repeated_page_raises
- seerr: flags clear for absent unlinked and locked rows: test_sync_flag_clears_for_unlinked_user_who_left_seerr, test_locked_row_loses_stale_sync_flag
- non-Seerr links never changed: test_unlocked_manual_link_is_still_never_changed
- not_me kept beside a Seerr problem: test_not_me_kept_when_link_removed_or_moved
- lone string/int accepted: test_discord_ids_string_instead_of_list
- last report in kv: test_last_sync_report_kept_for_console
- lock contention: test_sync_under_held_lock_changes_nothing_then_applies

## Re-run after the hold/unreadable rework
Result: PASS
Suite: 185/185 passed  (command: uv run pytest -q)
Covered by the coordinator's tests (passing): test_mass_absence_held_for_24h_while_present_users_still_sync, test_mass_absence_accepted_after_24h, test_few_leaving_is_normal, test_held_link_blocks_its_id_from_others, test_unreadable_user_keeps_link_and_others_sync, test_healthz_reports_held_links_and_unreadable_users, test_pipe_in_account_name_doesnt_corrupt_flags, test_flag_helpers, test_last_sync_report_kept_for_console.
R15 still covered: adapted test_api_error_for_notifications_does_not_carry_secrets (client error and flags carry no tokens) and test_settings_error_logged_with_traceback_has_no_secrets (the sync's own warning log, plus the traceback, carry no tokens or Discord IDs).
Added: test_unreadable_flag_clears_when_settings_readable_again (a user unreadable for one pass keeps link and gets a flag; the next readable pass clears it).
Not covered: /healthz recovery after a clean sync was not checked separately from the 503 test.

## Re-run after the second review's minors
Result: PASS
Suite: 191/191 passed  (command: uv run pytest -q)
The six new tests (written by the coordinator) cover: "no longer in Seerr" flag kept until the user returns, non-JSON/non-dict settings treated as unreadable with a status-only error, sync flags cleared on owner-owned rows absent from Seerr, and /healthz back to 200 after a clean sync through sync_from_seerr (this closes the gap noted in the previous re-run). No new tester tests were needed.
