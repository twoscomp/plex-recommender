# Review: T4 identity sync from Seerr, plus coverage

**Final verdict: PASS** (fourth review; tester PASS 191/191)

## Third re-review: PASS

The GONE flag, non-JSON settings and owner-owned absent rows are all correct and tested; no new wrong-link or wedge path; no secret or Discord ID leaks. The unused test line it noted was removed.

## Second re-review: PASS, with two minors (fixed)

- "no longer in Seerr" cleared after one pass. **Fixed:** kept on the unlinked row until the user is back or the owner acts. Test: `test_no_longer_in_seerr_flag_stays_until_back`.
- A 200 response that isn't JSON (or isn't a dict) for one user aborted the pass. **Fixed:** `discord_ids` re-raises as a status-only `ApiError` (`from None`, as the decode error quotes the body), so that user is unreadable. Test: `test_non_json_settings_make_one_user_unreadable`.
- While adding the reviewer's missing tests, `test_held_then_locked_row_drops_out_of_the_hold` found that a locked row *absent* from Seerr kept its HELD flag. **Fixed:** owner-owned rows lose sync flags whether present or not.

Missing tests added: `test_healthz_back_to_200_after_clean_sync` (through the real sync), `test_missing_again_restarts_the_hold`, `test_held_then_locked_row_drops_out_of_the_hold`, `test_healthz_survives_corrupt_sync_record` (`json.loads` moved inside the try). Notes recorded in tasks.md: T5 makes `/healthz` 503 when `identity_sync_last.at` is older than about 3 h; T9 never adds a container HEALTHCHECK on `/healthz`. Left for T26: a way to acknowledge a permanently unreadable user.

## Re-review: CHANGES REQUESTED (both fixed)

1. **[major] The mass-unlink guard wedged the sync for good on a legitimate cleanup**, and blocked every other change meanwhile, including a user correcting a mistyped ID, so the wrong person kept getting DMs. It wasn't visible. **Fixed:** a suspect pass now syncs present users normally and keeps the missing users' links, flagged, for up to 24 h (tracked per user in kv `identity_missing`); after that they're removed. Held links block their IDs from others. Held links and users with unreadable Seerr settings (now skipped and flagged instead of aborting the pass) are written to `identity_sync_last` and make `/healthz` 503. Tests: `test_mass_absence_held_for_24h_while_present_users_still_sync`, `test_mass_absence_accepted_after_24h`, `test_few_leaving_is_normal`, `test_held_link_blocks_its_id_from_others`, `test_unreadable_user_keeps_link_and_others_sync`, `test_healthz_reports_held_links_and_unreadable_users`.
2. **[minor] The flag separator could occur in account names**, so a flag grew every pass and looked foreign. **Fixed:** names in flag text have `|` replaced. Test: `test_pipe_in_account_name_doesnt_corrupt_flags`.

Notes taken: `add_flag`/`has_flag` helpers (test `test_flag_helpers`), referenced from T8 and T26 in tasks.md.

## First review: PASS, with six minors (all fixed before commit)

1. **Non-canonical Discord IDs could link one person to two accounts** (leading zero, non-ASCII digits pass `\d`; strings differ, so the conflict check and UNIQUE miss it). **Fixed:** `[1-9][0-9]{16,19}` with `re.ASCII`, fullmatch. Test: `test_non_canonical_id_cant_pose_as_a_second_id`.
2. **Users returned without any `plexId` would unlink everyone.** **Fixed:** that aborts. Also, a pass that would drop more than 3 links, and over half of them, as gone from Seerr is refused. Tests: `test_users_without_plex_ids_abort_instead_of_unlinking`, `test_mass_unlink_refused`.
3. **Duplicate `plexId`s (double INSERT, hourly failure) and servers ignoring `skip`.** **Fixed:** the Discord IDs of Seerr users sharing a Plex account are pooled (differing IDs → "several", flagged); `users()` raises on repeated users. Tests: `test_duplicate_plex_id_in_seerr`, `test_users_repeated_page_raises`.
4. **`seerr:` flags didn't always clear** (unlinked users who left Seerr; rows the owner later locked). **Fixed** for both. Tests: `test_sync_flag_clears_for_unlinked_user_who_left_seerr`, `test_locked_row_loses_stale_sync_flag`.
5. **An unlocked manual link could be overwritten, or cause a UNIQUE failure.** **Fixed:** any link not made by Seerr is treated like a locked one. Test: `test_unlocked_manual_link_is_still_never_changed`.
6. **A new Seerr problem on a `not_me` row was counted but not stored.** **Fixed:** flags are joined (`not_me | seerr: …`). Test: `test_not_me_kept_when_link_removed_or_moved`.

Missing tests added: all of the above, plus `test_sync_under_held_lock_changes_nothing_then_applies` and `test_discord_ids_string_instead_of_list` (a lone value is treated as one ID).

Notes taken: `clients/base.py` and `console/main.py` added to T4's file list; the last sync report (names only) is kept in `kv` `identity_sync_last` for T26; the coverage docstring now matches the code. Left for T26: cache the snapshot per `run_id` for coverage. Accepted: IDs typed into Seerr are trusted as entered (spec risk, mitigated by Not me in T8).

Earlier, the tester's first run was FAIL: `ApiError` text could carry the notification settings body (other users' tokens) into logs. Fixed with a status-only re-raise `from None` before review.
