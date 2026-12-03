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
