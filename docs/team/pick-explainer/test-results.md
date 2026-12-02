Task: T7    Date: 2026-12-02    Result: PASS
Suite: 1767 passed, 1 xfailed (1768 total)  (command: uv run pytest -q; tests/test_explain_client.py alone: 82 passed (was 28 before this pass))

New/changed tests (all in tests/test_explain_client.py, appended under "T7 tester probes"):
- test_response_without_model_field_is_ok_with_unknown_label, test_non_string_model_field_does_not_crash: no `model` -> ok, label "provider chosen by LiteLLM" (E3.1).
- test_json_wrapped_in_code_fences_is_bad_json: RECORDED behaviour, not fixed: JSON inside ```json fences is kind bad_json (no answer). Models in JSON mode rarely fence, but a fenced answer costs the unit.
- test_200_with_error_object_is_no_answer: 200 + {"error": ...} -> bad_json, no answer. test_content_null_or_non_string_is_bad_json: null/int/list content, empty choices, HTML body -> bad_json.
- test_400_with_non_json_body_is_bad_request: HTML and empty 400 -> bad_request (not budget).
- test_unicode_in_answer_round_trips: accents/CJK/em dash via escaped and raw UTF-8 bodies; about prompt keeps non-ASCII (no \u escapes).
- test_deadline_with_slow_connect: connect timeout -> "timeout", httpx timeout given is the remaining budget; deadline already past -> no request sent.
- test_retry_message_has_no_key_and_no_viewer_names: the key is in no request body; the retry carries no viewer names except the offending word the model itself produced (E1.6).
- test_why_view_for_every_facts_variant (13 variants incl. new_release_ahead, title_it, lineage_skipped_pin, partial_lineage): serialisable, {pick} present, no viewer names, no empty placeholder words, seeds count matches.
- test_why_view_missing_pieces_no_names_no_years_no_reason, test_placeholders_all_render_to_words (rules + multi-source): no crash, no "None", no braces left.
- test_good_fixture_answers_pass_end_to_end (10 good fixtures through generate.write_why via MockTransport): status ok, 1 call, no codes.
- test_about_facts_no_cache_row / _empty_cache_body ({}) / _series_uses_original_name: original_title None for no row and {}, never a fetch; series uses original_name.
- test_litellm_key_whitespace: RECORDED behaviour: LITELLM_API_KEY="   " is stored as-is (not stripped), so ConsoleSecrets holds a whitespace key. See finding 1.
- test_engine_secrets_and_llm_untouched: engine Secrets has exactly its old field list; Llm has no explain field.
- test_write_why_never_more_than_two_calls (7 answer sequences, incl. bad JSON, wrong-shaped fields, {}): calls <= 2 and requests <= 2. test_write_why_wrong_shaped_fields_do_not_raise: non-string field values don't raise.

Mutation check: in generate.py, the corrective retry sent bare codes (sorted(codes)) instead of check.describe_findings(found). Result: 2 tests failed (test_corrective_retry_once_one_unit, test_retry_message_has_no_key_and_no_viewer_names). Restored; sha256 and cmp identical to the pre-mutation file; full suite run on the restored source.

Failures: none.

Findings (not failures; for the reviewer / main session):
1. ConsoleSecrets / explainer_active do not strip LITELLM_API_KEY: a whitespace-only value counts as a key, so the explainer is "active" and every call returns auth (401) as a no answer. Low risk (the page falls back to facts), but `.strip()` in from_env or explainer_active would make "missing key = off" hold for blank values. Recorded in test_litellm_key_whitespace (asserts today's behaviour; update it if fixed).
2. Fenced JSON (```json) is bad_json. Consider stripping fences before the one corrective retry, or accept (the unit then shows "no answer" and the user can retry). Not a spec criterion.
3. A 200 with an `error` object is classified bad_json rather than by its code or message (e.g. a budget error in a 200 shows as bad_json). Display is the same (facts only); only the logged kind differs.

Untested criteria (and why):
- E4.3 "60 s on demand / 180 s batch" values are tested only as config defaults/limits (Explain, test_daily_limit_validated_le_100); the call sites that choose them arrive in T8/T9.
- Real LiteLLM fallback labels (R4) are unverified by design; label mapping is tested with synthetic model names only.
Re-run after review fixes (main session): PASS. Prompt v1 (int) with examples, exact source words, the gaps sentence, a never-use list kept in step with check.py, no misleading view flags, an About avoid-list; retry wording points away from people; labels by host; enabled false by default, batch_window_h, daily_limit 1..100; connect bounded at 10 s, body cap 1 MB, fenced JSON unwrapped; blank key or no URL = off; secret fields out of repr.
Final (main session, after PASS minors): see the suite count in the commit.
