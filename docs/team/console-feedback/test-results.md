Task: T24b    Date: 2026-12-01    Result: PASS
Suite: 883/883  (command: uv run pytest -q)

New/changed tests (tests/test_friendly_names.py; 6 by the builder, 9 added by the tester):
- test_picks_are_unchanged_by_friendly_names (builder) — picks and scores identical with and without friendly names (picks unchanged).
- test_seed_viewers_recorded_and_shown_by_friendly_name (builder) — seed_user.display_name recorded; explain and reasons show friendly names, never usernames.
- test_older_runs_get_friendly_names_from_later_data (builder) — an old run shows names from later runs.
- test_name_falls_back_to_identity_then_username (builder) — viewer_name fallbacks.
- test_responders_shown_by_friendly_name (builder) — responders and graph labels beat the Seerr name.
- test_collect_keeps_the_friendly_name (builder) — collect carries friendly_name.
- test_replay_identical_with_friendly_names — a recorded run with names replays identically (replay identical).
- test_old_snapshot_without_friendly_name_key — pre-T24b snapshot: no crash, display_name NULL, usernames shown (fallback, backfill).
- test_llm_prompt_never_contains_friendly_names — build_prompt output has no friendly name (non-vacuous: viewers carry display_name).
- test_hostile_friendly_name_is_escaped_in_the_digest_text — "**Bo** @everyone" in a reason is escaped by the digest renderer's safe().
- test_shared_friendly_name_is_still_two_graph_nodes — two Plex accounts named "Sam" stay two viewer nodes.
- test_latest_friendly_name_wins_when_it_changes — renamed viewer shows the newest name, including on the older run.
- test_empty_friendly_name_is_none[ "" , None ] — collect stores None for empty or null.
- test_profile_empty_friendly_name_ignored — build_profiles leaves display_name None for "".
- Builder's updated column lists in test_db and test_pipeline_golden pass (golden picks unchanged).

Failures: none.

Untested criteria (and why):
- "ships with the engine in T17": ops, not testable here.
- Rendering of friendly names on the why-page HTML template and through the live bot was not exercised separately (they consume explain output, which is covered).
- Backfill via backfill_run was not run with a friendly-name snapshot; the old-snapshot and later-data tests cover its path indirectly.

## Re-run after review fixes (main session)
Result: PASS. Suite 887/887. One name precedence everywhere: friendly name, then the play's username, then Seerr's name (only for people without plays); one person named once after a username change; "latest" follows the data's age (a dry run over an old snapshot can't revert a name); names looked up once per page with a linear query (the perf test now has friendly names and linked responders; a quadratic first version took 20 s and was replaced). Weak assertions strengthened (non-empty picks and names; the reason names the top seed's finisher by friendly name); collect maps a missing or empty friendly name to None.
