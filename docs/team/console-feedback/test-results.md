Task: T29    Date: 2026-12-01    Result: PASS
Suite: 1101/1101  (command: uv run pytest -q)   [1080 before; +21 in tests/test_exclusions.py]

New tests (tests/test_exclusions.py, no network, synthetic titles; the existing T29 section in tests/test_rules.py is kept):
- test_excluded_engagement_leaves_no_trace_in_shares_movie_lane: plays, a request and an owner rating on an excluded title; the profile equals one built without them (genres, languages, decades, media mix, user shares, seeds); an unfiltered control shows the inputs do move it (M3.1 c, d).
- test_excluded_tv_lane_episode_engagement_dropped: episode-based TV engagement plus a Seerr request excluded; the `excluded` engagement counts both.
- test_request_only_title_is_excluded_and_recorded, test_owner_rating_only_title_is_excluded_and_recorded.
- test_genre_exclusion_catches_a_folded_tv_genre[878|14]: a TV 10765 show is excluded by either folded movie genre.
- test_excluded_capped_at_seed_count_and_ordered_by_engagement; test_excluded_goes_to_the_titles_own_lane_and_sums_users.
- test_excluded_title_can_still_be_recommended: titles excluded as seeds still come out as the same picks (exclusion is seeds only).
- test_taste_page_shows_excluded_seed_with_reason_and_kids_sentence: after a real persist_cycle, taste_context and the /taste page show the excluded seed, its reason and the kids sentence.
- test_taste_kids_sentence_v2_with_empty_kids_is_applied / _v2_without_kids_says_not_applied / _v1_predates: the three sentences.
- test_kuma_suffix_short_and_only_for_not_applied (no error text leaks in); test_notes_text_names_count_and_failures.
- test_dry_run_applies_and_reports_exclusions, test_dry_run_says_loudly_when_the_snapshot_has_no_kids: the cmd_dry_run path passes exclusions, persists excluded seeds and inputs v2, and writes the report section.
- test_replay_applies_recorded_exclusion_after_the_owner_rule_is_removed: a real owner rule is removed after the run; the live DB no longer has it; replay is still identical.
- test_v2_inputs_without_seed_exclusions_not_replayable, test_unknown_inputs_version_not_replayable.
- test_collect_kids_with_no_labelled_items_is_applied_and_empty: keys [] (applied, empty), not None; the rule loads with no notes.

Mutation check: in rules.py SeedExclusions.reason, `for g in genre_ids:` -> `for g in []:` made 4 tests fail (test_genre_exclusion_catches_a_folded_tv_genre[878], [14], test_rules.py::test_seed_title_and_genre_excluded_from_profile, test_title_reason_wins_over_genre_and_kids_over_rules). Restored; `git diff --stat src` identical to before; full suite green.

Failures: none.

Observations (not failures):
- The Kuma suffix reads "; kids rule NOT applied, owner rules NOT applied" (about 48 chars, fixed text), not the shorter "kids rule, owner rules" one might expect from the code's intent (split(":")[0] keeps "NOT applied"). Still short and independent of error text; pinned as is.
- users_counted includes the synthetic "__owner_rating__" pseudo-user when any owner rating exists (existing behaviour, not T29).

Untested criteria: none known. A live Plex label read (collect with a real Plex) is not exercised, by design (no network); collect_kids is covered with a fake Plex.

## Re-run after review fixes (main session)
Result: PASS (see the suite count in the review re-check request). Fixed: kids items resolved the way plays are (`Resolver.resolve_item`; one item's lookup failure = unresolved, not fatal); `rules.context_from` reads the snapshot's kids keys and refuses pins when they're unknown (fails closed); malformed kids keys fail open with a note; plain INSERT for excluded seeds; malformed v2 exclusions → ReplayUnavailable; the report heading says per part ("Kids rule: K labelled titles. Owner rules: R seed rule(s)." or NOT applied); the taste page mentions unmatched kids titles; `recommender profile` applies the exclusions. New tests: resolver path for TVDB/IMDb-only kids items, the plays' cache keys, context kids + fail-closed pins, malformed kids keys, requests and owner ratings dropped, the kids sentence for each kind of run, the Kuma message through cmd_run, the replay really using the recorded exclusions (stripped → differs; malformed → exit 2). tasks.md test name aligned (`test_excluded_recorded_with_reason`).
Re-run after the reviewer's re-check minor (main session): PASS, 1110/1110.
