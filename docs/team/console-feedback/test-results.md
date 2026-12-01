Task: T30    Date: 2026-12-01    Result: PASS (one strict xfail records a finding, below)
Suite: 1158 passed, 1 xfailed / 1159  (command: uv run pytest -q; was 1127 passed before the tester's additions)

New/changed tests (all in tests/test_pins.py; the builder's 12 tests plus 34 new cases, no network):
- test_two_pins_in_a_cap_3_lane_displace_the_two_lowest_and_never_a_pin: movie cap 3, first pin is the lowest-scoring title in the lane, second pin still displaces a non-pin (M3.2).
- test_three_pins_fill_the_lane_and_a_fourth_is_skipped: effects pinned x3 then skipped:lane_full_of_pins.
- test_pin_fills_a_free_slot_when_the_lane_is_under_its_cap: apply_pins with 2 picks and cap 3 appends, no displaced_by_pin; same pin on a full lane displaces.
- test_pin_overrides_each_soft_filter_drop[too_few_votes|low_rating|watched|excluded_keyword|short]: a pool candidate dropped by a soft filter, including "watched" (the T30 decision), is pinned.
- test_pin_of_a_hard_dropped_pool_candidate_is_skipped: already_have is not overridden.
- test_pin_of_a_surviving_unpicked_title_keeps_its_score.
- test_pin_vs_the_new_release_slot, test_a_pinned_new_release_title_is_a_pin_not_a_slot_pick: the new-release slot pick stays unless it is the lowest score; the pinned title gets slot "pin"; pinning the existing new-release pick is already_pick.
- test_block_in_every_lane_drops_and_refills[movie|tv|anime_movie|anime_tv]: owner_block drop, outcome dropped, count refilled.
- test_block_beats_a_pin_of_a_pool_title (pin skipped:owner_block), test_block_of_a_current_pick_while_another_title_is_pinned, test_a_blocked_title_is_never_a_displacement_victim_or_pin_in_other_lanes.
- test_explain_a_displaced_pick_says_displaced_by_pin; test_block_recorded_and_explained_as_owner_block.
- test_not_live_list_and_run_page_include_pinned: picks_context(live=False), run_context, /picks?live=0 and /runs/<id> over HTTP.
- test_dry_run_applies_pins_and_blocks (candidate rows and run_input.owner_rules of the dry run); test_dry_run_with_unloadable_rules_runs_and_says_so (note in report, error text not echoed).
- test_topoff_applies_blocks_but_not_pins.
- test_kuma_down_only_for_live_runs_with_unknown_blocks[live+unknown->down, dry+unknown->up, live+known->up and one add_picks call].
- test_replay_of_a_v3_run_with_blocks_and_pins_is_identical_...; test_replay_really_uses_the_recorded_owner_rules (stripping only the pins gives a differing replay; stripping both gives not-identical or ReplayUnavailable because the blocked title's details weren't archived; v3 without owner_rules and a malformed one raise ReplayUnavailable); test_replay_of_a_v2_run_without_owner_rules_still_works.
- Refactor identical to before: tests/test_pipeline_golden.py::test_picks_unchanged compares every lane's picks, ranked scores, drops, seeds and features with tests/fixtures/cycle_small/golden.json (written by the pre-refactor pipeline, unmodified in git status) and passes, so no new golden test was needed.

Mutation check: in score.py apply_pins I changed `victim = min(victims, ...)` to `max(...)`. 4 tests failed (test_pin_replaces_lowest, test_two_pins_in_a_cap_3_lane_displace..., test_pin_vs_the_new_release_slot, test_explain_a_displaced_pick_says_displaced_by_pin). Restored from a backup; `git diff --stat src` is identical to before (7 files, 277 insertions, 91 deletions) and the file is byte-identical.

Failures: none.

Findings (source, not fixed by me):
- cli.py cmd_topoff (~line 248) always pushes Kuma "up" ("topoff: N added"), even when run_once reports blocks_unknown (rules failed to load, nothing added). cmd_run and the schedule loop push "down" in that case. Whether topoff is covered by "Kuma down for live runs with unknown blocks" is a call for the reviewer/owner. Recorded as tests/test_pins.py::test_kuma_down_for_topoff_with_unknown_blocks, marked xfail(strict=True): it will XPASS-fail and force the marker's removal once the source is fixed.

Untested criteria (and why):
- Pins and blocks via the real rules table end to end in a live run: load_pick_rules is covered with real rows (test_load_pick_rules_and_topoff_ignores_pins), and the cycle with PickRules objects; the join of the two inside run_once is covered only with fakes.
- Pin expiry, rule effects and the run report belong to T31.

## Re-run after review fixes (main session)
Result: PASS. Suite 1173/1173 (the tester's xfail removed: topoff now pushes Kuma "down" with unknown blocks). Fixed: a pin that's already a pick is never a displacement victim (every pinned key is excluded); one shared hard-rule function `rules.pin_refusal` for save and run time, now including release status (`not_released`); score_pins changes nothing on a pool candidate until apply_pins applies the pin (a skipped pin leaves the candidate's drop and the drop counts as they were; a pinned soft drop is removed from the counts; only applied new pins enter the candidates); "pin" in sources on every applied pin, in explain.SOURCE_WORDS and the report (the report would have crashed on an unknown source: `SRC.get` now); "Picked by the owner" when a pin has no seed reason; explain's rank for a pin outside the scored titles; pins of an unconfigured lane reported as `skipped:lane_not_configured`; the Kuma suffix deduplicated. New tests: two pins where the lower rule id is already the lowest pick (and reversed order), skipped pins leave candidates/drops, more run-time skips (have, have_tvdb, adult, no_tvdb_id, not_released), the unconfigured-lane pin, an out-of-pool pin replaying from the archive (cache wiped), serve pushing "down", topoff with a pin row in the DB, unreleased pins refused at save.
Re-run after the reviewer's PASS note (main session): PASS, 1174/1174 (kids rule applied to surviving pins too).
