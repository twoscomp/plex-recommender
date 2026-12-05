# resurface reviews

## Phase A (T1–T4): first pass, 2026-12-05: CHANGES REQUESTED

Major:
1. Members of the exempt collections weren't fetched, so `kept_collection` couldn't be told from `unprotected`.

Minors:
2. The `before`/`after` boundary day could fall in neither window.
3. A missing `Hub` list read as "nothing on Home".
4. Tags were checked against literals instead of `output.tags`, and empty match strings were accepted.
5. The rotation was protected only by the outcome (no `enabled` check, no `marking` contract).
6. Some tests were weakened or missing.

## Phase A re-check, 2026-12-05: PASS

All six fixed, with tests:
- exempt collections are classified and their members fetched;
- `before = after + 1 day`;
- a missing `Hub` list raises;
- tags are validated at Config level and empty strings are refused;
- `cycle_start` requires `enabled = 1`, the `marking` contract is documented and `eligible_history` is deterministic;
- the exact-prefix `table_info` test, no partial keys on failure, the failing snapshot equals the off snapshot, and `per_week: 0` makes no reads.

Notes carried forward:
- T6 decides `kept_collection` by title, so a Home-pinned exempt collection still counts.
- T10 tests that a top-off makes no reads.
- The ApiError rule is in tasks.md.
