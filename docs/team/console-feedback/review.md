# Review: T30 block and pin in score/select

**Final verdict: PASS** (one re-check, one confirmed minor; suite 1174/1174)

## First review: CHANGES REQUESTED (all fixed)
1. [major] A pin that was already a pick could be displaced by a later pin (order-dependent; M3.1b broken). **Fixed:** every pinned key is excluded from the displacement victims.
Minors fixed: one shared hard-rule function `rules.pin_refusal` for save and run time; release status a hard rule for pins (an unreleased pin would never download and count as a failed pick: the owner-facing DECIDED entry updated); score_pins changes nothing until apply_pins applies the pin (skipped pins leave candidates and drop counts as they were); "pin" in sources on every applied pin, in explain and the report (the report would have crashed on an unknown source; `SRC.get` now); "Picked by the owner" when a pin has no seed reason; explain's rank for a pin outside the scored titles; pins of an unconfigured lane reported; topoff pushes Kuma "down" with unknown blocks (the tester's finding); the Kuma suffix deduplicated.

## Re-check: PASS, one note confirmed fixed
The kids rule also applies to a pin that survived the filters. Note for T31 (wording of a surviving pick skipped as kids_unknown) carried into tasks.md.

Tester first pass: PASS (1158 + 1 xfail for the topoff Kuma finding, now fixed), mutation check on the displacement victim.
