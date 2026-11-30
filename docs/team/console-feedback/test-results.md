Task: T7    Date: 2026-11-30    Result: PASS
Suite: 343/343  (command: uv run pytest -q)
New/changed tests (all in tests/test_schedule.py; the implementer's named T7 tests were checked and each fails if its criterion breaks):
- test_boundary_exactly_24h_is_still_eligible: exactly 24 h is sent, 24 h + 1 ms is too_old (M5.4)
- test_boundary_prompt_exactly_7d_old_leaves_window: a prompt exactly 7 d old no longer counts, 1 s younger does (M5.3)
- test_boundary_quiet_edges_wall_clock: 21:59 sends, 22:00:00 waits, 08:59:59 waits, 09:00:00 sends (M5.3, S4)
- test_two_plex_accounts_one_discord_user_get_one_dm: two Plex accounts on one Discord user get one DM, the other dropped lower_priority
- test_empty_inputs: no events, no links
- test_allowlist_none_and_empty_mean_everyone_nonempty_restricts: None and empty set mean everyone; non-empty restricts
- test_kids_and_optout_do_not_consume_the_slot: a kids pick doesn't take the slot from an ordinary finish
- test_every_event_lands_in_exactly_one_bucket: sends, drops and waiting partition the input
- test_property_no_silent_stall (10 seeds): across the 1 Nov DST change, every linked finish is sent or dropped with a reason, nothing waits past 24 h, unlinked viewers end as too_old, no send in quiet hours, and the run asserts both "sent" and "cap" occurred (non-vacuous)
Failures: none
Untested criteria (and why):
- Only `watch_event.state = 'new'` being eligible is the caller's job (the DB query that feeds decide, T8/poller wiring). decide takes the events it's given, so it can't be tested here.
- Dropped and waiting results being written back to the DB, and the claim compare-and-set: T8.
Observations (not failures):
- The cap is checked once per decision, so a 2-slot viewer gets one DM per decision; with 10-minute polling a second finish that was dropped as lower_priority is not retried. That matches plan §2.6 ("the rest are dropped").
- A finish with finished_at in the future (clock skew) is treated as fresh. Harmless.
- A quiet window with start == end is empty (never quiet). Config validation, if wanted, belongs in config loading.


## Re-run after review fixes (main session, 2026-11-30)
Result: PASS. Suite: 346/346 (command: uv run pytest -q).
Changed/added for the review: `queued` counted toward the cap; `allowlist` required (keyword-only) and `discord.dm_allowlist` is `list[int]`; `unlinked_expired` / `not_allowlisted_expired` reasons; `quiet_hours` validated at config load. Tests: `test_queued_and_unsent_prompts_count_toward_the_cap`, `test_allowlist_is_required_and_matches_config_types`, `test_quiet_hours_validated_at_config_load`; the quiet-hours loop asserts the reason with past finishes; DST covers fold=1 on 1 Nov and the spring gap; `test_deterministic_order` compares drops and waiting too; the property test uses an independent quiet-hours check and asserts cap, lower_priority and quiet_hours occurred (a planted late-night pair per stream). Two tester assertions changed from `too_old` to `unlinked_expired` (the new reason).
