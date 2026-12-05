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

## T4: Seerr client for ask, statuses (tester first pass)

Task: T4    Date: 2026-12-03    Result: PASS
Suite: 2360 passed, 1 xfailed  (command: uv run pytest -q, 244 s). T4 files: 122 passed.

Existing tests cover the task's named list. Tests added (tests/test_seerr_ask.py, tests/test_ask_status.py):
- test_transport_errors_classified_and_never_retried[6]: ConnectTimeout/ConnectError -> failed unreachable; ReadTimeout/ReadError/RemoteProtocolError/WriteTimeout -> unknown; one POST each (A6.3).
- test_requested_by_id_must_be_exactly_the_int[7], test_201_list_body_is_wrong_user_not_a_crash, test_201_pending_without_int_id_still_filed (A6.6 wrong user check).
- test_other_statuses_fail_without_retry[301/404/422/429], test_403_with_non_json_or_odd_body_is_refused_generic, test_403_quota_wins_over_permission_wording, test_outcome_never_carries_seerr_text.
- test_reads_send_the_key_and_requests_read_acts_as_the_user, test_user_requests_tolerates_odd_bodies[6], test_user_requests_refuses_bad_id_before_sending[5], test_user_requests_row_without_tmdb_or_seasons_dropped_or_reduced (A6.12).
- test_media_non_json_and_list_bodies, test_quota_403_raises_status_only, test_error_messages_hide_transport_detail_and_cause (K3: status-only, `from None`).
- Status: test_air_date_boundaries_and_bad_dates (today aired, tomorrow not, datetime strings, junk), test_season_in_any_status_but_unknown_or_deleted_is_not_requested[5], test_season_status_unknown_is_requestable, test_approved_request_seasons_and_4k_and_failed_requests, test_partial_show_with_aired_seasons_seerr_lacks_is_requestable (the deliberate T4 rule), test_partial_show_with_nothing_left_to_request_has_no_seasons, test_partial_show_with_pending_request_on_the_rest_has_no_seasons, test_approved_beats_pending_and_available_beats_requests, test_junk_pages_do_not_crash[5], test_unknown_media_status_is_not_requestable, test_movie_page_has_no_seasons, test_season_range_when_aired_count_is_stale, test_watch_link_only_for_available_and_partial.
- Quota: test_quota_missing_remaining_with_a_limit_fails_safe, test_quota_remaining_above_limit_is_capped_and_zero_limit_unlimited, test_quota_empty_body_is_unlimited_as_seerr_says, test_quota_fits_boundaries_and_over_by_unlimited_side.

Failures: none. Source bugs: none.
Notes for the reviewer (design, not bugs):
- Fail-open spots in `Quota.from_seerr`: a limit that isn't a positive int (e.g. the string "7") or an empty/odd body is read as unlimited. Seerr's real shape (int/null) is fine, but a changed API shape would silently lift the cap on the confirm. Plan treats null/0 as unlimited; consider treating a non-int, non-null limit, or a body with neither movie nor tv dict, as "can't read quota" (A6.7 says no controls then). Pinned today by test_quota_empty_body_is_unlimited_as_seerr_says and the `junk` case in test_quota_unlimited_and_limited; update those if the rule changes.
- `user_requests` accepts `requestedBy.id == True` for uid 1 (bool is an int); harmless, not tested.
- `title_status` returns "partial" even when `seasons` is empty; callers must check `seasons` (or `REQUESTABLE` plus non-empty) before offering a request.
Untested criteria: none for T4 (answer-building and the confirm flow are later tasks).

### T4 re-check (main session, after review and tester notes)

Fixes: `TitleStatus.requestable` is the one rule (a show needs aired seasons left; a movie must be not here); requests Seerr counts as existing include failed ones (new status `requested` for a movie with only such a request); `SeerrAsk` never follows redirects (a 3xx on the POST is `failed`/`rejected`, on a read an error); 504 → `unknown`; every `httpx.HTTPError` is caught (POST → `unknown`, reads → status-only error); `media()` raises on a non-object 200 and returns a reduced page with no people; malformed `user_requests` rows are skipped; a 201 that can't be read is `unknown`/`unreadable`; the wrong-user request id is guarded; `season_range` never blank; **quota parsing fails closed** (tester's note): only null/0 limits are unlimited, a limit without `remaining` is nothing left, any other shape raises. Tester tests that pinned the old behaviour were updated. Tests added: requestable rule (unaired, no seasons, all there, rest pending), failed requests, redirects on POST and reads, 504, transport error classes, reduced media page, malformed rows, wrong-user id guard, quota odd bodies.

`uv run pytest -q`: **2382 passed, 1 xfailed** (244 s).

## T5: asker history and the on-Plex shortlist (tester first pass)

Task: T5    Date: 2026-12-03    Result: PASS
Suite: 2416 passed, 1 xfailed  (command: uv run pytest -q, 245 s). tests/test_ask_history.py: 34 passed (12 existing, 22 added).

RSS (test_rss_for_10000_play_snapshot, -s): **5.8 MB growth in 0.02 s** for the index of a 10,000-play snapshot plus `finish` (target +15 MB). Caveat: it uses `ru_maxrss`, a peak high-water mark, so in a full-suite run it can read lower than the true growth (an earlier test may have set a higher peak). Run alone, as above, it is a fair figure. It doesn't cover the memory cache of TMDB details (T8) or the per-viewer `AskerView`.

Tests added (tests/test_ask_history.py):
- test_movie_threshold_is_exactly_50, test_show_threshold_is_80_percent_of_aired_and_episodes_are_distinct, test_show_episode_below_50_percent_or_without_key_is_not_engagement, test_returning_series_uses_aired_episodes_like_profile (8/10 aired, not 8/30), test_show_without_details_is_not_finished_but_still_engaged (A5.1, profile rules).
- test_bad_plays_are_skipped_not_crashes, test_snapshot_without_plays_library_or_kids_keys (`plays: None`, `kids.keys: None`).
- test_history_is_capped_at_25_newest_first (cap is for taste; `finished` stays complete).
- test_unlinked_asker_gets_nothing_even_with_a_snapshot, test_asker_not_in_snapshot_has_empty_but_personalised_view, test_no_snapshot_view_uses_watch_events_but_is_not_personalised.
- test_kids_unknown_never_leaks_watch_event_history, test_kids_label_covers_shows_and_events_for_taste_titles (A5.3, fail closed).
- test_watch_event_boundaries (strictly newer than the newest play, odd media type ignored), test_newer_season_event_makes_history_not_finished (A5.7).
- test_counts_distinct_viewers_and_boundary (5 plays by one person count once; 2 hidden, 3 shown; 50 % counts), test_shortlist_output_has_only_title_data, test_index_holds_other_viewers_only_as_engagement_never_names (A5.4, A10.2).
- test_shortlist_excludes_kids_titles_finished_and_history, test_shortlist_empty_history_ranks_by_quality_and_caps_at_30, test_shortlist_handles_missing_votes_and_genres (A5.6 pool).
- test_cache_lives_on_the_db_object_and_survives_repeat_calls, test_warmup_skips_cached_and_non_object_and_respects_limit.

Failures: none. Source bugs: none found. Two test-side slips of mine were fixed before the run (`make_db` treats `library={}` as default; a "22" substring matched a year).

