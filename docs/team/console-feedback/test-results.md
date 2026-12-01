Task: T31    Date: 2026-12-01    Result: PASS
Suite: 1200/1200  (command: uv run pytest -q)

New/changed tests (all in tests/test_effects.py; 26 tests in the file, 13 added in this pass):
- test_pins_not_consumed_when_blocks_unknown[schedule|manual] — load_pick_rules raises, pick is None: nothing used up (M3.2 fail-safe).
- test_pins_not_consumed_when_run_raises_before_adding — add_picks raises: pins stay active.
- test_pin_expires_after_next_live_run (existing) — dry run and topoff consume nothing; schedule consumes used and unused.
- test_pin_saved_mid_run_is_not_consumed — a pin added after the run loaded its rules stays active (T28 note).
- test_consume_leaves_removed_or_used_pins_alone (existing) — mutation target, see below.
- test_summary_rule_effects_and_run_rule_rows — summary["rule_effects"] and run_rule rows from run_once.
- test_dry_run_records_effects_but_consumes_nothing — _owner_rules_after(use_up_pins=False) records run_rule, consumes none, report lists block and pin; use_up_pins=True consumes the pin.
- test_genre_rule_covering_no_seed_is_no_change_without_counterfactual — no run_cycle call.
- test_block_that_touched_nothing_is_no_change_without_a_counterfactual (existing) vs test_effect_changed_outcome (existing) — block of an unseen title vs a dropped one.
- test_one_counterfactual_errors_others_still_computed — first counterfactual raises: not_computed with the class name only (no message, no secret); the second still computed.
- test_budget_clock_checked_before_each_counterfactual — clock called once at start plus once per rule; budget -1 gives not_computed for all with zero cycles run.
- test_counterfactuals_never_write_cache_or_touch_network — http_cache rows byte-identical before and after; httpx transports and socket.connect patched to fail; zero requests.
- test_persist_cycle_clears_run_rule — run_rule in LINEAGE_TABLES and cleared by re-persist; test_record_effects_replaces_and_affected_runs (existing) covers replace on re-record.
- test_report_skipped_pin_reasons_and_not_picked — skipped pins with reasons; "picked anyway" only when still picked; no "used up" line at 0.
- test_explain_live_run_still_says_not_added_control — live run says "not added (see the run report)", the same run as kind preview doesn't (the older preview test's assertion is weak, it passes if "added" is any other string; the control makes the exemption real).

Mutation check: removed "AND removed_at IS NULL" from consume_pins' UPDATE. test_consume_leaves_removed_or_used_pins_alone failed (1 failed, 25 passed in the file). Restored; `git diff --stat src` identical to before (cli.py 42, explain.py 2, lineage.py 3, rules.py 179).

Failures: none.

Untested criteria (and why):
- Report section wording for the real (non-fake) cycle's seed/genre effects: the fake run_once env uses a canned cycle(), so full run_once with real counterfactuals is covered only through _owner_rules_after and compute_effects on the HTTP fixture.
- The 60 s wall-clock budget itself is tested through an injected clock, not real time.
- cmd_dry_run (the CLI command) isn't run end to end; its path is the shared _owner_rules_after with use_up_pins=False.
- Source note, not a failure: test_preview_pick_not_labelled_not_added (existing) has a weak assertion; the new control test supersedes it.

## Re-run after review fixes (main session)
Result: PASS. Suite 1211/1211. Fixed: the seed-rule shortcut reads uncapped counts (`TasteProfile.excluded_counts`); pins skipped as `kids_unknown` aren't used up (`rules.pins_to_use_up`) and the report says they're kept; counterfactuals also read the console's cache (read-only, `console:` keys); per-lane sets (a reorder isn't a change); "without" picks named from the counterfactual (`titles` in the detail); `affected_runs` counts live runs only; a faithfulness re-run (every rule, offline) must reproduce the run before any rule's effect is trusted; counterfactual cycle logs lowered to WARNING; `_owner_rules_after` wrapped so it can't leave a run row "running". Known limitation, asserted: a TMDB 404 on a recommendations list is never cached, so a counterfactual needing it is `not_computed` ("a TMDB answer it needs isn't cached"). New tests per the review's list.
Re-run after the reviewer's wording catch (main session): PASS, see the commit.
