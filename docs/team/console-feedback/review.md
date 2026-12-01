# Review: T29 kids and seed exclusions in the profile

**Final verdict: PASS** (one re-check, one confirmed minor; suite 1110/1110)

## First review: CHANGES REQUESTED (all fixed)
1. [major] Kids titles were matched only by a TMDB Guid while their plays resolve through the Resolver (TVDB/IMDb, id map, provider): a TVDB-only kids show still shaped the profile. **Fixed:** `Resolver.resolve_item` resolves labelled items exactly as plays; a per-item failure counts as unresolved.
2. [major] The T28 note wasn't done: `rules.context_from` took kids from the caller (default empty), so a pin on a kids title could save. **Fixed:** it reads the snapshot's kids keys; unknown kids → pins refused (fails closed).
Minors fixed: plain INSERT for excluded seeds; malformed v2 exclusions → ReplayUnavailable; the kids part fails open on malformed keys; report heading per part; the taste page mentions unmatched kids titles; `recommender profile` applies the exclusions.

## Re-check: PASS, one minor confirmed fixed
`resolve_item` never reads or writes the id map for an item without its play key (an empty key would be shared). Notes carried: T30 (blocks fail closed; `inputs["rules"]` meaning), T32 (empty anime lanes; "and K more"), T34 (pins refused until the next collect after the deploy). plan.md: kids rule and owner rules fail open separately (decided), and the owner note on Kuma not alerting on message text.

Tester first pass: PASS (1101), mutation check on genre matching.
