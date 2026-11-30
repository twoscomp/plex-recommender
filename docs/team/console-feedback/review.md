# Review: T1, DB hardening and short transactions

**Verdict: PASS** (re-review, 2026-11-30). Reviewer agent, against `review-diff.patch`. Tester: PASS, 45/45 (`test-results.md`).

## Re-review (after fixes)

Findings: none. All five first-review findings were fixed correctly, and the fixes add no new problems.

- `db.py` `_premigration_copy`: uuid tmp name; VACUUM INTO and os.link share one try/finally, and the tmp is removed if it exists. Any error propagates before `BEGIN IMMEDIATE`, so nothing is migrated without a copy and no partial copy is left. `FileExistsError` still means another process won the race.
- `lifecycle.py`: `_promote` runs before 'converted' is written. A repeat promotion after a crash is harmless.
- `db.py` `_has_sql`: comment-only remainders are dropped. An unterminated statement still raises. String literals that look like comments can't cause a false "empty".
- `:memory:` is the only in-memory case. The URI branch is removed.

Non-blocking notes:
- Never-overwrite rule: a stale `engine.db.pre-vN` (for example after restoring a backup and redeploying) stops a fresh copy. The T17 runbook says to move the stale copy aside before re-migrating (added to T17 in tasks.md).
- The `:memory:` connection is shared without a Python-level lock. It's for tests only.
- Existing, out of scope: `lifecycle.update` writes status changes during dry runs. Revisit with T12.
- The fix takes effect only when the engine is deployed (T17). Until then T3's 30 s wait plus retry queue absorbs the old engine's lifecycle lock.

## First review: PASS with 5 minor findings (all fixed)

1. A partial VACUUM INTO tmp file was left behind on failure (ENOSPC). **Fixed**
2. 'converted' was committed before `_promote`. A hard kill in between meant the show was never promoted. **Fixed** (promote first)
3. The splitter raised on a trailing comment after the last statement. **Fixed**
4. The pid+thread tmp name could collide across containers that are all PID 1. **Fixed** (uuid)
5. `file::memory:` was handled without `uri=True`. **Fixed** (branch removed)

The first review also confirmed: correct transaction handling under Python 3.12's legacy sqlite3 mode; a lossless splitter (same schema as executescript); no caller relies on a single shared connection; no behaviour change when lifecycle raises midway (partial progress was already persisted before); and no other write lock held across a network call in the run path. Scope clean, with no secrets or personal data.
