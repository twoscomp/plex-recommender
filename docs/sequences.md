# Sequences

The main flows, one diagram each, with the source files involved. Components and loops are described in [architecture.md](architecture.md); tables in [data-model.md](data-model.md). "write_now" below means one short `BEGIN IMMEDIATE` transaction through `feedback/store.py` `FeedbackStore`; "save_or_queue" means the same, but queued in memory and retried if the DB is busy.

Contents:

1. [Weekly run](#1-weekly-run)
2. [Lifecycle and rotation](#2-lifecycle-and-rotation)
3. [Post-watch DMs and answers](#3-post-watch-dms-and-answers)
4. [Abandoned shows](#4-abandoned-shows)
5. [Weekly digest](#5-weekly-digest)
6. [Ask bot: from a DM or /ask to the answer](#6-ask-bot-from-a-dm-or-ask-to-the-answer)
7. [Confirm and Seerr request](#7-confirm-and-seerr-request)
8. [Share to channel and Wrong?](#8-share-to-channel-and-wrong)
9. [Pick explanations](#9-pick-explanations)
10. [Owner #ask-log](#10-owner-ask-log)
11. [Identity sync](#11-identity-sync)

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
- **Afterwards**, the console notices the new `run` row: `digest_post` posts the digest (section 5) and `explain_batch` writes explanations (section 9).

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

Kometa's collections follow the `recommended` tag (`sync_mode: sync`), so rotation is what takes a title out of "The twosclub Collection". Maintainerr's normal rules delete unwatched titles later; the `recommendation` row stays, so the engine never re-adds a deleted pick. Statuses: `added`, `imported`, `converted`, `not_converted`, `failed_download`. Windows: `lifecycle.conversion_window_days` (60), `lifecycle.download_grace_days` (7, counted from the home release if that's later; a title not out yet never fails), `output.collection_size` (10).

A pick that fails is unmonitored and moved from `recommended` to `recommended-failed` (never deleted), and its lane gets a replacement in that run (at most `lifecycle.replace_failed_per_lane`, 2). Right after the adds, the run also waits up to `lifecycle.grab_check_minutes` (5) for their searches: a released title whose search finished with nothing in the queue (delay-pending counts) and no `grabbed` event is swapped at once for the lane's next-best candidate (at most `lifecycle.grab_retries_per_lane`, 2; lineage outcome `replacement`). If no pick of the run got a grab, nothing is swapped (an indexer or download-client outage looks the same). Swapped-at-once picks are left out of the digest (`swap.py`, usage tuning 2026-12-22).

## 3. Post-watch DMs and answers

Three loops cooperate: `tautulli_poll` records movie finishes and TV episode progress, `dm_send` decides and sends, and the button handler stores answers. Code: `feedback/watch.py` (`WatchPoller.poll`, `_episode`, `apply_episode`), `feedback/shows.py`, `feedback/shows_store.py`, `feedback/schedule.py`, `feedback/dm.py`, `feedback/store.py`.

A movie is asked about when it's finished. A TV or anime show is asked about once per person per show, a few episodes in; finishing a season is no longer a DM but an owner-only quiet signal (tv-feedback, from schema v8). The first diagram is the poller, the second the DM.

```mermaid
sequenceDiagram
  autonumber
  participant P as tautulli_poll
  participant Tau as Tautulli
  participant T as TMDB
  participant DB as engine.db
  P->>Tau: history of the last 2 days past the row cursor
  loop each new row
    alt movie watched
      P->>P: event new, or ineligible if kids, rec_id if a pick
    else episode watched, season 1 or more, not live
      P->>T: show details, cached a day
      opt first sight of this person and show
        P->>Tau: earlier plays of this show by this person, once
        P->>P: start season and threshold, fixed from now on
      end
    end
  end
  P->>DB: write_now, one transaction for the whole pass
  Note over P,DB: the steps below share that transaction, with the cursor
  opt episodes reach the threshold after go-live
    P->>DB: show_progress reached, watch_event tv season 0
  end
  opt a season finished after go-live
    P->>DB: quiet_signal finished_season, no DM
  end
```

```mermaid
sequenceDiagram
  autonumber
  participant D as dm_send
  participant DB as engine.db
  participant Bot as Discord bot
  participant V as Viewer
  D->>DB: new events, links, opt-outs, prompts in the last 7 days
  D->>D: schedule.decide
  D->>DB: drop too old, opted out, kids, unlinked after 24 h
  D->>DB: claim, event new to prompted, once per show, cap re-counted
  D->>Bot: open DM and send text, poster and buttons
  alt delivered
    D->>DB: prompt sent, answerable for 7 days
  else Forbidden or NotFound
    D->>DB: prompt undeliverable, never retried
  else unknown outcome
    D->>DB: stays sending, counted, never retried
  end
  V->>Bot: Loved it or Loving it, OK, Not for me
  Bot->>D: handler for dm custom_id
  D->>DB: save_or_queue feedback row, latest answer wins
  D->>Bot: edit the DM to show the answer
  opt Stop these, Not me, Turn back on
    D->>DB: write_now opt-out state and dm_event together
  end
```

How a show is counted (`feedback/shows.py`, tv-feedback spec TF1):

- An episode counts when Tautulli marks it watched (`watched_status` 1), it isn't live, and its season is 1 or more. Each counted episode goes into `episode_watch`; a rewatch or a rescanned row counts once, and only a play new to `episode_watch` has live effects.
- The first time the poller sees a (person, show) pair it makes one `Tautulli.show_history` call for that person's earlier plays of the show (up to this play). Those set the **starting season** (season of the earliest counted episode) and the **threshold**: 3 episodes, or 2 if the starting season has 6 or fewer; if it's airing and fewer have aired, the number aired, never below 2 (`shows.threshold`, from TMDB's `last_episode_to_air`). Both are fixed at first sight. A failed lookup is transient: the cursor stops before that row and the pass retries.
- Plays before go-live (`kv` `tv_feedback_launch_at`) count toward progress only. A pair already at the threshold from those plays becomes `past_at_launch` and is never asked.
- At the threshold after go-live the pair becomes `reached` and gets a `watch_event` with season 0, unless `show_prompt_blocked` finds any prompt or event for that person and show (including old per-season ones). From `abandoned` (a comeback) the abandoned signal is withdrawn and the prompt follows (`shows.ASK_AFTER_COMEBACK`).
- Season finishes after go-live (the final episode, or the last aired one) write `quiet_signal` `finished_season`. On the first pass of v8 code, old TV `watch_event` rows are copied into `quiet_signal` as `switchover` finishes, in the same transaction that sets `tv_feedback_launch_at`.
- Progress and signals are recorded for every Plex account; DMs still only go to linked viewers.

Rules worth knowing for the DM:

- Only finishes after the launch time (`kv` `dm_launch_at`) count; one event per person per movie, or per show, ever (`watch_event`'s key).
- The poller records nothing until the kids list has loaded once (fail closed). A kids-labelled show's threshold event is written `ineligible`.
- `schedule.decide`: no DM for an event more than 24 h old (for a show, the 24 h run from the episode that reached the threshold), none during quiet hours (22:00 to 09:00 Chicago), at most `discord.dm_cap_per_7d` (2) per person per 7 days, only to linked viewers (and only the allowlist, if `dm_allowlist` is set). A show prompt dropped by these limits is still that show's one prompt.
- `DmService._claim` re-checks once per show: a TV event is dropped (`once_per_show` in the log) if the person already has a prompt for another season of that show. That covers an old per-season event still pending at go-live (sent with the old wording, then it blocks the show prompt), and two old pending seasons.
- Wording (`dm.prompt_text`, `labels_for`): movies and old season prompts say "You finished *X* on twosclub. How was it?" with Loved it / It was OK / Not for me; show prompts say "You've started *X* on twosclub. How is it so far?" with Loving it / It's OK / Not for me. The button ids and stored answers are the same, so scoring sees no difference.
- The first DM to a Discord user for a Plex account carries "Not me". "Not me" flags the link for the owner; "Turn back on" only undoes Stop.
- With `ask.dm_hint` on, a linked viewer's next delivered DM carries a one-line pointer to the ask bot, once per person (`kv` `ask_dm_hint:`).
- A text reply to a post-watch DM is a question for the ask bot (section 6), not feedback.
- `dm_expire` removes buttons after `discord.dm_answer_days` (7).

## 4. Abandoned shows

A viewer who tries a show and stops below the threshold is recorded as **abandoned**: an owner-only `quiet_signal`, never a DM, no effect on the DM limits (tv-feedback TF3). The `show_quiet` loop runs every 6 h (first pass 20 min after start). Code: `feedback/quiet.py` `QuietPass.run`, `feedback/shows.py` (`abandon_clock`, `abandon_due`, `caught_up`), `feedback/shows_store.py` `mark_abandoned`, `clients/tmdb.py` `tv_season`, `clients/plex.py` `existing_keys`.

```mermaid
sequenceDiagram
  autonumber
  participant Q as show_quiet
  participant DB as engine.db
  participant Plex as Plex
  participant T as TMDB
  Q->>DB: watching pairs, live, below threshold, idle 21 days, no season finished
  Q->>Q: pairs without a numeric Plex key are skipped, unverified
  Q->>Plex: existing_keys for the rest, one batch
  Note over Q,Plex: a show that left the server is skipped, no signal
  loop each pair still on the server
    Q->>T: starting season episodes and air dates, cached a day
    Q->>Q: clock from the later of last episode and next unwatched air date
    alt next episode not aired, or caught up
      Q->>Q: waiting, check again next pass
    else clock past 21 days
      Q->>Q: due
    end
  end
  Q->>DB: write_now mark_abandoned, compare-and-set per pair
  Note over Q,DB: state abandoned plus quiet_signal abandoned in one transaction
```

Walk-through:

- **Candidates** are `show_progress` rows in state `watching` with at least one episode after go-live (`live_at`), 1 to threshold-1 episodes, a last episode at least 21 days old, and no finished-a-season signal (a viewer who finished a season is waiting for more, not dropping it).
- **On the server**: a pair with no numeric Plex key can't be checked and is skipped (fails closed, counted `unverified`). The rest are checked in one batched Plex call before any TMDB call. A failed Plex call fails the pass.
- **The clock** (owner decision 3, plan §2.5): the next unwatched episode is the lowest-numbered starting-season episode missing from `episode_watch`. If there is none, or it has no air date or one in the future, the viewer is caught up or in a break: no signal. Otherwise the 21 days start at the later of the last counted episode and that air date (Chicago start of day). If TMDB doesn't know the season, the clock starts at the last episode and `shows.caught_up` decides from the show details.
- **Write**: `mark_abandoned` only moves a pair still `watching` with the same `last_at` and episode count it checked, so an episode that arrived during the network calls wins. It records `episodes`, `threshold`, the starting season and the last episode's time.
- **Failures**: one pair's TMDB failure skips it until the next pass; if every checked pair failed, the pass raises, the supervisor backs off and `/healthz` reports the loop stale after 13 h. Logs carry counts only.
- **Coming back**: if the viewer later reaches the threshold, the poller moves the pair to `reached`, sets `withdrawn_at` on the signal and writes the show prompt (section 3).

## 5. Weekly digest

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
- Reasons are fixed at post time in `digest_pick.reason` ("Because A, B and 4 others finished X", `reasons.pick_reason`). Counts on the post never carry names (console-feedback M6.11). The owner-only #ask-log does show names (section 10).
- Failures go to `run_followup`, the run's report and a `/healthz` sticky (`health_digest_failed`).

## 6. Ask bot: from a DM or /ask to the answer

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
- "request X" with exactly one requestable match goes straight to the confirm step (section 7). Controls expire after `ask.answer_minutes` (30).

## 7. Confirm and Seerr request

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

## 8. Share to channel and Wrong?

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
    A-->>U: private line, cannot post here
  else posted
    A-->>U: button becomes Shared
  end
  U->>Bot: Wrong?
  Bot->>A: ak wrong
  A->>DB: write_now ask.wrong_at, once per answer, up to 7 days
  A-->>U: button becomes Flagged
```

The shared copy never includes the quota, controls, the Seerr name, history rows or links, and pings nobody. Share is offered only on `/ask` answers of kind list, recommend, status or request (`render.SHARE_KINDS`). Wrong? feeds K4 on the console's `/ask` page; it stays open 7 days, longer than the request controls.

## 9. Pick explanations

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

## 10. Owner #ask-log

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

## 11. Identity sync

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
