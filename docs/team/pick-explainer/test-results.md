Task: T12    Date: 2026-12-02    Result: PASS (with one finding for the owner/main session, below)
Suite: 2008 passed, 2 xfailed / 2010  (command: uv run pytest -q; 1 xfail was already there, 1 is new and deliberate)

Mutation check: in `llm.py` the cache key was changed from `(self.cfg.llm.model + prompt)` to `(prompt)`. `test_cached_answer_from_the_old_model_name_is_not_reused` failed, and so did the strict xfail below (it XPASSed because the cache then matched). Restored; sha256 of `src/recommender/llm.py` identical before and after (`sha256sum -c` OK), and the full suite was run after the restore.

New tests (all in tests/test_llm.py, after the developer's T12 tests, which are unchanged):
- test_run_input_records_model_per_lane — real LlmSource through run_cycle + persist_cycle: every lane's `run_input` stats carry the reported model; a second run the same week says "cached" per lane (G1, E7.2)
- test_run_input_not_reported_when_the_response_has_no_model, test_non_string_model_field_is_not_reported — "not reported" (absent or non-string `model`)
- test_failed_lane_has_no_stale_model — a failed lane has `model` None and `last_model` from an earlier lane doesn't leak
- test_report_cell_with_and_without_model — rendered report row: with a model "(answered by Claude Haiku 5.5 (cloud))", cached "(cached answer)", no model / old "given" stats unchanged, disabled "off", failed "failed (...)" with no "answered by"
- test_llm_disabled_has_no_model_key_and_report_says_off — llm off: no `model` key, report row says "off" (X4)
- test_replay_and_preview_make_no_llm_call — httpx.post patched to raise; replay is identical, preview works (G1)
- test_backfill_makes_no_llm_call_and_uses_the_cache — same for backfill under the current-model config; stats say "cached"
- test_cached_answer_from_the_old_model_name_is_not_reused — qwen-keyed answer not served after the switch; new answer is cached under the home-ai key
- test_why_page_llm_note_with_a_home_ai_era_run_input — `facts._llm_note` unaffected by stats with/without `model`
- test_backfill_of_a_run_made_under_the_old_model_name — strict xfail, see the finding
Golden tests (test_pipeline_golden.py) and the existing replay/backfill/lineage tests pass unchanged. No test needed a `retry_after_s` sleep (config sets it to 0).

Failures: none.

FINDING (real, source behaviour, not fixed here): the LLM cache key is sha256(llm.model + prompt). `backfill_run` runs the cycle with the CURRENT config through `CacheOnlyLlm`, which only reads cache. A backup of a run made under `qwen3.6-35b-a3b` (every run before the T13 switch, e.g. the 29 Nov and 7 Dec runs the backfill was built for) is therefore a cache miss once the config says `home-ai`: `BackfillError: run 1: an LLM answer the run used isn't in the backup`. Reproduced in `test_backfill_of_a_run_made_under_the_old_model_name` (strict xfail; if it ever passes, remove the xfail). T13's "backfill" step runs after the switch, so it hits this for runs made under qwen. Options: backfill uses the run's own recorded model (`run_input.config.llm.model`, or the recorded config) for the cache key, or the backfill is run with `llm.model` set back to the old name via config for the pre-switch runs (no code change). Reviewer/owner to decide; it is not a T12 acceptance criterion as written ("replay, backfill and preview still use recorded suggestions"), but it contradicts the intent for pre-switch backfills. Replay and preview are unaffected (they use recorded suggestions).

Untested criteria (and why):
- Prod config switch (`config.yaml` `llm.model: home-ai`) and the report on the real Monday run: T13/step 9, outside the code task.
- What LiteLLM actually reports in `model` on a fallback answer (R4): unverified by design; tests use invented model names.
Re-run after review fixes (main session): see count above in the commit; provider label from the api-base header (stats['provider'], label only); labels moved to recommender/model_labels.py; backfill's cache-only source also looks under the pre-T12 model name (the tester's strict xfail now passes, marker removed); privacy guard on the nomination prompt; misnamed test renamed; kill-switch wording fixed.
Final (main session, after PASS): 2013 passed + 1 xfail at the re-check; the privacy test made unconditional, a stale docstring and an unused import fixed.

---

