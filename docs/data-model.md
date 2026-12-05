# Data model

Everything persistent lives in one SQLite file, `engine.db` (`/data/engine.db` on nuc8-2), opened by both the engine and the console. The schema is the `SCHEMA` list in `src/recommender/db.py`; its comments are the column-level reference. This page says what each table is for, who writes and reads it, how long rows live, and which schema version added it. Flows that use these tables are in [sequences.md](sequences.md).

## Schema versions and the migration rule

| Version | Added | First deployed |
|---|---|---|
| v1 | `id_map`, `http_cache`, `run`, `snapshot` | 2026-11-29 (phase 1) |
| v2 | `recommendation` | 2026-11-29 (phase 4, first live run) |
| v3 | Viewer feedback: `identity`, `discord_optout`, `dm_event`, `watch_event`, `prompt`, `feedback`, `digest`, `digest_pick`, `kv` | `3418a24`, 2026-12-01 (the engine deploy migrated v2 to v4 in one go) |
| v4 | Lineage and replay: `run` columns, `run_input`, `profile`, `seed`, `seed_user`, `candidate`, `candidate_seed`, `recommendation_event`, `response_blob`, `run_response`, `run_followup`; digest columns; `seed_user.display_name` | engine `3418a24`, 2026-12-01 |
| v5 | Owner rules: `owner_rule`, `run_rule` | `796daa1`, 2026-12-01 |
| v6 | Pick explainer: `explanation`, `explanation_flag`, `explanation_attempt` | `ba10f98`, 2026-12-03 |
| v7 | Ask bot: `ask`, `ask_title`, `ask_confirm`, `ask_request` | console `32132ed`, 2026-12-04 |

How migration works (`db.DB._migrate`):

- `PRAGMA user_version` is the version. Whichever process opens the file first with newer code migrates it, inside one `BEGIN IMMEDIATE` (one migrator across processes), applying each pending script and bumping the version.
- Before migrating an existing file to vN it writes `engine.db.pre-vN` with `VACUUM INTO`. It never overwrites an existing copy, so after a restore-and-redeploy move a stale copy aside first.
- Code whose `SCHEMA` is shorter than the file's version returns early and runs as is. That is how the engine stays on `65b652f` (v6 code) on a v7 database.

**Rules for changing the schema:**

1. **A deployed version is frozen.** Never edit a shipped entry of `SCHEMA`; a database already at that version never re-runs it. Add a new version instead (v4 gained columns for the digest after v3 shipped; v5 onward exist for the same reason).
2. **Additive only.** New tables and new nullable columns, so the previous image keeps working on the new file and can be the rollback.
3. **No `CHECK` constraints on status columns.** Status values are free `TEXT` with the allowed values in a comment, because widening a `CHECK` means rebuilding the table.
4. **Key columns are `NOT NULL`**, and non-rowid keys use `INT` rather than `INTEGER` so a NULL fails instead of becoming a rowid.
5. Take a backup before any deploy that migrates (start-up-style ops checklist).

**Rules for writing:** keep every write transaction short and commit before any network call (both processes share the lock, 30 s busy timeout). Console writes go through `feedback/store.py` (`write_now`, or `save_or_queue` for viewer answers). The console's cache writes use a `console:` key prefix (`clients/tmdb.py` `ConsoleCacheView`) so it never changes an engine input.

## Engine core

| Table | Purpose | Written by | Read by | Retention | Since |
|---|---|---|---|---|---|
| `id_map` | Plex GUID or play key to TMDB id; NULL means looked up and unresolvable | `ids.Resolver` via `DB.put_id` (console under `console:` keys) | `ids.py` | Forever | v1 |
| `http_cache` | TMDB responses (and LLM answers under `llm:` keys), with fetch time; callers apply max ages | `clients/tmdb.py`, `llm.py` | same; `backfill.py`, `clients/tmdb.cached_details` | Overwritten per key, never pruned | v1 |
| `run` | One row per collect, run, dry-run, preview: kind, status, summary JSON. v4 adds `run_trigger` (schedule, manual, topoff), `snapshot_run_id`, `lineage` (native, backfill, none), `lineage_gaps` | `DB.start_run`/`finish_run`, `lineage.py`, `preview.py` | nearly everything; the console polls it to notice a new run | Forever | v1, v4 |
| `snapshot` | The JSON inputs of a run (plays, library, Arr, requests, kids), for replay | `DB.save_snapshot` | `profile`/`dry-run`, `rules.py`, `preview.py`, `feedback/watch.py`, `ask/history.py`, `console/metrics.py` | Forever (no prune; tens of MB each) | v1 |
| `recommendation` | Every title the engine actually added, with status (`added`, `imported`, `converted`, `not_converted`, `failed_download`). `UNIQUE (media_type, tmdb_id)`: a title is never re-added | `act.add_picks`, `lifecycle.py` | engine exclusions, console pages, DMs and digest (`rec_id`), explainer, ask log | Forever, by design | v2 |

