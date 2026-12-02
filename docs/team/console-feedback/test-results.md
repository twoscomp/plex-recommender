Task: T33    Date: 2026-12-01    Result: PASS (one minor finding, strict xfail)
Suite: 1325 passed, 1 xfailed  (command: uv run pytest -q; was 1277 passed before this pass; tests/test_web_rules.py alone: 63 passed, 1 xfailed)

New/changed tests (all in tests/test_web_rules.py; the builder's 12 are kept unchanged):
- test_tv_title_search_preview_save[block|seed_title]: a TV title through search, preview and save, with media_type "tv" (M3.4).
- test_seed_title_movie_save: the seed-title kind on a movie.
- test_pin_tv_lane_derived_then_saved: a TV pin with the lane derived. It ran and passed (not skipped).
- test_pin_save_lane_derived_when_form_lane_empty, test_pin_wrong_lane_refused_as_message: a pin saved with an empty lane gets the engine's lane. A wrong lane is a message.
- test_save_revalidates_after_another_save, test_save_revalidates_contradiction: the rule is saved by someone else between preview and save. Save shows "already saved" or "contradicts", writes no duplicate and returns no 500.
- test_save_refusals_are_messages, test_save_tmdb_down_saves_nothing: every refusal on save is a 200 message. A TMDB outage saves nothing and leaks no api_key.
- test_junk_form_fields_never_500 (15 payloads): empty, whitespace, negative, decimal, 400-digit, full-width digit, bad media_type or lane, 5000-char note and control characters. Both /rules/preview and /rules/save return 200 or 303.
- test_missing_kind_is_422_not_500.
- test_search_edge_cases, test_long_query_is_cut_before_tmdb, test_search_skips_malformed_results: no results, junk q (NUL, SQL, emoji, 5000 chars), media_type not movie/tv, unknown kind, and `done=<script>` is not reflected. q is cut to 100 chars and media_type falls back to movie before TMDB is called. Results with non-int ids are skipped.
- test_no_tmdb_client_is_a_message: no client gives a message on search and on a title preview.
- test_preview_lock_second_preview_gets_message: preview is monkeypatched to block on an Event and PREVIEW_WAIT_S to 0.05. The second preview gets "Another preview is running" and still shows Save. The first finishes. The lock is free afterwards.
- test_preview_failures_release_lock_and_show_message: LookupError and ApiError become "No preview: ..." messages with no secret, Save is still offered, and the lock is released.
- test_history_shows_removed_and_used_up: removed and used-up rules are in History, not in force, and can't be removed again (not_found). Removing twice gives not_found.
- test_remove_bounds_and_busy: ids 0, -1, abc and 2**63 give 422. A busy DB gives a notice with the rule untouched. A non-busy OperationalError is not hidden.
- test_busy_notice_text_shown.
- test_kids_rule_has_no_remove_form: the standing kids rule is shown. With no owner rules there is no remove form. With one rule there is exactly one.
- test_affected_runs_live_only: dry-run and preview run_rule rows, and an applied_no_change row on a live run, don't count. Only a live changed_outcome row shows. test_affected_runs_cap_and_plural: "7 live runs", with a cap of 5 links.
- test_every_post_needs_csrf_and_same_origin[preview|save|remove]: no token, a bad token, a foreign Origin and no Origin all give 403, and nothing is written. test_get_on_post_routes_is_405. test_forms_carry_csrf_tokens: each post form on /rules and on the preview page carries a token.
- test_xss_title_and_note_escaped: a script tag in the TMDB title, release_date, note and stored rows is escaped on search, preview, save and /rules.
- test_preview_prune_loop_registered: build() registers preview_prune every 86400 s. test_preview_prune_loop_runs_prune: running the pass calls prune_previews(db).
- test_previews_hidden_from_home_but_runs_remain: 8 preview runs are absent from the home page's run list. The live run is present. /runs/<preview id> still works. test_nav_links_rules.
- test_genre_preview_without_a_tmdb_client_is_not_a_500: strict xfail (minor finding below).

Mutation check: in src/recommender/console/web.py the home query `WHERE kind != 'preview'` was changed to `'zzz'`. test_previews_stay_off_the_home_page_and_explain_says_preview and test_previews_hidden_from_home_but_runs_remain failed (2 failed, 61 passed). Restored. `git diff src` is byte-identical to before and `git diff --stat src` still reads 5 files changed, 10 insertions, 3 deletions.

Failures: none.

Minor finding (strict xfail, flips to a failure when fixed):
- tests/test_web_rules.py::test_genre_preview_without_a_tmdb_client_is_not_a_500: with `app.state.tmdb` None, `POST /rules/preview` for a genre rule is a 500. views_rules.py:152 passes tmdb=None to `preview()`, and preview.py:220 passes it on to `run_cycle`, where profile.py:163 calls `.details` on None. console/main.py:55 and :66 always set the client, so only `create_app()` without `build()` reaches this. Fix: show the "TMDB isn't available" message in rules_preview when tmdb(request) is None, or catch it, as `rules_page` does.

Untested criteria (and why):
- A preview's peak RSS in the 384 MB console (T32 carry). It needs a copy of the dev DB and a memory measurement, not a unit test. Do it before T34.
- Real TMDB result shapes. The tests use the synthetic fixture transport and fakes only, never the network.
- A real race between two concurrent saves (the write_now BEGIN IMMEDIATE check). The two-tab case is covered sequentially.

## Re-run after review fixes (main session)
Result: PASS. Suite 1333/1333 (the tester's xfail removed: no TMDB client → a message). Fixed per the reviewer: the rules pages use their own fail-fast TMDB client (retries 0, 5 s); `_int` takes ASCII digits, at most 19; nothing is fetched from TMDB for a malformed or tampered form (normalise first); TMDB failures on preview and save logged by status; search answers cached a day at most (`Tmdb.search(max_age_s=)`); an audit log line per save and remove (id, kind); preview cycles log quietly; "Without the rule", equal columns, a scrollable rules table; the vacuous assertion dropped. T34 carries the preview RSS measurement.
