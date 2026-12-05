---
title: twosclub recommendations, next phase: product brief
status: draft for owner review (2026-11-30)
owner: lead PM (agent); technical design is a separate doc by the technical lead
inputs: smarthomeserver/docs/recommendation-engine-requirements.md, recommendation-engine-design.md, media.md; engine repo at 2026-11-29 (live run 1 + dry runs 2-10)
---

# twosclub recommendations, next phase: product brief

> **History (2026-12-04):** research input from 2026-11-30, superseded by `docs/team/console-feedback/spec.md` and the owner's answers. Not current; for the system as built see [architecture.md](architecture.md).

## 0. Recommendation in one paragraph

Build two things in parallel and defer the third. **(1) An owner console**, read-only first: every pick, why it was picked, how it links back to what people watched, and how it is doing. Tuning controls come second, with a preview of what a change would do before it touches Radarr/Sonarr. **(2) A Discord feedback pilot** for the people who are already on the twosclub Discord: a private DM after they finish a twosclub pick, with three buttons. Next to it, a zero-adoption channel inside Plex itself: the engine rewrites each twosclub collection's summary weekly with that week's picks and reasons. **(3) The viewer portal is deferred behind an adoption gate.** Most of what it promises ("the library laid out differently") can be delivered first as Plex rows that Kometa and the engine control, which every TV already shows.

Where I differ from the orchestrator's hypothesis:

- **Console first is right for build order, but feedback shouldn't wait behind it.** Picks resolve 60 days after import, so the first watch-rate numbers land in early February 2027 and the Steven Lu decision is due mid-March. Feedback is the only signal that arrives in days instead of months, and every week it isn't collecting is lost data. A console without feedback will spend its first two months showing "pending" in the outcome columns.
- **A post-watch prompt alone can't produce the "seen elsewhere" signal.** Someone who already saw *Planet of the Apes* at the cinema won't watch it on Plex, so they never get a post-watch prompt. Catching "seen it already" needs a prompt **before** watching: a weekly digest listing the picks. That's in the "Next" phase, because it's a public post and needs the owner's OK (Q2). The post-watch prompt still adds a different signal: "finished it, didn't like it", which completion can't tell apart from "loved it".
- **Tuning knobs without outcome data are a risk, not a feature.** For the first ~10 weeks the only thing to tune against is the owner's own reaction to the picks. So the MVP console explains and the Next console tunes, and every tuning change shows its effect on the picks before it is applied.

## 1. Problem statements and success

### 1.1 Observability: "a graph of how recommended content links to previous viewing behavior, how previous recommendations fold into current ones, and why we view things the way we do"

**Problem.** Everything the engine knows about a pick exists today: the template reason ("Because 8 people watched Project Hail Mary"), seven feature scores, its sources, the seed titles behind it, its lifecycle (added, imported, converted), the snapshot of inputs, and the taste profile. But it's spread across `engine.db`, a markdown report per run, and a CLI (`explain`, `replay`). Answering "why did we get *Breeder*?" or "is the LLM source worth it?" takes an SSH session and reading tables. There's also no view across time: whether a pick that got watched became a seed for later picks, and how the server's taste drifts week to week, isn't shown anywhere.

**Success looks like:**

| Measure | Target | Source |
|---|---|---|
| Owner can answer "why was X picked, and what came of it?" without a terminal | under 1 minute, for any pick ever made | console, engine.db |
| Every live pick has an explanation trail (reason, features, sources, seed titles with how many people finished each) | 100% of picks from the console's launch on (older picks: as far as the stored data allows) | engine.db |
| The watch-rate scoreboard the Steven Lu decision needs (overall, by source, new-release slot vs baseline 40.6%) is on one screen | available by the first resolved picks (early Feb 2027) | engine.db + baseline |
| Owner actually uses it | opened in at least 6 of the first 8 weeks after launch (self-reported is fine) | owner |

### 1.2 Control: "an admin interface to fine-tune the recommendations there rather than through code iteration"

**Problem.** Changing weights, caps, filters or lanes means editing `config.yaml` on nuc8-2 (or code), redeploying and waiting for Monday, with no preview of what the change would have picked. The things the owner most often wants are smaller than "change a weight": "never recommend this", "make sure this gets picked next week", "stop using this title as a seed" (for example a stand-up special, or a kids' film that only reflects the toddler's viewing).

**Success looks like:**

