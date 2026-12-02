# Review: pick-explainer T4 Previous / Next on the why page

**Final verdict: PASS** (first review PASS with minors; confirmed fixed; suite 1430/1430)

Minors fixed: the pager branches on the run kind (a live pick that wasn't added isn't in the picks list, so it has no pager, instead of navigating a different order); "unknown title" for a NULL candidate title; the not-live key includes the lane. Tests added: the pager stays inside its run (live and not live), Previous is the exact reverse of Next, walks are bounded, non-vacuous counts. From the tester: unscored numbers guarded on the page ("not scored").

Tester first pass: PASS (1416), mutation check on the order's tie-breaker.
