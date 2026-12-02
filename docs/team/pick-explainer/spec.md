---
feature: pick-explainer (plain-language "what is it and why was it picked" on the console)
status: plan approved (2026-12-01); spec updated to the owner's plan decisions. No open questions
owner of this file: product agent
inputs: owner request and answers 2026-12-01 (below); docs/team/console-feedback/spec.md (M1.3-M1.6, G1, G2, section 5) and plan.md (section 2.3, ConsoleSecrets); src/recommender/explain.py (the facts); src/recommender/llm.py and config.py (how the engine calls LiteLLM today); smarthomeserver docs/recommendation-engine-design.md (O11, section 4, risks)
---

# Spec: pick-explainer

## 1. Problem

The owner's words (2026-12-01): "a natural language understanding of what the films [are], why the recommendations and how they're similar or why they were picked related to their lineage or unrelated to their lineage. In case it's trying to create diversity [...] use either the local llm, one of the lighter weight models through lite llm [...] on the console so that as I'm clicking through, alongside the objective scoring there is some sort of explanation as well, to understand what the movie is and why it's been picked."

Today the why page (console-feedback M1.4) is complete but raw. It shows a one-line template reason ("Because 8 people finished Project Hail Mary"), a feature table, seeds with weights and names, sources, slot, rank and diversity penalty. To understand a pick the owner has to (a) already know or look up what the title is, and (b) read numbers and put the story together himself. That's hardest for exactly the picks he asked about: the ones that **didn't** come from what people watched. A new-release slot, a title chosen for variety over a higher-scored one, an LLM nomination, a discover or trending find, an owner pin. For those the template reason says little or nothing.

What the owner gets, on each pick's why page above the scores:

1. **What it is**: TMDB's description, plus a short **About the film** written by the model from its general knowledge (director, reputation, tone), clearly labelled as the model's description.
2. **Why it was picked**: a short plain-language paragraph written **only from the recorded facts**. It says how the pick relates to the seed titles behind it and who here finished them, or why it was picked without any, with the facts it used shown right beside it.

### What this feature is not allowed to become

An LLM that makes up plausible reasons. The engine's reasons are exact today (design O11: "template reasons are free and exact"). An explanation of *why* that sounds confident and is wrong is worse than none: it would teach the owner wrong things about his engine just before the March Steven Lu decision. So grounding of the why part (section 4, E2) is the core requirement, not a polish item. The About part is allowed to be the model's own knowledge because it's about the film, not the engine. It's always labelled as such and kept apart from the why.

### Success measures

The engine's north star (watch rate within 60 days) and the feedback response rates don't move because of this feature; it changes what the owner understands, not what gets picked. Measures:

| # | Measure | Target | When |
|---|---|---|---|
| X1 | Live picks with a generated explanation ready when the owner opens them | ≥ 95% of each live run's picks within 2 hours of the run, in weeks when `home-ai` answers; 100% show at least the facts | Every live run from launch |
| X2 | Why parts shown that state something not in the facts (grounding failures) | 0 that pass the automatic checks (E2.8); owner-flagged "wrong" ≤ 1 in 10 why parts read | First 4 weeks, then ongoing |
| X2b | About parts the owner flags as wrong | Measured (new information); above 1 in 5, the owner decides whether to turn the About part off (E1.8) | First 4 weeks |
| X3 | Why-page speed | Unchanged: under 2 s (console-feedback M1.3), whatever state the models are in | Always |
| X4 | Weekly runs delayed or broken by this feature | 0 (G1) | Always |
| X5 | Generation load | Within E7's daily limit | Always |
| X6 | Owner finds it useful | Owner reads the explanation on most picks he opens and keeps it on after 4 weeks (self-reported is fine); S7 ("why was X picked" in under 1 minute) still holds | 4 weeks after launch |

## 2. Users

