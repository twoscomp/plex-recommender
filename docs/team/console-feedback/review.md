# Review: T15 same-day catch-up after a missed slot (D4 (a))

**Final verdict: PASS** (same reviewer, two re-checks; suite 579/579, also under TZ=UTC)

## First review: CHANGES REQUESTED (all fixed)
1. **[major] The catch-up could run a slot the 4-day guard had skipped** (manual run Thu 20:00 → Mon 10:00 skipped, no row → restart Mon 20:30 is more than 4 days after the manual run → second batch). **Fixed:** the guard is measured from the slot (the missed one on a catch-up). Tests: `test_catch_up_never_runs_a_slot_the_guard_skipped`, `test_catch_up_runs_when_the_slot_itself_was_clear_of_the_guard`; a mutation (guard from now) fails.
2. **[minor] DST: slots in `now`'s fixed offset fired at 09:00 CST in the week after the fall-back** (a catch-up miss, and an existing double-run drift). **Fixed at the root:** `_next_run` and `_prev_slot` compute in local wall-clock time. Tests: fall-back and spring-forward serve simulations at 10:00 local, a failed slot run in the DST week; a mutation (fixed offset) fails both.
Missing tests added: dry-run and collect rows in live config don't block; a 'running' row blocks; serve started exactly at the slot runs it (this used to skip the week). Kuma messages say "catch-up, ".

## Re-check: PASS
Minor test issues fixed: `test_next_run_is_next_monday_10am` depended on the host TZ (now the shared `chicago_tz` fixture in conftest); `test_serve_four_day_guard_counts_a_topoff_run` was vacuous with a slot in 2000 (now slot = now, topoff aged 0 days skipped, 5 days run).

## Second re-check: PASS, nothing new.

Carried: T17 rehearsal logs `_next_run(cfg)` inside the image (TZ=America/Chicago → 10:00-06:00). Checklist: three new lines (guards on catch-up paths, wall-clock schedules, vacuous clock patches).

The tester's first pass: PASS (571) with a mutation check of the start-only check.
