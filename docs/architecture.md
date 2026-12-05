# Architecture

What the system is made of, where it runs, and why it is shaped this way. Data tables are in [data-model.md](data-model.md); step-by-step flows are in [sequences.md](sequences.md). Live as of 2026-12-04: engine `65b652f`, console `1458878`, schema v7. This page describes `main` at `f863a2d`, which adds tv-feedback (schema v8, console only) and isn't deployed yet (tv-feedback T11).

## What it does

Every Monday the **engine** learns the server's taste from what people finished in Plex (Tautulli history), finds titles nobody here has seen (TMDB, plus nominations from a language model), picks 7 of them across four libraries and adds them to Radarr/Sonarr with the tag `recommended`. Kometa turns that tag into "The twosclub Collection" in each library, pinned to Home.

The **console** is a second, long-running process. It runs the owner's LAN web pages (why each pick was made, lineage graph, scoreboard, owner rules, feedback health with quiet TV signals), the Discord bot (post-watch feedback DMs: a movie when it's finished, a show once a few episodes in; the weekly digest of picks, the ask bot with Seerr requests, the owner-only #ask-log) and the written pick explanations.

## System context

```mermaid
flowchart LR
  subgraph N2[nuc8-2 Swarm node]
    ENG[Engine service<br/>recommender serve]
    CON[Console service<br/>recommender console]
    DB[(engine.db<br/>SQLite WAL)]
    ENG <--> DB
    CON <--> DB
  end
  TAU[Tautulli] --> ENG
  TAU --> CON
  PLEX[Plex] --> ENG
  PLEX --> CON
  TMDB[TMDB API] --> ENG
  TMDB --> CON
  SEERR[Seerr] --> ENG
  CON -->|requests as the asker| SEERR
  ENG -->|add picks, retag| ARR[Radarr and Sonarr]
  ENG -->|nominations| LLM[LiteLLM home-ai]
  CON -->|explanations, ask| LLM
  CON <-->|gateway bot| DISCORD[Discord server]
  ENG -->|weekly push| KUMA[Uptime Kuma]
  KUMA -->|probes healthz| CON
  ARR -.->|recommended tag| KOMETA[Kometa]
  KOMETA -.->|collections| PLEX
  OWNER[Owner browser on LAN] -->|NPM proxy| CON
```

| External | Used by | For |
|---|---|---|
| Tautulli | engine, console | Play history (engine: 730 days for the taste profile; console: the last 2 days every 10 min to spot finishes and count episodes, plus one per-show history lookup the first time a person and show are seen). |
| Plex | engine, console | Library contents and GUIDs for ID resolution, the `maintainerr_keep_kids` label, the server's machine id for Watch links, "is it playable yet" for the digest, "is this show still on the server" for the abandoned check. Plex's online metadata provider resolves GUIDs of deleted items. |
| TMDB | engine, console | Recommendations, discover, trending, new releases, details. Cached in `http_cache`. |
| Seerr | engine, console | Engine: who requested what (an engagement signal). Console: Discord ids users entered in Seerr (identity links), title status and quota for the ask bot, and **filing requests as the asking viewer** (admin key + `X-Api-User`). |
| Radarr, Sonarr | engine only | Add picks, read import state, promote converted shows to all seasons, move tags. The console has no Arr keys. |
| LiteLLM `home-ai` | engine, console | One model group name on every request; LiteLLM routes to the desktop model and falls back to the cloud by itself. No fallback model in this code (owner decision 2026-12-01). Engine: up to 30 nominations per lane. Console: why-page explanations and ask-bot answers, all on the one shared key. |
| Discord | console only | Bot with default intents only and `allowed_mentions` none. DMs, `/ask` (guild-scoped), the digest channel, the owner-only #ask-log. |
| Uptime Kuma | both | Engine pushes after each weekly run (8-day interval). A heartbeat pusher probes the console's `/healthz`. |
| Kometa, Maintainerr | neither directly | Kometa builds the collections from the `recommended` tag. Maintainerr deletes unwatched titles later under its normal rules, which is why `recommendation` remembers every pick forever (a deleted pick is never re-added). |

## Processes

Both services run the same image (`plex-recommender:<sha>`, entrypoint `recommender`), pinned to nuc8-2, sharing `/servarrData/plex-recommender/` as `/data` (`config.yaml`, `engine.db`, `reports/`). They talk to each other **only through engine.db**: the console finds a new run by polling the `run` table; the engine never calls the console.

### Engine: `recommender serve`