| User | Where they are | What they need | What they never want |
|---|---|---|---|
| **Owner** (the only user) | Console in a desktop browser on the LAN; phone over Tailscale (small screen, maybe away from home while the desktop sleeps) | Click through a week's picks and, for each, understand in 20 seconds what it is and why it's there, with the numbers still beside it to check | Confident "why" text that's wrong; a page that hangs waiting for a sleeping desktop; a friend named against a title they never watched |
| **Viewers** (~57 accounts) | Plex on a TV; some on Discord | Nothing in this feature. They see the template reasons in the digest and Plex summaries as today | n/a |

## 3. Scope

### In

| # | Piece |
|---|---|
| P1 | **"What it is" from TMDB** on the why page: TMDB's overview (plus year, genres, runtime or seasons, original language), shown verbatim and labelled as from TMDB. No LLM involved |
| P2 | **"About the film"**: 2-3 sentences by the model from its general knowledge, labelled as the model's description, separate from TMDB's text and from the why |
| P3 | **"Why it was picked"**: a short generated explanation from the pick's recorded facts, covering the lineage case (how it relates to its seed titles and who finished them) and every non-lineage case (new-release slot, diversity, LLM nomination, discover, trending, anticipated sequel, owner pin) |
| P4 | **The facts beside the text**: what the why part was written from, visible next to it, plus a label saying which model wrote it and when |
| P5 | **Grounding checks** on the why part before it's shown; failing text is withheld, never shown with a warning |
| P6 | **One model, then the facts**: the explainer calls LiteLLM's `home-ai` model. LiteLLM's own routing decides the provider (the desktop, or a cloud model when needed). If `home-ai` gives no answer, the page shows the facts alone. The page never waits for it |
| P7 | **Pre-generation** for each live run's picks right after the run, plus on-demand generation (on opening) for any other pick |
| P8 | **Owner controls**: "Flag as wrong" (with optional note) and "Rewrite" |
| P9 | **Previous / next pick** on the why page, within the same run and library order, so the owner can "click through" a week without going back to the list |

### Non-goals (explicit)

- Any change to how picks are made. The explanation is read-only and never feeds scoring, rules, feedback or the template `reason`.
- Viewer-facing explanations (owner decision Q5): the Discord digest, DMs, Plex collection summaries and the planned `/twosclub why` (console-feedback N6) keep the template reasons.
- A chat or "ask about this pick" box. Free-form questions can't be grounded the same way.
- The model's general knowledge in the **why** part. It's allowed only in the labelled About part (owner decision Q6).
- A fallback chain of the console's own (local model, then a separate light model). LiteLLM's routing behind `home-ai` does that (owner decision Q1).
- Explanations of runners-up and dropped titles ("why wasn't X picked"). The why page keeps showing their facts.
- Sending feedback answers (and who gave them), owner rule notes (free text) or Plex/Discord IDs to any model. This isn't for privacy (viewer names do go to the model, section 5). Feedback and outcomes aren't part of why a pick was made, and free-text notes can't be checked against the records.
- Internet exposure of the console (unchanged).

### Deferred

- **D1** A one-line gist on the picks list, and explanation snippets on the lineage graph's pick nodes (owner decision Q4).
- **D2** "Why not X" explanations for runners-up and dropped candidates.
- **D3** Viewer-facing use, to be reconsidered only after the owner has read a few weeks of explanations and the flag rate is low (Q5).
- **D4** A weekly "this week's picks in a paragraph" summary for the owner's run report.

## 4. User stories and acceptance criteria

General, carried over from console-feedback:

- **G1** Nothing in this feature can fail, delay or change the weekly run or corrupt `engine.db`. Pre-generation happens after a run's picks are added; if it fails, the run is still a success and the run report says how many explanations weren't written.
- **G2** Nothing depends on the gaming desktop being awake. With `home-ai` giving no answer, every why page still loads fully with the TMDB description and the facts.

### E1 What it is

*As the owner, opening a pick tells me what the title is before I read any numbers.*

