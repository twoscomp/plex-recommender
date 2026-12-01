# Review: T32 preview engine

**Final verdict: PASS** (one re-check, two confirmed minors; suite 1262/1262)

## First review: CHANGES REQUESTED (all fixed)
1. [major] The preview was saved with raw `start_run`/`finish_run` in the console process: a busy DB could leave a transaction open on the worker connection, a 'running' row forever, and no before/after for the owner. **Fixed:** every write through `write_now` with short busy waits; the diff is returned unsaved with a note when busy; no stale row.
2. [major] The movers list sorted titles the change removed last and cut them at 10 (also the tester's failing test). **Fixed:** removed/left-the-top-20 first, then biggest moves; one-place shifts counted.
3. [major] "And K more" counted the kids rule and had no list behind it. **Fixed:** per-lane seeds the change leaves out (or brings back), K from that reason's uncapped count.
Minors fixed: `changed` by sets; weighted "why"; refusal wording; unconfigured-lane pin note; prune drops lineage and inputs and records why; Chicago dates; "the proposed rule" wording; rules None preserved; held_llm robust (the tester's two xfails); any-age cache reads with one-wait busy handling.

## Re-check: PASS, two minors confirmed
Busy vs real save errors (traceback logged); no "held" date when every LLM list is empty. Decision recorded in plan.md: a preview shows the next run on the latest data. Notes for T33 carried into tasks.md.

Tester first pass: FAIL (the movers bug), plus two strict xfails, now fixed; mutation check on prune's kind filter.
