# Review: T16b retry a failed show promotion (+ Seerr paging, recommendation_event writer)

**Final verdict: PASS** (same reviewer, one re-check; suite 643/643)

## First review: CHANGES REQUESTED (all fixed)
1. **[major] A permanent promotion failure was retried and logged every pass, without end** (a series deleted inside its window → about 100 identical events over two years, then a wrong `not_converted`). **Fixed:** `_promote` classifies errors. Permanent (400/404/410/422, wrong-shaped response, series missing from the snapshot) → converted with "not promoted: <reason>" (`promote_skipped`). Transient (no response, 401/403/429/5xx) → retried every pass with one `promotion_failed` event (a new one only when the error changes).
2. [minor] The failure event reused status `imported`. **Fixed:** `promotion_failed`; semantics recorded in plan §2.1.
3. [minor] A failed event insert left a transaction holding the write lock. **Fixed:** `with db.conn:` in `_transition` and `_event`.
4. [minor] A request added mid-read made Seerr paging raise and fail the run. **Fixed:** a shared `_all()` re-reads once, then raises (requests and users).
5. [minor] A wrong-shaped Sonarr response crashed the run. **Fixed:** treated as permanent.
6. [minor] The `imported` event was stamped with the pass time and a raw epoch. **Fixed:** `at` = the import time, detail "file imported".
Event details hold no response bodies (the console is LAN-readable).

## Re-check: PASS, no findings.
Notes applied: the re-read is logged only on an actual re-read; the length-cap test was renamed (reasons are short now); a T17 pre-check confirms Sonarr's series list is complete. Pre-existing issue carried to T35: with `s1_total` unknown, conversion falls to 1 episode.

Checklist: two new lines (retry paths need an end; two-statement commits use `with conn:`).

The tester's first pass: PASS (628) with a mutation check; its KeyError test now expects a terminal conversion (G1).
