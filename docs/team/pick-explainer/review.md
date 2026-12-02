# Review: pick-explainer T11 flags, Rewrite, the About switch and /explanations

**Final verdict: PASS** (one re-check)

## First review: CHANGES REQUESTED (all fixed)
Majors: a Rewrite refused by the daily limit looked like a no-op; X2's withheld share divided by units that wrote nothing; "no explanations recorded" was false for runs without a follow-up row (every pre-launch run after the backfill). **Fixed:** a `rewrite_limited` message with no Rewrite button for the day; withheld / (ok + withheld) with no-answers shown apart; follow-up lines computed live, pre-launch runs marked "before the explainer". Minors fixed: rewrite failures worded by side; X2b counts unknown_film; a busy flag keeps text and form; no flag forms while polling; queued counts after the button; one shared missing selection; LIMIT after the picks filter. Notes applied: About-on message, no X2b advice when About is off, flags refused on parts not shown, recent flags with notes listed.

## Re-check: PASS
Two suggested tests added (rewrite not saved wording; X2b with unknown_film). Notes: X1 reads "before the explainer" until the first explanation exists (the launch backfill sets it); the run page shows the stored follow-up while /explanations computes it live.

Tester first pass: PASS (1974), mutation check on X1's time bound.
