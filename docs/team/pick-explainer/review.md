# Review: pick-explainer T8 ExplainService (queue, limit, storage)

**Final verdict: PASS** (two re-checks)

## First review: CHANGES REQUESTED (all fixed)
Majors: a busy database (or any systematic error) emptied the queue; a no_answer job blocked opening until a restart; the on-demand unit had 120 s with About first (the page polls 75 s); a busy save was never recorded as not_saved. **Fixed:** busy at claim requeues and ends the pass; no_answer held 10 minutes (our-side failures never); on demand = `timeout_s` in all with why first and the retry only with 10 s left; a busy save waits 30 s then records not_saved. Minors fixed: errors after the claim finish the attempt; write_missing means "no row yet" with correct counts; fresh seq on promotion; Rewrite mid-write kept as a follow-up; job() copies; About failure codes on the attempt. Notes: label columns (v6 undeployed), why_stale, is_pick (from the tester), a race guard.

## Re-check 1: CHANGES REQUESTED
Major: stopping after 3 errors ended only the pass, not the loop. **Fixed:** the streak carries across passes and raises, so the supervisor backs off and shows the error. Minors: About skipped with too little time; Rewrite on a queued job becomes rewrite; docstring. Found meanwhile: the retry floor broke fixed per-call timeouts; it now applies to unit deadlines only.

## Re-check 2: PASS
Minor applied: a Rewrite on a batch job gets a fresh seq (FIFO among clicks). Carried: T9 (build only when active, stop flag, let the error reach the supervisor, no health condition), T10 (open_pick from the POST, is_pick, why_row/why_stale/labels, Try again = rewrite on a withheld row, no 60 s promise), T11 (flags on why_row).

Tester first pass: PASS (1820), mutation check on the shown() fallback; findings: non-picks spent units (fixed), the sweep still counts (intended).
