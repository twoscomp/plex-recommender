Task: T3    Date: 2026-11-30    Result: PASS
Suite: 122/122  (command: uv run pytest -q)
New/changed tests (this pass, all in tests/test_feedback_store.py; the author's tests in test_db.py and test_feedback_store.py were reviewed and kept as is):
- test_old_engine_opens_and_writes_while_console_holds_a_write: old engine (verbatim v2 db.py, 5 s timeout) opens a v3 DB and writes while a console write is in flight. It waits, then succeeds, and the console's row lands (plan 2.10, T3 "engine runs unchanged").
- test_crash_mid_write_leaves_no_partial_rows: an exception raised mid-fn (KeyboardInterrupt) rolls everything back and the connection stays usable (no partial rows).
- test_queued_write_that_crashes_midway_rolls_back_and_later_writes_proceed: a queued write that fails later leaves no partial row, is counted, and the next queued write still lands.
- test_lock_taken_before_statement_in_fn_is_not_lost: a busy error raised from inside fn rolls back and queues the whole write, then retries it whole.
- test_save_answer_updates_plex_user_id_when_linked_later_and_keeps_created_at: later link updates plex_user_id, created_at is unchanged, a different pick is a separate row (M6.9).
- test_queue_order_across_threads_is_fifo_by_arrival: writes from separate threads flush in arrival order.
- test_null_rec_id_duplicates_in_prompt_free_feedback_and_different_season_allowed: watch_event once per season, a new season is allowed.
  (The name of the last test is clumsy; it covers watch_event only.)
Already covered by the author, checked to fail if the criterion broke: the six named T3 tests, full queue refusal, shutdown logging, v2->v3 on a fixture DB, NULL rec_id feedback duplicates, busy-timeout wait vs queue.
Failures: none
Untested criteria (and why):
- The real 30 s timeout is never waited on; tests shorten db.BUSY_TIMEOUT_S to 0.2 s (the constant is read at connect time).
- The reverse race (old engine's 5 s timeout expiring while the console holds a write for more than 5 s) is not tested. The console's writes are short single transactions, so this is reasoned, not proven.
- No test of the console's 15 s feedback_retry loop timing, only that it is registered and /healthz shows the queue (test_console_registers_retry_loop_and_reports_queue).
- No data-loss test for a hard process kill with a non-empty queue; in-memory by design, shutdown() only logs.

## Re-run after review (2026-11-30)
Result: PASS
Suite: 132/132 (uv run pytest -q), run 4 times in a row: 132 passed each time. The threaded and subprocess files (test_feedback_store.py, test_db.py, test_supervisor.py) were also run 8 more times: no failures, no flakes.
Coverage check of the rework: each of the 12 review findings has a named test in tests/test_feedback_store.py (open-transaction guard before queue access, ON CONFLICT DO NOTHING with NOT NULL raising, identity NULL plex id refused, write_now vs save_or_queue split, dm_event history, bounded shutdown, no double wait while queued, problems()/healthz 503, SplitTransaction). No gaps found, so no tests were added in this pass. All my earlier T3 tests were kept (ported to the new API).
Still untested (unchanged): the real 30 s timeout (tests shorten it), an old-engine 5 s timeout expiring behind a console write longer than 5 s, the 15 s retry loop timing, and loss of the in-memory queue on a hard kill.

## Re-run after re-re-review fixes (2026-11-30)
Result: PASS
Suite: 135/135 (uv run pytest -q), run twice: 135 passed both times.
Coverage of the fixes:
- oldest_pending_age race: test_oldest_pending_age_survives_queue_emptied_concurrently.
- _run restores the connection's own busy_timeout: test_busy_override_restores_the_connections_own_timeout.
- feedback_retry uses flush(busy_ms=1000): test_retry_loop_uses_short_busy_wait.
- dm_event is in V3_TABLES, so test_v2_to_v3_on_fixture_db now checks it.
- The Stop/Not me single write_now is a docstring and T8 note only, so there is no code to test here. T8 must test it.
No new tests were added in this pass.
