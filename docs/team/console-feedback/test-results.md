Task: T8    Date: 2026-11-30    Result: FAIL
Suite: 392 passed, 1 failed, 4 xfailed / 397  (command: uv run pytest -q). Before my additions: 371 passed.

Existing T8 tests cover all eight named tests, the claim (compare-and-set, cap re-count), revert plus upsert reuse, held link, kids in-memory check, drops, allowlist, disabled flag, Stop under held lock (whole or unsaved), TMDB down, wiring and health.

New tests in tests/test_dm.py (tester pass):
- test_quiet_hours_send_nothing_and_drop_nothing — quiet hours at service level; event stays new, goes out in the morning (M5.4)
- test_second_pass_after_success_sends_no_duplicate — no duplicate prompt
- test_kids_flag_set_between_decide_and_claim — claim refuses a kids=1 event
- test_expire_pass_without_client_still_marks_expired, test_expire_pass_edit_failure_still_marks_expired (M5.8)
- test_mark_sent_write_failing_after_send_leaves_sending_counted — DM sent, prompt stays `sending` (counted), no duplicate after the DB frees up
- test_answer_on_undeliverable_prompt_is_harmless, test_answer_window_boundary (open at exactly expires_at, closed at +1 s)
- test_first_contact_survives_an_undeliverable_earlier_prompt — undeliverable doesn't count as contact
- test_odd_custom_ids_never_crash[...] — 9 odd ids give a private refusal and write nothing
- test_resume_without_stop_writes_nothing, test_not_me_and_stop_write_dm_event_together, test_poster_thumbnail_url_in_sent_dm

Failures (source bugs, not fixed):
- tests/test_dm.py::test_not_me_after_relink_only_flags_identity_still_linked_to_that_user — FAIL. After the owner relinks Plex account 7 to a different Discord user, the original user's late "Not me" press still adds `not_me` to identity 7's flag (the new person's link). `_optout` (dm.py ~line 366) flags by `prompt.plex_user_id` without checking that `identity.discord_user_id` still equals the prompt's `discord_user_id`. The opt-out row is by Discord user and is right; only the flag should be conditional.

Known gaps pinned as strict xfail (they flip to a failure when fixed, so remove the marker then):
- test_optout_written_between_decide_and_claim — `_claim` re-counts the cap but not `discord_optout`. A Stop written between decide and claim (the window includes the per-send TMDB fetch) still gets a DM. Stop is meant to be immediate (M5.7). Suggest a NOT EXISTS check on discord_optout in `_claim`, returning to `new`/dropped.
- test_mark_sent_failure_does_not_abort_later_sends — if the final mark-sent `write_now` raises OperationalError (busy DB), the exception leaves `send_pass`. Other decided sends wait for the next pass (they were never claimed, so that's safe). The sent prompt stays `sending` with no message_id or expires_at: it's counted against the cap, never reaches `expire_pass` (which selects status='sent'), and `_closed` is false when expires_at is NULL, so its buttons never close. Suggest catching OperationalError there, retrying, or at least logging, and having `expire_pass` or `_closed` handle `sending` rows (for example, expires_at = due_at + days).
- test_odd_custom_ids_never_crash[²:loved] — `str.isdigit()` is true for "²", then `int()` raises ValueError. [99999999999999999999:loved] raises OverflowError in `_prompt`. Both are unreachable from real buttons (the bot only emits its own ids), and the dispatcher catches handler errors, so low severity. Suggest `pid_s.isascii() and pid_s.isdigit()` and a length cap.

Untested criteria (and why):
- Real Discord rendering (layout limits, poster fetch by Discord) — needs a live client; T9 owner check covers it.
- Reviewer's area, not probed: log content for secrets (checked by reading: only exception type names are logged).


## Re-run after the tester's findings (main session, 2026-11-30)
Result: PASS. Suite: 398/398 (command: uv run pytest -q).
Fixed in source: "Not me" flags the identity only if it's still linked to that Discord user; `_claim` re-checks `discord_optout` (a Stop between decide and claim drops the event); recording a delivered DM as sent goes through `save_or_queue` (idempotent, interim `sending` already counts) so a busy DB neither loses it nor aborts later sends; answers close at `expires_at`, or claim time + window for prompts never recorded as sent, and `expire_pass` closes those too; custom ids parsed with `[0-9]{1,18}:[a-z_]{1,20}`.
Tests: the three strict xfails are now ordinary passing tests; the two mark-sent tests rewritten to simulate a busy DB right after the DM goes out (`test_mark_sent_write_failing_after_send_is_queued_not_lost`, `test_mark_sent_failure_does_not_abort_later_sends`); added `test_unrecorded_send_still_closes_after_the_window`.


## Re-run after the reviewer's findings (main session, 2026-11-30)
Result: PASS. Suite: 411/411 (command: uv run pytest -q).
Fixed: the claim re-checks the link (relinked, unlinked or HELD → event back to `new`); expiry keeps "Turn DMs back on" for stopped viewers and carries the saved answer; first contact counts only prompts recorded as delivered (`sent_at IS NOT NULL`); quiet hours re-checked before each send; no pass until the kids list has loaded; resume is truthful after Not me / when not stopped; dm_event only on real changes; a pass where every decided send failed to prepare/open raises (visible via `dm_send` health); TMDB-unknown titles dropped once (`no_title`); handlers defer before any DB work; no first-contact DM without an account name (`no_name`); dates on Chicago time.
Tests added: `test_link_changed_between_decide_and_claim_sends_nothing` (×3), `test_stopped_viewer_keeps_turn_back_on_after_closing`, `test_closing_note_keeps_the_answer_and_drops_buttons`, `test_first_contact_after_an_unconfirmed_first_dm_expired`, `test_quiet_hours_starting_mid_pass`, `test_nothing_sent_until_the_kids_list_has_loaded`, `test_resume_after_not_me_is_truthful`, `test_repeated_stop_records_one_event`, `test_first_contact_without_an_account_name_is_not_sent`, `test_title_tmdb_doesnt_know_is_dropped_once`, `test_answer_deadline_shown_on_chicago_time`. Updated: handler refusals now arrive as ephemeral followups after the defer; two single-failure passes now expect the visible RuntimeError; the test world's kids list defaults to loaded-and-empty.


## Re-run after the re-check minors (main session, 2026-11-30)
Result: PASS. Suite: 417/417. Added `test_title_specific_tmdb_error_drops_without_failing_the_pass` (400/422/404), `test_parse_bugs_are_not_mistaken_for_missing_titles`, `test_no_name_decided_inside_the_claim_uses_no_slot`, `test_stop_after_not_me_doesnt_promise_turning_back_on`.
