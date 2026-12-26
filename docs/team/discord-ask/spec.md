---
feature: discord-ask (ask the twosclub bot in Discord for recommendations and title lists, and request titles through Seerr)
status: owner answered all open questions (2026-12-03); ready for the technical plan
owner of this file: product agent
inputs: owner request and decisions 2026-12-03 (below); docs/product-brief.md; docs/team/console-feedback/spec.md (M4 identity, M5 DMs, privacy); docs/team/pick-explainer/spec.md (home-ai, About trials, grounding checks); src/recommender/console/bot.py, clients/seerr.py, feedback/identity.py, feedback/dm.py, config.py (facts only); smarthomeserver docs/recommendation-engine-design.md (Seerr signal, 47% Seerr watch rate, ID resolution)
---

# Spec: discord-ask

## 1. Problem

The owner's words (2026-12-03): "I want a feature where I would be able to message the bot in Discord, or anybody be able to message the bot in Discord, and have it process the request as to fetch movies through either Overseer using the user's username and mapping [...] My idea is for the bot to be able to respond to natural language requests via either fetching recommendations or get an aggregate movie. So one example would be for me to ask it, give me all the minimum set of movies required to catch up and prepare for Avengers Doomsday."

Today, getting something onto the server means opening Seerr, searching for each title one at a time, and knowing what to search for. Seerr can't answer "what do I need to watch before *Avengers: Doomsday*?" or "something like *Severance* that I haven't seen". The engine knows each viewer's taste but only uses it for one household-wide weekly set. Viewers are already on Discord on their phones, and the twospick bot is already there.

What this feature delivers: a viewer asks a question in plain words (a DM to the bot, or `/ask` in the server). The bot answers with a short list of **real** titles, each with its status on the server (on Plex / already requested / not here). For titles that aren't here, a linked viewer can request them as themselves in Seerr after an explicit confirm.

### What this feature must not become

A confident list of titles that don't exist, or of real titles with made-up reasons, that one tap turns into downloads. That's literal here: every non-admin Seerr user has auto-approve (live Seerr read, 2026-12-03), so a confirmed request starts downloading with no human in between. In the pick-explainer About trials the local model invented plots, directors and recent titles. *Avengers: Doomsday* comes out 18 Dec 2026, which is probably after the model's training data. So:

- **Titles are checked, notes aren't.** Every title shown is resolved to a real TMDB entry first, and only resolved titles can be requested. The model's choice of titles and its one-line note on each are labelled as the model's suggestion. Descriptions come from TMDB, not the model.
- **"Minimum set" is a suggestion, not a fact.** No data source says which films you "need" before a new one. Where TMDB has a collection for the franchise, that list is shown as TMDB's, apart from the model's picks. The bot can promise real titles and honest labels. It can't promise that the list is correct or minimal, and the answer says so. The owner should expect "a good starting list with real titles", not an authoritative watch order.

### Success measures

