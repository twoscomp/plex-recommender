Task: T32    Date: 2026-12-01    Result: FAIL
Suite: 1247 passed, 1 failed, 4 xfailed (1252 collected)  (command: uv run pytest -q; was 1221 passed before this pass)

Real bug (FAIL): the title the owner just blocked can vanish from the movers list.
- tests/test_preview.py::test_blocked_runner_up_is_listed_as_dropped_by_the_rule fails with `assert victim in mv`.
- Cause: src/recommender/preview.py:129 sorts movers by `(rank_after or 99, rank_before or 99)` and keeps `[:10]`. A title dropped by the proposed rule has rank_after None, so it sorts last. Blocking a runner-up at rank 5 shifts every title behind it up one place (about 15 movers with the "others moved" reason), and the dropped title falls off the end. The owner sees ten "others moved" lines and not the one title the rule removed (M3.3, G2).
- Suggested fix (for the main session): sort dropped titles first, or put them outside the cap. Consider whether pure one-place shifts ("others moved") should count as movers at all.

Minor findings (strict xfail, so they flip to a failure when fixed):
- tests/test_preview.py::test_malformed_suggestion_entries_do_not_crash["abc" | [1, 2] | [null]] (xfail): `held_llm` (preview.py:47) takes `list(v.get("suggestions"))` with no per-entry check. A recorded input with malformed entries reaches `run_cycle`, which raises TypeError, so the preview crashes. Only reachable through corrupt run_input rows (non-JSON, non-dict, or a non-dict lane value are handled), so low severity. Fix: keep only dict entries.
- tests/test_preview.py::test_a_run_without_an_llm_section_says_so_not_that_it_was_held (xfail): if the latest live run's inputs have no `llm` key (for example `{}`), `held_llm` returns ({}, date). `llm_held_from` is then set and the "No live run has recorded LLM suggestions yet" note is skipped, though no suggestions were held (preview.py:156 tests the date, not the suggestions).

