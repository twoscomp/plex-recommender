# discord-ask test results

## T1 (migration v7 and the ask store)

Task: T1    Date: 2026-12-03    Result: PASS
Suite: 2129 passed, 1 xfailed (of 2130)  (command: uv run pytest -q; about 4 minutes)

Existing T1 tests (written with the task) cover every named test in tasks.md and all pass:
v6-to-v7 on a fixture db (with `.pre-v7` copy), additive/no CHECKs, idempotent, engine v6 code on a v7 db, NOT NULL key
columns, atomic claims (two threads), Chicago day across DST, owner daily limit, rejected calls nothing, reservation cap,
late-answer CAS, confirm CAS (two threads), request row once per confirm/title, link hint once a day, 30-day prune.
`seerr_request_id INT NOT NULL PRIMARY KEY` belongs to the deferred K8 table: not applicable.

New/changed tests (tests/test_ask_store.py):
- test_stale_started_swept_keeps_calls_counted (replaces test_stale_started_swept_frees_reservation): the source changed
  during this run so a swept question keeps its reserved calls as actual (billed) calls; the old test asserted the
  reservation was freed and failed against the new source. Updated to the new semantics (A8.2).
- test_finish_failed_or_no_answer_keeps_reserved_calls_answered_uses_actual: failed/no_answer count at least the reserved
  calls, answered counts the actual number (A8.2).
- test_finish_answered_without_calls_for_no_model_question: no-model question finishes with 0 calls.
- test_helpers_never_commit_failure_rolls_back_claim: a claim in write_now that later raises leaves no row.
- test_capped_row_counts_toward_person_limit_and_reserves_nothing: a `capped` row reserves 0 and counts toward A8.1 (plan 2.7).
- test_recent_started_not_swept_and_retry_of_stored: boundary of the stale sweep; retry_of, name, plex id stored.
- test_swept_question_late_answer_discarded: late worker after a sweep is discarded (A7.5).
- test_prune_question_days_override_and_boundary: `question_days` parameter (A9.2).
- test_refusal_rows_carry_no_text: refusal rows store no question text.

Failures: none in the final run. An earlier full run (mid-edit of the source) failed three tests in
tests/test_explain_store.py (v6 assertions); they pass on the final tree.
Source bugs found: none.
Notes for the main session:
- The sweep and finish semantics changed while I was testing; if they change again, test_stale_started_swept_keeps_calls_counted
  and test_finish_failed_or_no_answer_keeps_reserved_calls_answered_uses_actual need to follow.
- A `capped` question counts toward the person's 10-minute and daily limits (only `limited`, `off`, `not_allowed`,
  `not_member` are uncounted). That matches plan 2.7; now pinned by a test.
Untested criteria: none for T1 (A9.1 display and the owner page belong to later tasks).

### T1 re-check (main session, after review fixes)

Fixes: unanswered/stale questions count at least their reserved model calls; the daily limit is checked before the 10-minute window; the window's retry time is right when the limit is lowered; three `test_explain_store.py` assertions unpinned from v6. Tests added: `test_unanswered_finish_counts_reserved_calls[no_answer, failed]`, `test_answered_finish_counts_actual_calls`, `test_both_limits_hit_says_tomorrow`, `test_window_limit_lowered_gives_true_retry_time`, `test_finish_on_limited_or_capped_row_writes_nothing`, `test_start_request_null_key_raises_not_swallowed`.

`uv run pytest -q`: **2135 passed, 1 xfailed** (243 s).

## T2 (config and secrets)    Date: 2026-12-03    Result: FAIL (source bug, 2 existing tests)

Suite: 2166 passed, 2 failed, 1 xfailed  (command: uv run pytest -q, 242 s)

