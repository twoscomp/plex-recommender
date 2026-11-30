# Review: T10 migration v4 (lineage schema)

**Final verdict: PASS** (re-checked by the same reviewer; suite 428/428)

## Re-check: PASS
All fixes correct, nothing new. Its one minor (three tester tests asserting `user_version == 4`) was applied: they use `len(SCHEMA)`. Note: `run_followup` keeps the latest status only, so retry/failure history goes to the run report or the log (T19/T38).

## First review: PASS, four minors (fixed)
- `run_followup` had no uniqueness rule; a restart could double-record an outcome, and a later UNIQUE would fail on prod duplicates. **Fixed:** `UNIQUE (run_id, kind)` (latest status, upserted); the summaries drift check logs in kv. Plan §2.2 records it.
- `seed_user_run` was redundant with the PK; viewer lookups had no index. **Fixed:** replaced by `seed_user_viewer (plex_user_id)`.
- `run.trigger` relied on SQLite's keyword fallback. **Fixed:** renamed `run_trigger` (plan, tasks updated); checklist line added.
- Two tests hard-coded `user_version == 4`. **Fixed:** `len(SCHEMA)`.

Missing tests added: NULL cases for every remaining key column; `test_v4_key_shapes_later_tasks_rely_on` (one title in two lanes, both edge directions, duplicate run_response refused, run_followup upsert); `test_old_queries_still_work` checks the version after the old engine opens it.

Notes carried into tasks.md: T11 skips `__owner_rating__` in seed viewers and stores `main_genre` in `candidate.features`; T12 stores full LLM suggestions in `run_input.inputs`; T13 archives negative answers; T16b writes `recommendation_event`; T32 decides preview persistence; T11 restores the dev DB from its pre-v4 copy before the dry-run check. Checklist: never ADD COLUMN to `id_map`/`http_cache`/`snapshot` (positional inserts). Runbook T9: worktree of the T8 commit, a SCHEMA-length check on the built image, hotfixes branched off 923d3f4. `run.lineage` NULL means none (comment added).

Before review, the tester's first pass was FAIL: `response_blob.hash TEXT PRIMARY KEY` accepted NULLs (SQLite quirk for non-INTEGER PKs). **Fixed:** `TEXT NOT NULL PRIMARY KEY`; checklist line added.
