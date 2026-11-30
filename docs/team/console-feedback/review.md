# Review: T13 response archive and archive-mode clients

**Final verdict: PASS** (re-checked by the same reviewer; suite 504/504)

## Re-check: PASS
All six fixes verified, nothing new. Notes applied: the 86/94 MB figures are now in plan §5's Memory row too. Dev DBs: `data/engine.db` is still v2 and checks use fresh copies, so the renamed `archived_at` column is created new; a DB already migrated to the old v4 would need its pre-v4 copy restored.

## First review: CHANGES REQUESTED (all fixed)

1. **[major] The recorder kept every parsed body alive for the whole run** (several times the 25.6 MB of JSON), risking an OOM kill of the Monday run against the engine's 256 MB, which no "best effort" catch survives. **Fixed:** `Recorder.add` compresses at once and keeps one blob per distinct content (also immune to later in-place mutation). **Measured** on the dev DB copy (snapshot 10): peak RSS 86 MB for the cycle alone, 94 MB with recording, lineage and the archive save. In R10 and §5. Test: `test_recorder_holds_compressed_bodies_and_isnt_affected_by_later_mutation`.
2. **[minor] prune kept mappings whose run row is gone.** **Fixed:** `OR run_id NOT IN (SELECT id FROM run)`. Test: `test_prune_drops_orphan_mappings`.
3. **[minor] The cache key formula was duplicated** (drift → every replay misses). **Fixed:** `Tmdb.cache_key`, used by the client (incl. both 404 branches) and `ArchiveTmdb`. Test: `test_cache_key_is_shared_by_client_and_archive`.
4. **[minor] `fetched_at` was the save time.** **Fixed:** column renamed `archived_at` (v4 still editable).
5. **[minor] `archive-prune --older-than 0` would drop everything; "400days" crashed.** **Fixed:** < 30 days needs `--force`; "d"/"days" accepted; malformed input is a clean error. Test: `test_archive_prune_refuses_small_or_malformed_values`.
6. **[minor] The plan still promised `ArchiveLlm`.** **Fixed:** plan rows updated (replays and previews use `run_input`'s suggestions).

Missing tests added: run_once writes the archive (`test_run_once_writes_the_archive`); details 404 recorded live then replayed; the end-to-end replay now provably hits 404s (`NOT_FOUND` asserted). The tester covered non-404 errors and the recorder reset.

Notes carried to tasks.md: T14 says "no archive for this run" when there are no rows; T16's cache-only recording client, the 404-vs-never-fetched question, and the immutable source DB.

The tester's first pass: PASS (497); its one skip-guard was removed (the dry-run test now asserts the archive was written).
