# Review: pick-explainer T5 facts payload and version

**Final verdict: PASS** (one re-check; suite 1457/1457)

## First review: CHANGES REQUESTED (all fixed)
1. [major] A string `seeds` (not recorded) became `[]`, indistinguishable from "no seed title led here", so T6 would claim nothing people watched led to the pick. **Fixed:** `seeds_recorded` (via the shared `explain.NO_SEEDS`) and `seeds_note` / `sources_note` / `runners_up_note` / `features_note`.
2. [major] `top_factor` was the first table row, which can be a penalty or a raw unweighted value. **Fixed:** the first positive contribution, else None; plan §2.3.1 reworded.
3. [major] The allowlist test was vacuous (no recommendation row, so feedback never joined). **Fixed:** a real recommendation row with feedback, asserted present in explain()'s dict, absent from the payload; a config marker; the id as a JSON value. All ids synthetic.
Minors fixed: edge directions from the rows (0.0/NULL weights), untitled seeds/runners never show ids, run day in Chicago, gaps prefix, `LANE_WORDS` shared, imports at the top.

## Re-check: PASS
Notes applied: llm_note capped (300, one line), compact names in Based on, rule dates, TODO(T35) on multipliers, plan §2.1/§2.3.2 updated, T6 carried notes (variety condition per spec E2.3). Left: two older tests' feedback halves stay vacuous (covered by the main allowlist test); pruned previews are excluded from generation by T10's carried note.

Tester first pass: PASS (1451), mutation check on the LLM-note match by result.id.
