# Review: pick-explainer T2 explain.rules filled, plain feature and slot words

**Final verdict: PASS** (two re-checks; suite 1389/1389)

## First review: CHANGES REQUESTED (all fixed)
1. [major] Feature labels made claims or used the verbs the explainer must never use ("similar to titles your viewers finished", "well reviewed"): the shared map would have fed them into the facts and the checker. **Fixed:** labels name measures, true at any value; a test bans the words.
2. [major] `rules` listed every rule of the run on every pick (a pin in Movies on a TV pick's page and facts). **Fixed:** `rules.touches` keeps only rules that concerned this pick, from `run_rule.detail`.
3. [major] The effect wording was a second, drifting copy of the run report's. **Fixed:** one `rules.effect_words`, used by both.
Minors fixed: narrow no-such-table handling, Chicago dates, "genre N", short slot words.

## Re-check 1: CHANGES REQUESTED (fixed)
"No owner rules in force" was decided from the presence of `owner_rules` in the inputs, false for previews and for runs whose effect recording failed. **Fixed:** "none in force" only when the inputs show no blocks, pins or seed rules; previews say so; otherwise "not recorded". A neutral fallback name keeps TMDB ids out of effects.

## Re-check 2: PASS
Note for T5 carried into tasks.md (use the run-aware name with `effect_words`). The db.py v4 comment stays as deployed.

Tester first pass: PASS (1383), mutation check on the skipped wording; its tests were rewritten for the corrected behaviour.
