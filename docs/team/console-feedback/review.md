# Review: T11 pipeline captures lineage without changing picks

**Final verdict: PASS** (re-checked by the same reviewer; suite 445/445)

## Re-check: PASS
No findings; the fixes don't change picks and the new tests can fail. Notes: T12 treats the shared `LaneResult.inputs` as read-only (tasks.md). The real-data checks ran on fresh `.backup` copies of `data/engine.db`, which is still at v2 (never migrated in place), so each copy migrated to the current v4 including the new columns.

## First review: PASS, seven minors (fixed)
Verified observation-only, line by line: drop order, overflow slicing, select's choice, the explicit-input defaults, dataclass defaults; the LLM prompt (and so its cache key) is unchanged.

- `mmr_penalty` defaulted to 0.0, so a runner-up looked "unpenalised". **Fixed:** None unless picked. Test: `test_mmr_penalty_none_unless_picked_and_select_resets`.
- `select` left stale marks on a second call (previews/counterfactuals). **Fixed:** it clears slot/pick_rank/mmr_penalty first. Same test.
- The `recommended` set used wasn't returned (re-reading after `add_picks` would break replay). **Fixed:** `LaneResult.inputs` (`today`, `recommended`), and `recommended` accepts JSON lists. Test: `test_inputs_used_are_returned_and_json_lists_accepted`.
- Given suggestions had report-breaking stats. **Fixed:** asked/returned/resolved = given count. T12 stores `r.llm` in `run_input` (tasks.md).
- A lane missing from given suggestions is silently empty. **Recorded:** T12 writes every enabled lane; replay raises on a missing lane (T14 in tasks.md).
- The owner-rating test didn't prove the filter matters; no request-only viewer. **Fixed:** `test_owner_rating_affects_strength_but_never_viewers`.
- The pool-cap test checked bookkeeping only. **Fixed:** `golden_cap40.json` captured from the pre-refactor code (7e00782); `test_pool_cap_picks_unchanged`.

Taken now while v4 is editable: `candidate.pick_rank/slot/main_genre/genres`, `seed_user.share` (contribution to the seed's strength). Real-data check re-run after the fixes: old (7e00782) vs new on dev DB snapshots 1 and 10, cache-only TMDB: identical.

The tester's first pass: PASS (441), with a mutation check showing the golden test catches decision changes; it added a reserved-slot test (the only mutation the golden missed) and direct tests for the 7 drop sites the fixture doesn't reach.
