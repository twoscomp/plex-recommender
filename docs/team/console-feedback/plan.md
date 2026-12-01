---
feature: recommendation console + viewer feedback
status: revised after the owner's plan decisions (2026-11-30: P-1, P-2, P-3, D1-D4 in owner-answers.md)
owner of this file: technical agent
inputs: owner-answers.md (binding, including "Decisions on the plan"), spec.md (approved, M1-M8), docs/tech-options.md (research, not approved)
tasks: tasks.md (40 tasks, T1-T40)
---

# Plan: recommendation console + viewer feedback

## 0. Summary

- **Two services from one image.** The weekly engine (`media_plex-recommender`) stays a lean `serve` loop. A new service (`media_plex-recommender-console`) holds everything new: the web console, the Discord bot, the Tautulli poller, the digest and the Plex summaries. They share `engine.db` (SQLite WAL on nuc8-2's local disk). The run never imports Discord code and never waits on the other process. This differs from tech-options §2a, which proposed one process. Decided: D1 (a).
- **Order (owner decision P-1): DMs before lineage.** T1 (DB hardening) comes first, because two processes will share `engine.db`. Next comes the whole DM collection path (T2–T9), then the engine lineage work (T10–T17), then the digest (T18–T22), the console pages, owner rules, feedback into scoring and Plex summaries. Reason: lineage can be backfilled from backups, but a week without feedback collection can't be recovered. The DM path depends on nothing from lineage (§2.10). The digest does, so it stays after lineage.
- **Digest:** inline per-pick select menus using Discord's layout components (Components V2), **without posters**. That's 26 components (limit 40) and about 3,400 characters worst case (limit 4,000), 2 taps to answer. Posters plus inline controls would need 42 components, which doesn't fit. Posters stay in the DMs. Arithmetic in §2.6.
- **Revised 2026-12-01 (see "Decisions for the owner"):** the engine may deploy Thu 3 or Fri 4 Dec after a PASSED rehearsal; the freeze is only Sun 18:00–Mon 14:00. The paragraph below is the fallback (runbook-T17 path B).
- **7 Dec (owner decision P-2): the engine deploy is held.** The 7 Dec run uses today's engine image, unchanged. The owner takes `engine-backup-20261207-postrun.db` as soon as the run finishes (the afternoon at the latest), and the 7 Dec picks are backfilled together with runs 1 and 3 (§2.3, T17). The engine service isn't touched before then. The deploy freeze runs from Sat 5 Dec 00:00 to Mon 7 Dec 14:00.
- **DMs before the freeze (a target, not a commitment):** the console service can go live on its own by Fri 4 Dec 18:00 without touching the engine service. It's deployed under a separate image tag (`:latest` isn't retagged), and its migration only adds tables (§2.10). If T2–T9 aren't PASS and staged by then, DMs go live after Mon 7 Dec 14:00.

Spec corrections found while reading the code (no scope change, just facts):

- `recommender explain` and `replay` (spec M1.4, M2.3) **don't exist**. Design §7 listed them, but they were never built. `dry-run --snapshot` is the closest thing. T14 builds both.
- The "existing bounded per-source / per-genre feedback multipliers" (owner answer 5, M7.1) **exist only in design §4.7**. No code computes them. T35 builds them to the design's bounds (Beta(2,2), clamp [0.7, 1.3], at least 8 per bucket). Inputs as decided in D2 (a).
- Both live runs were on **29 Nov** (UTC and Chicago): run 1 at 19:24 UTC (7 picks, manual) and run 3 at 19:54 UTC (topoff, 25 picks). The spec says "29 and 30 Nov". It means the same two runs: 32 picks.
- `.claude/agents/reviewer.md` used to check "viewer-facing text shows counts, not names", which owner answer 8 and S-Q4 overturned. **Resolved** (P-3): the reviewer now checks against owner-answers.md (names allowed in reasons and summaries; digest responders only in the console).

## 1. Approach and rejected alternatives

