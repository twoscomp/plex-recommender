Task: T6    Date: 2026-12-02    Result: PASS (with under-withhold findings for the reviewer; see "Findings")
Suite: 1616 passed, 22 xfailed (strict), 0 failed  (command: uv run pytest -q)   [was 1550 passed; +66 passed and +22 strict xfails, all in tests/test_explain_check.py]

New/changed tests (all appended to tests/test_explain_check.py under "adversarial probes"; existing T6 tests untouched):
- test_viewer_names_possessive_and_punctuated_withheld[6] — "Marisol's", "Marisol’s", "Marisol-Ann", "Okonkwo's", lists of names (E2.4, E2.8)
- test_viewer_name_inside_a_longer_word_is_not_a_name — "Marisolia" not withheld (no false withhold)
- test_titles_and_names_in_free_text_withheld[6] — "Rian Johnson directed…" at sentence start, mid-sentence, "Knives Out", upper-case and sentence-start seed title, "the Quiet Harbour" (E2.8 titles)
- test_number_words_hyphens_and_unicode_digits_withheld[6] — twenty-one, "twenty one", "TWO", "third-best", mathematical and Arabic-Indic digits (E2.6)
- test_one_and_first_are_not_number_claims — no false withhold
- test_quote_marks_withheld[5] — „“, “”, ‘’, ", ` (E2.8)
- test_token_forms[9] — {Pick}, {PICK}, {seed0}, {seed10}, {runner0} unknown; {runner9}, {seed3}, {rule1} absent
- test_valid_runner_token_passes_and_renders_a_title; test_field_that_is_only_a_token (incl. only-token main, token_absent in lineage, blank main = shape)
- test_title_that_is_a_common_word_over_withholds_in_free_text — records current behaviour (see Over-withholds)
- test_seed_title_containing_a_viewer_name — title in its token is fine; name or title typed freely still withheld, incl. a seed titled "Bea"
- test_no_seed_sentence_is_never_checked_as_model_text — the fixed sentence would itself trip no_seed and verb; a bad model lineage field is dropped, never checked or shown; model's no-seed talk in a used field still withheld
- test_partial_lineage_never_gets_the_fixed_sentence_and_lineage_text_is_checked
- test_multi_source_good_output_names_each_and_passes
- test_reasonable_text_is_not_withheld[19] — "this week", "the household's genres", "a Japanese drama", "Korean Drama", "TMDB rating", weekdays, months, "(a drama)", etc.
- test_withheld_for_the_right_reason[3]; test_new_release_capitalised_is_also_title_free_on_a_new_release_pick (records an over-withhold)
- test_llm_note_with_a_viewer_name_withheld_but_otherwise_not_text_checked — llm_note is code text: digits and titles pass, a viewer name is withheld, "not recorded" is token_absent
- test_about_probes — no 4-digit year, braces, 71 words, non-bool known, blank, viewer possessive
- Strict xfails (22 cases, each documents an under-withhold; they fail the suite if the source is fixed, so the xfail gets removed then): test_viewer_name_disguised_should_be_withheld[6], test_lowercase_title_or_single_name_should_be_withheld[5], test_other_number_forms_should_be_withheld[6], test_other_quote_marks_should_be_withheld[2], test_spaced_token_should_not_reach_the_page, test_each_source_named_when_several[2]

Mutation check: removed "twenty" from check._NUMBER_WORDS; test_number_words_hyphens_and_unicode_digits_withheld[It has twenty-one reasons.] and [{pick} is twenty one.] failed (2 failed, 157 passed). Restored; sha256 of src/recommender/explainer/check.py identical before and after, cmp identical.

Failures: none. (First run of my own new test_about_probes failed because "{pick}" in an About text also trips about_engine; my test was wrong, fixed in the test.)