New/changed tests (tests/test_ask_config.py; the 9 the author wrote already cover A8.1, A8.2, A9.3, A9.4 config side, the example file and the task's named tests; I added 8, now 33 passing in the file with parametrize):
- test_limit_bounds_are_accepted_at_the_edge: max_titles 10, question_days 30, timeout_s 180, model_calls_per_day 2 are valid (the upper bounds are not off by one).
- test_requests_switch_is_independent_of_the_master_switch (A9.4).
- test_allow_list_rejects_non_lists_and_odd_entries: a bare string or int, bool, None, float, empty string and text with junk are refused (A9.3: no silent empty allow-list, which would mean everyone).
- test_allow_list_strips_spaces_and_accepts_text_ids.
- test_owner_plex_ids_must_be_ints.
- test_ask_model_on_false_when_ask_off_even_with_key_and_url.
- test_console_secrets_from_env_litellm_and_bot_optional: no LITELLM_API_KEY or DISCORD_BOT_TOKEN still loads; the shared key is read and never shown in repr (decision 1 = B).
- test_no_new_secret_for_ask: ConsoleSecrets fields are exactly the six known ones.

Failures:
- tests/test_lineage.py::test_every_config_section_is_classified_for_the_hash and tests/test_replay_extra.py::test_engine_sections_all_fields_of_config_classified: the new top-level `Config.ask` field is in neither ENGINE_SECTIONS nor NON_ENGINE_SECTIONS. Fix: add "ask" to NON_ENGINE_SECTIONS in src/recommender/lineage.py:46 (the comment on line 38 can name it too). Correct as non-engine, so ask settings don't change the config hash. Both existing tests are right; do not weaken them.

Source bugs found: the missing "ask" classification above (reaches the engine: without it the engine's hash guard tests fail).
Untested criteria (and why):
- "README ... show every key": README.md has no mention of ask at all; only config.example.yaml shows the keys (tested). Reviewer/main session to decide whether T2 owes a README section or it belongs to a later docs task.
- tests/test_web.py "config loads" is covered by the existing suite passing there (no failure), not by a new test.

### T2 re-check (main session, after review and tester fixes)

Fixes: `ask_active` → `ask_wired` (bot token + guild only; `ask.enabled` is checked per question and per click, so a switched-off feature still answers A9.4's line); `model` must be non-empty; the stale-sweep comment states the real condition; `ask` added to `lineage.NON_ENGINE_SECTIONS` (the tester's two failures). Tests updated/added: `test_ask_wired_needs_token_and_guild_not_enabled`, `test_ask_model_on_is_capability_only_enabled_checked_per_question`, `test_upper_bounds_and_empty_model_refused[...]`, `test_allow_list_odd_yaml_refused[...]`, `test_allow_list_strips_and_numbers_from_a_file`, the stale-sweep bound now reads the `Le` constraint by type. README keys: T15 (its files list `README.md` with the `ask:` keys); `config.example.yaml` documents every key now.

`uv run pytest -q`: **2182 passed, 1 xfailed** (244 s).

## T3 (TMDB resolution and collections)    Date: 2026-12-03    Result: PASS
Suite: 2222 passed, 1 xfailed (command: uv run pytest -q, 244 s). tests/test_ask_resolve.py: 40 passed.

The implementer's 18 tests already covered every named test in the T3 line. Added 22 more (tests/test_ask_resolve.py, "tester additions"):
- test_k1_shown_title_is_tmdbs_spelling_not_the_askers: the title returned is TMDB's spelling (K1).
- test_collection_by_name_two_exact_matches_ambiguous: "Skyfall Guardians Collection" and "The Skyfall Guardians Collection" both match "Skyfall Guardians", so it returns None (A3.1/A3.3).
- test_collection_by_name_adult_dropped: an adult collection in the search is dropped (A3.7).
- test_collection_by_name_degenerate_queries_match_nothing[5]: "Collection", "The", "The Collection", blanks and punctuation match nothing.
- test_collection_parts_tv_and_undated_handled: tv parts dropped, undated parts sort last and aren't "before" the target.
- test_catch_up_target_without_date_keeps_dated_parts_only.
- test_target_new_boundary_and_no_date: exactly 365 days is not new, 364 days is, no date counts as new (A3.6).
- test_search_requests_exclude_adult_and_use_the_right_year_param: `include_adult=false` on every search; `year` for movies, `first_air_date_year` for shows.
- test_year_filtered_search_miss_falls_back_to_plain_search.
- test_movie_and_show_same_name_same_year_untyped_ambiguous.
- test_cache_is_lru_and_hit_does_not_refetch, test_repeat_resolve_served_from_memory.
- test_outage_in_collection_calls_is_unavailable_not_none: collection, collection_by_name and exact_matches raise Unavailable, never an empty answer.
- test_resolve_many_propagates_unavailable.
- test_tmdb_fetch_and_collection_methods_write_nothing: `Tmdb.fetch`, `.collection` and `.search_collection` leave http_cache empty.

Failures: none (two of my new tests failed first from my own mistakes, an apostrophe in a query and string-vs-int query params; fixed in the tests).
Source bugs: none found.
Notes (not bugs):
- The leading-"The" rule in `_collection_norm` is symmetric, tested above. Any query that normalises to nothing (for example "The") returns None.
- Titles aren't "The"-folded in `resolve`, only collection names are. That matches the brief.
- A 404 from a search endpoint is read as "no results"; 404 on details or a collection is None. Both are intended.
Untested criteria: none for T3. A3.2's dropped-count line and A3.3's display ordering belong to later tasks (answer building).

### T3 re-check (main session, after review fixes)

Fixes: the fake TMDB search is now fuzzy like TMDB's (near misses come back and the resolver's exact check rejects them; `fake.searches` proves it); ±1 years are checked with year-filtered searches (no plain-search fallback for a year question, so a namesake past page 1 can't make it look unique); 400/422 drop one title, 401/403/429/5xx/non-JSON/wrong-shape raise status-only `Unavailable`; null `results`/`parts` tolerated; non-Latin names that `norm` would shrink are never matched; `exact_matches` returns `(titles, total)`. The tester's fallback test now asserts the year search is authoritative. Tests added: near misses rejected, client-side adult filter when TMDB ignores the param, ±1 via year searches, 400/422, 401/403, non-JSON and list bodies, null results/parts, cause hidden, non-Latin original names, `resolve_many` propagation and a shared cache across threads, "The X" vs "X" collections ambiguous.

`uv run pytest -q`: **2236 passed, 1 xfailed** (244 s).

T3 second re-check fixes (duplicate test name, `_latin` keeps Latin letters like Æ): `tests/test_ask_resolve.py` 56 passed.
