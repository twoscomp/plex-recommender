# Operations

A pointer page: configuration, commands, alarms, deploy and rollback. The homelab side (Swarm stack, NPM, Kuma, backups) is documented in `../smarthomeserver/docs/`: [media.md](../../smarthomeserver/docs/media.md) (section "The twosclub Collection"), `services.md`, `monitoring.md`, and the change history in `../smarthomeserver/ops-log.md`. The rules in `../smarthomeserver/AGENTS.md` apply: secrets only in nuc8-1's `.env`, ask before destructive actions, log infrastructure changes in `ops-log.md`.

## Configuration

`/data/config.yaml` on nuc8-2 (`/servarrData/plex-recommender/config.yaml`), loaded by `config.load_config` into the models in `src/recommender/config.py`. `config.example.yaml` shows every key the deployment sets, with comments; anything not listed uses the defaults in `config.py`. Real Discord ids live only in nuc8-2's file.

| Section | Read by | What it controls |
|---|---|---|
| `dry_run`, `data_dir`, `urls`, `plex_sections` | both | Live or dry; where `engine.db` and `reports/` live; service URLs (`urls.litellm` empty turns the console's model features off); Plex section id to library role |
| `history`, `llm`, `discover`, `filters`, `scoring`, `output` | engine | The pipeline: 730-day history, 240-day half-life, seeds per lane; `llm.model` (`home-ai`) and nominations per lane; candidate sources; hard filters; feature weights and MMR lambda; lanes (cap, new-release slots, Arr app, root, profile), tags and `collection_size` |
| `lifecycle`, `schedule` | engine | Conversion window (60 d) and download grace (30 d); Monday 10:00 local |
| `console` | console | Listen address, `allowed_hosts` (Host allowlist: the NPM name and the Swarm service name for the probe), disk alert |
| `discord` | console | `guild_id`, `digest_channel_id`, `dm_enabled`, `dm_allowlist` (empty = every linked viewer), `digest_enabled`, quiet hours, DM cap, answer and close windows. TV show prompts use the same switches and limits; the TV rules themselves (threshold 3 or 2, 21 days to abandoned) are constants in `feedback/shows.py`, not config |
| `explain` | console | Pick explanations: `enabled`, `model`, timeouts, batch window, `daily_limit` |
| `ask` | console | The ask bot: `enabled`, `requests_enabled`, `allow_discord_ids` (empty = everyone in the guild), per-person and server-wide limits, `timeout_s`, `concurrency`, `answer_minutes`, `max_titles`, `question_days`, `dm_hint`, `log_channel_id` (owner-only; may not be the digest channel) |
| `feedback`, `summaries` | nobody yet | Reserved for console-feedback T35 to T38 (feedback multipliers, Plex collection summaries). T35 will add `feedback.quiet_signal_scope` (all or linked) for tv-feedback's quiet signals |

Both services load the whole file. The engine on `65b652f` already has the `explain` class, so a bad `explain:` value stops the engine loading too; `ask:` is ignored by that engine but will be validated by any engine image built after `eb7d9a5`. Validate a config change with both pinned images before restarting.

Environment (set in `media.yaml` from nuc8-1's `.env`; names in `.env.example`): engine `TMDB_API_KEY`, `TAUTULLI_API_KEY`, `PLEX_TOKEN`, `SEERR_API_KEY`, `RADARR_API_KEY`, `SONARR_API_KEY`, `LITELLM_API_KEY`, `KUMA_PUSH_URL`; console the same minus Radarr, Sonarr and Kuma, plus `DISCORD_BOT_TOKEN`. Missing required variables stop the process with their names (never values). Also `TZ=America/Chicago` (the schedule uses local wall clock) and `RECOMMENDER_CONFIG`.

## Switches and kill switches

| To stop | Do | Effect |
|---|---|---|
| Everything the console does | `docker service scale media_plex-recommender-console=0` | The weekly run is unaffected |
| Post-watch DMs | `discord.dm_enabled: false` + console restart | No new DMs, movies or shows; buttons on sent ones still answer. The poller keeps counting episodes and recording quiet signals |
| The digest | `discord.digest_enabled: false` + console restart | No new posts; clears its health alert |
| The ask bot | `ask.enabled: false` + console restart | DMs and `/ask` answer "the ask feature is off" |
| Only the bot's Seerr requests | `ask.requests_enabled: false` + console restart | Answers stay, no request controls; checked again at every click |
| Who may ask | `ask.allow_discord_ids: [...]` + console restart | Everyone else gets "not available yet" |
| Explanations | `explain.enabled: false` + console restart | Why page shows facts only |
| `/ask` in Discord | `recommender ask-commands --remove` | Command gone from the guild |
| Engine LLM nominations | `llm.enabled: false`, or `--no-llm` on a manual run | Picks from TMDB sources only |

Console restart: `docker service update --force media_plex-recommender-console` on nuc8-1.

## CLI

`recommender [-c CONFIG] [-v] <command>`. In production: `docker exec <task> recommender ...` on nuc8-2. Locally: `uv run recommender -c config.dev.yaml ...` (reads `.env`).

| Command | What it does | Writes |
|---|---|---|
| `serve` | The engine service: weekly loop | everything a run writes |
| `run [--dry-run] [--no-llm]` | One full cycle now (trigger `manual`); `dry_run: true` in config wins | Live: Radarr/Sonarr, `recommendation`, lineage, report |
| `topoff --to movie=10 tv=10 ...` | One-time fill of each collection to a size (trigger `topoff`, pins ignored) | as `run` |
| `dry-run [--fresh] [--snapshot N] [--no-llm]` | Cycle without adding, from the latest (or a given, or a fresh) snapshot | run row, lineage, report |
| `collect`, `baseline [--window 60]`, `profile` | Snapshot and ID resolution; watch-rate baseline; taste profile report | snapshot / report |
| `replay RUN` | Re-run a recorded run offline from its archive; exit 0 same, 1 different, 2 can't | nothing |
| `explain --rec ID` or `--run ID --title-id movie:123 [--json]` | Why a title was picked or not (the why page's dict) | nothing |
| `backfill-lineage --from-db BACKUP --runs 1:manual,3:topoff [--dry-run] [--migrate]` | Lineage for pre-v4 runs from a backup | lineage rows |
| `archive-prune --older-than 400d [--force]` | Drop archived responses of old runs (replays of those runs then fail) | deletes archive rows |
| `console` | The console service | console tables |
| `ask-commands --list / --sync / --remove` | Show, register or remove the guild's `/ask` (REST only, one guild, never global). Run once per deploy that changes the command, never at start | Discord |
| `announce --channel ID [--pin] [--dry-run]` | Post stdin as the bot (no mentions); the channel id is never stored | Discord |

A 403 from `ask-commands` means the bot lacks `applications.commands`: re-authorise with `scope=bot applications.commands`. Share to channel needs View Channel and Send Messages (Send Messages in Threads for threads) in that channel.

## Health and alarms

| Monitor | Source | Down when |
|---|---|---|
| "Plex recommender (weekly)" | Engine pushes after each run (`cli._kuma`), 8-day interval | A run failed, or owner blocks couldn't be loaded (nothing added). A skipped slot pushes up |
| "Plex recommender console" | heartbeat-pusher probes `/healthz` | Any condition in `console/health.py`: DB down, gateway down 15+ min, a loop past its age limit, digest stuck or failed, identity sync stale or holding links, feedback writes stuck or lost, explainer failing on our side, a request not filed as the asker (held 24 h) |

Loops with an age limit (`console/health.py` `LOOP_MAX_AGE`, counted from the last successful pass, or from process start): `tautulli_poll` 30 min, `kids_refresh` 13 h, `show_quiet` 13 h (two missed 6-hourly abandoned checks: Plex unreachable, or every candidate's TMDB lookup failing), `dm_send`, `digest_post`, `digest_edit`, `explain_batch` and `ask_log` 30 min, `digest_status` 3 h, `ask_followup` 26 h.

`/healthz` JSON lists each loop's last success and the reasons for a 503; problem texts carry counts, never ids. Seerr outages and the model not answering are never console conditions (Seerr has its own monitor). Owner pages to check: `/scoreboard` (watch rate vs baseline), `/feedback` (DM and digest numbers by week; show prompts sent, answered and dropped, abandoned and finished-a-season counts, median days from first episode to prompt; the 30-day quiet-signals list), `/explanations` (units, withheld rate), `/ask` (K2 matched titles, K4 Wrong? rate, K6 answer times, K7 people, every request).

## Deploy

Start-up-style ops (owner decision 2026-12-01, see `CLAUDE.md`): one go-ahead from the owner per deploy and a short checklist:

1. **Backup** if the deploy migrates the schema: copy `engine.db` on nuc8-2 (`engine-backup-<date>-<why>.db`), plus an off-node copy. The process also writes `engine.db.pre-vN` itself.
2. **Build** on nuc8-2 from an rsync copy of this repo (nuc8-2 has no git clone): `docker build -t plex-recommender:<sha> .`. Both services pin a sha in `../smarthomeserver/media.yaml`; `:latest` isn't used by either.
3. **Pin and deploy:** change the service's image in `media.yaml`, then `docker stack deploy` from nuc8-1 (only the changed service restarts). Don't restart the engine while a run is in progress (Monday ~10:00).
4. **Check:** `/healthz` 200 and Discord connected; `PRAGMA user_version` as expected; for an engine deploy, the next run's report and Kuma push.
5. **Log** the change in `../smarthomeserver/ops-log.md` (and `services.md` if the pinned sha changes).

Writing a full runbook (the `ops` agent) is for new or risky infrastructure only. Past runbooks: `docs/team/console-feedback/runbook-T*.md`.

## State in `kv` worth knowing

Most `kv` keys are bookkeeping (full list in [data-model.md](data-model.md#kv-keys)). Three mark a go-live and must not be deleted, or the feature treats the next pass as a fresh launch: `dm_launch_at` (movie finishes before it are ignored), `digest_launch_at` (no retroactive digests), and `tv_feedback_launch_at` (set on the first poller pass of v8 code, together with copying old TV season finishes into `quiet_signal`; episodes before it never prompt). Read on nuc8-2 with `sqlite3 -readonly /servarrData/plex-recommender/engine.db "SELECT key, value FROM kv WHERE key LIKE '%launch_at'"`.

## Rollback

Pin the previous image in `media.yaml` and redeploy. Because migrations are additive and the older code returns early on a newer `user_version`, the previous image runs on the migrated file. The rollback shas are named in the `media.yaml` comments.

Rolling the console back from tv-feedback (v8 code) to a v7 image: first mark pending show prompts dropped (`UPDATE watch_event SET state = 'dropped' WHERE media_type = 'tv' AND season = 0 AND state = 'new'`), or the old DM code sends them as "You finished *X* S0". The old code also resumes per-season DMs for shows. The v8 tables stay and are ignored (tv-feedback `tasks.md` T11). To undo a migration itself, stop both services and restore the backup (move any stale `engine.db.pre-vN` aside before re-migrating).