Notes for the reviewer (design, not bugs; none pinned by a test):
- Season-finish `watch_event` rows (tv) add the show to history but never to `finished`, so a show finished after the snapshot is excluded from the shortlist only through the history (top 25), not through `finished`. A show past the 25-title cap could be re-suggested. A movie event is added to `finished`. Consider adding tv events to `finished` (or accept A5.7).
- `idx.finishers` is empty until `finish()` runs; `finished_count` then returns None (safe: shows no counts). Callers (T8) must call `finish` once per index, with a details source that is complete enough: shows with unknown details count as not finished, which only lowers counts (fails safe).
- With kids labels unreadable, `shortlist` can't exclude kids titles (it needs `idx.kids`); the view is then marked not personalised, so the answer should say so. T8 must honour `view.personalised`/`reason`.
- Profile keys engagement by Plex username, history by `user_id`; plays without a `user_id` are skipped here, so a linked asker's old plays lacking an id wouldn't count.
Untested criteria: none for T5. (Name-free answer text, the half-on-Plex fill and the prompt contents are T7/T8.)

### T5 re-check (main session, after review fixes)

Fixes: kids-labelled titles stay in the shortlist pool (A5.3 family questions; plan §2.4.3 updated); `watch_event.kids` counts whenever the poller set it (REFLAG of old rows); `warm_details` caps attempts, gives up after 3 failures in a row and reports (`Warmed`), stores slim bodies, and doesn't refetch a cached `{}`; finish/engagement rules aligned with `profile.py` (shows dated by episodes at 50 %+, shows without details not taste) and pinned by `test_finish_rules_match_profile`; `finishers` is None until `finish` runs; reasons `no_snapshot` and `no_history` (not personalised); per-title facts memoised on the index. Tester tests that pinned the old behaviour updated. The RSS test is replaced by a tracemalloc measurement that can fail: **index of 10,000 plays + 500 slim warm entries = 1.9 MB** (target ≤ 15 MB).

`uv run pytest -q`: **2424 passed, 1 xfailed** (245 s).

T5 second re-check fixes (gone ids remembered in the warm pass; test renamed): `tests/test_ask_history.py` 43 passed.


## T6 (router, askers, eligibility): first pass, 2026-12-03

Result: **PASS for the tests as written, with source gaps pinned as strict xfails (reviewer to rule).**
Suite: `uv run pytest -q`: **2526 passed, 22 xfailed** (244 s). One xfail was there before; 21 new (parametrised cases of the 5 gap tests below). No failures.

Existing T6 tests cover every named test in tasks.md. Tests added:

tests/test_ask_router.py
- test_titles_with_names_or_common_words (Good Will Hunting, Will & Grace, Al Capone with names "Will"/"Al" known: still status/request, A10.3 no false hit).
- test_other_person_more_phrasings (case, "Sam's favourites", "what would Max like", `<@!id>`, role mention).
- test_mention_wins_over_request_and_status; test_names_ignored_when_none_known_and_short_names_skipped; test_whitespace_collapsed_before_matching; test_year_only_stripped_in_parentheses; test_not_a_title_command_goes_to_model ("add X", "download X", bare "request", "status of X" go to the model).
- Strict xfails (document gaps; remove the mark when fixed): test_pronoun_status_is_not_a_title_lookup, test_generic_availability_question_goes_to_model, test_pointer_with_trailing_words, test_request_for_me_suffix_stripped, test_my_requests_polite_forms, test_other_person_with_trailing_words.

tests/test_ask_people.py
- test_flag_wins_over_ambiguity_and_keeps_owner; test_owner_with_unreadable_seerr_is_still_owner_but_cannot_request; test_empty_string_flag_is_not_flagged; test_discord_id_given_as_int_matches_text_column; test_seerr_plexid_as_string_or_other_user_never_matches (no loose match, junk entries); test_seerr_name_fallback_never_empty (email never shown); test_seerr_unreadable_is_not_cached; test_allowed_compares_as_text; test_membership_falsy_and_cache_expiry_boundary (None = no; 60 s boundary); test_membership_error_log_has_no_message_text (token and id not logged).

Source gaps found (src/recommender/ask/router.py; not fixed by me):
1. Pronoun status: "is it on plex?", "is that on plex", "do we have it", "have you got that" route as `status` with title "it"/"that", so the answer is a TMDB "couldn't find a title called "it"" instead of the A2.3 pointer (or the model).
2. Generic availability questions are taken as a title: "is there anything scary on plex", "do we have any horror films", "is there a good heist film", "do you have any recommendations", "have we got anything funny", "are there any new films on plex" (title "there any new films"). They should go to the model; as is, a model-worthy question gets a not-found line. The `_STATUS` patterns need a guard for a/an/any/anything/some/there-prefixed titles, and `are there` is captured wrongly (title starts with "there").
3. "Request those please", "request those two" route as `request` with title "those please" (pointer regex needs `$` right after the pronoun). "request the first one" and "request all" do work.
4. "can you request Paddington 2 for me" gives title "Paddington 2 for me" (also "... for Sam"), which then fails on TMDB. A trailing "for me" should be stripped; "for <name>" arguably should be other_person.
5. "show me my requests", "my requests please" fall to the model (works, costs a model call; low severity).
6. Other-person phrasing with trailing words ("recommend for Sam tonight", "something Sam would like", "is Sam watching X") isn't caught by the router. Not a leak (plan §2.4.1 parse call also returns `other_person`, and the model is given only the asker's data), so low severity, but the A10.3 line then depends on the model.
Also noted, by design: `request something scary` / `request more like that` route as a title request and end in the not-found line.

People link states (plan §2.1): all six states, owner by Plex id only, flag precedence, fail-closed membership behave as specified; no source bugs found there.

### T6 re-check (main session, after review and tester findings)

Fixes: open questions captured as a "title" ("anything good", "any recommendations", "something like Arrival", "a good heist film", "the X films") are refused, so they go to the model; the names/mention check runs before status and request; pronoun pointers only for count words after first/last/top and bare pronouns (*It* and *Them!* are requested with a year); "like/to/than <name>" needs a verb, "for <name>" may be followed by tonight/today/please, "<name> would like" and "is <name> watching" count, names that are ordinary words never do; curly apostrophes normalised; "please", "for me" stripped from request titles; status accepts yet/now/already/or not; "show me my requests", "my requests please"; "is it on plex?" → pointer. People: a flagged row (or a not_me opt-out on that Discord id) is `flagged` and never owner; plexId digit strings match like the sync; a non-list Seerr user list is `seerr_unknown`. The tester's six strict-xfail gaps are fixed and the marks removed; tests that pinned the old behaviour updated.

`uv run pytest -q`: **2578 passed, 1 xfailed** (245 s).

T6 second re-check fixes (open hint instead of None, every status capture in `Routed.alts`, "request X for <name>" filed as the asker, repeated request suffixes): full suite **2586 passed, 1 xfailed**.

T6 third re-check fix ("is it available on Plex?" → pointer): router tests 117 passed.


## T7 (model step): first pass, 2026-12-03

Task: T7    Date: 2026-12-03    Result: PASS (with source gaps below, pinned as strict xfails)
Suite: 2653 passed, 7 xfailed (command: uv run pytest -q, 241 s)

