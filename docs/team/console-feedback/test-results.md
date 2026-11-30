Task: T12    Date: 2026-11-30    Result: FAIL
Suite: 466/467 passed  (command: uv run pytest -q)

New/changed tests (tests/test_lineage.py unless noted):
- (existing, checked) test_seed_edges_and_seed_users_persisted, test_run_input_config_hash, test_persist_failure_does_not_fail_run, test_trigger_recorded_schedule_manual_topoff, test_persist_is_one_transaction, test_lanes_without_suggestions_are_still_written, test_cli_commands_pass_their_trigger; tests/test_lifecycle.py::test_dry_run_writes_no_lifecycle_status. All pass and assert each acceptance point (rows, one transaction, config+hash+inputs, trigger values, failure leaves run ok with lineage='none').
- test_persist_twice_same_run_is_clean: a second persist for the same run fails (UNIQUE on seed) and rolls back; first write intact. PASS.
- test_record_lineage_retry_does_not_mark_good_lineage_none: FAIL (see below).
- test_busy_db_fails_safe_without_raising: another connection holds BEGIN IMMEDIATE; record_lineage returns "lineage not recorded..." and writes no partial rows (checklist: busy DB, fail safe).
- test_lineage_message_is_bounded: error text capped at 300 chars (checklist: errors in report).
- test_config_json_holds_no_secret_fields: no api_key/token/password/secret in stored config (checklist: secrets).
- test_topoff_raised_caps_in_run_input_config, test_cmd_topoff_records_raised_caps: raised caps land in run_input.config and change the hash.
- test_serve_four_day_guard_counts_a_topoff_run: a topoff run is kind='run' with trigger topoff, and cmd_serve skips the slot (guard unchanged).
- test_dry_run_command_records_replayed_snapshot_and_no_trigger: cmd_dry_run stores snapshot_run_id = replayed snapshot, trigger NULL, run_input row.
- test_dry_run_summary_and_report_on_lineage_failure: dry run with persist failure: run ok, trigger NULL, lineage 'none', summary["lineage"] set.
- test_old_engine_runs_on_db_with_lineage_rows: prod engine db.py (engine_v2_db.py) starts runs and saves snapshots on a DB holding lineage rows.

Failures:
- tests/test_lineage.py::test_record_lineage_retry_does_not_mark_good_lineage_none: calling record_lineage twice for one run: the second persist hits IntegrityError (seed insert is a plain INSERT, lineage.py:71), the except path then runs "UPDATE run SET lineage='none', lineage_gaps=['lineage not recorded']" (lineage.py:~117) on a run whose first, complete lineage is still there. Result: run says lineage='none' while its rows exist. Likely cause: the failure handler doesn't check whether the run already has lineage = 'native'. Severity low: run_once/cmd_dry_run call it once per run today, so it needs a retry path (T16 backfill, T32 preview) to bite. Options for the main session: guard the UPDATE with "AND lineage IS NOT 'native'" (or make persist_cycle idempotent by deleting the run's rows first), or drop the test and record the limit. I did not touch src/.

Untested criteria (and why):
- Real LLM/TMDB-backed cycle and file size (0.87 MB): done by the main session on a dev copy; not repeated here (no network, data/engine.db untouched).
- Dry-run lifecycle never calling Radarr/Sonarr: promotion was already guarded by `not dry_run`; test_dry_run_writes_no_lifecycle_status covers DB writes only (rotate's own dry_run guard is not re-tested here).

## Re-run after fixes (main session, 2026-11-30)
Result: PASS. Suite: 472/472 (command: uv run pytest -q; ~17 s, the busy-DB test now shortens the busy timeout).
Fixed: `persist_cycle` replaces a run's rows (the tester's failing retry test passes); the gap mark never downgrades `native` and waits 2 s at most; engine-only `config_hash`; `"v": 1` in inputs; `lineage`/`gaps` params; dry-run rotation counts this pass's imports; `topoff` honours config `dry_run`. Added: `test_config_hash_ignores_console_settings_but_not_engine_ones`, `test_run_inputs_versioned_and_empty_cycle`, `test_persist_backfill_lineage_and_gaps`, `test_topoff_honours_config_dry_run`, `test_dry_run_rotation_counts_imports_found_this_pass`.

## Re-run after re-check minors (main session)
Result: PASS. Suite: 474/474. Added `test_every_config_section_is_classified_for_the_hash`, `test_gap_mark_never_downgrades_a_backfilled_run`; the busy-DB test checks a clean connection and `finish_run`.
