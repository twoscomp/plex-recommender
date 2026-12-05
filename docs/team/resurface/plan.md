---
feature: resurface (weekly picks also bring back good unwatched titles already on Plex)
status: APPROVED by the owner 2026-12-05 (lean version: decisions 1 (a), 2 (b), 3 accept, 4 (a); see §7)
owner of this file: technical agent
inputs: docs/team/resurface/spec.md (ready for planning, 2026-12-05), console-feedback spec M6/M7/M8 and tasks T35/T38/T39, the code at 520c8a5 (schema v8), live read-only checks of Plex, Radarr, Sonarr, Seerr, Tautulli, Kometa and Maintainerr on 2026-12-05 (§6.1)
---

# Plan: resurfacing unwatched titles already on Plex

## 1. Approach

**One extra step after the cycle, in the engine.** `run_cycle` stays as it is: it picks the new titles exactly as today. After it returns, a new module, `resurface.py`, takes the same snapshot and the cycle's own per-library taste profiles and scoring constants. It builds the pool of titles already on Plex that pass R1 and scores them the way owner pins are already scored outside the candidate pool (`score.score_pins`: same `_score`, same lane norms, so no other title's score moves). Then it chooses one title for the library whose turn it is in the 7-week rotation. After the new picks are added, the engine **adds one Radarr/Sonarr tag** (`resurfaced`) to that title's existing entry with the bulk editor endpoint and records it. Kometa's four twosclub entries also select that tag (a one-time [OPS] change), so the title shows up in the same row at the next Kometa run.

**Recorded as a `recommendation` row with `kind = 'resurfaced'`.** v9 adds `recommendation.kind TEXT NOT NULL DEFAULT 'new'`, plus three small tables for what is specific to resurfacing (§2.2). Because the row is a normal recommendation, the digest, the Discord answers (`feedback.rec_id`), DMs, the why page, the newest-10 rotation and conversion tracking (R-S1) all work through their existing paths. Because `db.recommended_keys()` reads every row, R1.4 ("never an engine pick") and R1.5 ("at most once, ever") are the same check. Every reader that means "the engine's downloads" filters `kind = 'new'` (§2.9; there are about 15, listed in T15 and T16).

**R-S4 holds by construction.** Resurfacing runs after `run_cycle`, on copies of its candidates, and never feeds anything back into it. The golden fixture and replay of new picks don't change. A test runs the cycle with resurfacing on and off and compares the captures with `golden.json`.

### Alternatives rejected

| Alternative | Why not |
|---|---|
| **Resurfacing inside `run_cycle` / `score_lane`** (lift `already_have` for one slot) | It would tangle the new picks' selection with the extra slot and put R-S4 at risk on every future change to scoring. As a separate step after the cycle, R-S4 is structural and the golden test stays the guard. |
| **A separate `resurfaced` table instead of `recommendation` rows** | The digest (`digest_pick.rec_id`), answers (`feedback.rec_id`), DMs (`watch_event.rec_id`), the why page, rotation and conversion are all keyed on `recommendation.id`. A parallel table would duplicate each of them. It would also need its own "at most once" check. Cost: an estimated 3–4 extra tasks and two code paths to keep in step. The price of the chosen design is the `kind` filter in readers, which tests can enforce. One consequence goes to the owner as decision 3. |
| **Resurfaced candidates in the `candidate` / `candidate_seed` tables** | Their primary key `(run_id, lane, media_type, tmdb_id)` collides: a title on the server is often also a new-pick candidate dropped as `already_have` in the same lane. The resurfaced lineage would overwrite it, or the insert would fail. Replay, the scoreboard (`has_lineage`), the runs page and the explainer all read `candidate`. Separate tables (`resurface_candidate`) keep both sets of lineage intact. |
| **Leaving Soon from Maintainerr's API** | It would add a service, a key and a failure mode to the engine. Maintainerr's collections are ordinary Plex collections named `<Library> - Leaving Soon` (verified, §6.1), which the engine already reads through Plex. |
| **Collection membership from the `Collection` tags in section listings** | Plex list views may truncate tags. The listing showed at most 2 per item, so whether it truncates couldn't be ruled out. Each relevant collection's `/children` is complete and costs about 10 calls a run. |
| **R1.3 from the snapshot's plays only** (the 730-day `history.days` window) | 44% of Tautulli's plays (about 8,400 of 17,500) are older than 730 days (verified). Most eligible titles are older than that, so the window would resurface titles people watched in 2023–2024. Collect also reads the pre-window history, keeping only "who started what" (§2.3). |
| **Marking by `PUT /api/v3/movie/{id}` with the full body** | A full-body PUT rewrites every field and can race a Radarr refresh. The editor endpoint changes only the fields sent (all nullable in the v3 schema, verified). It is the same call `rotate` already makes for `recommended-past`. |
| **Changing the Plex added date so the title sorts first in the row** | It would reset Maintainerr's countdown (its "added > 90 d" rules use Plex's added date), which breaks R3.6's "nothing". It would also write to Plex. The row position goes to the owner instead (decision 1). |

## 2. Design

### 2.1 Modules

