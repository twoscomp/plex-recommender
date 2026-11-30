Task: T10    Date: 2026-11-30    Result: FAIL
Suite: 426/427  (command: uv run pytest -q)   [1 failed, 426 passed]

New/changed tests (tests/test_db.py, "T10" sections):
- test_v3_to_v4_on_fixture_db (implementer) — v3 fixture with feedback data migrates, v3 data kept, pre-v4 copy at v3.
- test_v4_idempotent (implementer) — reopen x3: schema unchanged, copy not rewritten, no v5 copy.
- test_v4_key_columns_refuse_nulls (implementer) — spot-checks 4 tables.
- test_old_queries_still_work (implementer) — prod engine db.py (accc5a7) and T8 store paths on v4.
- test_v4_has_every_planned_table_column_index_and_pk (added) — exact column lists/order, PK columns, index columns and tables vs plan §2.2.
- test_v4_every_composite_pk_column_refuses_null (added) — every PK column of every v4 table is NOT NULL and an insert with it NULL raises. FAILS, see below.
- test_v4_duplicate_pk_refused (added) — candidate PK uniqueness.
- test_v2_to_v4_in_one_go (added) — v2 -> v4 in one migration, integrity ok, single pre-v3 copy.
- test_failed_v4_rolls_back_to_v3_and_keeps_copy (added) — a broken statement late in v4 leaves v3 intact (no v4 tables, ALTERs rolled back, data kept), pre-v4 copy exists, retry succeeds.
- test_old_engine_open_while_console_migrates (added) — old engine connection opened on v3 keeps start_run/finish_run working after the console migrates to v4.

Failures:
- tests/test_db.py::test_v4_every_composite_pk_column_refuses_null — response_blob.hash is "TEXT PRIMARY KEY" with no NOT NULL. SQLite does not enforce NOT NULL on non-INTEGER primary keys, so NULL hashes insert, and repeatedly (verified: two rows with hash NULL). Source: src/recommender/db.py, v4 `CREATE TABLE response_blob`. Fix: `hash TEXT NOT NULL PRIMARY KEY`. Low risk (the hash is computed in code), but it is exactly the NOT NULL key-column rule this task applied elsewhere, and v4 freezes once deployed. The plan §2.2 text has the same omission, so update the plan too. (Same pattern exists in v3 `kv.key`, already frozen; out of scope.)

Untested criteria (and why):
- T8 DmService / WatchPoller on v4: no dedicated test added. tests/test_dm.py and tests/test_watch.py build fresh DB() instances, which are now v4 (len(SCHEMA)), so they already run on v4 and pass. test_old_queries_still_work covers the store write paths.
- Pipeline writing lineage rows (T11) and the replay/backfill: out of scope for T10.

## Re-run after fixes (main session, 2026-11-30)
Result: PASS. Suite: 428/428 (command: uv run pytest -q).
Fixed: `response_blob.hash TEXT NOT NULL PRIMARY KEY` (the tester's failing test now passes); from the review: `run.run_trigger` (renamed), `run_followup_one` UNIQUE (run_id, kind), `seed_user_viewer` index replaces `seed_user_run`. The tester's shape test updated to the new names; added `test_v4_key_shapes_later_tasks_rely_on`, more NULL cases, and a version check after the old engine opens v4.