New/changed tests (all in tests/test_preview.py; 26 added, builder's 9 kept unchanged):
- test_no_live_run_with_llm_suggestions_notes_it_and_does_not_crash: only a dry run exists. held_llm returns ({}, None), the note is present, the LLM is never called, all 4 lanes are returned, the preview is persisted.
- test_failed_or_dry_runs_never_supply_the_held_llm: a later failed live run or a dry run is ignored for the held LLM.
- test_malformed_latest_live_inputs_means_no_llm_not_a_crash (8 payloads): non-JSON, null, list, number, and bad `llm` shapes give no suggestions and a normal preview. A malformed latest row does not fall back to an older run (documented behaviour).
- test_adding_and_removing_a_rule_are_mirror_images[block|pin|seed_title|seed_genre]: each kind has a visible effect. A block removes the pick. A pin in the pool (kids labels known) lands in the picks. Removing the saved rule gives exactly the reverse picks per lane, and the movers mirror when under the cap.
- test_blocked_runner_up_is_listed_as_dropped_by_the_rule: FAILS (see above). It also asserts the "dropped (owner block)" reason.
- test_mover_why_names_a_feature_when_a_seed_rule_moved_it_and_never_says_dropped: seed rules give a feature "why" ("seed affinity down 0.11"), never "dropped".
- test_mover_left_the_top_20_without_a_drop_reason_says_so: unit test of diff_cycles with fakes, "left the top 20" and rank values.
- test_seeds_left_out_note_says_and_k_more: seeds_per_lane movie=2 with genre 27 excluded gives "Seeds left out: 2 shown, and N more." with N computed independently from build_profiles. No note when all the left-out titles are shown.
- test_pin_the_preview_would_skip_is_noted_with_the_reason: skipped reasons "kids unknown" (the snapshot predates kids labels), "kids", "tmdb missing". A pin in the pool is not skipped and is picked.
- test_an_existing_pin_that_is_skipped_is_not_blamed_on_the_proposed_change: only the proposed pin (rule id 0) produces the note.
- test_preview_run_is_not_live_and_its_why_page_works: the run is absent from the live picks list and present in the not-live list as kind preview with a why link. `why_context` works for a previewed title with `added` not "not added". `explain` agrees. `run_context` shows "not live". The blocked title is not picked in the lineage.
- test_preview_never_writes_live_state_or_uses_up_a_pin: recommendation, owner_rule and run_rule are byte-identical after 6 previews (add or remove, persisted or not). The pin's consumed_run_id stays NULL, the rule stays active, and preview runs have no run_rule rows.
- test_preview_runs_are_the_only_new_run_rows_and_are_closed: one new run row, kind preview, status ok, and recommended_keys is unchanged.
- test_prune_leaves_dry_and_live_runs_and_keeps_summaries: candidate and candidate_seed rows are pruned only for previews older than 30 days. The live run and a dry run keep both tables. A year on, every preview is pruned but dry and live runs are untouched. A second prune returns 0. Preview run rows, summaries and run_input stay.
- test_console_tmdb_never_writes_engine_cache_keys_for_a_preview[block|seed_genre]: Tmdb over ConsoleCacheView with engine cache rows missing. Misses are fetched. No engine http_cache key changes or is added, fetched bodies appear under `console:`, and id_map is unchanged.
- test_before_side_is_this_weeks_actual_picks: with a no-op rule, before and after equal the live picks in all 4 lanes, with no movers.
- Existing, kept: the builder's tests cover held LLM, no LLM calls, under 10 s with a cold miss, persistence and prune at 30 days, the empty-profile note, removal, and the no-snapshot error.

Mutation check: removed `kind = 'preview' AND` from prune_previews' SELECT (preview.py:176). Two tests failed (test_preview_persisted_kind_preview_and_pruned_30d, test_prune_leaves_dry_and_live_runs_and_keeps_summaries). Restored the line. preview.py is untracked, so `git diff --stat src` shows nothing before or after (identical, empty). The file text was restored exactly.

Untested criteria (and why):
- Wall-clock under 10 s is the builder's test (fixture, one cold miss). A real TMDB round trip over the NUCs is not testable offline.
- A busy DB while persisting (`write_now` contention) is not probed. persist_cycle's own tests cover the lock path.
- The console route for the preview (T33) does not exist yet. Only the `preview()` function, `why_context`, `picks_context` and `run_context` were exercised.
- prune_previews does not delete other per-run lineage tables for previews, only candidate and candidate_seed (as documented). Their size is not asserted.
- Observation, not a failure: even a no-op block makes the preview fetch about 18 TMDB responses the live run's cache lacked in this fixture. Picks are identical (see test_before_side_is_this_weeks_actual_picks). On the real homelab this is the cache-first path, so not a correctness issue.

## Re-run after review fixes (main session)
Result: PASS. Suite 1260/1260 (the tester's two strict xfails removed: held_llm skips malformed entries and returns no date without suggestions). Fixed per the tester and reviewer: movers list what left the top 20 (or was dropped) first, then the biggest moves, with weighted "why"; one-place shifts are counted (`shifted`); persistence through `write_now` with short busy waits, the diff returned unsaved with a note when busy, no stale 'running' row; per-lane `seeds` the change leaves out (or brings back) with K more, never the kids rule's; `changed` compares sets; refusal wording from `PIN_REFUSALS`; unconfigured-lane pin noted at the top level; prune also drops seeds/profiles/run_input and records why in lineage_gaps; Chicago dates; "the proposed rule" wording; rules None preserved; TMDB read at any age, fetching only true misses, and cache writes skipped after one slow write (a busy DB costs one wait). Tests adapted to the new shapes; new: busy DB, prod shape (this week's picks recommended), kids exclusions not shown as the change's seeds, the cap ordering unit test, weighted why, any-age cache, wording.
Re-run after the reviewer's PASS minors (main session): PASS, 1262/1262.
