# Review: T3 migration v3 (feedback schema) and feedback write helper

**Final verdict: PASS** (third review; tester PASS 135/135)

## Second re-review: PASS

The four minors below are fixed and nothing new was found. Its note (a test wrote `dm_event` via `save_or_queue`) was applied: the test now uses `write_now`. T8 must add the Stop/Not me test now in tasks.md (opt-out and `dm_event` saved together, or the viewer is told it didn't save).

## First re-review: PASS, with four minors (all fixed)

- `oldest_pending_age` raced with the retry thread (IndexError → 500 on `/healthz`, a false Kuma alert). Fixed: head snapshot in try/except. Test: `test_oldest_pending_age_survives_queue_emptied_concurrently`.
- The retry loop held `_lock` through a full 30 s busy wait, delaying answers that only append. Fixed: `feedback_retry` calls `flush(busy_ms=1000)`. Test: `test_retry_loop_uses_short_busy_wait`.
- The `busy_timeout` override restored the module default, not the connection's own value. Fixed. Test: `test_busy_override_restores_the_connections_own_timeout`.
- The guidance split a Stop across `write_now` (opt-out) and `save_or_queue` (`dm_event`), so a busy DB could count a Stop that didn't take effect (M5.7). Fixed in the docstrings, plan §2.2 and T8: both in one `write_now`, confirmed only if saved.

Checked by the reviewer: the savepoint split-transaction check is correct with Python's implicit transactions; `shutdown()` is bounded; ordering holds; the v3 schema covers T4–T8 and T19–T21. Notes: T9 sets `stop_grace_period: 20s`; `dm_event` added to `V3_TABLES`; the main session diffed `tests/fixtures/engine_v2_db.py` against `git show accc5a7:src/recommender/db.py` (identical).

## First review: CHANGES REQUESTED

Findings, most severe first, and what was done (`tests/test_feedback_store.py` unless noted):

1. **[major] `in_transaction` guard could wipe the retry queue.** A caller thread with a stray open transaction made every queued item fail and get discarded. **Fixed:** the guard (`OpenTransaction`) runs before the queue is touched, and a guard failure during a flush leaves the queue intact. Test: `test_open_transaction_on_caller_thread_never_touches_the_queue`.
2. **[major] `INSERT OR IGNORE` skips NOT NULL violations silently.** An unresolvable title (`tmdb_id=None`) would read as "already prompted" and vanish. **Fixed:** `record_watch` and `create_digest` use `ON CONFLICT (...) DO NOTHING`, so only the key conflict is ignored. Tests: `test_record_watch_missing_values_raise_not_skip`, `test_one_digest_per_run`.
3. **[major] `identity.plex_user_id INTEGER PRIMARY KEY` is a rowid alias.** A NULL got an invented account id; verified that `INTEGER NOT NULL PRIMARY KEY` still does this. **Fixed:** `INT NOT NULL PRIMARY KEY`. Test: `test_identity_null_plex_id_refused_not_invented`.
4. **[major] "Queued counts as saved" was applied to every write**, which breaks digest rows (M6.3), DM claims and the cap (M5.3), and cursor reads. **Fixed:** the API is split. `write_now` (raises on busy, never queues) is for state; `save_or_queue` is for answers and DM events only. Reads use `db.conn` directly. Tests: `test_write_now_raises_on_busy_and_never_queues`, `test_reads_never_wait_for_the_write_lock`, `test_kv_set_now_read_directly`.
5. **[major] `discord_optout` keeps only current state**, so the weekly stop history (M1.9) would be lost. **Fixed:** new append-only `dm_event` table (stop / not_me / resume) plus `record_dm_event`. Test: `test_dm_events_are_history_not_state`.
6. **[major] `shutdown()` could block past Swarm's 10 s stop grace period before logging.** **Fixed:** it logs pending labels first, then makes one bounded attempt (lock acquired with a timeout, short busy timeout), then logs the outcome. Tests: `test_shutdown_logs_pending_first_and_is_bounded`, `test_shutdown_saves_when_db_is_free`, `test_shutdown_gives_up_if_a_retry_holds_the_lock`.
7. **[minor] Double 30 s waits while the queue is non-empty.** **Fixed:** while anything is queued, new writes go straight behind it without touching the DB. Test: `test_while_queued_new_writes_go_behind_without_waiting`.
8. **[minor] `identity.first_dm_at` keyed by Plex account only**, so a relink after "Not me" would skip first-contact text. **Fixed:** column dropped; first contact comes from `prompt` per (Plex, Discord) pair (noted in T8).
9. **[minor] A stuck queue or a lost write never turned `/healthz` 503.** **Fixed:** `FeedbackStore.problems()`: 503 when the oldest pending write is older than 10 min, or for 1 h after a refusal or failure. Tests: `test_stuck_queue_reported`, `test_full_queue_refuses_loudly_and_health_reports_loss`, `test_healthz_503_when_feedback_lost`.
10. **[minor] `pending` vs plan's `posting`.** **Fixed:** `posting`.
11. **[minor] User IDs in log labels.** **Fixed:** the docstring rule (labels carry kinds and prompt/digest ids only); test labels changed.
12. **[minor] A write function calling `commit()` split the transaction silently.** **Fixed:** a savepoint check raises `SplitTransaction` (an `in_transaction` check alone misses commit-then-write). Test: `test_write_fn_that_commits_itself_is_refused`.

Missing tests listed by the reviewer: all added, plus `test_identity_upsert_race_for_one_discord_id_conflicts`. The misnamed tester test is replaced by `test_watch_event_once_per_season`.

Notes taken:
- No CHECK constraints (widening one later needs a table rebuild); the full status sets are in schema comments, including `sending`/`expired`.
- "First finish wins" in `watch_event` is intended (recorded in plan §2.2).
- Season 0 is also TMDB "Specials": T6 branches on `media_type` (added to T6).
- The startup migration under a held engine lock restarts until the lock frees: noted in the T9 runbook.

Also fixed while re-running: `tests/test_supervisor.py::test_long_failure_streak_leaves_siblings_running` (from T2) was flaky because of a threaded pass under a fixed event-loop budget. The pass is now async and `_run_until` is time-bounded; it passed 30 of 30 runs.
