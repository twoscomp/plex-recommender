# Review: T19 idempotent digest posting

**Final verdict: PASS** (same reviewer, two re-checks; suite 746/746)

## First review: CHANGES REQUESTED (all fixed)
1. **[blocker] The nonce window slid:** every same-nonce retry moved `attempted_at`, so during a few minutes of outage the history scan never ran and a second digest could be created once Discord's real window had passed. **Fixed:** an epoch model; `attempted_at` is set only at the claim and after a scan finds nothing. Test `test_nonce_window_doesnt_slide_during_an_outage` (a mutation restoring the slide fails it).
2. **[major] NotFound from a wrong or deleted channel was marked `deleted`** (silent, never alerted). **Fixed:** `_classify(repeat=)`; deleted only for a repeat send that isn't Unknown Channel; channel errors are fixable refusals.
3. **[major] History read the 50 oldest messages after the run:** a busy Activity Feed could hide the digest. **Fixed:** `limit=None`, `after` = the epoch start minus 2 min (a mutation to 50 fails the busy-channel test).
4. **[major] A digest stuck `posting` gave no signal.** **Fixed:** the sticky is recomputed every pass (overdue posting, a pending refusal, an overdue unclaimed run, or the latest outcome failed); `digest_post` is in LOOP_MAX_AGE.
5. **[major] 401/403 were terminal.** **Fixed:** refused → retried hourly via a history re-read; posts once fixed; gives up after 24 h. 429 (a Cloudflare ban) is treated the same; malformed 4xx stays terminal.
Minors fixed: anything unclassified waits; the client is re-taken before each use; an unreadable lineage falls back to the stored reason; retries use the stored channel; `_finish` and `_update` are guarded by `state='posting'`; the report append logs rejections; `_custom_ids` is tested on real discord.py objects.

## Re-check: PASS (two minors fixed)
Disabling the digest clears the alert; the 24 h give-up takes a last look and adopts the post if it's there. Also: `refresh_health` writes only on a change; the /healthz text is "digest: not posted or failed (see the run report)".

## Second re-check: PASS, no findings.

Carried: T17 (`<SHA>` at or after T19; v4 gained digest columns), T22 (bot permissions in the channel incl. Read Message History; `reports/` write access; stop-first updates). Checklist: two new lines (idempotency windows from creation; classify errors by context).

The tester's first pass: PASS (727) with three mutation checks on adoption.