The T7 named tests already existed and pass. Added to tests/test_ask_model.py: unhashable/loose `kind` values (list, dict, "LIST", " list") go to off_topic; odd field types never raise; year validation table (float, NaN, bool, out of range, strings); franchise/wants whitespace and caps; a non-object model answer is `bad_json`; suggest with empty or wrongly typed `titles`; the 15 cap applies after invalid entries are dropped; non-string notes drop the note but keep the title; name matching (case, NBSP, word boundary, empty/1-char names); Discord tokens and mentions; markdown link forms; zero-width in a URL scheme.
Added to tests/test_ask_injection.py: extra ids/actions in parse output don't reach `Parsed`; markup in titles; injected JSON/role text in every suggest payload field stays inside the JSON value; unicode/RTL/zero-width question round-trips as one string; call flags.

Source gaps (src/recommender/ask/model.py `clean_note`; not fixed by me; each has a strict xfail, remove the mark when fixed):
1. Zero-width char inside a viewer name ("Pri​ya") defeats the name check; the note is shown. Strip zero-width/format chars (Cf) before matching. Also drop them from shown text.
2. Underscore usernames never match: `_EMPH` strips "_" before the name check, so "viewer_two" becomes "viewertwo" and the note is shown. Check names against the text before emphasis stripping (or also against the stripped form). Plex usernames with "_" are common. Most important of the gaps (A10.2 name leak).
3. Nested markdown link and angle-bracket URLs leave fragments: "[a [b](http://x)](http://evil.example)" gives "a [b](", "<https://evil.example> nice" gives "< nice". No live link remains, but markup debris is shown.
4. Scheme-less links are kept ("discord.gg/abc", "example.com/x", "www." is handled only with the https? form); Discord autolinks them. A3.5/"no links" is not met for these.
5. No character cap: a 500-character single "word" passes the 15-word cap whole. Add a note length cap (e.g. 150 chars).
6. Low: fullwidth "＠" and small "﹫" pass the "@" check (Discord doesn't ping on them; test_lookalike_at_sign_dropped in test_ask_injection.py).

Checked and fine: non-dict model JSON is `bad_json` (client layer), unhashable kind values don't raise, the deadline/no_time logic, key never logged, question and payload only as JSON data.
Untested (T8's by the task note): multi-viewer `test_prompt_has_only_asker_data`, whole-answer injection outcomes.

### T7 re-check (main session, after review and tester findings)

Fixes: the parse prompt asks for the full official title the question means ("before Doomsday" about the Avengers → "Avengers: Doomsday") and limits `media` to an explicit restriction; kinds rendered as double-quoted JSON; "released" titles only; recommendations avoid `your_history`; example notes. `_year` accepts only four ASCII digits (no crash on "²"); a parse answer without a `kind` string and a suggest answer without a `titles` list are `bad_json` no-answers (Try again), not off-topic or "nothing"; a separate 15 s floor for the suggest call; dropped entries and notes counted in the log. Note cleaner (tester's six strict-xfail gaps): NFKC and zero-width removal first (lookalike "@", "Pri​ya"), viewer names checked before any stripping and with underscores as spaces ("viewer_two"), scheme-less links and `<url>` removed, nested links unwrapped and bracket debris removed, a 120-character cap. Marks removed; tests that pinned the old behaviour updated.

`uv run pytest -q`: **2671 passed, 1 xfailed** (240 s).

T7 second re-check fixes (whitespace and emphasis in multi-word names; prompt wording; `list(names)`): model, injection and explainer-client tests 130 passed.


## T8 (answer builder): first pass, 2026-12-03

Task: T8    Date: 2026-12-03    Result: PASS (one source gap, pinned as a strict xfail)
Suite: 2726 passed, 2 xfailed (command: uv run pytest -q, 242 s). The other xfail was already in the suite.

The T8 named tests already existed and pass. Added to tests/test_ask_answer.py (13 tests):
- test_seerr_partly_answering_is_unknown_not_here_and_no_controls: one of several Seerr pages 503s: SEERR_DOWN, every shown row status None ("unknown" in title_rows), no controls (A7.6).
- test_header_status_when_seerr_down: header.seerr is None, not "not_here"; new-title warning still shown.
- test_deadline_exhausted_in_resolution_drops_late_names_keeps_fast: a suggestion that blocks past the deadline is dropped and counted, the fast one is kept.
- test_deadline_already_past_gives_retryable_not_crash: expired deadline gives no_model (retry) or an answer, never an exception.
- test_list_with_no_target_and_no_franchise_is_a_recommendation, test_franchise_only_list (whole collection, no header, no target, no new warning), test_franchise_only_list_unknown_franchise_model_down (no_model, retry).
- test_recommend_media_any_mixes_movies_and_shows (payload media "any"), test_recommend_empty_suggest_list_is_answered_without_crash (only history-sourced rows), test_list_empty_suggest_keeps_collection_rows (no model group, no model label).
- test_my_requests_skips_titles_tmdb_does_not_know, test_my_requests_seerr_down_says_so, and the xfail below.

Source gap (src/recommender/ask/answer.py `_my_requests`, not fixed by me; strict xfail `test_my_requests_all_unknown_titles_is_not_a_blank_answer`, remove the mark when fixed):
1. When Seerr returns requests but TMDB knows none of the titles (`title_of` returns None for each), the answer has no rows, no text and no lines: an empty reply. Fall back to NO_REQUESTS or a line such as "couldn't look up your requests" when nothing was shown.

Checked and fine: partial Seerr failure never produces "Not here" or controls; header.seerr stays None when Seerr is down; deadline expiry inside resolution drops late names without raising; franchise-only lists use the full collection; a list with neither target nor franchise falls to recommend; my-requests with Seerr down gives SEERR_DOWN.
Observation (not a failure): a franchise-only list whose collection resolves to nothing and where the model is down returns no_model (retry), which is reasonable.

### T8 re-check (main session, after review and tester findings)

Fixes (answer.py rewritten): model costs kept in a meter across steps, also when TMDB fails mid-answer (`tmdb_down` with `model_calls` 2); NOT_FOUND on the parse path is generic (never the model's text); a list's target is the first row (source `target`, requestable, drawn as the header, never in the groups); the cut keeps the model's own order and only the shown model rows are drawn in release order; recommend groups "On Plex now" / "Not on Plex yet" keep the on-Plex-first order with per-row source labels; pending futures cancelled, late names counted as `unchecked` (own line), Seerr gets at least 3 s; the header status comes from the target row (one Seerr wait); Watch links cleared when Seerr is partly down; `too_long` handled; an unresolved list target says so (TMDB-free line); my-requests maps deleted/blocklisted media and never returns a blank answer (tester's strict xfail, mark removed); NEW_TITLE_TV for shows; the quota line per side with "no limit on …"; recommend respects `media`. Tests updated to the new design and the review's missing tests added (incl. the injection check that the quota is read for the asker's own Seerr id).

`uv run pytest -q`: **2738 passed, 1 xfailed** (242 s).

T8 second re-check fixes (A6.7 quota wording; new-show wording, groups order and selectable target tests): answer tests 59 passed.


## T9 (Discord rendering): first pass, 2026-12-03

Task: T9    Date: 2026-12-03    Result: PASS (two source gaps, pinned as strict xfails)
Suite: 2801 passed, 3 xfailed (command: uv run pytest -q, 241 s). One xfail was already in the suite.

The T9 named tests already existed and pass. Added 29 test cases to tests/test_ask_render.py (real discord.py 2.7.1 objects):
- Budgets: safe_cut with doubling escapes (no split escape), escape-heavy titles and notes, a row that alone exceeds a budget, many rows cut with the right "+N more" and every select option still on screen, select labels/descriptions/values <= 100 (and a non-empty label for an empty title), select <= 25 with unique values, no select without controls.
- custom_id length with a 10**40 ask id (answer, confirm, text views); component count with every control (select, Try again, Wrong?, header row selectable although not in groups).
- Watch link only for available/partial (parametrised over 10 statuses incl. None and an unknown one); declined/blocked/requested in header and rows; unknown header status falls back; header out/released wording.
- Confirm: over-quota math for movies (plural/singular), mixed movies and seasons, exact fit keeps Confirm, unlimited or unread quota keeps Confirm, escaped text with 25 long rows keeps the warning.
- Results: pending never "on its way", no quota line when unknown, empty gives "Nothing was requested.", every RESULT pair gives a line.

Source gaps (src/recommender/ask/render.py, not fixed by me; strict xfails, remove the mark when fixed):
1. `_fit`: `a.lines` are never cut. With a very long line (6,000 chars) and no cuttable rows left, it returns the oversized text, so a TextDisplay of 6,046 characters (limit 3,800; Discord rejects it). The fixed-text path in `answer_view` also sends `"\n".join(a.lines)[:TEXT_MAX]` after a TEXT_MAX-long text, so the total can exceed 4,000. Bot-built lines are short today, so low severity; cap each line (or the lines block) in `_fit`. Test: test_overlong_lines_stay_within_budget.
2. `answer_view` adds one TextDisplay per group with no cap: 59 groups raises ValueError (discord.py's 40-child limit) instead of cutting. The builder makes at most 3 groups today, so low severity; merge or cut groups in `_fit`. Test: test_many_groups_stay_within_component_limit.

Checked and fine: escaping never splits, row and note cuts hold, select labels/descriptions capped, custom ids under 100 even with huge ids, quota math and button sets right, the confirm warning survives a long list (25 rows).
Not tested: the fixed-text path total when text itself is near TEXT_MAX plus lines (covered by gap 1); the length of a very long `seerr_name` beyond the 80-character cut (cut verified via the escaped-name case only).

### T9 re-check (main session, after review and tester findings)

Fixes (render.py rewritten): header-level lines (new title, target not found, Seerr down, not personalised) drawn under the target line before the label and the groups; "+N more" right after the dropped/unchecked counts, then link/request lines, then the quota; `confirm_view` with no quota shows QUOTA_DOWN and Cancel only; `safe()` breaks every `scheme://` so outside text never links; over-quota rows say what's left ("6 seasons, 3 left this week"); the target's over reason in the header; the budget removes the least relevant row (relevance order, never the target); unknown outcomes read "couldn't confirm"; an empty answer gets NOTHING; group names cut; `today` required; empty Seerr name → "your Seerr account"; per-row source labels only for recommend answers; the select follows screen order and offers only drawn titles. Tester's two strict xfails fixed (lines clipped to their budgets; at most 8 groups): marks removed. Tests that pinned the old behaviour updated; the review's missing tests added.

`uv run pytest -q`: **2818 passed, 1 xfailed** (242 s).

T9 re-check fixes (NOTHING only for suggestion answers; every "://" broken; clip edge; count lines by their texts): render tests 85 passed.


## T10 (bot wiring, waiting and the command): first pass, 2026-12-03

Task: T10    Date: 2026-12-03    Result: PASS (no source bugs found)
Suite: 2878 passed, 1 xfailed (command: uv run pytest -q, 249 s). The xfail was already in the suite.

The named T10 tests already existed and pass. Added 24 test cases to tests/test_ask_bot.py and 4 to tests/test_seerr_ask.py:
- test_dm_ack_edited_for_every_refusal_kind: not_member, not_allowed, limited (time) and limited (daily): one message, ack first, edited once into the refusal, right outcome row.
- test_capped_answer_shown_not_started_no_model: model_calls_per_day=2; the second model question is `capped`, 0 calls, nothing reserved, no title set, CAPPED text edited into the ack, no model request.
- test_router_lookup_reserves_model_calls_and_caps: a status question with the model on reserves, then settles to 0 reserved; with no model it reserves nothing.
- test_concurrency_semaphore_limiting model questions (test_concurrency_semaphore_limits_model_questions): 5 at once, concurrency 2, observed maximum 2 in the worker; test_semaphore_not_taken_without_model: a no-model question (help) isn't held while the model stage is full.
- test_slash_retry_stays_slash_and_ephemeral (retry keeps via=slash, retry_of set, no membership check, the click edits the message); test_dm_retry_checks_membership_again; test_retry_with_pruned_text_is_expired; test_wrong_stays_open_seven_days_but_not_longer; test_select_confirm_cancel_are_stubbed_private (T11 stubs answer privately).
- test_logs_carry_no_question_text: handler failure logs carry neither the question nor the Discord id.
- Membership: test_membership_error_fails_closed_and_is_cached; test_membership_error_dm_gets_not_member_line; test_build_ask_membership_not_ready_notfound_and_other_errors (client not ready, member, NotFound, HTTPException 500: all fail closed except a real member); test_build_ask_membership_uses_fetch_guild_when_not_cached.
- build_ask: test_build_ask_wires_no_retry_seerr_and_handlers (People uses the SeerrAsk's users_list; handlers ask_dm, ask_slash, ak set; semaphore size = ask.concurrency); test_build_ask_warm_pass_gives_up_then_retries (3 failures then gives up, next pass tries again, success marks the snapshot warmed, next pass fetches nothing).
- custom_id templates: test_custom_id_templates_match_render_ids (every id from answer, retry, wrong, text, confirm views, with 19-digit ids, is owned by exactly one of AskSelect/AskButton and rest == the id after "ak:"); test_custom_id_templates_reject_foreign_and_malformed; test_dispatch_routes_ak_and_stays_private_without_handler.
- tests/test_seerr_ask.py: users_list paging (take=100, skip 0/100/200, 230 users), only id/plexId/displayName/plexUsername/username kept (emails, avatar dropped), no X-Api-User header; empty page with a larger total stops; non-dict body and junk rows tolerated; 401/403/500/503 raise ApiError with status and no body or key in the message; connection errors hide details.

Source bugs: none found.
Notes for the reviewer (design observations, not failures):
- A router status/request question takes the model semaphore whenever the model is on (it may fall through to the model), so with concurrency 1 an exact "is X on Plex?" waits behind a slow model question. This follows the T6/T8 carry (reserve for router lookups too) but means the no-model fast path only applies to help, my-requests and the like. Deliberate; mentioned in case the owner expects lookups to be instant.
- Not tested: a real gateway `on_message` end to end (tested through ConsoleBot.on_message with fakes); the preselect path and Select/Confirm/Cancel (T11 stubs; only their private "unavailable" reply is pinned).

### T10 re-check (main session, after review findings)

Fixes (service.py rewritten): a capped question is finished like any other (`finish_question` accepts `capped`, keeping `error = 'capped'`), so its lookup answer is saved, expires and can be requested; the concurrency slots moved into `AskModel` around each model call (a lookup never waits behind model questions; `threading.BoundedSemaphore`); Wrong? defers first, then writes with a 1 s busy wait and says when it couldn't save; `question()` never raises after the ack (DB busy at claim or finish → FAILED edited into the ack, Try again once a row exists); a failed compare-and-set edits NO_MODEL; the answer timeout allows Seerr's 3 s grace; controls expire `answer_minutes` after the answer; Try again checks expiry, keeps the DM message reference and a limited retry keeps its button; viewer names read off the event loop (refreshed in the warm pass, which skips TMDB while switched off); `users_list` raises on short/odd/repeated lists; only default/reply DMs are questions; `ask.kind` records the question kind, not the answer shape. Tester tests that pinned the old behaviour updated (incl. the T1 store test: capped is now finishable); the review's missing tests added.

`uv run pytest -q`: **2890 passed, 1 xfailed** (249 s).

T10 second re-check fixes (Try again after a failed finish; slash retry keeps NULL ids): full suite **2892 passed, 1 xfailed** (254 s).


## T11 (request flow): first pass, 2026-12-03

Task: T11    Date: 2026-12-03    Result: FAIL on 2 source bugs, both low severity (pinned as strict xfails; nothing else found)
Suite: 2946 passed, 5 xfailed (command: uv run pytest -q, 253 s). 4 of the 5 xfails are new (3 parametrized from one bug, 1 from the other); the fifth was already in the suite.

The 20 named T11 tests existed and pass. Added 37 cases to tests/test_ask_requests.py:
- Concurrency: two threads confirming the same confirm (one POST, one row, one "already confirmed"); confirm racing cancel (exactly one wins).
- Mixed movie and show in one confirm (movie body has no `seasons`, show sends `[1, 2, 3]`, `is4k` false); season count rising between select and confirm (fresh list sent and stored; if the fresh cost exceeds the quota nothing is filed); partly available show sends only the missing seasons.
- Select edge cases: empty list; 26 values with forged extras; non-string, huge, empty, "m", "m-1", whitespace values; `data` None; unlinked asker; flagged asker; `not_me` opt-out asker (no confirm row, nothing sent).
- Switches: requests off between select and confirm (refused, the confirm stays open and files once if turned back on); requests off blocks select; the whole bot off refuses confirm.
- Link: re-linked asker (different plex id) at confirm refused; Seerr user gone at confirm files nothing.
- Seerr outcomes: 201 with wrong requester and with no requester (failed/wrong_user, owner told, never "on its way", no "try again"); 409 and 202 as skipped with the right reason and no body text in the result; 403 reason mapping (series quota, permission, other); one title's timeout doesn't stop the next title; status unreadable at confirm files nothing.
- Audit and DB: DB busy after the POST (reply still says "Requested", one POST, row finished by `flush()` afterwards); replayed `finish_request` can't overwrite a reconciled outcome (store guard); logs carry no body, key or Discord id.
- Preselect: slash question gets a private confirm; DM preselect never files and leaves the confirm open; flagged asker gets no confirm.

Source bugs (not fixed; strict xfails in tests/test_ask_requests.py):
1. `_picks` (src/recommender/ask/service.py:48-55) tests values with `str.isdigit()`. Full-width digits ("m９００１") pass and `int()` reads them as 9001, so a non-canonical value is accepted as a title. Superscripts ("m²", "m9²") pass `isdigit()` and `int()` raises ValueError, which escapes `_picks` and leaves the click without a reply (the interaction was already deferred, so the asker sees "thinking" until Discord times out). Discord's own select can't send these values, so this is a forged-payload case only. Fix: `v[1:].isascii() and v[1:].isdigit()`, or a regex `[mt][0-9]{1,18}`. Tests: `test_select_unicode_digits_are_not_a_valid_title_value[...]` (3 cases).
2. `_confirm_view` passes the undeduplicated picks to `_rows` (service.py:_confirm_view/_rows). `open_confirm` dedupes, but the confirm message lists each duplicate and the over-quota check counts it each time (26 copies of one movie: "21 movies more than you have left", no Confirm button). Filing itself is safe (one POST, one row, tested). Discord can't send duplicate option values, so also forged-only. Fix: `picks = list(dict.fromkeys(picks))` at the top. Test: `test_select_26_copies_of_one_value_listed_once`.

Design notes (not failures):
- `take_confirm` burns the confirm before the link, quota and status re-checks, so a "quota no longer covers" or "Seerr down" at confirm leaves the confirm `confirmed` with no requests; the asker must select again (message says "Ask again to choose" for quota, but SEERR_DOWN/QUOTA_DOWN texts don't say so). Matches plan §2.6 order; mentioned only for the message wording.
- `seerr_problem` is a stub until T12 (tests replace it and check it is called with user_unusable / wrong_user).
- A POST that goes out while the outcome write is busy is queued; the row stays `filing` until the queue flushes. Tested to finish correctly; a process restart in that window would leave a `filing` row for T12's reconcile.

Not tested: `permission`/`blocked` 403 reasons beyond the three mapped phrases (blocklist text depends on Seerr's wording); a real Discord 25-option select limit (T9 covers the option cap).

### T11 re-check (main session, after review and tester findings)

Fixes: at Confirm a show is filed with only the seasons both confirmed and still requestable (never a season that aired or was freed after the confirm step showed its count), and the quota check uses that list; `_picks` takes ASCII digits only and drops duplicates (tester's two strict xfails, marks removed); a failure in the straight-to-confirm step keeps the answer; Cancel defers before its write; a blocked title at Confirm reads "blocked in Seerr" and an unknown status "couldn't check it" (not "already on Plex"); a lost outcome write is logged as an error (a queued one as a warning), and T12 reconciles old `filing` rows (carried); the select refuses a relinked asker without naming the other account; in DMs the confirm and results are messages, in `/ask` ephemeral; Seerr/quota unreadable at Confirm says to select again. `test_typed_user_never_used` made non-vacuous (an injected parse names user 1; one POST as user 12). The season test now asserts the fix; the review's missing tests added.

`uv run pytest -q`: **2957 passed, 1 xfailed** (246 s).

T11 second re-check fix (a retried DM confirm is a message): full suite **2958 passed, 1 xfailed** (256 s).


## T12 (alerts, follow-up reconcile, pruning) - tester first pass, 2026-12-04

Result: PASS, with one source bug (strict xfail).
Suite: 2994 passed, 2 xfailed (command: uv run pytest -q, 260 s). One xfail is T12's new one, the other was already in the suite.

Existing T12 tests in tests/test_ask_followup.py (outage no sticky, attach failure sticky clear/24 h, model down, no ids, prune daily, reconcile, 120 days, loop age) all pass. Added to tests/test_ask_followup.py:
- test_sticky_held_24h_from_the_last_failure: a later failure moves the 24 h clock; clears exactly 24 h after the last.
- test_several_failures_in_one_confirm_make_one_condition: five marks, one kv row, one problem line.
- test_two_titles_failing_in_one_confirm_one_problem_line: through the service, two titles both 401, two audit rows, one sticky, one line.
- test_corrupt_sticky_value_does_not_break_healthz (7 values): not json, list, null, string, `{"at": null}`, `{}` pass; `{"at": "soon"}` is the xfail (bug 1).
- test_sticky_text_has_no_reason_or_ids.
- test_reconcile_status_mapping (statuses 1, 2, 3, 4, 5, None): 2/5 filed_approved, 3 refused/"refused", others filed_pending; request id stored.
- test_same_tmdb_different_media_type_not_matched: a tv request with the same tmdb id doesn't match a movie row; after 24 h the row fails.
- test_reconcile_with_db_busy_leaves_rows_and_next_pass_finishes and test_reconcile_busy_read_connection_second_writer (real lock from a second connection): row stays `unknown`, a later pass finishes it.
- test_reconcile_several_seerr_users_each_read_once_and_not_crossed: one read per Seerr user; user 12's request doesn't satisfy user 13's row.
- test_one_users_seerr_read_failing_does_not_block_other_users.
- test_reconcile_ignores_other_outcomes; test_malformed_seerr_request_id_is_stored_as_null.

Source bugs (not fixed):
1. src/recommender/console/health.py:130 (`Health.check`): `float(ask.get("at") or 0)` is unguarded. A sticky whose `at` is a non-numeric string raises ValueError out of /healthz. `_kv` already tolerates non-dict and invalid JSON, so only this shape slips through. Unlikely in practice (only our code writes the key). Fix: guard the conversion. Test: `test_corrupt_sticky_value_does_not_break_healthz[{"at": "soon"}]` (strict xfail; remove the mark after the fix).

Notes (not failures):
- `reconcile` lets a busy `write_now` (5 s) raise out of the pass, leaving later rows for the next pass (6 h); the supervisor records a failed pass.
- The reconcile reads only the newest 50 requests per user (`take=50`); a row whose request is older than that would be marked failed after 24 h though it exists. Unlikely; not tested.
- The sticky is cleared only by a successful filing; otherwise it ends after the 24 h hold (by design).

### T12 re-check (main session, after review and tester findings)

Fixes: reconcile matches only a request created at or after the attempt (2 min skew), covering the seasons sent, and not already recorded on another row (so an old request for the same title never marks a lost attempt as filed); Seerr status 4 → `failed`/`seerr_failed`, 5 → approved; `user_requests` returns `created_at` and raises on a changed shape (never "no requests"); the /healthz condition keeps the affected Seerr users in kv (never in the text) and clears only when each has filed again and the last failure is 15+ min old (the 60 s heartbeat sees the 503), else 24 h after the last failure (plan §2.9 updated); the clear is queued in order with the mark; sticky writes never raise into the confirm; a corrupt sticky time doesn't break /healthz (tester's strict xfail, mark removed); main.py docstring. Tests: fake Seerr requests carry `created_at`; the review's missing tests added (older request never matches, TV seasons coverage, each id once, changed shape raises, another user's or a too-early success doesn't clear, permission + success in one confirm still alerts, POST timeout/504 no sticky, busy write raises vs Seerr down doesn't).

`uv run pytest -q`: **3004 passed, 1 xfailed** (264 s).

T12 re-check fixes (stall on missing Seerr dates; naive dates as UTC; literal date asserts): full suite **3007 passed, 1 xfailed** (258 s).


## T13 (console page /ask) -- tester first pass, 2026-12-04

Result: FAIL (3 tests fail, all caused by source/test drift while the main session was editing src during the run; no new bug in the code paths I added tests for)
Suite: 3043 passed, 3 failed, 1 xfailed (uv run pytest -q, 257 s). Run against the tree as of ~01:30, after the views_ask.py / ask.html / answer.py / service.py edits that landed during my run (an earlier full run caught a mid-edit tree and is discarded).

Tests added to tests/test_web_ask.py (all pass):
- test_html_escapes_question_and_names, test_html_escapes_title_and_friendly_name: question text, Discord name, dropped names, unknown reason, title and Plex friendly name containing script/markup render escaped (A9.2).
- test_filters_kept_in_paging_links (parses hrefs, order and &amp; independent): older/newer links for questions and requests keep all four filters and the other table's page.
- test_filter_forms_keep_other_filter_selected, test_unknown_filter_outcome_is_ignored, test_empty_filter_message.
- test_empty_database: 200, "No questions." / "No requests.", 8 empty weeks, no K2/K4/times, high page numbers fine.
- test_weeks_across_dst_change: 1 Nov 2026 fall back and 8 Mar spring forward; eight distinct Monday labels; Sunday 23:30 and Monday 00:10 land in different weeks.
- test_question_whose_plex_user_has_no_display_name: "Plex viewer 777", link works.
- test_request_with_unknown_ask_row_still_renders (LEFT JOIN, ask row gone).
- test_every_request_outcome_and_reason_labelled: every REQUEST_OUTCOMES x REASON combination maps to fixed words, none left as a raw code; every outcome filter selects and shows its label.
- test_carried_reason_labels_required_by_t12 (the seven T12 reasons), test_null_reason_renders_blank_and_unknown_outcome_falls_back.
- test_owner_excluded_from_not_you (owner set, both ids, empty set, owner-only week).
- test_capped_counted_from_error_while_outcome_answered; test_capped_filter_matches_error_and_outcome (carried from T10).
- test_rows_still_unknown_counted_after_a_day, test_abandoned_over_120_days_noted (carried from T12).
- test_weekly_requests_by_outcome_use_labels.
- test_page_with_ask_disabled_still_renders_history, test_page_with_ask_disabled_config (enabled/requests_enabled false: page still 200).
- test_nav_link_present_on_other_pages; test_head_allowed_post_rejected (POST /ask never served: 403 from the origin guard or 404/405).

Failures (existing tests, not changed by me):
- tests/test_web_ask.py::test_weekly_numbers_k2_k4_k6_k7: k2 is now 68.4 (the test expects 67.6). views_ask.weekly now counts resolved/dropped over all rows, not only model_calls rows (comment at views_ask.py:~88 says the model's own titles only). The test's expectation (23 of 34, the capped row excluded) is from the old rule; the K4 line also changed (denominator = answers with kind in list/recommend/status/request; the test's fixture rows are kind 'list', check it still gives 3 of 12). Either the test is stale or the source change is wrong; the main session decides.
- tests/test_web_ask.py::test_rendered_html_fields: the question link is now `href="/ask#q1"` (link() with filters kept), the test expects `href="#q1"`. Test is stale.
- tests/test_ask_bot.py::test_answer_saved_with_titles_and_finished: `a["resolved"]` is None, test expects 1 (the diff touches src/recommender/ask/answer.py and service.py, uncommitted, outside T13's file list). Likely a regression from that edit, or the test needs the new meaning of resolved for status answers.

Source observations (not fixed):
- None of the added tests exposed a defect in views_ask.py or ask.html: escaping is by Jinja autoescape, DST weeks are right, empty DB and missing display names are handled.
- Minor: views_ask.py `q_page` is computed with one COUNT query per request row (up to 50 per page); fine at this size.
- Minor: the filter forms (GET) carry only their own table's filters as hidden fields for person; the other table's filters and pages are dropped when you press Filter (the links keep them). Cosmetic.

Untested: K8 (deferred by owner); the CSS (static/console.css is in T13's file list but nothing to assert).

### T13 re-check (main session, after review and tester findings)

Fixes: `ask.resolved` now holds the model's own titles that matched TMDB (`Answer.model_resolved`, before dedup and filters; NULL when no model titles), so K2 compares like with like (collection parts, the target and history fills no longer count; the T8 carry note updated); K4's denominator is answers that show Wrong? (list, recommend, status, request), compared on the raw ratio; capped counted and filtered as `error = 'capped' OR outcome = 'capped'`; a request's question link goes to the page that holds it; every link and form keeps the other section's filters (`link()`), and askers link to the person filter; weekly rows `ORDER BY id`; the stalled line links to the unknown requests and says which are over 120 days and no longer checked; years shown on old rows. Stale tests updated (K2 now over model titles; links with their page; `resolved` NULL for a lookup); the review's missing tests added.

`uv run pytest -q`: **3053 passed, 1 xfailed** (261 s).

T13 second re-check fixes (no-button answers stored under their answer kind; the stalled filter): full suite **3055 passed, 1 xfailed** (263 s).


## T16 first pass (tester, 2026-12-04)

Task: T16    Date: 2026-12-04    Result: FAIL
Suite: 3082 passed, 1 failed, 1 xfailed  (command: uv run pytest -q, 255 s)

New tests in tests/test_ask_share.py (20 added to the 8 already there):
- test_shared_copy_of_a_lookup_answer: lookup copy has title and question, no links, no quota (A2.2b).
- test_each_stored_status_reads_in_the_copy (8 params: pending, approved, blocked, partial, available, not_here, None, unknown code) and test_target_line_status_in_copy (A4.3, "Not here" gone).
- test_markup_and_mentions_escaped_in_question_name_titles_notes: user mentions, role, everyone/here, markdown, links in question, display name, title and note.
- test_long_share_stays_within_discord_limits (90 long rows, huge name and question: each TextDisplay <= 3800, total <= 4000), test_long_question_and_name_are_cut, test_empty_or_all_hidden_rows_do_not_crash.
- test_retried_slash_answer_offers_share_and_shares.
- test_share_on_a_dm_row_is_refused (no kv mark left), test_share_without_a_channel_is_refused.
- test_share_when_the_db_is_busy_posts_nothing_and_a_retry_works (kv mark busy: private "Couldn't share", nothing posted, retry works).
- test_two_concurrent_share_clicks_post_once (3 clicks via asyncio.gather: one post, one "Shared.", two "already shared").
- Already present and passing: recommend copy with private parts absent, history/hidden rows, once/other user/expired, can't post, feature off, button routing.

Failures:
- tests/test_ask_share.py::test_busy_db_while_undoing_the_mark_still_tells_the_asker: sqlite3.OperationalError "database is locked" escapes AskService._share. Cause (source bug): src/recommender/ask/service.py ~line 303-306, the `except Exception` branch for a failed post calls `store.write_now(DELETE FROM kv ...)` unguarded. If the DB is busy right then, the exception propagates out of on_component: the deferred ("thinking") click never gets a reply, and the mark stays, so the asker can't share again ("already shared") although nothing was posted. Fix: wrap the undo in try/except (log it) and still send "I can't post in this channel."; decide whether a stuck mark is acceptable.

Source observations (not fixed):
- A failed-post undo that is itself busy leaves a mark with nothing posted (same root cause as above).
- Retried answers: share works on the new ask row (checked); the old row can still be shared as well, one share per row, not per question. Probably fine.
- No other defects found: escaping holds (mentions get a zero-width space, `[x](` is escaped, `://` broken), long shares fit Discord's limits, concurrent clicks are atomic (the mark is one write transaction).

Untested: a real second SQLite connection holding the lock (busy simulated by raising OperationalError from write_now, as other ask tests do); the live Discord allowed_mentions setting (client config, not reachable from tests).

### T16 re-check (main session, after review and tester findings)

Fixes: the share button needs a row that the copy will show (not only history rows); the click re-checks the stored kind (a forged share on "my requests" is refused); a missing Send Messages permission is caught before any write; only `Forbidden` reads "can't post here", other HTTP errors "try again" (both undo the mark), an unknown outcome keeps the mark (it may have posted); the undo is guarded (tester's failing test, now passing); a "Statuses as of HH:MM (Chicago)" footer; no notes on shared recommendations; the copy's model rows in release order for lists; share marks pruned with their question; the replies in texts.py; README notes the bot's channel permissions. My edit also dropped the Wrong? handler (three bot tests caught it): restored. The review's missing tests added.

`uv run pytest -q`: **3092 passed, 1 xfailed** (255 s).

T16 final: an unknown send outcome reads "it may have been posted"; share and bot tests pass.

---

Task: T17    Date: 2026-12-04    Result: FAIL (one low-severity source bug, NaN popularity)
Suite: 3110 passed, 1 failed, 1 xfailed  (command: uv run pytest -q, 255 s)

New tests in tests/test_ask_resolve.py (the two the task shipped with, plus these):
- test_exact_matches_bad_popularity_never_outranks_a_real_one (params: missing, None, "450", "high", True, False, -5.0, -1): a real popularity always beats a bad one; nothing lost or duplicated.
- test_exact_matches_all_bad_popularity_is_release_order (missing, None, string, bool): falls back to release order.
- test_exact_matches_negative_popularity_*: negative ranks below zero and below real values.
- test_exact_matches_popularity_ties_break_by_release_then_id (undated last, top 5 cut, total 6).
- test_exact_matches_media_type_filter_ranks_within_the_type (movie, tv, both).
- test_exact_matches_same_id_in_movie_and_tv_kept_apart.
- test_exact_matches_nan_or_inf_popularity_does_not_scramble_the_ranking: FAILS (below).
New in tests/test_ask_answer.py:
- test_lookup_severance_popular_show_first_and_counts_the_rest: "is Severance on Plex?" through build_answer: show first, then films by popularity, "3 more titles have that name" line, no preselect.

Failures:
- tests/test_ask_resolve.py::test_exact_matches_nan_or_inf_popularity_does_not_scramble_the_ranking: got [1, 2, 3, ...] instead of [5, 4, 2, 1, 3].

Source bug (not fixed): src/recommender/ask/resolve.py exact_matches (~line 215) accepts float("nan") as a popularity (isinstance float passes). NaN breaks tuple comparison in sorted(), so the order becomes arbitrary and the popular rows can be cut. Fix: treat non-finite (math.isfinite) and negative values as 0.0. Severity low: real TMDB JSON cannot carry NaN (Python's json.loads would accept a literal NaN; a proxy or fake could send it). Negative values already sort last but are not clamped to 0 (a -5 ranks below a 0; harmless). If the owner judges NaN unreachable, delete that one test rather than the fix; I did not weaken it.

Untested: NaN through the full HTTP path (httpx refuses to serialise NaN in the fake, so that test patches Resolver._search).

### T17 re-check (main session)

Fixes: non-finite popularity (NaN, inf) counts as none (`math.isfinite`), so the order can't become arbitrary (the tester's failing test; its expectation now treats inf as none too); plan §2.4.1 says lookups rank by popularity; the Severance test decouples popularity from the year (rules out "newest first").

T17 final: full suite **3111 passed, 1 xfailed**.

## T18-T20    Date: 2026-12-04    Result: PASS
Suite: 3150 passed, 1 xfailed (command: uv run pytest -q, 4m15s). The three task files alone: 39 passed.

New tests
- tests/test_ask_announce.py: thread channel posted and pinned; 2000 characters posts and 2001 refused (exit 2, length reported); whitespace-only is empty; non-numeric channel refused; token never in stdout/stderr on 403 channel, 404, 403 on send, pin refused, a refused post, a dry run, and the over-length path; send 403 reports "403".
- tests/test_ask_dm_hint.py: first-contact DM order (intro, prompt, hint last, once); re-render after an answer (no duplicate, mark kept); hint mark queued when the DB is busy after a delivered DM and written on flush (DM still counted, no loss); two DMs to the same person in one pass (hint on exactly one, single mark); opted-out person gets no DM and no mark.
- tests/test_ask_loading.py: no duplicates after normalizing case and punctuation; every line at most 45 characters, ends with an ellipsis (no double), no stray whitespace; ACK constant is a list member.

Source bugs: none found.
Observations (not failures, owner/reviewer to judge)
- feedback/dm.py:367 (the Content built when re-rendering after an answer) leaves `ask_hint` False, so the hint line disappears from the DM once the person taps an answer, while the kv mark stays. They have seen it once, but it vanishes from the message. If it should persist, the re-render needs the hint (test_rerender_after_an_answer only asserts at most one copy).
- The hint is decided per DM before the mark is written (dm.py:240 vs 277). Two DMs to one person are handled in the existing flow so that only one hint appeared in my test, but a second DM decided before the first mark lands would duplicate it. The queued-mark case (DB busy) also means the next pass can show a second hint until the queue flushes. Low risk.
- Untested: live Discord behavior (thread pin permissions); only fakes were used.

T18-T20 fixes (review minors; wait line dropped per owner): full suite **3155 passed, 1 xfailed**.


## T21-T22    Date: 2026-12-04    Result: PASS
Suite: 3190 passed, 1 xfailed (command: uv run pytest -q)

New tests (tester pass; tests/test_ask_inplace.py, tests/test_ask_log.py only)
- test_ask_inplace.py::test_wrong_with_a_busy_db_gets_its_own_message_and_no_edit: busy DB on Wrong? gives a private "try again" follow-up, no edit, flag unset, button stays enabled, no raw error text.
- ::test_share_from_a_dm_answer_is_refused_with_its_own_message: Share on a DM answer is refused with SHARE_NO_CHANNEL, no defer, no edit, nothing posted.
- ::test_requests_off_at_confirm_is_a_private_message_not_an_edit: REQUESTS_OFF at Confirm is answered privately, no edit, no follow-up.
- ::test_expired_click_is_answered_privately_without_edit: expired click gets EXPIRED privately, no edit, nothing shared.
- ::test_cancel_edit_failure_falls_back_to_a_followup: failed Cancel edit sends the cancel note as a follow-up.
- test_ask_log.py::test_question_with_null_text_still_logs_a_line: NULL question (pruned after 30 days) still logs a line, no quote line.
- ::test_unknown_request_outcome_is_posted: `unknown` request outcome is posted.
- ::test_interleaved_rows_post_in_id_order_per_table: interleaved question/request rows post in id order per table; both cursors reach the last ids.
- ::test_fetch_channel_failure_does_not_advance_cursors: get_channel None plus fetch_channel raising leaves both cursors unchanged; the next good pass posts the rows.
- ::test_no_discord_id_even_without_a_discord_name: NULL discord_name shows "someone"; the Discord id is not in the text or kwargs (question, DM and request entries).

Source bugs: none found.
Observations (not failures)
- asklog.py:133 `_channel()`: when fetch_channel raises, post_pass raises (uncaught) instead of logging and returning 0. Cursors stay put, so nothing is lost, and the supervisor loop is expected to catch it (not checked). prune_pass has the same exposure. A try/except with a warning log would be tidier.
- Untested: live Discord behavior (real LayoutView.from_message round-trip, real edit_original_response on component messages); tests use a patched from_message and fakes.

T21–T22 after review fixes (memory cursors, capped held, log channel validated, prune limited to log lines, send failures raise + ask_log loop age, URLs broken, real from_message round trip): full suite **3199 passed, 1 xfailed**.

T21–T22 final: **3201 passed, 1 xfailed**.


## T23 feedback lines    Date: 2026-12-04    Result: FAIL (1 source bug)
Suite: 3214 passed, 1 failed, 1 xfailed (command: uv run pytest -q)

New tests (tests/test_ask_log.py, bottom; the six earlier T23 tests are unchanged)
- test_float_timestamp_round_trips_through_kv: 1800000000.123456 survives _fstr/_fcur and kv; no repeat; same-instant next id posts.
- test_burst_larger_than_max_messages_catches_up_without_loss_or_duplication: 60 questions + 60 requests + 60 answers, long text, over several passes; <=5 messages per pass, each <=2000 chars, every id exactly once per table, cursors at the top.
- test_busy_db_on_cursor_save_does_not_repost_feedback: failing write_now, memory cursor holds, no repost; a quiet pass later catches kv up.
- test_restart_resumes_from_saved_feedback_cursor: new AskLog resumes from the kv f cursor, no repost, new answer posts.
- test_reclicking_the_same_answer_via_save_answer: FAILS (see below).
- test_changed_answer_via_save_answer_is_one_changed_line: real upsert with a different answer gives exactly one "changed to" line.
- test_unlinked_viewer_missing_title_and_no_discord_id: NULL plex id and unknown plex id show "anonymous (not linked)"; missing title falls back to "<type> tmdb N"; no Discord id in text or kwargs.
- test_ask_disabled_posts_nothing_and_writes_no_cursor: ask.enabled false posts nothing, no f cursor written.

Failures
- tests/test_ask_log.py::test_reclicking_the_same_answer_via_save_answer: the real `save_answer` (feedback/store.py:260-266) upserts `updated_at = excluded.updated_at` even when the answer is identical, so a re-click of the same button yields a second line "#f1 ... changed to **Loved it**", which is misleading (nothing changed). Cause: asklog.py:103 treats `updated_at > created_at` as "changed", and the source cannot tell a same-answer re-click apart. Fix options: in save_answer only bump updated_at when answer differs (`DO UPDATE ... WHERE answer != excluded.answer`; check other readers of updated_at first), or accept and drop the "changed to" wording for equal answers (needs the previous answer, which is not stored). The test is left failing on purpose; adjust it if the owner accepts the extra line.

Untested: live Discord behaviour (fakes only).

### T23 re-run after review fixes (main session, 2026-12-04)
`uv run pytest -q`: 3218 passed, 1 xfailed (4 min 17 s). tests/test_ask_log.py 44 passed. The `save_answer` unit test added after the reviewer's re-check (tests/test_feedback_store.py) passes on its own.


## T23b digest lines    Date: 2026-12-04    Result: PASS
Suite: 3227 passed, 1 xfailed (command: uv run pytest -q, 4 min 21 s). tests/test_ask_log.py 52 passed.

New tests (tests/test_ask_log.py, bottom; the existing digest test was already rewritten in the diff)
- test_digest_answer_labels[seen|want|not_for_me]: "Seen it" / "Want it" / "Not for me", "digest" source, viewer name, no "post-watch DM".
- test_digest_answer_changed_via_save_answer_one_line_identical_reclick_none: real save_answer; first click one plain line, identical re-click none, real change exactly one "changed to" line.
- test_mixed_dm_and_digest_answers_post_in_updated_at_id_order_without_loss: five mixed rows (one same-instant tie), exact (updated_at, id) order, each once, cursor at the top.
- test_first_pass_cursor_counts_digest_rows_no_backlog: newest row is a digest row; cursor lands on it, no backlog, new digest answer posts.
- test_upgrade_with_existing_cursors_does_not_backlog_old_digest_answers: q/r cursors saved, no f cursor, old digest answers skipped, new one posts.
- test_digest_unlinked_viewer_is_anonymous_and_no_discord_id: unlinked digest viewer shows "anonymous (not linked)", no Discord id in text or kwargs, allowed_mentions set.

Failures: none. Source bugs: none found.
