---
feature: post-watch feedback timing for TV and anime shows
status: draft, owner direction approved 2026-12-05; 3 open owner questions (§6)
owner of this file: product agent
amends: docs/team/console-feedback/spec.md M5.1 (TV/anime part only), M5.5 (line wording for shows); adds inputs to M7
background inputs: docs/team/console-feedback/spec.md (§M5, §M7, §5), docs/team/console-feedback/plan.md §2.5 (how answers feed scoring)
---

# Spec: when post-watch DMs are sent for TV and anime shows

## 1. Problem

Today a show only counts when a viewer finishes a season's final episode (or the last aired one), and the DM is one per person per season (console-feedback M5.1). The owner agreed this has three problems:

1. **Viewers who drop a show are never asked.** "Tried it, didn't stick" is the most useful negative signal, and the current rule loses all of it.
2. **Feedback arrives weeks late.** A 10-episode season watched weekly is a 2-3 month wait for one answer.
3. **Long shows get one DM per season**, which spends the 2-per-week budget (M5.3) on shows we already know the viewer likes.

Owner direction (2026-12-05): ask early, once per show, and learn quietly from drops and season finishes without sending more DMs.

### Success measures

| # | Measure | Target | When |
|---|---|---|---|
| T-S1 | Prompts per person per show | Never more than 1 | Always |
| T-S2 | Time from a viewer's first watched episode of a show to its DM | Median under 14 days (today: weeks to months) | First 6 weeks after launch |
| T-S3 | Response rate on show prompts (answered / delivered), same as console-feedback S2 | ≥ 40%, and not more than 5 points below the movie prompts' rate | First 6 weeks |
| T-S4 | Stop rate (console-feedback S3) | Stays < 15% | Weekly, first 6 weeks |
| T-S5 | Quiet signals recorded | Abandoned and finished-a-season counts visible per week in the console (new information, no target) | Weekly |
| T-S6 | Limit violations (console-feedback S4: 2 per 7 days, quiet hours, kids) | 0 | Always |

## 2. Users

| User | Where they are | What changes for them |
|---|---|---|
| **Linked viewers** (Discord on a phone, Plex on a TV) | Get the DM a few episodes into a show instead of after a season's finale; at most one per show | Earlier, fewer DMs per show; the question is "how is it so far?" |
| **Every Plex account** (~57, most casual, Plex on a TV only) | Nothing visible | Their drops and season finishes can quietly inform the weekly picks (see open question 1) |
| **Owner** (browser, phone over Tailscale) | Owner console | Sees the new quiet signals next to the DM answers and how much they count |
| **Kids** (on a parent's account) | Living-room TV | Nothing; kids-labelled shows stay out entirely |

## 3. Scope

### In

- New trigger for show prompts (TF1), once per person per show (TF2).
- Quiet "abandoned" negative (TF3) and quiet "finished a season" positive (TF4), with no DM.
- How the quiet signals may feed scoring, relative to explicit answers (TF5).
- New DM line for shows (TF6).
- Switch-over from the per-season rule without re-asking anyone (TF7).
- Console visibility of the quiet signals (TF8).

### Unchanged (from console-feedback, still binding)

Movies (M5.1a), kids exclusion (M5.2), limits and quiet hours (M5.3), 24-hour timeliness (M5.4), poster / pick suffix / buttons (M5.5, except the line wording in TF6 and open question 2), first DM and **Not me** (M5.6), Stop (M5.7), answers and the 7-day change window (M5.8), undeliverable (M5.9), no backfill of DMs, M7's bounds, per-viewer cap and owner switch.

### Non-goals

- **Re-asking on a later season** (for example "S2 is out, still liking it?"). One prompt per person per show, ever. Future idea, see Deferred.
- A DM to viewers who dropped a show ("why did you stop?"). Drops are recorded quietly only.
- Abandoned signals for movies (a movie stopped part-way). Movies keep M5.1a.
- Per-episode or per-season ratings, free text, reminders.
- Backfilling quiet signals from history before this change goes live (except TF7.3).
- Showing anyone's drops or quiet signals in Discord, the digest, Plex summaries or pick reasons.

### Deferred (future ideas)

- **D1 Re-ask on a new season** for viewers who answered Loved it / It's OK, once the season is finished, if response data shows people would welcome it.
- **D2 Abandoned for movies** (stopped before 50% and never resumed).
- **D3 Re-eligibility after a limit drop**: a show prompt dropped by M5.3 could become eligible again on the viewer's next episode. Today's rule (dropped, not queued) stays for now.

## 4. User stories and acceptance criteria

### TF1 When a show is asked about

*As a linked viewer, I'm asked about a show once I've given it a fair try, not weeks after the finale.*

- **TF1.1 Definitions.** For one viewer (Plex account) and one show:
  - an **episode counts** when Tautulli marks it watched (the same "has watched" threshold as movies and as today); live TV and specials (season 0) don't count; the same episode watched twice counts once;
  - the **starting season** is the season of the first counted episode of the show for that viewer;
  - the **episode count** is the number of distinct counted episodes of the show, in any regular season, from the first one on.
- **TF1.2 Threshold.** The threshold is 3 episodes, or 2 if the starting season has 6 or fewer episodes. If the starting season is still airing and fewer episodes have aired than the threshold, the threshold is the number aired, but never fewer than 2. The threshold is fixed by the starting season; it never changes because the viewer moves to another season.
- **TF1.3 Trigger.** A linked viewer who hasn't stopped DMs becomes eligible for a show prompt when their episode count reaches the threshold. Any show on the server counts, not only twosclub picks.
- **TF1.4 Starting mid-series.** A viewer whose first counted episode is in season 3 has season 3 as their starting season and is asked after 3 episodes of it (or 2, per TF1.2). A viewer who watches S1E1, then skips to S2E1 and S2E2, has an episode count of 3 and is asked.
- **TF1.5 Earlier viewing.** Episodes watched before this change goes live count toward the episode count and set the starting season, but a prompt is only sent when the threshold is reached after go-live (no backfill). A viewer already past the threshold at go-live is never asked about that show; their later season finishes still record TF4.
- **TF1.6 Timeliness.** The prompt is sent within 24 hours of the episode that reached the threshold, unless held by quiet hours (M5.3). When more prompts (movies and shows) are eligible than the 2-per-7-days allows, twosclub picks go first, then the most recent; the rest are dropped, not queued, and a dropped show prompt counts as that show's one prompt (TF2).
- **TF1.7 Not a season finish any more.** Finishing a season no longer sends a DM (it records TF4 instead).

Recommended definition and the alternative: TF1.1 counts **distinct watched episodes** rather than **reaching episode number N**. Counting reaching episode N would prompt a viewer immediately on S2E5 if that's where they started (for example resuming a show after a break, or catching up from a friend's house), and would never prompt a viewer who watches out of order. Counting distinct episodes asks everyone after the same amount of actual viewing. The cost: a viewer resuming a show they half-watched elsewhere is asked "how is it so far?" after 3 episodes here, which reads fine.

