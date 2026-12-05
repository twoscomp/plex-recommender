---
feature: resurface (weekly picks also bring back good unwatched titles already on Plex)
status: draft, owner direction 2026-12-05; 3 open owner questions (§6)
owner of this file: product agent
amends: docs/team/console-feedback/spec.md M6.1, M6.4, M6.5, M6.7 (digest layout, see R5); design decision O5 (resurfacing is an explicit exception to "skip anything already on the server")
background inputs: ../smarthomeserver/docs/recommendation-engine-design.md (O4, O5, §6 baseline), ../smarthomeserver/docs/media.md ("The twosclub Collection", "Home and library layout", "Cleanup rules (Maintainerr)"), console-feedback spec (M1, M6, M7, M8, §5), the engine's act.py, score.py and cli.py `baseline_groups`
---

# Spec: resurfacing unwatched titles already on Plex

## 1. Problem

The weekly engine only picks titles the server doesn't have. Everything already in Radarr, Sonarr, Plex or Seerr is dropped as `already_have`, along with anything anyone watched and anything the engine ever picked (design decision O5). That made sense for a downloader, but it means the engine ignores a pool of titles that cost nothing to show: friends' requests that nobody got round to, and titles Kometa's lists (Steven Lu, `pmm` tag) added that nobody opened. Most of them sit unseen until Maintainerr deletes them (unwatched movies and shows go to Leaving Soon at 90 days and are deleted 30 days later; anime at 180 + 30).

Owner direction (2026-12-05): each week, also pick a title that's already on Plex and that nobody has watched, put it in the same twosclub collection, and measure it separately. The point is to surface good things to watch, not to protect anyone's request.

### What success looks like

