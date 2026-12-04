# Review: pick-explainer T12 engine nominations via home-ai

**Final verdict: PASS** (one re-check; suite 2013 passed + 1 xfail)

## First review: CHANGES REQUESTED (all fixed)
1. [major] The engine recorded only the response's `model` field; if LiteLLM reports the alias `home-ai` (R4), every Monday would say "provider chosen by LiteLLM". **Fixed:** the label also comes from LiteLLM's api-base header, as in the explainer (`stats["provider"]`, the label only, never the LAN address); labels moved to `recommender/model_labels.py`, shared by the engine and the console.
Minors fixed: a misnamed cache-key test renamed; the plan's kill switch reworded (`llm: {model: qwen3.6-35b-a3b}`; removing the line no longer reverts). Added: a privacy guard (the nomination prompt carries no usernames, Plex ids or TMDB ids). From the tester: a lineage backfill of a run made under the old model name now finds its cached answers (`CacheOnlyLlm.cache_keys` adds the pre-T12 name).

## Re-check: PASS
Nits applied: the privacy test builds its viewer unconditionally; a stale docstring and an unused import. Carried to T13: step 9 confirms "answered by …" names a real provider; R4/R5 in step 7.

Tester first pass: PASS (2008 + 2 xfail), mutation check on the model-keyed cache.

---

# T15: prompt v2 (placeholder words taken back, `{sources}`, prose About), 2026-12-03

## First review: FAIL (1 major, 6 minor)
1. [major] `{sources}` (and the existing `{seedN_link}`/`{seedN_shared}`) render as a predicate about the pick, but nothing checked they follow `{pick}`: `{runner1} {sources}.` passed, and `adopt_tokens` made a typed "Salt and Ember is trending this week" reach it. Fixed: a `claim` unless the token follows `{pick} ` or `it `/`It ` with no other title earlier in its sentence (a seed's own title allowed before its own link/shared).
2. [minor] A field ending on a title with its own full stop no longer ended a sentence for the joined checks (fragment/similarity across fields). Fixed: such fields get "." before the joined checks.
3. [minor] Doubled full stop after "Your Name." in model fields. Fixed in `field_segments`.
4. [minor] "main starts {pick} {sources}" was unconditional. Fixed: only if `{sources}` is listed.
5. [minor] About label promised a comparison without seeds and repeated "general knowledge". Fixed (v2 rows with a titled seed and an ok About only).
6. [minor] "Names no real person" was prompt-only. Fixed: `about_person`.
7. [minor] Year check docstring. Fixed.
Deploy notes from the review: every v1 row turns stale with the version bump; "Write missing" doesn't refresh existing rows; spec rewording for About goes to T14 (§1 item 1, P2, E1.4-E1.6, E3.1, Q6, E5.5).

## Re-check: PASS (2 minor)
`about_person` caught character jobs ("a struggling writer") and "under the stars": narrowed to who-made-it phrases. The comparison label counted untitled seeds and labelled unknown-film rows: fixed. Reviewer confirmed both.

Tester first pass: PASS (2072 + 1 xfail), no source bugs (regex-special titles, overlap, seeded fuzz that adoption never changes the rendered words, retry path, About payload privacy, service passes the payload).

## Follow-up: "and 1 others" (2026-12-04)

First pass: **CHANGES REQUESTED** (reviewer, Opus): the fix went into facts.py `_names` (the Based on list) while the string the owner saw comes from render.py `names_text` (the viewer lines under each why paragraph). Fixed with one formatter, `facts.names_text` (4 names in full with a final "and"; 5 or more: 3, then "and N others"), which render.py now uses. Tester: PASS (added a 4-finisher end-to-end test and a check that free model text naming any of the four is still flagged). **Re-check: PASS**; its notes (empty list returns "", comments, drop the alias) applied. Full suite 3157 passed, 1 xfailed.
