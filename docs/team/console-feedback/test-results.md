Task: T14    Date: 2026-11-30    Result: PASS
Suite: 538/538 passed  (command: uv run pytest -q)

New/changed tests (tests/test_replay.py and tests/test_explain.py were already there, 15 and 11 tests; added tests/test_replay_extra.py, 8 tests):
- test_replay_extra.py::test_recommended_set_matters_in_replay — emptying the recorded `recommended` changes the replay (differs, or the archive lacks the extra fetches); the replay uses the recorded set (M2.3).
- ::test_today_is_taken_from_the_run_input — changing `today` changes the replay (T11/T12 inputs note).
- ::test_stored_non_engine_sections_are_ignored — stored discord, console, dry_run=False, data_dir and an unknown section are ignored; dry_run forced on, data_dir replaced, replay still identical (T12 note).
- ::test_replay_with_some_lanes_missing_from_inputs — replay compares only the recorded lanes.
- ::test_explain_by_rec_id_when_rec_from_other_run — explain(rec_id) reports the recommendation's own run; JSON-serialisable; no "None" in the render.
- ::test_render_and_json_every_shape_no_none — picked, ranked, dropped, unknown (native run) and unknown (no lineage) all serialise and render without "None".
- ::test_explain_no_blank_fields_for_native_shapes — up to 60 candidates of every outcome: features, seeds, rank, runners_up, added, rules and multipliers are never empty or None (M1.5).
- ::test_engine_sections_all_fields_of_config_classified — every Config field is in ENGINE_SECTIONS or NON_ENGINE_SECTIONS.
- Mutation check: replacing the pick comparison in replay() (`if recorded != replayed...` -> `if False`) makes test_replay.py::test_replay_diff_exit_1 fail; source restored afterwards (git shows explain.py unchanged).

Failures: none.

Untested criteria / caveats:
- The recommended-set and today tests hit the "archive lacks a response" branch (a changed input needs requests the run never made), not a clean pick diff. They still prove both inputs are read from run_input, but not that an already-recommended title stays excluded. Proving that needs a fixture whose recommended set excludes a title without changing the fetches.
- Partly enabled lanes: the fixture config has all lanes, so only the "compare the recorded lanes" path is tested; a run with a lane disabled in config isn't built.
- A "None" in the render of a no-lineage pick is covered; feedback rendering is covered in test_explain.py.
- explain fields rules and multipliers are placeholder strings until T28-T31/T35.

## Re-run after review fixes (main session)
Result: PASS. Suite: 553/553 (final). Covered: the fixed explain shape with nothing blank (picked, ranked, dropped, unknown, no lineage, lineage failed), a missing weight counting as 0, replay's dry_run and data_dir overrides plus non-engine sections dropped (the allowlist assertion is now meaningful), a lane enabled in the config but missing from the inputs, broken stored data giving exit 2 (snapshot gone, bad config, bad or null date), a lane with zero recorded picks, a named viewer with no identity name, "see the run report", and a direct test that recorded inputs reach run_cycle. Dev DB smoke after the fixes: replay identical in 0.4 s.
