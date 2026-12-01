# Review: T31 rule effects, pin expiry and the run report

**Final verdict: PASS** (one re-check, two confirmed wording fixes; suite 1212/1212)

## First review: CHANGES REQUESTED (all fixed)
1. [major] The "seed rule left nothing out" shortcut read the display-capped left-out list, so a rule whose titles fell past the cap was recorded as no change. **Fixed:** uncapped `excluded_counts` per reason.
2. [major] A run whose snapshot couldn't read the kids labels skipped every pin (correct) and then used them all up, losing the owner's intent to our outage. **Fixed:** pins skipped as `kids_unknown` are kept for the next run (`pins_to_use_up`), and the report says so.
Minors fixed: counterfactuals also read the console's cache (read-only); per-lane sets (a reorder isn't a change); "without" picks named from the counterfactual; `affected_runs` counts live runs only. Notes applied: a faithfulness re-run must reproduce the run before any effect is trusted; quieter counterfactual logs; the owner-rules step can't leave a run row "running".

## Re-check: PASS
Wording for a kids-unknown pin that was picked anyway ("picked", not "added", since dry runs add nothing). Known limitation, accepted by the reviewer: a TMDB 404 on a recommendations list isn't cached, so a counterfactual needing it is not_computed with that reason (caching those 404s would be its own engine task).

Tester first pass: PASS (1200), mutation check on consume_pins' removed_at guard.