A single-threaded loop (`cli.cmd_serve`). It sleeps until the next slot (Monday 10:00, local wall clock from `TZ`), then calls `cli.run_once`. On start it catches up a slot missed less than 12 hours ago. It skips a slot when a live run finished less than 4 days before it (a manual run earlier that week). A failed run is logged, pushed to Kuma as down and retried the next week. Memory limit 256 MB.

The same code runs one-off from the CLI: `run`, `dry-run`, `topoff`, `replay`, `explain`, `backfill-lineage` (see [operations.md](operations.md)).

### Console: `recommender console`

One asyncio event loop (`console/main.py`) holding three things:

- **uvicorn + FastAPI** (`console/web.py`): server-rendered Jinja pages with htmx, port 8080 on the overlay network, behind NPM at `recommender.swarm.localdomain` (LAN access list, no login).
- **discord.py client** (`console/bot.py`): reconnects by itself; buttons and selects carry their state in `custom_id` (`dm:`, `dg:`, `dgc:`, `ak:`) so they keep working across restarts.
- **The supervisor** (`console/supervisor.py`): named background loops. Each pass runs in a worker thread (SQLite connections are per thread). A pass that raises is logged and retried with backoff (5 s doubling to 10 min) without stopping the other loops, the web server or the bot. If the supervisor or uvicorn stops by itself, the process exits 1 so Swarm restarts it.

| Loop | Every | Runs when | What one pass does | Code |
|---|---|---|---|---|
| `feedback_retry` | 15 s | always | Retries viewer answers queued while the DB was busy | `feedback/store.py` `FeedbackStore.flush` |
| `identity_sync` | 1 h | always | Seerr users' Discord ids into `identity` | `feedback/identity.py` `sync_from_seerr` |
| `tautulli_poll` | 10 min | always | Finished movies into `watch_event`; TV/anime episodes into `episode_watch` and `show_progress`, the show prompt event at the threshold, season finishes into `quiet_signal` | `feedback/watch.py` `WatchPoller.poll` |
| `kids_refresh` | 6 h | always | Reloads the kids label list, re-flags events, show progress and quiet signals | `WatchPoller.refresh` |
| `show_quiet` | 6 h, first after 20 min | always | Records abandoned shows as owner-only quiet signals (no DM) | `feedback/quiet.py` `QuietPass.run` |
| `preview_prune` | daily | always | Drops old rule-preview lineage | `preview.py` `prune_previews` |
| `dm_send` | 60 s | bot token | Decides and sends post-watch DMs | `feedback/dm.py` `DmService.send_pass` |
| `dm_expire` | 1 h | bot token | Removes buttons from DMs past `dm_answer_days` | `DmService.expire_pass` |
| `digest_post` | 60 s | bot token | Posts the digest for a new qualifying run, exactly once | `feedback/digest.py` `DigestService.post_pass` |
| `digest_edit` | 30 s | bot token | Applies answer counts to the post, closes it after 14 days | `DigestService.edit_pass` |
| `digest_status` | 15 min | bot token | Coming / playable / not coming per pick, from Plex | `DigestService.status_pass` |
| `ask_warm` | 1 h | token + guild | Per snapshot: TMDB details of library titles into memory, finisher counts | `console/main.py` `build_ask.warm_pass`, `ask/history.py` |
| `ask_followup` | 6 h | token + guild | Settles requests whose outcome is unknown, from the asker's Seerr requests | `ask/followup.py` `reconcile` |
| `ask_log` | 60 s | token + guild | Posts finished questions, requests and viewer answers to #ask-log | `ask/asklog.py` `AskLog.post_pass` |
| `ask_log_prune` | daily | token + guild | Deletes the bot's #ask-log messages older than `ask.question_days` | `AskLog.prune_pass` |
| `ask_prune` | daily | token + guild | Clears question text after 30 days, drops old title sets and confirms | `ask/store.py` `prune` |
| `explain_work` | 2 s | explainer on | The single worker: drains the explanation queue | `explainer/service.py` `ExplainService.work_pass` |
| `explain_batch` | 60 s | explainer on | Queues the picks of a run that just finished | `ExplainService.batch_pass` |
| `explain_prune` | daily | explainer on | Drops explanations of deleted runs and old previews | `explainer/store.py` `prune` |

"Bot token" means `DISCORD_BOT_TOKEN` is set. "Token + guild" adds `discord.guild_id` (`config.ask_wired`); `ask.enabled` is deliberately not part of it, because `/ask` stays registered in Discord and the handler must exist to answer "the ask feature is off". "Explainer on" is `explain.enabled` plus `urls.litellm` plus `LITELLM_API_KEY` (`explainer/client.py` `explainer_active`). The `dm_enabled` and `digest_enabled` switches are checked inside each pass, so those loops always exist with a token.

