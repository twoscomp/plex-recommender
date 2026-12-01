Task: T20    Date: 2026-11-30    Result: PASS
Suite: 772/772  (command: uv run pytest -q)

New/changed tests (tests/test_digest.py), added by the tester on top of the 18 from the build:
- test_pick_from_another_digest_is_refused — mixed digest/rec ids in select and change get a private "isn't active", nothing stored (M6.8 control validation)
- test_confirmation_for_a_late_answerer_shows_only_their_own — confirmation after other users answered shows no names or counts (M6.9 privacy)
- test_closed_digest_view_has_no_action_row_and_status_edits_continue — closed view has no ActionRow; a closed digest marked dirty is still edited (M6.12, needed by T21)
- test_two_digests_edit_in_the_same_pass — both edited, both end clean (M6.10)
- test_not_ready_bot_still_closes_in_the_db_and_edits_later — closing is stored while the bot is down, edited when it returns, not counted twice (M6.12)
- test_change_button_after_the_digest_was_deleted — a deleted digest refuses the change and stores nothing
- test_not_found_other_than_unknown_message_is_a_plain_failure — NotFound with code 10003 is retried, never marked deleted (error classification)
- test_answering_does_not_touch_a_deleted_digests_dirty — a deleted digest refuses answers

Mutation check: making `_edited` clear dirty unconditionally makes test_answer_during_an_edit_keeps_it_dirty fail (the only failure); source restored afterwards (suite 772 green).

Failures: none.

Observations (not failures):
- On a bad or inactive control, handle_change replies with a new private followup (NOT_THIS) rather than editing the old confirmation. It is still private and stores nothing; tests assert that behaviour.

Untested criteria (and why):
- Real Discord rendering of the confirmation and change buttons (client behaviour; T22 checks on desktop and phone).
- The 30 s loop cadence itself (the supervisor wiring is checked by test_console_wires_answers_and_the_edit_loop; edit_pass is tested directly).

## Re-run after review fixes (main session)
Result: PASS. Suite: see below. Covered: lasting edit failures (403, Unknown Channel 10003, 5xx) stay owed, never `deleted`, are retried (refusals hourly), show on /healthz after 15 min and clear once fixed; malformed edits stop with a reason (run_followup `edits_stopped`, the report) and no lasting alert; edits give up 30 days after closing; a failed closing edit lands later; one bad digest doesn't stall the others; an answer closing between the check and the write isn't stored (and the viewer is told); a queued answer is really queued, replays once, and a replay after closing is skipped; answers on a `posting` digest are kept and shown once adopted; failed or deleted digests give a note; closing takes no write lock when nothing is due.
Suite: 786 passed, 2 warnings in 48.52s
