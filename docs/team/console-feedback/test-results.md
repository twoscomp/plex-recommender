Task: T1    Date: 2026-11-30    Result: PASS
Suite: 39/39  (command: uv run pytest -q; run 3 times, stable. Before my additions: 33/33)

Named T1 tests, all present and meaningful:
- tests/test_lifecycle.py::test_writer_not_blocked_during_lifecycle: a second connection (0.2 s timeout) writes during each Radarr history call, after row 1 is already marked imported. It would raise "database is locked" under the old single end-of-loop commit (confirmed failing against old code by main session). Covers "commits per row".
- tests/test_db.py::test_premigration_copy: v2 file with data, v3 added; asserts copy is v2 (no t3, data kept), v3 applied, splitter handles `;` in string/comment, no .tmp left.
- tests/test_db.py::test_concurrent_migrate_once: 6 threads on a barrier; v3 INSERT runs once, copy exists, no tmp.
- tests/test_db.py::test_busy_timeout_set: PRAGMA busy_timeout = 30000, journal_mode wal.
- Also already present: connection_per_thread, memory shared across threads, fresh DB makes no copy, copy never overwritten, failed migration rolls back, other writer waits for the lock.

New tests added by me (tests/test_db.py):
- test_statement_splitter_matches_executescript_on_real_schema: splitting the real SCHEMA yields the identical sqlite_master as executescript.
- test_splitter_keeps_semicolons_in_strings_and_comments_and_rejects_partial: `;` inside strings/comments is kept; an unterminated string raises ValueError.
- test_memory_db_migrates_without_copy_and_is_current: ":memory:" reaches the current version and creates no files.
- test_old_engine_5s_connection_coexists_with_newer_schema: a plain sqlite3.connect (5 s timeout, the old engine's behaviour) reads and writes http_cache and run on a DB migrated to v3.
- test_new_db_reopened_at_current_version_makes_no_copy: reopening at current version makes no pre-v copy.
- test_concurrent_migrate_once_across_processes: 4 real OS processes (python -I subprocesses) released together by a file flag race to migrate a v2 file; all exit 0, user_version 3, v3 INSERT runs once, copy is v2, no tmp files.

Failures: none against source. One of my own first drafts was wrong (I expected the splitter to reject "CREATE TABLE b (" but sqlite3.complete_statement ignores parentheses); I fixed the test, not src.

Observations (not failures, no src change requested):
- _statements only catches unterminated strings/comments/triggers. An unbalanced statement such as "CREATE TABLE b (;" passes the splitter and fails at execute(); the failure is rolled back (covered by test_failed_migration_rolls_back).
- The premigration copy runs before BEGIN IMMEDIATE and is keyed to version+1 and linked with os.link, so the first copy wins and is never replaced. The cross-process test exercises this race.

Untested criteria (and why):
- Cross-process crash mid-migration (kill -9 while holding BEGIN IMMEDIATE): not simulated; SQLite guarantees rollback and the in-process failure rollback is tested.
- 30 s timeout actually elapsing: not tested (would slow the suite); only the pragma value is asserted, plus waiting behaviour with a shorter hold.
- lifecycle.rotate and other lifecycle write paths are not checked for lock-holding; T1 only names update.

## Re-run after review fixes (2026-11-30)
Result: PASS    Suite: 45/45 (uv run pytest -q; 44/44 before my addition)
Checked that the 5 new tests prove the fixes:
- test_splitter_allows_trailing_comment: comment-only remainder dropped; unterminated statement still raises.
- test_vacuum_failure_aborts_migration_cleanly: forced VACUUM INTO failure (uuid hex pointing at a missing dir) aborts, user_version stays 2, no copy.
- test_link_failure_removes_tmp_and_aborts: os.link failure leaves no .tmp, no copy, version 2.
- test_failure_midway_keeps_progress_and_rerun_finishes: row 1 committed before Radarr failure, rerun finishes row 2.
- test_show_promoted_before_marked_converted: status is still 'imported' while Sonarr is being changed, 'converted' after.
Added: tests/test_lifecycle.py::test_failed_promote_leaves_status_for_retry (Sonarr failure leaves status 'imported' so the next run retries).
The file::memory: branch removal needs no test (":memory:" is still covered by test_memory_db_*).
Failures: none. Source bugs: none.