`/healthz` (`console/health.py`) returns 503 with reasons when the owner should look: DB not answering, gateway down 15+ min, a loop older than its limit (`LOOP_MAX_AGE`, for example 30 min for `tautulli_poll`, 13 h for `kids_refresh` and `show_quiet`), the digest stuck or failed, the identity sync stale or holding links, feedback writes stuck or lost, the explainer's own failures, or a Seerr request that couldn't be filed as the asker. Every condition lasts as long as the outage and clears itself, because Kuma alerts once per change of state. Seerr being down and the model not answering are deliberately never conditions.

## Module map

All under `src/recommender/`.

### Engine pipeline

| Module | Owns |
|---|---|
| `cli.py` | Every command; `run_once` (one weekly cycle end to end), `cmd_serve` (the schedule loop), Kuma pushes. |
| `config.py` | Pydantic models for `config.yaml` (one class per section) and env secrets (`Secrets` for the engine, `ConsoleSecrets` for the console). |
| `db.py` | `SCHEMA` (v1 to v8), the migrator, the pre-migration copy, `DB` (one connection per thread, WAL, 30 s busy timeout). |
| `collect.py` | The snapshot: plays, library, Radarr/Sonarr state and tags, Arr exclusions, Seerr requests, kids-labelled titles. |
| `ids.py` | Plays to TMDB ids (Plex GUIDs, the Plex provider, legacy agent GUIDs, Arr title+year), cached forever in `id_map`. Never guesses. |
| `lanes.py` | The four lanes (`movie`, `tv`, `anime_movie`, `anime_tv`) and which one a title belongs to. |
| `profile.py` | Taste profile per lane: decayed per-user engagement, user cap, genre/language/decade weights, ranked seed titles. Deterministic. |
| `llm.py` | `LlmSource`: asks `home-ai` for lesser-known titles per lane; every suggestion must resolve on TMDB. Cached 6 days by prompt hash. Nominates, never ranks. |
| `discover.py` | Candidate pool per lane with source attribution: `seed_recs`, `discover`, `trending`, `new_release`, `llm`. |
| `score.py` | Hard filters (votes, rating, already seen or owned, franchise rule, kids, owner blocks), weighted features, reasons, `select` (new-release slots then MMR diversity), pins. |
| `pipeline.py` | `run_cycle`: profile, discover, score, select per lane; takes explicit inputs so a replay can pass a recorded run's. |
| `act.py` | Preflight of Arr profiles and roots; `add_picks` writes `recommendation` rows. Never runs in a dry run. |
| `lifecycle.py` | Before each run: import tracking, `failed_download`, conversion within 60 days, TV promotion, rotation of the `recommended` tag. |
| `rules.py` | Owner rules (block, pin, seed title, seed genre): validation, loading for a run, effects per run, pin use-up. |
| `lineage.py` | Persists what a run saw and chose (`run_input`, `profile`, `seed`, `seed_user`, `candidate`, `candidate_seed`); `display_names`; the weekly baseline. |
| `archive.py` | Response archive: exactly the TMDB and LLM bodies a run read, deduplicated, so it replays offline. |
| `explain.py` | `replay` (re-run a recorded run offline, compare picks) and `explain` (the one dict behind the CLI and the why page). |
| `backfill.py` | `backfill-lineage`: lineage for runs recorded before v4, replayed cache-only from a backup. |
| `preview.py` | Before/after of a proposed owner rule on the next run, with the LLM held constant. |
| `report.py`, `reasons.py`, `model_labels.py`, `baseline.py` | Markdown run report; display reasons with viewer names; which model answered, in words; watch-rate measurement. |
| `clients/` | One httpx client per service (`base.py`: retries on 429/5xx). `tmdb.py` also holds `ConsoleCacheView` and `interactive_tmdb` (no retries); `seerr.py` holds `SeerrAsk` (no retries, 15 s, always `X-Api-User`). |

### Console