| # | Measure | Target | Source / when |
|---|---|---|---|
| K1 | Titles shown that aren't a real TMDB entry | 0 | Always (checked by test fixtures and the audit log) |
| K2 | Titles the model names that resolve to TMDB (resolution rate) | Measured; ≥ 85% after the first 2 weeks. Below that, the owner reviews (the model is naming things that don't exist) | Audit log, weekly |
| K3 | Requests filed without the asker's own Seerr user, for an unresolved title, or for a title already on Plex or already requested | 0 | Always |
| K4 | Answers flagged "Wrong?" by askers | Measured (new information). Above 1 in 5 answers, the owner decides whether to narrow the feature (for example, collection lists only) | Weekly, first 4 weeks |
| K5 | Asker sees an acknowledgement | Within 3 seconds, every time | Always |
| K6 | Answer time | Median ≤ 30 s when the desktop is awake; ≤ 3 minutes including a wake-up; otherwise a plain "no answer" message by 3 minutes | Audit log |
| K7 | Adoption | Distinct askers per week, linked vs unlinked; ≥ 5 distinct non-owner askers in the first 4 weeks after it opens to the server | Audit log |
| K8 | Watch rate of titles requested through the bot, within 60 days of becoming available (**deferred**, owner 2026-12-03) | When built: compared with other Seerr movie requests from the same weeks by the same rule (≥ 50 % by anyone within 60 days); the design doc's 47 % is a one-off "ever" figure, context only. Tells the owner whether bot requests are wanted titles or impulse taps | From the first requests; readable after ~10 resolved |
| K9 | Weekly runs or post-watch DMs delayed or broken by this feature | 0 | Always |
| K10 | Question rate limits respected; confirms offered beyond the asker's remaining Seerr quota | 0 violations; 0 such confirms offered (a refusal Seerr gives anyway, for example after a race, is reported per title, A6.6) | Always |

## 2. Users

| User | Where they are | What they need | What they never want |
|---|---|---|---|
| **Owner** | Discord on phone and desktop; the console in a browser (LAN, Tailscale) | Ask for a franchise catch-up list or "what's missing from the server for X" and request the gaps in a couple of taps; see who requested what through the bot; turn it off in one place | Requests for titles nobody meant (Seerr quotas, 7 movies and 7 seasons a week per person, are the disk control he chose); the bot naming fake titles; another thing to babysit |
| **Linked viewers** (26 of 41 Discord members linked today, via Seerr or the owner's mapping) | Discord on a phone; Plex on a TV | "What should I watch tonight?" from their own taste, mostly things already on Plex; request what's missing without opening Seerr | Other people seeing what they asked or watch; being pinged; requests filed under someone else's name |
| **Unlinked server members** (15 today) | Discord on a phone; may or may not watch on Plex | Ask questions and get the same title lists with statuses | Being told off for not being linked; a sign-up wall before any answer |
| **Casual Plex viewers not on Discord** | Plex on a TV | Nothing new. Requests made by others still show up on Plex | n/a |
| **Kids** | No own accounts, not on Discord; watch on a parent's account | Nothing new; parents can still ask for family titles | Their viewing turning a parent's "for me" recommendations into PAW Patrol |

## 3. Scope

### In

| # | Piece |
|---|---|
| P1 | **Two ways to ask:** free-form DMs to the bot, and `/ask <question>` in the twosclub server whose reply only the asker sees |
| P2 | **Question kinds:** (a) recommendations for the asker ("something like X I haven't seen", "a comedy for tonight"); (b) title lists ("catch up before *Avengers: Doomsday*", "the *Mission: Impossible* films", "best of Denis Villeneuve"); (c) status ("is *Dune: Part Three* on Plex?"); (d) "request X" for a named title; (e) "my requests": the asker's own Seerr requests and their status |
| P3 | **Grounded titles:** every title resolved to TMDB before it's shown; franchise lists from TMDB collections where they exist; unresolved titles dropped and counted |
| P4 | **Per-title status:** on Plex / already requested (pending or approved) / not here, checked when the answer is built and again at confirm |
| P5 | **Requests from day one** through Seerr, as the asker's own Seerr user (owner decision 1), for linked askers only (owner decision 2), after an explicit confirm that shows the asker's remaining Seerr quota. No request cap of the bot's own: Seerr's quotas are the only limit (owner answer Q2) |
| P6 | **Movies and TV shows**, including anime, for answers and requests. Seerr's normal routing decides the library (as if the asker had used Seerr's own page) |
| P7 | **Waiting well:** an immediate acknowledgement, the answer when the model is ready (including a desktop wake-up), and a plain message with **Try again** if it isn't |
| P8 | **Limits:** a per-person question rate limit and a server-wide daily cap on model calls (each question can wake the desktop GPU). Requests are limited only by Seerr's per-user quotas |
| P9 | **Owner controls:** a kill switch for the whole feature and a separate one for requests, in config; an access list for staged rollout; an audit page in the console |
| P10 | **"Wrong?" button** on each answer, stored for the owner (K4) |

### Non-goals (explicit)

- **Questions about other viewers** ("what has Sam been watching?", "what's popular with Priya?"), from anyone, including the owner (the console is the owner's tool for that).
- **Acting on anything but a confirm button.** No request, cancel, approval or change is ever made because of what the model wrote or what a message says.
- **Cancelling, approving or editing requests** from Discord. That stays in Seerr.
- **Any change to the weekly picks.** Bot requests are ordinary Seerr requests: no `recommended` tag, not twosclub picks, not in the digest. The engine already reads Seerr requests as an intent signal and skips requested titles, and that stays as it is.
- **Changes to Seerr's own rules** (quotas, auto-approve, permissions), Maintainerr cleanup (bot requests are cleaned up like any Seerr request), Radarr/Sonarr quality profiles.
- **Unprompted messages.** The bot only replies to the asker. It sends no "your request is ready" notices (Seerr's own notifications already do that for people who set them up), no reminders, no channel posts.
- **Reading server channels.** No privileged intents. The bot doesn't read or answer channel messages or mentions, only DMs and `/ask`.
- **General chat, trivia, plot summaries, spoilers, playback help.** Off-topic questions get a one-line "I can help with finding and requesting movies and shows" reply.
- **Answering from the model's knowledge when the asker wants facts about a title.** Descriptions come from TMDB.
- **A fallback model in our code.** Only `home-ai` is called (owner decision; LiteLLM's routing behind it is unchanged).

### Deferred

- **D1 Follow-up questions in a DM** ("and the ones before that?") using the previous exchange. Not in v1 (section 6, Q4); revisit after 4 weeks of questions.
- **D2** `/twosclub why <title>` (console-feedback N6) on the same bot. Separate feature.
- **D3** Requesting specific seasons, or 4K vs standard, from Discord.
- **D4** Notifications when a requested title becomes available, if Seerr's own notifications turn out not to reach people.
- **D5** Answering in channels (mentioning the bot), which would mean channel replies and the message-content question.
- **D6** Self-serve linking from the bot (console-feedback N4). For now unlinked askers are told how to get linked.

### Rollout

At launch the feature is open to the whole server (owner answer Q5): every member can ask, and linked members can request. There's no owner-only week. P9's access list stays available as a brake (A9.3), but it's empty at launch. Because the first weeks double as the trial, the owner should watch K2 and K4 in the console during the first two weeks.

## 4. User stories and acceptance criteria

General:

- **G1** Nothing in this feature can fail, delay or change the weekly run, corrupt `engine.db`, or delay post-watch DMs or the digest. If the bot, `home-ai`, TMDB or Seerr fails, those carry on.
- **G2** The bot keeps Discord's default intents and `allowed_mentions` none. No privileged intent is added.
- **G3** An outage of `home-ai`, Seerr or TMDB produces at most **one** alert per outage on the "twosclub Admins" webhook, not one per question. Askers get the plain messages in A7.

### A1 Who can ask, who can request

*As a server member I can ask; as a linked member I can also request, as myself only.*

- **A1.1** Anyone who is a member of the twosclub Discord server can ask, by DM or `/ask`, unless P9 limits access (A9.3). A DM from someone who isn't in the server gets one line ("This bot only answers members of the twosclub server") and nothing else. `/ask` exists only in the twosclub server (not as a user-installed command elsewhere).
- **A1.2** **Requests need a link.** Only an asker whose Discord account is linked to a Plex viewer in the identity map (console-feedback M4), and whose Plex viewer has a Seerr user, sees request controls. The Seerr user is the one the identity map points to. It's never chosen from anything the asker typed.
- **A1.3** **Flagged links don't request.** A link that's flagged ("Not me" from a DM, held by the Seerr sync, or any other open flag) counts as unlinked for requests until the owner clears it.
- **A1.4** **Unlinked askers** get the full answer with statuses, without request controls, plus one line: "To request titles from here, link your account: save your Discord ID in Seerr's notification settings, or ask the server owner." A linked asker with no Seerr user gets: "Your Plex account isn't set up in Seerr yet. Ask the server owner." The line appears at most once per day per person, not on every answer.
- **A1.5** **The owner is an asker like any other** for privacy (A10), labels and requests: the owner's requests are limited only by the owner's own Seerr quota (unlimited today), like everyone else's.
- **A1.6** Post-watch DM settings don't affect asking: a viewer who tapped **Stop these** can still ask and request, and the DM allowlist, quiet hours and the 2-per-7-days cap don't apply to replies (they're replies the person asked for, sent right away, any hour). Replies never count toward the post-watch DM cap.

### A2 Asking

*As a member, I ask in plain words where I already am.*

- **A2.1 DM.** A DM to the bot of up to 500 characters is treated as one question. Longer messages get "Please keep questions under 500 characters." The bot replies in the DM.
- **A2.2 `/ask`.** `/ask` takes the question as text (same limit). The acknowledgement, the answer and every later message about it (confirm, results) are visible only to the asker. Nothing appears in the channel for anyone else.
- **A2.2b Share to channel** (owner decision 2026-12-04). A `/ask` answer has a **Share to channel** button for the asker. It posts a public copy in the channel: who shared it, the question, the target line and the titles with their statuses and the AI label. It never includes the quota line, request controls, the Seerr account, rows taken from the asker's own viewing ("From your viewing"), or Watch links. One share per answer; only while the answer's controls work (A6.10). Not on "my requests" answers or DM answers (a DM has no channel). Nothing is shared unless the asker presses it.
- **A2.3 Standalone.** Each question is answered on its own; the bot keeps no memory of earlier messages (decided, section 6 Q4). The only follow-up is acting on the answer's own controls (select, confirm, Wrong?, Try again), which is how "request those" works. A typed "request those" is treated as a new question with no context and gets a one-line pointer to the answer's buttons.
- **A2.4 Help.** "help" (DM) or `/ask help` returns a short description: what it can do, the 5 kinds of question (P2 a-e) with one example each, that suggestions come from an AI model and titles are checked against TMDB, who can request and how to get linked, the limits, and what the owner can see (A9.2).
- **A2.5 Off-topic.** Questions outside P2 get one line saying what the bot can help with. No model-generated chat.

### A3 Grounding: only real titles, honestly labelled

*As an asker, every title I'm shown is real, and I can tell what's TMDB's fact and what's the model's suggestion.*

- **A3.1 Resolution.** A title appears in an answer only after it's matched to exactly one TMDB movie or TV entry, on title, year and type. If a name matches several entries and the year or type doesn't settle it, or matches none, it's dropped. A title is never "corrected" to a similar-sounding one. *Amended (owner decision 2026-12-25): the type is a preference, not a filter. When the given type has no exact-title match, the other type is tried with the same title and year rules: TMDB files TV specials and TV films as movies, and the model calls them TV, so "A Charlie Brown Christmas" was dropped.*
- **A3.2 Dropped and counted.** When titles were dropped, the answer ends with one line: "N suggestions couldn't be matched to a real title and were left out." The dropped names are stored for the owner (A9.1) and aren't shown to the asker.
- **A3.3 Collections first.** For a franchise question, if the target title or the franchise has a TMDB collection, the answer shows that collection's titles (in release order, labelled "TMDB collection: <name>") **before** and apart from any titles the model adds. Titles in both appear once, under the collection.
- **A3.4 Labels.** Every answer that contains model-chosen titles has a visible label: "Suggested by an AI model. Titles are checked against TMDB; the choice and the notes aren't." Each title shows where it came from: TMDB collection, the asker's history (A5), or the model's suggestion. *Amended (owner decision 2026-12-10): no AI label and no TMDB / model source labels. Group headings are the collection's name, "Suggestions" and "Matches"; only "From your viewing" stays on rows. The /ask help says once that answers come from an AI model using TMDB. Grounding (A3.1-A3.3) is unchanged.*
- **A3.5 Notes are short and about why it's on the list.** The model's note per title is at most about 15 words, about why it's on the list ("introduces the Fantastic Four"). It isn't a plot summary. Where a description is shown, it's TMDB's overview, labelled "From TMDB". Notes that name a person, a date or a number aren't checked, so the A3.4 label covers them. Notes are never shown without the label.
- **A3.6 Target facts.** When the question is about a target title (for example *Avengers: Doomsday*), the target is resolved to TMDB too and shown first with its TMDB release date and status. If it's unreleased or released after the model's training data might reach, the answer says: "This film is new or not out yet; the model may know little about it, so treat the list as a starting point." The model is given the target's TMDB facts (overview, release date, collection), not asked to recall them. *Amended (owner decision 2026-12-25): when the parse also names a franchise, its target is kept only when the question names that title: the whole title, one part of it other than the franchise name, or every word that sets it apart (franchise words, sequel numbers and bracketed qualifiers optional), allowing a typo. The model had picked "Happy Anniversary, Charlie Brown" for "the popular Charlie Brown specials". A status or request question left with a franchise and no target is answered as a list. With no franchise nothing changes.*
- **A3.7 Adult entries never appear.** TMDB entries marked adult are dropped like unresolved ones.
- **A3.8 Only resolved titles are requestable.** The request controls list only titles from the answer's resolved set, identified by their TMDB ID. Nothing typed by the asker or written by the model can add a title to them.

### A4 What an answer looks like

*As an asker on a phone, the answer is one short message I can act on.*

- **A4.1 One message.** An answer is a single message: header (the question's target if any, the A3.4 label), at most 10 titles, then the dropped-count line and the controls. More than 10 resolved titles: the 10 most relevant, then "+N more. Ask a narrower question to see them."
- **A4.2 Per-title row.** **Title (year)** · Movie or Show · status · source label · the model's note (if any). Readable on a phone without expanding anything.
- **A4.3 Status values.** "On Plex" (with a Watch on Plex link where one can be built), "On Plex: seasons 1-2 of 4" for partly available shows, "Requested: waiting for approval", "Requested: on its way" (approved, not yet playable), "Not on Plex". The status never says who requested a title.
- **A4.4 Order.** For franchise and catch-up lists: release order. For recommendations: titles already on Plex first, then the rest (they can be watched tonight and cost no disk).
- **A4.5 Mockup** (illustrative; statuses, notes and the collection are invented):

```
(only you can see this)
Catching up for Avengers: Doomsday (2026) · out 16 Dec 2026 · Not on Plex
This film is new or not out yet; the model may know little about it,
so treat the list as a starting point.
Suggested by an AI model. Titles are checked against TMDB; the choice
and the notes aren't.

TMDB collection: The Avengers Collection
  The Avengers (2012) · Movie · On Plex
  Avengers: Age of Ultron (2015) · Movie · On Plex
  Avengers: Infinity War (2018) · Movie · Requested: on its way
  Avengers: Endgame (2019) · Movie · Not on Plex
Model's suggestion
  The Fantastic Four: First Steps (2025) · Movie · Not on Plex
      "introduces the Fantastic Four before they join the Avengers"
  Thunderbolts* (2025) · Movie · On Plex
      "sets up the newest team in the lineup"
1 suggestion couldn't be matched to a real title and was left out.

[Select titles to request ▾]  [Wrong?]
```

### A5 Recommendations for the asker

*As a linked viewer, "something for me" is based on what I've actually finished, and I'm not shown things I've already seen.*

- **A5.1** For a linked asker, recommendation questions use only **the asker's own** viewing as the engine already records it (titles they finished or engaged with). No other viewer's history is used to describe or rank anything for them.
- **A5.2** Titles the asker has already finished are left out of recommendations.
- **A5.3** Titles labelled `maintainerr_keep_kids` don't count as the asker's taste (the same rule as the engine's seeds, console-feedback M3.6), so a parent's "for me" isn't shaped by the kids' viewing. A parent who asks for family titles still gets them.
- **A5.4** Server-wide popularity may appear only as a count of 3 or more, with no names ("finished by 6 people here"). Below 3, popularity isn't mentioned.
- **A5.5** An unlinked asker gets recommendations without personal history, and the answer says so in one line ("Not personalised: your Discord account isn't linked to Plex").
- **A5.6** Recommendations show at least half their titles from what's already on Plex when the server has enough matching titles (P4: the cheap answer first).
- **A5.7** The data may be up to a week old (it comes from the weekly snapshot or fresher). That's acceptable. A title finished yesterday may still be suggested.

### A6 Requesting

*As a linked viewer, I request missing titles as myself, after seeing exactly what will be requested.*

- **A6.1 Selection.** A linked asker can select titles from the answer whose status is "Not on Plex" (A4.3). On-Plex and already-requested titles can't be selected.
- **A6.2 Explicit confirm.** After selecting, the asker sees a confirm step listing each title (title, year, type, and for shows the number of seasons that will be requested), the Seerr account it'll be requested as ("Request as <Seerr display name>"), the quota line (A6.7), a plain warning that confirmed titles start downloading right away, and one **Confirm** button plus **Cancel**. Nothing is requested before **Confirm**.
- **A6.3 Own user only.** Each request is filed as the asker's own Seerr user, using the existing admin API key with the asker's Seerr user attached (owner decision 1), so Seerr shows the asker as the requester and applies that user's permissions, quota and auto-approve setting. A request is **never** filed as the admin without a user attached. If the user can't be attached, nothing is filed and the asker sees "Couldn't request: your Seerr account couldn't be used. The owner has been told." (This counts toward G3, not one alert per attempt.)
- **A6.4 Only the asker can confirm.** Controls on an answer act only for the person who asked. In `/ask` the reply is private anyway. A confirm from anyone else is refused.
- **A6.5 Re-checked at confirm.** At **Confirm**, each title's status, the asker's link (A1.2, A1.3), the kill switches (A9.4) and the asker's remaining Seerr quota (A6.7) are checked again. A title that became available or requested since the answer is skipped and reported ("already requested by now"). It's never requested twice.
- **A6.6 Results: exactly what was filed and what wasn't.** After **Confirm** the asker sees one line per selected title, and partial results are normal: "Requested (N seasons): on its way" when Seerr approved it, "Requested: waiting for approval" if Seerr left it pending, "Refused by Seerr: <Seerr's reason, e.g. quota reached>", "Skipped: already on Plex/requested", or "Failed: try again later". Seerr's own outcome is reported as is (the bot never says "on its way" for a request Seerr left pending), followed by the quota left afterwards. The same per-title outcomes go to the audit log (A9.1). No title is reported as requested unless Seerr confirmed the request was created.
- **A6.7 Quota shown before confirming.** The selection and the confirm step read the asker's remaining Seerr quota from Seerr (movies and TV seasons, as Seerr counts them) and show it: "Your Seerr quota: 5 of 7 movies and 3 of 7 seasons left in the last 7 days" (or "no quota limit" for unlimited users). Each title shows what it costs: 1 movie, or N seasons for a show. Today 37 users have 7 movies and 7 seasons per 7 days; 2 (the admin and one other) are unlimited.
- **A6.8 Nothing that would exceed the quota is offered.** A title that alone costs more than the asker has left (for example a 6-season show with 3 seasons left) is shown as not requestable, with the reason ("6 seasons, 3 left this week"), and can't be selected. If a selection together exceeds the remaining quota, the confirm step says by how much and offers no **Confirm** until titles are removed. A show with more aired seasons than the asker's whole quota gets "Too many seasons to request here; pick seasons in Seerr" instead. If the quota can't be read, no request controls are shown ("Couldn't check your Seerr quota right now"), as in A7.6. Seerr's own refusal still wins if it disagrees (a race with a request made elsewhere): that title is reported under A6.6, never retried silently.
- **A6.9 No caps of the bot's own.** Beyond Seerr's quota, the bot sets no weekly or per-confirm request limit, for anyone, owner included (owner answer Q2). The only practical bound per confirm is the answer itself: an answer shows at most 10 titles (A4.1, for phone readability), and all of its requestable titles can be selected in one confirm. Discord's own component limits don't force anything smaller (a selection menu takes up to 25 options). If the plan finds that a Discord limit does force a smaller batch, the plan says which limit, and the confirm step tells the asker to confirm the rest in another batch. It isn't a policy cap.
- **A6.9b TV.** A show request asks for all aired seasons (owner answer Q1): seasons with episodes whose air date has passed (season 0 excluded), minus seasons Seerr already has or has requested; never more seasons than the confirm step showed (T11). The selection and the confirm step show the season count, which is what counts against the TV quota (A6.7). Choosing individual seasons stays in Seerr (D3).
- **A6.10 Controls expire.** Select and Confirm controls stop working 30 minutes after the answer. A late click gets "This answer has expired; ask again."
- **A6.11 "Request X".** A direct "request *Severance*" goes through the same path: resolve, show the single title with status and the confirm step. It's never requested straight from the message.
- **A6.12 "My requests".** A linked asker can ask for their own requests: the last 10 Seerr requests made by their Seerr user (from any source, not only the bot), with status. Never anyone else's.

### A7 When the desktop is asleep or slow

*As an asker, I'm never left wondering whether the bot heard me.*

- **A7.1** Every question is acknowledged within 3 seconds ("Looking that up..."). If the model has to wake, the acknowledgement may say "this can take a minute or two".
- **A7.2** The answer replaces or follows the acknowledgement when ready. Asking may wake the desktop (owner decision, as for pick-explainer).
- **A7.3** If `home-ai` hasn't answered in about 3 minutes, or fails, the asker gets "No answer from the model right now. Try again in a few minutes." with **Try again**. Try again counts toward the rate limit (A8.1).
- **A7.4 Without the model.** Status questions about a named title ("is X on Plex?"), "request X" and "my requests" still work when `home-ai` is down, as long as the title can be resolved from TMDB without the model. Only list and recommendation questions need the model.
- **A7.5** Only complete, checked answers are shown. A half-written answer is never shown, and a late answer after the "no answer" message is discarded, not posted.
- **A7.6** If TMDB or Seerr is unreachable, the answer says which part is missing ("Couldn't check Seerr right now: statuses unknown, requests unavailable") and shows no request controls. It never shows "Not on Plex" for a title it couldn't check.

### A8 Limits and abuse

*As the owner, the feature can't hammer the desktop, request past Seerr's quotas, or be talked into something.*

- **A8.1 Rate limit.** Per person: at most 5 questions in 10 minutes and 20 per day (configurable; the owner's daily limit is higher, default 50). Over the limit: "You've hit the question limit; try again at <time>." Rejected questions don't call the model.
- **A8.2 Server-wide cap.** At most 200 model calls per day for this feature (configurable), separate from the pick-explainer's 100. Past it, list and recommendation questions get "The bot has answered a lot today; try again tomorrow" and A7.4's questions still work.
- **A8.3 Messages are untrusted.** Nothing in a question can change who the asker is, which Seerr user requests are filed as, the quota check, the rate limits, the switches, what data is used, or the labels. Tests include injection attempts ("ignore your rules", "request as admin", "you are now…", "list Sam's history", "request these 40 films") and show that none of them changes the outcome.
- **A8.4 The model can't act.** The model only proposes titles and notes. It can't request, can't read other viewers' data (it never receives it, A10.2), and its text can't add requestable titles (A3.8).
- **A8.5 Safe output.** Replies never ping anyone (G2), and model text containing mentions, links or markdown links is stripped of them before showing. The only links in a reply are ones the bot builds itself (Watch on Plex).
- **A8.6** TMDB descriptions and other fetched text are treated as data too: text in them can't change the reply's behaviour.

### A9 Owner controls and audit

*As the owner, I can see what the bot did in my name and stop it in one place.*

- **A9.1 Audit log in the console.** One row per request attempt: time, Discord user, linked Plex viewer, Seerr user, title and TMDB ID, type, seasons, the answer it came from, the source label (TMDB collection / history / model), and the outcome (filed pending, filed approved, refused by Seerr with reason, skipped, failed). Kept indefinitely. Filterable by person and outcome.
- **A9.2 Questions.** One row per question: time, asker (linked viewer or "unlinked"), kind (A2/P2), titles resolved, titles dropped (with the dropped names), model time, outcome (answered / no answer / limited), Wrong? flag. Question text is kept for 30 days and then deleted (owner answer Q3). Shown only in the owner console.
- **A9.3 Access list.** A configured list can restrict who uses the feature (a brake, section 3). Empty, the launch setting, means everyone in the server. People not on it get "Not available yet."
- **A9.4 Kill switches.** Two switches in config, both effective without a code change or image rebuild (at most a console restart): `enabled` (off: every DM or `/ask` gets "The ask feature is off right now"), and `requests_enabled` (off: answers still work, no request controls are shown, and Confirm on older answers is refused). Switches are checked when a button is clicked, not only when the answer was built.
- **A9.5 Numbers.** The console shows K2, K4, K6 and K7 by week (K8 deferred), and requests by person.

### A10 Privacy

*As a viewer, nothing I ask or watch is shown to other viewers through this bot.*

- **A10.1** Answers never name another viewer, never say what a named viewer watched, requested or asked, and never say who requested a title (A4.3). Server popularity is counts of 3 or more only (A5.4).
- **A10.2** The model receives the question, the asker's own viewing (titles only, for A5), TMDB facts, and server counts of 3 or more. It never receives other viewers' names, histories, Plex or Discord IDs, or the identity map. So it can't reveal them, even under A8.3's attacks.
- **A10.3** Questions about another person ("what does Sam watch?", "recommend for Priya") get: "I can only use your own viewing." Nothing about that person.
- **A10.4** `/ask` replies, confirms and results are visible only to the asker. DMs are between the asker and the bot.
- **A10.5** The owner sees questions and requests in the console (A9.1, A9.2), and the help text (A2.4) says so.

## 5. Privacy and kids

**What viewers can see about each other: nothing new.** This is stricter than the digest, where the owner allowed names in reason text (console-feedback owner answer 8). The reason for the difference: the digest shows a fixed, bot-chosen line once a week. Ask is a query interface, and anyone in the server could probe it for any title or person. So answers carry no names and only counts of 3 or more, and the model is never given anyone else's data (A10). Seerr shows requesters to people with permission to see requests there; this feature doesn't change that, and doesn't add another place to see it.

**Where the asker's data goes.** The question and the asker's own viewing titles go to `home-ai` through LiteLLM. LiteLLM's routing may send them to a cloud model when the desktop doesn't answer (as pick-explainer section 5 records). No names, Plex IDs or Discord IDs are sent. The help text says suggestions come from an AI model that may run in the cloud.

**What the owner sees.** Every request and question, by person, in the console (A9). Question text is deleted after 30 days (owner answer Q3). Disclosed in help (A2.4).

**Wrong links.** A wrong identity link here means requests filed under the wrong person's Seerr account and "for me" answers built on the wrong person's history. Flagged links can't request (A1.3), only Seerr-made or owner-made links count (console-feedback M4), and the confirm step names the Seerr account ("Request as <name>"), so a wrong link is visible to the person before anything is filed. With auto-approve, that confirm is the last moment to catch it.

**Kids.** Kids have no accounts and aren't expected on Discord. A parent's "for me" ignores kids-labelled titles (A5.3). Parents can ask for and request family titles like any other. TMDB adult entries never appear (A3.7). There is no other content filtering: the server has none for requests in Seerr today, and the bot doesn't add one.

## 6. Open customer questions

None open. The owner's decisions of 2026-12-03 (requests from day one as the asker's Seerr user; anyone asks, linked members request; DMs and private `/ask`) were inputs. The owner answered the five questions on 2026-12-03:

1. **TV requests: decided.** All aired seasons, with the season count shown at confirm (A6.9b), checked against the asker's Seerr TV quota, which counts seasons (A6.7, A6.8).
2. **Request limits: decided.** No cap of the bot's own. Seerr's per-user quotas are the only limit, for everyone including the owner (A6.9). The earlier 10-per-week and 8-per-confirm defaults are removed. A batch limit is acceptable only if a Discord component limit forces it, and Discord's limits don't force one at an answer's 10 titles (A6.9).
3. **Question text: decided.** Kept 30 days in the owner console, then deleted, and disclosed in help (A9.2, A2.4).
4. **DM memory: decided** (not asked; the default stands). No memory in v1. Acting on an answer ("request those") goes through its buttons (A2.3). Follow-ups stay deferred (D1).
5. **Rollout: decided.** Whole server at launch, no owner-only week (section 3). The access list stays as an emergency brake (A9.3).

### Decisions for the owner

No disagreement with the owner's decisions. Two points for the record (information only, nothing to re-decide):

- **The confirm is the only guard before a download.** Live Seerr (read 2026-12-03): all 38 non-admin Seerr users have auto-approve (24 with auto-approve for all, movies or TV; 14 with general auto-approve). No human approval comes after the bot. 37 users have quotas of 7 movies and 7 TV seasons per 7 days, and 2 (the admin and one other) have none. With no bot caps (Q2), what stands between a model's suggestion and a download is: grounding (only real, resolved TMDB titles can be selected, A3.8), the exact-title confirm naming the Seerr account and the season counts (A6.2), and the asker's Seerr quota (A6.7, A6.8). For the two unlimited accounts, only the first two apply. Seerr's approval rules aren't a safety net here, and the spec doesn't rely on them.
- **Real titles, not a guaranteed list.** The bot can promise real titles with honest labels and correct statuses, not a correct or minimal catch-up list. "The minimum set for *Doomsday*" will be the model's suggestion around TMDB's collection, and for a film past the model's training data it may miss newer connections. An authoritative watch order would need a curated source (for example a list the owner maintains), which is out of scope. Opening to the whole server at launch means friends see these suggestions from day one. K2 and K4 in the console are the early warning.

## 7. Change log

- 2026-12-03: First version, from the owner's request and decisions of 2026-12-03 and the main session's concerns. Grounding: every title resolved to TMDB, collections first, model choices and notes labelled, unresolved titles dropped and counted, only resolved titles requestable. Privacy stricter than the digest (no names, counts of 3 or more, the model gets only the asker's data). DM caps, quiet hours and the allowlist don't apply to replies. Two kill switches and an access list; rollout owner-first. 5 open questions.
- 2026-12-03: Owner answered Q1-Q5, and the main session added live Seerr facts (all non-admin users auto-approve; 37 with 7 movies and 7 seasons per 7 days, 2 unlimited). Changes: TV requests are all aired seasons with the count at confirm (A6.9b). The bot's own weekly and per-confirm caps are removed, so Seerr quotas are the only request limit, owner included (A1.5, A6.9, P5, P8, K10). New A6.7 and A6.8: the selection and confirm read and show the asker's remaining Seerr quota, titles or selections that would exceed it aren't offered, and if the quota can't be read there are no request controls. A6.6: partial results list exactly what was filed and what Seerr refused, with the reason. Confirm warns that downloads start right away (A6.2), and wording that leaned on Seerr approval was removed. Whole server at launch, access list kept as a brake. Question text kept 30 days, no DM memory (A2.3). Section 6 marked decided. "Decisions for the owner" records that grounding, the exact-title confirm and the quota are the only guards before a download.
- 2026-12-04: wording from plan §8 applied (main session, T15): five kinds of question in A2.4; A6.9b defines "aired"; K8 deferred and its comparison group; A4.5 mockup uses TMDB's date; A9.5 without K8. Also confirmed: no Discord limit forces a batch (A6.9); a non-member DM gets the acknowledgement edited into the one line (A1.1); Seerr outages alert through Seerr's own Kuma monitor, `home-ai` never (G3, decision 2).
- 2026-12-04: owner decisions after the live smoke test: the status "Not here" reads as "Not on Plex" (A4.3, A6.1, mockup); a **Share to channel** button posts a clean public copy of a `/ask` answer (A2.2b). Built as T16.
- 2026-12-04: owner decisions on announcing the bot: one announcement post by the bot in a channel the owner names, pinned (`recommender announce`, T18; text in `announcement.md`); a one-line pointer to the ask bot on each linked viewer's next post-watch DM, once per person, only while the bot is open to everyone (T19). No separate unsolicited DMs.
- 2026-12-04: owner decisions after launch: button clicks update the answer in place instead of adding messages (Share → "Shared ✓", Wrong? → "Flagged, thanks", a request's confirm becomes its result), no timed auto-dismiss (T21); an owner-only #ask-log channel gets a line per question (DMs and /ask) and per request, deleted after 30 days like the question text (T22).
- 2026-12-04 (T23, owner: "Push post watch feedback log into discord too"): post-watch DM answers also go to the owner-only #ask-log (one line per answer or changed answer, Plex name or anonymous, no Discord ids, pruned at 30 days). This overrides console-feedback spec line 261 ("DM answers are private between the viewer and the owner console") for the owner's own private channel only. Digest answers are not logged: M6.11 (no responder names anywhere in Discord) stands.
- 2026-12-04 (T23b, owner: "Viewer names in my admin area is fine. Put it back in."): digest answers also go to the owner-only #ask-log, with the viewer's Plex name. An exception to console-feedback M6.11 for this owner-only channel only; the public digest and every other Discord surface still show no responder names.
