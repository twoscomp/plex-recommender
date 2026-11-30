# Review: T8 DM send and answers

**Final verdict: PASS** (two re-checks by the same reviewer; suite 417/417)

## Second re-check: PASS
No findings. All four first-re-check minors fixed correctly, nothing new introduced. Carried to T26: drop reasons only reach the logs.

## First re-check: PASS, four minors (fixed)
- A row-specific TMDB `ApiError` (400/422) on the only decided send failed every pass for up to 24 h. **Fixed:** dropped as `no_title`. Test: `test_title_specific_tmdb_error_drops_without_failing_the_pass`.
- `except LookupError` also caught KeyError/IndexError (parse bugs dropped titles silently). **Fixed:** dedicated `NoTitle`. Test: `test_parse_bugs_are_not_mistaken_for_missing_titles`.
- The no-name check ran after the claim in a second write (a busy DB cost a slot). **Fixed:** decided inside the claim transaction, no prompt row. Test: `test_no_name_decided_inside_the_claim_uses_no_slot`.
- Stop after Not me promised "turn them back on". **Fixed:** "DMs stay off…", no buttons. Test: `test_stop_after_not_me_doesnt_promise_turning_back_on`.

## First review: CHANGES REQUESTED (all fixed)

Major:
1. **The claim didn't re-check the link.** An identity-sync relink/hold during a slow pass would DM the old Discord ID about this account (worst failure). **Fixed:** the claim reads the identity row; relinked, unlinked or HELD → event back to `new`. Test: `test_link_changed_between_decide_and_claim_sends_nothing`.
2. **Every Stop eventually lost its "Turn DMs back on"** (expiry redrew without it), breaking M5.7. **Fixed:** expiry keeps the resume button for viewers with a `stop` opt-out. Test: `test_stopped_viewer_keeps_turn_back_on_after_closing`.
3. **Regression: an unconfirmed first DM, once expired, counted as first contact**, so the first DM a viewer saw had no intro or Not me (M5.6). **Fixed:** only prompts recorded as delivered count. Test: `test_first_contact_after_an_unconfirmed_first_dm_expired`.

Minor (all fixed): quiet hours re-checked before each send; no pass until the kids list is loaded (fail closed); truthful "Turn DMs back on" after Not me; `dm_event` only on real changes; a pass where every decided send failed to prepare/open raises (visible through `dm_send` health), and TMDB-unknown titles drop once; handlers defer before DB work; no first-contact DM without an account name; the expiry note keeps the saved answer; dates on Chicago time.

Missing tests: all added (see test-results.md). Notes taken: the kids check is by TMDB key only (T6 data limit, recorded in tasks.md); `FAILED` removed from `__all__`; recording "sent" via `save_or_queue` accepted with its reason documented. Two new checklist lines: check-then-act re-checks inside the claim; lifecycle edits keep the viewer's way out.

Before review, the tester's first pass was FAIL (Not me after a relink flagged the new link) and pinned three gaps (opt-out between decide and claim, mark-sent on a busy DB, odd custom ids); all fixed (see test-results.md).
