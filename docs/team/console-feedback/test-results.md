Task: T11    Date: 2026-11-30    Result: PASS
Suite: 441/441  (command: uv run pytest -q)   (434 before; 7 tests added by the tester)

New/changed tests (tests/test_pipeline_golden.py; golden.json untouched):
- test_drop_reasons_on_sites_the_fixture_never_reaches: the golden fixture reaches 10 of the 17 drop sites; this checks
  tmdb_missing, adult (details), lane_mismatch, excluded_keyword, mid_franchise, short, not_released, excluded_genre,
  no_tvdb_id and already_have (tvdb) are each counted and stamped on `drop_reason` (all_candidates have a drop reason).
- test_reserved_new_release_slot_beats_higher_ranked_titles: select's reserved slot (slot=new_release, penalty 0, pick_rank 1)
  vs no slot; `ranked` identical either way. The golden had no case where the reserved slot changes a pick.
- test_mmr_penalty_is_the_diversity_term: mmr_penalty = lambda * max similarity (0 for the first pick), pick_rank order.
- test_llm_stats_given_vs_live_vs_disabled: `source: given` only on the explicit path; llm path and no-llm path keep their
  old stats; `llm_suggestions={}` is "given, none", not "ask the llm".
- test_explicit_empty_recommended_is_not_the_db_default: `recommended=set()` must not fall back to the DB.
- test_profile_to_dict_with_viewers_is_plain_and_prompt_is_unchanged: to_dict is JSON-serialisable with viewer fields;
  `llm.build_prompt` is identical with viewers stripped and holds no viewer name.
- test_owner_rating_still_counts_toward_strength_but_not_viewers: len(viewers) == engagers, viewers non-empty somewhere.
Already in the dev's tests and checked: test_picks_unchanged, test_forward_reverse_seed_weights,
test_all_candidates_have_outcome_and_drop_reason, test_seed_users_engagement_finished (skips __owner_rating__),
test_pool_cap_overflow_is_accounted_for, test_explicit_inputs_give_the_same_picks. Existing test_score/test_profile pass unchanged.

Mutation check (scratch copy in the scratchpad, not src; golden test result):
- Caught by test_picks_unchanged: diversity lambda halved, reverse affinity zeroed, forward affinity scaled, pool cap +1,
  recommended set ignored, LLM suggestions truncated, drop reason renamed, an exclusion site disabled.
- NOT caught by the golden alone (so I added tests above): reserved new-release slots disabled (now caught by the slot test);
  also the penalty/prompt/owner-viewer/empty-input mutations are caught by the new tests.
- Still not caught anywhere (fixture has no case): `too_few_votes` boundary (`<` vs `<=` / +1) and the MMR tie-break by
  tmdb_id. Boundary-only; no fixture candidate sits on either edge. Not a T11 regression risk, noted.

Failures: none.

Untested criteria (and why):
- "dry-run --snapshot 1 --no-llm on the dev DB gives identical picks": done by the main session on DB copies (not repeated;
  needs the dev DB). The synthetic golden covers the same logic.
- Note for T12 (not a failure): the T10-review note says main_genre goes "into candidate.features". It is on
  `Scored.main_genre` (features dict deliberately unchanged, since golden compares it). T12 must persist it into
  `candidate.features` (or the genre column) from `Scored.main_genre`.
- Note: `Seed.viewers` carries plex_user_id; `TasteProfile.to_dict` (unused in src today) now includes it. build_prompt
  does not use it (tested). Anything that later logs or serialises to_dict should drop it.

## Re-run after review fixes (main session, 2026-11-30)
Result: PASS. Suite: 445/445. Added `test_pool_cap_picks_unchanged` (golden_cap40.json from 7e00782), `test_mmr_penalty_none_unless_picked_and_select_resets`, `test_inputs_used_are_returned_and_json_lists_accepted`, `test_owner_rating_affects_strength_but_never_viewers`; v4 column expectations updated (candidate pick_rank/slot/main_genre/genres, seed_user share). Real-data comparison re-run: identical on snapshots 1 and 10.
