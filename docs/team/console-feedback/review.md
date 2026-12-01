# Review: T18 display reasons with names, and the digest renderer

**Final verdict: PASS** (a first review, an interrupted re-check, and two re-checks by a fresh reviewer; suite 695/695)

## Tester (first pass): FAIL, 2 source bugs (fixed)
- Newlines in a title or reason broke the 3-line limit → `one_line` collapses whitespace.
- Escaping after cutting pushed markdown-heavy text over 4,000 → `safe_cut` cuts the raw text so the escaped result fits, never mid-escape.

## First review: CHANGES REQUESTED (all fixed)
1. [major] The reason didn't come from the top seed (it skipped to any finished seed) → the top seed by weight.
2. [major] Request-only viewers were named as "watched" → see the second review.
3. [major] Newlines → as above.
4. [minor] `display_reason` could exceed `max_len`; 5. `names_phrase` crashed on empty names; 6. no 4,000-character guard (`build_digest` now raises before sending, via `LayoutView.content_length()`); 7. the placeholder title "seed <id>" could reach Discord. All fixed.
Notes applied: `to_components()` serialization tested; the footer says "The post shows counts, not names."; plan count 26/27; carried to T19 (store reasons at post time; Chicago `run_date`), T21 (a broken link after a deletion), T22 (headings and subtext on devices; the owner's names decision).

## Second review: CHANGES REQUESTED (fixed)
1. [major] The fix for 2 was incomplete: `seed_user.plex_user_id` is per person, so anyone with plays elsewhere was still named "watched" on a seed they only requested. **Fixed:** reasons name finishers of the top seed only (finishing comes only from plays); otherwise the stored reason. explain's seeds have `finished_by` and `engaged_by` (no "watched"). Test parametrized with and without a Plex id, on the asserted top seed.
2. [minor] Stale module docstring → fixed.
3. [minor] The reason was cut twice (raw, then escaped) → `measure=escaped_len` budgets it once; T19 must pass it.

## Third review: PASS, no findings.
Notes (non-blocking): measure budgeting is best-effort for contrived `[..](..)` text (the hard limit still holds via `safe_cut`); `_no_list` can add 1 invisible character.

Checklist: two new lines (claims about named people need proof for that title; escaped-length budgets and one-line collapse).
