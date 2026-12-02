# Review: pick-explainer T7 prompts, LiteLLM client, config and secret

**Final verdict: PASS** (one re-check)

## First review: CHANGES REQUESTED (all fixed)
1. [major] The why prompt had no examples and several traps the checker withholds deterministically (a "no seed title led here" flag, free gap wording, reworded sources, short banned-word lists). **Fixed:** three examples, sources copied exactly, the fixed gaps sentence, the no-seed rule, one NEVER_USE list kept in step with check.py by a test, no misleading view flags; About asks for tone and creator with an everyday-sense avoid list.
Minors fixed: retry wording no longer points to viewer tokens; labels by the provider's host (no address hard-coded); config aligned with the plan (`enabled` false by default, `batch_window_h`, `daily_limit` 1..100); `PROMPT_VERSION` an int; connect bounded at 10 s with an honest docstring; no URL or a blank key = off. From the tester: fenced JSON unwrapped, blank key stripped. Notes: 1 MB body cap, ConsoleSecrets out of repr.

## Re-check: PASS
Minors applied: a non-vacuous base sentence in the never-use test, TMDB/LLM allowed capitals in the prompt, "It {seed1_shared}.", repr and daily_limit=0 tests, docstrings, an unused import. Carried: T8 unit deadline; T14 README notes.

Tester first pass: PASS (1767), mutation check on the retry text.
