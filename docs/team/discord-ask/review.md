# Review: discord-ask

## T1: migration v7 and the ask store

**First pass: CHANGES REQUESTED** (reviewer, Opus)
- [blocker] three `test_explain_store.py` tests still assumed v6 was the newest schema. Fixed (`len(SCHEMA)`; the additive test builds v6 from `SCHEMA[:6]`).
- [major] a question that ended `no_answer`/`failed`, or was swept as stale, released its reservation but recorded 0 model calls, although a timed-out worker can't be cancelled and its calls are billed: the daily cap that bounds the shared LiteLLM key (decision 1 = B) would never trip during a slow-model outage. Fixed: unanswered and stale questions count `MAX(calls, reserved_calls)`.
- [minor] the 10-minute window was checked before the daily limit ("try again at 14:05", then "tomorrow"), and `retry_at` was wrong when `per_10min` is lowered. Fixed.
- [minor] tasks.md T1 still described the deferred K8 table, and test names and locations differed from the task. Fixed.
- Missing tests: all added (conservative counting, both limits, lowered window, CAS on limited/capped rows, capped counts toward the person's limits, prune override).

**Re-check: PASS.** No new findings.

Carried forward:
- T10: always pass the real `model_calls` when finishing an answered model question (an answered finish without a count records 0); `save_titles` and `finish_question` in one `write_now`, so a late answer stores no title set; `is_owner` from `owner_plex_ids` and the identity row only.
- T11/T12: `finish_request` gets a state guard (`outcome IN ('filing', 'unknown')`), so a replayed write can't overwrite a reconciled outcome.
