Task: T19    Date: 2026-11-30    Result: PASS
Suite: 727/727  (command: uv run pytest -q)  [tests/test_digest.py: 33]

New/changed tests (all in tests/test_digest.py; the fake World now takes an author override and `create_then_fail` as a count):
- test_crash_between_claim_and_send_resends: claimed `posting` row, old attempted_at, no message -> sent again once with nonce dg<run> (M6.3, G1).
- test_two_runs_same_week_each_adopts_its_own_message: two runs, both posts created then timed out; past the window each digest adopts its own message id, no resend.
- test_history_message_from_a_non_bot_is_not_adopted: a non-bot message with a matching custom_id is ignored and the digest is sent again.
- test_digest_id_prefix_is_not_a_substring_match: dg:<id>0: does not match digest <id>.
- test_content_counts_per_answer_from_digest_feedback: counts by answer; ignores source 'dm' and other digests' rows.
- test_digest_close_days_from_config: closes_at = now + digest_close_days.
- test_failure_with_no_report_in_summary_is_fine; test_deleted_is_appended_to_the_report.
- test_posting_timeout_with_unreadable_history_does_not_touch_other_runs: one failed history read doesn't block the next run's digest.

Mutation checks (source restored afterwards; git diff confirms digest.py unchanged by me):
- Removed the digest-id match in _find_posted (any component id adopts): 3 tests fail (two-runs, other-digests, prefix).
- Removed the bot-author check: test_history_message_from_a_non_bot_is_not_adopted fails.
- Dropped the trailing colon in the marker: test_digest_id_prefix_is_not_a_substring_match fails.

Failures: none.

Untested criteria (and why):
- ready_client returning None between gate and use: post_pass reads the client once per pass, so the gated test (ready=False) covers the only path.
- Real Discord enforce_nonce window behaviour: the fake models it (300 s); the live check belongs to T22.
- Concurrent posters in two processes: only the UNIQUE(run_id) claim is tested (test_claim_is_one_poster_only).

## Re-run after review fixes (main session)
Result: PASS. Suite 742/742; tests/test_digest.py 47. Covered: the nonce window doesn't slide (created, then 6 unknown outcomes over 8 minutes → one message; a mutation restoring the sliding window fails it); a busy channel (60 messages inside the history margin; a mutation limiting history to 50 fails it); NotFound on a first send and a wrong channel id are fixable refusals (retried hourly, alerted), never `deleted`; deleted only on a repeat send (the real created → timeout → deleted → retry sequence); 401/403/429 retried hourly and posted once fixed; malformed 400 terminal; give-up after 24 h; unreadable history re-read hourly, never a blind send; overdue posting and an overdue unclaimed run set the sticky; failure-then-success in one pass; retries use the stored channel; `_finish` never resurrects; unreadable lineage falls back to the stored reason; a closed session waits; `_custom_ids` on real discord.py component objects.
