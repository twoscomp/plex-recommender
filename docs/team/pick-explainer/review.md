# Review: pick-explainer T12 engine nominations via home-ai

**Final verdict: PASS** (one re-check; suite 2013 passed + 1 xfail)

## First review: CHANGES REQUESTED (all fixed)
1. [major] The engine recorded only the response's `model` field; if LiteLLM reports the alias `home-ai` (R4), every Monday would say "provider chosen by LiteLLM". **Fixed:** the label also comes from LiteLLM's api-base header, as in the explainer (`stats["provider"]`, the label only, never the LAN address); labels moved to `recommender/model_labels.py`, shared by the engine and the console.
Minors fixed: a misnamed cache-key test renamed; the plan's kill switch reworded (`llm: {model: qwen3.6-35b-a3b}`; removing the line no longer reverts). Added: a privacy guard (the nomination prompt carries no usernames, Plex ids or TMDB ids). From the tester: a lineage backfill of a run made under the old model name now finds its cached answers (`CacheOnlyLlm.cache_keys` adds the pre-T12 name).

## Re-check: PASS
Nits applied: the privacy test builds its viewer unconditionally; a stale docstring and an unused import. Carried to T13: step 9 confirms "answered by …" names a real provider; R4/R5 in step 7.

Tester first pass: PASS (2008 + 2 xfail), mutation check on the model-keyed cache.
