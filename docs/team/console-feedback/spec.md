---
feature: recommendation console + viewer feedback
status: spec approved except M6 (digest format revised 2026-11-30; 2 open owner questions)
owner of this file: product agent
binding inputs: docs/team/console-feedback/owner-answers.md (wins over everything below if they conflict)
background inputs: docs/product-brief.md, docs/tech-options.md (feasibility only)
---

# Spec: recommendation console + viewer feedback

## 1. Problem

The owner's words: an owner console to see **why** picks were made ("a graph of how recommended content links to previous viewing behavior, how previous recommendations fold into current ones"), **tuning without code changes**, and **a way for viewers to give feedback after watching**, probably via Discord, because few people will open a web portal on a TV. Maybe a viewer portal later.

Today everything the engine knows about a pick is spread across `engine.db`, weekly markdown reports and CLI commands (`explain`, `replay`), so answering "why did we get *Breeder*?" needs SSH. The only outcome signal is "someone finished it within 60 days", which arrives two months late and can't tell "loved it" from "finished it, hated it" or "nobody wanted it" from "everyone already saw it in the cinema". Small corrections ("never this title", "pick this next week", "stop using this as a seed") need a config edit and a redeploy, with no preview.

### Success metrics

| # | Measure | Target | When |
|---|---|---|---|
| S1 | **North star:** watch rate within 60 days of import, overall and per source, vs the Steven Lu baseline of 40.6% | Shown in the console with counts; no target change in this feature | First resolved picks early Feb 2027; Steven Lu decision mid-March 2027 |
| S2 | Response rate to post-watch DMs (answered / delivered) | ≥ 40% | First 6 weeks after DMs go live |
| S3 | Stop rate (viewers who tap Stop / viewers prompted) | < 15%. Above that, the owner reviews cadence before more DMs go out | Weekly, first 6 weeks |
| S4 | Prompt limits respected (≤ 2 per person per 7 days, none 22:00–09:00, none for kids-labelled titles) | 0 violations | Always |
| S5 | Viewers linked Plex ↔ Discord | From 12 of 29 active viewers (62% of plays) to ≥ 18 linked, covering ≥ 75% of plays | Within 6 weeks |
| S6 | Digest responses | Measured per pick, including the "seen it" share (new information, no target yet) | Weekly |
| S7 | Owner answers "why was X picked, and what came of it?" without a terminal | Under 1 minute for any pick | From console launch |
| S8 | Weekly runs broken by a console change, the bot or the summaries | 0 | Always |
| S9 | Owner uses the console | Opened in ≥ 6 of the first 8 weeks (self-reported is fine) | First 8 weeks |

## 2. Users

