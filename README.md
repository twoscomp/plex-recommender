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
