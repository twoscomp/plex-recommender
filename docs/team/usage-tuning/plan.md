# Usage tuning (2026-12-22): plan

From the usage review of 2026-12-22 (Nov 29 – Dec 22: 53 picks, 4 watched; shows 1 of 25, anime 0 of 18;
two anime movies never downloaded; 13 of 93 "about" texts came back `unknown_film`). The owner picked
items 1, 2 and 5 of the review.

## 1. Fewer show picks: done (config only)

Live `config.yaml` on nuc8-2, `output.lanes` (backup `config.yaml.pre-lanes`): movie 5 (was 3), tv 1 (was 2,
new-release slot kept), anime_movie 1, anime_tv 0 (was 1). Everything else equals `DEFAULT_LANES` (checked with
the image's loader). Engine and console restarted 2026-12-22 12:30 CST; next run Mon 2026-12-28 10:00.
The Anime TV "twosclub" row gets no new picks (its last 10 stay until they rotate out).

## 2. Picks that never download

Today `lifecycle.download_grace_days` (30) only marks a pick `failed_download`: the Arr entry stays monitored,
keeps searching, and the slot is lost.

**2a. Swap after a grace period (backstop).**
- `download_grace_days` 30 → 7 (config).
- When a pick turns `failed_download` in the lifecycle pass (before picking): in Radarr/Sonarr, unmonitor the entry,
  remove `recommended`, add `recommended-failed`; the lane gets +1 slot in *this* run (at most +2 per lane per run).
  Candidates already in the Arr are excluded today, so the failed title isn't picked again.
- Run summary and report gain `failed_swapped` per lane.

**2b. Release check in the same run (the "check before picking").** Adding a pick already starts the Arr's search,
so checking its result costs no extra indexer queries, only waiting.
- After the lane's adds, wait for the search commands to finish (bounded, e.g. 5 min per run), then look for a
  grab: the Arr queue for that entry (including `delay`-pending items: delay profiles hold grabs up to 120 min)
  or a `grabbed` history event.
- No grab: treat it like 2a at once (unmonitor, retag) and add the lane's next-ranked candidate, at most 2
  retries per lane. Still nothing: the lane is short this week, and the report says so.

**Decisions for the owner**
- D1. Failed entries: **unmonitor + `recommended-failed` tag (recommended**: reversible, the entry has no file)
  or delete the entry from Radarr/Sonarr with an import-list exclusion?
- D2. 2b's extra run time (up to ~5 min of waiting) is fine? (Recommended: yes.) Without 2b, a dud still costs
  7 days and one search.
- D3. Not in scope but related: anime movies are added with "UHD Bluray + WEB", not "Remux-1080p - Anime". Both
  undownloaded titles (*Re:ZERO – Memory Snow*, *Classmates*) are older anime films. Leave as is?

Writes to Radarr/Sonarr: Opus review (CLAUDE.md).

## 5. Web search for "about" texts the model doesn't know

The about prompt returns `{"known": false}` when there's no TMDB overview and the model doesn't recognise the
exact title and year (13 of 93 so far, mostly 2026 releases). About texts appear only on the console's why page
(owner, LAN), never to viewers.

- On `known: false`, the console's explainer makes one Brave LLM Context search (the existing
  `clients/brave.py` and `ask/web.py` shaping): query = title, year and kind only (no viewer data).
- A second about call gets the shaped sources and may take story details only from them, and only if a source
  names the same title and year; otherwise it keeps `unknown_film` (a different film with the same title is worse
  than none).
- Stored as `about_status = ok` with `about_label` "from the web" (the page shows the label), prompt version bump
  for the web variant only.
- Budget: its own daily cap (`explain.web_search_per_day`, default 20), counted with discuss's Brave backstop.
- A one-off `recommender explain --retry-unknown` re-runs the 13 existing `unknown_film` rows.

**Decisions for the owner**
- D4. Backfill the 13 existing rows (one search each)? (Recommended: yes.)

Console-only text, no Arr writes: Sonnet review.