| User | Where they are | What they need from this feature | What they never want |
|---|---|---|---|
| **Owner** (1) | Browser on the LAN, phone over Tailscale; reads the "twosclub Admins" Discord webhook | See why each pick happened and what came of it; correct the engine with simple rules and see the effect before Monday; know whether feedback is working | Another thing to babysit; anything that adds titles without a preview |
| **Linked viewers** (12 today via Seerr, more mapped by hand) | Plex on a TV; Discord on a phone, in the twosclub server, reading the channel where Tautulli's Activity Feed posts "{user} has watched {title}" | Answer "how was it?" in one tap; say "seen it / want it / not for me" about the week's picks; stop the DMs in one tap | Being nagged; DMs at night; DMs about something someone else in their house watched |
| **Everyone else** (~57 accounts, most casual) | Plex Home on a TV only | Open a twosclub collection and see why these titles are there | Anything to sign up for, link or learn |
| **Kids** (no own accounts; they watch on their household main user's account) | The living-room TV, on a parent's account | Their shows keep working and stay out of grown-up picks | n/a. Parents never want DMs about Bluey |

## 3. Scope

### MVP (this spec)

| # | Piece |
|---|---|
| M1 | **Owner console views**: picks list, per-pick "why", lineage graph, scoreboard, taste profile, feedback health |
| M2 | **Lineage recording in the engine** (prerequisite for M1's graph and M3's preview) |
| M3 | **Owner rules + before/after preview**: block a title, pin a title for the next run, exclude a title or genre from seeds |
| M4 | **Identity mapping** Plex ↔ Discord (Seerr seed + manual mapping in the console) |
| M5 | **Discord post-watch DMs** after any finished movie or TV season |
| M6 | **Weekly Discord digest** in the Activity Feed channel, with responses |
| M7 | **Feedback into scoring**, automatic within the existing bounds, visible in the console |
| M8 | **Plex collection summaries**, rewritten after each live run (the zero-adoption surface for everyone) |

Timing note for the technical lead: the next live run is **Mon 7 Dec 2026**. Lineage for the picks from the 29/30 Nov runs must be recoverable (a backup exists: `nuc8-2:~/backups/engine-backup-20261130-prelineage.db`). Whether M2 ships before 7 Dec is a plan decision, not a spec requirement.

### Next

- **N1 Numeric tuning**: feature weights, lane caps (with a hard ceiling to protect disk), quality floors, filters, each with the same preview, versioning and undo as M3. Starts **after the first outcome data (early Feb 2027)**, per owner answer 7a.
- **N2 Time views**: taste drift week over week, picks that became seeds, per-source watch rate over time.
- **N3 Per-viewer DM setting** (all titles / twosclub picks only / off), if the stop rate suggests people want something between "all" and "stop".
- **N4 Self-serve linking** that proves Plex account ownership (never a bare "link me as X" command).
- **N5 Plex experiments**: a "twosclub pick" poster overlay; one engine-maintained lens row (for example "Finished by 5+ friends this month") within the agreed Home row budget (~12).
- **N6** A `/twosclub why <title>` command in Discord answering from the same explanations as the console, privately to the person who asked, so the channel stays digest-only (M6.2).

### Later (gated)

- **L1 Viewer portal**, deferred behind the brief's adoption gate: revisit when (a) at least 30% of linked viewers click a digest link over 4 weeks (or, if link clicks can't be measured without internet exposure, at least a third of linked viewers respond to a digest or DM within 6 weeks), or (b) the owner wants library views in the console that aren't about recommendations, in which case they start as more owner-console pages.
- **L2 Family lane**, title-based (kids have no own accounts, so it can't be account-based).
- **L3 Pick reasons on item detail pages**, if collection summaries show people read Plex text at all.

### Non-goals (this feature)

- A run-now or add-now button. Manual runs stay on the CLI (`run`, `topoff`).
- Numeric weight, cap or filter editing (that's N1).
- Per-person recommendation feeds. Output stays one household-aggregate set.
- Removing or deleting titles from the console, or changing Radarr/Sonarr/Plex/Kometa directly from it.
- Free-text feedback, ratings scales, or reminders for unanswered DMs.
- Any LLM in the console, feedback or summary paths; no viewer data or feedback goes to the LLM.
- Internet exposure of the console or any viewer data.
- Changes to Maintainerr rules, Seerr's request flow, Steven Lu's list, or the Kometa row layout (except the one-time summary handover in M8).
- Feedback from people not on the twosclub Discord.

## 4. User stories and acceptance criteria

General (apply to every piece):

- **G1** Nothing in this feature can fail or delay the weekly run, or corrupt `engine.db`. If the bot, a Discord call, a Plex summary update or a console page fails, the run completes and the run report says what didn't happen.
- **G2** Nothing depends on the gaming desktop being awake.
- **G3** An outage of the bot or of Discord produces **one** alert on the existing "twosclub Admins" webhook per outage, not one per failed message.

### M1 Owner console views

*As the owner, I see every pick, why it was made and what came of it, without a terminal.*

- **M1.1 Access.** Reachable only on the LAN at `recommender.swarm.localdomain` behind the LAN access list, and from the owner's devices over Tailscale. Not reachable from the internet (verified from outside). No other users.
- **M1.2 Picks list.** Every pick ever made, with library, week, title, year, score, sources, reason, lifecycle status (added / imported / converted / not converted / failed download) and days since import. Filter by library and status. Dry runs and previews are browsable but visibly marked as not live.
- **M1.3 Performance.** Any page loads in under 2 seconds with a year of data and is usable on a phone screen.
- **M1.4 Why page.** For one pick: reason text; each feature score against its weight, so the biggest contributor is obvious; sources; the seed titles behind it with each seed's weight and the names of the viewers who finished it; where it ranked among its run's runners-up; any owner rule that affected it ("pinned by owner rule, 2 Dec"); feedback received (DM answers and digest responses, with names); and how feedback multipliers moved its score. Matches `recommender explain` for the same pick.
- **M1.5 Older picks.** For picks made before lineage recording, the why page shows what the stored data allows and says what's missing ("seed weights not recorded for this run"), never blank fields.
- **M1.6 Lineage graph.** Nodes: viewers (by name), seed titles, picks, outcomes. Edges: viewer finished seed; seed led to pick; viewer finished pick; viewer responded to pick. A converted pick that later became a seed of another pick shows that link. Default view is one pick or one week; the owner can widen it. Readable at today's scale (~7 picks a week, ~25 seeds per lane) without becoming a hairball.
- **M1.7 Scoreboard.** Watch rate within 60 days of import: overall, per library, per source, and the new-release slot vs the 40.6% baseline measured the same way. Resolved-pick counts beside every rate; a "too few to read" marker under 10 resolved; "pending until <date>" for unresolved picks, so an empty December scoreboard reads as expected. Disk used by `recommended` + `recommended-past` against the 2.5 TB alert threshold. Picks marked "seen it" in the digest are shown separately, not counted as misses.
- **M1.8 Taste profile.** Current top seeds and genres per lane, with excluded seeds (owner rules and kids-labelled titles) shown as excluded and why.
- **M1.9 Feedback health.** By week: viewers linked, DMs sent, delivered, answered, undeliverable, stops; digests posted or failed (M6.3); per digest, distinct responders (linked and unlinked) and answers per pick by type (seen it / want it / not for me). These are the numbers behind S2–S6.
- **M1.10 What the console can change.** Only owner rules (M3), the identity map (M4) and the feedback switch (M7.5). Everything else is read-only.

### M2 Lineage recording in the engine

*As the owner, every pick's ancestry and the settings that produced it are saved, so "why" never depends on caches that expire.*

- **M2.1** For each pick in every run (live, dry run and preview): the seed titles behind it, each with its weight and the viewers who finished it, plus its feature scores and rank among runners-up.
- **M2.2** Each run records the settings and the owner rules in effect, and which rules changed the outcome.
- **M2.3** `replay` of a recorded run reproduces the same picks using the recorded settings and rules.
- **M2.4** The picks from the live runs of 29 and 30 Nov 2026 get lineage reconstructed as far as stored data allows (from the 30 Nov backup if needed); gaps are marked per M1.5.
- **M2.5** A pick that later becomes a seed is linked to the later picks it contributed to (feeds M1.6).

### M3 Owner rules + before/after preview

*As the owner, I correct the engine with simple rules and see what they'd change before Monday.*

- **M3.1 Rule types.** (a) **Block a title**: never picked in any lane while the rule exists. (b) **Pin a title for the next run**: picked in its lane at the next live run. (c) **Exclude a title from seeds**. (d) **Exclude a genre from seeds**: titles of that genre no longer shape the taste profile. Seed exclusions don't stop a title or genre being *recommended*; that's what block (or N1 filters) is for.
- **M3.2 Pin limits.** A pinned title takes one of its lane's existing slots (the lowest-ranked pick drops out); it never raises a lane's count or the weekly total. A pin that fails a hard rule (already on the server, already recommended before, blocked, kids-labelled) is refused at save time with the reason. A pin expires after the next live run whether or not it was used, and the run report says what happened to it.
- **M3.3 Preview.** Before saving, the owner sees, per library, this week's picks before → after (replaying the latest stored inputs), plus runners-up that moved and why. The preview takes under 10 seconds and needs nothing awake but the NUCs.
- **M3.4 Validation.** Unknown titles or genres, duplicate or contradictory rules (pin and block on the same title) are refused at save, never discovered on Monday.
- **M3.5 Apply and undo.** Saved rules take effect at the next scheduled Monday run with no further review. Each rule shows when it was created, an optional note, and whether it has affected a run. Any rule can be removed in one action; removed rules stay in the history.
- **M3.6 Standing kids rule.** Titles labelled `maintainerr_keep_kids` are excluded from seeds automatically. The console shows this as a standing rule that can't be deleted by accident.

### M4 Identity mapping

*As the owner, I control which Discord person each Plex account belongs to, because a wrong link would DM one friend about another friend's viewing.*

- **M4.1** Discord IDs that viewers saved in their Seerr notification settings are picked up automatically and kept in sync, marked "from Seerr".
- **M4.2** The owner maps the remaining viewers by hand in the console, choosing from active Plex accounts and members of the twosclub Discord server.
- **M4.3** A manual mapping or unlink by the owner overrides Seerr and isn't undone by the next sync.
- **M4.4** One Discord user per Plex account and one Plex account per Discord user.
- **M4.5** The console shows coverage: linked active viewers out of active viewers, and the share of plays they account for (S5).
- **M4.6** Unlinked viewers never get a DM.

### M5 Discord post-watch DMs

*As a linked viewer, after I finish something I get a short DM I can answer in one tap, rarely, never at night, and I can stop it in one tap.*

- **M5.1 Trigger.** A linked viewer who hasn't stopped DMs finishes (a) a movie, using the same "has watched" threshold as Tautulli's Activity Feed post, or (b) a TV or anime season: the season's final episode, or its last aired episode if it's still airing. Any title on the server counts, not only twosclub picks. At most one prompt per person per movie or season, ever.
- **M5.2 Never for kids titles.** No DM for a title labelled `maintainerr_keep_kids`, whoever watched it.
- **M5.3 Limits.** At most 2 DMs per person in any rolling 7 days. None between 22:00 and 09:00 America/Chicago; a prompt due at night waits until 09:00. When more finishes are eligible than slots, twosclub picks go first, then the most recently finished; the rest are dropped, not queued.
- **M5.4 Timeliness.** Sent within 24 hours of finishing, unless held by M5.3. Only for finishes after launch, no backfill.
- **M5.5 Content.** Poster, title, one line ("You finished *The Capture* S1 on twosclub. How was it?"), with "(a twosclub Collection pick)" added for picks. Buttons: **Loved it**, **It was OK**, **Not for me**, and **Stop these**.
- **M5.6 First DM.** The first DM a person gets says it's from the twosclub server's recommender, names the Plex account it's linked to, and offers **Not me**. "Not me" stops DMs to that Discord user and flags the mapping to the owner in the console.
- **M5.7 Stop.** Takes effect immediately, is confirmed in one line, and is remembered. The viewer can turn DMs back on themselves.
- **M5.8 Answers.** Stored with viewer, title, answer and time; the viewer can change their answer for 7 days, after which the buttons expire. Shown in the console (M1.4, M1.9).
- **M5.9 Undeliverable.** If Discord refuses the DM (DMs closed, not in the server), it's marked undeliverable and not retried; the count shows in M1.9.

### M6 Weekly Discord digest

*As a viewer on the Discord, I see the week's picks in one short post and can say "seen it", "want it" or "not for me" without leaving the channel, and the channel never fills up with bot messages.*

Design principle: **one message per qualifying run, ever.** Everything after that is an edit to that message (edits don't notify anyone). Rejected: native emoji reactions (they're per message, so per-pick reactions need one message per pick, which is the wall); a thread per digest (hides the picks from the channel people actually read); reply-based answers (every answer becomes a channel message).

**Posting**

- **M6.1 When and where.** Exactly one digest message per live run that adds picks: the scheduled Monday run and a manual `run`. None for `topoff`, dry runs, previews, or a skipped week. Posted in the channel where Tautulli's Activity Feed posts, within 1 hour of the run finishing.
- **M6.2 Nothing else in the channel.** The bot never posts any other message in that channel: no per-pick messages, replies, threads, reminders, recaps, corrections or announcements. It never pings anyone (no @everyone, @here, role or user mentions); names in reasons are plain text, not mentions.
- **M6.3 Edits only.** Every later change (status, counts, closing) is an edit to the same message. If posting fails or is retried, the channel ends up with at most one digest for that run: a late post is acceptable, a duplicate is not. A failed post is noted in the run report and alerts under G3. If someone deletes the digest, the bot doesn't repost it.

**What the post shows**

- **M6.4 Which picks.** Every pick from that run (normally 7: 3 movies, 2 shows, 1 anime show, 1 anime movie), at most 8. If a run added more than 8, the 8 highest-scored are shown, followed by one line "+N more in The twosclub Collection on Plex".
- **M6.5 Layout.** One header line with the run's date and the number of new titles ("twosclub picks · week of Mon 7 Dec · 7 new titles"; a manual run uses its own date). Picks grouped by library in a fixed order (Movies, TV, Anime, Anime Movies), empty groups omitted, highest score first within a group. Footer of at most 2 lines saying how to respond and when responses close. The post is in the channel as a single message with no "read more" or expansion needed.
- **M6.6 One compact row per pick.** **Title (year)**; the reason on one line, at most 80 characters (names allowed; longer reasons are shortened, with the full text in the console and the Plex summary); one status line with the status and the counts (M6.11). At most 3 lines of text per pick, plus its response control. A small poster thumbnail per pick if the layout allows it **without** breaking the response requirement (M6.8) or the 3-line limit; if not everything fits, the technical lead decides in the plan what gives way, measured against Discord's real limits (owner decision 2026-11-30); M6.8 and the 3-line limit must hold either way.
- **M6.7 Status.** "On its way" until the title is playable on Plex; then a **Watch on Plex** link that opens the title in Plex, edited in within 1 hour of it becoming playable. Never a broken link. If the download fails or the pick is withdrawn, the status says "Not coming after all", with no link.

**Responding**

- **M6.8 From the post.** Each pick can be answered **Seen it**, **Want it** or **Not for me** from the post itself, without leaving the channel and without creating any channel message. Preferred: an inline per-pick control ("Your take…"), 2 taps from post to answer. Fallback if Discord's per-message limits don't allow inline controls for 8 picks: a **Respond** button per pick (or one for the whole post) that opens a picker only the responder sees, at most 3 taps. The technical lead verifies the limits and picks the mechanism in the plan; both satisfy this spec.
- **M6.9 One answer per person per pick.** Changeable until responses close; the latest answer replaces the earlier one.
- **M6.10 Private confirmation.** After answering, only the responder sees a confirmation: the title, their answer, the option to change it, and the closing date. It never shows who else answered or what they answered; responders' names appear only in the owner console (owner decision, 2026-11-30). An unlinked responder's confirmation also says their answer is counted anonymously and how to get linked (save their Discord ID in Seerr, or ask the owner).
- **M6.11 Counts on the post, not names.** Each pick's status line shows counts per answer ("seen 2 · want 3 · not for me 1"). Zero counts are omitted; a pick with no answers shows no counts. Counts include unlinked responders and reflect a new or changed answer within 5 minutes. **No responder names appear on the post** or anywhere else in Discord; they're shown only in the owner console (M6.14). Names inside reason text follow owner answer 8 and are unaffected.
- **M6.12 Closing.** 14 days after posting, the post is edited: controls removed, counts frozen, footer replaced by "Responses closed <date>". An answer attempted after closing (for example from a picker opened earlier) is not stored and gets a private "responses closed" note.

**Records**

- **M6.13 Attribution.** Answers from linked viewers are stored against their Plex account; unlinked answers are stored as anonymous and still counted.
- **M6.14 Console.** Answers appear per pick in the console with names (M1.4) and roll up in M1.9.

**Mockup: the post on Wed 9 Dec, two days after the Monday run** (illustrative; titles and reasons invented in the engine's style; `[poster]` is a small thumbnail, `[Your take ▾]` the inline control; a phone wraps the longer lines):

```
twosclub picks · week of Mon 7 Dec · 7 new titles

MOVIES
[poster] Sunshine (2007)                             [Your take ▾]
         Because 8 people finished Project Hail Mary
         Watch on Plex · seen 2 · want 3 · not for me 1
[poster] The Nice Guys (2016)                        [Your take ▾]
         Because Sam, Priya and 4 others finished Knives Out
         Watch on Plex · want 4
[poster] Companion (2025)                            [Your take ▾]
         Because Dana and 3 others finished Weapons
         Watch on Plex · seen 1 · want 1

TV
[poster] Slow Horses (2022)                          [Your take ▾]
         Because 6 people finished The Capture
         Watch on Plex · seen 3 · want 3
[poster] Pluribus (2025)                             [Your take ▾]
         Because 9 people finished Severance
         On its way · want 5

ANIME
[poster] Frieren: Beyond Journey's End (2023)        [Your take ▾]
         Because 4 people finished Delicious in Dungeon
         Watch on Plex · want 2

ANIME MOVIES
[poster] Perfect Blue (1997)                         [Your take ▾]
         Because 3 people finished Paprika
         Watch on Plex · seen 1 · not for me 1

Your take: Seen it / Want it / Not for me. Only you see your answer.
Responses close Mon 21 Dec.
```

**Mockup: the private confirmation** (only the responder sees it):

```
(only you can see this)
Want it: Slow Horses (2022). Thanks!
[Seen it]  [Want it ✓]  [Not for me]     change until Mon 21 Dec
```

For an unlinked responder, a line is added after the thanks: "Counted anonymously. To link your Plex account, save your Discord ID in Seerr or ask the server owner."

### M7 Feedback into scoring

*As the owner, feedback changes future picks automatically, but only within the bounds the engine already has, and I can see how.*

- **M7.1** DM answers and digest responses affect the next runs automatically, only through the existing bounded per-source / per-genre feedback multipliers: same bounds as today, and no multiplier moves until its bucket has at least 8 responses.
- **M7.2** One viewer's influence is capped the same way the taste profile already caps a single user, so one enthusiastic clicker can't steer the server.
- **M7.3** A finished title marked **Not for me** stops counting as a positive seed for that viewer's taste. **Seen it** on a digest pick means the pick isn't counted as a miss in the watch rate (shown separately, M1.7).
- **M7.4** The console shows every active feedback multiplier, its value, and the responses behind it; the why page shows how feedback moved each pick (M1.4).
- **M7.5** The owner has one switch that turns feedback influence off (and back on) from the next run. Default: on. Responses keep being collected while it's off.
- **M7.6** Feedback on kids-labelled titles, if any arrives, is ignored for scoring.

### M8 Plex collection summaries

*As any viewer, opening a twosclub collection in Plex tells me why these titles are here, with nothing to install or join.*

- **M8.1** After each live run, the summary of each of the four twosclub collections (Movies, `· TV`, `· Anime`, `· Anime Movies`) is rewritten: one opening line, then one short line per current pick with its reason (names allowed).
- **M8.2** The opening line stays under ~300 characters so Plex clients don't truncate it.
- **M8.3** The engine is the only writer of these summaries. Kometa's static summaries are removed as a one-time change, approved by the owner before it's made, and the engine's summary is verified to survive a Kometa run.
- **M8.4** A failed summary update doesn't fail the run (G1).

## 5. Privacy and kids

**Names are allowed everywhere** (owner answer 8): the console, Plex summaries, the Discord digest and DMs. This **supersedes the handoff's tracked "privacy fix"** (counts of 3 or more in viewer-facing text); that item is closed, not part of this feature. The baseline friends already live with: Tautulli's Activity Feed posts "{user} has watched {title}" in the same channel the digest will use.

What still protects people:

- **Wrong identity links are the worst failure** (a DM about someone else's viewing). Mitigated by Seerr-entered or owner-made links only (M4), the "Not me" button on the first DM (M5.6), and no self-serve linking until it can prove Plex ownership (N4).
- DMs talk about the recipient's own finishes only.
- Digest responses are visible to others (owner answer 3) as **counts on the post** only. Who answered what is shown only in the owner console, never in Discord (owner decision 2026-11-30, M6.10, M6.11). DM answers are private between the viewer and the owner console.
- The console and viewer data are never internet-reachable; nothing about viewers goes to the LLM.

**Kids** (owner answers 9a, 9b): kids watch on their household main user's account, so the engine can't separate their viewing by account. The rule is title-based: titles labelled `maintainerr_keep_kids` are excluded from seeds (M3.6), never trigger a DM (M5.2), can't be pinned (M3.2), and feedback on them is ignored (M7.6).

**Accepted trade-off:** family titles that don't carry the kids label (for example a Pixar film) still count toward the parent's taste, can trigger a DM to the parent, and can appear in reasons under the parent's name. The owner's tool for this is an exclude-from-seeds rule (M3.1); a proper family lane is L2.

## 6. Open customer questions

None open. Resolved on 2026-11-30 (`owner-answers.md`, S-Q1 to S-Q5): first contact is the first real prompt (M5.6); a pin replaces the lowest-ranked pick in its lane (M3.2); the digest shows counts only, and responders' names appear only in the owner console (M6.10, M6.11); viewer names stay in reason text (owner answer 8 unchanged); posters vs answer controls is left to the technical lead against Discord's real limits (M6.6).

## 7. Change log

- 2026-11-30: First version, from `docs/product-brief.md` and the owner's binding answers in `owner-answers.md`. Changes from the brief: owner rules + preview in the MVP (numeric tuning to N1, after Feb 2027 outcome data); no run-now; digest moved into the MVP; DMs on any finished movie or season with a 2-per-week cap; feedback affects scoring automatically within existing bounds; names allowed in viewer-facing text (supersedes the handoff's privacy fix); kids handled by the `maintainerr_keep_kids` label because they share their parents' accounts.
- 2026-11-30: Open questions 1 and 2 resolved by the owner (first real prompt, no invitation; pin replaces the lowest pick). No acceptance criteria changed.
- 2026-11-30: M6 rewritten to pin down the digest format (owner concern: no wall of messages). One message per qualifying run, all later changes as edits, no other bot messages or pings in the channel; at most 8 picks, grouped by library, 3 lines per pick; answers from the post with a private confirmation; 14-day response window; mockups added. **Narrows owner answer 3:** the post shows counts, not names; names go to responders privately and to the console (pending owner confirmation, open question 1). Posters became "if they fit" (open question 2). Follow-on edits: M1.9 roll-ups, N6 answers privately, privacy section.
- 2026-11-30: Owner decided digest names: counts on the post, responder names in the owner console only (not in the private confirmation). M6.10, M6.11, the confirmation mockup and §5 updated; the digest-names question is closed.
- 2026-11-30: Owner confirmed viewer names stay in reason text (only responder names are console-only) and left posters vs answer controls to the technical lead (M6.6). No questions open.
- 2026-12-05: M5.1 (TV/anime part) and the show wording in M5.5 are amended by `docs/team/tv-feedback/spec.md`: shows are asked about once per person per show, a few episodes in ("How is it so far?"), instead of once per finished season; drops and season finishes become quiet signals. Movies and the rest of M5 are unchanged. The text above is left as it was.
- 2026-12-05: M6.1, M6.4, M6.5 and M6.7 are amended by `docs/team/resurface/spec.md` R5: the header counts new titles plus "N already on Plex"; the resurfaced title goes in a final "ALREADY ON PLEX" group, counts toward the 8, and shows Watch on Plex from the first post ("No longer on Plex" if it's deleted); a run that only resurfaces a title still posts its digest. The text above is left as it was.
