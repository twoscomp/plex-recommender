# Sequences

The main flows, one diagram each, with the source files involved. Components and loops are described in [architecture.md](architecture.md); tables in [data-model.md](data-model.md). "write_now" below means one short `BEGIN IMMEDIATE` transaction through `feedback/store.py` `FeedbackStore`; "save_or_queue" means the same, but queued in memory and retried if the DB is busy.

Contents:

1. [Weekly run](#1-weekly-run)
2. [Lifecycle and rotation](#2-lifecycle-and-rotation)
3. [Post-watch DMs and answers](#3-post-watch-dms-and-answers)
4. [Weekly digest](#4-weekly-digest)
5. [Ask bot: from a DM or /ask to the answer](#5-ask-bot-from-a-dm-or-ask-to-the-answer)
6. [Confirm and Seerr request](#6-confirm-and-seerr-request)
7. [Share to channel and Wrong?](#7-share-to-channel-and-wrong)
8. [Pick explanations](#8-pick-explanations)
9. [Owner #ask-log](#9-owner-ask-log)
10. [Identity sync](#10-identity-sync)

## 1. Weekly run

`cli.cmd_serve` wakes at Monday 10:00 (America/Chicago) and calls `cli.run_once(trigger="schedule")`. `recommender run` (trigger `manual`) and `recommender topoff` (trigger `topoff`, pins ignored, caps raised to fill each collection) use the same function.

```mermaid
sequenceDiagram
  autonumber
  participant S as serve loop
  participant R as run_once
  participant DB as engine.db
  participant Arr as Radarr and Sonarr
  participant Src as Tautulli Plex Seerr
  participant T as TMDB
  participant L as LiteLLM home-ai
  participant K as Uptime Kuma
  S->>DB: last live run less than 4 days before the slot?
  alt ran recently
    S->>K: up, skipped
  else run it
    S->>R: run_once trigger schedule
    R->>DB: start_run kind run
    R->>Arr: preflight profiles, root folders, tag ids
    R->>Src: collect plays, library, Arr state, requests, kids labels
    R->>DB: save_snapshot
    R->>Arr: lifecycle update, see section 2
    R->>DB: load seed exclusions and owner blocks and pins
    loop each lane movie, tv, anime_movie, anime_tv
      R->>R: build taste profile from the snapshot
      R->>L: suggest up to 30 titles for this lane
      L-->>R: nominations, cached 6 days
      R->>T: seed recs, discover, trending, new releases
      R->>R: hard filters, score, select with MMR, apply pins
    end
    R->>Arr: add picks with tag recommended
    R->>DB: recommendation rows, one per added pick
    R->>DB: lineage, response archive, weekly baseline
    R->>DB: use up pins, record rule effects
    R->>R: write reports/run-date-runN.md
    R->>DB: finish_run ok with summary JSON
    R-->>S: summary
    S->>K: up, N added
  end
```

Walk-through:

- **Collect** (`collect.py`) builds one JSON snapshot: 730 days of plays resolved to TMDB ids (`ids.py`, cached in `id_map`), library contents, Radarr/Sonarr items with tags, Arr exclusions, Seerr requests and the `maintainerr_keep_kids` titles. The snapshot is stored so the run can be replayed.
- **Rules** (`rules.py`): seed exclusions (kids label, owner seed rules) fail open and the report says what wasn't applied. Blocks fail closed: if they can't be read, the run still computes and reports but adds nothing, and Kuma gets "down".
- **Cycle** (`pipeline.run_cycle`): per lane, `profile.build_profiles` (decayed per-user engagement, user cap, seed titles), `llm.LlmSource.suggestions` (each nomination must resolve on TMDB with a matching year), `discover.discover_lane`, `score.score_lane` (hard filters and weighted features), `score.select` (reserved new-release slot first, then greedy MMR for variety), then `score.apply_pins`. Caps per week: 3 movies, 2 shows, 1 anime movie, 1 anime show (`config.DEFAULT_LANES`).
- **Act** (`act.add_picks`): skips titles already in Radarr/Sonarr; shows get season 1 only; Asian live action also gets the `asia` tag.
- **Record** (`lineage.record_lineage`, `archive.record_run`, `lineage.record_baseline`, `cli._owner_rules_after`): best effort. A failure here is written into the report and never fails a run that already added titles.
- **Afterwards**, the console notices the new `run` row: `digest_post` posts the digest (section 4) and `explain_batch` writes explanations (section 8).

## 2. Lifecycle and rotation

`lifecycle.update` runs inside every run, before picking, over every `recommendation` row. Each status change and its `recommendation_event` row commit together, and the write lock is never held across an Arr call.

```mermaid
sequenceDiagram
  autonumber
  participant LC as lifecycle.update
  participant DB as engine.db
  participant Rad as Radarr
  participant Son as Sonarr
  participant Snap as snapshot
  LC->>DB: read all recommendation rows
  loop each pick
    alt not imported yet
      LC->>Snap: has Radarr file, or Sonarr episode files?
      alt file found
        LC->>DB: status imported, imported_at
      else added more than 30 days ago
        LC->>DB: status failed_download
      end
    end
    alt imported and within 60 days of import
      LC->>Snap: finishes since import
      opt movie at 50 percent, or one viewer finished half of season 1
        opt a show
          LC->>Son: monitor all seasons and search
          Note over LC,Son: transient failure leaves it imported, retried next run
        end
        LC->>DB: status converted
      end
    else imported and window over
      LC->>DB: status not_converted
    end
  end
  LC->>LC: rotate, newest 10 imported picks per lane keep the tag
  LC->>Rad: older movies lose recommended, gain recommended-past
  LC->>Son: older shows lose recommended, gain recommended-past
```

Kometa's collections follow the `recommended` tag (`sync_mode: sync`), so rotation is what takes a title out of "The twosclub Collection". Maintainerr's normal rules delete unwatched titles later; the `recommendation` row stays, so the engine never re-adds a deleted pick. Statuses: `added`, `imported`, `converted`, `not_converted`, `failed_download`. Windows: `lifecycle.conversion_window_days` (60), `lifecycle.download_grace_days` (30), `output.collection_size` (10).

## 3. Post-watch DMs and answers

Three loops cooperate: `tautulli_poll` records finishes, `dm_send` decides and sends, and the button handler stores answers. Code: `feedback/watch.py`, `feedback/schedule.py`, `feedback/dm.py`, `feedback/store.py`.

```mermaid
sequenceDiagram
  autonumber
  participant P as tautulli_poll
  participant Tau as Tautulli
  participant DB as engine.db
  participant D as dm_send
  participant Bot as Discord bot
  participant V as Viewer
  P->>Tau: history of the last 2 days past the row cursor
  P->>P: movie watched, or last aired episode of a season
  P->>DB: watch_event new, or ineligible if kids, rec_id if a pick
  D->>DB: new events, links, opt-outs, prompts in the last 7 days
  D->>D: schedule.decide
  D->>DB: drop too old, opted out, kids, unlinked after 24 h
  D->>DB: claim, event new to prompted, prompt sending, cap re-counted
  D->>Bot: open DM and send text, poster and buttons
  alt delivered
    D->>DB: prompt sent, answerable for 7 days
  else Forbidden or NotFound
    D->>DB: prompt undeliverable, never retried
  else unknown outcome
    D->>DB: stays sending, counted, never retried
  end
  V->>Bot: Loved it, It was OK or Not for me
  Bot->>D: handler for dm custom_id
  D->>DB: save_or_queue feedback row, latest answer wins
  D->>Bot: edit the DM to show the answer
  opt Stop these, Not me, Turn back on
    D->>DB: write_now opt-out state and dm_event together
  end
```

Rules worth knowing:

- Only finishes after the launch time (`kv` `dm_launch_at`) count; one event per person per movie or season, ever.
- The poller records nothing until the kids list has loaded once (fail closed).
- `schedule.decide`: no DM for a finish more than 24 h old, none during quiet hours (22:00 to 09:00 Chicago), at most `discord.dm_cap_per_7d` (2) per person per 7 days, only to linked viewers (and only the allowlist, if `dm_allowlist` is set).
- The first DM to a Discord user for a Plex account carries "Not me". "Not me" flags the link for the owner; "Turn back on" only undoes Stop.
- With `ask.dm_hint` on, a linked viewer's next delivered DM carries a one-line pointer to the ask bot, once per person (`kv` `ask_dm_hint:`).
- A text reply to a post-watch DM is a question for the ask bot (section 5), not feedback.
- `dm_expire` removes buttons after `discord.dm_answer_days` (7).

## 4. Weekly digest

One public post per qualifying run: `kind='run'`, `status='ok'`, trigger `schedule` or `manual`, at least one pick added, finished after `kv` `digest_launch_at`. Code: `feedback/digest.py` (`DigestService`), `feedback/digest_render.py`, `reasons.py`.

```mermaid
sequenceDiagram
  autonumber
  participant DP as digest_post
  participant DB as engine.db
  participant Bot as Discord bot
  participant Ch as digest channel
  participant V as Viewer
  participant DE as digest_edit
  participant DS as digest_status
  participant Plex as Plex
  DP->>DB: qualifying runs with no posted digest
  DP->>DB: claim digest row, fix each pick reason, attempted_at now
  alt within 120 s of attempted_at
    DP->>Ch: send with nonce dgRUN
  else past the nonce window
    DP->>Ch: read history since attempted_at for our message
    alt found
      DP->>DB: adopt that message
    else none
      DP->>Ch: new send, new attempted_at
    end
  end
  DP->>DB: digest posted, closes in 14 days, run_followup digest
  V->>Ch: picks Your take on one title
  Ch->>Bot: dg select
  Bot->>DB: save_or_queue feedback source digest, digest dirty
  Bot-->>V: private confirmation with change buttons
  DE->>DB: dirty digests, at most one edit per 60 s
  DE->>Ch: edit counts, never names
  DS->>Plex: is each pick in the library yet?
  DS->>DB: digest_pick coming, playable or not_coming
  DE->>Ch: at closes_at, remove controls, freeze counts
```

Notes:

- Exactly once: the row is claimed first (`digest.run_id` is UNIQUE); the same nonce is only re-sent inside `NONCE_WINDOW_S` (120 s) of `attempted_at`; past it the channel history is searched and an existing post is adopted. If the history can't be read, nothing is sent.
- Reasons are fixed at post time in `digest_pick.reason` ("Because A, B and 4 others finished X", `reasons.pick_reason`). Counts on the post never carry names (console-feedback M6.11). The owner-only #ask-log does show names (section 9).
- Failures go to `run_followup`, the run's report and a `/healthz` sticky (`health_digest_failed`).

## 5. Ask bot: from a DM or /ask to the answer

Anyone in the guild can DM the bot or use `/ask` (all replies ephemeral). Code: `console/bot.py`, `ask/service.py` (`AskService.on_dm`, `on_slash`, `_question`), `ask/router.py`, `ask/people.py`, `ask/store.py`, `ask/answer.py`, `ask/model.py`, `ask/resolve.py`, `ask/status.py`, `ask/render.py`.

```mermaid
sequenceDiagram
  autonumber
  participant U as Asker
  participant Bot as Discord bot
  participant A as AskService
  participant DB as engine.db
  participant B as build_answer
  participant M as LiteLLM home-ai
  participant T as TMDB
  participant Se as Seerr
  U->>Bot: DM text, or /ask question
  Bot->>A: on_dm or on_slash
  alt ask.enabled off or over 500 characters
    A-->>U: one fixed line, no row
  else
    A-->>U: loading line, the first call
    A->>Bot: DM only, is the author a guild member?
    A->>A: access list, then People.asker link state
    A->>A: router, can code answer without the model?
    A->>DB: write_now claim_question, limits and model-call cap
    alt limited
      A-->>U: edit to try again at a time
    else claimed
      A->>B: build_answer under the question deadline
      opt needs the model
        B->>M: parse the question
        M-->>B: kind and target title
        opt list or recommendation
          B->>T: resolve target and its collection
          B->>M: suggest up to 15 titles with notes
        end
      end
      B->>T: resolve every title to exactly one TMDB entry
      B->>Se: status of each title and the asker quota
      B-->>A: Answer with rows, labels, requestable set
      A->>DB: write_now finish_question if still started, save ask_title
      A-->>U: edit the loading line into the answer
    end
  end
```

Walk-through:

- **Who asks** (`ask/people.py`): the `identity` row for the Discord id gives the link state. Only `linked` (exactly one Seerr user with that Plex id, no open flag) can request. The Seerr user is found only from the identity row's Plex id, never from the question.
- **Router** (`ask/router.py`): help, my requests, request X, is X on Plex, "request those" and questions about another person are answered without the model. Status and request lookups fall through to the model only when there's no exact TMDB match.
- **Claim** (`ask/store.claim_question`): per-person limits (`ask.per_10min`, `ask.per_day`, or `ask.owner_per_day`) and the server-wide `ask.model_calls_per_day`, counted and inserted in one transaction. Past the cap, questions still get their no-model answer.
- **Model** (`ask/model.py`): two calls at most, sharing one deadline (`ask.timeout_s`, 175 s) and `ask.concurrency` slots. The question is passed as data; output is validated strictly; notes are cleaned to one plain line. The model sees only the asker's own history.
- **Answer** (`ask/answer.py`): names that don't resolve are dropped and counted (K2 on `/ask`). Statuses come from Seerr; a title Seerr didn't answer for reads "status unknown", never "Not on Plex", and then there are no request controls. At most `ask.max_titles` (10) titles.
- **Finish** is compare-and-set: an answer that arrives after a stale sweep closed the question is discarded and the asker gets "no answer" with Try again.
- "request X" with exactly one requestable match goes straight to the confirm step (section 6). Controls expire after `ask.answer_minutes` (30).

## 6. Confirm and Seerr request

Clicks on an answer carry `ak:<ask_id>:<action>[:<arg>]`. Every click is acknowledged within 3 s, and only the asker's clicks count. Code: `ask/service.py` (`request_action`, `_confirm_view`, `_confirm_and_file`, `_file`), `ask/store.py`, `clients/seerr.py` `SeerrAsk`, `ask/followup.py`.

```mermaid
sequenceDiagram
  autonumber
  participant U as Asker
  participant Bot as Discord bot
  participant A as AskService
  participant DB as engine.db
  participant Se as Seerr
  participant F as ask_followup
  U->>Bot: choose titles in the select
  Bot->>A: ak sel
  A->>A: requests_enabled, not expired, asker still linked to the same Plex id
  A->>DB: write_now open_confirm, only requestable rows of this answer
  A->>Se: quota of the asker Seerr user
  A-->>U: confirm step, request as, titles, seasons, quota
  U->>Bot: Confirm
  Bot->>A: ak ok
  A->>DB: write_now take_confirm, open to confirmed once
  A->>A: re-check switches and link
  A->>Se: quota again and each title status again
  loop each title still requestable
    A->>DB: write_now ask_request filing, before anything is sent
    A->>Se: POST request with X-Api-User of the asker, no retry
    Se-->>A: approved, pending, refused, or no reply
    A->>DB: save_or_queue outcome on the ask_request row
  end
  A-->>U: confirm message edited into the results
  F->>DB: rows unknown, or filing too long
  F->>Se: the asker own requests since the attempt
  F->>DB: filed, refused or failed, never overwritten twice
```

Rules:

- Nothing is filed before Confirm. A forged select value can't add a title: `open_confirm` accepts only titles of that answer's stored `ask_title` set that were offered as requestable.
- Every Seerr request carries the admin key plus `X-Api-User: <the asker's Seerr id>`, never `userId` or `ignoreQuota`, never retried. So the asker's own quota and auto-approve apply. There's no bot cap on requests: Seerr's quota is the limit (owner decision).
- TV requests ask only for aired seasons not already present, and never more seasons than the asker confirmed.
- If quota or status can't be read at Confirm, nothing is filed (fail closed).
- A refusal that means the request couldn't be attributed to the asker (`user_unusable`, `wrong_user`, `permission`) sets the `/healthz` sticky `health_ask_seerr`, held 24 h or until that user files successfully 15+ min later.
- Cancel (`ak no`) marks the confirm cancelled and edits the message in place.

## 7. Share to channel and Wrong?

Both edit the clicked button in place (`render.restyle`: "Shared ✓", "Flagged, thanks"); if that edit fails, a short private follow-up says the same. Code: `ask/service.py` `_share`, `_wrong`, `_mark`.

```mermaid
sequenceDiagram
  autonumber
  participant U as Asker
  participant Bot as Discord bot
  participant A as AskService
  participant DB as engine.db
  participant Ch as Channel
  U->>Bot: Share to channel on a /ask answer
  Bot->>A: ak share
  A->>A: slash answer, shareable kind, bot can send here
  A->>DB: write_now kv ask_shared mark, once per answer
  A->>Ch: public copy, question, target line, titles, statuses, AI label
  alt Forbidden or HTTP error
    A->>DB: remove the mark
    A-->>U: private line, can't post here
  else posted
    A-->>U: button becomes Shared
  end
  U->>Bot: Wrong?
  Bot->>A: ak wrong
  A->>DB: write_now ask.wrong_at, once per answer, up to 7 days
  A-->>U: button becomes Flagged
```

The shared copy never includes the quota, controls, the Seerr name, history rows or links, and pings nobody. Share is offered only on `/ask` answers of kind list, recommend, status or request (`render.SHARE_KINDS`). Wrong? feeds K4 on the console's `/ask` page; it stays open 7 days, longer than the request controls.

## 8. Pick explanations

The console's why page shows a written "why it was picked" plus a labelled "About the film". Two paths fill the same queue: the page itself (on demand) and the post-run batch. One worker drains it, one model call at a time. Code: `console/views_explain.py`, `explainer/service.py`, `explainer/facts.py`, `explainer/prompt.py`, `explainer/generate.py`, `explainer/render.py`, `explainer/check.py`, `explainer/store.py`.

```mermaid
sequenceDiagram
  autonumber
  participant O as Owner browser
  participant W as why page
  participant Q as ExplainService queue
  participant EB as explain_batch
  participant EW as explain_work
  participant DB as engine.db
  participant M as LiteLLM home-ai
  O->>W: GET the why page
  W->>DB: explain dict, TMDB cache, current explanation
  alt current explanation for these facts
    W-->>O: page with the text
  else none or stale
    W-->>O: page with facts and a placeholder
    O->>W: POST explanation write
    W->>Q: request on_demand, high priority
    loop every 3 s up to 75 s
      O->>W: GET explanation fragment
    end
  end
  EB->>DB: live run finished within batch_window_h?
  EB->>Q: request batch for picks without a current explanation
  EW->>Q: next unit
  EW->>DB: build facts and hash
  EW->>DB: write_now claim_attempt under the daily limit
  EW->>M: why call with tokens only
  EW->>EW: render tokens, run grounding checks
  opt withheld
    EW->>M: one corrective retry with the reasons
  end
  EW->>M: About call unless switched off
  EW->>DB: write_now save explanation, finish attempt
```

Rules:

- The model writes connecting words plus tokens (`{pick}`, `{seed1_finished}`, ...). Code renders every title, number and name; viewer sentences are appended by code. `check.py` withholds any why part whose free text contains people words, numbers, capitalised words outside an allowlist or unsupported claims.
- Only complete, checked text is stored. A withheld why part is stored as withheld and counted (X2 on `/explanations`); no answer stores nothing and the page offers Try again.
- An explanation is current when its `facts_hash` (the engine part of the facts) and `prompt_version` match. Rewrite queues a new unit; a failed rewrite never hides the earlier good text.
- Limits: `explain.daily_limit` units per Chicago day (at most 100); per pick and batch window at most 2 units.
- The batch upserts `run_followup` kind `explain` (shown on the run page and in Monday's report check).

## 9. Owner #ask-log

An owner-only Discord channel (`ask.log_channel_id`; config refuses the digest channel). Code: `ask/asklog.py` `AskLog`.

```mermaid
sequenceDiagram
  autonumber
  participant L as ask_log
  participant DB as engine.db
  participant Ch as owner-only ask-log
  participant PR as ask_log_prune
  L->>DB: read cursors ask_log q, r, f from kv
  opt first pass ever
    L->>DB: set cursors to the newest rows, no backlog
  end
  L->>DB: questions past cursor q, finished or held 15 min
  L->>DB: requests past cursor r, finished or held 15 min
  L->>DB: feedback past cursor f by updated_at and id, settled 120 s
  L->>L: one compact line each, escaped, batched under 2000 characters
  L->>Ch: send with mentions off
  L->>DB: write_now advance the cursors
  PR->>Ch: delete own messages older than ask.question_days
```

Each question (DM or `/ask`, any outcome), each finished request and each viewer answer (post-watch DMs and digest buttons, including changed answers) gets one line. People appear by Discord name and linked Plex name, never by Discord id. Digest answers carry viewer names here only, by owner decision (T23b, 2026-12-04); the public digest never shows them. A feedback row is posted only once it has settled (120 s old and nothing queued), because `updated_at` is taken before a write that may sit in the retry queue. Deleting log lines after `ask.question_days` keeps question text in Discord no longer than in the database.

## 10. Identity sync

DMs, digest answer attribution and ask-bot requests all depend on knowing which Discord user owns which Plex account. Code: `feedback/identity.py`, `console/views_identity.py`.

```mermaid
sequenceDiagram
  autonumber
  participant IS as identity_sync
  participant Se as Seerr
  participant DB as engine.db
  participant O as Owner
  participant IP as identity page
  IS->>Se: users with Plex account and Discord id setting
  IS->>IS: refuse unclear cases, several ids, shared ids
  IS->>DB: write_now identity upserts, seerr flags, coverage
  Note over IS,DB: a pass that would drop most links holds them 24 h and flags them
  O->>IP: search guild members, Link or Unlink
  IP->>DB: write_now manual link with manual_lock
  Note over IS,DB: the sync never changes a manual_lock row
```

Every unclear case stays unlinked and flagged for the owner, because a wrong link would DM one friend about another friend's viewing. Held links and unreadable Seerr users turn `/healthz` 503.
