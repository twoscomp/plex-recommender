# Tasks: ask-discuss

Plan: `plan.md` (**APPROVED by the owner 2026-12-10**, defaults for decisions 1-3; the CLI is `recommender ask "<question>"`, one argument, no flags). The main session works one task at a time, in order. Every task:
- keeps `uv run pytest -q` green (baseline 2026-12-10 at `2e01b45`: 3726 passed, 1 xfailed);
- ships with its tests;
- gets a self-check against `docs/team/review-checklist.md`.

**One review for the feature, after T10:** Opus, because it has a migration and new text sent to viewers. "AC" lists the spec criteria each task covers. Task numbers are local (say "AD-T3" elsewhere).

Standing rules:
- **Schema:** changes go into v10 only. v4-v9 are frozen, and v10 freezes at the T11 deploy.
- **No tool writes anything.** `ToolBox` gets no Seerr write client, and a test asserts that no POST, PUT or DELETE reaches any fake.
- **Only looked-up ids are shown.** A card or row's id must be in `ToolBox.seen`.
- **Logs:** kinds, ask ids, counts and status codes only. Never question text, paragraphs, tool arguments or response bodies.
- **Fixtures** are synthetic, or public TMDB fields only. Tests make no network calls.
- **The engine is untouched:** `tests/fixtures/cycle_small/golden.json` isn't regenerated, and `Tmdb.details_path` doesn't change.

## Phase A: storage, config, client

- [x] **T1: Migration v10 and store fields**
  - **Files:** `src/recommender/db.py`, `src/recommender/ask/store.py`, `tests/test_ask_store.py`, the `user_version` assertions in existing tests.
  - **AC:** B6.2.
  - **Tests:** `test_v9_to_v10`, `test_v10_idempotent`, `test_engine_v9_code_runs_on_v10`, `test_finish_records_discuss_fields`, `test_prune_nulls_answer_text`.
  - **Done when:** plan §2.2's DDL applies; `_FINISH_FIELDS` and `prune` cover the new columns.
- [x] **T2: Config**
  - **Files:** `src/recommender/config.py`, `config.example.yaml`, `tests/test_config.py`.
  - **AC:** B6.1, B6.5.
  - **Tests:** `test_discuss_defaults_off`, `test_discuss_rounds_bounds`, `test_cap_default_1000`, `test_old_config_loads`.
  - **Done when:** plan §2.7 validates.
- [x] **T3: `LiteLlm.chat` with tools**
  - **Files:** `src/recommender/explainer/client.py`, `tests/test_explainer_client.py`.
  - **AC:** B2 (transport).
  - **Tests:** `test_chat_sends_tools_no_response_format`, `test_chat_parses_tool_calls`, `test_chat_bad_arguments_json_kept_raw`, `test_chat_content_only`, `test_chat_error_mapping_same_as_ask`, `test_chat_body_cap`, `test_ask_unchanged`.
  - **Done when:** `ChatTurn` is returned with the same no-answer kinds as `ask()`.

## Phase B: lookups and the loop

- [x] **T4: ToolBox and resolver reads**
  - **Files:** `src/recommender/ask/tools.py` (new), `src/recommender/ask/resolve.py`, `tests/test_ask_tools.py` (new), `tests/test_ask_resolve.py`.
  - **AC:** B2.1-B2.4, §5.
  - **Tests:** `test_tool_specs_schema`, `test_search_slim_and_adult_dropped`, `test_details_facts_and_status_no_requester`, `test_person_search_and_credits_top15`, `test_collection_release_order`, `test_my_viewing_own_only`, `test_my_viewing_unlinked_error`, `test_bad_args_error_result`, `test_unknown_tool_error`, `test_result_size_cap`, `test_seen_records_every_returned_id`, `test_no_writes_reach_fakes`, `test_credits_separate_cache_key`.
  - **Done when:** plan §2.1's `ToolBox` and resolver reads exist.
- [x] **T5: Parse kind, hints, router**
  - **Files:** `src/recommender/ask/prompt.py`, `src/recommender/ask/model.py`, `src/recommender/ask/router.py`, `tests/test_ask_prompt.py`, `tests/test_ask_model.py`, `tests/test_ask_router.py`.
  - **AC:** B1.1-B1.5.
  - **Tests:** `test_kinds_include_discuss`, `test_parse_hints_validated`, `test_unknown_kind_still_offtopic`, `test_router_worth_it_is_open`, `test_router_scary_is_open`, `test_router_real_titles_still_status` (a list including "Is Anybody Out There", "Worth").
  - **Done when:** `PROMPT_VERSION = 2` and `Parsed.hints` exists.
