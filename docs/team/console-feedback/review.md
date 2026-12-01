# Review: T26 feedback health and identity mapping

**Final verdict: PASS** (one re-check; suite 976/976)

## First review: CHANGES REQUESTED (all fixed)
1. [major] Relinking the same pair after "Not me" lifted the opt-out but the next DM wasn't a first contact (no "Not me" button), and the search offered a one-click "Link" for the member already linked. **Fixed:** no Link form for the member already linked here; dm.py treats DMs before a `relink` dm_event as never sent, so every relink re-introduces with "Not me".
2. [major] "Delivered" counted unknown-outcome prompts once expire_pass closed them. **Fixed:** delivered requires `sent_at` (dm.py's rule); expired without it is "unknown".
3. [major] M1.9/S5 asks for viewers linked by week; only the current number was shown. **Fixed:** the hourly sync records the week's linked/active/share in kv (best effort); "not recorded" before.
Minors fixed: busy DB → notice (narrowed to `is_busy`); cache replaced atomically; any search error → notice; `retries=0`; holder-name fallback; sync time in Chicago. Notes applied: S3 bounded (stoppers among viewers DM'd this week or last), digest people counted distinctly, quiet-hour breaches include unknown outcomes, Seerr relinks with a "Not me" opt-out listed under attention, display-name test.

## Re-check: PASS
Notes applied: stale retries comment, `is_busy` narrowing, the Stops column explained. Open for the owner (plan.md): store DM drop reasons (recommended before T9 step 12).

Tester first pass: PASS (964), mutation check on the 7-day cap window. Checklist: two new lines (undoing a viewer's safety signal restores its safeguard; counts follow the code's own definitions).
