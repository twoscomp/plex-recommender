Task: T23    Date: 2026-11-30    Result: FAIL
Suite: 837/838  (command: uv run pytest -q)

New/changed tests (all in tests/test_web_picks.py; the builder's 8 tests plus tests/test_web_perf.py pass unchanged):
- test_titles_reasons_and_viewer_names_are_html_escaped: `<script>`/`<img>` in a title, reason and viewer name is escaped on /picks, /picks/{id} and /runs/{id}.
- test_why_page_renders_every_explain_key: the context is exactly KEYS with no blank values, and the template must reference every KEYS field (T14 note). FAILS, see below.
- test_why_page_for_dropped_and_ranked_candidates: why pages for a ranked and a dropped candidate return 200 with no "None"; an unknown media type returns 404.
- test_preview_run_is_not_live: a preview run is listed only under live=0, and its run and why pages say "Not live" (no "not added" text).
- test_filters_combine_with_live_zero: lane filters live=0 candidates; the status filter is ignored for non-live picks.
- test_500_row_cap_is_announced: PAGE+5 rows gives exactly PAGE rows, truncated=True, and the cap appears in the page.
- test_run_page_backfilled_run_with_gaps: lineage gaps are shown and escaped; unreadable lineage_gaps JSON does not 500.
- test_run_page_shows_digest_followup: the digest status and detail are shown.
- test_head_requests_work_and_posts_are_refused: HEAD never crashes (it returns 405: Starlette does not serve HEAD for GET routes, same as the other pages); POST to /picks and /runs/{id} returns 403/404/405.
- test_run_page_shows_only_the_settings_hash_prefix: 12 characters of the hash are shown, not 13.

Failures:
- tests/test_web_picks.py::test_why_page_renders_every_explain_key: the template never renders `other_lanes`, `main_genre` or `genres`
  (src/recommender/console/templates/picks_why.html). The fixture has real data for them (main_genre "Animation",
  genres [Animation, Comedy, Adventure]), so the page silently drops contract fields. This breaks the T14 note
  ("render explain.KEYS as is"). `lane`, `media_type`, `tmdb_id`, `rec_id` and `lineage` are shown elsewhere
  (library label, URLs, run page) and are exempted in the test. Fix: render those three fields, with the string
  gap message when they are strings, or drop them from the contract on purpose and update the test.

Untested criteria (and why):
- Mutation check (render run_input.config on the run page): not run. It needs a change to src/ or the templates, which I may not make. The
  no-raw-config test asserts on page text (the seeded allowlist ID and the words "allowlist"/"dm_allowlist"), so any
  rendering of the config would trip it. The reviewer or main session can confirm by hand.
- HEAD returns 405 rather than 200. Not treated as a bug (it matches the existing pages), only noted.

## Re-run after review fixes (main session)
Result: PASS. The why page now renders every KEYS value (genres, main genre, other lanes, the pick message, "year unknown", lineage, diversity penalty), checked on the HTML for an old pick and for a ranked title in two lanes. Also covered: a backfilled run lists an unreproduced added title; a title picked in two lanes shows as added once (the join includes the lane); a posted digest's message id isn't shown; an unknown title in a run is a 404 and out-of-range ids a 422; paging reaches every pick; previews are marked not live; the perf data includes 20 dry runs and previews (the not-live list exercised).
Suite: 843 passed, 2 warnings in 55.44s
