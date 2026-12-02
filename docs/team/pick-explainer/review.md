# Review: pick-explainer T9 post-run batch and the run follow-up

**Final verdict: PASS** (one re-check; suite 1885 passed + 1 xfail)

## First review: CHANGES REQUESTED (all fixed)
Majors: the follow-up line froze when the window closed (units finishing later never reached it); one pick raising in the batch stalled every pass, with no health signal (the batch never calls the model, so its failures are ours). **Fixed:** follow-ups still "writing" are recomputed every pass; per-pick try/except with an error count; `/healthz` gets `explain_batch` by age (30 min) and `explain_work` by 3 failed passes in a row. Minors fixed: "daily limit reached" for picks the batch kept out; a click in the window counts as the pick's unit (and its hold); NULL-trigger live runs open a window; the window run's retries go ahead of older picks; follow-up counts follow the shown row. Notes applied: a withheld pick is re-batched once in a later window, then waits for a click; no line for a run without picks; unchanged follow-ups take no lock; the shutdown log counts the unit in progress.

## Re-check: PASS
Minor applied: no facts rebuilds once today's units are used up. Notes applied: plan §2.5 and the health docstring describe the two explainer conditions. Left as a note: LIVE_ORDER is repeated in the service (the constant lives in the console layer).

Tester first pass: PASS (1874), mutation check on the batch's ok-only rule; findings recorded in plan §2.5 or fixed.