| Measure | Target |
|---|---|
| Tuning changes made through the console instead of code | all routine changes (weights, caps, filters, block/pin, seed exclusions) after launch; code changes only for new features |
| Every change is previewed (what would this week's picks become) before it's saved | 100% |
| Every change can be undone and is attributable (what, when, why) | 100%; each run records which settings it used |
| Runs broken by a console change | 0 (invalid settings are refused when saving, not discovered on Monday) |

### 1.3 Feedback: "a way for people to give feedback on recommendations, especially after they watch"

**Problem.** The engine's only outcome signal is "someone finished it within 60 days". It can't tell a finished-and-loved pick from a finished-and-hated one, and it can't tell "nobody wanted this" from "everybody already saw it in the cinema". Plex ratings don't help: the engine can read only the owner's ratings, not shared users'. The owner's instinct is right that most viewers will never open a portal. The feedback has to come to them.

**Success looks like:**

| Measure | Target (pilot, first 6 weeks) | Source |
|---|---|---|
| Viewers linked and opted in | ≥ 8 of the ~37 active viewers (or every active viewer who is on the Discord, if fewer) | feedback store |
| Response rate to post-watch prompts | ≥ 40% (it's one tap) | feedback store |
| Opt-out rate among those prompted | < 15% | feedback store |
| Prompts per person | ≤ 2 per week, never between 22:00 and 09:00 their time | bot logs |
| Finished-but-disliked share of converted picks | measured (unknown today; this is the new information) | feedback store |
| Seen-elsewhere share of picks (Next phase digest) | measured; feeds the `saturation` feature | feedback store |

Feedback is a **leading** indicator. The north-star metric stays the one the engine already tracks: the watch rate within 60 days of import, against the Steven Lu baseline of 40.6%.

### 1.4 Portal: "a place where I or viewers land to see content laid out in a way not limited by Plex's existing organization"

**Problem (as I read it).** Plex organizes by library and by a few built-in rows. The owner wants lenses Plex doesn't offer out of the box: "what friends finished this month", "hidden gems in the library", "because you liked X", cross-library views. Some of that is for the owner (a richer way to see the library), some for viewers (discovery).

**Success would look like** viewers who choose to land there on their own. That's the hardest thing to get, which is why this is deferred (§3).

## 2. Users and jobs to be done

| User | Where they actually are | Jobs | What they never want |
|---|---|---|---|
| **Owner/admin** (1, maybe a co-admin) | Desktop browser at home; phone; SSH. Already reads Tautulli and the weekly reports. Gets Kuma alerts on the "twosclub Admins" Discord webhook | See why each pick happened and what came of it; spot bad picks before they download; tune without code; decide on Steven Lu in March with evidence; keep disk churn under control | Another thing to babysit; anything that adds titles without him seeing a preview of the rules that chose them |
| **Active viewers** (~10-15 people who finish things most weeks; the top users are ~5-7% of plays each) | Plex app on a TV, sometimes phone. Some are on the twosclub Discord on their phone. Some use Seerr to request | Find something good tonight without scrolling; say "more like this" / "not this" without effort; feel the server knows them a bit | Being nagged; other people seeing what they watch |
| **Casual viewers** (~20+ people, watch occasionally) | Plex on a TV, Home screen only. Probably not on Discord, never open a link from the owner | Open Plex, see a row with something good, press play | Anything to sign up for, link or learn |
| **Kids and parents** (young kids in the owner's household; maybe in friends' households too) | Plex on the living-room TV, likely on a parent's account or a managed user; kids' titles are auto-protected by `maintainerr_keep_kids` | Parents: the kids' stuff keeps working and stays out of grown-up recommendations. Kids: Bluey, again | Kids' viewing turning grown-up picks into PAW Patrol (dry run 10 already ranked *PAW Patrol: The Movie* #8 in Movies, seeded by *Zootopia 2*); feedback DMs about Bluey episode 40 |

The important fact for the whole brief: **nearly every viewer's eyes are on a Plex client on a TV**, a minority are reachable on Discord, and only the owner reliably opens a browser.

## 3. Adoption analysis: Plex vs Discord vs portal

| Channel | Reach | Effort for the viewer | What it can carry | Feedback possible? | Cost/risk |
|---|---|---|---|---|---|
| **Plex itself** (rows, collection summaries, poster overlays, item summaries) | Everyone, on every client, today | None | Titles (rows), a collection summary text (shown on the collection's detail page on most clients, **not** on the Home row itself), poster overlays (Kometa already applies ribbon/resolution overlays: visible everywhere, including TV Home rows), item summaries (visible on the item's detail page, the most-seen text in Plex) | No usable path: shared users' ratings aren't readable by the owner, and there's no button we can add | Rows budget (~12 on Home, agreed 2026-11-29). Editing item summaries means overwriting metadata that Kometa/Plex also manage; must be reverted on rotation |
| **Discord** | Only viewers who are in the twosclub Discord (unknown share: Q1) | One tap on a button in a DM or reaction on a post | Short text, poster image, buttons, a link to Plex (`app.plex.tv` links open the Plex app on phones) | Yes, attributable to a person once their Discord account is linked to their Plex user | Needs a bot (a webhook can post but can't read who reacted or send DMs); identity mapping; fatigue; DMs feel personal, so tone matters |
| **Web portal** | Whoever chooses to go there. On TVs: practically nobody (no browser habit on a TV, Plex is the app). On phones: people who follow a link | High: a new URL, maybe a login, then still has to switch to Plex to play | Anything | Yes, if they log in (Plex OAuth would solve identity) | Public exposure + auth (the repo's rules make WAN exposure an owner decision); a whole UI to build and keep current; the owner is the only guaranteed user |

**Recommendation.**

1. **Plex is the discovery surface for everyone, now.** The portal's core promise, "content laid out in a way not limited by Plex's organization", is mostly achievable as extra rows that Kometa or the engine maintain ("Finished by 5+ friends this month", "Hidden gems already on the server", "New on twosclub this week"). That's a lens on the library delivered where people already look, at the cost of a slot in the row budget. The engine should also own the twosclub collections' summaries (weekly, with reasons) in the MVP, and try a "twosclub pick" poster overlay in Next.
2. **Discord is the feedback channel**, for the subset who are there. It's a pilot: measured by linked users and response rate, expandable to a weekly digest once the owner agrees to a channel post.
3. **The portal waits behind a gate.** Revisit when either (a) Discord digest links to a web page get clicked by ≥ 30% of linked viewers over 4 weeks, which shows the people we can reach will open a browser, or (b) the owner finds himself wanting library views in the console that aren't about recommendations. In case (b), the "portal" starts life as more pages of the owner console, with the same data and access model, and only later gets a viewer-facing door. Either way the console's data layer is the portal's backend, so nothing built now is thrown away.

## 4. Phased scope

Sizes assume agent work and the engine as it is today (SQLite `engine.db`, weekly run on nuc8-2, reports per run). Homelab constraints: nothing new should depend on the gaming desktop (the LLM sleeps); nuc8-1 has ~1.5 GB free, so new always-on pieces belong on nuc8-2 or wherever the technical lead finds headroom; nothing gets exposed to the internet without the owner's OK.

### MVP (about 3-5 days of agent work)

| # | Piece | Size |
|---|---|---|
| M1 | **Owner console, read-only**: picks by week and library with lifecycle status; per-pick "why" page; lineage graph; scoreboard; current taste profile | 2 days |
| M2 | **Discord post-watch feedback pilot**: owner-maintained identity map (seeded from Seerr where users have saved a Discord ID), opt-in, one DM after finishing a twosclub pick, three buttons, stored and shown in the console | 1.5-2 days |
| M3 | **Plex collection summary, weekly**: the engine writes each twosclub collection's summary with the current picks and aggregate reasons | ½ day |
| M4 | **Engine records lineage**: for each pick, the seed titles behind it with their weights and how many people finished each; each run records the settings it used. Prerequisite for M1's graph and for Next's tuning | ½ day |

### Next (after the pilot shows people answer; roughly weeks 3-8)

- **N1 Tuning controls** in the console: weights, lane caps (with a hard upper bound to protect disk), quality floors, block a title, pin a title for next run, exclude a title or genre from seeds. Every change shows a preview (replay the latest snapshot with the new settings: picks before vs after), is versioned, and takes effect at the next scheduled run.
- **N2 Weekly Discord digest** in a channel (needs Q2): this week's picks with poster, aggregate reason and a Plex link; reactions for "seen it already", "want to watch", "not for me". This is where "seen elsewhere" comes from.
- **N3 Feedback flows into scoring**, slowly: "seen elsewhere" calibrates the `saturation` feature; 👎 and 👍 join the existing per-source / per-genre multipliers (same bounds, same minimum sample of 8). Needs Q4.
- **N4 Self-serve linking** (a Discord command that links your Plex account) once the pilot works with a hand-made map.
- **N5 Time views** in the console: taste drift week over week, picks that became seeds of later picks, per-source watch rate over time.
- **N6 Plex experiments**: a "twosclub pick" poster overlay via Kometa; one extra lens row (e.g. "Finished by 5+ friends this month") within the row budget.

### Later (gated)

- **L1 Viewer portal**, only behind the gate in §3.
- **L2 Cohort lanes**: a kids/family lane fed by kids' viewing, so it stops leaking into grown-up lanes; maybe an anime crowd lane. Needs Q3's answer.
- **L3 Picks' reasons on item detail pages** (prefixing the item summary while the title is in the collection, reverted on rotation), if M3 shows people read summaries at all.
- **L4 Feedback on any finished title**, not just picks, if Q8 says so and the pilot's fatigue numbers allow.

### Non-goals (this phase)

- Per-person recommendation feeds. Output stays one household-aggregate set, as in the PRD.
- Replacing Plex Home or any Plex client; a TV app.
- Exposing the console or any viewer-identifying data to the internet.
- Any LLM in the feedback or console path (the desktop sleeps; the LLM stays a candidate source only).
- Changing Maintainerr rules, Seerr's request flow, Steven Lu's list or the Kometa row layout beyond what N6 explicitly proposes.
- Jellyfin, music, books.
- Discord prompts for anything other than twosclub picks (until L4).

## 5. User stories and acceptance criteria

### MVP

**M1.1 As the owner, I see this week's picks and every past pick in one place.**
- Lists every pick from `engine.db` with library, week, title, year, score, sources, reason, lifecycle status (added / imported / converted / not converted / failed download) and days since import.
- Filter by library and by status. Dry-run runs can be browsed but are visibly marked as dry runs.
- Loads in under 2 seconds with a year of data. Works on a phone screen.
- Doesn't need the gaming desktop to be awake.

**M1.2 As the owner, I open a pick and see why it was chosen.**
- Shows the reason text, the seven feature scores against their weights (so the biggest contributor is obvious), the sources, the seed titles behind it with each seed's weight and how many people finished it, and where it ranked among the runners-up of its run.
- For a pick made before M4, shows whatever the stored data allows and says what's missing instead of showing blanks.
- Matches `recommender explain` for the same title.

**M1.3 As the owner, I see a graph of how picks link to viewing.**
- Nodes: picks, seed titles, and viewers (by Plex username; this page is owner-only, Q5). Edges: viewer finished seed; seed led to pick; viewer finished pick.
- A converted pick that later became a seed of another pick shows that link ("previous recommendations fold into current ones").
- Readable at today's scale (≈7 picks/week, ≈25 seeds per lane) without becoming a hairball: default view is one pick or one week, with the option to widen.

**M1.4 As the owner, I see the scoreboard I need for the Steven Lu decision.**
- Watch rate within 60 days of import: overall, per library, per source, and the new-release slot vs the baseline (40.6%, measured the same way), with resolved-pick counts beside every rate and a "too few to read" marker under ~10 resolved.
- Shows "pending until <date>" for unresolved picks, so an empty scoreboard in December reads as expected, not broken.
- GB on disk for `recommended` + `recommended-past` (the design's disk alert threshold is 2.5 TB).

**M1.5 As the owner, the console is mine only.**
- Not reachable from the internet; reachable on the LAN (and over Tailscale if Q5 says so).
- Read-only in the MVP: it can't change engine settings, Radarr/Sonarr, Plex or Kometa.

**M2.1 As the owner, I control who is in the feedback pilot.**
- An identity map of Plex user ↔ Discord user that the owner can edit; pre-filled from Seerr where a user has saved a Discord ID in their Seerr notification settings, with each pre-filled row needing the owner's confirmation.
- Nobody gets a DM unless they're in the map **and** have opted in (the first DM is an invitation with Yes / No thanks; "No thanks" is remembered and never asked again).
- Managed/kid Plex users can't be mapped.

**M2.2 As a viewer, after I finish a twosclub pick I get one short DM and can answer in one tap.**
- Trigger: the engine's existing "finished" rule (movie ≥ 50%; show: half of season 1), for titles tagged `recommended` or `recommended-past`, for that viewer.
- Sent within a day of finishing, never between 22:00 and 09:00 (server time unless we know better), at most 2 per person per week, never twice for the same title.
- Message: title, poster, one line ("You finished *The Capture*, a twosclub pick. Worth it?") and three buttons: **Loved it** / **It was OK** / **Not for me**, plus a fourth small one **Had seen it before**. Plus "Stop these" (opt-out, takes effect immediately).
- No mention of other people's viewing in the DM.
- Answers stored with Plex user, title, answer and time; shown per pick in the console (counts, and names for the owner).

**M2.3 As a parent, prompts don't fire for the kids' viewing.**
- No prompt for titles with the `maintainerr_keep_kids` label or a kids/family age rating, whoever watched them.

**M2.4 As the owner, I know the pilot is working.**
- Console shows: linked, opted in, prompts sent, answered, opted out, by week.
- If the bot can't reach Discord, the weekly run is unaffected and the owner gets one alert on the existing admins webhook (not one per failed message).

**M3.1 As any viewer, opening a twosclub collection in Plex tells me why these titles are here.**
- Each library's twosclub collection summary is rewritten after each live run: one opening line, then one short line per current pick ("*Planet of the Apes* (1968): because people who loved *Project Hail Mary* here finished it").
- Reasons in public text never identify a person: counts below 3 become "people here" wording, never "someone watched X" (today's template does say "someone watched" when only one person did).
- Fits what Plex clients show without truncating the first line (keep it under ~300 characters before the per-pick lines).
- If Plex refuses the update, the run still succeeds and the report says so. Kometa's static summary in the collection files is removed or left blank so the two don't fight (one-time change, owner-approved).

**M4.1 As the owner, every new pick's lineage and the settings that produced it are saved.**
- For each pick: seed titles with weights and finisher counts, and the run's settings (or a version of them) stored with the run.
- `replay` of a run reproduces the same picks using the recorded settings.

### Next

**N1.1 As the owner, I change a setting and see what it would do before saving.**
- Editable: feature weights, lane caps (capped at a ceiling the owner sets once, default 2× today's caps), quality floors, diversity strength, blocked titles, pinned titles (pick next run if they pass hard filters), titles/genres excluded from seeds.
- Preview: replays the latest snapshot with the change and shows each library's picks before → after, plus runners-up that moved.
- Saving records who, when and a free-text "why"; any earlier version can be restored in one action.
- Invalid values (unknown root folder, caps over the ceiling, weights that don't parse) are refused at save time.
- Changes apply at the next scheduled run. No "add now" button in Next (Q6).

**N2.1 As a viewer on the Discord, I see the week's picks and can say I've already seen one.**
- One post per week after the live run, in the channel the owner chooses: poster, title, aggregate reason, Plex link, per pick.
- Reactions "seen it already", "want to watch", "not for me", attributed to linked users (unlinked reactions are counted but anonymous).
- No viewer names in the post.

**N3.1 As the owner, feedback changes picks only in ways I can see and bound.**
- Feedback-based multipliers stay within the existing [0.7, 1.3] clamp and need ≥ 8 answers per bucket.
- The console shows each active multiplier and the feedback behind it; a single toggle turns feedback influence off.

**N5.1 As the owner, I see how taste and picks change over time.**
- Week-over-week genre, language and decade shares; seed list changes; picks that became seeds; per-source watch rate trend.

## 6. Risks

| Risk | Why it matters here | Mitigation / requirement |
|---|---|---|
| **Privacy between friends** | 57 friends and family share one server. Who watched what is socially sensitive, especially in a small community where "someone watched *X*" can identify one person | Viewer-facing text (Plex summaries, Discord posts) uses counts only, with a minimum of 3 before a number is shown; DMs talk only about the recipient's own viewing; names appear only in the owner console, which isn't internet-reachable. Note: Tautulli is already public at `twosclub.whatasave.space`. Whether its guest view exposes per-user history is worth a separate check; it sets the baseline friends already live with |
| **Discord ↔ Plex identity mapping** | A wrong mapping DMs one friend about another friend's viewing, which is the worst failure in this brief | Owner-confirmed map only in the MVP; Seerr data only pre-fills; opt-in invitation names the Plex account it's linked to so the recipient can say "that's not me"; self-serve linking (N4) must prove Plex account ownership |
| **Notification fatigue** | One annoying week and people mute the bot for good | ≤ 2 DMs/person/week, quiet hours, picks only, one-tap opt-out, no reminders for unanswered prompts; track opt-out rate weekly and stop the pilot if > 15% |
| **Kids accounts and kids' viewing** | Kids' viewing on a parent account skews the household profile toward family animation and would generate DMs about kids' titles | M2.3 suppresses prompts on kids' titles; managed users can't be mapped; seed exclusion of kids' titles is available in N1; a proper family lane is L2 (needs Q3) |
| **Low Discord reach** | If only 3-4 viewers are on the Discord, the feedback is anecdote | That's why M3 (Plex summary) ships in the MVP and why the portal is gated: we measure reach first. Results from a small pilot are shown with their counts, never as rates alone |
| **Tuning to one person's taste** | The owner is the only console user and outcomes lag 60 days; it's easy to tune toward "what I'd watch" | Preview shows the change, not a verdict; scoreboard sits next to the settings; changes logged with a reason so a March review can see what moved what |
| **Engine reliability** | The weekly run is live and adds real titles | New pieces must not be able to fail the weekly run or corrupt `engine.db`; console read-only in MVP; settings validated on save |
| **Homelab resources** | nuc8-1 is tight on memory; the desktop sleeps | Always-on pieces are small and avoid nuc8-1 where possible; no LLM in these paths; nothing new exposed to WAN |
| **Plex summary overwritten / fights with Kometa** | Kometa re-applies collection settings twice a day | One owner of the summary field (the engine), with Kometa's static summary removed, verified after a Kometa run |

## 7. Customer questions

At most eight, each one changes the product. My default applies if you don't care.

1. **How many of the ~37 active viewers are actually in the twosclub Discord, and is there a general channel they read?**
   *Why:* decides whether Discord feedback is a real signal or a pilot of three people, and how fast the portal gate can be judged. *Default:* assume a minority; run the DM pilot with whoever is there, and rely on Plex (M3) for everyone else.

2. **Is it OK to post a weekly picks digest in a shared Discord channel, where people's "seen it / want it / not for me" reactions are visible to each other?**
   *Why:* the "seen elsewhere" signal needs a prompt before watching, and a channel post is the only cheap way. Reactions there are public. *Default:* yes to the digest with no viewer names in the post; reactions are public but low-stakes; post-watch prompts stay private DMs.

3. **Where do the kids watch: your account, a managed user per kid, or a shared "family" profile? Same question for friends with kids, if you know.**
   *Why:* decides whether we can separate kids' viewing (per-account) or have to guess from titles, and whether a family lane (L2) is worth building. *Default:* treat kids' titles by label/rating: no prompts, and offer "exclude from seeds" in tuning. No family lane yet.

4. **Should viewer feedback change future picks automatically, or only show in the console until you decide?**
   *Why:* automatic influence from a handful of friends can steer the whole server; console-only means you do the steering. *Default:* console-only for the first 8 weeks of feedback, then on, within the same bounded multipliers the engine already uses for watch-rate feedback, with an off switch.

5. **Who uses the console, and from where: only you on the LAN, also over Tailscale from your phone, and does anyone else (a co-admin or partner) get in?**
   *Why:* sets the access model, and whether viewer names can appear on the graph (fine for you alone, a privacy question for anyone else). *Default:* only you, LAN + Tailscale, names shown.

6. **Should the console ever be able to add titles right away (a "pick this now" or "run now" button), or should changes always wait for Monday's run?**
   *Why:* an immediate add means disk spend and downloads triggered from a web page, which changes how careful the console must be. *Default:* no immediate adds; you can pin a title for next Monday and preview anytime.

7. **Is the portal mainly for you (a better way to see your own library) or for viewers? Would "extra Plex rows the engine maintains" cover most of what you pictured?**
   *Why:* if it's for you, it folds into the console and starts soon; if it's for viewers, it waits behind the adoption gate and Plex rows come first. *Default:* viewer-facing portal deferred; one or two extra Plex lens rows in Next; owner library views grow inside the console.

8. **Should the post-watch prompt cover only twosclub picks, or anything people finish on the server?**
   *Why:* everything gives far more taste data but means far more DMs and a different product (a rating bot, not a picks follow-up). *Default:* picks only; revisit after 6 weeks of fatigue data.
