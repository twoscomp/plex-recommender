Task: T3    Date: 2026-12-02    Result: PASS
Suite: 1398/1398 passed  (command: uv run pytest -q; 1394 before the 4 added tests). tests/test_replay.py + tests/test_watch.py alone: 71 passed.

New/changed tests (tests/test_web_picks.py; existing T3 tests from the build were kept unchanged):
- test_t3_engine_row_beats_console_row_and_empty_vs_missing — console-only row used; engine row wins when both exist; {} row (engine or console) gives "doesn't know this title"; no row gives "isn't in the cache yet" (E1.x, E4.1).
- test_t3_tv_seasons_listed_year_languages — TV with number_of_seasons missing but seasons listed counts 3; specials-only gives none; movie with no release_date gives year None (release_dates list is NOT used; year_of reads release_date/first_air_date only); language known -> name, unknown code -> code, "" / None -> none.
- test_t3_script_overview_escaped_and_no_network_on_dry_run_and_rec_route — overview with <script>/<b> escaped on the run why page and on /picks/<rec_id>; app.state.tmdb raises on any call, so neither route fetches (G2).
- test_t3_dry_run_pick_uses_cache_only — a dry-run pick shows "Not live" plus the cached overview with app.state.tmdb = None; the missing-cache message after the cache is emptied.
Already covered by the build's tests: test_details_key_same_as_tmdb_details (Tmdb.details writes the key details_key gives; reads at any age), replay tests (cache_key unchanged: 71 passed with test_watch), test_watch ConsoleCacheView rules pass.

Mutation check: removed the console-row fallback in cached_details (clients/tmdb.py). 4 tests failed (test_no_overview_message_page_unaffected, test_runtime_or_seasons_and_language_name, test_t3_engine_row_beats_console_row_and_empty_vs_missing, test_t3_dry_run_pick_uses_cache_only). Restored; sha1sum of the file is identical to before the mutation.

Failures: none.

Untested criteria (and why):
- A movie's year from the release_dates list: the code doesn't do that (year is None without release_date). Tested as the current behaviour; if the spec wants the list used, that is a source change. Flag for the reviewer.
- Preview-kind pick separately from dry-run: same code path (NOT_LIVE_KINDS), only dry-run exercised.
- Genres from GENRE_NAMES for unknown ids falls back to str(id); not asserted.
Re-run after review fixes (main session): PASS, 1400/1400. The fresher cache row wins (fetched_at); the spec's 'No TMDB description stored for this title.'; xx = No language; a malformed stored body keeps the page; the muted line built without stray separators; the page tests guard every BaseClient request; a TV page shows '1 season'/'3 seasons' and the year.
