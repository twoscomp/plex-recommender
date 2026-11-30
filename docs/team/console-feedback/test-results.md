Task: T15    Date: 2026-11-30    Result: PASS
Suite: 571/571  (command: uv run pytest -q)

New/changed tests (tests/test_cli.py, 18 total; 13 existing from the build, 5 added; `simulate` gained `schedule` and `fail` kwargs with defaults):
- test_catch_up_after_missed_slot, test_catch_up_just_inside_12h — start under 12 h after the slot with no run since: one run at once, trigger schedule.
- test_no_catch_up_after_12h (12 h, 13 h, 3 d) — waits for next week.
- test_no_double_run_with_4_day_guard — live ok run 2 days earlier: no run, one Kuma "skipped", no per-minute retry.
- test_non_default_schedule (added) — Friday 18:30 slot: catch-up at +5 h, none at +13 h.
- test_failed_catch_up_logged_then_waits_for_next_week (added) — run_once raises: one attempt, one Kuma "down", no tight loop.
- test_topoff_or_manual_run_after_slot_suppresses_catch_up (added) — topoff/manual are kind 'run', so they suppress it.
- test_run_just_before_the_slot_does_not_suppress (added) — run 5 h before slot is not "since"; guard skips it once.
- test_collect_kind_does_not_suppress (added) — a 'collect' run is not the kind serve makes.
- test_dst_week_slot_in_offset_of_now (added) — pins slot computation in now's fixed offset.
- Existing: failed run since slot suppresses, dry-run kind handling, before-slot unchanged, next week still on time, helper boundaries (incl. exactly-at-slot).

Mutation check: re-checking `_missed_slot` after the guard skip (every loop) makes test_no_double_run_with_4_day_guard and test_run_just_before_the_slot_does_not_suppress fail. Source restored afterwards (verified; full suite run on the restored source).

Failures: none.

Notes (not failures):
- Topoff runs count as "a run since the slot" because they share kind 'run'; this is the intended suppression, since topoff has a 4-day guard interplay anyway.
- DST: the slot is computed in now's UTC offset, so across a change prev can be off by 1 h from the wall-clock slot; the 12 h window shifts by 1 h at most, which doesn't matter. Not tested with a real tz database (the tz is a fixed offset in tests).
- A manual live run in the 4 days before the slot still suppresses the catch-up via the guard (logged and Kuma "skipped"), as designed.

Untested criteria (and why):
- Real wall-clock `_now`/`_sleep` (monkeypatched by design; no live sleeping).

## Re-run after review fixes (main session)
Result: PASS. Suite: 578/578. The guard is measured from the slot (`test_catch_up_never_runs_a_slot_the_guard_skipped`, `test_catch_up_runs_when_the_slot_itself_was_clear_of_the_guard`). Slots are computed in wall-clock time under TZ=America/Chicago (tests pin the TZ): `test_slot_stays_10am_local_across_dst_fall_back` and `_spring_forward`, `test_failed_slot_run_in_dst_week_blocks_catch_up`; the tester's fixed-offset DST test is replaced. Also: in live config, dry-run and collect rows don't block; a 'running' row blocks; serve started exactly at the slot runs it. Mutation checks by the main session: measuring the guard from now fails the guard test; computing in a fixed offset fails both DST tests.
