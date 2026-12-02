# Review: pick-explainer T10 the why page with htmx

**Final verdict: PASS** (two re-checks; suite 1939 passed + 1 xfail)

## First review: CHANGES REQUESTED (all fixed)
Majors: the page and open_pick used different rules for queueing on opening (the page held every failure until a restart and called a busy database the model's fault); nothing guarded the explanation area, so a failure in it could 500 a why page that loaded before (G2); the planned year-of-data performance test with a hung model was missing; "Who finished the seed titles" also headed "started or requested" sentences (E2.4). **Fixed:** one rule (`ExplainService.opening`) for both; the area and fragments guarded (the page renders without the area; fragments are error fragments, swapped by htmx's responseHandling); `test_why_pages_under_2s_synthetic_year_with_explainer`; a neutral "From the viewing records" heading. Minors fixed: sentence spacing, marks only when needed, error swaps, a drift check on re-rendered text, the `?t` clamp, test fixes (viewer line, tracemalloc, Chicago date). From the tester: empty templates fall back to the facts; a withheld rewrite says so and offers Try again.

## Re-check 1: CHANGES REQUESTED
Major: the drift check lived only in the view, so the service, the batch and the queue still saw drifted rows as current and nothing replaced them. **Fixed:** `_drifted` in the service, used by shown, _current and _batch_state. Minors: a strict performance test, our-side wording, act() guarded.

## Re-check 2: PASS
Notes: an unrenderable row counts as drifted (generation would be broken then anyway); a drifted earlier text behind a withheld rewrite is replaced via Try again.

Tester first pass: PASS (1924), mutation check on mark_shown's busy handling. Memory: +2.6 MB traced over 20 generations (target 15 MB).
