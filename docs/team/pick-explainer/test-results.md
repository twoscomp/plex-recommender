# pick-explainer test results

## T1: migration v6 and explainer store helpers

Task: T1    Date: 2026-12-01    Result: PASS
Suite: 1371/1371 passed  (command: uv run pytest -q; run against the source as it stood after the main session's
mid-run edits: about_shown_at column, strict save_explanation, per-part mark_shown, add_flag marks shown, preview prune)
New/changed tests (all in tests/test_explain_store.py, 37 tests in the file):
- test_v4_db_migrates_straight_to_v6_with_one_premigration_copy: v4 to v6 in one open; data kept; only pre-v5 copy (v4 content), no pre-v6.
- test_pre_v6_copy_is_not_overwritten_and_has_no_v6_tables, test_fresh_db_has_no_premigration_copy: the pre-v6 copy holds v5 content, is never rewritten; none on a fresh DB.
- test_claim_at_limit_boundaries (limit 0, exactly at limit, raise limit), test_finished_and_failed_units_still_count_against_the_limit (E7.1).
- test_chicago_midnight_boundary (23:59:59 vs 00:00:00, UTC midnight is not the boundary), test_chicago_dst_days (2026-03-08 is 23 h, 2026-11-01 is 25 h; claims on either side of local midnight).
- test_sweep_boundary_exactly_600s (600 s not stale, 600.001 stale), test_sweep_only_touches_started_and_swept_units_still_count.
- test_busy_second_connection_during_claim (second connection holds BEGIN IMMEDIATE: write_now waits ~busy_ms, raises OperationalError, no transaction left open, tables unchanged, works after release), test_busy_error_mid_claim_rolls_back_the_sweep.
- test_save_explanation_json_fields_dict_list_string_none, test_save_explanation_missing_required_field_raises.
- test_current_for_after_saves_for_different_picks (interleaved picks, other media type, other run).
- test_mark_shown_only_once_and_unknown_id.
- test_rates_count_only_first_shown_since_cutoff_and_flags_once_per_explanation (cutoff edge is >=, re-show does not move it, repeated flags count once, attempts windowed), test_rates_empty.
- test_prune_keeps_explanations_of_existing_runs_including_pruned_previews, test_prune_attempt_age_boundary (400 days kept, +1 s pruned).
- test_helpers_never_commit_rollback_leaves_nothing (every helper inside write_now, then raise: nothing visible on either connection), test_helpers_run_cleanly_under_write_now_without_split_transaction.
Mutation check: `at < ?` changed to `at <= ?` in sweep_stale: test_sweep_boundary_exactly_600s failed. `>= limit` changed to `> limit`: 7 tests failed. Source restored from a copy each time and compared with cmp (identical at that moment).
Failures: none.
Notes for the main session:
- The source was edited by someone else while I ran (the file differed from my backup afterwards). My restores copied a backup taken at the start of that step; the current file contains the newer edits, but please confirm with `git diff` that none of those edits were lost between my cp and your edit. I made no changes to src/.
- One of my tests had to be adapted to the new add_flag semantics (a flag marks its part shown, so a flagged-but-unrendered explanation now counts as shown). No test was weakened otherwise.
- Observation, not a bug today: units_today has no upper bound, so a `now` earlier than existing rows counts later rows too. Harmless with a real clock.
Untested criteria (and why):
- Live v5 DB migration: not run (no live access). The v5-to-v6 fixture test stands in.
- New behaviours added mid-run (about_shown_at part-wise shown, unknown-key and invalid-JSON refusal, preview prune after 30 days) are covered by 7 tests the main session added in the same file; I did not review them further.
Re-run after the reviewer's PASS minors (main session): PASS, 1371/1371. Fixed: about_shown_at (per-part shown times; X2b counts rendered About parts), add_flag marks its part shown, prune drops explanations of previews older than 30 days, save_explanation refuses unknown keys and invalid JSON strings, why_flagged filtered like why_shown. New tests: absolute Chicago day starts incl. both DST days, a deterministic lock test for the claim, per-part shown and flag marking, strict saves, prune of flags/previews/the 400-day boundary, v6 purely additive, the v5 console rollback image on a v6 DB.
