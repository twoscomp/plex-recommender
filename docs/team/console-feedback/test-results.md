Task: T25    Date: 2026-12-01    Result: PASS
Suite: 916/916  (command: uv run pytest -q)  (was 896 before this pass; +20 tests, all in tests/test_metrics.py)

New/changed tests (tests/test_metrics.py), on top of the implementer's 9:
- test_multi_source_pick_counts_under_each_source: a pick with 2 sources counts under each, once overall (M1.7).
- test_failed_download_not_in_rate: failed shown, excluded from resolved/rate.
- test_converted_and_seen_stays_converted: a converted pick with digest 'seen' is converted, not seen (M7.3).
- test_seen_from_non_digest_source_is_still_a_miss: only digest 'seen' exempts a miss.
- test_too_few_boundary_exactly_10: 9 resolved is too_few, 10 is not.
- test_pending_date_across_dst: pending_until across the March DST change equals the Chicago-local date of imported_at + 60 d.
- test_pending_dates_from_two_imports_next_and_last: next_resolves differs from pending_until.
- test_disk_item_with_both_tags_counted_in_each_tag: pins double count (see Notes).
- test_disk_missing_or_null_size_and_tags: missing/None size and tags don't crash, count 0.
- test_disk_threshold_boundary_is_over: exactly 2.5 TB is over (>=), pct 100.
- test_disk_zero_alert_threshold_has_no_pct: no ZeroDivisionError.
- test_malformed_baseline_kv_falls_back_to_design.
- test_taste_malformed_profile_body_skipped: bad JSON lane skipped, no 500.
- test_taste_ignores_dry_run_profiles: only kind='run'.
- test_scoreboard_html_for_group_with_no_rate_and_pending: "no resolved picks yet", pending dates, no "None%".
- test_scoreboard_html_empty_db: /scoreboard and /taste return 200 on an empty DB.
- test_baseline_exactly_six_days_old_is_remeasured: 6 d old re-measures, 6 d minus 1 s skips.
- test_baseline_no_pmm_movies_is_a_noop.
- test_baseline_failure_message_has_no_exception_text: no URL/key/IP in the returned message (checklist: secrets in errors).
- test_run_report_shows_baseline_failure: the message reaches the run report.

Mutation check: counting 'seen' as not_converted makes test_seen_it_separate fail (0, 2, 3, 33.3); source restored byte-identical (cmp).

Failures: none.

Notes (judgment, not failures):
- Disk: an item tagged both `recommended` and `recommended-past` is added to both tag lines and counted twice in the total. Harmless if the tags are mutually exclusive in production (act moves recommended to recommended-past); if they can overlap, the total over-reports. The reviewer or owner can decide whether to dedupe by item. The test pins the current behaviour.
- A resolved 'imported' pick whose window has already passed but lifecycle hasn't updated it yet shows as pending with a past date. Expected; not tested.

Untested criteria (and why):
- Real-browser rendering of the new pages (visual only; HTML content is asserted).

## Re-run after review fixes (main session)
Result: PASS. Suite 924/924. The new-release row vs the baseline counts movie slot picks only (TV in its own row, no baseline); slot data required (`slot = 'new_release'`), with "slot not recorded for N picks" shown; the taste page says honestly that kids titles aren't excluded yet (until a run's inputs record it); `record_baseline` rolls back an open transaction on failure and runs after the archive is saved; the resolved count is shown, and the baseline's date and its too-few marker too; a baseline with no rate falls back to 40.6%; disk counts an item with both tags once in the total; past pending dates read "the next run"; taste seeds come from the seed table and a wrong-shaped profile shows a gap; "engaged" instead of "watched"; `disk_alert_tb > 0`. The perf data now has a prod-sized snapshot and profiles.
