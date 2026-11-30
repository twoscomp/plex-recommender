# Review: T14 replay and explain

**Final verdict: PASS** (same reviewer, two re-checks; suite 553/553)

## First review: CHANGES REQUESTED (all fixed)
1. **[major] The explain dict changed shape by branch, and could be blank** (no-lineage and unknown shapes missing keys; empty reasons). **Fixed:** one fixed `KEYS` set built from message defaults; `_checked` enforces it; contract documented. Test: `test_every_shape_has_the_same_keys_and_nothing_blank` (picked, ranked, dropped, unknown, no lineage, lineage failed).
2. **[minor] A missing weight showed as None and was sorted by raw value**, though scoring treats it as 0. **Fixed:** 0.0 when weights were recorded; None plus a gap only when they weren't. Test: `test_missing_weight_counts_as_zero_and_ranks_last`.
3. **[minor] The LLM-lane check was near tautological.** **Fixed:** checked against the rebuilt config's enabled lanes. Test: `test_replay_lane_missing_from_inputs_but_enabled_in_config`.
4. **[minor] Broken stored data escaped as tracebacks (exit 1 = "differs").** **Fixed:** a missing snapshot, invalid config, bad or null date all raise ReplayUnavailable (exit 2); explain's usage errors return 2.

Notes applied: ISO times with offset, the viewer "a Plex account (name unknown)", "not added (see the run report)", deterministic ordering, unused test imports removed. Missing tests added (dry_run/data_dir override, zero-pick lane, lineage-failed run, inputs reaching run_cycle).

## Re-check: PASS
Notes applied: a blank that slips through becomes a message plus a named gap (no 500 on the why page); `sources` and `other_lanes` messages; full contract comment; `--json` keeps `KEYS` order.

## Second re-check: PASS
Note applied: a scored title with an empty genre list is "none", not a bug (test `test_scored_title_with_no_genres_is_none_not_a_bug`).

Carried into tasks.md: T16 (backfilled-run comparison against `recommendation`), T23 (render KEYS as is), T30 (the `pinned` outcome), T35 (multipliers/rules as list or message).

The tester's first pass: PASS (538), plus a mutation check on the pick comparison.
