# Review: pick-explainer T6 token rendering and grounding checks

**Final verdict: PASS** (two re-checks; suite 1685 passed + 1 strict xfail)

## First review: CHANGES REQUESTED
Blockers: free words around a viewers token could extend "Marisol finished *X*" to other titles or times; pronouns and present-tense verbs could attach viewers to any title. Majors: partial names, single capitalised outside words, similarity per field rather than per seed, pin claims satisfied by a skipped pin rule, number/order words, claim paraphrases, gap wording guessed by the model, no_seed on unrecorded seeds, one-word common titles. **Fixed:** the principle "the model's words only connect tokens" (people words, all verb tenses, caps outside the allowlist, knowledge cues, order words, `{gaps}`), per-seed similarity, folded names, retry text with the offending words, `source_missing` (E2.3, from the tester).

## Re-check 1: CHANGES REQUESTED
Blockers: the viewer clause rule held per field only (fields join with a space) and allowed elliptical continuations ("…; {seed2} too."). **Fixed structurally:** viewers are no longer model tokens; code appends the viewer sentences after the model's text. Fields must end a sentence; similarity, strength and title-only fragments are checked on the joined text; additive and time words are claims; months/weekdays not allowlisted. Name parts from whitespace only, never common or engine words (usernames like "the.cool.dude" no longer withhold everything).

## Re-check 2: PASS
Minors applied: audience words (here, crowd, staple, following), viewer tokens past the seeds report as viewer tokens, unused patterns removed, plan §2.3.3 token table and §2.3.4 allowlist corrected. Open for the owner (plan §8): E2.2 order and E2.9 length now that viewer sentences come last (recommended: a separate "Who finished the seeds" line in T10).

Tester first pass: PASS (1616 + 22 strict xfails documenting under-withholds; all but one now pass), mutation check on the number words.
