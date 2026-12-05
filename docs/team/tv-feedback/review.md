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

## Phase C (T6–T8): first pass, 2026-12-05: PASS with minors

No blockers or majors. Minors:
1. Shows that left the server cost a TMDB call per pass, forever.
2. A NULL or non-numeric Plex key skipped the TF3.2 check (failed open).
3. A Plex outage wasn't visible when some rows were waiting.
4. A viewer could be marked abandoned right after finishing a season (resumed late in a season).
5. The dm.py docstring didn't mention the show wording or the guard.

Missing tests: caught up on a known season, the 404 cache, the guard drop count.

## Phase C re-check, 2026-12-05: PASS, with one new minor

The once-per-show drop was counted but not logged. Fixed: one log line with no IDs, plus a caplog test.

## Phase C second re-check, 2026-12-05: PASS

No open findings. Applied as build notes in plan §8:
- Plex is checked first and gone shows cost no TMDB call;
- no usable key fails closed (`unverified`);
- a Plex failure fails the pass;
- a finished season excludes the pair from the abandoned check, and `quiet_inputs` drops abandoned when a finish exists;
- the guard drop is counted and logged.

## T9: first pass, 2026-12-05: CHANGES REQUESTED

Majors:
1. Quiet-list titles had no TMDB-cache fallback, so the switch-over rows were mostly untitled.
2. Switch-over rows flooded the "last 30 days" list (filtered on `recorded_at`), and the 200 limit cut it without saying so.

Minors:
3. The "Dropped" note wasn't true at every value.
4. Answered counted undelivered prompts.
5. The static privacy guard missed the console helpers and lineage/score/pipeline, and didn't check its globs matched anything.
6. The pick-page test only looked for the word "quiet".

## T9 re-check, 2026-12-05: PASS

All six fixed with tests:
- the title prefers the viewer's own row, then the cache;
- the list is `live_only` and says "and N more";
- the note is accurate;
- Answered counts delivered prompts only;
- the guard is broadened and non-vacuous;
- `explain()` is compared with and without quiet rows.

Notes applied: a malformed cache body falls back instead of a 500 (tested), and the T35 amendment says to relax the privacy test on purpose.

## Hotfix (quiet_rows on SQLite 3.46), 2026-12-05: PASS

The fix keeps the reviewed semantics: the viewer's own title first, a deterministic fallback, then the TMDB cache. The other new tv-feedback SQL was scanned for 3.46-incompatible constructs and none were found. The comment was reworded to the versions actually seen, and a fallback-order test was added. A checklist line was added for SQLite version drift.
