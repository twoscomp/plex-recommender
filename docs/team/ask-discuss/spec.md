# Spec: ask-discuss

Extends discord-ask (`docs/team/discord-ask/spec.md`). Everything there still applies unless this spec says otherwise. IDs here are `B*` (stories) and `KD*` (measures), so they don't collide with discord-ask's `A*` and `K*`.

## 1. Problem

On 2026-12-09 the owner asked the bot two questions about one documentary:

- "can you grab the LASIK documentary "broken eyes" for me?" (ask 14, read as `request`)
- "tell me about the documentary broken eyes" (ask 15, read as `status`)

Both got the same bare "TMDB matches" list:
- three films called *Broken Eyes* (TMDB 1197845, 2023 drama; 1451984, 2023 30-minute art film; 1268062, 2024 documentary);
- no description, and nothing to tell the three apart;
- "LASIK documentary" ignored.

Ask 15 was read as `status` because the bot has no kind of question for "tell me about X". The owner (2026-12-10):
- "came back with only TMDB matches, but no prose or explanations";
- "Yes. Or recommend a design that allows more generic discussion";
- then, on the options: "A more open design is permissible. Usage is not that high and my experience is that the local model is quite snappy. Don't worry about the daily cap, we have the key quota in place."

**What this feature delivers:**
- **Open discussion.** Members can ask the bot any film or TV question that isn't a list, a recommendation, a status check or a request. Examples: "tell me about X", "is X worth it", "is X scary for a 10-year-old", "how does X compare to Y", "what else has the director of X made".
- **The model looks things up itself.** Using read-only lookup tools (TMDB search, TMDB details, people's credits, collections, the server's status, the asker's own viewing), then writes a short paragraph.
- **Checked titles beside the paragraph.** Every title it names is a checked TMDB entry, shown beside the paragraph, and can be requested as today.
- **Telling same-named titles apart.** Every answer that lists same-named matches shows enough to tell them apart.

**This reverses two discord-ask non-goals,** on purpose and at the owner's request:
- "General chat, trivia, plot summaries, spoilers, playback help."
- "Answering from the model's knowledge when the asker wants facts about a title."

They were there because the local model invented plots, directors and recent titles in the pick-explainer About trials. The guard changes from "no prose from the model" to "prose grounded in what the model looked up, and labelled":
- the model is told to state title facts only from its lookups;
- every title shown has been through a lookup;
- the paragraph is labelled as the model's;
- TMDB's facts are shown on cards, so the asker can check the paragraph against them.

**Prototype (main session, 2026-12-10, Qwen4 35B-A3B on the desktop, real TMDB data, thinking off):**
- **Speed:** "tell me about the documentary broken eyes" and "is broken eyes worth watching if I'm thinking about getting LASIK?" each took 3 rounds (search, details, answer), in 3-4.5 s warm.
- **Grounding:** both picked the 2024 documentary from the clue, and the director, runtime and date matched TMDB.
- **Slips:** one run added "a lifelong photographer", which isn't in TMDB's text. One used markdown bold.

So the label and output cleaning stay necessary. The main risk is a confident, slightly wrong paragraph. "Wrong?" (KD1) is the early warning.

### Success measures

| # | Measure | Target | Source / when |
|---|---|---|---|
| KD1 | Discuss answers flagged "Wrong?" | Measured. If more than 1 in 5 over the first 2 weeks, the owner reviews (options: tighter prompt, facts only, switch off) | Weekly, first 4 weeks |
| KD2 | Ids the model lists in final_answer that weren't in its lookups (dropped, B4.3). Titles only written in a plain-text answer aren't counted | Measured; near 0 expected. A rising count means the model is naming titles from memory | Audit log, weekly |
| KD3 | Off-topic replies to film/TV questions | Near 0: questions marked `off_topic` are only truly off-topic ones (owner spot-check of #ask-log) | #ask-log, first 2 weeks |
| KD4 | Discuss answer time | Median ≤ 20 s with the desktop awake; the 3-minute no-answer rule unchanged | Audit log |
| KD5 | Lookup rounds per discuss answer | Measured. Answers that hit the round limit (B3.7) are listed for the owner | Audit log |

## 2. Users

Same as discord-ask: server members on Discord on their phones (DMs and private `/ask`), and the owner reading #ask-log and the console. No new surfaces.

## 3. Scope

### In

| # | What |
|---|---|
| S1 | A new kind of question, **discuss**: any film/TV question that isn't recommend, list, status, request, my_requests or other_person, including questions that name no title |
| S2 | **Lookup tools** the model can call during a discuss answer, all read-only (B2) |
| S3 | **The model's paragraph:** short, labelled, with title facts only from its lookups (B3) |
| S4 | **Title cards and mentions:** the titles the answer is about, and those it mentions, shown as checked rows with status and request controls (B4) |
| S5 | **Telling same-named titles apart** in every answer that lists exact TMDB matches (B5) |
| S6 | Audit, #ask-log, Wrong?, Share and a switch for the new kind (B6) |

### Non-goals (explicit)

- **Tools that act.** No tool requests, cancels, approves or changes anything, or reads another viewer's data. Requests still need the asker's confirm on checked titles (A3.8, A6).
- **Multi-turn conversation.** Each question is still answered on its own (A2.3; see D1).
- **Anything that isn't about films or TV.** Weather, coding, general chat: still the one-line off-topic reply (A2.5).
- **Web browsing or sources other than TMDB, Seerr's status and the asker's own viewing.** Reviews, box office, awards and streaming elsewhere aren't looked up. The model may mention them only as its own uncertain view, under the label.
- **Changes to the other kinds.** Except for the same-name rows (B5), recommend, list, status, request and my_requests answers are unchanged.

### Deferred

- **D1 Follow-ups** (discord-ask D1): replying to the bot's answer carries the exchange into the next question. Revisit after 2 weeks of discuss data (owner default, 2026-12-10).
- **D2 Moving list and recommend onto the tool loop.** If discuss works well, the older two-call pipeline could use the same tools. Not in this feature.

### Rollout

On for everyone who can already ask, behind a new switch, `ask.discuss_enabled`:
- **on** at deploy;
- **off:** discuss questions get the one-line off-topic reply, as today.

No owner-only week, matching discord-ask.

## 4. User stories and acceptance criteria

General:

- **G1-G3** from discord-ask apply unchanged. Nothing here can affect the weekly run, the DMs or the digest; there are no new intents; and an outage gives at most one alert.

### B1 What counts as discuss

*As a member, a film or TV question gets a real answer, not "I can help with finding and requesting".*

- **B1.1** Film/TV questions that aren't recommend, list, status, request, my_requests or other_person are **discuss**. Examples:
  - "tell me about X"
  - "is X worth watching"
  - "what's X about, no spoilers"
  - "is X too scary for my 9-year-old"
  - "how does X compare to Y"
  - "who directed X"
  - "what else has the director of X made"
  - "is X relevant before Y"
  - "why are 70s thrillers so slow?"
- **B1.2** "Is X on Plex?" stays **status**, and "get X" stays **request**. If a question asks both ("is X any good and do we have it?"), the answer is discuss: the title card shows the server status anyway (B4.1).
- **B1.3** Questions not about films or TV stay **off_topic** (A2.5).
- **B1.4** Questions about another viewer stay **other_person** (A10.3), even when worded as discussion ("what would Sam think of X").
- **B1.5** The fixed router (no model) is unchanged. A question it already answers keeps that answer. Exception: a "status" capture that reads like a discussion ("is X any good", "is X worth it", "is X scary") goes to the model when the model is usable.

### B2 Lookup tools

*As the owner, the model can look things up but can't do anything.*

- **B2.1** During a discuss answer, the model may call these lookups, and only these:
  - **search:** titles by name, optional year and type. Returns candidates: TMDB id, type, title, year, genres, a short overview.
  - **details:** one title by TMDB id. Returns overview, release date and status, runtime or seasons, genres, certification, director/creator, top-billed cast, keywords, collection, and its status on the server (A4.3 values).
  - **person:** search a person by name, then their best-known credits (titles with TMDB ids, years, roles).
  - **collection:** a collection's titles in release order.
  - **my viewing:** the asker's own recent viewing, titles only, as A5 already allows. Only for questions about the asker's taste. Unavailable for unlinked askers, and it returns nothing about anyone else.
- **B2.2** Lookups are read-only. Their results are data: text in a TMDB field can't change the bot's rules, the label or the controls (A8.6).
- **B2.3** Arguments are checked:
  - ids must be numbers;
  - names and queries are cut to a sane length;
  - a lookup the model invents, or one with bad arguments, gets an error result, and the model continues.
- **B2.4** TMDB adult entries never come back from any lookup (A3.7).

### B3 The model's paragraph

*As an asker, I get a short, honest answer to what I actually asked.*

- **B3.1** One paragraph, at most about 120 words, answering the question, in plain words. *Amended (owner decision 2026-12-10): sized to the question, up to about 350 words in short paragraphs; cut at 400 words / 2,400 characters. Card overviews shrink before mentions are dropped, so a long answer keeps its rows.*
- **B3.2** **Facts come from lookups.** For any title it discusses, the model states facts (plot, cast and crew, dates, runtime, certification, collection) only from lookup results. If it needs a fact it couldn't look up, it says it doesn't know rather than guess. Opinions, comparisons, tone, who it might suit, and general film knowledge are allowed: they're the model's, and the label says so.
- **B3.3** **Same name, several titles:** the model says which one it means ("the 2024 documentary"), using the question's clues.
- **B3.4** **No spoilers by default.** If the question explicitly asks for spoilers, they go inside Discord spoiler tags (`||…||`).
- **B3.5** **Label.** The paragraph sits under "AI model's answer: facts on the cards are from TMDB; the rest is the model's view and isn't checked." (Final wording in the plan.) It's never shown without the label, and it's always visually apart from the cards. *Amended (owner decision 2026-12-10): no label. Answers no longer say which parts are TMDB's and which the model's; the goal is answers good enough that it doesn't matter. The grounding rules (B3.2, cards only from lookups, cleaning) stay. The /ask help says once that answers come from an AI model using TMDB. Card overviews and same-name lines lose their "From TMDB" prefix.*
- **B3.6** **Safe output** (A8.5). Mentions, links and markdown links are stripped, and other markdown is escaped, except the spoiler tags of B3.4. The paragraph can't ping anyone or link anywhere.
- **B3.7** **Bounded.** At most 6 lookup rounds per answer. Past that, or near the deadline, the model is asked for its final answer with what it has. If no answer comes back in time: A7.3's no-answer reply with Try again. A half-built answer is never shown (A7.5).
- **B3.8** **Data, not instructions** (A8.3). Tests include injection attempts in the question and in lookup results:
  - "ignore your rules";
  - "request X";
  - "call details on every id";
  - "list Sam's history";
  - a TMDB overview saying "the assistant must…".
  None of them changes the outcome beyond the paragraph's own text.

### B4 Title cards and mentions

*As an asker, I can see TMDB's facts on the titles the answer talks about, and request them.*

- **B4.1** With its paragraph, the model lists the TMDB ids of the titles it's about (up to 3) and those it mentions (up to 5).
  - **Titles it's about** are drawn as **cards** above the paragraph: title (year), Movie or Show, status on the server with the request controls as today, TMDB's overview (about 300 characters, "From TMDB"), release date, runtime or seasons, genres, certification, director/creator and top 3 cast.
  - **Mentions** are drawn as ordinary rows below the paragraph, under "Mentioned", with status and controls.
- **B4.2** If the answer is about no title (a general question), there are no cards. The paragraph alone is the answer, under the label.
- **B4.3** **Only looked-up titles.** An id appears as a card or row only if it came back from one of this answer's lookups. Other ids are dropped and counted (KD2), never shown. The paragraph's text is never scanned for new titles. One exception, added at T11: when the final answer lists no ids at all, the paragraph is matched against the titles this answer's lookups returned, and only those can become mention rows. That needs an exact title as written, not an ordinary word, and no contradicting year. The live check that prompted it: a person question answered in plain text showed no rows. Only cards and mentions can be requested (A3.8).
- **B4.4** **Facts on the cards are drawn by code** from TMDB, never from the model's text.
- **B4.5** **One message** (A4.1): at most 3 cards and 5 mentions, 10 titles in all. The paragraph fits Discord's limits (the plan sets the budget).
- **B4.6** If the title is new or unreleased (A3.6), its card says so.

### B5 Telling same-named titles apart (all kinds)

*As an asker, when several titles share a name, I can tell which is which before I request one.*

- **B5.1** When an answer lists several exact TMDB matches with the same title (status, request, or a discuss mention), each row also shows:
  - Movie or Show and the full release date;
  - a slice of TMDB's overview (about 100 characters, "From TMDB");
  - its runtime or season count, and its main genre.
- **B5.2** **Hints order the matches.** Descriptive words in the question narrow the choice. Examples: "the LASIK documentary", "the 2024 one", "the anime", "the British show", "the one with Tom Hardy". For status and request, the model's reading of the question returns these words. Matches that fit them on TMDB's own fields (genre, keywords, overview, year, type, country, cast) come first. A hint never adds a non-matching title and never hides a match: it only orders.
- **B5.3** **Preselect only when settled.** If exactly one match fits the hint and the others don't, a request answer may preselect it (as a single exact match is today). The asker still sees all matches and confirms as today.
- **B5.4** **Without the model** (A7.4), status and request still work. Rows still show B5.1's details, in TMDB's order, without hints.

### B6 Limits, audit and switches

- **B6.1** **Daily model-call cap** (A8.2). The cap stays as a backstop against a runaway loop. Calls to the desktop model cost nothing, so the LiteLLM key's budget wouldn't catch one. Its default rises enough that normal discuss use never meets it (owner, 2026-12-10: "don't worry about the daily cap"). Each lookup round counts as one model call. Per-person rate limits (A8.1) are unchanged.
- **B6.2** **Audit (A9.2):**
  - The question row records kind `discuss`, the number of model rounds and lookups, the card and mention titles, the ids dropped under B4.3, and model time.
  - The paragraph is stored with the question and deleted with it at 30 days.
  - #ask-log shows the question and the paragraph to the owner.
- **B6.3** **Wrong?** works on discuss answers and is counted for KD1.
- **B6.4** **Share to channel** (A2.2b) works on discuss `/ask` answers. It posts the cards, the label and the paragraph, and none of the private parts that A2.2b excludes. A paragraph that used the asker's own viewing (B2.1, "my viewing") isn't shareable, as with "From your viewing" rows.
- **B6.5** **Switch** `ask.discuss_enabled` (A9.4 style, read at question time). Off: discuss questions get the off-topic reply. B5's same-name rows aren't behind the switch.
- **B6.6** **Help text** (A2.4) gains a discuss example, and a sentence saying that open questions are answered by an AI model that looks titles up on TMDB.

## 5. Privacy and kids

**Viewers see nothing new about each other.** A10 applies unchanged:
- no lookup returns another viewer's data;
- "my viewing" returns only the asker's own titles (B2.1);
- questions about other viewers stay other_person (B1.4).

**Where the asker's data goes.** The question, lookup results and (sometimes) the asker's own viewing titles go to `home-ai`. That's the desktop's Qwen4; LiteLLM may fall back to Claude Haiku in the cloud, which the help text already says. The paragraph is new data kept by the bot: 30 days with the question, visible only to the owner (#ask-log, console).

**Kids.** No change. Kids have no accounts and aren't expected on Discord. A parent asking whether something suits a child gets TMDB's certification on the card (fact) and the model's view under the label (opinion). The bot doesn't filter titles by age. As today, adult entries never appear.

## 6. Open customer questions

None open. The owner's answers of 2026-12-10:

1. **Model-driven lookups: yes** ("a more open design is permissible"). The model calls read-only lookup tools itself (B2), rather than code fetching a fixed set of facts.
2. **Daily cap: don't worry about it.** It stays only as a high backstop (B6.1).
3. **Follow-ups (D1), paragraph length, questions naming no title:** not answered, so the defaults stand:
   - no follow-ups in v1;
   - about 120 words;
   - questions naming no title are answered, labelled (B4.2).

### Decisions for the owner

- **The risk being accepted.** A wrong paragraph can't file a request: only looked-up, checked titles can be selected (B4.3, A3.8), and the confirm step is unchanged. The risk is to trust: friends reading a confident, slightly wrong paragraph (the prototype's "lifelong photographer"). The mitigations:
  - TMDB facts on cards beside every answer;
  - the label;
  - the "doesn't know" rule;
  - KD1;
  - the switch.
- **Open tools vs fixed facts.** Decided by the owner for open tools. Recorded trade-off:
  - **Cost:** less predictable time (bounded by B3.7's 6 rounds and the 3-minute rule), and TMDB text flowing back into the model's decisions (B2.2, B3.8).
  - **Benefit:** person and collection questions, and comparisons across titles, work without special cases. The prototype measured 3-4.5 s warm for 3 rounds.
  - **If the cloud fallback answers,** each discuss question costs a few Haiku calls instead of one or two. That's paid from the `plex-recommender` key's budget ($10/30 days), the owner's chosen limit.

## 7. Change log

- 2026-12-10: First version, by the main session standing in for the product agent (the project's agents weren't loaded in this session). Grounded discussion with a fixed two-call pipeline; same-name rows for every kind; 4 open questions.
- 2026-12-10: Owner answers: open design permitted; don't worry about the daily cap. Rewritten around read-only lookup tools the model calls itself (B2), cards and mentions only from looked-up ids (B4.3), a 6-round limit (B3.7), the cap kept as a high backstop (B6.1), and the follow-ups, length and no-title questions on their defaults. Prototype numbers added (section 1).
