# Review: T23 picks list, why page and run page

**Final verdict: PASS** (same reviewer, two re-checks; suite 844/844)

## Tester (first pass): FAIL, 1 source bug (fixed)
The why page didn't render `other_lanes`, `main_genre` or `genres` (the T14 note: render `explain.KEYS` as is).

## First review: CHANGES REQUESTED (all fixed)
1. [major] The run page listed `recommendation` rows only when no candidate was picked, so a backfill pick it couldn't reproduce (candidate rows removed) disappeared. **Fixed:** every added title not already linked is appended.
2. [major] Some KEYS values were dropped (`pick` as a message, `year` "year unknown", lineage, the diversity penalty, plus the tester's three). **Fixed:** all rendered; a test checks every value on the HTML (old pick; ranked title in two lanes), since comparing the context dict with the CLI compared it with itself.
3. [minor] The run page's join ignored the lane (a title picked in two lanes showed as added twice). **Fixed.**
4. [minor] A posted digest's Discord message id showed on the run page. **Fixed:** hidden.
5. [minor] An unknown title in a run returned 200 "unknown title". **Fixed:** 404; path ids bounded (out of range → 422, not 500).
6. [minor] The perf data had no dry runs or previews. **Fixed:** 20 added; the not-live list is measured.
Notes applied: paging instead of a 500-row cap ("every pick ever"); "not imported" / "not live" instead of blank cells; at phone width the reason stays visible.

## Re-check: PASS (two minors fixed)
The page number is bounded (422); the paged ORDER BY ends on a unique key (live: `rec.id`; not live: the candidate's full key).

## Second re-check: PASS.

Measured on the synthetic year (52 weekly runs, ~180k candidates incl. 20 dry runs/previews): every page 3–24 ms (limit 2 s). Carried: T30 (`pinned` in the console filters), T31 (the preview "not added" wording in explain). Checklist: one new line (bounded numeric inputs, total paging order, every field checked on the HTML).
