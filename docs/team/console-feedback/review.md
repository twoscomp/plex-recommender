# Review: T12 persist_cycle, run inputs and triggers

**Final verdict: PASS** (two re-checks by the same reviewer; suite 474/474)

## Second re-check: PASS
No findings.

## First re-check: PASS, one minor (fixed)
- The gap-mark guard (`IS NOT 'native'`) could still downgrade a complete backfill record. **Fixed:** only `lineage IS NULL OR lineage = 'none'` is marked. Test: `test_gap_mark_never_downgrades_a_backfilled_run`. The busy-DB test now checks the connection is clean and `finish_run` works. `NON_ENGINE_SECTIONS` + `test_every_config_section_is_classified_for_the_hash`; T28/T31/T35 notes in tasks.md. Owner-facing behaviour change: `topoff` honours config `dry_run`.

## First review: PASS, three minors (fixed) plus notes
- Dry-run rotation was under-reported (rotate read only DB imports; a dry run no longer writes them). **Fixed:** `rotate(..., found_imports)` merges imports found this pass. Test: `test_dry_run_rotation_counts_imports_found_this_pass`.
- Re-recording a run wasn't idempotent (also the tester's first-pass FAIL: a retry hit the PK and the failure handler then marked complete lineage 'none'). **Fixed:** `persist_cycle` deletes the run's lineage rows first (same transaction); the gap mark never downgrades a `native` run. Tester's `test_record_lineage_retry_does_not_mark_good_lineage_none` passes.
- `config_hash` covered console/deployment settings (emptying the DM allowlist would look like a config change). **Fixed:** the hash covers `ENGINE_SECTIONS` only; the full config is still stored. Test: `test_config_hash_ignores_console_settings_but_not_engine_ones`.

Notes taken: the gap-mark write uses a 2 s busy wait (`write_now(busy_ms=)`), bounding a busy-DB worst case; `run_inputs` has `"v": 1`; `persist_cycle(lineage=, gaps=)` for T16; pre-existing bug fixed: `topoff` now honours config `dry_run` (test `test_topoff_honours_config_dry_run`). Carried to tasks.md: T14 replay overrides `data_dir`/`dry_run` and reads `v`; T19 selects `run_trigger IN ('schedule','manual')`; T23 never renders the raw config and joins `recommendation` for "added". Left as is: `lineage.py` uses `feedback.store.FeedbackStore` (generic; a neutral home can come later).

Missing tests: `cmd_dry_run` lineage (the tester added it), real lock contention (tester added; now runs in ~2 s with a shortened timeout), `run_inputs` with no lanes (added).
