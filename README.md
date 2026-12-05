# plex-recommender

Weekly picks for "The twosclub Collection" on the twosclub Plex server, plus the console and Discord bot around them.

- **Engine:** every Monday at 10:00 (America/Chicago) it learns the server's taste from what people finished (Tautulli), finds titles nobody here has seen (TMDB, plus nominations from LiteLLM's `home-ai`), and adds 3 movies, 2 shows, 1 anime movie and 1 anime show to Radarr/Sonarr with the tag `recommended`. Kometa shows the newest 10 per library as a collection pinned to Home.
- **Console:** the owner's LAN web pages (every pick and why, lineage graph, scoreboard, owner rules, written explanations) and the Discord bot: post-watch feedback DMs (movies when finished; shows once per person, a few episodes in), a weekly digest of picks, an ask bot that answers questions and files Seerr requests as the asker, and an owner-only #ask-log.

## Status (2026-12-05)

| Part | State |
|---|---|
| Engine | Live on nuc8-2 at `65b652f`, schema v6 code (runs fine on v7). Weekly since 2026-11-29. The Mon 7 Dec run should be the first with native lineage (to confirm) |
| Console | Live at `1458878`, schema v7. DMs open to every linked viewer; ask bot open to the whole server with requests on; #ask-log on |
| TV feedback | Built on `main` (`f863a2d`, schema v8, console only), not deployed: show prompts a few episodes in, quiet abandoned and finished-a-season signals for the owner. Deploy is tv-feedback T11 |
| Digest | Enabled in the public #weekly-picks channel; the first post follows the Mon 7 Dec run |
| Explanations | Live (prompt v2), at most 100 per day |
| Not built | Feedback multipliers in scoring, including the quiet TV signals, and Plex collection summaries (console-feedback T35 to T39); resurfacing unwatched library titles (draft spec) |

What's open and what's next: [docs/team/HANDOFF.md](docs/team/HANDOFF.md).

## Where to start

- [docs/README.md](docs/README.md): index of the docs, with when to read each.
- [docs/architecture.md](docs/architecture.md): services, loops, module map, design decisions.
- [docs/sequences.md](docs/sequences.md): the main flows as sequence diagrams.
- [docs/data-model.md](docs/data-model.md): `engine.db` tables and the migration rule.
- [docs/operations.md](docs/operations.md): config, CLI, switches, alarms, deploy and rollback.
- [CLAUDE.md](CLAUDE.md): the team workflow (spec, plan, owner approval, build, tester and reviewer gate).

## Run locally

```bash
cp .env.example .env              # fill in keys; never commit .env
uv sync
uv run pytest -q                  # offline; fakes for every service
uv run recommender -c config.dev.yaml collect      # snapshot + ID resolution report
uv run recommender -c config.dev.yaml dry-run      # full cycle, nothing added; report in data/reports/
uv run recommender -c config.dev.yaml dry-run --snapshot 1 --no-llm   # replay a stored snapshot
uv run recommender -c config.dev.yaml explain --rec 12               # why a pick was made
```

State lives in `<data_dir>/engine.db` (SQLite). `config.dev.yaml` is your local copy of `config.example.yaml` (git-ignored: it holds LAN addresses) pointed at the LAN services; a dry run reads them but never writes to Radarr/Sonarr. Production deploys build an image on nuc8-2; see [docs/operations.md](docs/operations.md).

## Background

- Requirements and design: `../smarthomeserver/docs/recommendation-engine-requirements.md` and `recommendation-engine-design.md`.
- Feature specs, plans, task lists and reviews: `docs/team/<feature>/` (`console-feedback`, `pick-explainer`, `discord-ask`, `tv-feedback`, `resurface`).
- Baseline before the engine (2026-11-29): Kometa-added movies (`pmm` tag) were finished by someone within 60 days of import 40.6% of the time; requested movies 33.7%. This flatters the baseline, because Maintainerr deletes unwatched movies and they drop out of the denominator, while the engine keeps every pick. The console's `/scoreboard` now measures both the same way each week.
