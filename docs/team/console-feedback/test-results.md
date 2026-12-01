Task: T21    Date: 2026-11-30    Result: PASS
Suite: 806/806  (command: uv run pytest -q)

New/changed tests (tests/test_digest.py). The builder added 13 (T21 section); the tester added 8 more:
- test_anime_show_matched_in_anime_section_and_other_roles_ignored: a tv pick matches in an `anime` section; a `music` section is never listed.
- test_anime_movie_role_matches_movies: the `anime_movies` role counts as a movie section.
- test_no_open_picks_no_plex_calls: no picks means no Plex calls (not even identity).
- test_full_listing_timestamp_advances_only_after_a_good_full_pass: a failed full pass leaves `digest_status_full_at` unset, so it is retried; a recent-only pass leaves it alone.
- test_playable_stays_playable_when_rec_later_fails_download: characterises the code's choice (the link stays, since the title is on Plex).
- test_removed_pick_is_final_even_if_it_returns: characterises that a `removed` pick is not followed again (see Notes).
- test_malformed_machine_id_drops_the_link: a bad kv machine id gives no "Watch on Plex" and no injected URL.
- test_two_digests_sharing_a_title_both_update: one rec in two digests turns playable in both.
Builder's tests cover: test_playable_link_within_hour, test_failed_download_not_coming, test_no_link_before_playable, test_status_updates_after_close_counts_frozen, removal only on a complete listing, re-added title follows the new key, 30-day cutoff, Plex down propagates, Plex client calls, console wiring.

Mutation check: with `complete` removed from the removal condition (scratch copy, src untouched), test_removed_from_plex_drops_the_link_only_on_a_complete_listing fails. Good.

Failures: none.

Untested criteria (and why):
- Live Plex (real GUID formats, deep link opens in the app): no network in tests; belongs to T22.
- `recently_added` returns only the first 50 by addedAt: the sort/size params are asserted, the cut-off is the server's.

Notes for the reviewer / owner (not failures):
- A `removed` pick is final: if Maintainerr deletes a title and it is re-added later, the digest never goes back to playable (the status filter is coming/playable). Acceptable if intended; a one-line change if not.
- A playable pick whose rec turns `failed_download` stays playable (only `coming` is checked). Reasonable.
- A `coming` pick that is absent while the rec is `failed_download` becomes not_coming even if a later full listing would find it; not reversible (not_coming is not in the filter).

## Re-run after review fixes (main session)
Result: PASS. Suite 814/814. Status tracking reworked. Unsettled picks (coming, removed, not_coming) are followed by TMDB id for `follow_s` = max(close + 30, grace + 14) days. Playable picks are checked by ratingKey every pass with no time limit, and removed after two consecutive misses. Covered: failed_download at day 35 → not_coming; a link four months old removed when deleted; removed → playable when re-added; not_coming → playable on a late download; a listing without Guids removes nothing; a changed machine id re-edits links; duplicates keep the newest; a quiet pass writes nothing; `existing_keys` (chunking, 404, dedup); the recent window is 100.

## Re-run after the second review (main session)
Result: PASS. Suite 818/818. Edits give up only after 30 days of continuous failure (an old digest's one-off 503 is retried); a whole-chunk 404 falls back to per-key checks; most links "missing" at once isn't counted; a changed machine id and its re-edit marks are written together (a failed listing in between loses neither).