### TF2 Once per show

- **TF2.1** At most one show prompt per person per show, ever, across all seasons, including prompts that were dropped by the limits or were undeliverable.
- **TF2.2** A show prompt doesn't use up anything for other viewers: each person in a household with their own Plex account is judged on their own viewing.
- **TF2.3** The answer can be changed for 7 days, then the buttons expire (M5.8, unchanged).

### TF3 Quiet "abandoned" signal (no DM)

*As the owner, a viewer who tries a show and drops it tells the engine something, without anyone being messaged.*

- **TF3.1 When.** A show is recorded as **abandoned** for a viewer when their episode count is at least 1 and below the threshold (TF1.2), and they've watched no episode of that show for 21 days since their last counted one.
- **TF3.2 Not abandoned if caught up or gone.** It isn't recorded if the viewer has watched every aired episode of their starting season (they're waiting, not dropping), or if the show left the server during those 21 days.
- **TF3.3 No DM, ever,** for an abandoned show. It doesn't count toward the 2-per-7-days limit.
- **TF3.4 Coming back.** If the viewer later reaches the threshold, the abandoned signal is withdrawn and TF1.3 applies as normal (see open question 3).
- **TF3.5 From go-live only.** A show can only become abandoned if the viewer watched at least one episode of it after go-live.
- **TF3.6 Recorded within a day** of the 21 days passing, with viewer, show, episode count, threshold and date of the last episode.

### TF4 Quiet "finished a season" signal (no DM)

