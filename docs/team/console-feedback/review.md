# Review: T16 backfill-lineage

**Final verdict: PASS** (same reviewer, two re-checks; suite 610/610)

## First review: CHANGES REQUESTED (all fixed)
1. **[major] Cache rows were used whatever their age.** A row past its max age at the run's start was re-fetched by the run (e.g. a 7 Dec seed list from 29 Nov whose re-fetch 404'd), so the backup's copy isn't what it read: spurious mismatches, or made-up seed edges. **Fixed:** `SourceDB.as_of` judges each row at the run's start (stale = miss, following the endpoint's rules); a row fetched after the run finished is a gap. The test world now runs its live runs on a simulated clock.
2. **[major] The target was opened with `DB()`, which migrates**: `--dry-run` against prod before T17 would have put v4 on prod and written a pre-v copy; a missing path created a DB. **Fixed:** `--dry-run` opens `mode=ro`; real mode refuses an older schema unless `--migrate`; a missing file exits 2.
3. [minor] `today` came from the local start date; the old engine used the snapshot's UTC date. **Fixed:** `today=None` (test with a 20:30 CST run).
4. [minor] Caps for manual/schedule runs were lowered to the recorded count, hiding a cap the new code would fill. **Fixed:** configured caps plus a gap; only a topoff takes recorded counts.
5. [minor] `matched_all` ignored order. **Fixed** (plus an order gap).
6. [minor] Lineage and archive were separate transactions and a busy lock crashed the command. **Fixed:** `archive.write` inside the same transaction; `OperationalError` per run.
7. [minor] An unreproduced pick also seen in another lane showed "dropped" beside "added". **Fixed:** explain uses the rec's own lane.
8. [minor] Failed source runs were accepted. **Fixed:** refused.
9. [minor] Replay skipped summary lanes missing from inputs. **Fixed.**
Notes applied: native re-check inside the write (`before` hook), snapshot comparison, gap titles from the summary, `recorded_picks` in lineage.py, LLM lanes that failed in the run reproduced as none, and an early read-only dry-run suggestion carried to T17.

## Re-check: PASS
Notes applied: the docstring (no "whatever their age"), a real-mode LLM-lane test asserting empty suggestions and the recorded error, one shared `summary_lanes` helper.

## Final check: PASS, no findings.

Carried to T17: an early read-only `--dry-run` against the real 29 Nov backup (needs owner OK), `--migrate` on the rehearsal copy, and a peak-RSS check that includes the backfill. Checklist: two new lines (cache freshness as of the run; `DB()` migrates on open).

The tester's first pass: PASS (601) with a mutation check on `recommended`; two of its tests were updated to the old engine's `today` and configured caps.
