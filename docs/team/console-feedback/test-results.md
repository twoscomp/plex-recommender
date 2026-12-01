Task: T26    Date: 2026-12-01    Result: PASS
Suite: 964/964 passed  (command: uv run pytest -q)

New/changed tests (this run; 21 added, all in tests/):
tests/test_feedback_views.py
- test_week_start_exactly_monday_midnight_and_one_second_before: Monday 00:00 is its own week, 1 s earlier is the prior week (M1.9)
- test_week_start_across_fall_back_dst: 25-hour week, 8 distinct labels across the DST change
- test_prompt_at_exact_week_boundary_lands_in_new_week
- test_cap_exactly_cap_is_fine_and_cap_plus_one_violates (S4)
- test_cap_prompts_exactly_7_days_apart_are_not_in_one_window (and 1 s short is a violation)
- test_cap_counts_sending_and_expired_but_not_undeliverable_or_dropped
- test_quiet_hours_boundaries: 22:00 and 08:59:59 in, 21:59:59 and 09:00 out, midnight in
- test_sending_unknown_threshold: exactly 600 s not unknown, 601 s unknown
- test_digest_with_no_picks_and_with_no_answers (M6.14)
- test_empty_db_context_and_page
- test_kids_prompt_counts_as_violation
tests/test_web_identity.py
- test_rows_without_plays_and_active_viewers_without_rows (M4.2, M4.5)
- test_link_same_discord_id_again_is_idempotent (M4.4)
- test_unlink_active_viewer_without_a_row_creates_a_locked_row; sync respects the lock (M4.3)
- test_release_then_sync_may_relink
- test_mixed_flags_not_me_dropped_other_flag_survives (" | " joined flags; M5.6)
- test_seerr_flag_shown_without_prefix_and_not_me_is_a_flag_row
- test_snapshot_cache_picks_up_a_newer_snapshot
- test_discord_ids_never_shown_unmasked_outside_the_link_form (/identity, search view, /feedback)
- test_blank_query_does_not_search
- test_no_member_ids_in_logs_on_search_failure

Mutation check: changed the cap window `>= 7 * 86400` to `> 7 * 86400` in views_feedback.py; test_cap_prompts_exactly_7_days_apart_are_not_in_one_window failed. Restored; `git diff --stat src` identical to before; 17/17 in the file pass.

Failures: none.

Notes (not failures):
- A search result's Link form carries the full Discord ID of the candidate in a hidden input (needed for the POST). Linked and "taken" members' IDs never appear. The page is owner-only, so this looks acceptable, but it is "full ID in HTML" for unlinked candidates; the test allows only that one spot.
- Dropped-DM reasons are logs only (documented decision in the views_feedback docstring); not tested beyond the dropped count.

Untested criteria (and why):
- Real Discord REST search behaviour (Retry-After handling): no live calls; only the retries=1 wiring and the ApiError path are tested.

## Re-run after review fixes (main session)
Result: PASS. Suite 976/976. Fixed: same-pair relink after "Not me" (dm.py treats DMs before a `relink` dm_event as never sent, so the next DM is a first contact with "Not me"; no Link button for the member already linked to this row); delivered = `sent_at` recorded (an expired claim without it is "unknown"); quiet-hours breaches include unknown-outcome claims by claim time; S3 over viewers DM'd this week or last (≤ 100%); viewers linked by week from a kv record written by the hourly sync (best effort); busy DB → notice, nothing written; search: any unexpected error → notice; retries=0; holder-name fallback; sync time in Chicago; snapshot cache replaced atomically; digest people counted once; "Not me" opt-out on a Seerr relink listed under attention. New tests in test_dm.py, test_feedback_views.py, test_web_identity.py.
Re-run after the reviewer's final notes (main session): PASS, 976/976.
