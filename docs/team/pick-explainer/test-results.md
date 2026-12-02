Task: T10    Date: 2026-12-02    Result: PASS
Suite: 1924/1925 passed + 1 xfail  (command: uv run pytest -q; the xfail is the existing one). Before my additions: 1908 + 1 xfail; 16 new cases (13 tests, one parametrized x4).

Peak RSS growth over 20 mocked generations (test_peak_rss_over_20_generations): 3.4 MB in the full-suite run (as given by the main session); 7.2 MB when the test runs alone in a fresh process (`-k rss -s`). Both are under the +15 MB target.

New/changed tests (all in tests/test_web_explain.py):
- test_fragment_writing_with_n_ahead: the second queued pick shows "(1 ahead)" and keeps polling (E3.x, "N ahead").
- test_fragment_slow_after_75s_keeps_no_poll: at 70 s still polling; at 76 s "Still writing", no hx-get or hx-post.
- test_fragment_limit_state: daily_limit=1; the second pick shows the limit text, no hx attributes, and a POST write makes no model call.
- test_fragment_skipped_preview: pruned preview pick: "can't be explained", no hx attributes, no model request.
- test_stale_row_with_job_running_shows_label_and_writing: stale label, "Written by home-ai" label, "Writing an explanation" and the old text together; no Rewrite button while a unit runs.
- test_try_again_on_no_answer_bypasses_the_hold: after a held model failure, POST write makes no new job or model call; POST again queues and writes (E5.x hold).
- test_withheld_rewrite_still_shows_previous_ok_text_and_label: a rewrite that came back withheld; page and fragment still show the earlier ok paragraph and label, with a button.
- test_mark_shown_busy_database_page_still_200: store.write_now raising "database is locked"; page and fragment 200 with the text, no first_shown_at written.
- test_htmx_attributes_are_valid_in_every_state: write-on-load, polling, no_answer and filled states: one id="explanation", every hx-get/hx-post tag has hx-swap="outerHTML", buttons target "#explanation", URLs under the pick's base, no script/style/onclick.
- test_page_with_about_off_is_complete: About off: why part, facts and Rewrite present, no About text.
- test_unrenderable_stored_row_shows_facts_not_500 (4 params: not JSON, {"x": 1}, list, null; then corrupt based_on): 200 on page and fragment, facts present, no why paragraph (except the finding below).
- test_runs_path_and_picks_path_agree: GET /explanation through /picks/{id} and /runs/... give the same HTML after normalising the base; the /runs POST write queues the unit.
- test_model_html_in_free_text_never_reaches_the_page_raw: a model that injects "<script>" into free text is withheld (nothing raw on the page); and a stored free segment / About text with tags is escaped by the template.

Mutation check: in views_explain.py mark_shown, replaced `if not is_busy(err):` with `if True:` (busy would now raise). test_mark_shown_busy_database_page_still_200 failed. Restored; sha256 f4dfbca1ed55...86495bc before and after, cmp identical.

Failures: none.

Findings (no failing test; for the reviewer):
- views_explain.py `_why_part`: a stored why_template that is a valid JSON object with none of the four fields (e.g. {"x": 1}) renders an empty `<p class="why"></p>`, plus the viewers line and a "Written by home-ai" label with no text, instead of falling back to facts only. No 500. Likely fix: return None when `render.render_why` yields no model segments. Pinned by the {"x": 1} case in test_unrenderable_stored_row_shows_facts_not_500 (update that assertion when fixed).
- When a rewrite comes back withheld, `why_row` is the earlier ok row, so e.state is not "withheld": the page shows the previous text with a Rewrite button but not the "withheld" message (the Try again button appears only for withheld/no_answer states). The rewrite result is silently invisible to the viewer. Check against E4.x/E5.3 whether a message is wanted; the test asserts only text, label and a button.

Untested criteria (and why):
- Real htmx behaviour in a browser (the swap, delay and polling run client-side); only the attributes in the HTML are checked.
- Non-busy sqlite errors in mark_shown propagate as 500 by design; not tested.
Re-run after review fixes (main session): PASS. One opening rule (service.opening) for the page and open_pick; our-side failures worded and never held; the area and fragments guarded (never a 500; error fragments swapped by htmx's responseHandling); 'From the viewing records' heading with spaced sentences; marks only when needed; drifted renders shown as older and replaced; ?t clamped; rewrite-withheld message + Try again; empty templates fall back to facts. Tests: year-of-data with the explainer and a hung worker (test_web_perf), limit state, hold expiry, G2 failure, rewrite flow, /runs again/rewrite, Chicago date, a two-sentence viewer line, tracemalloc memory: +2.6 MB traced over 20 generations (target 15 MB; first pass 3.4 MB RSS in-suite, 7.2 MB alone).
Re-run after the re-check (main session): PASS, 1939 passed + 1 xfail. Drift is the service's rule (_drifted in shown, _current, _batch_state); the view override removed; the year-of-data test requires 200 and the built area on every path; our-side wording; act() guarded.
