Task: T2    Date: 2026-12-01    Result: PASS
Suite: 1383/1383  (command: uv run pytest -q)

New/changed tests (tests/test_explain.py; 8 added to the 4 the builder wrote):
- test_every_run_rule_effect_is_worded: every EFFECT_WORDS value and every PIN_REFUSALS code becomes words (E2.1); unknown future codes degrade to words, no crash.
- test_removed_rule_still_listed_for_a_past_run: a rule with removed_at set is still listed for the run (E2.1).
- test_note_never_in_dict_cli_text_or_page_even_with_html: note containing a script tag absent from explain dict, render(), CLI text, CLI --json and the page (E2.1).
- test_title_with_html_is_escaped_in_rules_on_the_page: rule title with HTML is escaped on the page.
- test_db_without_owner_rule_gives_the_default_message: v4-style DB (run_rule and owner_rule dropped) gives "no owner rules yet", KEYS intact, no crash.
- test_pin_slot_worded_pinned_by_the_owner: slot 'pin' gives slot_words "pinned by the owner" in the dict and the CLI text (E3.2).
- test_feature_rows_carry_label_and_unchanged_key: each feature row has label and key; KEYS unchanged (no slot_words/label top-level).
- test_cli_text_renders_rules_readably: the "Rules:" line reads "block Film 1001: changed the picks", no dict/list repr.
- Builder's existing: test_rules_effects_without_notes, test_rules_none_message_kept_when_no_run_rule, test_feature_words_cover_every_weight_key, test_why_page_shows_plain_labels (label beside key "(quality)" checked).
- test_cli_json_equals_console_context (tests/test_web_picks.py) and test_explain_cli_json_matches_function still pass.

Mutation check: replaced the "skipped: <reason>" wording in explain._rules with a bare "skipped". 3 tests failed
(test_rules_effects_without_notes, test_every_run_rule_effect_is_worded, test_cli_text_renders_rules_readably).
Restored; sha256 of src/recommender/explain.py identical to before (verified), full suite then green.

Failures: none.

Untested criteria (and why):
- Pin effect text with detail (pinned in <lane>, replacing X) is only in the run report (owner_rules_text), not in explain's rules; not part of T2's "effect in words" as built.
- Page shows effect for 'skipped:' rows only via the dict test; the page template renders r.effect uniformly, so covered by the changed_outcome page test.
Observations (not failures): the page rule line shows "Block: <target>" via capitalize; a removed rule gives no "(removed)" marker, which the task did not require.
Re-run after review fixes (main session): PASS, 1386/1386. Rules per pick (rules.touches) with the run report's wording (rules.effect_words, shared); neutral feature labels and short slot words (no banned words, no parentheses); messages for none / not recorded; Chicago dates; narrow no-such-table handling. The T2 tests (mine and the tester's) rewritten for the new behaviour.
Re-run after re-check 1 (main session): PASS, 1389/1389. 'None in force' only when the inputs show no blocks, pins or seed rules; previews say rule effects aren't recorded; otherwise 'not recorded'. Neutral fallback name (no TMDB ids in effects); unused import removed (ruff F401 clean).
