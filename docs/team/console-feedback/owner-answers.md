# Owner answers: console + viewer feedback (2026-11-30)

Answers to the ten open questions in `docs/team/HANDOFF.md`. These are owner decisions; the spec must follow them.

| # | Question | Answer |
|---|---|---|
| 1 | Discord reach and bot | Most active viewers are in the twosclub Discord (one server, a channel they read). A "twosclub" bot is OK: gateway mode, no public endpoint, sends messages/DMs and handles slash commands only. |
| 2 | What triggers a feedback DM | Any finished movie or TV season. At most **2 prompts per person per week**, none between 22:00 and 09:00, twosclub picks prioritized, one-tap stop. |
| 3 | Weekly digest | Yes, in the first version, in the channel where Tautulli's Activity Feed already posts "{user} has watched {title}". Reactions: seen it / want it / not for me, visible to others. |
| 4 | Identity mapping | Seed from Discord IDs in Seerr (12 of 29 active viewers, 62% of plays), map the rest by hand in the console, and the owner asks friends to add theirs in Seerr. |
| 5 | Effect of feedback | Automatic, within the existing bounded per-source / per-genre multipliers (same bounds, minimum sample of 8), and visible in the console. |
| 6 | Console access | LAN-only at `recommender.swarm.localdomain` behind the LAN access list, remote use over Tailscale, owner only. No internet exposure. |
| 7a | Tuning in the MVP | **Split.** MVP has owner rules (block a title, pin a title for the next run, exclude a title or genre from seeds) with a before/after what-if preview. Numeric weights, caps and filters come later, after the first outcome data (early Feb 2027). Changes apply at the next Monday run with no other review. |
| 7b | Run-now button | **No** run-now in the MVP. Manual runs stay on the CLI (`run`, `topoff`). |
| 8 | Who sees names | **Names are fine everywhere**, owner console and viewer-facing text alike. This supersedes the tracked "privacy fix" (counts of 3 or more only) in the handoff. |
| 9a | Where kids watch | Kids share the account of their household's main Plex user. There are no per-kid managed users, so per-user filtering can't isolate kids' viewing. |
| 9b | Kids' viewing as seeds | Exclude titles carrying the `maintainerr_keep_kids` label from seeds, whoever watched them. Follows from 9a: kids-labelled titles must also never trigger a feedback DM. |
| 10 | Portal | Deferred behind the product brief's adoption gate. Engine-maintained Plex rows first. |

## Follow-up answers on the spec (2026-11-30)

| # | Question | Answer |
|---|---|---|
| S-Q1 | First contact: separate opt-in invitation or first real prompt? | **First real prompt only.** No invitation and no channel announcement. The first DM introduces the bot, names the linked Plex account with "Not me", and has "Stop these" (spec M5.6). |
| S-Q2 | Pin: replace the lowest pick or add on top? | **Replace the lowest-ranked pick** in its lane. A pin never raises a lane's count (spec M3.2). |
| S-Q3 | Digest: show who responded? | **Counts on the post, not names.** Responders' names appear only in the owner console, not on the post and not in the private confirmation (spec M6.10, M6.11). |
| S-Q4 | Viewer names in reason text ("Because Sam, Priya and 4 others finished…") | **Keep them**, in Discord and in the Plex summaries. "Names in the console only" applied only to who responded to the digest. |
| S-Q5 | Posters vs inline answer controls, if Discord can't fit both | **The technical lead decides** in the plan, against Discord's real limits (spec M6.6). |

## Decisions on the plan (2026-11-30)

| # | Question | Answer |
|---|---|---|
| P-1 | Build order | **DMs before lineage.** The feedback-collection path (DB hardening, then console skeleton, identity, bot, Tautulli poller, DM scheduler and sending, go-live) comes before the engine lineage work. Lineage can be backfilled from backups; lost feedback weeks can't. |
| P-2 | Engine deploy before 7 Dec | **Hold.** No refactored-engine deploy before the 7 Dec run. The owner takes a post-run backup on 7 Dec, and the 7 Dec picks are backfilled with the 29 Nov ones. |
| P-3 | Reviewer agent's stale "counts, not names" rule | **Fix it** to match answers 8 and S-Q3/S-Q4 (done in `.claude/agents/reviewer.md`). |
| D1 | Process model | **(a) Two Swarm services from one image** (engine + console). |
| D2 | What feeds the feedback multipliers | **(a) Design §4.7:** 60-day conversions (weight 1) plus feedback answers (weight 0.5). |
| D3 | Console "owner only" enforcement | **(b) LAN access list only, no basic auth.** Accepted risk: any LAN or tailnet device can open the console. |
| D4 | Catch-up after a missed Monday slot | **(a) Same-day catch-up** within 12 h. |