- **E1.1** The why page shows, at the top, the title's TMDB overview, year, genres, runtime (movies) or season count (shows), and original language, labelled "From TMDB".
- **E1.2** The overview is TMDB's text verbatim, not an LLM rewrite or summary.
- **E1.3** If no overview is available yet, the section says so ("No TMDB description stored for this title") and the page doesn't wait to fetch one. The rest of the page is unaffected.
- **E1.4 About the film.** Under TMDB's text, a separate part of at most about 60 words, written by the model from its general knowledge of the film: for example director or creator, reputation, tone, what it's known for. It's labelled "About the film: the model's own description, not checked against the records".
- **E1.5 Stays about the film.** The About part names no viewer and says nothing about the server, the engine, or why the title was picked (no seeds, sources, slots, scores or rules). The tester can check this against the facts: no viewer name from the facts, no source or slot wording. Text that breaks this is withheld, and the TMDB part still shows.
- **E1.6 When the model doesn't know the film.** For a title the model doesn't recognise (likely for some lesser-known picks), the About part says so briefly ("The model has no description of this title") rather than describing a different film. It's not padded from TMDB's overview.
- **E1.7** The About part is written and stored together with the why part (E5), has the same label rules (E3.1), and can be flagged or rewritten (E6).
- **E1.8** The owner can turn the About part off (and back on) without a code change. Off means it isn't generated or shown; the TMDB part and the why part are unaffected.

### E2 Grounded "why it was picked"

*As the owner, the "why" paragraph only says things the engine actually recorded, so I can trust it.*

- **E2.1 Inputs.** The why part is written only from: the pick's facts as the why page shows them (explain's dict: run and its kind, lane, sources, feature values and weights, rank and run size, pick order, slot, diversity penalty, seeds with weights and the viewers who finished or engaged with each, by the friendly names the console shows (owner decision Q2), owner-rule effects by rule type and date, feedback multipliers, recorded gaps), the LLM's nomination note if the pick came from the LLM and the note was recorded, and TMDB details (overview, genres, year) of the pick and of its top seeds (at most 3). Nothing else: no feedback answers, no lifecycle or outcome, no free-text rule notes, and nothing from the model's general knowledge or the About part.
- **E2.2 What it covers, in this order.** (a) The main reason it was picked, in one sentence. (b) Lineage: which seed titles led to it, how strongly, who here finished them (by name, e.g. "Sam, Priya and 4 others finished *Knives Out*"), and what it shares with them **as far as the facts show** (shared genres, TMDB listing it as recommended from that seed, overlap visible in the overviews). Or, if no seed led to it, a plain statement that it wasn't picked because of anything people here watched, then the actual reason. (c) Anything about selection the owner wouldn't guess from the score: chosen for variety over higher-ranked titles, took the new-release slot, pinned, admitted as an anticipated sequel. (d) Any recorded gap that limits the explanation ("seed weights weren't recorded for this run").
- **E2.3 Every non-lineage case is named.** For each of these, the explanation says it explicitly and doesn't invent a lineage: new-release slot; diversity (its pick order is ahead of higher-ranked titles, or a non-zero diversity penalty); LLM nomination (with the nomination note shown as the LLM's own claim, e.g. "the LLM's note said: ..."); discover ("highly rated in a favourite genre"); trending; anticipated sequel; owner pin ("pinned by owner rule, 2 Dec"). A pick with several sources mentions each.
- **E2.4 Honest verbs.** The engine knows "finished" and "engaged" (started, or requested in Seerr), not "loved", "liked" or "enjoyed". The text uses "finished" only for viewers recorded as finished, never says "watched" for engaged-only viewers, and has no sentiment words about viewers. A named viewer is named only against the seed they're recorded for, with the verb that matches their record for that seed. Naming a friend against a title they never watched is the worst grounding failure in this feature.
- **E2.5 Similarity is never stronger than the evidence.** TMDB "recommended from" links are collaborative ("people who liked X also liked Y"), not a statement that the titles are alike. When the only link is TMDB's recommendation and the details share nothing visible, the text says it was "recommended from X on TMDB" and doesn't claim a thematic resemblance.
- **E2.6 Plain words.** Feature and slot names appear in plain language, consistent with the console's labels (no raw keys like `seed_affinity` or `mmr`). Numbers appear only if they're in the facts (rounded is fine: "ranked 9th of 41").
- **E2.7 Consistent with the table.** The main reason named in the text matches the facts: if it names a biggest scoring factor, that's the top row of the feature table; the rank, pick order, slot and seeds it mentions are the recorded ones.
- **E2.8 Automatic checks before showing.** The why part is shown only if it passes these checks, which the tester can run against fixtures: every title it names is the pick, one of its seeds, a runner-up or another title present in the facts; every number it states appears in the facts (within rounding); every viewer it names is in the facts, named against a seed they're recorded for and with the matching verb (finished vs engaged); any "and N others" count matches the facts; it claims no source, slot, pin or rule the facts don't have; and for picks with no seeds it doesn't attribute the pick to a seed. Text that fails is withheld. The owner sees "An explanation was written but withheld: it mentioned something not in the records", with the facts. The failure is counted (X2).
- **E2.9 Length and shape.** At most about 120 words, readable on a phone without scrolling past the first screen together with E1. No headings or bullet lists inside it. At most 3 names per seed, then "and N others", as in the digest's reason style.
- **E2.10 Older picks.** For picks with partial lineage (console-feedback M1.5), the text works from what's recorded and says what's missing. It never fills a gap with a guess.