## Lineage and replay (v4)

Written for live runs and dry runs by `lineage.persist_cycle` in one transaction, and for pre-v4 runs by `backfill.py`. A run recorded again replaces its rows.

| Table | Purpose | Written by | Read by | Retention |
|---|---|---|---|---|
| `run_input` | Effective config (and hash) and every non-snapshot input: `today`, the `recommended` keys, resolved LLM suggestions per lane, rule inputs | `lineage.py` | `explain.replay`, `preview.held_llm`, why page, explainer facts | Forever; preview rows 30 days |
| `profile` | Taste profile per run and lane (JSON) | `lineage.py` | `/taste` | as above |
| `seed` | Seed titles per run and lane: rank, strength, finishers, `excluded_by` | `lineage.py` | `explain.py`, graph, explainer facts, ask log | as above |
| `seed_user` | Which viewers made a seed (engagement, finished, share); `display_name` for display | `lineage.py` | `explain.py`, graph, `explainer/check.known_names` | as above |
| `candidate` | Every candidate a lane saw: outcome (`picked`, `ranked`, `dropped`, `pinned`, `displaced_by_pin`), drop reason, score, features, slot | `lineage.py`, `preview.py`, `backfill.py` | why page, `/picks` for dry runs and previews, explainer, metrics | as above |
| `candidate_seed` | Seed-to-candidate edges, forward and reverse, with weights | `lineage.py`, `backfill.py` | `explain.py`, graph, explainer facts | as above |
| `response_blob` | Each distinct TMDB/LLM body a run read, zlib JSON keyed by SHA-256 | `archive.save` | `archive.load` | Until `recommender archive-prune` |
| `run_response` | Run to cache key to blob hash | `archive.save` | `explain.replay` (`ArchiveTmdb`) | Until `archive-prune` |
| `recommendation_event` | Status history of each pick (imported, converted, `promotion_failed`, ...) | `lifecycle.py` | `lifecycle.py` only (deduplicates events); no console page reads it yet | Forever |
| `run_followup` | Latest status per run of a follow-up job: kind `digest` or `explain` (`summaries` reserved) | `feedback/digest.py`, `explainer/service.py` | run page, `/explanations` | Forever |

## Owner rules (v5)

| Table | Purpose | Written by | Read by | Retention |
|---|---|---|---|---|
| `owner_rule` | Rules the owner saved on `/rules`: `block`, `pin` (one live run, then `consumed_run_id`), `seed_title`, `seed_genre`. Soft removal via `removed_at` | `rules.add_rule`, `remove_rule`, `consume_pins` | `rules.load_seed_exclusions`, `load_pick_rules`, `explain.py`, `/rules` | Forever (history) |
| `run_rule` | Per run, what each active rule did: `changed_outcome`, `applied_no_change`, `skipped:<reason>`, `not_computed` | `rules.record_effects` | `/rules`, why page, the run report | Forever |

The standing kids rule is code, not a row.

## Viewer feedback (v3, columns added in v4)

All written by the console.

