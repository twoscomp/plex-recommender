Task: T13    Date: 2026-11-30    Result: PASS
Suite: 497/497  (command: uv run pytest -q)

New/changed tests (all in tests/test_archive.py; the first six are the implementer's):
- test_keys_read_during_run_archived_zlib_dedup — only reads during recording are archived, cache hits too, 404 sentinel, zlib(JSON), blob dedup across keys and runs (M2.3, "archives exactly what it read")
- test_archive_tmdb_never_hits_network — misses raise ArchiveMiss, get raises, 404 sentinel replays as live code's [] / {} (archive-mode clients raise)
- test_replay_from_archive_matches_and_ignores_later_cache — end to end record, overwrite http_cache, replay gives identical picks
- test_prune_older_than; test_record_run_failure_is_reported_not_raised; test_llm_answer_recorded_under_its_cache_key
Added in this pass:
- test_recorder_reset_when_run_cycle_raises — run_once resets tmdb.recorder on failure, run marked failed, nothing half-archived
- test_run_once_archives_cycle_reads_only_not_collect — collect-phase reads are not archived
- test_report_joins_lineage_and_archive_messages / test_archive_failure_alone_reported_lineage_still_recorded — messages joined with "; ", run stays ok, lineage independent
- test_busy_db_archive_fails_safe — locked DB: record_run returns a bounded message, no partial rows, connection clean (checklist: busy DB)
- test_dry_run_command_resets_recorder_and_archives — cmd_dry_run records during the cycle and resets after
- test_non_404_error_not_recorded_and_404_reraised — a 500 records nothing; a 404 records NOT_FOUND and still raises
- test_details_404_replays_as_empty_dict_identically — details 404 (cached {} live) replays as {} and the replay writes no cache
- test_recorder_first_body_wins; test_save_replaces_a_runs_mapping
- test_llm_resolve_uses_archive_search_and_misses_raise — LlmSource.resolve over ArchiveTmdb; unread search raises ArchiveMiss
- test_prune_boundaries_and_empty — started_at == cutoff kept, 1 s older removed, idempotent, empty DB
- test_archive_prune_cli_parsing[400d|400|0.5d], test_archive_prune_requires_older_than
- test_api_key_never_in_archived_keys_or_bodies — the client sends the key (spied), yet no archived key, body or decompressed blob contains it (checklist: secrets)

Failures: none.

Untested criteria (and why):
- R10 size figures (10.3 MB / 0.6 MB) come from the main session's measurement on the dev DB copy; not reproducible in a unit test (no data/engine.db access by constraint). Plan R10 text already carries them.
- LLM "unavailable" (no answer) path is not asserted as unrecorded; it returns before the recorder call by inspection (llm.py:98-100).
- A key first read as 404 and later as 200 in the same run keeps the 404 (first wins, tested on the Recorder only); not reachable in practice.
- Replay command itself is T14.

## Re-run after review fixes (main session)
Result: PASS. Suite: 504/504. Recorder compresses at record time; prune drops orphans; shared `Tmdb.cache_key`; `archived_at`; prune guard. Peak RSS measured: 86 MB (cycle) / 94 MB (with recording, lineage, archive save). The replay test now asserts a recorded 404; the dry-run test's skip guard is removed.