### E3 Labelled, with the facts beside it

*As the owner, I can always see who wrote the text and check the why against the record.*

- **E3.1** Every generated part carries a visible label saying it was written by `home-ai`, the date, and, where LiteLLM reports it, which model actually answered (the desktop model or a cloud model). Where LiteLLM doesn't report it, the label says "provider chosen by LiteLLM". The why part's label adds "from the recorded facts"; the About part's says "from the model's general knowledge".
- **E3.2** Beside or directly under the why part, a compact "Based on" list shows the facts it was written from (the seeds with weights and who finished them, the sources, the slot, rank and pick order, rule effects, gaps). The full score table and seed list stay below, as today.
- **E3.3** The template reason (the one in the digest and Plex summaries) is still shown, so the owner sees what viewers see.

### E4 Never waiting

*As the owner, the why page is instant, whether the desktop is awake or not.*

- **E4.1** The why page (facts, scores, TMDB "what it is") loads within console-feedback M1.3's 2 seconds regardless of model availability. The generated parts fill in when ready.
- **E4.2** If no stored explanation exists, the page shows "Writing an explanation..." and asks `home-ai`. A complete answer whose why part passes E2.8 is shown and stored.
- **E4.3** The on-demand time limit is about 60 seconds. Past it, or if `home-ai` gives no answer, the area says so in plain words ("Explanation unavailable: the model didn't answer. The facts below are the full record.") and offers **Try again**.
- **E4.4** Closing or leaving the page never leaves the owner with a half-written explanation shown later; only complete, checked text is ever stored or shown.
- **E4.5** A click may wake the desktop (owner decision 2026-12-01: "It's fine for the system to wake my computer. That's my current setup."). Opening a pick, Rewrite and Try again always write on demand. Our code calls only `home-ai`; a failed call shows the facts with **Try again** (E4.3).

### E5 When explanations are written

*As the owner, this week's picks are already explained when I open the console on Monday afternoon.*

- **E5.1 After each live run.** Within 2 hours of a live run (scheduled, manual `run`, or `topoff`), every pick it added has a stored explanation (about the film and why it was picked) from `home-ai`. Picks that couldn't be explained are counted in the run report and retried on opening or at the next run.
- **E5.2 Launch backfill.** Every live pick already made at launch (39 today) gets an explanation once, as for E5.1, written right after the deploy (owner decision 2026-12-01: "Once ready go ahead and run the 39 explanations for existing picks.").
- **E5.3 On demand.** Picks from dry runs and previews, and any live pick without a stored explanation, are explained when first opened (E4).
- **E5.4 Written once, kept.** A stored explanation is reused on every later view and survives console and engine restarts. It's tied to the version of the facts it was written from.
- **E5.5 Facts changed.** If a pick's facts change after the text was written (for example rule effects computed later, or a corrected backfill), the old why part is marked "written from an older version of the facts" and replaced on the next allowed opening or pre-generation. It's never shown as current.

