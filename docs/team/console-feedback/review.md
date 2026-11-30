# Review: T7 DM scheduler (pure logic)

**Final verdict: PASS** (re-checked twice by the same reviewer; suite 346/346)

## Second re-check: PASS
No findings. T8 notes carried into tasks.md: a reverted claim is re-claimed by upserting the existing `dropped` prompt row (UNIQUE per person/title/season); revert only when the send was never attempted.

## First re-check: PASS, two minors (fixed)
- T8's task text still said "prompt stays queued", contradicting the new rule; replaced with "revert the claim if the client goes away before the send".
- `allowlist=None` still meant everyone; `decide` now raises on None (test renamed and asserts it). Stale property-test docstring fixed. Config-validation note added to T9 (validate nuc8-2's config.yaml with the new image before either service runs it).

## First review: CHANGES REQUESTED (all fixed)

1. **[major] `queued` prompts weren't counted toward the cap.** With the bot down, decided sends would sit queued; new finishes would then also be decided as sends, and the reconnect would send 3+ DMs in 7 days, during quiet hours. **Fixed both ways:** `queued` counts (fails safe), and T8 decides only when it can send at once (claim and send in one pass; no persisted pending state). Test: `test_queued_and_unsent_prompts_count_toward_the_cap`.
2. **[minor] `sent_at` for unsent rows was undefined.** **Fixed:** documented as the claim time (`COALESCE(sent_at, due_at)`); an unknown send outcome stays counted (T8 note).
3. **[minor] The allowlist failed open** (defaulted to everyone) **and its config type didn't match** (`list[str]` vs int Plex IDs). **Fixed:** required keyword-only argument; `discord.dm_allowlist: list[int]`. Test: `test_allowlist_is_required_and_matches_config_types`.
4. **[minor] The property test checked quiet hours with the code under test.** **Fixed:** independent hour check.
5. **[minor] Non-vacuity only asserted sends.** **Fixed:** asserts cap, lower_priority and quiet_hours occurred (a planted late-night pair per stream).
6. **[minor] Quiet-hours loop used a future finish and didn't assert the reason.** **Fixed.**
7. **[minor] DST comment wrong for the spring gap; no fold=1 case.** **Fixed.**

Missing tests: all added; `test_deterministic_order` compares drops and waiting too.

Notes taken: one DM per person per decision recorded as an interpretation in plan §2.6; `unlinked_expired` / `not_allowlisted_expired` reasons; the first-DM burst when the allowlist is emptied noted in T9; T8 notes (re-count in the claim transaction, leave out HELD links, write drops); `quiet_hours` validated in the config model.