| Area | Chosen | Rejected, and why |
|---|---|---|
| Process model | **Two Swarm services, same image, shared `/data`**: engine (`serve`) and console (`console`: FastAPI + discord.py + background loops in one asyncio process) | **One process** (tech-options A): a bot or web bug, an OOM or a console deploy restarts the weekly run's process. Combined with the restart-skips-the-week behaviour of `_next_run` (verified in `cli.py`), that's a direct G1 risk. Tech-options rejected two services because "what-if must run in-process". It doesn't: preview is a library call on cached inputs and can run in the console process. **Separate bot and web services** (three in total): more moving parts. The web layer needs the bot in-process for Discord member search (M4.2) |
| Coupling between run and feedback side | **Through the DB only.** The console polls for finished live runs (every 60 s) and does the digest and summaries afterwards | The run calling a hook or webhook: puts Discord and Plex on the run's path (G1) |
| Console UI | Server-rendered Jinja2 + htmx, vendored Cytoscape.js + dagre, no CDN | SPA: adds a Node build on nuc8-2 for one user (tech-options §2b) |
| Feedback trigger | Poll Tautulli `get_history` every 10 min (cursor on `row_id`) | Tautulli webhook: changes a live service and is missed while we're down (tech-options §2c.2) |
| Discord transport | Gateway bot (discord.py 2.7.x), outbound only, default intents, no privileged intents, no slash commands | HTTP interactions endpoint: needs a public URL (non-goal). Slash commands: nothing in the MVP needs them. "Turn DMs back on" is a button (M5.7) |
| Digest layout | Components V2, one select menu per pick, no posters (§2.6) | Posters + one "Respond" button (3 taps); legacy components (5 action rows can't hold 8 per-pick controls); emoji reactions or threads (spec rejected them) |
| Exact replay | Archive the TMDB/LLM responses each run actually read (zlib, content-addressed); replay reads only the archive | Replay against `http_cache`: works only until the 7-day/6-day caches roll over, so M2.3 would silently become best-effort |
| Owner rules storage | `owner_rule` table in `engine.db`, read by the run | Editing `config.yaml`: the file belongs to `dlin` while the container runs as 568, and it has no history (tech-options §2a) |
| Numeric tuning, run-now, portal, config versioning | Not built (owner 7a, 7b, 10) | `config_version` from tech-options §1.3 is dropped. Each run instead records its effective config (M2.2) |

## 2. Design

### 2.1 Modules

Engine side (existing package, changed):

| Module | Change |
|---|---|
| `db.py` | Connection per thread (`sqlite3.connect(path, timeout=30)` gives `busy_timeout`). `_migrate` runs under `BEGIN IMMEDIATE`, re-reads `user_version` inside the lock, and first writes `VACUUM INTO engine.db.pre-v{N}` when the DB already has data. Migrations v3 to v6 (§2.2) |
| `lifecycle.py` | Commits per row. Today `update()` holds one write transaction across Radarr/Sonarr calls for every pick (verified), which would block console writes for the whole loop. Writes `recommendation_event` on each transition |
| `discover.py`, `score.py`, `profile.py`, `pipeline.py` | Capture lineage without changing picks. `Candidate` keeps forward and reverse seed weights apart. `score_lane` returns every candidate with outcome and drop reason (the drop `Counter` is derived from that). `select` records rank and MMR penalty. `build_profiles` exposes per-seed viewers (user id, name, engagement, finished). `run_cycle` takes explicit inputs (`recommended`, `rules`, `kids`, `multipliers`, `feedback_exclusions`, `llm_suggestions`) instead of reading live tables, so a replay of an old run uses that run's inputs |
| `lineage.py` (new) | `persist_cycle(db, run_id, results, inputs)`: one short transaction per run. Wrapped so that a failure logs, adds "lineage not recorded: …" to the report, and lets the run continue |
| `archive.py` (new) | Records the TMDB/LLM bodies a cycle reads (compressed as they're read, 404s as a marker); at run end, stores them in `response_blob`/`run_response` (`archived_at` = save time). `ArchiveTmdb` serves replays from the archive with no network. LLM suggestions in replays come from `run_input` (T12), so there's no archive-mode LLM client. `archive-prune --older-than 400d` |
| `explain.py` (new) | `explain(db, rec_id or run_id+tmdb_id) -> dict`, shared by the CLI and the console why page (M1.4 "matches `recommender explain`") |
| `reasons.py` (new) | `display_reason(lineage, max_len)`: "Because Sam, Priya and 4 others finished Knives Out" from the top seed's finishers (finishers only: other engagement may be just a Seerr request, so nobody is named as having "watched"; no finishers → the stored reason). T19 budgets it with the digest's escaped length. Falls back to the stored engine reason for picks without lineage. Used by the digest, the summaries and the console. The engine's stored `reason` is unchanged |
| `rules.py` (new) | Rule model, validation (M3.2, M3.4), application helpers, effect recording |
| `multipliers.py` (new) | Feedback buckets and multipliers (§2.5) |
| `preview.py` (new) | Before/after replay of the latest inputs (M3.3) |
| `cli.py` | New commands: `replay`, `explain`, `backfill-lineage`, `archive-prune`, `console`, `summaries --dry-run/--write`. `run_once(trigger=…)` records (column `run.run_trigger`) `schedule`, `manual` or `topoff`. Missed-slot catch-up (D4) |
| `collect.py` | Snapshot gains `kids`: TMDB keys of Plex items labelled `maintainerr_keep_kids`, via `/library/sections/{id}/all?label=maintainerr_keep_kids` (verified; the label isn't in the default listing) |

Console side (new subpackage `recommender/console/` plus `recommender/feedback/`):

| Module | Role |
|---|---|
| `console/main.py` | `recommender console`: one asyncio loop running uvicorn, the discord.py client and a supervisor. Each background loop runs isolated: exceptions are logged, the loop restarts with backoff, and nothing propagates |
| `console/web.py`, `templates/`, `static/vendor/` | FastAPI routes, Jinja2 pages, htmx, Cytoscape. CSRF: Origin/Referer check plus a per-form token on every POST |
| `console/health.py` | `/healthz`: 200, or 503 when the gateway has been down more than 15 min, the last Tautulli poll is more than 30 min old, or a digest post failed (sticky until the next success) |
| `console/bot.py` | discord.py client and the `DynamicItem` handlers (`dm:…`, `dg:…`, `dgc:…`). Global `allowed_mentions=AllowedMentions.none()`. Member search via REST `GET /guilds/{id}/members/search` |
| `feedback/store.py` | Feedback writes: 30 s busy timeout, then an in-memory retry queue (the old engine can hold a write lock during Monday's run until T17; §2.10) |
| `feedback/identity.py` | Seerr sync (hourly) and the coverage numbers |
| `feedback/watch.py` | Tautulli poller and the kids set (refreshed every 6 h) |
| `feedback/schedule.py` | Pure DM scheduling: caps, quiet hours, priority |
| `feedback/dm.py` | DM layout and answer handling |
| `feedback/digest.py`, `digest_render.py` | Posting, answers, edits, closing, playable status |
| `summaries.py` | Plex collection summaries: builder, writer, daily drift check |

Handlers are thin: each Discord callback calls a pure function (`answer_digest(db, digest_id, rec_id, discord_user_id, answer, now) -> Confirmation`). Tests exercise those without discord.py.

### 2.2 Schema changes (migrations)

Rules: migrations are append-only. A `SCHEMA` entry may change until it's deployed to prod; after that it's frozen and changes go in the next version. Both services run the same image tag, so they agree on the schema. Every migration is additive, so the older engine code keeps working on a newer DB. That matters now: v3 (feedback) is applied by the console while the engine still runs today's image (schema v2). The old engine's `_migrate` slices `SCHEMA[3:]` of its 2-entry list, gets nothing, and ignores the extra tables (verified in `db.py`).

**v3: feedback (console; deploy target T9, before the 5 Dec freeze if ready).**
```sql
CREATE TABLE identity (plex_user_id INTEGER PRIMARY KEY, plex_name TEXT, discord_user_id TEXT UNIQUE,
  source TEXT,                      -- seerr | manual
  manual_lock INTEGER NOT NULL DEFAULT 0, flagged TEXT, first_dm_at REAL, updated_at REAL);
CREATE TABLE discord_optout (discord_user_id TEXT PRIMARY KEY, reason TEXT, at REAL);  -- stop | not_me
CREATE TABLE watch_event (plex_user_id INTEGER, media_type TEXT, tmdb_id INTEGER, season INTEGER,  -- 0 = movie
  finished_at REAL, tautulli_row_id INTEGER, rec_id INTEGER, kids INTEGER, state TEXT,
  PRIMARY KEY (plex_user_id, media_type, tmdb_id, season));        -- "one prompt per movie/season, ever"
CREATE TABLE prompt (id INTEGER PRIMARY KEY, plex_user_id, discord_user_id, media_type, tmdb_id, season,
  rec_id, first_contact INTEGER, due_at REAL, sent_at REAL, status TEXT,   -- queued|sent|undeliverable|dropped
  channel_id TEXT, message_id TEXT, expires_at REAL);
CREATE TABLE feedback (id INTEGER PRIMARY KEY, source TEXT NOT NULL,      -- dm | digest
  ref_id INTEGER NOT NULL,                                                -- prompt.id | digest.id
  rec_id INTEGER, media_type TEXT, tmdb_id INTEGER, season INTEGER,
  discord_user_id TEXT NOT NULL, plex_user_id INTEGER,                    -- NULL = anonymous (M6.13)
  answer TEXT NOT NULL, created_at REAL, updated_at REAL,
  UNIQUE (source, ref_id, rec_id, discord_user_id));                      -- one answer per person per pick
CREATE TABLE digest (id INTEGER PRIMARY KEY, run_id INTEGER UNIQUE NOT NULL, channel_id TEXT, message_id TEXT,
  nonce TEXT, state TEXT, posted_at REAL, closes_at REAL, dirty INTEGER DEFAULT 0, last_edit_at REAL, error TEXT);
CREATE TABLE digest_pick (digest_id INTEGER, rec_id INTEGER, position INTEGER, status TEXT,  -- coming|playable|not_coming
  rating_key TEXT, PRIMARY KEY (digest_id, rec_id));
CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT);   -- poll cursors, launch timestamps, health stickies
```
**As built in T3** (the code in `db.py` is authoritative; all of it verified in SQLite). Fixes to the SQL above:
- `feedback`'s `UNIQUE (source, ref_id, rec_id, discord_user_id)` lets duplicates through when `rec_id` is NULL (a DM about a non-pick), because SQLite treats NULLs as distinct. It's replaced by `CREATE UNIQUE INDEX feedback_one_answer ON feedback (source, ref_id, IFNULL(rec_id, 0), discord_user_id)`, which upserts target.
- SQLite accepts NULLs in a composite PRIMARY KEY, so key columns are `NOT NULL`. `identity.plex_user_id` is `INT NOT NULL PRIMARY KEY`: as `INTEGER PRIMARY KEY` (even with NOT NULL) it's a rowid alias, and a NULL from a Seerr user without a Plex account would get an invented account id linked to a Discord ID.
- `identity.first_dm_at` is dropped. First contact is per (Plex account, Discord user) pair and comes from `prompt`, so a relink after "Not me" gets the first-contact DM again (M5.6).
- New `dm_event` (append-only stop / not_me / resume, for weekly stops in M1.9); `discord_optout` stays as current state.
- `prompt` gets column types, `UNIQUE (plex_user_id, media_type, tmdb_id, season)` and statuses `queued | sending | sent | expired | undeliverable | dropped`; `digest.state` is `posting | posted | closed | failed | deleted` (as in §2.6). Indexes: `watch_event(state, finished_at)`, `prompt(status, due_at)`, `prompt(discord_user_id, sent_at)` (the cap), `feedback(rec_id)`, `dm_event(at)`.
- No CHECK constraints on status columns: widening one later means rebuilding the table, and v3 is frozen at T9. Values are validated in code.
- `watch_event`: the first finish wins for good, even an ineligible one (unlinked, opted out, dropped by the cap), so a rewatch after linking doesn't prompt. That's stricter than M5.1 requires, and intended.

Writes go through `feedback/store.py`, which has two calls. `write_now` is one `BEGIN IMMEDIATE` transaction that waits 30 s and then raises; it never queues. It's for anything read back or acted on: digest rows, claiming or marking a DM sent, opt-out state, cursors, identity. `save_or_queue` is only for viewer input nothing reads back immediately: answers (idempotent upserts). A Stop or Not me writes its `dm_event` row with the opt-out state in one `write_now`. If the DB stays busy, it queues them in memory in order, flushed by the console's `feedback_retry` loop every 15 s. `/healthz` returns 503 when the queue is stuck for more than 10 min, or for an hour after a write was refused or failed. Reads use `db.conn` directly (WAL readers don't block). Write functions must not commit (a savepoint check refuses it), and labels carry no user IDs.

**v4: lineage (engine; deployed in T17, after the 7 Dec run).**
```sql
ALTER TABLE run ADD COLUMN run_trigger TEXT;      -- schedule | manual | topoff (NULL for dry-run/preview/collect)
ALTER TABLE run ADD COLUMN snapshot_run_id INTEGER;
ALTER TABLE run ADD COLUMN lineage TEXT;          -- native | backfill | none
ALTER TABLE run ADD COLUMN lineage_gaps TEXT;     -- JSON list, e.g. ["seed weights not recorded"]
-- run.kind gains 'preview'
CREATE TABLE run_input (run_id INTEGER PRIMARY KEY, config TEXT NOT NULL, config_hash TEXT NOT NULL,
  inputs TEXT NOT NULL);   -- JSON: recommended keys, rules, kids keys, multipliers, feedback exclusions, llm keys
CREATE TABLE profile (run_id INTEGER, lane TEXT, body TEXT NOT NULL, PRIMARY KEY (run_id, lane));
CREATE TABLE seed (run_id, lane, media_type, tmdb_id, title, year, rank, strength, rank_score, finishers,
  engagers, genres, excluded_by TEXT, PRIMARY KEY (run_id, lane, media_type, tmdb_id));
CREATE TABLE seed_user (run_id, lane, media_type, tmdb_id, plex_user_id, user_name, engagement REAL,
  finished INTEGER, PRIMARY KEY (run_id, lane, media_type, tmdb_id, user_name));
CREATE TABLE candidate (run_id, lane, media_type, tmdb_id, title, year, sources, outcome TEXT NOT NULL,
  -- picked | ranked | dropped | pinned | displaced_by_pin
  drop_reason, score, base_score, rank, features, multipliers, mmr_penalty, new_release, reason,
  PRIMARY KEY (run_id, lane, media_type, tmdb_id));
CREATE TABLE candidate_seed (run_id, lane, media_type, cand_tmdb_id, seed_tmdb_id, direction, weight,
  PRIMARY KEY (run_id, lane, media_type, cand_tmdb_id, seed_tmdb_id, direction));
CREATE TABLE recommendation_event (rec_id INTEGER, at REAL, status TEXT, detail TEXT);
CREATE TABLE response_blob (hash TEXT NOT NULL PRIMARY KEY, body BLOB NOT NULL);  -- zlib(JSON)
CREATE TABLE run_response (run_id INTEGER, key TEXT, hash TEXT, fetched_at REAL, PRIMARY KEY (run_id, key));
CREATE TABLE run_followup (run_id INTEGER, kind TEXT, status TEXT, detail TEXT, at REAL);  -- digest, summaries
CREATE UNIQUE INDEX run_followup_one ON run_followup (run_id, kind);  -- latest status, upserted (T10 review)
CREATE INDEX ... ON candidate(run_id, lane, outcome); ON seed(media_type, tmdb_id); ON seed_user(plex_user_id);
```

`recommendation_event` semantics (T16b): one row per status change, written in the same commit as the change, `status` = the new status (`imported`, `failed_download`, `converted`, `not_converted`), `detail` = a short reason ("file imported", "no file after N days", "finished within N days; all seasons monitored" or "...; not promoted: series no longer in Sonarr" / "Sonarr HTTP 422", "no finish within N days"). `at` = the import time for `imported`, else the lifecycle pass's time; order by `(at, rowid)`. One event kind carries no status change: `promotion_failed` ("retried next run: Sonarr HTTP 500" / "Sonarr not reachable"), written only when it differs from the row's latest event. So the latest *status-change* event equals the row's status. `added` and rotation have no events: T23 builds them from `added_at` and the tags. No response bodies are stored (the console is LAN-readable).
**Added in T11 (v4 still editable):** `candidate` gains `pick_rank`, `slot`, `main_genre`, `genres`; `mmr_penalty` is NULL unless picked; `seed_user` gains `share` (the viewer's contribution to the seed's strength; `engagement` is the raw decayed engagement).

**As built in T10:** typed columns, NOT NULL keys, `run_input.run_id INT NOT NULL PRIMARY KEY`, `response_blob.hash TEXT NOT NULL PRIMARY KEY`; the column is `run.run_trigger` (`trigger` is an SQL keyword); `run.lineage` NULL means none (runs before v4); `run_followup` keeps one row per (run, kind) with its latest status, and the summaries drift check logs in `kv`.

`seed_user` is keyed by name because the profile keys engagement by Tautulli `user` (requests use Seerr's `plexUsername`, an existing quirk). `plex_user_id` is filled where plays give it.

**v5: owner rules (engine + console).**
```sql
CREATE TABLE owner_rule (id INTEGER PRIMARY KEY, kind TEXT NOT NULL,    -- block | pin | seed_title | seed_genre
  media_type TEXT, tmdb_id INTEGER, genre TEXT, lane TEXT, title TEXT, note TEXT,
  created_at REAL NOT NULL, removed_at REAL, consumed_run_id INTEGER);
CREATE TABLE run_rule (run_id INTEGER, rule_id INTEGER, effect TEXT, detail TEXT, PRIMARY KEY (run_id, rule_id));
  -- effect: changed_outcome | applied_no_change | skipped:<reason> | not_computed
```
The standing kids rule isn't a row: it's code, shown as a fixed rule (M3.6).

**v6: feedback influence (engine + console).**
```sql
CREATE TABLE run_multiplier (run_id INTEGER, kind TEXT, bucket TEXT, value REAL, responses INTEGER,
  viewers INTEGER, active INTEGER, PRIMARY KEY (run_id, kind, bucket));
-- kv gains 'feedback_influence' = on|off (M7.5; default on)
```

Size: lineage is about 1–2 MB per run. The response archive measured 3.5x zlib compression on the dev cache (40.3 MB to 11.4 MB). The prod cache after 2 runs is 2,535 rows, so expect about 5–8 MB per live run, roughly 0.3–0.4 GB a year, pruned at 400 days. Previews keep their pick diff forever; their candidate rows are pruned after 30 days. nuc8-2 has 45 GB free (verified).

### 2.3 Lineage, replay and the 29 Nov backfill (M2)

- **Every run kind** (live, dry run, preview) writes v4 rows through `persist_cycle`. `run_input` stores the effective config (all of `Config` as JSON; no secrets live there) plus every non-snapshot input. That's what makes M2.2 and M2.3 possible.
- **`recommender replay <run_id>`:** snapshot + `run_input` + archive + recorded config give a recomputed set of picks, diffed against the recorded picks. Exit 0 if identical, 1 with a diff otherwise. It writes nothing unless given `--record`.
- **"Which rules changed the outcome"** (M2.2) is computed after the picks are added. For each active rule, one cache-only counterfactual cycle without that rule (about 1 s each, LLM held constant), capped at 60 s in total. Past the budget the effect is `not_computed`. It runs after `add_picks`, so it can't change or delay what's added.
- **M2.4 backfill, verified feasible today** (read-only, against `nuc8-2:~/backups/engine-backup-20261130-prelineage.db`, opened with `?immutable=1`):
  - Runs 1 and 3 have snapshots (ids 1–3). Every volatile cache row (TMDB recommendations, discover, trending, LLM) was fetched in run 1's window (19:24–19:28 UTC). Nothing was refreshed after 19:51, and run 3 (19:54) fetched nothing new. So the backup still holds both runs' exact TMDB/LLM inputs.
  - `config.yaml` on nuc8-2 was last modified at 19:22 UTC on 29 Nov, before run 1. The current file is the one both runs used.
  - Run 3 (topoff) changed the caps in memory only. Replay uses cap = the recorded pick count per lane (7/8/5/5). MMR selection is greedy and the new-release slot comes first, so the first k picks equal a run with a larger cap. The recorded picks equal the added picks (25/25), so no picks were skipped.
  - The `recommended` exclusion for run 3 = run 1's 7 picks. For run 1 it's empty. (Today `run_cycle` reads the live table; T11 makes it an input.)
  - `backfill-lineage --from-db <backup> --runs 1:manual,3:topoff` replays each run cache-only against the backup, compares with the recorded picks, writes lineage with `lineage='backfill'`, copies the bodies it used into the archive (so runs 1 and 3 become exactly replayable), and lists gaps per run in `lineage_gaps`. Any pick the replay doesn't reproduce is kept with stored data only and marked "seed weights not recorded for this run" (M1.5). Triggers are set to `manual` (run 1) and `topoff` (run 3).
  - **Decided in T16** (`src/recommender/backfill.py`, after its review):
    - Recorded picks = the run summary's pick list in order (every pick, including any `add_picks` skipped as already in Radarr/Sonarr), else `recommendation` rows. Matching means the same picks in the same order.
    - Caps: the configured caps for manual/schedule runs (a count below the cap is a gap, above it too); a topoff's caps = its recorded counts.
    - `today` = the snapshot's collection date (UTC), exactly as the old `run_once` (it never passed `today`).
    - Cache rows are judged as of the run: a row older than its max age at the run's start is a miss (the run re-fetched it); a row fetched after the run finished is a gap. Miss rules: `recommendations` → TMDB 404 ([]); `details` → unknown title plus a gap; discover/trending/search or an LLM answer → that run fails with a message, nothing written. A lane whose LLM call failed or was off in the run (its summary's `llm.error`) gets no suggestions, as then.
    - Safety: the source opens `?immutable=1` + `query_only` and a backup with a `-wal` file is refused (immutable ignores it; use `.backup`/`VACUUM INTO`). The target must be the same database (run start time, snapshot, picks), is never migrated by `--dry-run` (opened `mode=ro`) and, in real mode, must already be at the current schema unless `--migrate` (for copies). Native lineage is never overwritten (re-checked inside the write). Lineage and archive are one transaction per run; a busy target gives a per-run error line.
    - Unreproduced picks keep stored data only and are named in the run's gaps; replayed extras are stored as ranked. `replay` of a backfilled run compares with the run summary. Exit 0 all matched, 1 any mismatch or refusal, 2 usage.
    - Dev smoke (dry run 10 treated as live): 7/7 picks matched in order, replay identical. The real check is T17 (old-engine cache rows, summary shape and LLM prompt hash).
  - The backfill is also the **behaviour check for the T11 refactor**: new code must reproduce all 32 recorded picks exactly from the 29 Nov backup, and the 7 Dec picks from the 7 Dec backup. T17 requires that before any deploy.
- **The 7 Dec run (P-2: engine deploy held):**
  - The 7 Dec run uses today's engine and writes no lineage. It overwrites the 29 Nov cache rows in the live DB; the 29 Nov backup is unaffected.
  - The owner takes `sqlite3 engine.db ".backup ~/backups/engine-backup-20261207-postrun.db"` on nuc8-2 as soon as the run has finished (the afternoon at the latest), before any other run, dry run or collect.
  - The console (live from T9) must not change the cache rows that run read. So the console's TMDB client reads `http_cache` but writes only under its own `console:` key prefix (T6). It never overwrites an engine row (§2.10).
  - In T17, `backfill-lineage` replays run 1 and run 3 from the 29 Nov backup and the 7 Dec run from the 7 Dec backup. For 7 Dec, the caps are the normal lane caps (checked against the recorded pick counts), `recommended` = the 32 picks of runs 1 and 3, and the trigger is `schedule`.
  - No engine-relevant `config.yaml` key may change before the backfill has run. The console's new `discord`/`console`/`summaries`/`feedback` keys are ignored by the old engine (pydantic's default `extra='ignore'`), and the backfill only reads the engine sections.

### 2.4 Owner rules and preview (M3)

- **Block** (any lane): drop reason `owner_block` in `score_lane`.
- **Pin**: after `select`, if the pinned title isn't already a pick, it replaces the lowest-scored pick in its lane (`displaced_by_pin`). The lane count never grows (S-Q2). A pin outside the candidate pool is built from TMDB details and scored against the lane profile. Soft filters (votes, rating floors) don't apply; the hard rules do, at save time and again at run time: already on the server, recommended before, blocked, kids-labelled, wrong lane, no TVDB ID for shows. If it fails at run time it's skipped and reported. A pin is used up by the next live run with trigger `schedule` or `manual`, used or not (`consumed_run_id`). `topoff` ignores pins, consistent with the digest treating topoff separately. At most `cap` pins per lane.
- **Seed exclusion (title or genre)** and the **standing kids rule**: the (title) engagement is dropped in `build_profiles` before shares are computed. Excluded titles stop shaping seeds and also genre, language, decade and user shares. That's the reading of "no longer shape the taste profile" (M3.1d), applied to titles too, so kids viewing stops pushing Animation/Family weight. The title can still be recommended. Excluded seeds are recorded with `excluded_by` (M1.8).
- **Fail-open (G1):** if rules can't be loaded, the run proceeds without owner rules and without the kids exclusion. The report and the Kuma message say "owner rules NOT applied". If multipliers fail, they fall back to 1.0 with the same kind of note.
- **Preview** (`preview.py`, in the console process): latest snapshot + current `recommended` set + current rules and multipliers. LLM nominations are taken from the latest live run's `run_input` (its full resolved suggestions per lane, T12) and held constant, because a changed profile changes the LLM prompt and a cache miss would make LLM picks vanish spuriously. The page says "LLM suggestions held from <date>". TMDB is cache-first, with a fetch on a miss (NUCs and the internet only, no desktop: G2). Two cycles (current vs proposed) give a per-lane diff: picks before → after, plus runners-up in the top 20 that moved, and the feature or rule behind each move. The measured cycle is 0.8 s warm (tech-options), so the 10 s budget has room for a few TMDB misses. Previews run one at a time (asyncio lock) and are stored as `kind='preview'`.
- **Validation (M3.4)** at save: title chosen from TMDB search results (ID + media type, never free text); genre from `GENRE_NAMES`; refuse duplicates, pin+block or two pins on the same title, pins over the lane cap, and the pin hard rules.

### 2.5 Feedback and scoring (M7)

- **Buckets:** per source (`seed_recs`, `discover`, `new_release`, `trending`, `llm`, `anticipated`) and per top genre (first genre in the lane profile, as in `score.py`). The design's familiarity band isn't in the spec (M7.1 says per source and per genre). Deferred.
- **Events** (D2 (a), decided): resolved 60-day conversion = 1/0, weight 1. Digest "Want it" = 1, "Not for me" = 0, weight 0.5; "Seen it" is excluded (M7.3). DM on a finished pick: Loved = 1, OK = 0.5, Not for me = 0, weight 0.5. A DM on a finished non-pick title counts toward its genre bucket only, weight 0.5. Kids-labelled titles are ignored (M7.6).
- **Per-viewer cap (M7.2):** inside a bucket, each viewer's (linked Plex account, or anonymous Discord user) total weight is capped by the same water-filling as `profile._cap_shares`, at `max(user_cap, 1/n_viewers)`. Conversions are household outcomes and aren't capped.
- **Multiplier** = clamp(((2 + Σw·v)/(4 + Σw)) ÷ overall smoothed rate, 0.7, 1.3), only once the bucket has at least 8 responses (M7.1), else 1.0. A candidate's score = base × mean of its sources' multipliers × its genre multiplier. Recorded per run (`run_multiplier`) and per candidate (`candidate.multipliers`, `base_score`).
- **M7.3:** "Not for me" on a DM removes that (viewer, title) engagement from the profile. The removals are recorded in `run_input` so replays match.
- **Switch (M7.5):** `kv.feedback_influence=off` means multipliers are 1.0 and there are no removals from the next run on. Collection continues.

### 2.6 Discord: digest and DMs (M5, M6)

**Limits, verified 2026-11-30** against discord-api-docs (`components/reference.mdx`, `change-log.mdx` entry of 29 Apr 2025) and the discord.py 2.7.1 wheel (`ui/view.py`, `section.py`, `action_row.py`):

- **Components V2 message** (flag `1<<15`): at most **40 total components, nested ones included** ("Total components" is a separate limit from "top-level", which is now unlimited). discord.py counts a Section as 2 + its children (itself + accessory + text) and an ActionRow as 1 + its children, and raises above 40.
- Text Displays: **4,000 characters in total** per message.
- A Section holds 1–3 Text Displays and **one** accessory, which is a Button **or** a Thumbnail. Thumbnails exist only as Section accessories.
- An ActionRow holds up to 5 buttons or one select. A select has at most 25 options. `custom_id` is at most 100 characters.
- **Legacy message:** at most 5 action rows, and controls render below all content and embeds.
- Interactions must be acknowledged within 3 s; the token lasts 15 min.
- `enforce_nonce` on Create Message returns the existing message if the same nonce was used "in the past few minutes".
- List Guild Members needs the privileged GUILD_MEMBERS intent; Search Guild Members has no such requirement in the docs.

**Digest options for 8 picks** (TD = Text Display, AR = Action Row):

| Option | Components | Text (worst case) | Taps | Fits? |
|---|---|---|---|---|
| **A. TD per pick + AR(select), no poster** (group headings inside the first pick's TD) | header 1 + 8 × (TD 1 + AR 1 + select 1) + footer 1 = **26** (27 with the "+N more" line, as built in T18) | ≈3,400 | **2** | **Yes** (14 spare) |
| B. Section(TD + thumbnail) + AR(select) per pick | 1 + 8 × (3 + 2) + 1 = **42** | ≈3,400 | 2 | **No** (40 only by folding the header and footer into sections, with 0 spare and headings next to posters) |
| C. Poster + per-pick "Respond" button | A Section can't hold both a thumbnail and a button, so 1 + 8 × (3 + 2) + 1 = **42** | | 3 | **No** |
| D. Section(TD + thumbnail) per pick + one "Respond" button for the post, opening a private 8-select picker | 1 + 8 × 3 + 1 + 2 = **28** (picker: 16) | ≈3,400 | **3** | Yes |
| E. Legacy embeds + action rows | 5 rows: 5 selects, or 24 buttons detached from their picks | | 2 | No inline control |

Worst-case text for A: header 60; per pick, heading 12 + title line (title cut at 90) 100 + reason 80 + status line with a masked Plex link (`https://app.plex.tv/desktop/#!/server/<40-hex>/details?key=%2Flibrary%2Fmetadata%2F<key>`, about 121 characters) plus counts, about 190, so about 380 per pick, or 3,040 for 8; footer with "+N more" about 180. Total about 3,300, under 4,000. A typical week is about 1,900.

**Decision: A.** Inline select menus, 2 taps, and **no posters in the digest**. Posters are the only thing that gives way: they're decorative, and the only layout that fits them (D) costs a third tap and a second stateful surface (stale private pickers after closing). M6.8 and the 3-line limit hold. Posters stay in DMs, where the layout has room.

**Digest mechanics:**

- **Qualifying run:** `kind='run'`, `status='ok'`, trigger `schedule` or `manual`, at least one pick added, finished after the digest launch timestamp (no retroactive digests). The console checks every 60 s and posts within 1 hour (M6.1).
- **Exactly one post (M6.3):**
  - Insert the `digest` row first (`run_id` UNIQUE, state `posting`, nonce `dg<run_id>`) in one transaction, so only one poster can exist.
  - Post with the nonce and `enforce_nonce=true`, which makes retries within minutes safe.
  - On an unknown outcome past that window, scan the channel history after `run.finished_at` for a message by the bot (it posts nothing else there) and adopt it. If history can't be read, don't retry: mark failed and alert (G3). A late post is acceptable; a duplicate isn't.
  - An edit that returns Unknown Message sets state `deleted`. Never repost.
- **Answers:** select `dg:<digest>:<rec>` → defer as ephemeral within 3 s → upsert `feedback` → private confirmation (title, answer, change buttons `dgc:<digest>:<rec>:<answer>`, closing date, plus the anonymous-count note for unlinked responders). Then mark the digest dirty. An editor loop applies dirty edits at most once every 60 s, well inside the 5-minute limit and the edit rate limits. After closing, answers aren't stored and get a private "responses closed" note.
- **Status (M6.7):** every 15 min the console checks each section's `recentlyAdded` (includeGuids) for open digests' picks, with a daily full-listing fallback. Once a pick is present, its line gets "Watch on Plex" with `machineIdentifier` + `ratingKey`. A `failed_download` pick shows "Not coming after all". Status edits continue after closing until the pick resolves or 30 days pass; counts freeze at closing.
- **Safety:** `allowed_mentions` is none on every create and edit; `@` and markdown in titles and names are escaped; no message in that channel other than the digest; the channel ID comes from config, and staging uses a separate private test channel.

**DMs (M5):**

- **Trigger:** Tautulli `watched_status == 1`, the same flag the Activity Feed uses. Verified: 85% thresholds, `watched_marker` 3, fields `row_id`, `stopped`, `user_id`.
  - Movie: any watched movie.
  - TV: an episode equal to the season's last episode (season ended) or its last aired episode (still airing). TMDB details, refreshed within a day for airing shows.
  - Only finishes after the DM launch timestamp. `watch_event`'s primary key enforces "once per movie or season, ever".
- **Kids (M5.2):** TMDB keys of items labelled `maintainerr_keep_kids` (59 titles across the 4 sections today, verified), refreshed every 6 h. They never become prompts.
- **Scheduling (pure function):**
  - Eligible = linked, not opted out, not kids, finished within 24 h. A finish between 22:00 and 09:00 America/Chicago is held until 09:00.
  - At decision time, if the viewer has fewer than 2 DMs in the rolling 7 days, send the best eligible finish (twosclub picks first, then the most recent). The rest are dropped (M5.3, "dropped, not queued").
  - **As built in T7** (`feedback/schedule.py`, a pure `decide`): this is read as **one DM per person per decision**, even with 2 free slots (M5.3's "more finishes than slots" could be read as sending up to the free slots at once; two DMs in the same minute is poor, and one binge night shouldn't use the week's budget). Two finishes 10+ minutes apart are separate decisions. Prompts counted toward the cap: `queued`, `sending`, `sent`, `expired` (fails safe); `undeliverable`/`dropped` free the slot. Unlinked or not-allowlisted viewers' events wait up to 24 h, then drop as `unlinked_expired` / `not_allowlisted_expired` (kept apart from `too_old`). The allowlist is a required argument, `discord.dm_allowlist` is `list[int]`, and `quiet_hours` is validated at config load.
  - The container's TZ handling is verified: the engine log shows `next run 2026-12-07T10:00:00-06:00`.
- **Layout:** Section(TD + TMDB poster thumbnail) + AR(Loved it, It was OK, Not for me, Stop these, plus Not me on the first DM) = **9 components**. 5 buttons is exactly the AR maximum.
- **Answers and lifecycle:**
  - Answers can be changed for 7 days; after that the buttons are expired logically and removed by a best-effort edit.
  - **Stop** opts out that Discord user, confirms in one line, and offers a "Turn DMs back on" button (M5.7).
  - **Not me** opts out and flags the identity row for the owner (M5.6).
  - A Forbidden response (DMs closed, error 50007) marks the prompt undeliverable, with no retry (M5.9).
- **Staged rollout:** `discord.dm_allowlist` (Plex user IDs, kept in `config.yaml` on nuc8-2 only). Owner first, then everyone.

### 2.7 Identity (M4)

- **Seerr 3.5.1 (verified):** `GET /api/v1/user` gives `plexId`, and `GET /api/v1/user/{id}/settings/notifications` gives `discordIds` (a list). That second response also contains other users' Pushover and Pushbullet tokens, so the sync extracts `discordIds` only, never logs the response body, and stores nothing else.
- Tautulli `user_id` and Seerr `plexId` are both the plex.tv account ID (tech-options, verified there).
- **As built in T4** (`feedback/identity.py`): unclear cases stay unlinked and flagged (`seerr:` flags, cleared when the problem goes away; other flags such as `not_me` are kept alongside, joined by " | "). The cases: several or invalid IDs; non-canonical IDs (only ASCII digits without a leading zero are accepted, so `0…` can't pose as a second copy of an ID); the same ID on 2+ Plex accounts (nobody gets it); two Seerr users on one Plex account with differing IDs. Links made by hand, or any link not made by Seerr, are never changed, and their IDs can't be taken. The sync refuses suspect input rather than unlinking: an empty user list, users without any `plexId`, or a short or repeating paginated list. A pass that would drop more than 3 links, and over half of them, as gone from Seerr keeps those links (flagged, blocking their IDs) for up to 24 h, while users who are present still sync. A user whose Seerr settings can't be read keeps their link and is flagged. Held links and unreadable users turn `/healthz` 503. Flags go through `add_flag`/`has_flag` (membership, not equality); account names in flag text have `|` replaced. Network calls happen outside the DB, then one `write_now`. The last report (names only) is kept in `kv` `identity_sync_last` for T26.
- **Conflicts:** two Plex accounts with the same Discord ID, or a user with several IDs, are flagged and not linked (M4.4).
- **Manual changes:** a manual link or unlink sets `manual_lock=1`, and the sync never overrides it (M4.3).
- **Member search (M4.2):** the bot's REST member search, typed as a prefix, so no privileged intent is needed.
- **Coverage (M4.5):** active viewers and their play share over 365 days, from the latest snapshot.

### 2.8 Plex summaries (M8)

- The console's follow-up loop runs after each live run (and once a day as a drift check). It builds per collection an opening line under 300 characters, plus one line per current pick: the newest `collection_size` imported picks per lane, the same rule as `rotate()`, each with its `display_reason`. It writes the summary to the collection, found by title among `/library/sections/{id}/collections`. The four collections were verified: ratingKeys exist, and each carries Kometa's static summary.
- **Write call (unverified):** `PUT /library/sections/{id}/all?type=18&id=<ratingKey>&summary.value=…&summary.locked=1`. It's verified once in T39, with the owner's approval.
- Behind `summaries.enabled: false` until the handover. Kometa currently rewrites the summary at 03:15 and 15:15, so enabling the writes earlier would just flap.
- **Handover (M8.3):** the 4 `summary:` lines in `my_movie_collections.yml`, `my_tv_collections.yml`, `anime_movies.yml` and `anime_collections.yml` on nuc8-1 (verified present). It's a one-time owner-approved change (T39).
- No console route writes to Plex (spec non-goal); only the background loop does.

### 2.9 Interfaces and config

CLI: `replay <run_id> [--record]`, `explain <rec_id> | <run_id> <media_type> <tmdb_id> [--json]`, `backfill-lineage --from-db PATH --runs 1:manual,3:topoff [--dry-run]`, `archive-prune --older-than 400d`, `console`, `summaries [--dry-run|--write]`.

HTTP (console, LAN only): pages `/`, `/picks`, `/picks/{rec_id}`, `/runs/{id}`, `/graph`, `/scoreboard`, `/taste`, `/feedback`, `/identity`, `/rules`, `/settings`. JSON at `/api/graph?pick=|week=&widen=`, `/api/explain/{rec_id}`. POST routes only for rules, preview, identity and the feedback switch (M1.10). `/healthz`.

New `config.yaml` keys (non-secret; real IDs set only in `/servarrData/plex-recommender/config.yaml` on nuc8-2, with placeholders in `config.example.yaml`):
```yaml
console: { listen: "0.0.0.0:8080" }
discord:
  guild_id: ""              # twosclub server
  digest_channel_id: ""     # Activity Feed channel (a private test channel while staging)
  dm_enabled: false
  dm_allowlist: []          # Plex user IDs for staged rollout; empty = all linked viewers
  digest_enabled: false
  quiet_hours: ["22:00", "09:00"]
  dm_cap_per_7d: 2
  dm_answer_days: 7
  digest_close_days: 14
summaries: { enabled: false }
feedback: { min_responses: 8, clamp: [0.7, 1.3], answer_weight: 0.5 }
```
Secrets: a separate `ConsoleSecrets` model, because today's `Secrets` requires the Radarr and Sonarr keys. The console gets **no** Radarr, Sonarr or LiteLLM keys, so it can't add titles.

New dependencies: `fastapi`, `uvicorn`, `jinja2`, `python-multipart`, `discord.py>=2.7,<2.8` (2.7.1, 2026-03-03, verified on PyPI; Components V2 needs 2.6 or later). Pins go in `uv.lock`. Vendored, with licence files: `cytoscape.min.js`, `dagre.min.js`, `cytoscape-dagre.js`, `htmx.min.js`.

### 2.10 Dependency check for the reorder (P-1)

**The DM path (T2–T9) uses only schema v1/v2 plus the new v3 feedback tables. It needs nothing from v4 lineage and no engine deploy.**

| DM-path task | What it reads or writes | Depends on lineage? |
|---|---|---|
| T2 console skeleton | New config keys (`discord`, `console`, `summaries`, `feedback`). The old engine ignores them (pydantic default `extra='ignore'`; `Config` sets no `model_config`) | No |
| T3 migration v3 | Feedback tables only. Old engine code ignores them (§2.2) | No |
| T4 identity | Seerr; coverage from the latest `snapshot` (v1) | No |
| T5 bot core and health | `kv` (v3). The "digest failure" sticky exists but stays unused until T19 | No |
| T6 Tautulli poller | Links watch events to picks through the existing `recommendation` table (v2), by (media_type, tmdb_id). TMDB IDs come from the existing `ids.Resolver` / `id_map` (v1). TMDB details come from `http_cache` (v1) | No, but see the cache coupling below |
| T7 DM scheduler | "twosclub picks first" uses `watch_event.rec_id` from `recommendation` | No |
| T8 DM send | Pick note from `recommendation`; poster from TMDB details | No |
| T9 go-live | Console service only | No |

Couplings found, and how they're broken:

- **As built in T6** (`feedback/watch.py`, `clients/tmdb.py` `ConsoleCacheView`): the console's cache view covers `id_map` as well as `http_cache`. The resolver caches results, including "unresolved", in `id_map`, and the console resolves with less information than the engine (the weekly snapshot's library, not a live one). An "unresolved" stored under the engine's key would stop the engine trying its own Arr-title fallback for that play. So console writes to both tables go under `console:` keys; reads try the engine's row first. Other choices: specials (season 0) never count; a season counts as finished at its last aired episode (TMDB `last_episode_to_air`, or the season's `episode_count` for earlier seasons, using `>=` to tolerate numbering quirks); history is read with a 2-day lookback past the `row_id` cursor, so late-written sessions aren't missed; the launch time is set on the poller's first pass; unresolvable plays are skipped and counted; events and the cursor are written in one `write_now` (skipped when nothing changed); until the kids label set has loaded once, nothing is recorded. From the T6 review: console cache writes are best-effort (1 s busy wait, rolled back and skipped on failure), so a held lock never leaves a worker thread mid-transaction; kids are matched by TMDB id (also via TVDB, IMDb or legacy GUIDs) and by Plex rating key, and events recorded before a label arrived are re-flagged `ineligible`; history is read per configured section with `include_activity=0`, and rows without `row_id` are skipped; row errors stop the cursor before the row unless they're about that row's own data (HTTP 400/404/410/422, or a data error), which skip it and count; credentials errors (401/403) stop it, so `/healthz` reports them; more than 3 skipped rows in a pass fail the pass. Sections are fetched one after another, so rows that finished since 10 min before the previous pass are re-checked (the key makes that harmless). Key-only kids items are mapped to TMDB through the snapshot library or `id_map`; a TMDB lookup failure for one item keeps Plex-key matching. A refresh during a poll keeps its re-flag pending (generation counter). `kids_refresh` silent for 13 h turns `/healthz` 503.
- **Shared TMDB cache.** The poller refreshes details for still-airing shows (max age 1 day). Writing those into `http_cache` would overwrite rows the 7 Dec run read before the owner takes the post-run backup, and the 7 Dec backfill would drift. Fix: the console's TMDB client reads engine rows but writes only under a `console:` key prefix, and never overwrites an engine key (T6, test `test_console_never_overwrites_engine_cache_rows`). The same rule keeps later previews from changing the inputs of a Monday run.
- **The old engine is still running.** T1's `lifecycle.py` fix ships in the image but only takes effect once the engine is deployed (T17). Until then, during Monday's run, the old engine holds a write lock for the whole lifecycle loop (verified in code; it lasts as long as the Radarr/Sonarr calls for every pick, likely tens of seconds, unmeasured), and it uses Python's default 5 s busy timeout. So the console's writes use the 30 s timeout. Feedback writes that still fail go to an in-memory retry queue. Interactions are always deferred before writing (3 s rule), and console transactions stay at milliseconds, so the old engine's 5 s timeout is never at risk. The console runs its migration (`VACUUM INTO engine.db.pre-v3` + new tables) only at startup, never inside the freeze window.
- **Engine service untouched.** The console image is built as `plex-recommender:<sha>` only, without retagging `:latest`, which the engine service still uses. Adding a new service to `media.yaml` and running `stack deploy` leaves the engine's spec, and so its task, unchanged.
- **`run_followup`** (in v4) is used only by the digest and the summaries. The DM path records its health in `kv`.

**The digest (T18–T22) does depend on lineage, so it stays after T17:**

1. M6.1 must skip topoff runs. Today a topoff is stored as `kind='run'` (verified in `cli.py`); `run.run_trigger` arrives with v4 and the engine deploy (T12, T17).
2. Names in reasons (M6.6, S-Q4) come from `seed_user` (v4). Without lineage, the reasons fall back to the stored "N people watched X".
3. Failure records go to `run_followup` (v4).

So the first digest is the first scheduled run after T17 and T22: target 21 Dec (14 Dec only if both land by Fri 11 Dec). No digest is posted for the 7 Dec run (no retroactive digests).

## 3. Spec traceability

Test files are new unless marked (existing). Tests named here are the minimum. The tester adds more per task.

| AC | Tasks | Tests |
|---|---|---|
| G1 run never fails or is delayed by this feature, no DB corruption | T1, T2, T6, T12, T15, T19, T29–T31, T35, T38; process split (D1) | `test_db.py::test_writer_not_blocked_during_lifecycle`, `::test_premigration_copy`, `::test_concurrent_migrate_once`, `::test_old_engine_schema_v2_code_runs_on_v3`; `test_feedback_store.py::test_write_retried_while_other_process_holds_lock`; `test_lineage.py::test_persist_failure_does_not_fail_run`; `test_rules.py::test_rules_fail_open_reported`; `test_multipliers.py::test_failure_falls_back_to_1`; `test_cli.py::test_catch_up_after_missed_slot`; `test_supervisor.py::test_loop_crash_isolated`; T17 rehearsal |
| G2 nothing needs the desktop | T32, T34 (no LLM in the console/feedback paths) | `test_preview.py::test_no_llm_calls`; `test_feedback_*` use no LLM client |
| G3 one alert per outage | T5, T9 (Kuma monitor) | `test_health.py::test_gateway_down_15min_503_once`, `::test_digest_failure_sticky_until_success` |
| M1.1 LAN-only access, owner only | T2, T27 (D3 (b): LAN access list only, accepted risk R17) | Owner check from outside (T27); `test_web.py::test_post_requires_csrf` |
| M1.2 picks list | T23 | `test_web_picks.py::test_filters_library_status`, `::test_dry_and_preview_marked_not_live` |
| M1.3 under 2 s with a year, phone usable | T23–T26 | `test_web_perf.py::test_pages_under_2s_synthetic_year` (52 runs) |
| M1.4 why page = `explain` | T14, T23, T36 | `test_explain.py::test_cli_json_equals_console_context`, `::test_feature_contributions_and_rank` |
| M1.5 older picks show gaps | T14, T16, T23 | `test_explain.py::test_backfill_gaps_rendered_not_blank` |
| M1.6 lineage graph | T24 | `test_graph.py::test_pick_ego_graph_nodes_edges`, `::test_feeds_edge_pick_to_later_seed`, `::test_default_view_size_cap` |
| M1.7 scoreboard | T25 | `test_metrics.py::test_watch_rate_60d_counts_and_too_few`, `::test_pending_until_date`, `::test_seen_it_separate`, `::test_disk_vs_threshold` |
| M1.8 taste profile with exclusions | T25, T29 | `test_metrics.py::test_excluded_seeds_shown_with_reason` |
| M1.9 feedback health | T26 | `test_feedback_views.py::test_weekly_rollup_numbers` |
| M1.10 only rules, identity, switch editable | T23, T26, T33, T36 | `test_web.py::test_only_allowed_post_routes` |
| M2.1 per-pick seeds, weights, viewers, features, rank | T10–T12 | `test_lineage.py::test_seed_edges_and_seed_users_persisted`, `test_pipeline_golden.py::test_picks_unchanged` |
| M2.2 settings + rules in effect + which changed outcome | T12, T31 | `test_lineage.py::test_run_input_config_hash`; `test_rules.py::test_effect_changed_outcome` |
| M2.3 replay reproduces | T13, T14 | `test_replay.py::test_replay_identical_after_cache_overwritten` |
| M2.4 29 Nov picks backfilled | T16, T17 | `test_backfill.py::test_topoff_caps_from_recorded_picks`, `::test_recommended_as_of_run`, `::test_unmatched_pick_marked_gap`, `::test_two_source_backups_7dec_and_29nov`; `test_watch.py::test_console_never_overwrites_engine_cache_rows`; T17 prod check: all picks of runs 1, 3 and 7 Dec have lineage |
| M2.5 pick that became a seed is linked | T24 | `test_graph.py::test_feeds_edge_pick_to_later_seed` |
| M3.1 four rule types | T29, T30 | `test_pins.py::test_block_drops`, `test_rules.py::test_seed_title_and_genre_excluded_from_profile` |
| M3.2 pin limits, refusals, expiry | T28, T30, T31 | `test_pins.py::test_pin_replaces_lowest`, `test_rules.py::test_pin_refused_hard_rules`, `test_effects.py::test_pin_expires_after_next_live_run`, `test_pins.py::test_topoff_with_an_active_pin_in_the_db_passes_no_pins` |
| M3.3 preview under 10 s | T32, T33 | `test_preview.py::test_diff_picks_and_movers`, `::test_under_10s_fixture`, `::test_llm_held_constant` |
| M3.4 validation | T28, T33 | `test_rules.py::test_unknown_genre_refused`, `::test_pin_and_block_conflict_refused` |
| M3.5 apply, undo, history | T28, T31, T33 | `test_rules.py::test_soft_delete_keeps_history`, `::test_affected_run_shown` |
| M3.6 standing kids rule | T29, T33 | `test_rules.py::test_kids_labelled_never_seed`; `test_web_rules.py::test_kids_rule_not_deletable` |
| M4.1 Seerr sync | T4 | `test_identity.py::test_seerr_sync_extracts_only_discord_ids` |
| M4.2 manual mapping | T5, T26 | `test_web_identity.py::test_manual_link_from_search` |
| M4.3 manual overrides sync | T4, T26 | `test_identity.py::test_manual_lock_survives_sync` |
| M4.4 one-to-one | T3, T4 | `test_identity.py::test_conflicting_discord_id_flagged_not_linked` |
| M4.5 coverage | T4, T26 | `test_identity.py::test_coverage_share_of_plays` |
| M4.6 unlinked never DM'd | T7 | `test_schedule.py::test_unlinked_not_eligible` |
| M5.1 trigger | T6 | `test_watch.py::test_movie_watched_status_1`, `::test_season_final_and_last_aired`, `::test_once_per_season_ever` |
| M5.2 no kids DMs | T6 | `test_watch.py::test_kids_label_never_prompted` |
| M5.3 limits | T7 | `test_schedule.py::test_two_per_rolling_7d`, `::test_quiet_hours_hold_until_9`, `::test_dst_boundary`, `::test_pick_priority_then_recency_rest_dropped` |
| M5.4 within 24 h, no backfill | T6, T7 | `test_watch.py::test_before_launch_ignored`; `test_schedule.py::test_older_than_24h_dropped` |
| M5.5 content | T8 | `test_dm.py::test_layout_9_components_poster_and_pick_note` |
| M5.6 first DM, Not me | T8, T26 | `test_dm.py::test_first_contact_names_account_and_not_me`, `::test_not_me_optout_and_flag` |
| M5.7 stop and turn back on | T8 | `test_dm.py::test_stop_immediate_and_reenable` |
| M5.8 answers, 7-day change window | T8 | `test_dm.py::test_change_within_7_days_then_expired` |
| M5.9 undeliverable | T8 | `test_dm.py::test_forbidden_marks_undeliverable_no_retry` |
| M6.1 one digest per qualifying run, within 1 h | T19 | `test_digest.py::test_qualifying_runs_only` (topoff, dry, preview, skipped excluded) |
| M6.2 nothing else in the channel, no pings | T5, T18, T19 | `test_digest_render.py::test_mentions_escaped_allowed_none`; `test_digest.py::test_bot_never_sends_other_channel_messages` |
| M6.3 edits only, never a duplicate | T19, T20 | `test_digest.py::test_timeout_then_adopt_existing_no_duplicate`, `::test_deleted_not_reposted` |
| M6.4 at most 8 picks, "+N more" | T18 | `test_digest_render.py::test_top8_by_score_plus_more` |
| M6.5 layout | T18 | `test_digest_render.py::test_group_order_and_header_footer` |
| M6.6 3 lines, 80-char reason, posters decision | T18 | `test_digest_render.py::test_worst_case_8_picks_within_40_components_4000_chars`, `::test_reason_truncated_80` |
| M6.7 status and Plex link | T21 | `test_digest.py::test_playable_link_within_hour`, `::test_failed_download_not_coming` |
| M6.8 answer from the post | T18, T20 | `test_digest.py::test_select_answer_stores_and_confirms` |
| M6.9 one answer, changeable | T3, T20 | `test_digest.py::test_latest_answer_replaces` |
| M6.10 private confirmation | T20 | `test_digest.py::test_confirmation_ephemeral_no_other_answers`, `::test_unlinked_note` |
| M6.11 counts, no names, within 5 min | T18, T20 | `test_digest_render.py::test_counts_zero_omitted_no_names`; `test_digest.py::test_dirty_edit_within_60s` |
| M6.12 closing at 14 days | T20 | `test_digest.py::test_close_removes_controls_freezes_counts`, `::test_answer_after_close_rejected` |
| M6.13 attribution | T20 | `test_digest.py::test_linked_vs_anonymous_storage` |
| M6.14 console shows answers with names | T23, T26 | `test_web_picks.py::test_why_page_lists_responders` |
| M7.1 bounded multipliers, at least 8 | T35 | `test_multipliers.py::test_no_move_under_8`, `::test_clamped_0_7_1_3` |
| M7.2 per-viewer cap | T35 | `test_multipliers.py::test_single_clicker_capped` |
| M7.3 Not for me drops the seed; Seen it isn't a miss | T25, T35 | `test_multipliers.py::test_not_for_me_removes_engagement`; `test_metrics.py::test_seen_it_separate` |
| M7.4 multipliers visible | T36 | `test_web_feedback.py::test_multiplier_page_and_why_movement` |
| M7.5 switch | T35, T36 | `test_multipliers.py::test_switch_off_all_1_collection_continues` |
| M7.6 kids feedback ignored | T35 | `test_multipliers.py::test_kids_feedback_ignored` |
| M8.1 summaries after each live run | T38 | `test_summaries.py::test_one_line_per_current_pick_with_names` |
| M8.2 opening line under 300 | T38 | `test_summaries.py::test_opening_under_300` |
| M8.3 single writer, survives Kometa | T39 | Owner-approved live verification (T39) |
| M8.4 failure doesn't fail the run | T38 | `test_summaries.py::test_plex_error_recorded_in_followup` (and it runs outside the engine) |
| S4 0 limit violations | T7 | `test_schedule.py` property test over random finish streams |

## 4. Test strategy

**Unit, offline (`uv run pytest -q`; 23 tests pass today):**

- **Synthetic fixtures only:** invented usernames, no real IDs or tokens.
- `tests/fixtures/cycle_small/`: a snapshot of about 40 plays, a pre-filled `http_cache` and canned LLM answers, enough for `run_cycle` to give stable picks in 4 lanes. It anchors the golden test (T11: picks identical before and after the refactor) and the replay, backfill and preview tests.
- **External services:** `httpx.MockTransport` for Plex, Seerr and Tautulli (the existing pattern in `test_tautulli.py`). Fake Radarr/Sonarr as in `test_lifecycle.py`.
- **Discord:** logic lives in pure functions over the DB. A minimal fake (`FakeInteraction`, `FakeChannel` that records sends and edits and can be told to time out, return Forbidden or Unknown Message) covers the glue. Render tests assert component counts and character totals, including the worst case of 8 picks with 90-character titles and 3-digit counts.
- **Time:** functions take `now`. Quiet hours and caps are tested across the DST change (1 Nov / 8 Mar).
- **Concurrency:** two `DB` connections on a temp file. One holds a write transaction, and the test proves the other writes within `busy_timeout`. The lifecycle test injects a hook into the fake Arr to write from a second connection mid-loop.
- **Performance:** a synthetic year (52 runs × 1,200 candidates) for the console pages (M1.3). The preview fixture is timed (M3.3).

**Against live systems, read-only, by the main session:**

- GETs only: Tautulli `get_history`, Seerr users and notifications (count `discordIds`, print nothing), Plex label filter, `recentlyAdded`, `/identity`.
- **Rehearsal (T17):** on nuc8-2, copy the prod DB to a scratch directory, then in a throwaway container with no API keys except TMDB:
  - migrate the copy;
  - `backfill-lineage` against the 29 Nov backup (runs 1, 3) and the 7 Dec post-run backup (7 Dec run), which must reproduce every recorded pick (32 + the 7 Dec picks);
  - `replay` runs 1, 3 and 7 Dec;
  - `dry-run --snapshot <7 Dec run> --no-llm` with old and new code, which must give the same picks;
  - measure peak RSS.

  Nothing touches the live DB.
- **Discord staging:** a private test channel in the twosclub server, plus a DM allowlist containing only the owner. The real channel is configured only after staging passes (T9, T22).

## 5. Deployment and ops

| Item | Plan |
|---|---|
| **Where** | Both services on **nuc8-2** (pinned), built from the same repo (different tags until T17, the same `<sha>` after), both mounting `${LOCALDATA}/plex-recommender:/data` (local disk; verified `/servarrData` is on nuc8-2's root LV, not NFS). The console gets an explicit `plex-recommender:<sha>` from T9. The engine keeps running today's `:latest` image until T17 (P-2), so **nobody retags `:latest` before T17**. From T17, both services pin explicit `<sha>` tags in `media.yaml`. Otherwise an engine restart after a console-only build would silently pick up unreviewed code |
| **Memory** | Engine stays at 256 MB (measured peak 92 MB in tech-options; T13 measured 86 MB for a cycle and 94 MB with recording, lineage and the archive save (dev DB copy, snapshot 10); T17 re-measures on the prod copy). Console limit 384 MB: Python + FastAPI + discord.py + one preview at about 100 MB. nuc8-2 has 2,140 MB available (verified 2026-11-30) |
| **Exposure** | Console on port 8080, overlay only, no published port. NPM proxy host `recommender.swarm.localdomain` → `http://media_plex-recommender-console:8080` with access list 1 (LAN) only, no basic auth (D3 (b)). **Accepted risk (R17):** any LAN device or tailnet device can open the console, see viewer names and change rules and the identity map. CSRF protection stays, so a web page opened on the LAN can't make changes through the owner's browser. **Host allowlist (added in T2):** the console answers only to the Host names in `console.allowed_hosts` (code default: `localhost`, `127.0.0.1`; nuc8-2's `config.yaml` adds `recommender.swarm.localdomain` and `media_plex-recommender-console`). Without it, DNS rebinding would let a hostile page become same-origin, defeating the CSRF origin check and reading the pages. This relies on NPM forwarding the original Host (its stock `proxy_set_header Host $host`), checked in T27. No DNS change: the AdGuard wildcard `*.swarm.localdomain` → NPM covers it (networking.md). Tailscale: the subnet router SNATs to nuc8-2's LAN address, so tailnet clients pass the LAN list (networking.md and tailscale/README, not tested). Remote name resolution needs Tailscale split DNS for `swarm.localdomain` (tailscale/README step 5, "optional"); the owner checks whether it's set. The Discord bot is outbound-only. Nothing new is public |
| **Secrets (names only, nuc8-1 `~/smarthomeserver/.env`, names also in `.env.orig`, copy in 1Password)** | New: `RECOMMENDER_DISCORD_BOT_TOKEN` (→ `DISCORD_BOT_TOKEN` in the console service only). Reused in the console: `RECOMMENDER_TMDB_API_KEY`, `RECOMMENDER_TAUTULLI_API_KEY`, `RECOMMENDER_PLEX_TOKEN`, `RECOMMENDER_SEERR_API_KEY`. **Not given to the console:** Radarr, Sonarr, LiteLLM keys, the Kuma push URL. Discord guild/channel IDs and Plex user IDs live only in nuc8-2's `config.yaml` and `engine.db`, never in the repo (AGENTS.md rule 3) |
| **Monitoring** | Keep "Plex recommender (weekly)". New Kuma push monitor "Plex recommender console", fed by heartbeat-pusher checking `http://media_plex-recommender-console:8080/healthz`, notifying twosclub Admins only, with no resend. Kuma alerts on state change, which gives one alert per outage (G3). The run report and `run_followup` record digest and summary failures |
| **Backups** | `engine.db` is covered by the nightly `VACUUM INTO` dump + rsync + ZFS snapshots (media.md, tech-options §3). New irreplaceable data (feedback, identity, rules) can tolerate 24 h of loss. In code: `engine.db.pre-v{N}` before each migration. Keep `engine-backup-20261130-prelineage.db` until T17's backfill is verified, and copy it off nuc8-2 now (owner action O1) |
| **Deploy procedure** | As in README/media.md, except the build tags only `plex-recommender:<sha>` (README's command also tags `:latest`; skip that until T17): rsync the repo to nuc8-2, `docker build -t plex-recommender:<sha> .`, set the tag in `media.yaml`, then `docker-compose -f media.yaml config \| docker stack deploy -c - media` on nuc8-1 (or `docker service update --image …` for one service). Log in smarthomeserver `ops-log.md`; update `services.md`, `media.md` and `monitoring.md` in the same commit |
| **Freeze** | No deploy or restart of either service, no config flag change, and no Kometa or NPM change, from **Sun 18:00 to Mon 14:00** Chicago in any week. ~~This week it starts Sat 5 Dec 00:00.~~ (dropped 2026-12-01) The engine deploys only after a PASSED T17 rehearsal: Thu 3 or Fri 4 Dec if it passes, else after the 7 Dec run (P-2 revised). Every engine deploy needs a PASSED rehearsal (T17-style) on a prod copy. The console may deploy outside the freeze, because it can't affect the run (D1, §2.10) |
| **Kill switch** | `docker service scale media_plex-recommender-console=0` stops all new behaviour, and the weekly run is unaffected. Config flags `dm_enabled`, `digest_enabled` and `summaries.enabled` turn features off without a deploy (console restart) |

**Timeline (targets, not commitments):**

| When | What |
|---|---|
| Mon 30 Nov | Owner approves the revised plan. O1 (off-node copy of the 29 Nov backup). Start O2–O4 now (Discord app, token, invite, test channel): T9 needs them by Thu 3 Dec |
| Tue 1 – Thu 3 Dec | T1–T8 (DB hardening, then the DM path) |
| Fri 4 Dec, by 18:00 | **Target:** T9, the console service live on its own (engine untouched). The owner tests DMs to themselves, then, with the owner's OK, all linked viewers. If T2–T8 aren't PASS or staging isn't clean by 18:00, DMs go live after Mon 7 Dec 14:00 |
| Tue 1 – Fri 4 Dec | **Revised 2026-12-01:** T17 rehearsal on a prod copy; engine deploy Thu 3 or Fri 4 Dec 09:00–15:00 if it passes, then the prod backfill of runs 1 and 3 |
| Sun 6 Dec 18:00 – Mon 7 Dec 14:00 | Freeze (both services; the Sat 5 Dec start is dropped) |
| Mon 7 Dec 10:00 | Run on today's engine image. **Owner takes `engine-backup-20261207-postrun.db` as soon as the run finishes** (afternoon at the latest) |
| Week of 7 Dec | T9 if it slipped; T10–T16 (lineage) |
| Around Fri 11 Dec | (Path B only) T17: rehearsal on a prod copy (runs 1, 3 and 7 Dec must replay exactly), engine deploy outside the freeze with owner OK, prod backfill of runs 1, 3 and 7 Dec |
| Week of 14 Dec | T18–T22 (digest). First digest: 21 Dec run; 14 Dec only if T17 and T22 both land by Fri 11 Dec |
| Afterwards | Console pages (T23–T27), rules (T28–T34), feedback influence (T35–T37), summaries (T38–T39) |

**Owner actions (flagged; nothing here is done by an agent without the owner's OK):**

- **O1** Copy `nuc8-2:~/backups/engine-backup-20261130-prelineage.db` off nuc8-2 (for example to nuc8-1 `~/backups/`). Don't delete either copy until T17 has verified the backfill.
- **O1b** (optional on path A, mandatory on path B) Mon 7 Dec, as soon as the run finishes: `sqlite3 /servarrData/plex-recommender/engine.db ".backup ~/backups/engine-backup-20261207-postrun.db"` on nuc8-2, plus an off-node copy. Before any other run, dry run or collect.
- **O2** Create the Discord application "twosclub" in the developer portal. Bot user, Public Bot off, no privileged intents. Put the token in nuc8-1 `.env` as `RECOMMENDER_DISCORD_BOT_TOKEN` (and in `.env.orig` and 1Password).
- **O3** Invite the bot to the twosclub server with scope `bot` only. Permissions: View Channel, Send Messages, Read Message History. Grant them through channel overrides on the Activity Feed channel and a private test channel only. DMs need no permission. Read Message History exists only for the duplicate check in M6.3.
- **O4** Put the guild ID, test-channel ID (staging) and later the Activity Feed channel ID in nuc8-2's `/servarrData/plex-recommender/config.yaml`.
- **O5** Approve and review the `media.yaml` service, then the NPM proxy host with access list LAN (no basic auth, D3 (b)). Check Tailscale split DNS for `swarm.localdomain`.
- **O6** From outside (cellular, no Tailscale), confirm the console is unreachable (M1.1 "verified from outside"; LAN tests prove nothing, per networking.md).
- **O7** Approve each engine deploy (T17, T34, T37), the prod backfill (T17), staged go-lives (T9, T22) and the Kometa summary handover (T39).
- **O8** Kuma: create the console push monitor and append it to `KUMA_MONITORS` (monitoring stack redeploy).

## 6. Risks and unknowns

| # | Risk or unknown | Status | Mitigation |
|---|---|---|---|
| R1 | Pipeline refactor (T11) changes live picks | **Verified mitigable** | Golden fixture test, plus T17 requiring exact reproduction of every recorded pick (runs 1, 3 and 7 Dec) from the two backups before deploy. No refactored-engine deploy before 7 Dec (P-2) |
| R2 | The backup doesn't hold run 1's exact inputs | **Verified OK** | Cache fetch times and config mtime checked today (§2.3). Residual: a TMDB 404 cached as `{}` is replayed as such (correct) |
| R3 | SQLite contention between the two services | **Verified in code**, fix planned | `lifecycle.update` holds a write lock across network calls; T1 fixes it, but the fix only runs once the engine is deployed (T17). Until then the console, live from T9, must tolerate the old engine's lock during Monday's run: 30 s timeout plus a retry queue for feedback writes (§2.10). WAL + `busy_timeout` 30 s; interactions defer within 3 s before writing; no long read transactions in the console. Local disk, not NFS (verified) |
| R4 | A restart after the Monday slot skips the week | **Verified in code** (`_next_run`) | Two services (console deploys never touch the engine), freeze window, D4 catch-up (deployed with T17) |
| R5 | Discord limits | **Verified** (docs + discord.py 2.7.1 source) | Layout A: 26 of 40 components, about 3,400 of 4,000 characters worst case; render tests enforce it |
| R6 | Masked links in V2 Text Displays render as links on mobile; select state after edits | Unverified | Staging test (T22). Fallback: a link button per playable pick (adds up to 8, giving 34 of 40) |
| R7 | DM reach (linked viewers who allow DMs from server members) | Unverified | Undeliverable tracked (M5.9, M1.9); the digest covers the rest |
| R8 | Plex collection summary write endpoint, and Kometa leaving the summary alone without `summary:` | Unverified | T39 verifies on one collection with the owner first; a daily drift check rewrites if needed; rollback = restore Kometa files from backup |
| R9 | `app.plex.tv` link opens the mobile app | Unverified | Accepted; it opens Plex Web otherwise |
| R10 | Archive size per prod run | **Measured in T13** (dev DB copy, snapshot 10, cache-only cycle): 2,397 responses, 25.6 MB raw JSON → **10.3 MB** for a first run (2.5x zlib; the bodies are already compact). A run whose bodies are unchanged adds **0.6 MB** (mappings only). Weekly runs land in between: details (30-day cache) are shared, the weekly lists (recommendations, discover, trending) are new, so roughly 3–6 MB/week, about 0.2–0.3 GB/year | Deduplicated blobs, compressed as they're recorded (the run holds ~the archive's size, not every parsed body). **Peak RSS (T13, dev DB copy, snapshot 10): 86 MB for the cycle alone, 94 MB with recording, lineage and the archive save**, well under the engine's 256 MB. `archive-prune --older-than 400d` (refuses < 30 days without `--force`) is run by the owner when wanted; previews pruned at 30 days (T32) |
| R11 | Preview under 10 s when seed exclusions cause TMDB misses | Partly verified (0.8 s warm cycle) | Misses are a few `/recommendations` pages; T32 times a cold-miss fixture |
| R12 | Search Guild Members works without GUILD_MEMBERS | Verified in the docs, untested live | Fallback: the owner enables the GUILD_MEMBERS intent (allowed without verification under 100 servers) |
| R13 | Two processes migrating at once | Design | `BEGIN IMMEDIATE` + re-check. Until T17 the services run different images: the console (schema up to v3) and the old engine (v2 code, which ignores newer tables; verified in `db.py`). From T17, same tag for both, engine deployed first |
| R14 | Reviewer agent blocks names in reasons (stale rule) | **Resolved** 2026-11-30 (P-3) | `.claude/agents/reviewer.md` now follows owner-answers.md |
| R15 | Seerr notification settings expose other secrets | **Verified** | Extract `discordIds` only; never log bodies; test asserts nothing else is stored |
| R16 | Low response volume keeps multipliers at 1.0 for months | Expected | Prompt on all finishes; M7.3 profile effect works from the first answer; console shows counts |
| R17 | Any LAN or tailnet device can open the console (viewer names, rules, identity map) | **Accepted by the owner** (D3 (b)) | LAN access list, no internet exposure (verified from outside in T27), CSRF on every POST, and every change recorded with a timestamp (rules history, identity `updated_at`/`source`) |
| R18 | Console TMDB refreshes overwrite cache rows the 7 Dec run read, before the post-run backup | **Found in the reorder check**, fix planned | The console writes only `console:`-prefixed cache keys (T6 test). The owner takes the backup right after the run (O1b) |
| R19 | The 7 Dec picks can't be backfilled exactly | Same mechanism as 29 Nov, unverified until T17 | The post-run backup freezes the run's inputs; T6 keeps engine cache rows untouched; any unmatched pick is marked as a gap (M1.5) |

## 7. Decisions (decided by the owner, 2026-11-30)

The binding record is "Decisions on the plan" in owner-answers.md.

| # | Question | Decided | What it means for the plan |
|---|---|---|---|
| P-1 | Build order | **DMs before lineage** | T1, then the DM path (T2–T9), then lineage (T10–T17), then the digest (T18–T22) and the rest. Dependency check in §2.10 |
| P-2 | Engine deploy before 7 Dec | **Hold** (revised 2026-12-01: allowed after a passed rehearsal, see below) | The engine service isn't touched before the 7 Dec run. Owner backup after the run (O1b); the 7 Dec picks are backfilled with runs 1 and 3 in T17 |
| P-3 | Reviewer agent's stale rule | **Fixed** | R14 resolved |
| D1 | Process model | **(a) Two Swarm services from one image** (engine + console) | §1, §2.1, §5 |
| D2 | What feeds the feedback multipliers | **(a) Design §4.7:** 60-day conversions (weight 1) plus feedback answers (weight 0.5). Digest Want = success, Not for me = failure, Seen it excluded; DM Loved 1 / OK 0.5 / Not for me 0; DMs on non-pick titles feed genre buckets only | §2.5, T35 |
| D3 | Console "owner only" enforcement | **(b) LAN access list only, no basic auth** | Accepted risk R17: any LAN or tailnet device can open the console. §5, O5, T27 |
| D4 | Catch-up after a missed Monday slot | **(a) Same-day catch-up** within 12 h | T15, deployed with the engine in T17 |

No decisions are open.

## Decisions for the owner

- **DECIDED 2026-12-01 (owner delegated: "you decide and move forward"): loosen the freeze; P-2 revised.** The deploy freeze is only Sun 18:00–Mon 14:00 around each Monday run (the extra Sat 5 Dec 00:00 start is dropped). The engine may deploy before 7 Dec: T17's rehearsal runs first on a prod copy (backfill runs 1:manual and 3:topoff from the 29 Nov backup: all 32 picks reproduced in order, then a dry run); if it passes, deploy Thu 3 or Fri 4 Dec, so the 7 Dec run is the first live run on the new engine and records native lineage (the 7 Dec backup and its backfill become unnecessary; O1b is optional). If the rehearsal fails, keep today's engine for 7 Dec as before. Every live step still needs the owner's OK. The console (T9) stays running through the Monday window.

- **DECIDED 2026-12-01 by the owner: (b) Tautulli friendly names.** Implemented in T24b. Original question: **Names in reasons (from the T18 review), before T22:** reasons name viewers by `seed_user.user_name`, which is the Tautulli `user` field (the Plex username, often a handle like "priya_r93"), not Tautulli's friendly name that the Activity Feed uses ("Priya has watched…"). Options: (a) keep usernames; (b) carry Tautulli's `friendly_name` in the snapshot and name viewers by it (an engine change: snapshot + profile, so it would ride with a later engine deploy); (c) a name map in config. Only viewers with plays are ever named (never a Seerr requester).
- **OPEN (from the T26 review), for the owner: store why a finish got no DM?** As built, `/feedback` shows a "No DM" count per week; the reasons (cap, quiet hours, too old, not linked, not on the allowlist) are only in the console's logs. During the staged rollout, allowlist expiries will dominate that count, hiding cap drops (the S3 cadence question). Option A (as built): logs only. Option B: write the reason into `watch_event.state` (free TEXT, e.g. `dropped:cap`; no schema change) and show it per week. Recommendation: B, small, before DMs go to all viewers (T9 step 12).
- **DECIDED in T29 (main session, from the review): the kids rule and the owner rules fail open separately.** Plan §2.4 said a rule-load failure runs "without owner rules and without the kids exclusion". As built, each part fails on its own: Plex labels unreadable → no kids rule; rules unloadable → no owner rules; the other part still applies. Both failures are named in the report and the Kuma message. **Owner note:** Kuma stays "up" with a text suffix ("; kids rule NOT applied"), and Kuma doesn't alert on message text, so a lasting label failure is only visible in the report and on the taste page. Option: push "down" after N consecutive runs without the kids rule. Not built; owner's call.
- **DECIDED in T30 (main session; the owner may overturn): what a pin overrides.** A pin passes the engine's hard rules at run time (TMDB details, not adult, the engine's lane, not on the server or requested, not recommended before, not blocked, not kids-labelled (unknown labels skip every pin), a TVDB id for shows), and nothing else: it overrides the soft filters (votes, rating floors, excluded genres/keywords, runtime, mid-franchise) **and the "someone already watched it" drop**, but **not release status** (changed after the T30 review: an unreleased movie or a show whose season 1 hasn't aired would be added, never download, and count as a failed pick; refused at save and skipped at run time as `not_released`) (a pin is a deliberate choice; a watched title that's still on the server is refused as "already on the server" anyway). Save time and run time share one function (`rules.pin_refusal`). A pin outside the candidate pool is scored with the lane's own normalization constants, so no other title's score moves. A pin takes the lowest-scored non-pin pick's slot; if the lane is under its cap (too few survivors), it fills a free slot: the count never exceeds the cap (M3.2).
- **DECIDED in T30: blocks fail closed.** If the owner rules can't be loaded, the cycle still runs (report, lineage) but nothing is added, and the Kuma push is "down" with "owner rules NOT applied … nothing was added". Seed exclusions keep failing open (T29). Dry runs show the cycle without blocks and pins, and say so.
- **DECIDED 2026-12-01 (owner): start-up-style ops.** "We are working in the development phase of a homelab, not a corporate or commercial production environment. Think more start-up." No freeze windows; the only timing rule is not to restart the engine while a run is in progress (Monday around 10:00 Chicago; the same-day catch-up covers a missed slot). Deploys get one go-ahead from the owner and a short checklist, not a long runbook with an OK per step; the existing runbooks stay as reference. Kept: a DB backup before any schema migration, secrets and Discord IDs never in repo files, a quick check after each deploy, and asking before outward-facing or destructive actions (batched into one question). The code done gate (tester + reviewer) is unchanged.
- **DECIDED in T32 (main session): a preview shows the next run on the latest data,** not a replay of this week's run: this week's picks are already in `recommended`, and a rule acts on what comes next, which is what the owner decides about. The page labels it so and shows the snapshot's date (M3.3's "this week's picks" read as "this week's preview"). Only the proposed cycle is persisted (`kind='preview'`); its lineage and inputs are pruned after 30 days, the diff stays.