Findings: UNDER-withholds (text that should be withheld and is shown). Source files unchanged; each has a strict xfail above.
1. Viewer names are matched case-sensitively and as literal ASCII (plan §2.3.4 says case-sensitive, so by design). Passes: "marisol", "MARISOL", "Marísol", "Mari<zero-width space>sol", fullwidth "Ｍarisol", "Mari sol". Since a model that wants to name a friend must type a name, and this is "the worst failure", the reviewer should decide whether to casefold + NFKC-normalise + strip zero-width characters before matching (check.py `_has_name`). The same applies to titles (`title_free` is case-sensitive: "like paper lanterns" passes) and to the About `about_viewer` check.
2. A single capitalised word is never a name: "directed by Villeneuve", "Villeneuve directed {pick}", "Rian directed this" pass. `_caps_ok` only checks runs of 2+ capitalised words (check.py:106-113). Only multi-word names ("Rian Johnson") are caught, so the E2.1 "no general knowledge" guard is partial.
3. Number words stop at "twenty": "thirty-one", "hundred", "a couple", "twice", "triple" pass; so do circled digits and vulgar fractions ("②", "½"). (Spec E2.6 and plan say "two to twenty", so thirty+ is within the plan; "a couple" and "twice" are count claims the plan doesn't list.)
4. Guillemets «…» and fullwidth quotes ＂…＂ aren't in `_MARKUP`, so they pass (the „ “ ” ‘ " ` set is caught).
5. `{ pick }` (spaces) isn't a token (TOKEN is `\{[A-Za-z0-9_]*\}`), so it is free text: no check flags it and the owner sees literal "{ pick }". Not a grounding hole (no fact is stated) but a visible defect. Other cases ({Pick}, {PICK}, {seed0}, {seed10}) are caught as token_unknown, {runner9}/{seed3} as token_absent.
6. E2.3 "a pick with several sources mentions each" has no check and no code: a multi_source pick whose text names only "trending", or no source at all, passes. (plan §2.3.4 has no such row, so this is a spec/plan gap rather than a coding slip; the good fixture does name all three.)

Over-withholds (cost: a retry, recorded not fixed):
- A pick titled "Up" (or "It") withholds free text with a capital "Up" ("Up next is {pick}.", "{pick} moved Up in rank.", "It fits {seed1}." for title "It") as title_free; lowercase "up" is fine. Expected from the case-sensitive whole-word title match.
- "New Release" capitalised (two words) is title_free even on a real new-release pick; "new release" passes. A model told to say "new-release slot" via {slot} is unaffected.
- Not over-withheld, checked: "this week", "the household's genres", "a Japanese drama", "Korean Drama", genres, TMDB, weekdays, months, "Marisolia" (word-bounded), "first", "once more", "{pick}'s a good one".

Untested criteria (and why):
- X2 counting and E2.8's page message: T8 and T10.
- Checker behaviour on a name that is also a common word (a viewer called "Will", "Mark"): not probed; the match is case-sensitive so only the capitalised form is withheld.
Re-run after review fixes (main session): PASS, 1665 passed + 1 strict xfail (a name split by a space, recorded). The model's words only connect tokens: viewers tokens stand alone, people words and all verb tenses withheld, any capitalised word mid-sentence outside the allowlist, outside-knowledge cues, order words, gap wording (the {gaps} token instead); names folded (NFKC, accents, any case for 5+ chars, each part of a multi-word name); similarity per sentence and per seed; pin claims need the source/slot; claim paraphrases; strength words only with S1; source_missing (E2.3); stray braces; {slot} and {seedN_link} read in every form; findings with the offending words for the retry. The tester's strict xfails are now plain passing tests.
Re-run after the re-check (main session): PASS, 1681 passed + 1 strict xfail. Viewers are code's closing sentences (no model tokens); fields end sentences; similarity/strength/fragments on the joined text; additive and time words; no months/weekdays; name parts from whitespace only, never common/engine words; code text checked for whole names; caps on folded text, any script; ; and : aren't sentence starts; runner tokens fail similarity; render uses the normalised text; sources only from the model's words and code fact text; more passive verbs.
Final (main session, after PASS minors): 1685 passed + 1 strict xfail (a name split by a space).
