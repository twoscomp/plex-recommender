# tv-feedback reviews

## Phase A (T1–T3): first pass, 2026-12-05: CHANGES REQUESTED

The migration is safe: v8 is additive, v4–v7 are byte-identical, and the old engine and console return early on v8. Findings:
1. (blocking) `ProgressUpdate` decisions were missing from shows.py, and the comeback test couldn't fail.
2. (blocking) `set_state` had no compare-and-set, so the poller and the abandoned pass could race.
3. A special aired last broke `aired_in_season` for every regular season.
4. `show_history` trusted Tautulli's server-side filter.
5. An unmatched episode number (None) would stall the pass on NOT NULL.
6. `abandon_clock` used numberless TMDB entries.
7. The compatibility test was mislabelled: the engine is 6, the rollback console is 7.
8. `live_at` wasn't the earliest live play.

Missing tests: DST day start, season-0 last aired, compare-and-set interleavings, the filter-ignoring fake, episode None, real counting.

## Phase A re-check, 2026-12-05: PASS

All 8 are fixed: `progress_step`/`Step`, compare-and-set `set_state`, `mark_reached`, `mark_abandoned`, plus the tests. Notes carried into T4/T5:
- compute `pre_launch_episodes` from `episode_watch` after `add_episodes`;
- decide what a late pre-launch row does;
- with Q3 off, `mark_reached` finding `abandoned` should recompute `prompt`.

Test leftovers cleaned up.

## Phase B (T4–T5): first pass, 2026-12-05: PASS with minors

No blockers or majors. Minors:
1. The first-sight history could pull in a later row of the same pass, so on a retry that row's live effects (the finish signal) were lost.
2. The go-live boundary test couldn't fail.
3. The named test `test_pending_old_event_blocks_show_prompt` was missing.
4. `_finish` still had a dead per-season TV branch.

Missing test: no ids in logs over a full pass. Notes:
- don't deploy `main` between TF-T5 and TF-T6;
- the T11 rollback must drop pending season-0 events;
- note the deploy gap in the ops log;
- rewatches were treated inconsistently.

## Phase B re-check, 2026-12-05: PASS

All four fixed, each with a test that fails if the fix is undone:
- `pass_rows` is excluded from the history;
- the boundary test asserts `finished_at == LIVE`;
- the named test is added;
- `_finish` is movie-only.

The rewatch rule now applies: live effects only for a play new to `episode_watch`. The log test is added.
