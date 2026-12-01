# Review: T21 playable status and Watch on Plex

**Final verdict: PASS** (same reviewer, three re-checks; suite 819/819)

## First review: CHANGES REQUESTED (all fixed)
1. **[blocker] "Not coming after all" never appeared:** picks were followed for 30 days after posting, but lifecycle marks `failed_download` only after its 30-day grace period on a weekly run (day ~35). **Fixed:** unsettled picks are followed for `follow_s` = max(close + 30, grace + 14) days.
2. **[major] Links outlived the follow window:** unwatched picks are deleted around day 60 and their links would stay dead; inside the window a deletion took up to a day to catch. **Fixed:** playable picks are checked by ratingKey every pass with no time limit (`Plex.existing_keys`), removed after two consecutive misses.
3. **[major] `removed` and `not_coming` were terminal.** **Fixed:** they turn playable again when the title is found (re-added, or a late download).
Minors fixed: the machine id is re-read daily and validated (a change re-edits links); removal no longer uses a listing-completeness heuristic (Guid-less listings can't remove anything); duplicates keep the newest item; a quiet pass writes nothing; the recent window is 100.

## Re-check: CHANGES REQUESTED (fixed)
1. [major] Edits on digests older than 44 days stopped after one transient failure (the give-up was measured from closing). **Fixed:** give up after 30 days of *continuous* failure.
2. [major] `existing_keys` relied on unverified Plex batch behaviour. **Fixed:** a multi-key 404 is re-asked one key at a time.
3. [minor] The new machine id and its re-edit marks were separate transactions. **Fixed:** one transaction.

## Re-check 2: CHANGES REQUESTED (fixed)
[major] The mass-miss guard had no time limit (dead links held for weeks after a real mass deletion). **Fixed:** misses are recorded; removal waits 24 h when most links go missing at once.

## Re-check 3: PASS, no findings.

Carried: T17 (v4 freezes at first deploy; the digest columns added through T21), T22 (the TVDB-only TV match). Checklist: one new line (windows derived from upstream timing; unbounded checks for "never broken"; time-bounded holds).

The tester's first pass: PASS (806) with a mutation check; its three "final state" characterisations were deliberately reversed by the review fixes.