- [x] **T6: The discuss loop and answer wiring**
  - **Files:** `src/recommender/ask/discuss.py` (new), `src/recommender/ask/answer.py`, `src/recommender/ask/model.py` (`clean_paragraph`), `src/recommender/ask/prompt.py` (`DISCUSS_SYSTEM`), `tests/test_ask_discuss.py` (new).
  - **AC:** B3.1-B3.4, B3.6-B3.8, B4.1-B4.4, B4.6, B6.1, B6.5.
  - **Tests:**
    - `test_three_round_happy_path` (*Broken Eyes* fixture)
    - `test_round_limit_forces_final`
    - `test_deadline_forces_final`
    - `test_no_final_is_no_answer`
    - `test_content_without_tool_is_paragraph`
    - `test_unseen_ids_dropped_counted`
    - `test_cards_facts_from_tmdb_not_model`
    - `test_mentions_requestable`
    - `test_no_title_paragraph_only`
    - `test_max_4_calls_per_round`
    - `test_rounds_counted_as_calls`
    - `test_paragraph_cut_140_words`
    - `test_paragraph_strips_links_mentions`
    - `test_paragraph_names_viewer_rejected`
    - `test_discuss_switch_off_is_offtopic`
    - `test_used_viewing_set`
  - **Done when:** plan §2.3-§2.4 hold.
- [x] **T7: Same-name details and hint order**
  - **Files:** `src/recommender/ask/answer.py`, `src/recommender/ask/resolve.py`, `tests/test_ask_answer.py`.
  - **AC:** B5.1-B5.4.
  - **Tests:** `test_same_name_detail_line`, `test_hint_documentary_first`, `test_hint_cast_needs_credits_only_with_hints`, `test_hint_never_adds_or_hides`, `test_preselect_only_when_one_fits`, `test_no_model_details_no_hints`, `test_detail_fetch_failure_row_kept`, `test_single_match_no_detail`.
  - **Done when:** plan §2.5 holds.

## Phase C: what people see, audit

- [x] **T8: Rendering**
  - **Files:** `src/recommender/ask/render.py`, `src/recommender/ask/texts.py`, `tests/test_ask_render.py`.
  - **AC:** B3.4, B3.5, B4.1, B4.5, B5.1, B6.4.
  - **Tests:** `test_discuss_order_cards_label_paragraph_mentions`, `test_label_always_with_paragraph`, `test_spoiler_tags_kept_balanced_only`, `test_paragraph_escaped_no_links`, `test_worst_case_budget_and_components`, `test_same_name_rows_drawn`, `test_share_discuss`, `test_share_refused_used_viewing`, `test_wrong_on_discuss`.
  - **Done when:** plan §2.6 holds.
- [x] **T9: Audit, #ask-log, help, console**
  - **Files:** `src/recommender/ask/service.py`, `src/recommender/ask/asklog.py`, `src/recommender/ask/texts.py`, `src/recommender/console/views_ask.py`, templates, `tests/test_ask_service.py`, `tests/test_asklog.py`, `tests/test_web_ask.py`.
  - **AC:** B6.2, B6.3, B6.6.
  - **Tests:** `test_service_finishes_discuss`, `test_asklog_discuss_paragraph`, `test_help_mentions_discuss`, `test_console_question_shows_paragraph`, `test_console_kd_numbers`.
  - **Done when:** a discuss question is recorded, logged and shown as in the spec.
- [x] **T10: Isolation and injection sweep, `recommender ask` CLI**
  - **Files:** `src/recommender/cli.py`, `tests/test_ask_injection.py`, `tests/test_cli.py`.
  - **AC:** B3.8, G1-G3, plan decision 3.
  - **Tests:** `test_injection_in_question`, `test_injection_in_tmdb_overview`, `test_request_instruction_ignored`, `test_other_viewer_never_in_tool_results`, `test_discuss_exception_is_failed_line`, `test_cli_ask_prints_rendered_text`.
  - **Done when:** the sweep passes and `recommender ask "<q>"` runs a question end to end against configured services, read-only (no Discord, no Seerr writes, no DB writes).
  - **Then:** save `review-diff.patch` and run the single Opus review. Fix everything; re-check only blocking findings.

## Phase D: ship

Review: PASS on re-check 2 (review.md); T11 live-check follow-up reviewed (Sonnet) and fixed. Baseline 3726.

- [x] **T11 [OPS]: Live checks and deploy** (deployed 2026-12-10, console 46f7de8; owner Discord smoke pending) (plan §4 live steps, §5 checklist)
  1. Wrap-up check on Qwen4 and on the Haiku fallback (`fallback-test`): the model answers after the wrap-up message.
  2. Five `recommender ask` questions, each paragraph read against its cards.
  3. Back up to `engine-backup-20261210-pre-v10.db`.
  4. Build and pin the console.
  5. Set `discuss_enabled: true`.
  6. Deploy.
  7. Owner smoke in Discord.
  8. Ops-log entry.
  - **Done when:** asks for "tell me about the documentary broken eyes" and one person question show cards, the label and a paragraph, and #ask-log shows them.