### E6 Owner controls

*As the owner, I can push back on a bad explanation.*

- **E6.1 Flag as wrong**, separately for the About part and the why part, with an optional note. The flag is stored with the text, the model label and the facts version. A flagged part stays visible but marked "flagged by you", until rewritten. The console shows the flag rates (X2, X2b) somewhere the owner can find them.
- **E6.2 Rewrite** asks `home-ai` for a fresh explanation with the same checks, within E7.
- **E6.3** Neither control changes picks, scores, rules or anything a viewer sees.

### E7 Load limits and model access

*As the owner, this can't run away or hammer the desktop.*

- **E7.1** At most 100 generated explanations per day in total, including rewrites and the backfill, so a loop or a stuck retry can't run away. Past the limit, pages show facts and say so.
- **E7.2** One LiteLLM virtual key (`plex-recommender`) for the engine and the console, widened to `home-ai` with a larger monthly budget. The engine's nominations also move to `home-ai`, so they may fall back to the cloud (owner decision 2026-12-01: "both the engine and the explainer use the same home-ai group with a larger monthly budget"). The key reaches `home-ai` only and has no other powers. The cost cap is that shared monthly budget plus E7.1's 100 a day. LiteLLM's routing decides the provider behind `home-ai`; our code has no fallback of its own.
- **E7.3** Expected volume, for sizing: about 7 live picks a week (plus top-offs), a one-off backfill of about 40, and a handful of on-demand opens.

### E8 Clicking through

*As the owner, I click through a week's picks one after another.*

- **E8.1** The why page has **Previous** and **Next** links to the other picks of the same run, in the picks list's order (library, then score), with the run and library shown.
- **E8.2** Opening the next pick doesn't wait for the current pick's explanation to finish.

## 5. Privacy and kids

**What changes from console-feedback.** That spec's non-goals said "no LLM in the console" and "nothing about viewers goes to the LLM". The owner's request reverses the first for the console why page only. The owner's decision of 2026-12-01 (Q2) reverses the second for this feature: viewer names aren't sensitive data to him.

- **Viewer names may go to the model.** They go to `home-ai` through LiteLLM, whose routing may send them to a cloud provider (owner decisions Q1, Q2). These are the friendly names the console already shows the owner, for the viewers who finished or engaged with a pick's seeds. The why part may name them directly ("Sam, Priya and 4 others finished *Knives Out*"). There's no counts-only rule and no minimum count.
- **Nominations may reach the cloud too.** The engine's nomination prompt (titles and aggregates, still no usernames) moves to `home-ai` (E7.2), so it may now reach a cloud model. The design's "local model only" for nominations is superseded (owner decision 2026-12-01).
- **Never sent to any model**, because these aren't part of why a pick was made, not for privacy: feedback answers and who gave them, Plex or Discord IDs, the identity map, owner rule notes, lifecycle and outcome data.
- **Owner-only, unchanged** (owner decision Q5). The text naming viewers is shown only to the owner in the console (LAN and Tailscale). No viewer ever sees it, so no viewer learns another viewer's activity from this feature. Not Discord, not Plex.
- **Where text is stored:** with the engine's data on the homelab, next to the facts that already hold the same names.
- **The real risk is accuracy, not exposure.** A model that names the wrong friend against a title is the failure to prevent. E2.4 and E2.8 check every name against the facts, and the About part names no viewer at all (E1.5).

**Kids.** Nothing new is exposed: kids have no accounts, explanations are owner-only, and `maintainerr_keep_kids` titles are never seeds (console-feedback M3.6), so they can't appear as a reason. A family pick is explained like any other. If a kids-labelled title somehow appears in a pick's facts (a bug), the explanation is still owner-only. No viewer-facing path exists to leak it.

## 6. Open customer questions