| Table | Purpose | Written by | Read by | Retention |
|---|---|---|---|---|
| `identity` | Plex account to Discord user. `source` seerr or manual, `manual_lock`, `flagged` (e.g. `not_me`, `seerr:` flags) | `feedback/identity.py`, `/identity`, DM "Not me" | DMs, digest, ask (`ask/people.py`), ask log, lineage names | Forever |
| `discord_optout` | Who gets no DMs now (`stop`, `not_me`) | `feedback/dm.py`, `/identity` | `dm.py`, `ask/people.py` | Current state only |
| `dm_event` | Append-only stop, not_me, resume history | `feedback/store.record_dm_event` (with the opt-out, one transaction) | `/feedback` weekly stops | Forever |
| `watch_event` | One row per person per movie or season ever finished after launch: `state` new, prompted, dropped, ineligible; `kids`; `rec_id` | `feedback/watch.py`, `dm.py` | `dm.py`, `/feedback`, graph, `ask/history.py` | Forever |
| `prompt` | One post-watch DM per watch event: status queued, sending, sent, expired, undeliverable, dropped; message ids | `dm.py` | `dm.py` (7-day cap), `/feedback` | Forever |
| `feedback` | One answer per person per pick (DM: per prompt). `source` dm or digest; `plex_user_id` NULL means anonymous | `feedback/store.save_answer` | `/feedback`, graph, metrics, `explain.py`, digest counts, ask log | Forever |
| `digest` | One row per run's digest post: state posting, posted, closed, failed, deleted; nonce and epoch columns | `feedback/digest.py`, `store.create_digest` | digest loops, `/feedback` | Forever |
| `digest_pick` | Picks on a digest, position, status coming, playable, not_coming, frozen `reason` | `digest.py` | `digest.py`, `/feedback` | Forever |
| `kv` | Small state: cursors, launch times, health stickies, switches (below) | many | many | Per key |

The `feedback` config section (multipliers from viewer answers) and `summaries` (Plex collection summaries) are reserved: console-feedback T35 to T38 aren't built, and no code reads them yet.

## Pick explainer (v6)

| Table | Purpose | Written by | Read by | Retention |
|---|---|---|---|---|
| `explanation` | Append-only; the current explanation is the latest row for a pick `(run_id, media_type, tmdb_id)`. Why and About parts each with status, text, model label; `facts_hash`, `prompt_version`, `based_on` | `explainer/store.save_explanation` | `explainer/service.py`, why page | Pruned when the run is gone, or the preview is older than 30 days |
| `explanation_flag` | The owner's "wrong" flags per part | `/explanations/{id}/flag` | `/explanations` | With its explanation |
| `explanation_attempt` | One row per generation unit: the daily limit and the rates | `explainer/store.py` | `explainer/store.py` | 400 days |

## Ask bot (v7)

| Table | Purpose | Written by | Read by | Retention |
|---|---|---|---|---|
| `ask` | One row per question: who (Discord id, name at ask time, linked Plex id), via dm or slash, kind, outcome, model calls and times, resolved and dropped counts, DM message ids, `expires_at`, `wrong_at` | `ask/store.py` | `/ask`, ask log, rate limits | Row kept; `question` and `dropped_names` set NULL after `ask.question_days` (30) |
| `ask_title` | An answer's resolved title set with status, seasons, shown and requestable flags: the only titles a confirm can take | `ask/store.save_titles` | `ask/store.py`, ask log, Share | 30 days |
| `ask_confirm` | A selection waiting for Confirm: open, confirmed (once, compare-and-set), cancelled | `ask/store.py` | `ask/store.py` | 30 days |
| `ask_request` | One row per request attempt, written as `filing` before anything is sent; outcome `filed_pending`, `filed_approved`, `refused`, `skipped`, `failed`, `unknown`; Seerr request id | `ask/service.py`, `ask/followup.py` | `/ask`, follow-up, ask log | Forever (audit) |

The Discord user id in `ask` is used for rate limits and "only the asker" checks; it is never logged and never shown on a page.

## kv keys

| Key | Meaning | Owner |
|---|---|---|
| `dm_launch_at`, `tautulli_row_cursor` | Finishes before launch are ignored; Tautulli poll position | `feedback/watch.py` |
| `digest_launch_at`, `digest_status_full_at`, `plex_machine_id` | No retroactive digests; status pass bookkeeping; Plex server id for Watch links | `feedback/digest.py` |
| `health_digest_failed`, `health_ask_seerr` | `/healthz` stickies | `feedback/digest.py`, `console/health.py` |
| `identity_coverage_weekly` | Linked share of active viewers by week (`/feedback`) | `feedback/identity.py` |
| `baseline_watch_rate` | The scoreboard's weekly Kometa baseline | `lineage.record_baseline` |
| `explain_about` | The About switch | `explainer/service.py` |
| `ask_dm_hint:<discord id>` | The ask pointer was shown on this person's post-watch DM | `feedback/dm.py` |
| `ask_shared:<ask_id>` | Share to channel was used for that answer (pruned at 30 days) | `ask/service.py` |
| `ask_log:q`, `ask_log:r`, `ask_log:f` | #ask-log cursors: questions, requests, feedback (`updated_at|id`) | `ask/asklog.py` |