| Module | Owns |
|---|---|
| `console/main.py` | `build` and `build_ask` wire every service and loop; `serve` runs them and handles SIGTERM. |
| `console/supervisor.py` | Isolated background loops with backoff and per-loop state for `/healthz`. |
| `console/bot.py` | Gateway client, `custom_id` dispatch, `/ask` command tree, REST member search. |
| `console/web.py` | FastAPI app, host allowlist, CSRF middleware, security headers, `/healthz`. |
| `console/health.py` | The 503 conditions and their kv stickies. |
| `console/views_*.py`, `metrics.py`, `graph.py` | Pages: `/` home, `/picks`, `/picks/{id}` and `/runs/{id}/why/...` (why page, with a separate quiet-signals list for shows), `/runs/{id}`, `/graph`, `/scoreboard`, `/taste`, `/feedback` (DM and digest numbers by week, show-prompt columns, the 30-day "Quiet signals (not answers)" list), `/identity` (link viewers), `/rules` (owner rules with preview), `/explanations`, `/ask`. POST routes exist only for identity links, owner rules and explanations (write, rewrite, flag, the About switch, write-missing). |
| `feedback/watch.py` | Tautulli poller: finished movies; TV/anime episode progress per person and show, the show prompt event at the threshold, finished-a-season signals; the go-live switch-over. Fails closed until the kids list has loaded. |
| `feedback/shows.py` | Pure TV rules, no DB, clock or network: the threshold (3, or 2 for a short starting season), aired counts, caught up, the progress step, the abandon clock and `abandon_due` (21 days), `ASK_AFTER_COMEBACK`. |
| `feedback/shows_store.py` | v8 storage helpers that run inside `write_now`: `add_episodes`, `upsert_progress`, compare-and-set state changes, `record_quiet`, `switchover_copy`, `show_prompt_blocked`; readers `quiet_rows` (owner console) and `quiet_inputs` (entry point for console-feedback T35 scoring; unused so far). |
| `feedback/quiet.py` | `QuietPass`: the 6-hourly abandoned check (Plex presence first, then the TMDB season clock). |
| `feedback/identity.py` | Seerr-to-Discord identity sync; every unclear case stays unlinked and flagged. |
| `feedback/schedule.py` | Pure decision: which finishes get a DM and when (24 h freshness, quiet hours 22:00 to 09:00 Chicago, 2 DMs per 7 days, opt-outs, allowlist). |
| `feedback/dm.py` | Sends post-watch DMs and handles their buttons (Loved it, It was OK, Not for me, Stop these, Not me; show prompts read Loving it, It's OK via `labels_for`). The once-per-show guard in `_claim`. |
| `feedback/digest.py`, `digest_render.py` | The weekly digest post: exactly-once posting, answers, count edits, closing, playable status. |
| `feedback/store.py` | `FeedbackStore`: `write_now` (one short `BEGIN IMMEDIATE`) and `save_or_queue` (viewer answers, queued in memory if the DB is busy). Every console write goes through it. |
| `explainer/` | Pick explanations: `facts.py` (allowlisted facts and their hash), `prompt.py`, `client.py` (`LiteLlm`), `render.py` (tokens to text), `check.py` (grounding checks), `generate.py`, `service.py` (queue, daily limit), `store.py`. |
| `ask/` | The ask bot: `router.py` (no-model questions), `people.py` (who asks, link state, guild membership), `model.py` and `prompt.py` (parse and suggest, strictly validated), `resolve.py` (exact TMDB resolution, collections), `history.py` (the asker's own viewing), `status.py` (Seerr status, seasons, quota), `answer.py` (builds the answer), `render.py` (Components V2 views), `service.py` (DM and `/ask` paths, buttons, request flow), `store.py`, `followup.py`, `asklog.py`, `texts.py` (every fixed line). |

## Data stores

| Store | Where | Notes |
|---|---|---|
| `engine.db` | `/data/engine.db` on nuc8-2 | SQLite in WAL mode, opened by both processes. Holds every pick, all lineage, feedback, explanations and ask history. See [data-model.md](data-model.md). In the nightly dump + rsync. |
| `engine.db.pre-vN` | next to it | Written automatically (`VACUUM INTO`) before a migration to vN. Never overwritten. |
| `config.yaml` | `/data/config.yaml` | Non-secret settings; real Discord ids live only here, never in the repo. |
| `reports/*.md` | `/data/reports/` | One Markdown report per run (`run-<date>-run<id>.md`, `dry-run-...`). The digest appends failures to its run's report. |
| Env secrets | nuc8-1 `.env`, passed by `media.yaml` | `TMDB_API_KEY`, `TAUTULLI_API_KEY`, `PLEX_TOKEN`, `SEERR_API_KEY`, `RADARR_API_KEY`, `SONARR_API_KEY` (engine), `LITELLM_API_KEY`, `KUMA_PUSH_URL` (engine), `DISCORD_BOT_TOKEN` (console). |
| In-memory | console process | The `save_or_queue` retry queue, the explainer queue, the ask bot's TMDB TTL cache and warmed details. All lost on restart by design; each is rebuilt or re-queued. |

## Deployment

Defined in `../smarthomeserver/media.yaml` (services `plex-recommender` and `plex-recommender-console`, both placed on nuc8-2, `restart_policy: any`). The image is built on nuc8-2 from an rsync copy of this repo and tagged with the commit; each service pins its own sha, so the console can ship without touching the engine. The console has no container healthcheck on purpose (its 503s are data conditions, not liveness) and `stop_grace_period: 20s`. Steps and rollback: [operations.md](operations.md).

## Key design decisions

| Decision | Why | Where decided |
|---|---|---|
| Engine and console are separate services sharing one SQLite file, talking only through it | A console deploy or crash never touches Monday's run; the console can be scaled to 0 as a kill switch. | `docs/team/console-feedback/plan.md` |
| Every write transaction is short; commit before any network call | Two processes share the file; a held lock makes the other side wait up to 30 s and then fail. | `db.py` `DB`, `feedback/store.py` |
| Migrations are additive, and a deployed schema version is frozen | Both processes migrate on start, and an older engine image must keep running on a newer DB (it returns early when `user_version` is ahead). Changes go into a new version, never an edit of a shipped one. | `db.py` `SCHEMA` comments, [data-model.md](data-model.md) |
| The console writes caches only under a `console:` key prefix | The engine's `http_cache` and `id_map` rows are a run's inputs; the console resolves with less information and must not overwrite them. | `clients/tmdb.py` `ConsoleCacheView` |
| The LLM nominates; code ranks. Snapshot, inputs and response archive are stored per run | Same inputs give the same picks, so any run can be replayed offline and explained. | `../smarthomeserver/docs/recommendation-engine-design.md` §3, `explain.py` |
| Only `home-ai` is ever named; no fallback model in our code | LiteLLM routes and falls back by itself; one key, one budget. | Owner decisions 2026-12-01 and 2026-12-03, `docs/team/pick-explainer/plan.md`, `docs/team/discord-ask/plan.md` |
| The ask bot's model never decides anything that matters | Who asks, whose Seerr account, the quota and the requestable set come from code and data. Every title is one real TMDB entry; nothing is filed before Confirm; requests always carry `X-Api-User`. | `ask/__init__.py`, `docs/team/discord-ask/spec.md` |
| Explanations are grounded by construction | The model writes connecting words and tokens; code renders every title, name and number; checks withhold anything else. | `explainer/check.py`, `docs/team/pick-explainer/plan.md` |
| Names: viewer-facing reasons may name viewers who finished a seed; digest counts never carry names; the owner-only #ask-log may show names | Owner answers 8 and S-Q4; T23b owner decision 2026-12-04 (owner-only channel only). | `reasons.py`, `docs/team/console-feedback/owner-answers.md`, `ask/asklog.py` |
| TV is asked about once per show, a few episodes in; drops and season finishes are quiet signals | Earlier answers, the "tried it, didn't stick" signal, and no DM budget spent on shows a viewer already likes. A show prompt is a `watch_event` with season 0, so the existing key enforces once per show and the DM pipeline is reused unchanged. | `docs/team/tv-feedback/spec.md`, `plan.md` §1 (owner direction and approval 2026-12-05) |
| Quiet signals are owner-only | "Your friend dropped this after 2 episodes" is a judgment about a person. `quiet_signal` appears only on owner console pages, never in Discord (DMs, digest, #ask-log), Plex, reason text, the explainer's facts or logs; the pick page reads it outside `explain()`, and a static test bans it from the Discord-side and scoring modules. | tv-feedback spec §5, `console/views_picks.py` `pick_quiet`, `tests/test_shows_store.py` |
| Kids content never shapes taste and is never prompted | The `maintainerr_keep_kids` label (applied by Kometa) excludes titles from seeds and DMs. The engine fails open (the report says the rule wasn't applied); the poller fails closed. | `rules.py` `load_seed_exclusions`, `feedback/watch.py` |
| Owner blocks fail closed | If blocks can't be read, the run still computes and reports but adds nothing. | `cli.run_once` |
| Console is LAN-only with no login | Accepted risk R17. Defences target other web pages: a Host allowlist (DNS rebinding) and CSRF on every non-GET. | `console/web.py`, `docs/team/console-feedback/plan.md` |
| A wrong identity link is the worst failure | It would DM one friend about another's viewing, so every unclear Seerr case stays unlinked and flagged for the owner. | `feedback/identity.py` |
| Start-up-style ops | One go-ahead per deploy, short checklist, backup before a migration, no freeze window beyond not restarting the engine during a run (owner decision 2026-12-01). | `CLAUDE.md`, `docs/team/console-feedback/plan.md` |
