# Handoff: where feature work paused (2026-11-30)

> **2026-12-22: usage tuning shipped** ([plan](usage-tuning/plan.md), [review](usage-tuning/review.md)). Engine and console `1b5d40f`, no schema change. Item 1: lane caps movie 5, tv 1, anime_movie 1, anime_tv 0. Item 2: picks with no file after 7 days are unmonitored and moved to `recommended-failed`, with a replacement in that run; a ≤5-minute grab check after the adds swaps released titles that grabbed nothing (`swap.py`). Item 5: unknown About texts get one web search (`explainer/web.py`); the backfill wrote 2 of 4. D3: anime movies use "Remux-1080p - Anime" (live config too). Next: check Monday 12-28's report ("Swapped picks"); the dry run expects the 2 anime films retired and 2 extra anime movies. The notes below are older; the web-search feature (console `d36706f`) shipped 2026-12-11.
>
> **2026-12-05 night (latest): resurface is live.**
> - **Deployed:** engine and console `df5cb9e`, schema v9, `resurface.enabled: true`.
> - **Manual run 5:** added 7 picks, resurfaced *Leviticus*, posted the digest with an "Already on Plex" group.
> - **Workflow:** lean done gate since today (CLAUDE.md).
> - **Open:**
>   - T17 docs (tech-writer, at the next monthly refresh);
>   - a Sonnet review of T11–T16;
>   - after Kometa's 03:15 run: *Leviticus* is in the Movies twosclub row;
>   - Monday's scheduled run is the week's second.
>
> **2026-12-05 evening:** **tv-feedback is live**: console `afdcfeb`, schema v8 (backup `engine-backup-20261205-pre-v8.db`). The first build, `1036e4a`, gave a 500 on `/feedback` because production's SQLite 3.46 differs from dev's; it was fixed forward, and there's a checklist line. The engine is still on `65b652f`. Open: T11 step 6 (within a week, the owner checks the first show DM in Discord and reads the TF8 counts on `/feedback`). **resurface** is still waiting on 3 owner questions.
>
> **2026-12-05:** **tv-feedback is built** (T1–T9 committed through the gate, `637561d`..`f863a2d`; schema v8, console only; T10 docs done). **Next: T11 [OPS]**, the console deploy with the v8 migration (backup first; the engine stays on `65b652f`; checklist and rollback note in `docs/team/tv-feedback/tasks.md`). The earlier caution not to deploy `main` from a commit between the TF-T5 and TF-T6 commits is moot now that both are in: deploy from the T10 commit or later. **resurface** has a draft spec (`docs/team/resurface/spec.md`) waiting on 3 owner questions (§6). Live state is unchanged from the 2026-12-04 evening note below.

