Task: T8    Date: 2026-12-02    Result: PASS (with 3 recorded behaviours for the owner/reviewer, below)
Suite: 1820 passed, 1 xfailed (1821 total)  (command: uv run pytest -q; tests/test_explain_service.py alone: 40 passed, was 19)

New/changed tests (all in tests/test_explain_service.py, appended under "T8 tester probes"; `Model` gained a `slow_about` mode):
- test_request_while_same_pick_writing_adds_no_second_unit: on_demand and rewrite requests made mid-write return the same job, one explanation row, one attempt, nothing queued after (E4.4, E7.1).
- test_non_pick_ids_are_written_not_refused_RECORDED: runner-up, an id not in the run, and an unknown run id (see finding 1).
- test_sweep_relabels_a_started_unit_after_10_minutes_but_it_still_counts_RECORDED, test_swept_unit_from_yesterday_never_counts, test_started_5_minutes_ago_still_counts (finding 2; E7.1).
- test_limit_exactly_at_daily_limit[1,2,3]: N done, unit N+1 is `limit`, no model call for the refused unit, attempt rows == N. test_no_answer_units_count_against_the_limit.
- test_job_and_ahead_with_many_queued (40 mixed units: on demand first in click order, then batch; unknown key 0 ahead; a click on a queued batch unit moves it up but keeps its sequence), test_ahead_counts_the_unit_being_written.
- test_write_missing_newest_run_first_and_skips_explained (ordered by `started_at`, not run id; origin backfill; explained pick not queued; second call 0 missing), test_write_missing_counts_units_already_used_today.
- test_shown_withheld_batch_row_does_not_fall_back_to_older_ok (batch and on_demand withheld rows: why_row is the withheld row), test_rewrite_withheld_does_not_use_ok_row_of_other_facts.
- test_shown_stale_with_changed_prompt_version (stale, re-queued by open_pick, replaced; E5.5).
- test_about_switch_persists_across_a_new_service (kv `explain_about` on/off roundtrip; E1.8).
- test_about_times_out_but_why_succeeds_is_stored (row stored, about_status no_answer, about_text None, attempt ok with 2 calls; E4.4).
- test_work_pass_writes_only_v6_tables_and_kv_explain_about: every non-v6 table, and kv except `explain_about`, identical before/after passes in 5 model modes (good, bad, down, slow_why, slow_about) plus write_missing, rewrite and set_about (G2).

Mutation check: in service.py `shown()`, dropped the `row["origin"] == "rewrite"` condition (so any withheld row falls back to an older ok row). Result: test_shown_withheld_batch_row_does_not_fall_back_to_older_ok failed (1 failed, 39 passed). Restored from a copy; cmp and sha256 identical to the pre-mutation file; full suite run on the restored source.

Failures: none.

Findings (recorded, not fixed; source untouched):
1. The service does not check that an id is a pick of its run. A runner-up (ranked candidate) and an id that is in no table both get a full unit: model calls, a stored row, a spent daily unit. The unknown id's stored text reads "unknown title was picked. The records say: this title isn't in the run's records; ..." (E4.4/E2.8 say only checked text about real picks). An unknown run id raises LookupError inside the unit, is logged, and ends as no_answer / "error" (no unit spent; the worker continues). Likely the guard belongs to the T10 view (bounded ids plus pick exists) or to a check at the top of `_unit` (service.py:144); T10's tests should include a non-pick id. Pinned by test_non_pick_ids_are_written_not_refused_RECORDED: change it when a guard lands.
2. The brief expected a unit swept after 10 minutes not to count against the limit. It does count: `sweep_stale` (store.py:32) only relabels it no_answer/stale, and `units_today` (store.py:37) counts every attempt row of the day whatever its outcome. The same goes for no_answer units. This fails safe and matches "a loop or stuck retry can't run away" (E7.1), but a crash or busy-DB unit uses up a unit with nothing stored. Decide whether that is intended; the plan text (§2.4: "counts today's units") doesn't say.
3. A busy DB on the final write leaves the attempt `started` (the job shows no_answer/busy) and, per finding 2, it keeps counting for the day. Already covered by test_write_busy_not_saved_logged_no_half_row; noted for the same reason.

Untested criteria (and why):
- True thread races on `request` (two real threads at once): only the single-lock design is covered, via mid-write requests in one thread plus the three-thread work_pass test. No sleep-based race test added (flaky).
- Page rendering of job states and "N ahead" wording: T10.
- Daily-limit message text: T10.
Re-run after review fixes (main session): PASS. Busy at claim requeues and ends the pass; 3 errors in a row stall; no_answer held 10 min (our-side failures never); on demand = timeout_s in all, why first, retry only with 10 s left; busy save waits the connection's 30 s then not_saved; post-claim errors finish the attempt; fresh seq on promotion; Rewrite mid-write kept as a follow-up; job() copies; About codes on the attempt; why_label/about_label columns (v6 undeployed); non-picks skipped before the claim; a unit skips a pick already current (race guard). Real second-connection lock tests for claim and save.
Re-run after the re-check (main session): PASS, 1833 + 1 xfail. The error streak carries across passes and raises (supervisor backoff); About skipped below 10 s left (about:no_time); a Rewrite on a queued job becomes a rewrite; the retry floor applies only to a unit deadline (the T7 client tests' fixed timeouts).
Final (main session, after the PASS minor): a Rewrite on a batch job gets a fresh seq.
