Task: T9    Date: 2026-12-02    Result: PASS
Suite: 1874/1875 passed + 1 xfail  (command: uv run pytest -q; the xfail is the existing one)

New tests (tests/test_explain_batch.py, added to the 22 already there; the file now has 40 cases):
- test_two_runs_in_one_window_newer_wins_and_unit_counts_reset: the newer run's window wins; a pick capped at 2 units gets one more (counts reset).
- test_click_during_window_is_one_unit_not_two, test_click_while_batch_queued_then_written_is_one_unit: a click and the batch on one pick make one attempt row.
- test_followup_without_recommendation_rows: no rows (failed add) gives ("complete", "0 of 0 written"), no crash.
- test_followup_daily_limit_reached: "daily limit reached (1)" when a click-queued job hits the limit.
- test_followup_limit_hit_by_batch_alone: the batch stops queuing at the limit; the rest read "not tried yet".
- test_followup_upsert_does_not_rewrite_unchanged_row: unchanged status/detail leaves `at` and total_changes alone; a changed count rewrites.
- test_settled_batch_pass_costs_no_facts_builds_after_first_settle: settled pass = 0 explain() and 0 build_facts calls.
- test_unsettled_pass_cost_is_bounded_by_picks: with all picks withheld, at most 1 build_facts per pick per pass.
- test_changed_facts_mid_window: a candidate-rank change moves the facts hash; same window does not re-check (see Findings), a new window rewrites it.
- test_run_page_with_and_without_followup: no "Explanations" line without a row; with one it shows, HTML-escaped.
- test_console_registers_exactly_three_loops_and_no_health_condition: explainer on vs off differ by exactly explain_work/explain_batch/explain_prune; /healthz ok and problems identical.
- test_shutdown_stop_with_queued_units: stop() returns the queued count, the worker then drains nothing and makes no model call.
- test_serve_finally_logs_dropped_units: drives serve()'s finally; the warning names the count (3).

Mutation check: replaced `and (not ok_only or r["why_status"] == "ok")` in `_current` with nothing. test_withheld_retried_in_the_next_window failed. Restored; sha256 of service.py matches the pre-mutation hash.

Failures: none.

Findings (no failing test; for the reviewer/owner):
- A pick "settled" in a window is never re-checked in that window. If its facts change mid-window (rule effect, candidate change), the batch does not rewrite it until the next window; opening the page does (E5.5). Probably acceptable (it is what makes a settled pass cost 0), but plan §2.5 doesn't say it. Pinned by test_changed_facts_mid_window.
- A run with no recommendation rows reports "complete" / "0 of 0 written" in its follow-up. Misleading for a failed add; consider skipping the line when there are no picks. Pinned as today's behaviour.
- "daily limit reached" only appears when a click-queued job hit the limit. When the batch alone runs out of units, the rest read "not tried yet" (no job exists). Pinned.
- A failed window: the follow-up for a run with units still queued reads "still being written" only while the in-memory job exists; after a restart it reads "not tried yet" until the next batch pass.

Untested criteria (and why):
- Real uvicorn/SIGTERM shutdown: serve()'s finally is driven with asyncio.wait patched to raise; the signal path itself is not exercised.
- Real supervisor timing (initial_delay, 2 s / 60 s cadence): only registration is checked.
Re-run after review fixes (main session): PASS, 1884 + 1 xfail. Follow-ups kept after the window; per-pick try/except with an error count; explain_batch age + explain_work failures in /healthz; daily-limit reason; click-aware units and hold; NULL-trigger runs; window-run retries first; follow-up counts by the shown row; withheld re-batched once per later window then waits; no line for a run without picks; unchanged follow-ups take no lock; shutdown log counts the unit in progress.
Final (main session, after the PASS minor): 1885 passed + 1 xfail; no facts rebuilds once today's units are used up.
