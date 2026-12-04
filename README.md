# plex-recommender

Weekly "AI Recommended" picks for the twosclub Plex server. It learns the server's taste from what people finish (Tautulli), finds titles they haven't seen (TMDB + the local LLM), adds a few to Radarr/Sonarr with the tag `ai-rec`, and Kometa shows them as a collection.

- Requirements (PRD): `smarthomeserver/docs/recommendation-engine-requirements.md`
- Design and build plan: `smarthomeserver/docs/recommendation-engine-design.md`

## Status

| Phase | State |
|---|---|
| 0. Scaffold | done |
| 1. Collect + ID resolution + baseline | done: 98.7% of watch time resolves to TMDB IDs; baseline 40.6% (see below) |
| 2. Taste profile | done: per library, 240-day half-life, seeds ranked by breadth |
| 3. Discover, score, select (dry run) | done |
| 4. Add to Radarr/Sonarr, Kometa collection, Swarm service | live 2026-11-29 (`media_plex-recommender` on nuc8-2) |
| 5. Lifecycle and feedback | import tracking, conversion, TV promotion, rotation done; feedback multipliers wait for data |

## Development

```bash
cp .env.example .env            # fill in keys (or pull them from the Kometa/Seerr configs on nuc8-1)
uv sync
uv run recommender -c config.dev.yaml collect     # snapshot + ID resolution report
uv run recommender -c config.dev.yaml baseline    # watch rate of Kometa-added vs requested movies
uv run recommender -c config.dev.yaml profile     # taste profile per library
uv run recommender -c config.dev.yaml dry-run     # full cycle, nothing added; report in data/reports/
uv run recommender -c config.dev.yaml dry-run --snapshot 1   # replay a snapshot (same picks)
uv run pytest
```

State lives in `<data_dir>/engine.db` (SQLite): ID mappings and API responses are cached there, so the first `collect` takes ~1 minute and later ones are faster.

## Baseline (2026-11-29)

Movies finished (≥50%) by at least one user within 60 days of the first import:

| Group | Resolved | In 60 days | Ever |
|---|---|---|---|
| Kometa-added (`pmm` tag, mostly Steven Lu) | 69 | **40.6%** | 47.8% |
| Requested via Seerr / other | 279 | 33.7% | 46.6% |

This flatters the baseline: Maintainerr deletes unwatched movies from Radarr, so they drop out of the denominator. AI picks are tracked in the engine's own DB, deletions included, so the comparison is biased *against* the engine.

## Deployment

Swarm service on nuc8-2, defined in `smarthomeserver/media.yaml` (phase 4). The image is built on nuc8-2,
tagged with the commit only:

```bash
ssh nuc8-2 'cd ~/plex-recommender && git pull && docker build -t plex-recommender:$(git rev-parse --short HEAD) .'
```

**Don't tag `:latest`.** Until the engine deploy in console-feedback T17, the engine service runs today's
`:latest` and must not change (owner decision P-2); retagging it would swap the engine's code at its next
restart. From T17 on, both services pin an explicit `<sha>` in `media.yaml`.

## Discord: ask the bot (discord-ask)

Anyone in the twosclub Discord server can DM the bot or use `/ask` (replies only they can see) for recommendations, catch-up lists ("what do I need to watch before Avengers: Doomsday?"), "is X on Plex?", "request X" and "my requests". Linked viewers can request titles: the bot files them in Seerr **as that viewer's own Seerr user** (admin key + `X-Api-User`), with their own quota and auto-approve, only after they press **Confirm**. Spec and plan: `docs/team/discord-ask/`.

Rules that hold everywhere:
- Only `home-ai` is called (no fallback model in our code), and the model never decides anything: who asks, whose Seerr account, the quota and what can be requested come from code and data. Every title shown is one real TMDB entry; names that don't match are dropped and counted.
- No bot caps on requests: Seerr's quota is the limit (owner decision). Question limits: `ask.per_10min`, `ask.per_day` (`ask.owner_per_day` for `ask.owner_plex_ids`), and `ask.model_calls_per_day` across the server on the shared LiteLLM key.
- Replies aren't post-watch DMs: no allowlist, quiet hours or cap apply. A text reply to a post-watch DM is a question too.

Config (`ask:` in `config.yaml`; every key with its default is in `config.example.yaml`):
- **Switches:** `ask.enabled` (the whole feature; off, DMs and `/ask` answer "The ask feature is off right now") and `ask.requests_enabled` (answers stay, no request buttons). Both are read at every click, but a change needs a console restart: `docker service update --force media_plex-recommender-console`. `ask.allow_discord_ids` is the brake (empty = everyone in the server).
- The engine ignores `ask:` today. Once an engine image with this config class ships, a bad `ask:` value stops the engine loading too, as with `explain:`.

Registering `/ask` (once per deploy, never at start; one guild, never global):

```bash
docker exec <console task> recommender ask-commands --list     # what the guild has
docker exec <console task> recommender ask-commands --sync     # register /ask
docker exec <console task> recommender ask-commands --remove   # take it away
```

A 403 means the bot lacks the `applications.commands` scope in the server: re-authorise it with `scope=bot applications.commands`. **Share to channel** posts as the bot, so it works only in channels where the bot has View Channel and Send Messages (Send Messages in Threads for threads); elsewhere the asker gets "I can't post in this channel".

The owner's view is the console page **/ask**: weekly numbers (K2 titles matched, K4 Wrong? rate, K6 answer times, K7 people), the questions (text kept 30 days) and every request with its outcome. `/healthz` turns red when a request couldn't be filed as the asker's Seerr user (held 24 h, or until that user files again 15+ minutes later). Look at K2 and K4 on /ask 2 and 4 weeks after the deploy (dates in `docs/team/discord-ask/tasks.md` T14).