| Module | Change |
|---|---|
| `db.py` | `SCHEMA` v9 (§2.2). v4–v8 untouched. |
| `config.py` | `Resurface` section (§2.10), validated: `per_week` 0–2, `rotation` = 7 known lanes. |
| `lineage.py` | `ENGINE_SECTIONS` gains `"resurface"` (replay uses the run's own settings). `recorded_picks`/`recorded_titles` read `kind = 'new'` rows only. `record_baseline` leaves `resurfaced`/`resurfaced-past` movies out of the `pmm` group and records how many moved (R6.3). |
| `clients/plex.py` | `collections(section_id)`, `collection_items(rating_key)`, `home_hubs(section_id)` (`/hubs/sections/{id}/manage`, verified on 1.43.6). |
| `clients/tautulli.py` | `history_before(section_id, before)` (the `before` filter, verified). |
| `collect.py` | Additive snapshot fields (§2.3). A failure there sets `resurface_inputs_error` and never fails the collect. |
| `score.py` | Two filter helpers extracted from `score_lane` with no change of order or behaviour (`quality_drop_cheap`, `quality_drop_details`), shared with resurfacing (R1.7). The golden test guards this. |
| `pipeline.py` | `LaneResult.norms` (observation only: the lane constants `score_lane` already computes). |
| `resurface.py` (new) | Pure: `eligible(snap, ctx) -> Pool` (R1, counts per rule), `score_pool(...)` (R2.3), `choose(...)` (rotation, R2.2/R2.4/R2.5), `Outcome`, `render_section(outcome)` (R6.4), `display_source`, `requesters(snap, key)`. No DB writes, no Arr calls. Its TMDB reads go through the run's recorder. |
| `resurface_store.py` (new) | Write helpers that take a `conn` (run inside `FeedbackStore.write_now`): `record_run`, `record_candidates`, `record_pick`, `mark_unmarked`; reads: `cycle_start(conn)`, `resurfaced_rows(conn)`, `eligible_history(conn)`. |
| `act.py` | `mark_resurfaced(cfg, outcome, radarr, sonarr, db, run_id)`: re-check, tag, verify, record (§2.6). Never `add`, never `search`. |
| `lifecycle.py` | Per-kind rotation tags; no TV promotion for resurfaced rows; `withdraw_resurfaced` (kids label, block rule, orphan tag) (§2.6). |
| `cli.py` | `run_once` / `cmd_dry_run` / `cmd_topoff` wiring (§2.10), Kuma suffix, `baseline_groups` gets the resurfaced group and moved-out counts. |
| `explain.py` | A resurfaced rec reads `resurface_candidate` and seeds from its JSON. A new `KEYS` entry, `resurface` ("not resurfaced" for others). Replay also recomputes and compares the resurfaced choice (R2.6). |
| `reasons.py` | `resurfaced_display_reason(requesters, seeds, stored, ...)`: the "Requested by" line, R4.2/R4.3/R4.4. `pick_reason` dispatches on `kind`. |
| `feedback/digest.py`, `feedback/digest_render.py` | The resurfaced row is claimed `playable` with its Plex rating key. Header, "ALREADY ON PLEX" group, cap of 8 (§2.8). |
| `console/metrics.py`, `views_picks.py`, `views_explain.py`, `graph.py`, `views_feedback.py`, templates | Labels, filter, own scoreboard rows, R-S5 split (§2.9). |
| `explainer/service.py` | Written explanations skip `kind = 'resurfaced'` in this version (its facts assume a download). Noted on the why page. |
| `preview.py` | Before/after resurfaced choice in the rules preview (R7.2). `prune_previews` also deletes the preview's resurface rows. |

### 2.2 Schema v9 (engine and console; additive)

```sql
-- v9: resurface (engine + console; additive). v8 is frozen from the tv-feedback deploy (afdcfeb).
ALTER TABLE recommendation ADD COLUMN kind TEXT NOT NULL DEFAULT 'new';   -- new | resurfaced
CREATE TABLE resurface_run (                -- one row per run that evaluated resurfacing (run, dry-run, preview)
    run_id          INT  NOT NULL PRIMARY KEY,
    enabled         INT  NOT NULL,          -- the switch at run time (0 = shadow: chosen and reported, never marked)
    per_week        INT  NOT NULL,
    cycle_start     INT  NOT NULL,          -- rotation position this run started from (0..6)
    cycle_next      INT  NOT NULL,          -- where the next live run starts (only live, marked runs advance it)
    outcome         TEXT NOT NULL,          -- chosen | none | off | shadow | inputs_missing | kids_unknown
                                            -- | blocks_unknown | failed | mark_failed | topoff
    pool            TEXT NOT NULL,          -- JSON per library: {arr_managed, eligible, drops: {rule: n}}; not_in_arr
    inputs          TEXT,                   -- JSON: what replay needs beyond run_input (cycle_start, settings)
    detail          TEXT                    -- error type or note, never a response body
);
CREATE TABLE resurface_candidate (          -- the eligible pool per run and library: R-S2 runners-up, why page
    run_id          INT  NOT NULL,
    lane            TEXT NOT NULL,
    media_type      TEXT NOT NULL,
    tmdb_id         INT  NOT NULL,
    title           TEXT,
    year            INT,
    score           REAL,
    rank            INT,                    -- 1-based within (run, lane)
    outcome         TEXT NOT NULL,          -- chosen | eligible
    source          TEXT NOT NULL,          -- request | pmm | other
    plex_added_at   REAL,
    features        TEXT,                   -- JSON
    reason          TEXT,
    main_genre      TEXT,
    genres          TEXT,                   -- JSON list
    seeds           TEXT,                   -- JSON [{seed_tmdb_id, direction, weight}]
    PRIMARY KEY (run_id, lane, media_type, tmdb_id)
);
CREATE INDEX resurface_candidate_title ON resurface_candidate (media_type, tmdb_id);
CREATE TABLE resurface_pick (               -- one row per resurfaced recommendation
    rec_id          INT  NOT NULL PRIMARY KEY,
    run_id          INT  NOT NULL,
    cycle_pos       INT  NOT NULL,          -- rotation position used
    lane_wanted     TEXT NOT NULL,          -- the rotation's library that week (differs when it was skipped)
    source          TEXT NOT NULL,          -- request | pmm | other
    requested_by    TEXT,                   -- JSON list of Plex user ids in request order (names resolved at display)
    plex_rating_key TEXT,                   -- Watch on Plex from the first post (R5.4)
    plex_added_at   REAL,                   -- days on the server = run start - this
    maintainerr     TEXT,                   -- at pick: kept_label | kept_collection | unprotected (never leaving_soon: R1.9)
    marked_at       REAL NOT NULL,
    unmarked_at     REAL,                   -- moved to resurfaced-past
    unmarked_why    TEXT                    -- rotation | kids | block | entry_gone
);
```

Conventions as in v3–v8: `NOT NULL` keys as `INT` (no rowid aliases), no `CHECK`s, and free-text status values listed in comments. `kind` is `NOT NULL DEFAULT 'new'`, so the deployed engine (`65b652f`) and console (`afdcfeb`), which insert by column name, keep writing `new` rows (verified: no positional inserts into `recommendation` in `src/` or `tests/`). For a resurfaced row: `status = 'imported'`, `imported_at = added_at = marked_at`, `arr_id` = the existing entry, `sources = ["resurface"]`. Size: about 100–150 `resurface_candidate` rows a week (§6.1 pool sizes).

### 2.3 Snapshot additions (`collect.py`, additive)

| Field | From | Used by |
|---|---|---|
| `library[*][i].added_at` | Plex `addedAt` (in the section listing, verified) | R1.2, days on the server |
| `sonarr[i].s1_files`, `s1_total` | Sonarr `seasons[1].statistics.episodeFileCount` / `totalEpisodeCount` (verified on 4.0.20) | R1.1 "all of season 1 playable" (files ≥ total > 0); the TV finish rule in R-S2 |
| `requests[i].plex_id`, `display_name` | Seerr `requestedBy.plexId` / `displayName` (verified present on every request) | R4.2, source = request |
| `collections` | Per section: every collection's title and `home` flag (`/hubs/sections/{id}/manage`: `promotedToOwnHome` or `promotedToSharedHome`). Members (`/library/collections/{rk}/children`) only for Leaving Soon, personal "Movies for …" and Home-pinned collections | R1.8, R1.9, R1.10, Maintainerr state |
| `labels.keep` | `labelled_items(section, "maintainerr_keep")` rating keys | Maintainerr state (display only) |
| `started_before_window` | `[media_type, tmdb_id]` with any play ≥ `resurface.started_pct` (10) before `history_after`, from Tautulli `get_history before=` per section, resolved with the same `Resolver` | R1.3 over Tautulli's whole history (it starts 2022-09-22) |
| `resurface_inputs_error` | set when any of the above fails | the slot is off that week: `inputs_missing` (fail closed, R1.9 is a guarantee) |

`plays` and everything the profile reads are unchanged, so new picks don't move. The first run resolves about 8,400 older plays: most hit `id_map`, the rest go through the provider (§6, risk 5).

### 2.4 Eligibility (R1), cheapest first

Library = the Plex section the item is in (movies→`movie`, tv→`tv`, anime→`anime_tv`, anime_movies→`anime_movie`). A title in two sections is checked on both rating keys and kept in the lowest section id.

| # | Rule | Data | Drop name |
|---|---|---|---|
| R1.1 | In a configured section with a TMDB id (Guid, else Sonarr by TVDB); a Radarr entry with a file, or a Sonarr entry with S1 files ≥ S1 total > 0 | snapshot `library`, `radarr`, `sonarr` | `not_in_arr` (counted and reported per library), `no_file`, `s1_incomplete` |
| R1.2 | `added_at` at least `min_days_on_server` (30) before the run date | `added_at` | `too_new` |
| R1.4/R1.5 | Not in `recommended` (every `recommendation` row, both kinds; the same set the cycle used), and the Arr entry doesn't carry `recommended`, `recommended-past`, `resurfaced` or `resurfaced-past` | run inputs, tags | `picked_before`, `resurfaced_before` |
| R1.3 | No play ≥ 10% of the movie, or of any episode, in `plays` or `started_before_window` | snapshot | `started` |
| R1.6 | Not kids-labelled. If `snap["kids"]` is None, nothing is resurfaced that week | `kids` | `kids` / outcome `kids_unknown` |
| R1.9 | Not a member of a collection whose title contains `Leaving Soon` | `collections` | `leaving_soon` |
| R1.10 | Not a member of a collection whose title starts with `Movies for ` | `collections` | `personal_collection` |
| R1.8 | Not a member of any Home-pinned collection other than our own (title contains `twosclub`) | `collections` | `on_home` |
| R7.3 | Not blocked by an owner rule. Unknown blocks (`pick is None`) mean nothing is resurfaced, the same fail-closed rule as the adds | `PickRules.blocks` | `owner_block` / outcome `blocks_unknown` |
| R1.7 | `adult`, `excluded_genre`, `too_few_votes`, `low_rating` (the extracted cheap helper on TMDB details), then `tmdb_missing`, `adult`, `excluded_keyword`, `short` (movies). Shows: `season1_aired` | TMDB details (cached, archived) | the existing names |

`watched`, `already_have`, `lane_mismatch`, `mid_franchise` and `not_released` don't apply. R1.3 replaces `watched` for this slot (R1.7 points to it). The library is where the file actually is, a title on the server is its own franchise part, and it's playable. The source is `request` if there's a Seerr request for the key that wasn't declined (status ≠ 3), else `pmm` if tagged so, else `other`.

### 2.5 Scoring and choice (R2)

- **Scoring (R2.3):** for each eligible title in library L, if the cycle's L lane saw it (`all_candidates`, overflow included), a copy keeps its forward seed edges (as `score_pins` copies). Otherwise it's built with `pin_candidate`. The copy gets `sources = {"resurface"}`, then `_reverse_affinity`, then `_score(c, d, lane.norms, lane.profile, cfg, today)`. Nothing in `LaneResult` is mutated (a test deep-compares before and after). A lane the config doesn't run (`cap <= 0`) has no profile and is treated as empty. Feedback multipliers don't exist yet: T35 must apply them here too (hand-over, T17).
- **Reason:** `score.reason_for`'s seed line when there are seeds. Otherwise the quality line "Highly rated <genre> from the <decade>s", forced for the `resurface` source (R4.4). Never "trending", "new" or anything about being unwatched (R4.3).
- **Ranking:** `(-score, tmdb_id)` within a library, the same tie rule as new picks. No MMR (one title per library).
- **Rotation (R2.2):** `rotation = [movie, tv, movie, anime_tv, movie, tv, anime_movie]`. `start` = the latest live run's `resurface_run.cycle_next` with outcome `chosen` or `none` (default 0). For each of `per_week` slots: try positions `start, start+1, …` (mod 7). The first library with an eligible title that isn't the same title as, or in the same TMDB collection as, one of this run's new picks (R2.4) or the other slot's choice wins, and `start` = that position + 1. `cycle_next` = the final `start`. If no library has one: outcome `none`, `cycle_next = cycle_start`, and the report shows the counts (R2.5). Over 7 runs where every library has candidates, the counts are 3/2/1/1 (tested).
- **Which runs advance it:** only live runs (`schedule`, `manual`) whose title was marked, or that found none. Dry runs, previews, shadow runs (switch off) and `mark_failed` runs leave it alone, so a failed week keeps its library's turn. `topoff` never resurfaces (R2.1).

### 2.6 Marking, rotation and withdrawal (R3, R1.6, R7.3)

`act.mark_resurfaced`, live runs only, after `add_picks`:
1. `GET /api/v3/movie/{id}` (or `/series/{id}`): the entry still exists, has the same TMDB id and still has a file (S1 files for shows), and carries no engine tag. If not: outcome `mark_failed` (reason `entry_gone` / `no_file` / `tagged`), nothing recorded (R3.7).
2. `tag_id("resurfaced", create=True)`, then `PUT /api/v3/{movie|series}/editor {ids: [id], tags: [tid], applyTags: "add"}`. Only ids, tags and `applyTags` are sent. Every other editor field is nullable and left out (v3 schema verified, §6.1).
3. `GET` again and compare `monitored`, `qualityProfileId`, `path`/`rootFolderPath`, the seasons' `monitored` flags, and that the tag set equals the old set plus `resurfaced` (R3.2). A mismatch is logged and reported loudly, but the title stays marked (the tag did go on). Undoing it automatically could do more harm than the diff.
4. One `write_now`: the `recommendation` row (`kind = 'resurfaced'`), `resurface_pick`, and the `resurface_run` outcome `chosen`.
5. Any `ApiError` or unexpected shape: outcome `mark_failed`, the run continues (R7.4). The order is Arr first, then the DB. A tag that went on without a row (the DB write failed) is found by the orphan sweep below at the next run.

`lifecycle.update`, at the start of every live run:
- **Rotation (R3.4):** `rotate` groups all rows by lane, sorted by `imported_at` (a resurfaced row's is its `marked_at`), and keeps the newest `collection_size`. Retiring a `new` row moves `recommended` → `recommended-past` as today. Retiring a `resurfaced` row moves `resurfaced` → `resurfaced-past` and sets `unmarked_at` / `unmarked_why = 'rotation'`. Nothing is deleted.
- **Conversion (R-S1):** unchanged for resurfaced rows (movie finish ≥ 50% within 60 days; a show's S1 half rule). On conversion a resurfaced show is **not promoted**: no monitoring change, no search (R-S3, non-goals). The event detail says why.
- **`withdraw_resurfaced`** (after rules load, before choosing; live runs): currently tagged resurfaced titles whose key is now kids-labelled (R1.6) or blocked (R7.3) are moved to `resurfaced-past` early (`unmarked_why` `kids`/`block`). An entry tagged `resurfaced` with no `resurface_pick` row is an orphan: the tag is removed and reported. A recorded title whose Arr entry is gone gets `entry_gone` (no Arr call).

Kometa change ([OPS] T18): in the four twosclub entries, `radarr_taglist: recommended` becomes `radarr_taglist: recommended, resurfaced`, and the same for `sonarr_taglist`. Kometa 2.5.3-build32's taglist builder selects items with **any** of the listed tags, and a label that doesn't exist yet adds nothing (verified in the container's `modules/radarr.py`/`sonarr.py`). So the change is harmless before the first resurfacing and can go first.

### 2.7 Reasons (R4)

`reasons.resurfaced_display_reason(requesters, seeds, stored, max_len=80, measure)`:
- No requester: `display_reason(seeds, stored)`, exactly as for new picks. That gives "Because Sam and 3 others finished X" when the top seed has finishers, else the engine's stored line.
- Requesters: the prefix is "Requested by <first>" or "Requested by <first> and N others". The taste part follows after " · " with a lower-case "because", and is shortened first (R4.2): it's budgeted at `max_len - measure(prefix) - 3`. If fewer than 12 characters are left, the taste part is dropped. If the prefix alone doesn't fit, the name is shortened. Names come from requester Plex ids (`requests.plex_id`, request order, declined left out) through `lineage.display_names` (the same precedence as every other viewer name), else Seerr's `display_name`. Plain text, escaped by the digest as today (never a mention).
- The full, unshortened text is what the console and (later) the Plex summary show.
- R4.3 is enforced by a test over every template the slot can produce: none contains "unwatched", "nobody", "still", "sitting", "haven't" or "no one".

### 2.8 Digest (R5, amends M6.1/M6.4/M6.5/M6.7)

- **Claim:** `_claim` reads `recommendation.kind` and `resurface_pick.plex_rating_key`. A resurfaced row is inserted `status = 'playable'` with that `rating_key`, so `content()` gives it the Watch on Plex link from the first post. If the server's machine id isn't cached yet, the status reads "On Plex" without a link, never "On its way" (R5.4). The status loop already checks playable keys with no time limit: a deleted title becomes "No longer on Plex" (R3.6, R5.4), unchanged code.
- **Render:** `DigestPick.resurfaced`. `shown_picks` shows every resurfaced row (at most 2) in a last group, "Already on Plex", with " · <Library>" on the title line. New picks fill the remaining `8 - n` slots by score, and the rest go into "+N more" (R5.3). Header: `… · 7 new titles · 1 already on Plex`, or exactly today's header when there's none (R5.1). A run with only a resurfaced title qualifies already (`EXISTS recommendation WHERE run_id`) and posts "0 new titles · 1 already on Plex".
- Limits re-checked by test for the worst case: 8 rows with the longest title, library suffix and reason → ≤ 27 components and < 4,000 characters (the existing budget, since the title line has a 90-character cap and the suffix is at most 15).

### 2.9 Owner view and measurement (R6)

- **Labels and filter (R6.1):** picks list (`?kind=resurfaced`), run page, lineage graph (node label "Already on Plex"), preview and run report. The why page gets the `resurface` block from `explain`: source, requesters (owner console: names), days on the server, Maintainerr state at the pick, the library the rotation asked for, runners-up from `resurface_candidate`. The "written explanation" area says it isn't generated for resurfaced titles yet.
- **Scoreboard (R6.2):** every existing group reads `kind = 'new'`. A new section, "Already on Plex", shows two rows with counts and "too few to read" under 10 resolved:
  - **R-S1:** resurfaced rows by the scoreboard's own `_rate` (converted / not converted; "Seen it" isn't a miss).
  - **R-S2 concurrent:** written weekly by the engine into kv `resurface_baseline_concurrent` (like `record_baseline`). Population: titles in `resurface_candidate` with outcome `eligible`, each counted once at its first eligible live run, minus any resurfaced within its 60-day window. A hit means finished within 60 days of that run, by the same rules as conversion: movie ≥ 50%; show: one viewer reached half of S1, with S1 size from the snapshot.
  There's no historical (pre-launch) baseline (owner decision 2): R-S2 is readable about 60 days after launch, and the section says so until then. The section also notes R-S1's handicap: the resurfaced title sorts last in its row (decision 1).
  Both rows show a movies-only line as well, so like is compared with like (checklist, T25 lesson).
- **Baseline groups (R6.3):** `baseline_groups` adds "resurfaced (already on Plex)" (tags `resurfaced`, `resurfaced-past`) and takes those out of `kometa (pmm tag)` and `other (requests)`, keeping them out of `recommended (this engine)`. The output lists `moved_out` per group. `record_baseline` does the same for the scoreboard's live pmm baseline and stores the moved count.
- **Run report (R6.4):** a "Resurfaced" section: the choice with library, reason, source, days on the server and Maintainerr state, or "none" (or the off/failed outcome) with pool size and per-rule drop counts per library, `not_in_arr` included. Shadow runs say "switch off: would have resurfaced X".
- **Feedback (R6.6, R-S5):** answers are stored as today (rec_id). `/feedback` and the scoreboard's "Seen it" column split them by `kind`.
- **Doesn't steer downloads (R6.5):** nothing reads resurfaced outcomes into the new picks today. T35 must exclude `kind = 'resurfaced'` from multiplier inputs (amendment, T17). Viewers' plays of resurfaced titles still feed the profile like any play (no code).
- **Collection summary (R3.5):** depends on console-feedback T38 (not built). Amendment: "current picks" = rows tagged `recommended` **or** `resurfaced`, each with its display reason. T39 edits the same four Kometa files, so whichever runs second rebases on the other.

### 2.10 Switch, dry runs, safety (R7)

```yaml
resurface:
  enabled: false            # owner switch (R7.1). false = shadow: chosen and reported, never marked
  per_week: 1               # 0..2; 0 = off
  min_days_on_server: 30    # R1.2
  started_pct: 10           # R1.3
  rotation: [movie, tv, movie, anime_tv, movie, tv, anime_movie]
  tag: resurfaced
  past_tag: resurfaced-past
  leaving_soon_match: "Leaving Soon"   # contains
  personal_prefix: "Movies for "       # starts with
  own_collection_match: "twosclub"     # contains; skipped in the Home-row rule
  exempt_collections: ["Asian Cinema", "MyAnimeList Top Movies"]   # Maintainerr state on the why page only
```

- Read at engine start, like every other setting. A change applies after an engine restart outside the Monday run (decision 4). With `enabled: false` the weekly run still computes and reports the choice (`shadow`). `per_week: 0` computes nothing.
- **`run_once` order:**
  1. preflight, collect, lifecycle (with per-kind rotation);
  2. load rules, then `withdraw_resurfaced`;
  3. `run_cycle`;
  4. `resurface.select(...)` while the TMDB recorder is still set, so replay has every response;
  5. `add_picks`;
  6. `mark_resurfaced`;
  7. lineage, archive, baselines (including `record_resurface_baseline`), owner rules, report.

  Steps 2, 4 and 6 are each wrapped. A failure becomes an outcome plus a report line plus a Kuma suffix ("; resurfacing failed"), with status `up`, like other partial failures. It never fails the run or blocks the adds (R7.4).
- **Dry runs (`dry-run`, `run --dry-run`) and the preview (R7.2):** these compute and show the choice and write only local rows (`resurface_run`, `resurface_candidate`). `cmd_dry_run` never calls preflight, so it makes no tag call at all. `resurface.select` has no Arr client.
- **R2.6 replay:** `explain.replay` reruns `resurface.select` from the snapshot, `run_input.inputs.recommended`, the stored `resurface_run.inputs` (cycle start, settings), the recorded owner rules and the archive. It compares the chosen keys. `ReplayResult` gains `resurface: {recorded, replayed}`. A run from before v9 shows "not recorded".

## 3. Spec traceability

| Criterion | Tasks | Tests (main ones) |
|---|---|---|
| R1.1 | T3, T4, T6 | `test_snapshot_s1_counts`, `test_not_in_arr_counted`, `test_s1_incomplete_dropped`, `test_tvdb_only_show_matched` |
| R1.2 | T4, T6 | `test_added_at_in_snapshot`, `test_too_new_boundary_30_days` |
| R1.3 | T3, T4, T6 | `test_history_before_paged`, `test_started_before_window_resolved`, `test_started_10pct_any_episode`, `test_below_10pct_is_browsing` |
| R1.4, R1.5 | T1, T6, T8 | `test_recommended_keys_include_resurfaced`, `test_past_pick_never_eligible`, `test_resurfaced_once_even_after_readd`, `test_engine_tag_on_entry_drops` |
| R1.6 | T6, T9 | `test_kids_dropped`, `test_kids_unknown_fails_closed`, `test_kids_label_gained_withdraws` |
| R1.7 | T5, T6 | `test_golden_unchanged_after_extract`, `test_quality_filters_shared`, `test_watched_drop_replaced_by_started` |
| R1.8 | T3, T4, T6 | `test_home_hubs_parsed`, `test_on_home_dropped_except_own_row` |
| R1.9 | T4, T6 | `test_leaving_soon_dropped`, `test_collections_unreadable_inputs_missing` |
| R1.10 | T6 | `test_personal_collection_dropped`, `test_sources_request_pmm_other`, `test_declined_request_not_a_request` |
| R2.1 | T7, T10 | `test_one_per_run_default`, `test_topoff_never_resurfaces`, `test_manual_run_resurfaces` |
| R2.2 | T7 | `test_rotation_3_2_1_1_over_7`, `test_empty_library_skips_and_continues`, `test_cycle_not_advanced_by_dry_shadow_or_mark_failed` |
| R2.3 | T5, T7 | `test_scored_with_lane_norms`, `test_forward_edges_from_pool_copy`, `test_ties_by_tmdb_id`, `test_no_lane_result_mutation` |
| R2.4 | T7 | `test_not_same_title_or_tmdb_collection_as_new_pick` |
| R2.5 | T7, T10 | `test_none_eligible_reports_counts`, `test_run_proceeds_without_choice` |
| R2.6, R-S4 | T7, T11 | `test_cycle_identical_on_off_matches_golden`, `test_replay_reproduces_resurfaced`, `test_replay_pre_v9_not_recorded` |
| R3.1 | T8, T9 | `test_never_tagged_recommended`, `test_rotation_tags_per_kind` |
| R3.2, R-S3 | T8 | `test_editor_put_tags_only`, `test_no_add_no_search_no_monitor` (fake Arr allows only GET + editor PUT), `test_post_check_diff_reported` |
| R3.3 | T18, T20 | [OPS] Kometa check after Monday 15:15 |
| R3.4 | T9 | `test_resurfaced_counts_toward_newest_10`, `test_rotated_out_gets_past_tag_and_unmarked_at`, `test_nothing_deleted` |
| R3.5 | T17 (T38 amendment) | (console-feedback T38's tests) |
| R3.6 | §6 (verified), T13 | `test_deleted_resurfaced_shows_no_longer_on_plex` |
| R3.7 | T8 | `test_mark_failure_not_recorded_stays_eligible`, `test_orphan_tag_swept` |
| R4.1, R4.4 | T7, T12 | `test_seed_reason_same_template`, `test_fallback_quality_line_never_empty` |
| R4.2 | T4, T12 | `test_requested_by_first_and_n_others`, `test_taste_shortened_first`, `test_name_plain_text_escaped`, `test_display_names_precedence` |
| R4.3 | T12 | `test_no_negative_social_proof_any_template` |
| R5.1 | T13 | `test_header_counts_new_then_resurfaced`, `test_header_unchanged_without`, `test_zero_new_one_resurfaced_posts` |
| R5.2 | T13 | `test_already_on_plex_group_last_with_library` |
| R5.3 | T13 | `test_cap_8_resurfaced_always_shown`, `test_worst_case_limits` |
| R5.4 | T13 | `test_watch_link_from_first_post`, `test_no_machine_id_on_plex_text`, `test_never_on_its_way` |
| R5.5 | T13 | existing digest suite unchanged |
| R6.1 | T11, T14 | `test_explain_resurface_block`, `test_picks_filter_kind`, `test_graph_label`, `test_why_page_no_written_explanation_note` |
| R6.2 | T15 | `test_scoreboard_excludes_resurfaced`, `test_already_on_plex_rows_with_counts`, `test_movies_only_lines`, `test_scoreboard_notes_row_position_handicap` |
| R6.3 | T15 | `test_baseline_groups_resurfaced_moved_out`, `test_record_baseline_pmm_excludes_resurfaced` |
| R6.4 | T10 | `test_report_resurfaced_section_chosen_none_off_failed` |
| R6.5 | T9, T17 | `test_resurfaced_show_converted_not_promoted`; T35 amendment |
| R6.6, R-S5 | T13, T14 | `test_answers_on_resurfaced_stored`, `test_feedback_page_split_by_kind` |
| R7.1 | T2, T10 | `test_config_bounds`, `test_shadow_when_disabled`, `test_per_week_zero_computes_nothing` |
| R7.2 | T10, T16 | `test_dry_run_no_arr_calls`, `test_preview_shows_resurfaced_change` |
| R7.3 | T6, T9 | `test_block_keeps_out`, `test_block_added_withdraws`, `test_blocks_unknown_no_resurface` |
| R7.4 | T10 | `test_select_crash_isolated`, `test_mark_crash_isolated`, `test_kuma_suffix` |
| R-S1 | T9, T15 | `test_resurfaced_conversion_window` |
| R-S2 | T15 | `test_concurrent_baseline_once_per_title`, `test_scoreboard_rs2_pending_until_readable` |

## 4. Test strategy

- **No network in tests**, as everywhere. Fakes:
  - `FakeTmdb` from `cycle_fixture` (extended with details for the on-server titles);
  - a fake Plex with collections, children, hubs and labels;
  - a fake Tautulli with `before`;
  - a recording fake Radarr/Sonarr that **fails the test on any POST to `/movie`, `/series` or `/command`, and on any PUT other than the editor's** (R-S3);
  - a fake Seerr.

  All names, ids and tokens are invented.
- **Golden:** `golden.json` is never regenerated. `test_pipeline_golden.py` keeps passing after T5's extraction. A new test runs `run_cycle` plus `resurface.select` with resurfacing on and compares `capture(results)` with the golden file (R-S4). A new synthetic snapshot (`cycle_fixture.resurface_world()`) adds library items with `added_at`, collections, Sonarr S1 counts and older plays to the same world, without changing `snapshot()`.
- **Replay:** in-memory DB, a full `run_once` with fakes (`trigger=manual`), then `explain.replay`: picks and the resurfaced choice are `same`. Also: a pre-v9 run replays new picks and shows the resurface as "not recorded".
- **Schema:** `test_v8_to_v9_on_fixture_db`, `test_v9_idempotent`, `test_engine_v8_code_runs_on_v9` (an 8-entry `SCHEMA` returns early and inserts `new` rows), `test_premigration_copy_pre_v9`. The `user_version` assertions in existing tests move to 9.
- **Production SQLite:** before the deploy, the full suite runs inside the production image on nuc8-2 (SQLite 3.46, the checklist's version-drift line), as tv-feedback did in `520c8a5`.
- **Live, read-only (rehearsal, T19):**
  - `recommender -c <prod-copy config> dry-run --fresh` on nuc8-2 against a copy of `engine.db`, with `resurface.enabled: true`. `cmd_dry_run` never calls preflight or Arr writes. Expect: a "Resurfaced" section with a plausible choice; pool counts close to §6.1's estimate; `started_before_window` resolved for at least 95% of older plays (reported).
  - `recommender replay <that run>`: same.
  - GET the chosen title's Radarr/Sonarr entry to confirm it's tag-only-eligible (no engine tag).

  Nothing in the rehearsal writes to Plex, Radarr, Sonarr, Seerr or Kometa.

## 5. Deployment and ops

- **Where:** unchanged services. The engine (`media_plex-recommender`, nuc8-2, 256 MB) does selection, marking and rotation. The console (`media_plex-recommender-console`, nuc8-2, 384 MB) does the digest, pages and preview. Both are built from the same commit. Memory: the extra snapshot fields come to about 2–3k keys and some lists (tens of kB); the pre-window Tautulli read is about 8.4k rows held briefly in collect (a few MB). No new limits.
- **Secrets (names only, in nuc8-1's `.env`):** no new ones. The engine already has `PLEX_TOKEN`, `RADARR_API_KEY`, `SONARR_API_KEY`, `SEERR_API_KEY`, `TAUTULLI_API_KEY`, `TMDB_API_KEY`.
- **Writes to live systems:** only the Radarr/Sonarr editor PUT (one tag added per week, one tag swap at rotation) and tag creation (`resurfaced`, `resurfaced-past`) in live runs. Radarr/Sonarr housekeeping deletes unused tags (inferred from `recommended-past` being absent, §6), and `tag_id` recreates them on use. No Plex writes, no Seerr writes.
- **Exposure:** none new. The console stays LAN/Tailscale only.
- **Monitoring:** the Kuma push message gains "; resurfacing failed" or "; resurface off (inputs missing)" when relevant, with status `up` (partial failure, same as owner-rule notes). The report and the console run page show the outcome. No new `/healthz` condition: resurfacing is weekly, and the digest's existing health covers posting.
- **Backups:** `engine-backup-<date>-pre-v9.db` plus an off-node copy before the first v9 process starts. The process also writes `engine.db.pre-v9`. The nightly dump covers the rest. Kometa: copy the four files to `~/backups/kometa-<date>-resurface` on nuc8-1 before editing.
- **Order (start-up style: one go-ahead per deploy, short checklist):**
  1. **T18 [OPS] Kometa** (any day, not 03:15/15:15). Harmless before the tag exists.
  2. **T19 [OPS] Console, then engine**, from the same commit, not between about 09:45 and 11:00 Chicago on Monday. `resurface.enabled: false` (shadow). The console goes first, so a digest never meets a resurfaced row with the old renderer. The engine jumps from `65b652f` to `main` (engine-side changes since then are small: CLI commands, 4 lines in lifecycle, clients), after the rehearsal above.
  3. **The first Monday in shadow:** the owner reads the report's "Resurfaced" section.
  4. **T20 [OPS] Switch on:** `enabled: true` in nuc8-2's `config.yaml`, engine restart (not during a run). The next Monday: check that the tag went on and nothing else changed (GET before/after), the title is in the row after 15:15, the digest group has a link, and the scoreboard section shows 1 pending. Then an ops-log entry.
- **Rollback:** console → `afdcfeb`, engine → `65b652f` (both run on v9: additive). **Before** pinning the old engine: `UPDATE recommendation SET status = 'rollback_hold' WHERE kind = 'resurfaced' AND status = 'imported'`. The old lifecycle would otherwise promote a converted resurfaced show (monitor all seasons and search, an R-S3 breach), and it would never rotate `resurfaced` out. Remove `resurfaced` tags with the editor (or leave them for Kometa to keep showing). The old console would show a resurfaced row as a new pick: roll back the console only together with the engine, after the week's digest is closed or deleted.

## 6. Risks and unknowns

| # | Risk | Status |
|---|---|---|
| 1 | **The resurfaced title sits at the end of the row.** Kometa orders the twosclub rows by Plex added date, newest first (the Movies row's 10 children are in exact `addedAt` desc order; `collectionSort` custom). A title that's been on the server 30+ days always sorts after the new picks, often off-screen on a TV. `collection_order` allows only `release`, `alpha`, `custom` and custom sorts, and `custom` can't be used with taglist builders. That handicaps R-S1 against new picks, though R-S2 (no row at all) is still the fair comparison | **Verified** → decision 1 |
| 2 | **The pool is smaller and older than the spec expects.** Before R1.7's filters (live, 2026-12-05): Movies about 69 (median 469 days on the server, 26 under 90 days), TV about 6, Anime about 7, Anime Movies about 32 (median about 3.5 years). Most are kept or exempt titles (keep labels, Asian Cinema), not 30–90-day-old requests (R3.6's "in practice" doesn't hold). TV and Anime will often be empty after the quality filters, so the rotation passes their turns to the next library and Movies gets more than 3 of 7. The pool also drains at 1 a week | **Verified** (counts approximate: the requester was matched by Seerr tag, and titles by rating key) |
| 3 | A play during Leaving Soon takes the title out at Maintainerr's next rule run (R3.6's check): Maintainerr 3.31.0's rule executor removes every collection member that no longer matches its rules (`mediaToRemove`, `media_removed_by_rule`). A play makes "0 plays" / "nobody played in 90 d" false. Caveat: if the rules' data is temporarily unavailable, the removal is postponed one pass | **Verified** in the container's `rule-executor.service.js` (read only) |
| 4 | Kometa's `radarr_taglist`/`sonarr_taglist` select items with **any** listed tag; a missing tag label is ignored | **Verified** (Kometa 2.5.3-build32 source in the container) |
| 5 | The first run resolves about 8,400 pre-window plays: id_map hits are free, misses cost one provider call per show or movie GUID. Runtime is unknown (minutes?). Unresolved older plays could make a watched title look unstarted | **Unverified**: measured in the rehearsal (report shows the share resolved; risk accepted below 95% only with the owner) |
| 6 | The editor PUT changes only the fields sent (all nullable in Radarr's and Sonarr's v3 OpenAPI schemas; Radarr 6.4.4, Sonarr 4.0.20 live). That it never triggers a refresh, move or search is from the upstream source, not observed here | Schema **verified**; behaviour **unverified** until the first live mark (step 3's GET diff catches it) |
| 7 | Plex `addedAt` as "first became playable": Plex normally keeps `addedAt` across file upgrades, but a remove-and-re-add (or a new item from a library move) resets it. Then the title looks newer, which only delays it (safe) | **Unverified** (safe direction) |
| 8 | Resurfaced-then-deleted titles never come back as new picks (they're in `recommendation`) | By design → decision 3 |
| 9 | The `kind` filter is missed in some reader of `recommendation`, so resurfaced titles leak into the new picks' numbers. Mitigation: T15/T16 list every reader (grep at 520c8a5: metrics, views_picks, views_explain, graph, explainer, lineage, lifecycle, digest, backfill, cli `topoff` count) and a test per number shown | Mitigated |
| 10 | Rollback to the old engine would promote a converted resurfaced show (search and monitor) | Mitigated (rollback step, §5) |
| 11 | `act.preflight` creates tags (`tag_id(create=True)`) even when `run_once` is a dry run. That's existing behaviour, deployed engine included. Resurfacing doesn't extend it: its tags are created only while marking | **Verified** in code (not changed by this plan) |
| 12 | Leaving Soon detection depends on Maintainerr's collection names containing "Leaving Soon" (today: Movies, TV, Anime Series and Anime Movies, each "<Library> - Leaving Soon"). A rename would silently disable R1.9. Mitigation: if a section has no Leaving Soon collection, resurfacing is off for that library and the report says why | Mitigated |
| 13 | `history.days`-only data elsewhere: R-S1's conversion and the R-S2 hits read the snapshot's 730-day plays. Fine, since windows are 60 days | Verified in code |
| 14 | media.md lists the per-person collections as exempt in Anime Movies, but none exist there today. Doc drift only; R1.10 reads what exists | **Verified** (live) |

### 6.1 What I checked live (read-only, 2026-12-05)

- **Plex 1.43.6:**
  - `/library/sections/{1..4}/collections`: titles and counts. Leaving Soon is named "<Library> - Leaving Soon" in all four sections. "Popular Now" is in Movies; two per-person collections are in Movies only.
  - `/hubs/sections/{id}/manage`: Home-promoted hubs are Recently Added, the four twosclub rows and Popular Now.
  - `/library/collections/{rk}/children?includeGuids=1`: complete, with `addedAt`; 47 of 48 have Guids.
  - Section listings carry `addedAt`, `Collection` (at most 2 shown), `leafCount`.
  - Twosclub row order = `addedAt` desc.
- **Radarr 6.4.4, Sonarr 4.0.20:**
  - `/api/v3/tag`, `/movie`, `/series`, `/system/status`;
  - Sonarr season `statistics` has `episodeFileCount`/`totalEpisodeCount` (166 of 243 series have S1 complete);
  - no `recommended-past` tag exists;
  - editor schemas from the upstream OpenAPI files (`MovieEditorResource`, `SeriesEditorResource`, `ApplyTags` add|remove|replace).
- **Seerr:** `/api/v1/request` (469 requests; `requestedBy.plexId` and `displayName` on all of the first 20; statuses 2 and 5).
- **Tautulli:** `get_history` totals per section with and without `before=<730 days ago>` (3,453/1,518; 9,275/3,728; 4,657/3,134; 128/66; oldest 2022-09-22).
- **Kometa (nuc8-1):** the Movies twosclub entry (`radarr_taglist: recommended`, `collection_order: added.desc`, `sync_mode: sync`); the taglist code and the `collection_order` options in the `kometa:nightly` container (2.5.3-build32).
- **Maintainerr 3.31.0:** the rule executor's removal logic in the container.
- **Pool estimate:** a throwaway script joined the above.

Nothing was written. No secrets or viewer names were printed or recorded.

## 7. Decisions for the owner

**APPROVED by the owner 2026-12-05, lean version.** The decisions as taken:

1. **Row position: (a), accepted.** The resurfaced title sorts **last** in its twosclub row (Kometa orders by Plex added date; there's no engine-controlled order with a taglist builder, verified). The digest gives it equal billing, and the scoreboard notes the handicap (§2.9). Rejected: (b) its own Home row now (the spec deferred it), (c) ordering all four rows by audience rating. Revisit with the deferred separate row once R-S1 is readable.
2. **Historical baseline: (b), no historical number.** The concurrent runners-up baseline (§2.9) is the only R-S2 comparison, readable about 60 days after launch. Rejected: (a) a survivors-only approximation, (c) reconstruction from Maintainerr's logs. This removed the `resurface-baseline` command, its kv key and its tests from the plan.
3. **Once resurfaced, never downloaded as a new pick: accepted.** A resurfaced title that Maintainerr later deletes stays in `recommendation`, so new picks treat it as "picked before" (consistent with O5 and the `UNIQUE (media_type, tmdb_id)` key). Rejected: a separate table.
4. **Switch: (a).** `resurface.enabled` / `per_week` in nuc8-2's `config.yaml`, applied by an engine restart outside the Monday run; "off" still reports a shadow choice each week. Rejected: (b) a console toggle.
