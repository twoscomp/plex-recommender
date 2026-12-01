# Review: T25 scoreboard and taste profile

**Final verdict: PASS** (one re-check; suite 924/924)

## First review: CHANGES REQUESTED (all fixed)
1. [major] The new-release slot row mixed TV picks (judged by half of season 1) into a comparison with a movie baseline (finish ≥ 50%), which feeds the Steven Lu retirement decision. **Fixed:** movies only vs the baseline; TV in its own row with no baseline.
2. [major] The taste page claimed kids titles are always left out of seeds; that's T29. **Fixed:** says what the run actually did.
3. [major] `record_baseline` could leave a transaction open on failure and ran before the archive, so a best-effort extra could cost the run's replay archive. **Fixed:** rolls back; runs after the archive.
Minors fixed: slot data required (`slot = 'new_release'`), with picks without it shown as a gap; the Resolved column and the baseline's date and too-few marker rendered; disk counts an item with both tags once; a baseline with no rate falls back to 40.6%; taste seeds come from the seed table and a wrong-shaped profile is a lane gap; "engaged"; past pending dates read "the next run"; `disk_alert_tb > 0`. The perf data gained a prod-sized snapshot and profiles.

## Re-check: PASS
Cosmetic notes applied: the pending cell reads "(resolves at the next run)" when both dates have passed; the docstring is corrected; a T29 note (record `kids` only on a successful label load).

Engine part: `record_baseline` (weekly, best effort, live runs only, after the archive) ships with T17. Checklist: two new lines (baselines compared like for like, and pages never claim behaviour that doesn't exist yet; never edit a deployed schema version).

The tester's first pass: PASS (916) with a mutation check on the seen-it rule.
