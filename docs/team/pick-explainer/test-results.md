Task: T4    Date: 2026-12-02    Result: PASS
Suite: 1416/1416 passed  (command: uv run pytest -q; includes tests/test_explain_facts.py from the working tree, which is T5 work in progress). tests/test_web_picks.py alone: 51 passed.

Existing build tests (kept unchanged): test_prev_next_matches_picks_list_order_live, test_prev_next_not_live, test_ends_have_one_link, test_position_label_run_library, test_runner_up_has_no_pager, test_picks_list_and_pager_share_one_order. The picks list's existing ordering tests still pass.

New tests (tests/test_web_picks.py):
- test_t4_live_pick_via_run_route_navigates_recommendation_rows — /runs/<run>/why/movie/3 for a live pick gives the same prev/next as /picks/<id>, and both links are /picks/ rows (E8.1).
- test_t4_pinned_candidate_in_dry_run — a pinned candidate sits among the picks ("2 of 3"); runner-up and displaced_by_pin rows never appear in the walk (E8.2).
- test_t4_single_pick_no_links_1_of_1 — no prev or next, label "Movies · run N · 1 of 1".
- test_t4_equal_scores_stable_by_id — equal scores order by recommendation id, ascending.
- test_t4_equal_pick_rank_not_live_stable_by_tmdb_id — equal pick_rank in a preview orders by tmdb_id.
- test_t4_titles_escaped_in_links — script/img/&/quote titles are escaped in the Previous/Next text.
- test_t4_live_run_without_candidate_rows — no candidate rows at all: page 200, pager works across all 5 rows.
- test_t4_previous_followed_back_returns_to_start — next then prev (and prev then next) return to the start; Next to the end then Previous to the start is the list reversed.
- test_t4_other_runs_do_not_leak_into_pager — a pick in another run is never linked; that run's own pick reads "1 of 1".

Mutation check: changed LIVE_ORDER's final key to "rec.id DESC" in views_picks.py. test_t4_equal_scores_stable_by_id failed (1 failed, 50 passed). The list and the pager share the constant, so the agreement tests correctly stay green; only the explicit order test catches it. Restored from a copy; sha1sum matched right after the restore.

Caveat: the main session edited src/recommender/console/views_picks.py (comment on aliases, a not-added live pick returns None, a "unknown title" fallback, a (lane, media_type, tmdb_id) key for not-live) while my run was in progress. The full-suite run (1416 passed) may therefore have covered either version of that file. The diff of the file against my pre-mutation copy shows only those edits. Re-run the suite after the fixes.

Failures: none. Two of my first-draft tests failed because of fixture errors (NULL score in a hand-built candidate row crashes the template's "%" format; walking from the first inserted row rather than the first listed row). Both were fixed in the tests.

Observation (source, not a T4 failure): a hand-built candidate row with a NULL score makes picks_why.html raise TypeError ("%s" format of None). Real runs always store scores, so it only matters for odd or pre-lineage candidate rows. Flag for the reviewer if it matters.

Untested criteria (and why):
- A preview-kind run separately from dry-run in the HTML: the pager test uses a preview run in the tie test; both go through NOT_LIVE_KINDS.
- A candidate pick whose lane differs from the run's other lanes with the same tmdb_id (the same title picked in two lanes): not tested; it depends on the new (lane, media_type, tmdb_id) key in the main session's edit.
- Visual layout of nav.pager (CSS): not testable here.
Re-run after review fixes (main session): PASS. The pager branches on the run kind (a live pick that wasn't added has none), title fallback, lane in the not-live key, unscored numbers guarded on the page; tests: pager stays in its run (live and not live), Previous is the exact reverse, bounded walks, a not-added pick, untitled neighbour and unscored runner-up.
