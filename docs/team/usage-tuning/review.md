# Usage tuning: review

**2026-12-22, items 2 and 5 (one review, Opus: writes to Radarr/Sonarr).** Verdict CHANGES REQUESTED, 4 major and
5 minor, all fixed with tests in the same commit:
- the 7-day backstop could retire a title still downloading: it now holds anything with a queue item or a grab
  inside the grace window;
- 2b would swap brand-new releases whose web release isn't on the indexers yet: titles released less than
  `download_grace_days` ago aren't judged;
- the "no grab at all" outage guard was run-wide while Radarr and Sonarr have separate indexers: now per app;
- owner pins could be swapped (and the pin used up): pins are never judged by 2b, and keep the old 30-day,
  left-monitored rule in the backstop;
- minor: the web cap is now a DB counter taken before each Brave call (shared by the console and the
  `--retry-unknown` CLI; a failed unit can't lose it); a grab check that stops part way reports what it did;
  owed replacements that weren't made are reported; swapped-at-once picks are left out of the scoreboard and
  the explainer batch as well as the digest (one SQL predicate, `swap.swapped_sql`).
Notes taken: dry-run first after deploy (the first pass retires every pick 8-30 days old without a file);
picks marked `failed_download` before this change stay monitored (no backfill).

**Re-check 1 (majors):** 3 of 4 verified; the backstop's new hold had no end (a stalled torrent or repeated grabs
would hold a pick forever, worse than the old 30 days). Fixed: a queue item or grab holds a pick at most 30 days
from the add or release. **Re-check 2: PASS.** Also: the explain follow-up counts leave out swapped picks, and a busy DB at the web
cap is recorded as `about:search_busy`, not as the cap.
