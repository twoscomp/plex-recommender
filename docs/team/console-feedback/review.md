# Review: T24b viewer display names = Tautulli friendly names

**Final verdict: PASS** (one re-check; suite 887/887). Owner decision 2026-12-01: option (b), Tautulli's friendly names.

## First review: PASS with five minors (all fixed)
1. Seerr's `plex_name` (possibly an email or an id) outranked the play's username for runs without friendly names. **Fixed:** one precedence everywhere: friendly name, then the play's username, then Seerr (only for people without plays).
2. A renamed Plex user could be named twice ("Priya and Priya"). **Fixed:** viewers de-duplicated by Plex id; finished if any of their rows for that title is.
3. "Latest" was the highest run id (a dry run over an old snapshot could revert a name). **Fixed:** ordered by the data's age; a linear query (a first correlated-subquery version took 20 s on the perf year and was replaced).
4. The name lookup ran per responder. **Fixed:** once per page; the perf year now exercises it.
5. The T17 note lacked `seed_user.display_name`. **Fixed.**
Notes applied: the DM identity check deliberately keeps the Plex name (T26 note); digests posted before the deploy keep their frozen usernames (T22 note).

## Re-check: PASS.

Safety: `display_name` never reaches scoring, the LLM prompt, `config_hash` or `run_inputs`; the golden picks are unchanged (and a test runs one week with and without friendly names: identical); old snapshots and backfills fall back cleanly. The engine part (collect, profile, lineage) ships with T17.

The tester's first pass: PASS (883).