Task: T15    Date: 2026-12-02    Result: PASS
Suite: 2072 passed, 1 xfailed (2073 collected)  (command: uv run pytest -q, 4m08s)
New/changed tests (all in tests/test_explain_tuning.py; tests only, no src change):
- test_awkward_titles_round_trip_through_adopt[12 titles] — regex specials ("Re:ZERO -...-", "Fate/strange Fake", parentheses/brackets, "?", "+", "$", backslash, "|", ".*^", braces, accents, "%"): adopt never raises, typed pick/link words become {pick}/{seed1_link}, rendered page unchanged.
- test_awkward_seed_title_inside_typed_link_words[12] — a seed title with specials inside typed link/shared words is adopted as {seed1_link}/{seed1_shared}.
- test_title_equal_to_a_source_phrase, test_title_substring_of_another_placeholders_words, test_overlapping_values_longest_first_and_no_partial_word_hits, test_two_placeholders_with_the_same_words_first_wins — overlap: longest words win, whole words only, first placeholder wins a tie, rendered words unchanged.
- test_adopt_is_idempotent_and_never_touches_existing_tokens, test_adopt_leaves_other_fields_and_non_strings_alone.
- test_adopt_never_makes_viewer_tokens_or_changes_rendered_words[7 fact variants] and test_adopt_property_with_awkward_titles — seeded random fuzz (no hypothesis installed): no {seedN_finished/engaged} ever produced; render_why(adopt(f)) plain text == render_why(f) plain text for fields without stray braces.
- test_write_why_adopts_on_the_retry_path, test_write_why_retry_near_copy_still_withheld — adopt applies to the retry answer (2 calls, stored as tokens); a near copy on the retry is still withheld.
- test_about_facts_never_hold_viewers_ranks_or_scores, test_about_facts_without_payload_and_malformed_seed_fields — About facts keys fixed; no viewer names, ranks, weights, links or refs in the model's message; bad years/blank overviews/None genres handled.
- test_service_passes_payload_to_about_facts — service-level: about_facts gets the facts payload; the About request carries compare_with of at most 2 heaviest seeds and no viewer/selection fields.
Failures: none in the final run. Three of my first drafts failed because the tests were wrong, not the source: (a) wrong expected string for "Harbour Lights Returning" (whole-word hit on "Harbour Lights" is correct); (b) a title containing literal braces ("{Brace} Title"): the typed version's own braces are dropped as unknown tokens by render, so equivalence cannot hold for the unadopted side (adopted side renders the title whole, which is better); excluded from the property, asserted separately.
Observation (not a bug): a title that contains braces typed by the model is adopted to {pick} and so renders correctly; stray braces in model text are out of the property's scope.
Untested criteria (and why):
- The "done when" live replay (60/64 first pass, About 30/32) is a live-container measurement; not reproducible without the live model.
- About prose quality / "no real person" is prompt behaviour; only the prompt text and the check (existing tests) are covered.

## T15 re-run after the review fixes (main session, 2026-12-03)

`uv run pytest -q`: 2091 passed, 1 xfailed (4m13s). New: tests/test_explain_t15_review.py (predicate tokens only after {pick}/it with no other title in the sentence, fields ending on a title's full stop, no doubled full stop, the conditional {sources} rule, about_person, the About label).

After the reviewer's minors (main session): `uv run pytest -q`: 2096 passed, 1 xfailed (4m09s).

## names fix (`_names` lists all names at NAMES_SHOWN + 1) - 2026-12-04

Result: PASS. `uv run pytest -q`: 3156 passed, 1 xfailed (4m21s).
- Existing: tests/test_explain_facts.py::test_names_never_say_and_1_others (unit, 1-11 names).
- Added: tests/test_explain_facts.py::test_four_finishers_listed_in_full_end_to_end_and_check_still_guards_all_four - build_facts with one seed finished by exactly 4 viewers gives "finished by Bo, Cy, Di, Ed)" and no "others". The checker takes viewer names from the payload (not the shortened line), so all four, including the formerly hidden 4th, are still barred from free model text (`viewer_free`), and clean text passes.
- Note: the checker never "accepts" model text naming viewers (names appear only via code-rendered viewer segments), so the test asserts the guard, not acceptance. The 5-name case ("and 2 others") is still covered by test_seeds_engaged_only_and_finishers.

Names fix re-run (after review: shared formatter in facts.names_text, used by render.viewer_lines and the Based on list): full suite **3157 passed, 1 xfailed**.

Names fix final (review notes applied): **3157 passed, 1 xfailed**.

## Doc-pass follow-ups (2026-12-04)

Result: PASS. `uv run pytest -q`: 3234 passed, 1 xfailed (4m20s).
New in tests/test_cli_baseline.py (5 added to the 2 existing):
- test_cmd_baseline_end_to_end_groups_and_rates: stored snapshot in a tmp DB, fake Radarr (no history, falls back to file_added), real watch_rate; groups (pmm / engine incl. recommended-past / other incl. legacy ai-rec) and conversion counts, no "ai-rec" group in the output.
- test_cmd_baseline_omits_empty_groups; test_cmd_baseline_skips_movies_without_file; test_cmd_baseline_no_snapshot_exits.
- test_config_example_loads_with_placeholder_hosts: config.example.yaml loads via load_config (copied to tmp with data_dir redirected, because load_config mkdirs the absolute /data) and contains no private-range IPs.
Note: load_config on the unmodified example fails outside a container (creates /data); expected, not a source bug.
Untested: the config.dev.yaml untracking (git-state change, not behaviour).
