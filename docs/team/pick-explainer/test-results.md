Task: T11    Date: 2026-12-02    Result: PASS
Suite: 1974 passed, 1 xfailed / 1975  (command: uv run pytest -q)

Mutation check: changed the X1 window in `explanations_context` (`e.created_at <= ?` to `<= ? + 99999999`); `test_x1_counts_only_explanations_within_two_hours` failed; restored. `views_explain.py` sha256 identical before and after (0fa0d3fc...9b92a). (An earlier full run overlapped the mutation and showed 15 spurious failures; it was discarded and the suite re-run clean.)

New/changed tests (all in tests/test_web_explain.py, added after the existing T11 tests):
- test_flag_busy_database_error_fragment_nothing_saved — busy DB: error fragment, no flag row (fails safe, E6.1)
- test_flag_non_busy_operational_error_is_not_swallowed — other OperationalError is a 500, not reported as "busy", no detail leaked
- test_flag_dry_run_pick_fragment_uses_runs_base — flag on a dry-run pick returns a fragment with the /runs base, no /picks/
- test_two_flags_on_the_same_part_count_once — two flags: both stored, X2 counts the explanation once
- test_note_unicode_kept_and_whitespace_only_is_none, test_clean_note_unit — unicode kept, NBSP/whitespace-only is None, 500 characters not bytes
- test_explanations_page_no_runs_at_all, test_explanations_page_runs_without_picks_skipped — empty DB and picks-less runs: 200, no button, "0 of 0", no divide by zero
- test_explanations_page_phone_width — viewport meta, table in .scroll wrapper, nav link, no inline script/style
- test_x1_counts_only_explanations_within_two_hours — X1 (late, on time, before end), test_x1_ignores_withheld_and_dry_run
- test_x2_withheld_share_uses_attempts_in_28_day_window — X2 withheld share counts attempts only in the 28-day window
- test_write_missing_nothing_missing_shows_no_button, test_write_missing_button_hidden_when_limit_exhausted — no button when nothing is missing or the limit leaves 0; a stale POST queues 0
- test_about_switch_busy_database, test_about_switch_non_busy_error_not_swallowed — busy: redirect with done=busy, kv unchanged, About still on
- test_about_off_hides_stored_about_on_why_page — E5/X5 switch effect
- test_every_new_post_requires_csrf_and_origin — flag, about, write-missing: 403 with no token, forged token, or foreign Origin; nothing changed
- test_get_explanations_has_no_side_effects — GET writes/queues nothing; bad query 422; `done` text not reflected
- test_rewrite_failed_state_shown_but_not_over_a_current_ok_when_succeeded — T10 carried note: "rewrite got no answer" shown, then cleared by a good rewrite

Failures: none.

Observations (not failures, for the reviewer/owner):
- A busy-DB error on Flag swaps the whole #explanation section (hx-target outerHTML) for the error message, so the explanation text disappears until reload. Functional, but a worse experience than keeping the text. Source: views_explain.py `error()` used by `flag`.
- `POST /explanations/write-missing` has no busy handling (it only queues in memory, so there is nothing to fail today); noted in case `write_missing` starts to write.
- X1 counts `created_at <= finished_at + 2h` with no lower bound, so a text created before the run's end counts too; harmless.

Untested criteria (and why):
- Real-browser rendering of phone width: only markup/CSS assertions (no browser in the suite).
Re-run after review fixes (main session): PASS, 1985 passed + 1 xfail. Limit-refused rewrites say so (no dead button); X2 withheld = withheld / (ok + withheld), no-answers shown apart; follow-up lines computed live for every run, pre-launch runs marked; rewrite failures worded by side; X2b counts unknown_film too; a busy flag keeps text and form; no flag forms while polling; queued counts after the button; one shared missing selection; LIMIT after the picks filter; flags refused on parts not shown; recent flags with notes listed.
Final (main session, after PASS): two more tests (rewrite not saved wording; X2b with unknown_film).