- **TF4.1** When a viewer finishes a season (its final episode, or its last aired one if still airing; the same test as today's M5.1b) it's recorded as **finished a season**, for every season, with no DM and no effect on limits.
- **TF4.2** For scoring, finishing seasons counts **once per person per show**, however many seasons they finish, so long-running shows don't outweigh everything else.

### TF5 How quiet signals may feed scoring

*Consistent with console-feedback M7 and its plan §2.5 (decision D2 (a)): DM answers feed the bounded per-source / per-genre multipliers with weight 0.5 (Loved = 1, OK = 0.5, Not for me = 0); a DM on a non-pick title feeds its genre bucket only; "Not for me" also removes that viewer's engagement with the title from their taste (M7.3). Those multipliers are being built (T35); these rules apply when they land.*

- **TF5.1 Weaker than an explicit answer.** A quiet signal counts at most **half** the weight of a DM answer (so 0.25 against today's 0.5). Abandoned counts like a "Not for me" (value 0); finished a season counts like "Loved it" (value 1).
- **TF5.2 Genre only.** Quiet signals feed genre buckets only, for picks and non-picks alike. A pick's outcome for its source is already its 60-day conversion; a quiet signal must not count it twice.
- **TF5.3 Can't move a multiplier on their own.** The "at least 8 responses" minimum (M7.1) counts explicit answers and conversions only; quiet signals add weight to a bucket that has already passed it.
- **TF5.4 No seed removal.** Abandoned does **not** remove the viewer's engagement from their taste the way "Not for me" does (M7.3). (The taste profile already weighs a show by the share of aired episodes watched, so a 2-episode drop is a small positive at most.)
- **TF5.5 The explicit answer wins.** If a viewer has a DM answer for a show, their quiet signals for that show are ignored for scoring (for example a "Not for me" answer followed by finishing the season counts as "Not for me" only).
- **TF5.6 Same limits as everything else.** Quiet signals are subject to the per-viewer cap (M7.2), the owner's feedback switch (M7.5: collected while off, no influence) and the kids rule (M7.6).
- **TF5.7 Recorded per run** like other feedback, so a replay of a run gives the same picks.

### TF6 DM wording for shows

- **TF6.1** The line for a show reads: "You've started *The Capture* on twosclub. How is it so far?", with " (a twosclub Collection pick)" added for picks (as today). No season number.
- **TF6.2** The question shifts from "how was it" (a finished thing) to "how is it so far" (a show in progress). The movie line is unchanged: "You finished *X* on twosclub. How was it?"
- **TF6.3** Buttons for show prompts: **Loving it**, **It's OK**, **Not for me**, **Stop these**, with the same three meanings and scoring as Loved it / It was OK / Not for me (open question 2). Movie buttons are unchanged.
- **TF6.4** First DM (M5.6) and the ask hint keep their current text and placement.

### TF7 Switching over from the per-season rule

- **TF7.1** A person who got (or was sent, including undeliverable or dropped) a prompt for any season of a show under the old rule is never prompted about that show again.
- **TF7.2** Season-finish prompts already due at go-live but not yet sent are still sent within their 24 hours (old wording), and count as that show's one prompt.
- **TF7.3** Season finishes recorded since DMs launched count as finished-a-season signals (TF4); no other history is turned into quiet signals.

### TF8 Owner console

- **TF8.1** The feedback health page (M1.9) shows, per week: show prompts sent, answered, dropped by limits; abandoned signals; finished-a-season signals; and the median time from first episode to prompt (T-S2).
- **TF8.2** The per-viewer and per-title views list quiet signals separately from DM answers, labelled as quiet (not answers), with the date.
- **TF8.3** The multipliers page and the why page (M7.4, M1.4) show how much of a bucket's weight came from quiet signals.

## 5. Privacy and kids

- **Quiet signals are owner-only.** Abandoned and finished-a-season signals appear only in the owner console. They never appear in Discord (DMs, digest, #ask-log), Plex summaries, or pick reason text, even though names are otherwise allowed there (console-feedback §5). "Your friend dropped this after 2 episodes" is a judgment about a person, which is different from the existing "{user} has watched {title}".
- **DMs stay about the recipient's own viewing** (unchanged). A show prompt is triggered only by that person's own Plex account.
- **Shared accounts:** as today, a household sharing one Plex account looks like one viewer; their combined viewing triggers one prompt and one set of quiet signals. Accepted (same trade-off as console-feedback §5).
- **Nothing goes to the LLM**, and nothing is internet-reachable (unchanged).
- **Kids:** shows labelled `maintainerr_keep_kids` never trigger a DM (M5.2), and their abandoned or finished-a-season signals are ignored for scoring (M7.6). If a show gets the label later, its existing quiet signals stop counting from the next run. Family shows without the label behave like any other show (the existing accepted trade-off).

## 6. Open customer questions

1. **Whose viewing feeds the quiet signals?** Only linked viewers (the people who can get DMs), or every Plex account, including unlinked viewers and people who pressed Stop?
   *Why it matters:* everyone is roughly 3x the signal (12 linked of ~29 active), and the engine already reads everyone's viewing for the taste profile. But Stop could be read as "leave me out of feedback", not only "no DMs".
   *Default:* every account. Stop means no DMs; viewing already informs picks for everyone, and quiet signals are owner-only.
2. **Present-tense buttons for shows?** "Loving it / It's OK / Not for me" instead of "Loved it / It was OK / Not for me".
   *Why it matters:* "How is it so far?" followed by "Loved it" reads as if the show is over. Your brief said buttons stay the same, so I'm flagging the change rather than just making it.
   *Default:* present tense for shows, past tense kept for movies.
3. **A viewer who drops a show and comes back later:** ask them when they reach the threshold, or not?
   *Why it matters:* a comeback is a real change of mind worth asking about, but they may have been recorded as abandoned for weeks.
   *Default:* ask (TF3.4); the abandoned signal is withdrawn.

## 7. Change log

- 2026-12-05: First version, from the owner-approved direction of 2026-12-05. Amends console-feedback M5.1 (TV/anime: prompt after episode 3, or 2 for short seasons, of the starting season, once per person per show) and M5.5 (show wording "How is it so far?"); adds quiet abandoned (21 days) and finished-a-season signals, at most half an answer's weight and genre-only (TF5); old per-season prompts are never repeated. 3 open questions.
