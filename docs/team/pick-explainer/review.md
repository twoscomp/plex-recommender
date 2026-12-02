# Review: pick-explainer T1 migration v6 and the store helpers

**Final verdict: PASS** (first review PASS with minors; all confirmed fixed; suite 1371/1371)

Fixed before the v6 freeze (the T13 deploy): per-part shown times (`about_shown_at`, so X2b counts About parts actually rendered while it can be switched off); `add_flag` marks its part shown (a missed best-effort mark never loses a flag); `prune` drops explanations of previews older than 30 days with their flags; `save_explanation` refuses unknown keys and invalid JSON strings; `why_flagged` uses the same population as `why_shown`. Tests added: absolute Chicago day starts incl. both DST days, a deterministic lock test for the claim, v6 purely additive, the 796daa1 console (v5 code) on a v6 DB, the prune boundaries (29 vs 31 days, 400 days). Notes carried into tasks.md: T7 (a unit's total deadline vs STALE_S), T8 (a withheld Rewrite's display), T10 (no generation for pruned previews).

Tester first pass: PASS (1371), mutation checks on the sweep boundary and the limit.
