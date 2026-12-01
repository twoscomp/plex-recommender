Task: T16b    Date: 2026-11-30    Result: PASS
Suite: 628/628  (command: uv run pytest -q)

New/changed tests (tester additions in tests/test_lifecycle.py; the implementer's 7 + tests/test_seerr.py (8) reviewed and kept):
- test_search_fails_after_update_is_retried_idempotently — update OK, search_series ApiError: row stays imported, next pass converts, repeating update/search is harmless (G1).
- test_non_api_error_in_promote_propagates_and_row_stays_imported — a KeyError is not swallowed; row stays imported, no event written.
- test_failed_promotion_event_uses_pass_time_and_is_capped — failed-promotion event `at` == pass `now`, detail <= 300 chars.
- test_movie_conversion_writes_converted_event_with_pass_time — movie conversion: status converted, one event, `at` == now, no promotion.
Already covered by the implementer's tests: test_promote_api_error_not_marked_converted, test_promote_retried_next_run (also checks no second promotion once converted), test_promote_retried_even_after_the_window_closes, test_each_status_change_writes_one_event_in_the_same_commit (imported/failed_download/not_converted, `at`==now), test_status_change_and_event_commit_together, test_dry_run_writes_no_events; test_seerr.py (paging, capped page size, short list, repeated ids).

Mutation check: replaced the `continue` after a failed promotion with `pass` (so the row is written 'converted' anyway). Failed: test_promote_api_error_not_marked_converted, test_promote_retried_next_run, test_promote_retried_even_after_the_window_closes, and the new search-fails test (4 failures). Source restored afterwards; suite is back to 628 passing.

Failures: none.

Untested criteria (and why):
- `collect` survives a capped Seerr page size end to end: no collect test harness exists (no tests/test_collect*); collect.py:94 just iterates `c.seerr.requests()`, and requests() itself is tested with MockTransport. Not added.
- Secrets in the stored error string: the event detail stores `str(ApiError)`, which is the client's message (method, path, status). I did not verify that BaseClient never includes query strings or headers; reviewer should confirm against clients/base.py (the Seerr key is a header, so not expected).
- Busy-DB behavior of the new event writes: covered by the existing test_writer_not_blocked_during_lifecycle for the per-row commit; no dedicated test for _event.

## Re-run after review fixes (main session)
Result: PASS. Suite 643/643. Covered: permanent promotion failures (404/410/400/422, series gone from the snapshot, wrong-shaped response) are terminal after one pass (converted, "not promoted: ..."), not retried, one event over three passes; transient failures (no response, 401/403/429/5xx) retried every pass with a single `promotion_failed` event, plus a new event when the error changes; no response body in `detail`; a failed transition rolls back and releases the lock (another connection writes at once); `imported` events stamped with the import time; Seerr re-reads once on a request added mid-read and raises on a second bad read. The tester's KeyError test now expects a terminal conversion instead of a crash (G1).