> **2026-12-04, evening:** live: console `1458878` (discord-ask through T23b: in-place clicks, owner-only #ask-log with questions, requests and viewer answers), engine `65b652f`, schema v7. The digest is public in #weekly-picks; its first post follows the Mon 7 Dec run. "and 1 others" is fixed (`45eeba6`). System docs now exist: `docs/README.md` (index), `architecture.md`, `sequences.md`, `data-model.md`, `operations.md`. Still open: pick-explainer T13 steps 7 and 9 (Mon 7 Dec) and its T14 docs; console-feedback T17 step 4 (7 Dec native lineage), the T9/T22/T27 leftovers, T35 to T40 (multipliers, summaries); discord-ask K2/K4 check-ins on /ask about 2026-12-18 and 2027-01-01. The notes below are history.

> **2026-12-04:** discord-ask is live and announced: the ask bot is open to the whole server (requests on), post-watch DMs go to every linked viewer, and `ask.dm_hint` is on. Console on `dac46fd`. Smoke test done by the owner (two requests filed as the owner's own Seerr user). Open: K2/K4 check-ins on /ask about 2026-12-18 and 2027-01-01; pick-explainer T13 steps 7 and 9 on Monday 7 Dec; "and 1 others" → "and 1 other".

> **Current state (2026-12-04):** **discord-ask is code-complete** (T1–T13 and the T15 docs committed, each through the tester and reviewer; schema v7, console only; spec, plan and reviews in `docs/team/discord-ask/`). **Next: T14 [OPS]**, the deploy (plan §5): needs the owner's one go-ahead; backup before the v7 migration, console only (the engine stays on `65b652f`), `ask:` in nuc8-2's config, `recommender ask-commands --sync`, then the owner's smoke (help, a status question, the Doomsday catch-up, a recommendation, Wrong?, one real request as themselves). Carried notes for T14 are in `docs/team/discord-ask/tasks.md`. Still open from pick-explainer: T13 step 7 (fallback check) and step 9 (Monday 7 Dec), and its T14 docs; the first weekly digest posts after the 7 Dec run.

> **Current state (2026-12-01, 14:30 CST):** **engine and console live on `796daa1` (schema v5: owner rules and the preview at /rules, T34 done 21:29 CST); runs 1 and 3 backfilled; console with owner-only DMs**; see smarthomeserver ops-log 2026-12-01. Ops are start-up style now (plan.md, DECIDED 2026-12-01): no freeze, one go-ahead per deploy, short checklists; backups before migrations stay.
>
> **Earlier state (after T24b):**
> - Committed to `main`, each through the gate: T1–T8, T10–T21, T23–T26, T28–T32 (owner rules: v5 model, seed/kids exclusions, blocks and pins, rule effects and pin expiry, the preview engine; they ship with T34) (T24b friendly names and T25's weekly baseline: engine parts ship in T17). **Deploy build for T17 (and T9 if it follows): `<SHA>` = `3418a24` (T26).** T28 onward adds schema v5, which must not reach prod with this deploy: build both images from `3418a24` exactly, not from a later `main`. All engine-side code is done; it ships together in T17. **Freeze loosened and P-2 revised (2026-12-01, the owner delegated the decision):** the freeze is only Sun 18:00–Mon 14:00; the engine may deploy before 7 Dec (Thu 3 or Fri 4 Dec) if T17's rehearsal passes (the 29 Nov backup's runs 1 and 3: 32 picks reproduced), so 7 Dec runs on the new engine; otherwise the original after-7-Dec order. runbook-T17 is revised for that order (path A: rehearse, deploy Thu 3/Fri 4 Dec, backfill; path B: the original order). The owner skimmed the earlier version on 2026-12-01 and found it fine. **Rehearsal on nuc8-2 PASSED 2026-12-01 (owner OK), path A** (image `plex-recommender:3418a24`, results in runbook-T17; the owner also OK'd the order: engine first, then the console; each deploy step still needs the owner's OK when it runs). **Local pre-rehearsal PASSED 2026-12-01** (workstation, offline, from the backup): all 32 picks of runs 1 and 3 reproduced in order, replay `same`, explain OK, schedule checks OK; details in tasks.md T17. That's a review, not approval to run it: every [OWNER OK] step still needs the owner's go-ahead when it's executed. Nothing is executed.
> - The digest is code-complete (T18–T21). T22 [OPS] (digest goes live) needs the owner, after T9 and T17. Next code task: T33 (the rules console pages: title search, preview, save, history). The web console is live at http://recommender.swarm.localdomain (T27: NPM host 71). T27 [OPS] runbook being written. Open owner decision from T26: store DM drop reasons (plan.md). The Discord app "twospick" is set up for T9.
> - **Waiting on the owner:**
>   - T9: the Discord app "twospick" is created and invited, and the IDs are given (kept out of the repo, typed at run time). Freeze answer (2026-12-01): the console **stays running** through the freeze (no kill switch); the owner treats the recommender as still in development, so the freeze is loosened (see above). Done 2026-12-01: token in nuc8-1 `.env` (line present, value never read), channel overrides set (owner), read-only checks T1–T10 all as expected. Next: the owner's OK for T9 step 1 onwards (build the console image; T9 and T17 never deploy at the same time);
>   - O1: the owner reported on 2026-12-01 that they took the backup (assumed to be the off-node copy of the 29 Nov backup); Confirmed 2026-12-01: the off-node copy is on the owner's workstation in the repo's `backups/` (git-ignored), byte-identical to nuc8-2's `/servarrData/plex-recommender/engine-backup-20261130-prelineage.db` (sha256 matches). O1b (a backup right after the 7 Dec run) is still to do;
>   - OK to start T17's rehearsal on nuc8-2 (runbook-T17 §2.0), and separately the optional live-read dry run (§2.11);
> - Carried notes are in `tasks.md` ("From the Tn review").

> **Update 2026-11-30 (later):** the console + viewer-feedback feature has passed the spec and plan stages. The owner answered all open questions (`docs/team/console-feedback/owner-answers.md`) and approved `spec.md` and `plan.md`. Build follows `docs/team/console-feedback/tasks.md` from T1, one task at a time, with the tester and reviewer gating each. The "Where work paused", "Next steps" and "Open questions" sections below are history. Privacy fix item: superseded (owner answer 8). New owner actions: O1 (copy the 29 Nov backup off nuc8-2) and O1b (backup right after the 7 Dec run), see plan §5.

Read `CLAUDE.md` first, then this file. The next session continues the feature work from here using the Team workflow.

## What exists and is live
- **Engine (phases 0–4):** Swarm service `media_plex-recommender` on nuc8-2, image built locally on nuc8-2, data at `/servarrData/plex-recommender/` (`config.yaml`, `engine.db`, `reports/`).
  - Runs weekly, Mondays 10:00 America/Chicago.
  - Adds 3 movies, 2 shows, 1 anime movie and 1 anime show to Radarr/Sonarr with tag `recommended`. Shows get season 1 only.
  - Kometa shows the picks as "The twosclub Collection" (`· TV`, `· Anime`, `· Anime Movies`), newest 10 per library, pinned to Home.
  - Operations: `../smarthomeserver/docs/media.md` (sections "The twosclub Collection", "Home and library layout", "Cleanup rules (Maintainerr)").
  - Design and decisions: `../smarthomeserver/docs/recommendation-engine-design.md`, `docs/decisions.md` (entries 23–25).
- **Done 2026-11-29/30:**
  - First live run (7 picks), plus a one-time top-off (25 picks).
  - Plex Home and library layout cleaned up (`../smarthomeserver/tools/plex_hub_layout.py`, run by hand when a collection is recreated).
  - Maintainerr fixes: an inverted keep-label check; Anime Movies had no Radarr link; the requested-movie rule now needs 90 idle days.
  - Kids content is auto-kept with the `maintainerr_keep_kids` label via Kometa.
  - John Wick, Ballerina and Dune are kept.
  - MyAnimeList lists are display-only and no longer exempt from cleanup.
- **Backup:** `engine.db` before the lineage work: `nuc8-2:~/backups/engine-backup-20261130-prelineage.db` (also in `/servarrData/plex-recommender/`).

## Where work paused
Feature: **recommendation console + viewer feedback** (feature folder: `docs/team/console-feedback/`, not created yet). The owner's ask:
- an owner console to see *why* picks were made (a lineage graph: viewers → seeds → candidates → picks → outcomes, including converted picks feeding later runs)
- tuning without code changes
- a way for viewers to give feedback after watching, probably via Discord because adoption of a web portal on TV clients is doubtful
- maybe, later, a viewer portal that goes beyond Plex's layout

Two research documents exist, written by one-off agents before the team was defined. Treat them as input, not as an approved spec or plan:
- `docs/product-brief.md`: product lead.
- `docs/tech-options.md`: technical lead, with a concrete schema migration v3, FastAPI + htmx + Cytoscape inside the engine container, a Discord bot in gateway mode, and LAN-only exposure.

The leads mostly agree. Feedback should start in parallel with the console, because it's the only fast signal. A prompt after watching can't catch "seen elsewhere", which needs a weekly digest. The portal is deferred.

**One real disagreement:** whether tuning controls belong in the MVP. The product lead says later, since without outcome data tuning only follows the owner's taste. The technical lead says now, since a what-if preview is cheap (0.8 s). The owner explicitly asked for tuning. Put it to the owner as a decision.

## Next steps
1. Ask the owner the open questions below (they haven't been answered yet).
2. `product` agent: write `docs/team/console-feedback/spec.md` from `docs/product-brief.md` plus the answers.
3. `technical` agent: write `plan.md` and `tasks.md` from the spec and `docs/tech-options.md`.
4. The owner approves the plan. Then build task by task, with the tester and reviewer passing on each.

Small known items, tracked separately (not part of the feature unless the spec pulls them in):
- **Privacy fix:** viewer-facing reason text says "someone watched X", which identifies one person. Show counts of 3 or more only.
- **Dec 7:** the next weekly run (the previous slot was skipped because of the manual runs).
- **Before Dec 29:** owner review of the Leaving Soon queues (Movies 47, Anime Series 21 / 5.7 TB). Then check that the `newton` pool drops to about 75% from 87%.
- **Mid-March 2027:** the decision on retiring Steven Lu's list. Criteria are in the design doc, §6.

## Open questions for the owner (consolidated from both leads; defaults in parentheses)
1. **Discord reach and bot:** How many of the ~37 active viewers are in the twosclub Discord? Is there one server and a channel they read? OK to add a "twosclub" bot (gateway mode, no public endpoint, only send messages and slash commands)? *(Yes, one bot in the existing server.)*
2. **What triggers a feedback prompt:** a DM after *any* finished movie or TV season (~6–8 a week server-wide, at most 1 per person per day, one-tap stop), or only after a twosclub pick (~1–2 a week, too few to learn from)? *(Any finished title.)*
3. **Weekly digest of picks** in a shared channel, with reactions (seen it / want it / not for me) visible to others? Which channel? *(Yes. Use the channel where Tautulli's "Activity Feed" already posts "{user} has watched {title}".)*
4. **Identity mapping:** use the Discord IDs friends entered in Seerr (12 of 29 active viewers, 62% of plays), map the rest by hand in the console, and ask friends to add theirs in Seerr? *(Yes.)*
5. **Effect of feedback:** should it change future picks automatically (within the existing bounded feedback multipliers), or only appear in the console until the owner decides? *(Automatic within bounds, and visible in the console.)*
6. **Console access:** LAN-only at `recommender.swarm.localdomain` behind the LAN access list, remote use over Tailscale, owner only (or a co-admin too)? *(LAN-only, owner only.)*
7. **Tuning authority and the MVP:** tuning in the first version? Do changes apply at the next Monday run without other review? A "run now" button that adds titles immediately (typed confirmation; hard caps of 5 per library per week, 12 total)? *(Tuning in the MVP with preview; yes, Monday; run-now with confirmation.)*
8. **Who sees names:** may the owner console name the viewers who drove a pick, while viewer-facing text shows counts of 3 or more only? *(Yes.)*
9. **Kids:** where do the kids watch: the owner's account, a managed user per kid, or a shared family profile? *(Assume managed users: never prompted, never linked, optionally kept out of seeds.)*
10. **Portal:** mainly for the owner or for viewers? Would extra Plex rows maintained by the engine cover most of it for now? *(Defer the portal; build rows first.)*

## Access notes
- **Dev:** `uv sync`, `uv run recommender -c config.dev.yaml dry-run` (LAN hostnames; keys in `.env`, never printed).
- **Prod:** deploy steps are in `README.md` and `../smarthomeserver/docs/media.md`. SSH aliases `nuc8-1` (manager; fish shell, so pipe `bash -s`) and `nuc8-2`.
- Ask before destructive or live changes, per `../smarthomeserver/AGENTS.md`.
