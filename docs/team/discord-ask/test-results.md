# discord-ask test results

## T1 (migration v7 and the ask store)

Task: T1    Date: 2026-12-03    Result: PASS
Suite: 2129 passed, 1 xfailed (of 2130)  (command: uv run pytest -q; about 4 minutes)

Existing T1 tests (written with the task) cover every named test in tasks.md and all pass:
v6-to-v7 on a fixture db (with `.pre-v7` copy), additive/no CHECKs, idempotent, engine v6 code on a v7 db, NOT NULL key
columns, atomic claims (two threads), Chicago day across DST, owner daily limit, rejected calls nothing, reservation cap,
late-answer CAS, confirm CAS (two threads), request row once per confirm/title, link hint once a day, 30-day prune.
`seerr_request_id INT NOT NULL PRIMARY KEY` belongs to the deferred K8 table: not applicable.

New/changed tests (tests/test_ask_store.py):
- test_stale_started_swept_keeps_calls_counted (replaces test_stale_started_swept_frees_reservation): the source changed
  during this run so a swept question keeps its reserved calls as actual (billed) calls; the old test asserted the
  reservation was freed and failed against the new source. Updated to the new semantics (A8.2).
- test_finish_failed_or_no_answer_keeps_reserved_calls_answered_uses_actual: failed/no_answer count at least the reserved
  calls, answered counts the actual number (A8.2).
- test_finish_answered_without_calls_for_no_model_question: no-model question finishes with 0 calls.
- test_helpers_never_commit_failure_rolls_back_claim: a claim in write_now that later raises leaves no row.
- test_capped_row_counts_toward_person_limit_and_reserves_nothing: a `capped` row reserves 0 and counts toward A8.1 (plan 2.7).
- test_recent_started_not_swept_and_retry_of_stored: boundary of the stale sweep; retry_of, name, plex id stored.
- test_swept_question_late_answer_discarded: late worker after a sweep is discarded (A7.5).
- test_prune_question_days_override_and_boundary: `question_days` parameter (A9.2).
- test_refusal_rows_carry_no_text: refusal rows store no question text.

Failures: none in the final run. An earlier full run (mid-edit of the source) failed three tests in
tests/test_explain_store.py (v6 assertions); they pass on the final tree.
Source bugs found: none.
Notes for the main session:
- The sweep and finish semantics changed while I was testing; if they change again, test_stale_started_swept_keeps_calls_counted
  and test_finish_failed_or_no_answer_keeps_reserved_calls_answered_uses_actual need to follow.
- A `capped` question counts toward the person's 10-minute and daily limits (only `limited`, `off`, `not_allowed`,
  `not_member` are uncounted). That matches plan 2.7; now pinned by a test.
Untested criteria: none for T1 (A9.1 display and the owner page belong to later tasks).

### T1 re-check (main session, after review fixes)

Fixes: unanswered/stale questions count at least their reserved model calls; the daily limit is checked before the 10-minute window; the window's retry time is right when the limit is lowered; three `test_explain_store.py` assertions unpinned from v6. Tests added: `test_unanswered_finish_counts_reserved_calls[no_answer, failed]`, `test_answered_finish_counts_actual_calls`, `test_both_limits_hit_says_tomorrow`, `test_window_limit_lowered_gives_true_retry_time`, `test_finish_on_limited_or_capped_row_writes_nothing`, `test_start_request_null_key_raises_not_swallowed`.

`uv run pytest -q`: **2135 passed, 1 xfailed** (243 s).
