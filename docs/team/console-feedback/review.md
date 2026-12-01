# Review: T20 digest answers, edits and closing

**Final verdict: PASS** (same reviewer, two re-checks; suite 787/787)

## First review: CHANGES REQUESTED (all fixed)
1. **[major] Lasting edit failures were invisible and endless:** every per-digest error was caught, so `/healthz` stayed green while counts and the closing edit never landed (a post with live selects answering "closed"), retried every minute forever. **Fixed:** edits classified like posts (Unknown Message → deleted; refused → hourly; unknown → a minute later; malformed → stopped); `edit_failed_at` raises the sticky after 15 min and clears on success; edits stop 30 days after closing; the reason is recorded once in run_followup and the report; `content()` is inside the per-digest try.
2. [minor] The open/closed check ran outside the write. **Fixed:** re-checked inside the transaction (direct writes tell the viewer; queued replays after closing are skipped and counted).
3. [minor] Answers on a `posting` digest (post already live) were dropped. **Fixed:** stored and shown once adopted; failed or deleted digests give a note.
4. [minor] `_close_due` took a write lock every 30 s. **Fixed:** read first.
5. [minor] One bad digest stalled all edits. **Fixed:** per-digest isolation.

## Re-check: PASS (three minors fixed)
Stopped edits are terminal (never retried by later answers or status bumps; reported once); the /healthz text covers edit failures ("digest: not posted, failed, or edits failing (see the console)"); late replays are counted.

## Second re-check: PASS
Cosmetic notes applied: the report line is no longer doubled; the run_followup assertion now checks status and time are unchanged.

Carried: T22 (Components V2 on the followup replacing the thinking message; the done-when reworded to "within 5 min, at most one edit per 60 s"). Checklist: two new lines (lasting failures in catch-all loops; open/closed re-checks inside the write, including replays).

The tester's first pass: PASS (772) with a mutation check on the dirty counter.
