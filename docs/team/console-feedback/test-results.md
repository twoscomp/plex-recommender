Task: T16    Date: 2026-11-30    Result: PASS
Suite: 601/601  (command: uv run pytest -q)

New/changed tests (tests/test_backfill.py; the developer's 15 cover the named tests):
- test_backfill_twice_replaces_rows: a rerun on a 'backfill' run replaces candidate/seed/input rows, no doubling; replay identical.
- test_today_comes_from_run_start_not_snapshot: run_input `today` = the run's local start date (29 Nov, 7 Dec).
- test_summary_lists_pick_add_picks_skipped: a summary pick with no `recommendation` row still counts for caps and matches.
- test_summaryless_run_falls_back_to_recommendation_rows: summary NULL uses recommendation rows.
- test_lineage_none_target_is_backfillable: target lineage 'none' becomes 'backfill', failure gap cleared.
- test_missing_details_is_a_gap: deleted `details` rows give the "title details missing" gap.
- test_extra_replayed_pick_never_shows_picked: a trimmed summary pick never ends as 'picked' candidate.
Mutation check (scratch copy, src untouched): making `recommended` empty (`WHERE 0 AND run_id < ?`) fails test_recommended_as_of_run, test_two_source_backups_7dec_and_29nov, test_llm_answers_come_from_the_backup and test_cli_backfill.

Failures: none.

Untested criteria (and why):
- An extra replayed pick (replay picks a title the run didn't) in a lane where caps equal the recorded count is only reached via a swapped pick (test_unmatched_pick_marked_gap covers explain's 'ranked / not picked' row for it); my trimmed-summary test can't produce a true extra because caps follow the recorded count.
- `today` mattering to scoring (freshness / new-release) isn't asserted separately; only its derivation is. The fixture doesn't make dates change the picks.
- Peak RSS and the real 32-pick reproduction are T17 rehearsal items.

## Re-run after review fixes (main session)
Result: PASS. Suite: see below. Backfill tests 31: cache judged at run time (a stale row is a miss replayed as 404; a late row is a gap), failed source run refused, order mismatch not matched, unreproduced pick in a second lane never shows dropped, LLM-failed lanes reproduced as none, the CLI never migrates or creates the target (dry-run on v3: bytes unchanged, no pre-v file; real mode exit 2; missing path exit 2, no file), a busy target gives per-run errors with nothing half-written and a re-run succeeds. Tests now run the "live" runs on a simulated clock and without `today` (as run_once did); the tester's `today` and extra-pick tests were updated to the old engine's behaviour and configured caps.
Suite: 610 passed, 2 warnings in 46.11s
