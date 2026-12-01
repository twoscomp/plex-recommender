Task: T18    Date: 2026-11-30    Result: FAIL
Suite: 682/684 passed  (command: uv run pytest -q)

New/changed tests (all added by tester, existing tests untouched):
- tests/test_digest_render.py::test_newlines_in_title_or_reason_keep_three_lines — newlines in title/reason keep the 3-line limit (M6.4)  [FAILS]
- tests/test_digest_render.py::test_worst_case_with_markdown_heavy_text_still_in_limits — 4,000 chars holds when escaping inflates text (plan §2.6 worst case)  [FAILS]
- ::test_heading_or_quote_injection_from_text_is_neutralised — "# x" in title/reason is escaped
- ::test_unknown_lane_still_shown_last_with_other_heading
- ::test_year_missing_has_no_parens
- ::test_more_line_boundaries_8_and_9 — no "+N more" at 8, "+1 more" at 9
- ::test_score_ties_deterministic_by_rec_id
- ::test_closed_variant_with_more_line_and_no_controls
- ::test_dates_at_month_and_year_boundary — header and footer across Dec/Jan, open and closed
- ::test_zero_picks_renders_header_and_footer
- tests/test_reasons.py::test_seed_without_title_is_skipped_then_falls_back, test_weight_ties_and_missing_weight_do_not_crash, test_names_with_markdown_stay_plain_and_fit, test_names_phrase_ignores_empty_names, test_many_names_huge_title_never_over_80
Mutation check: removing safe() from the title in pick_text makes test_mentions_escaped_allowed_none fail (confirmed; source restored).

Failures:
- test_newlines_in_title_or_reason_keep_three_lines — a title "Line one\nline two\n### Injected" and a reason with newlines yield 8 lines in one Text Display instead of at most 3. safe() escapes markdown but not newlines; the title and reason are inserted raw. Likely cause: digest_render.py pick_text (title/reason), and display_reason has no whitespace collapsing. Fix idea: collapse whitespace (" ".join(text.split())) before _cut.
- test_worst_case_with_markdown_heavy_text_still_in_limits — 8 picks with "*"-heavy title/reason total 4,503 characters (> 4,000). _cut runs before safe(), so escaping (each "*" becomes "\*") doubles the text. The measured worst case of 3,203 assumed plain text. Likely cause: digest_render.py pick_text cut-then-escape order; fix idea: cut the escaped text, or budget the worst case with escaping (take care not to cut mid-escape). Discord would reject the over-4,000 message.

Untested criteria (and why):
- Posting, answers and closing behaviour (T19 to T21) are out of scope for T18.
- Exact Discord rendering (masked link, phone layout) is T22 owner checking.

## Re-run after fixes (main session)
Result: PASS. Suite 693/693. The tester's two failures are fixed (whitespace collapsed to one line; text cut after escaping, never mid-escape). Review fixes covered: the top seed by weight decides the reason ("watched" when it has no finishers); request-only viewers (no Plex id) go under explain's `requested_by` and are never named; placeholder seed titles skipped; the length guarantee holds for extreme names; `names_phrase` with no names; serialized payload checked through `to_components()`; a reason starting "1. " isn't a list; the footer says "counts, not names"; over-limit text is refused before sending; `pick_reason` names a fixture viewer.

## Re-run after the second review (main session)
Result: PASS. Suite 695/695. Reasons name finishers of the top seed only (finishing comes only from plays); a request-only viewer, with or without a Plex id, is never named (parametrized test on the top seed); explain's seeds have `finished_by` and `engaged_by` (no "watched"); `measure=escaped_len` budgets the reason by its escaped length so the renderer never cuts it twice.