| # | Measure | Target | When |
|---|---|---|---|
| R-S1 | **Resurfaced watch rate**: share of resurfaced titles finished by at least one viewer (the engine's existing "finished" rule) within 60 days of being resurfaced | At least **2x the baseline R-S2**. Shown with its count; "too few to read" under 10 resolved (same as M1.4) | First read about 10 weeks + 60 days after launch (around April 2027 at 1 per week) |
| R-S2 | **Baseline: past unwatched titles.** Of titles that met the same eligibility rules (R1) at a weekly point in the past year, the share finished within the following 60 days without help | Measured once before launch and then weekly for the eligible titles that were **not** resurfaced (the runners-up), so there's a historical and a concurrent comparison | Before launch (historical); weekly after |
| R-S3 | Disk and downloads caused by resurfacing | **0 GB, 0 Radarr/Sonarr adds, 0 searches** | Always |
| R-S4 | Effect on the new picks | **None**: for the same snapshot, a run's new picks are identical with resurfacing on or off | Always (checked by replay) |
| R-S5 | Digest answers on resurfaced titles (Seen it / Want it / Not for me), counted separately from new picks | Measured (new information: "seen it elsewhere" is especially likely for popular `pmm` titles) | Weekly |

If R-S1 isn't above R-S2 after 10 resolved resurfaced titles, the owner reviews the feature (switch it off or change the rules). If it's clearly above, the deferred "more than 1 per week" (§3) becomes a candidate.

## 2. Users

| User | Where they are | What changes for them |
|---|---|---|
| **Viewers, casual and active** (~57 accounts; nearly all on Plex on a TV) | The twosclub row on Plex Home and in the library tab | Most weeks one of the row's new entries is a title that was already on the server, chosen with the same taste profile as the new picks. It's playable the moment it appears (no "on its way") |
| **Viewers on the Discord** (phone) | The weekly digest in #weekly-picks | The digest shows the resurfaced title in its own "Already on Plex" group, with a working Watch on Plex link from the first post. The "N new titles" count stays honest |
| **Requesters** (anyone who used Seerr) | Plex, Discord | Their unwatched request may come back as a pick; the reason line may name them as the requester ("Requested by <display name>") |
| **Owner** | Owner console in a browser (LAN, phone over Tailscale), weekly run report, `recommender baseline` | Sees resurfaced titles labelled apart from new picks everywhere, with their own scoreboard row and baseline group, and can switch the feature off without code |
| **Kids and parents** (kids watch on a parent's account) | Living-room TV | Nothing: kids-labelled titles are never resurfaced |

## 3. Scope

**In**

- One resurfaced title per weekly live run, in an extra slot on top of the lane caps (R2), chosen from unwatched titles already on Plex that are managed by Radarr or Sonarr (requests, `pmm` titles and any other Arr-managed title, subject to open question 2).
- Showing it in the same twosclub collection as the new picks, with a backend marker distinct from `recommended` so it can be told apart and measured (R3).
- Reasons from the same taste profiles and templates, plus an optional "requested here" line (R4).
- Digest layout changes for the resurfaced title (R5, amends M6).
- Console, run report, scoreboard and `baseline_groups` treating resurfaced titles as their own group (R6).
- An owner switch (on/off) and count (0 to 2 per week) that need no code change (R7).

**Out (non-goals)**

- Downloading, re-downloading, upgrading or re-monitoring anything. Resurfacing never adds to Radarr/Sonarr, never triggers a search, never changes a title's quality profile, root folder, monitoring or seasons.
- Changing Maintainerr rules or protections (unless the owner answers open question 1 with "yes").
- Titles that are on Plex but not in Radarr or Sonarr (hand-placed files): not eligible in this version. The run report counts how many were skipped for that reason.
- Resurfacing titles someone already watched ("finished by one person, others might like it"). Different product, different privacy question.
- Telling a requester that their request was resurfaced (no DM, no mention).
- Per-person resurfacing. Output stays one household-aggregate set.
- Changing which titles the new picks may choose (O5 stays in force for them).

**Deferred**

- More than 2 per week, or resurfaced titles competing inside the lane caps (revisit after R-S1 has 10 resolved titles).
- Pinning an already-on-server title from the console rules page.
- A separate Plex row for resurfaced titles (the owner chose the same collection; the row budget is ~12 on Home).
- Plex-label-based collection membership for titles not in Radarr/Sonarr.

## 4. User stories and acceptance criteria

### R1 Eligibility

*As a viewer, a resurfaced title is something good that's been sitting on the server long enough that I've had my chance to find it, and that nobody here has tried.*

- **R1.1 On Plex, playable, Arr-managed.** The title is playable on Plex in one of the four twosclub libraries and has a Radarr or Sonarr entry. For a show, all of season 1 is playable.
- **R1.2 At least 30 days on the server.** It first became playable on Plex at least 30 days before the run. (Gives a requester and the Recently Added row their turn first.)
- **R1.3 Nobody has started it.** No viewer, the owner included, has a play of it that reached 10% of a movie or of any episode of a show. (Refines the brief's "nobody has watched it": a 20% abandon is a "not for me", not an undiscovered title. Plays below 10% are treated as browsing.)
- **R1.4 Never an engine pick.** Titles the engine ever picked (live runs, `recommended` or `recommended-past`, still on disk or not) are excluded, so an unwatched past pick never comes back.
- **R1.5 At most once, ever.** A title that was resurfaced before is never resurfaced again, even if it was deleted and later re-added.
- **R1.6 Not kids.** Titles with the `maintainerr_keep_kids` label are excluded. If a resurfaced title gains that label while it's in the collection, it leaves the collection at the next run.
- **R1.7 Same quality and content rules as new picks.** The engine's existing filters apply unchanged: adult, excluded genres and keywords, minimum votes, rating floors, minimum runtime, and the owner's block rules (M3.1). Only the `already_have` drop is lifted for this slot; the `watched` and `recommended_before` drops stay (R1.3, R1.4).
- **R1.8 Not already on Home.** Titles currently in another Home-pinned Plex collection (today: Popular Now, Steven Lu's current list) are excluded: the slot is wasted on something viewers already see on Home.
- **R1.9 Not leaving.** Titles currently in a Maintainerr Leaving Soon collection are excluded. Because Maintainerr deletes 30 days after a title enters Leaving Soon, this guarantees every resurfaced title stays on Plex for at least 30 days after it's picked (see R3.6). Alternative under open question 1.
- **R1.10 Sources.** Requests by any viewer and `pmm` titles are eligible. Other Arr-managed titles follow open question 2.

### R2 Selection: one extra slot, rotating through the libraries

*As the owner, I get one resurfaced title a week without losing a new pick or muddying the new picks' numbers.*

**Decision: a separate extra slot, not a share of the lanes.** Reasons:
- The new picks are the engine's main experiment, and the March 2027 Steven Lu decision reads their watch rate. A slot inside the lane caps would swap new picks for resurfaced ones week by week and mix the two measurements.
- Inside the lanes the count would swing (0 one week, 3 the next) depending on how existing titles happen to score against new ones; a fixed 1 per week is predictable for viewers and gives R-S1 a steady sample.
- The extra slot costs no disk, so adding it on top of the 7 is free in the resource that the lane caps protect.
- Trade-off accepted: a resurfaced title that would have out-scored a new pick doesn't replace it. Revisit after R-S1 is readable (deferred, §3).

- **R2.1 One per run.** Each live weekly run (and a manual `run`) resurfaces at most one title (the owner's count, R7.1, default 1), in addition to the lane caps. `topoff` never resurfaces.
- **R2.2 Library rotation follows the new picks' mix.** The slot rotates through the libraries in a fixed 7-week cycle matching the lane caps (3 Movies, 2 TV, 1 Anime, 1 Anime Movies): Movies, TV, Movies, Anime, Movies, TV, Anime Movies. If the week's library has no eligible title, the slot goes to the next library in the cycle that has one, and the cycle continues from there. Over any 7 consecutive runs where every library has candidates, the counts are 3/2/1/1. (Scores aren't comparable across libraries, so "best across all four" isn't a fair rule; rotation gives each audience its share.)
- **R2.3 Same scoring.** Within the chosen library, the resurfaced title is the highest-scoring eligible title under the same taste profile, feature weights and feedback multipliers as that library's new picks. Ties break the same deterministic way as new picks.
- **R2.4 No duplicate of a new pick.** The resurfaced title is never the same title, or a part of the same TMDB collection, as one of that run's new picks.
- **R2.5 Nothing eligible.** If no library has an eligible title, there's no resurfaced title that week; the run report says why (counts per eligibility rule, R6.4) and everything else proceeds as usual.
- **R2.6 New picks unchanged.** Turning resurfacing on or off doesn't change any lane's new picks for the same snapshot (R-S4). Replay of a run reproduces its resurfaced title too.

### R3 Into the collection, without downloading

*As a viewer, the resurfaced title appears in The twosclub Collection like any other pick, and it's already playable.*

**What the engine does instead of adding to Radarr/Sonarr:** it edits the title's existing Radarr or Sonarr entry by adding a backend marker (working name `resurfaced`) and nothing else. Kometa, which builds the twosclub collections from Radarr/Sonarr tags (`radarr_taglist`/`sonarr_taglist: recommended`, `sync_mode: sync`, runs at 03:15 and 15:15), then shows it in the collection. Today's Kometa entries select `recommended` only, so they must also select the new marker: a one-time change to the four twosclub collection files on nuc8-1 (an ops step with the owner's go-ahead and a backup, per the start-up ops style). The technical plan decides the exact mechanism; the requirements below are what must hold.

- **R3.1 `recommended` keeps its meaning.** A resurfaced title never carries `recommended` or `recommended-past`. Those keep meaning "the engine downloaded this", so the new picks' rotation, watch rate and baseline group are untouched.
- **R3.2 Only the marker changes.** Resurfacing adds the marker and, when the title rotates out, changes it as R3.4 says. Every other part of the Radarr/Sonarr entry stays as it was: monitoring, quality profile, root folder, seasons, files, and other tags (including `pmm`, `asia` and any Seerr tags).
- **R3.3 Visible the same day.** The title is in the library's twosclub collection after the first Kometa run following the live run (Monday 15:15 for the Monday 10:00 run). It's playable on Plex before that, so links to it work immediately (R5.4).
- **R3.4 Rotation.** A resurfaced title counts toward its library's "newest 10 in Plex" like a new pick from the same week, so collection sizes don't grow. When it rotates out it leaves the collection, and it stays identifiable as resurfaced for measurement (R6) without being in the collection. Rotation never deletes anything.
- **R3.5 Collection summary.** The library's twosclub collection summary (M8) lists the resurfaced title with its reason, like any current pick.
- **R3.6 What it does to Maintainerr's deletion countdown: nothing.** From media.md: Maintainerr's rules use Plex, Tautulli and Seerr data (added date, plays, requester); its only protections are the `maintainerr_keep*` labels and named exempt collections (Asian Cinema, the per-person collections, MyAnimeList Top Movies). Radarr/Sonarr tags aren't a rule input, and The twosclub Collection isn't exempt. So being resurfaced doesn't pause, reset or extend the countdown; only a play does (every delete rule needs 0 plays, or "requester never watched and nobody played in 90 days"). Consequences the spec accepts:
  - With R1.9, a resurfaced title has at least 30 days on Plex after it's picked. For unprotected movies and shows, eligible titles are in practice 30 to 90 days old (60 for unwatched TV requests); older unwatched ones are already in Leaving Soon or gone. Kept titles (`maintainerr_keep`, exempt collections) can be any age.
  - A resurfaced title can enter Leaving Soon while it's in the twosclub row (both rows then show it; Leaving Soon rows are library-tab only). If it's deleted, it drops out of the collection by itself (its Radarr/Sonarr entry is gone) and the digest shows R5.4's "No longer on Plex".
  - **To verify in the plan, not an owner question:** that a play during Leaving Soon takes the title back out of Leaving Soon at Maintainerr's next rule run (so a resurfacing that works actually saves the title). If it doesn't, record it and ask the owner.
- **R3.7 Failure is contained.** If the marker can't be added (Arr unreachable, entry gone), the run still succeeds, the report says so, and the title isn't recorded as resurfaced (so it stays eligible later).

### R4 Reasons

*As a viewer, I see why this title is worth my time, in the same voice as the other picks.*

- **R4.1 Same templates.** The reason comes from the same templates and naming rules as new picks (console-feedback §5, owner answer 8: viewer names allowed in taste reasons).
- **R4.2 "Requested by <display name>."** If the title came from a Seerr request, the reason may name the requester (owner decision 2026-12-05), e.g. "Requested by <display name> · because 6 people finished The Capture", within the same 80-character digest limit (M6.6). The name is the requester's Plex/Seerr display name as plain text, never a Discord mention (M6.2). If several people requested it, the line names the first and counts the rest ("Requested by <display name> and 2 others"). If the name doesn't fit, the taste part is shortened first; the full text is in the console and the Plex summary.
- **R4.3 Never negative social proof.** No reason says or implies that nobody here watched it ("unwatched", "nobody's seen this", "still sitting here"). The "Already on Plex" label (R5) carries the difference.
- **R4.4 Reason always present.** If no template applies (no seed link, no request), the reason falls back to the existing quality line ("Highly rated thriller from the 2010s"); a resurfaced title never shows an empty reason.

### R5 Weekly digest (amends console-feedback M6)

*As a viewer on the Discord, I can tell at a glance which picks are new to the server and which were already there, and I can watch the old one right now.*

- **R5.1 Header stays honest.** The header counts new titles only, then the resurfaced count: "twosclub picks · week of Mon 14 Dec · 7 new titles · 1 already on Plex". With no resurfaced title, the header is exactly as in M6.5. A run that resurfaces a title but adds no new picks still posts its one digest (amends M6.1), with "0 new titles · 1 already on Plex".
- **R5.2 Its own group, last.** The resurfaced title is in a final group headed "ALREADY ON PLEX", after the four library groups (which then hold new titles only). Its row keeps M6.6's 3-line shape, with the library added to the title line: "**Arrival (2016)** · Movies". The response control (M6.8) is the same as for new picks.
- **R5.3 Always shown, within the cap of 8.** The resurfaced title is always shown. It counts toward M6.4's maximum of 8 rows: in the normal week (7 new + 1) that's exactly 8; if a run has more than 7 new picks, the lowest-scored new ones move into M6.4's "+N more in The twosclub Collection on Plex" line. (Keeps the post inside the limits the digest was built and verified for.)
- **R5.4 Watch on Plex from the first post.** The resurfaced title's status line shows the **Watch on Plex** link as soon as the digest is posted (it's already playable; "On its way" never appears for it). If it stops being playable before responses close (deleted, R3.6), the status is edited to "No longer on Plex", with no link (amends M6.7: never a broken link).
- **R5.5 Everything else in M6 holds**: one message per run, edits only, no pings, counts not names, the 14-day close.

Mockup (illustrative):

```
twosclub picks · week of Mon 14 Dec · 7 new titles · 1 already on Plex

MOVIES
[poster] Sunshine (2007)                             [Your take ▾]
         Because 8 people finished Project Hail Mary
         On its way · want 2
...
ANIME MOVIES
[poster] Perfect Blue (1997)                         [Your take ▾]
         Because 3 people finished Paprika
         On its way

ALREADY ON PLEX
[poster] Arrival (2016) · Movies                     [Your take ▾]
         Requested by <display name> · because 6 finished Dune
         Watch on Plex · want 3 · seen 1

Your take: Seen it / Want it / Not for me. Only you see your answer.
Responses close Mon 28 Dec.
```

### R6 Owner view and measurement

*As the owner, I can see what resurfacing picked, why, and whether it works, without it blurring the new picks' numbers.*

- **R6.1 Labelled everywhere.** In the console picks list, the why page, the lineage graph, the run report and the preview, a resurfaced title is labelled "Already on Plex" (or "resurfaced") and can be filtered on. Its why page shows the same features and seeds as a new pick, plus its source (request, `pmm`, other), days on the server, and its Maintainerr status at the time it was picked.
- **R6.2 Own scoreboard row.** The scoreboard (M1.4/M1.7) shows R-S1 and R-S2 side by side, with counts. Resurfaced titles are **not** included in the overall pick watch rate, the per-source rates, or the new-release slot comparison.
- **R6.3 Own baseline group.** `recommender baseline` (`baseline_groups`) reports resurfaced titles as their own group. A resurfaced title is counted only there, not in the Kometa (`pmm`) or "other (requests)" groups, and the output says how many titles moved out of each group. Note: the Steven Lu baseline the March decision uses (40.6%) was measured on 2026-11-29 and doesn't change; the moved-out counts show whether the live `pmm` group drifts. Resurfaced titles also stay out of "recommended (this engine)". (The `baseline` command covers movies; resurfaced shows are measured in the console scoreboard.)
- **R6.4 Run report.** Each live and dry run's report has a "Resurfaced" section: the chosen title, library, reason, source, days on the server, or "none" with the eligible-pool size and the counts dropped per R1 rule (including "not in Radarr/Sonarr").
- **R6.5 Doesn't steer the downloads.** Resurfaced titles' outcomes don't feed the per-source or per-genre watch-rate multipliers used for new picks. Viewers finishing a resurfaced title still count as viewing for the taste profile and seeds, like any title on the server.
- **R6.6 Feedback.** Digest answers on resurfaced titles are stored and shown like any pick's (M6.13, M6.14) and reported separately (R-S5). "Seen it" on a resurfaced title means it isn't counted as a miss in R-S1 (same as M7.3). Post-watch DMs (M5, tv-feedback) are unchanged: they already cover any finished movie or show.

### R7 Control and safety

- **R7.1 Owner switch.** The owner can turn resurfacing off and set the count (0 to 2 per week) without a code change. Off means no new resurfaced titles; ones already in the collection rotate out normally.
- **R7.2 Dry runs and preview.** Dry runs and the rules preview show the resurfaced choice and change nothing in Radarr, Sonarr or Plex.
- **R7.3 Owner rules.** A block rule (M3.1) on a title keeps it from being resurfaced; adding one to a title currently resurfaced takes it out of the collection at the next run.
- **R7.4 The weekly run is safe.** A failure anywhere in resurfacing (selection, marking, Plex lookup) never fails the run or blocks the new picks; it's reported and alerts the same way as other partial failures.

## 5. Privacy and kids

- **Requests are no longer private from other viewers** (owner decision 2026-12-05): the Seerr requests and activity channels already show who requested what. A resurfaced title's reason may name the requester (R4.2). Accepted by the owner: a named request that resurfaces also tells everyone the requester hasn't watched it, which R1.3 implies.
- **Watch history: unchanged.** "As before" means console-feedback §5: viewer names may appear in taste reasons ("Because Sam and 3 others finished X", owner answer 8), the Tautulli #activity-feed stays the public baseline, digest responders are named only in the owner console. Resurfacing adds no new exposure of who watched what. The only new aggregate fact it reveals is that nobody here has started a title, and R4.3 keeps that out of the text.
- **Nothing about viewers goes to the LLM** for this feature, and the console stays LAN/Tailscale only.
- **Kids:** `maintainerr_keep_kids` titles are never resurfaced (R1.6). Kids watch on parents' accounts, so a parent's play of a family title counts as "started" under R1.3 and keeps it out, which is the safe direction. Same accepted trade-off as console-feedback §5 for unlabelled family titles.

## 6. Open customer questions

1. **Should a resurfaced title be protected from Maintainerr while it's in the twosclub collection?**
   *Why:* resurfacing doesn't touch the deletion countdown (R3.6). Protecting it (for example by making the twosclub collection exempt) gives it a full collection stint but means changing Maintainerr rules and keeping titles longer on disk. The opposite option is to resurface titles already in Leaving Soon on purpose, as a "last chance" pick.
   *Default:* no protection, and skip titles already in Leaving Soon (R1.9), so every resurfaced title gets at least 30 days on Plex and Maintainerr stays untouched.

2. **Besides requests and Kometa (`pmm`) titles, are other unwatched titles on the server eligible: things you added by hand in Radarr/Sonarr, old library titles, and the per-person collections ("Movies for ...")?**
   *Why:* decides how big the pool is, especially for TV and anime where `pmm` doesn't add anything, and whether titles curated for one person can be pushed to everyone.
   *Default:* any Radarr/Sonarr-managed title is eligible, except titles in the per-person collections.

3. **Is 30 days on the server the right wait before a title can be resurfaced?**
   *Why:* combined with Maintainerr (R3.6), unwatched movies and shows are only eligible from day 30 to day 90 (60 for unwatched TV requests). A shorter wait grows the pool but takes the "first chance" away from the requester and from Recently Added sooner; a longer one shrinks the pool to almost only kept titles.
   *Default:* 30 days.

## 7. Change log

- 2026-12-05: First version, from the owner's decisions of 2026-12-05 and the main session's starting rules. Refinements to those rules: "nobody watched" became "nobody started (10%)" (R1.3); added "not already in a Home row" (R1.8) and "not in Leaving Soon" (R1.9); same quality filters and block rules as new picks (R1.7); the slot is an extra one on top of the lane caps, rotating through the libraries in the new picks' 3/2/1/1 mix (R2); `recommended` is never put on a resurfaced title, so Kometa's twosclub entries need a one-time change to also select the new marker (R3.1); resurfaced titles count toward the newest-10 rotation (R3.4); resurfaced titles stay out of the new picks' watch rates and multipliers (R6.2, R6.5); the reason never says a title was unwatched (R4.3). Amends M6.1, M6.4, M6.5 and M6.7 (R5).
- 2026-12-05: Former open question 2 closed by the owner's relaxed request-privacy rule: the reason line may name the requester ("Requested by <display name>", plain text, first requester plus a count). R4.2, the users table, §5 and the mockup updated; the remaining questions are renumbered 1-3.