None open. The owner answered all six on 2026-12-01 ("Yes to all but default to the home-ai model for #1. It will fallback to a cloud model as necessary."):

1. **Model:** LiteLLM's `home-ai`, whose routing falls back to a cloud model as needed. No console-side fallback chain. At plan approval: one shared `plex-recommender` key for the engine and the console, with a larger monthly budget (P6, E3.1, E7.2).
2. **Viewer names:** may go to the model, and the why part may name viewers (section 5, E2).
3. **Waking the desktop:** superseded at plan approval. A click may wake the desktop and on-demand writing is always allowed (E4.5). The weekly batch is still written right after each live run (E5.1).
4. **Where it appears:** the why page with Previous/Next; list gist and graph text deferred (P9, D1).
5. **Viewers:** not viewer-facing in this feature (non-goals, section 5).
6. **About the film:** the model may describe the film from its general knowledge in a labelled About part; the why part stays strictly grounded (E1.4-E1.8, E2.1).

**Q6 reading confirmed** at plan approval: the About part is on at launch, and can still be switched off (E1.8).

## 7. Change log

- 2026-12-01: First version, from the owner's request of 2026-12-01 and the main session's six points. Narrows console-feedback's non-goal "no LLM in the console" for the why page only. Keeps "no viewer names to any model" as the default, which goes further than the main session's suggested "names to the local model only" (Q2). Adds Previous/Next on the why page to match "as I'm clicking through". 6 open questions.
- 2026-12-01: Owner decision on Q2 (viewer names). The owner's words: "Really concerned about the privacy concerns of viewer names leaving to go to other models. This is not sensitive data." The coordinator reads this as "not concerned", and the second sentence supports that. The literal first sentence says the opposite, so the owner should confirm. Changes: names may go to the local and light models; the text may name viewers; the "no names to any model" default and the counts-only/minimum-count rule are removed. Grounding now checks every name against the facts (E2.4, E2.8); at most 3 names per seed (E2.9). Q1 and Q5 reworded to match. Owner-only scope, the dedicated key and the cost cap are unchanged. 5 questions open.
- 2026-12-01: Owner answered Q1 and Q3-Q6 ("Yes to all but default to the home-ai model for #1. It will fallback to a cloud model as necessary."); the coordinator confirmed Q2 is settled. Changes:
  - **Q1:** one model, `home-ai`, with LiteLLM's routing as the fallback. Then the facts. The local-then-light chain, the dedicated Haiku key and the $2 cap are removed (P6, E3.1, E4.2-E4.3, E7).
  - **Q3:** clicks never wake the desktop. The plan must check whether a `home-ai` call can wake it and, if so, avoid that or ask the owner (E4.5, E5).
  - **Q4:** why page with Previous/Next, gist and graph deferred.
  - **Q5:** not viewer-facing.
  - **Q6:** new labelled About part from the model's general knowledge, with its own flag rate and an off switch (P2, E1.4-E1.8, X2b). The why part's grounding is unchanged. The Q6 reading is flagged to confirm (section 6).
  - Status: ready for the technical plan.
- 2026-12-01: Plan approved, with owner decisions (plan.md section 8):
  - **Desktop:** "It's fine for the system to wake my computer. That's my current setup." A click may wake it; on-demand writing is always allowed. E4.5 replaced, E4 retitled, the no-wake conditions removed from P7, E4.2, E5.1, E5.3 and E6.2, and the users' "never want" line updated. Supersedes Q3's earlier answer.
  - **Key and model:** "both the engine and the explainer use the same home-ai group with a larger monthly budget." One shared key; nominations move to `home-ai`. The cost cap is the shared budget plus 100 a day (E7.2). Section 5 notes that nominations may now reach the cloud.
  - **No fallback of our own:** "The home-ai group already falls back onto a cloud model. So no need to fall back on your own." Only `home-ai` is called; a failed call shows the facts with Try again (E4.5).
  - **Launch:** "Once ready go ahead and run the 39 explanations for existing picks." The backfill runs right after the deploy (E5.2).
  - Q6 reading confirmed: About on at launch (section 6).
