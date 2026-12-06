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

## T5–T10: first pass, 2026-12-05: CHANGES REQUESTED

Majors:
1. The withdrawal held a DB transaction across Arr calls.
2. Withdrawal only ran with the switch on (breaking R1.6 and R7.3).
3. A withdrawal failure wasn't visible.
4. `cmd_dry_run` wasn't wired.
5. `cycle_next` was wrong on a `per_week: 2` wrap.
6. The kids check failed open for unresolved labels.

Minors:
- false orphan alarms after rotation;
- `rotate` transaction and failure path;
- replay inputs not stored;
- report not wrapped;
- marking edge cases (404, read-back, shape);
- a failed first choice skipped its turn;
- the Kuma suffix for off outcomes;
- duplicate requesters.

The score.py three-helper split was judged sound.

## T5–T10 re-check, 2026-12-05: PASS

All 14 fixed, with tests (tests/test_resurface_review_bc.py, among others). Four minors applied with tests after the PASS:
- the Kuma suffix also covers a failing resurfaced rotate-out;
- read-back-unavailable has its own report wording;
- a shape error after the tag went on is recorded with a note;
- withdrawal matches a kids label on any of the title's Plex keys.

Carried forward: T15/T16 must filter `kind = 'new'` before T20, and the docs should note that rotation counts withdrawn rows.

## T11–T16, 2026-12-05: tester PASS; review cut short

The Opus reviewer hit the weekly limit partway through. The owner then chose the lean gate (CLAUDE.md, 2026-12-05) and asked to deploy early. T11–T16 were merged after the tester's PASS, the full suite, the key tests inside the production image (SQLite 3.46, 625 passed) and a rehearsal on a DB copy. A Sonnet review of T11–T16 can follow; fixes go in as small changes.

## T11–T16 Sonnet review, 2026-12-05: PASS (lean gate)

No blocking findings. Minors fixed with tests:
- the baseline groups follow the configured tags;
- replay says "not evaluated" for topoff/off/failed runs and turns malformed inputs into ReplayUnavailable;
- a resurfaced title without a Plex key is claimed "coming" and linked by the status pass;
- only the engine's own openers are lower-cased after "Requested by".

Not changed: the preview runs selection twice (safe; noted).
