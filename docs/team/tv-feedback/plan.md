---
feature: post-watch feedback timing for TV and anime shows
status: APPROVED by the owner 2026-12-05 (decisions 1, 2, 4 as defaulted; decision 3 changed to the alternative, see §7)
owner of this file: technical agent
inputs: docs/team/tv-feedback/spec.md (draft 2026-12-05, open questions answered with the spec's defaults, see §7), console-feedback spec and plan §2.5, the code at 50cf8dc (schema v7)
---

# Plan: TV and anime post-watch feedback (tv-feedback)

The three open questions in spec §6 are planned with the spec's defaults: (1) quiet signals come from every Plex account; (2) present-tense buttons for shows, past tense for movies; (3) a viewer who comes back after abandoning a show is asked at the threshold, and the abandoned signal is withdrawn. §2.9 says where each default lives, so the owner can still change it.

## 1. Approach

**Console only, one additive migration (v8), the engine untouched.** The Tautulli poller in the console (`feedback/watch.py`) already reads every counted play every 10 minutes. It gains per-person, per-show episode progress for TV and anime. Reaching the threshold produces the show's one prompt event, which goes through the **existing** DM pipeline unchanged (`schedule.decide`, `DmService._claim`, the cap, quiet hours, 24 h timeliness). Season finishes and drops become rows in a new `quiet_signal` table, which only the owner console reads. The scoring that consumes quiet signals is console-feedback T35 (not built). This plan stores the signals and provides one tested reader that T35 calls (§2.7). It doesn't change scoring.

**How the show prompt reuses the pipeline:** a show prompt is a `watch_event` and `prompt` row with `media_type = 'tv'` and **`season = 0`**. For TV, season 0 is never a real key (specials don't count and never create an event). So the existing primary key `(plex_user_id, media_type, tmdb_id, season)` already gives "at most one show prompt per person per show, ever" (TF2.1). This includes events that were dropped by the limits or were undeliverable, because a `watch_event` row is never re-created.

### Alternatives rejected

| Alternative | Why not |
|---|---|
| **Full Tautulli backfill at go-live** (read all ~14k TV/anime history rows, resolve every show, compute progress for every pair) | It works (3 pages of 5,000 rows, verified counts), but it's a one-off job with resumable state, a burst of TMDB lookups for shows nobody watches again, and a long first pass. Only pairs with an episode after go-live can ever prompt or be abandoned (TF1.5, TF3.5). So the **lazy per-pair lookup** (§2.3) gets the same answer for the pairs that matter, with one small Tautulli call per new pair. |
| **Episode counts from the engine's weekly snapshot** | The snapshot is up to 7 days old and limited to `history.days` (730). Any play between the snapshot and go-live would be missed, and the console would depend on the engine's run timing. |
| **Counting episodes in memory per pass, with no per-episode table** | The poller reads incrementally (a `row_id` cursor plus a 2-day window, with rescans). Without persisted episodes, a rewatch or a rescanned row would be counted twice ("watched twice counts once", TF1.1), and a restart would lose progress. |
| **A separate show-prompt table and a separate scheduler** | It would duplicate the cap, quiet hours, priority, claim/CAS and first-contact logic that already passed review. With `season = 0` the scheduler doesn't change at all. |
| **A `kind` column on `watch_event` / `prompt`** | The primary key and the `UNIQUE` can't change without rebuilding tables that are deployed and frozen. A new column also wouldn't make "once per show" a key constraint. |
| **Copying old season finishes into `quiet_signal` inside the v8 migration** (TF7.3) | It would work, but it would put data rules into a DDL migration that freezes when deployed. Done instead in code on the first pass after go-live (idempotent, through the unique index), together with setting the go-live time. |
| **The abandoned check in the engine's Monday run** | That's weekly, so TF3.6's "within a day" would fail. The console already holds Plex and TMDB clients and the tables. |

## 2. Design

### 2.1 Modules

| Module | Change |
|---|---|
| `db.py` | `SCHEMA` v8 (§2.2). v4–v7 are untouched. |
| `feedback/shows.py` (new) | Pure rules: `threshold(details, start_season)`, `aired_in_season(details, season)`, `caught_up(details, start_season, episodes_in_start_season)`, `ProgressUpdate` decisions (new pair, count, reached, past at go-live, comeback), the abandoned decision `abandon_due(row, now)`. No DB, no clock, no network. Constants: `BASE_THRESHOLD = 3`, `SHORT_SEASON_MAX = 6`, `SHORT_THRESHOLD = 2`, `MIN_THRESHOLD = 2`, `ABANDON_DAYS = 21`, `ASK_AFTER_COMEBACK = True` (Q3). `abandon_clock(last_at, season_episodes, watched, now)`: the clock start per decision 3 (§2.5). |
| `feedback/shows_store.py` (new) | Write helpers that take a `conn` and never commit (run inside `FeedbackStore.write_now`): `add_episodes`, `upsert_progress` (recomputes counts from `episode_watch`), `record_quiet`, `withdraw_abandoned`, `switchover_copy`, `show_prompt_blocked`. A read helper `quiet_inputs` (§2.7). |
| `feedback/watch.py` | Episode rows go to the new progress path (§2.3). Season finishes write `quiet_signal`, not `watch_event`. The threshold writes the `season = 0` event. Movies are unchanged. The go-live key `tv_feedback_launch_at` and the switchover copy are written on the first pass. `REFLAG` also covers `show_progress` and `quiet_signal`. |
| `clients/tmdb.py` | `tv_season(tmdb_id, season)`: `/tv/{id}/season/{n}` (episode numbers and `air_date`), cached at most a day, `{}` on 404 (like `tv_status`). Used only by the abandoned pass (decision 3). |
| `clients/tautulli.py` | `show_history(user_id, grandparent_rating_key)`: paged `get_history` with `grouping=0, include_activity=0`, filtered by user and show (filter verified on v2.18.2, §6). |
| `feedback/quiet.py` (new) | `QuietPass.run()`: the abandoned check, a supervised loop `show_quiet` every 6 h (§2.5). |
| `feedback/dm.py` | Show wording and buttons for `season == 0` TV prompts. Answer labels per kind. Once-per-show guard in `_claim` (§2.6). |
| `ask/asklog.py` | The owner-only #ask-log shows a show answer with the show labels ("Loving it"). It still reads only `feedback`, never `quiet_signal`. |
| `console/main.py`, `console/health.py` | The `show_quiet` loop, and its age limit (13 h, two missed passes) in `LOOP_MAX_AGE`. |
| `console/views_feedback.py`, `templates/feedback.html` | TF8.1 weekly numbers, and a "Quiet signals" list (TF8.2, §2.8). |
| `explain.py`, `templates/picks_why.html` (or `_explanation` partial) | The pick page lists quiet signals apart from answers (TF8.2). |
| `console/graph.py` | The viewer → pick "finished" edge also comes from `finished_season` signals. `season = 0` TV events aren't finishes. |

### 2.2 Schema v8 (console; additive)

```sql
-- v8: tv-feedback (console; additive). v7 is frozen from the discord-ask deploy (1458878).
CREATE TABLE episode_watch (                -- distinct counted episodes per person per show (TF1.1)
    plex_user_id    INT  NOT NULL,
    tmdb_id         INT  NOT NULL,          -- the show
    season          INT  NOT NULL,          -- regular seasons only (> 0)
    episode         INT  NOT NULL,
    watched_at      REAL NOT NULL,          -- the earliest counted play's `stopped`
    tautulli_row_id INT,
    PRIMARY KEY (plex_user_id, tmdb_id, season, episode)
);
CREATE TABLE show_progress (                -- one row per person per show, from their first counted episode
    plex_user_id    INT  NOT NULL,
    tmdb_id         INT  NOT NULL,
    plex_key        TEXT,                   -- latest grandparent_rating_key seen (left-the-server check)
    title           TEXT,                   -- TMDB name at first sight: console display without TMDB calls
    start_season    INT  NOT NULL,          -- TF1.1, fixed at first sight
    threshold       INT  NOT NULL,          -- TF1.2, fixed at first sight
    episodes        INT  NOT NULL,          -- = COUNT(episode_watch) for the pair, recomputed in each write
    start_episodes  INT  NOT NULL,          -- of those, in start_season (TF3.2 "caught up")
    first_at        REAL NOT NULL,
    last_at         REAL NOT NULL,          -- latest counted episode
    live_at         REAL,                   -- first counted episode at/after go-live; NULL = none (TF3.5)
    reached_at      REAL,                   -- the episode that reached the threshold (after go-live)
    state           TEXT NOT NULL,          -- watching | reached | past_at_launch | abandoned
    rec_id          INT,                    -- recommendation.id if the show was a pick
    kids            INT  NOT NULL DEFAULT 0,
    PRIMARY KEY (plex_user_id, tmdb_id)
);
CREATE INDEX show_progress_state ON show_progress (state, last_at);
CREATE TABLE quiet_signal (                 -- owner-only; never in Discord, Plex or reason text (spec §5)
    id              INTEGER PRIMARY KEY,
    plex_user_id    INT  NOT NULL,
    media_type      TEXT NOT NULL,          -- 'tv' (movies are D2, deferred)
    tmdb_id         INT  NOT NULL,
    kind            TEXT NOT NULL,          -- abandoned | finished_season
    season          INT  NOT NULL,          -- finished_season: that season; abandoned: the starting season
    at              REAL NOT NULL,          -- finished: the finishing episode; abandoned: last counted episode
    recorded_at     REAL NOT NULL,
    episodes        INT,                    -- abandoned: count and threshold at the time (TF3.6)
    threshold       INT,
    rec_id          INT,
    kids            INT  NOT NULL DEFAULT 0,  -- informational; scoring applies the current labels (spec §5)
    origin          TEXT NOT NULL,          -- live | switchover (TF7.3)
    withdrawn_at    REAL                    -- abandoned only: the viewer came back and reached the threshold
);
CREATE UNIQUE INDEX quiet_signal_once ON quiet_signal (plex_user_id, media_type, tmdb_id, kind, season);
CREATE INDEX quiet_signal_recorded ON quiet_signal (recorded_at);
```

Conventions as in v3–v7: key columns are `NOT NULL` and `INT` (not rowid aliases), there are no `CHECK`s, and status columns are free text with the values listed. `watch_event` and `prompt` don't change. Their comments in `docs/data-model.md` gain "tv season 0 = the show-level prompt (tv-feedback)".

Size: `episode_watch` holds one row per counted episode for pairs seen after go-live (all of the pair's history at first sight). That's at most tens of thousands of small rows a year. Memory and disk are negligible.

### 2.3 The poller: episode progress (TF1, TF4, TF7)

Per pass, as today: the rows past the cursor plus the rescan window, in `row_id` order. The transient-failure, cursor and skip rules stay exactly as they are. An episode row **counts** when `watched_status == 1`, it isn't live, `media_type == 'episode'` and the season is greater than 0 (TF1.1). Fractional `watched_status` values 0.25–0.75 exist and don't count (verified, §6).

1. **Resolve** the show (`resolver.resolve_play`) and get `tmdb.tv_status` (at most a day old), as today.
2. **First sight of a pair** (no `show_progress` row, and not seen earlier in this pass): `tautulli.show_history(user_id, grandparent_rating_key)` gives every play of that show by that person. That's one call per new pair, a handful a day. Its counted episodes, plus this row, set:
   - `start_season` = the season of the earliest counted episode;
   - `threshold` = `shows.threshold(details, start_season)`: 3, or 2 if TMDB's `seasons[].episode_count` for the starting season is 6 or less; if the starting season is the one airing (`last_episode_to_air.season_number`) and fewer than the base have aired (`last_episode_to_air.episode_number`), the number aired, never below 2. If TMDB has no such season (numbering mismatch), the default is 3.
   - Both are **fixed at first sight** (TF1.2 "never changes"). A late row with an earlier time doesn't move them.
   - If the episodes counted before go-live already reach the threshold, `state = past_at_launch`: never prompted (TF1.5), but later finishes still record TF4.
   - A failure in this lookup (Tautulli down) is transient: the cursor stops before the row and it's retried, as for TMDB today.
3. **Count:** `add_episodes` inserts into `episode_watch` with `ON CONFLICT DO NOTHING` (a rewatch counts once). `upsert_progress` recomputes `episodes`, `start_episodes`, `first_at` and `last_at` from `episode_watch` in the same write, so rescans and retries can't drift. A row with `stopped >= go-live` sets `live_at` if it's empty.
4. **Threshold** (live rows only): when `state` is `watching` or `abandoned` and `episodes >= threshold`, `reached_at` is set to this row's `stopped` and `state` becomes `reached`. Then:
   - from `abandoned`: the abandoned signal gets `withdrawn_at` (TF3.4), and the prompt follows only if `ASK_AFTER_COMEBACK` (Q3);
   - unless `show_prompt_blocked` (§2.4), a `watch_event` with `(user, 'tv', tmdb, season 0, finished_at = this row's stopped, rec_id, kids, state new|ineligible)` is written. The 24 h window in `decide` then runs from the episode that reached the threshold (TF1.6).
5. **Season finish** (live rows only): when `season_finished(details, season, episode)` (unchanged), a `quiet_signal(kind = finished_season, season, at = stopped, origin = live)` row is written, with `ON CONFLICT DO NOTHING`. No `watch_event`, no DM (TF1.7, TF4.1).
6. All writes for the pass happen in the existing single `write_now` at the end of the pass, together with the cursor (as `events` are today). Network calls stay outside the transaction.

**Go-live** (`kv tv_feedback_launch_at`): on the first pass of the new code, in one `write_now`, the go-live time is set and `switchover_copy` runs. It copies every `watch_event` with `media_type = 'tv' AND season > 0` into `quiet_signal` as `finished_season, origin = switchover`, with its `finished_at`, `rec_id` and `kids` (TF7.3, idempotent through the unique index). Rows with `stopped` before go-live count toward progress only. They never prompt and never record TF4 (TF1.5, and "no other history").

**Every Plex account** (Q1 default): progress and signals are recorded for every account the poller sees, linked or not, stopped or not. Linking, the allowlist and opt-outs are applied where they always were: `decide` for DMs, and T35 for scoring (§2.7). That means a later change to Q1 loses no data.

### 2.4 Once per show and the switch-over (TF2, TF7.1, TF7.2)

`show_prompt_blocked(conn, plex_user_id, tmdb_id)` is true if **any** `prompt` row or **any** `watch_event` row exists for that person and that TV show, in any season and any state. In practice:
- an old per-season prompt (sent, expired, undeliverable, dropped) blocks (TF7.1);
- an old season-finish event still `new` at go-live blocks. It's sent under the old rule in its 24 h with the old wording, and it is the show's one prompt (TF7.2). `decide` and `prompt_text` handle season ≥ 1 exactly as today;
- an old event dropped for any reason blocks, including "unlinked" or "too old". Drop reasons aren't stored (T26 decision), so the limit drops that TF2.1 names can't be told apart from the others. Blocking all of them is the safe direction. It matters little in practice: an old event means a finished season, and that viewer is almost always past the threshold at go-live anyway (TF1.5).
- a `season = 0` event already existing blocks by the primary key.

This is checked twice: when the poller creates the event, and again inside `DmService._claim`. There, if another `prompt` row exists for `(user, 'tv', tmdb)` with a different season, the event is dropped and nothing is sent. That covers an old pending event and a new show event both being eligible in successive passes. TF2.2 holds by construction: everything is keyed by Plex account.

### 2.5 The abandoned check (TF3)

`QuietPass.run()` is a supervised console loop, `show_quiet`, every 6 h (initial delay 20 min). That meets TF3.6's "within a day" with three spare passes.

1. Candidates: `show_progress` with `state = 'watching'`, `live_at IS NOT NULL` (TF3.5), `episodes BETWEEN 1 AND threshold - 1`, and `last_at <= now - 21 days` (the earliest the clock can run out; step 3 may push it later).
2. Per candidate: `tmdb.tv_season(tmdb_id, start_season)` (cached a day). This gives the starting season's episodes and their air dates. If the season is unknown to TMDB (numbering mismatch, R4), the pass falls back to the literal rule: the clock starts at `last_at`, and `tv_status` decides "caught up" as before.
3. **The clock (owner decision 3):** the **next unwatched episode** is the lowest-numbered episode of the starting season that isn't in `episode_watch` for the pair.
   - None, or its `air_date` is empty or in the future: the viewer is caught up or in a mid-season break. Skip it (TF3.2) and re-check next pass.
   - Otherwise the clock starts at `max(last_at, that episode's air_date)` (Chicago date, start of day), and the show is abandoned only when `now >= start + 21 days`.
   - So a weekly viewer who is caught up gets 21 days from the next episode's air date, not from their last episode.
4. Left the server: `plex.existing_keys` over the candidates' `plex_key`, batched. A missing key means skip, with no signal (TF3.2).
5. Otherwise, in one `write_now`: insert `quiet_signal(kind = abandoned, season = start_season, at = last_at, episodes, threshold, rec_id, kids, origin = live)` and set `state = 'abandoned'`. No DM, no `watch_event`, no effect on limits (TF3.3). TF3.6's "recorded within a day" now counts from the clock's end in step 3.
6. A TMDB or Plex failure skips that candidate until the next pass. If every candidate failed, the pass raises, so the supervisor backs off and `/healthz` shows a stale loop after 13 h.

The cost: at most one cached TMDB season call per candidate per day (candidates are below-threshold pairs idle for 21+ days: a handful).

### 2.6 DMs (TF6)

- `Content` gains `show_level = media_type == 'tv' and season == 0`.
- `prompt_text`: for show-level prompts, "You've started *{title}* on twosclub. How is it so far?", plus " (a twosclub Collection pick)" for picks. Old season prompts (season ≥ 1) and movies keep "You finished … How was it?" (TF6.1, TF6.2, TF7.2). The first-DM intro and the ask hint stay unchanged (TF6.4).
- Buttons: the custom ids stay `{pid}:loved|ok|not_for_me|stop|not_me`, so stored answers and scoring are identical (TF6.3). Only the labels change: `SHOW_ANSWERS = {"loved": "Loving it", "ok": "It's OK", "not_for_me": "Not for me"}` for show-level prompts, `ANSWERS` unchanged otherwise. A `labels_for(content)` helper feeds the buttons, the "Your answer: …" note, the closing note and the #ask-log line.
- `_claim` gets the once-per-show guard (§2.4). Everything else (the cap, quiet hours, first contact, Not me, Stop, the 7-day window, undeliverable) is unchanged, which keeps TF2.3 and T-S6 intact.

### 2.7 Reading quiet signals for scoring (TF5, kept to storage plus one reader)

The multipliers don't exist yet (console-feedback T35). This feature doesn't change scoring. It provides `shows_store.quiet_inputs(conn, *, scope="all") -> list[QuietInput(plex_user_id, media_type, tmdb_id, kind, value)]`, which applies the parts of TF5 that need only these tables:
- TF4.2: `finished_season` signals collapse to one per person per show (value 1);
- TF3.4: withdrawn abandoned signals are left out; abandoned has value 0;
- TF5.5: a person's signals for a title they have a DM answer for (`feedback.source = 'dm'` on the same Plex account and `(media_type, tmdb_id)`) are left out;
- Q1 (`scope`): `"all"` (default) or `"linked"`, which keeps only Plex accounts with a link that isn't held, whose Discord user isn't opted out.

T35 still owns the weight (0.25 = half of 0.5, TF5.1), genre-only buckets (TF5.2), the minimum of 8 counting explicit answers only (TF5.3), no seed removal (TF5.4), the per-viewer cap, the owner switch and the kids rule from the run's labels (TF5.6), and recording per run (TF5.7). T10 writes these as amendments to T35/T36's "done when" in `docs/team/console-feedback/tasks.md`, together with TF8.3 (the multipliers page and the why page showing the quiet share), because those pages are T36's.

### 2.8 Owner console (TF8)

- **`/feedback` weekly table (TF8.1):** new columns, per Chicago week:
  - show prompts **sent**, **answered** and **dropped**: `prompt`/`watch_event` with `media_type = 'tv' AND season = 0`, using the existing sent/delivered/answered rules; dropped = `watch_event.state = 'dropped'` by `finished_at`;
  - **abandoned** (by `recorded_at`; withdrawn ones are shown as "n (m withdrawn)");
  - **finished a season** (`origin = live`, by `at`; the switch-over copy isn't new information);
  - **median days from first episode to prompt** (T-S2): over show prompts claimed that week whose pair's `first_at` is at or after go-live. Resumed shows with old first episodes would skew it; the column note says so.
- **"Quiet signals" list on `/feedback` (TF8.2):** the last 30 days, newest first: date, viewer (display name, the console's existing T24b precedence), show title (`show_progress.title`, falling back to the TMDB cache), kind, "2 of 3 episodes" for abandoned, withdrawn or kids flags. It's labelled "Quiet signals (not answers)". Read-only, LAN-only, owner-only, like the rest of the console.
- **Pick page (TF8.2):** under the DM and digest answers, a separate "Quiet signals" list for that pick's `(media_type, tmdb_id)`: viewer, kind, date.
- **No per-viewer page exists today.** Decision 1 (§7) covers whether the `/feedback` list is enough for "per-viewer views".
- **Graph:** viewer → pick "finished" edges come from `watch_event` (excluding TV season 0) plus `finished_season` signals with that `rec_id`. Abandoned isn't drawn.

### 2.9 Where the three spec defaults live

| Question | Default (planned) | Where it lives | Changing it |
|---|---|---|---|
| Q1 whose viewing feeds quiet signals | every account | `quiet_inputs(scope=...)` (§2.7). T35 passes the scope, from a `feedback.quiet_signal_scope` config key that T35 adds next to its other `feedback.*` settings. Recording is always for every account. | Pass `"linked"`. No data change; the console list adds a "not linked / stopped" marker so the owner sees what's left out. |
| Q2 present-tense show buttons | "Loving it / It's OK / Not for me" | `dm.SHOW_ANSWERS` and `labels_for` (§2.6). | Point `labels_for` at `ANSWERS` for shows. Stored answers don't change either way. |
| Q3 ask after a comeback | ask, and withdraw the abandoned signal | `shows.ASK_AFTER_COMEBACK` in the threshold step (§2.3 step 4). | `False`: the signal is still withdrawn (the viewer did reach the threshold) but no event is written. If the owner wants the signal kept instead, that's one line in the same step. |

## 3. Spec traceability

| AC | Tasks | Tests (names indicative) |
|---|---|---|
| TF1.1 counting, specials, live, rewatch | T2, T4 | `test_rewatch_counts_once`, `test_specials_and_live_ignored`, `test_partial_watched_status_ignored`, `test_counts_across_seasons` |
| TF1.2 threshold | T2 | `test_threshold_3`, `test_threshold_2_short_season`, `test_threshold_airing_fewer_aired_min_2`, `test_threshold_fixed_after_season_move`, `test_threshold_default_when_season_unknown` |
| TF1.3 trigger, any show | T5 | `test_threshold_creates_season0_event`, `test_non_pick_show_prompts` |
| TF1.4 mid-series, skipping | T2, T4 | `test_start_season_3`, `test_s1e1_s2e1_s2e2_is_3` |
| TF1.5 earlier viewing, no backfill | T4, T5 | `test_first_sight_reads_pair_history`, `test_past_threshold_at_launch_never_prompted_but_finishes_recorded`, `test_crossing_threshold_after_launch_prompts` |
| TF1.6 24 h, priority, drops | T5 (pipeline unchanged) | `test_show_event_dropped_by_cap_never_recreated`, existing `test_schedule.py` |
| TF1.7 no season DM | T4 | `test_season_finish_writes_quiet_signal_not_watch_event` |
| TF2.1–2.3 once per show | T5, T6 | `test_old_season_prompt_blocks`, `test_old_dropped_event_blocks`, `test_claim_guard_drops_second_show_prompt`, `test_household_accounts_independent`, existing answer-window tests |
| TF3.1–3.6 abandoned | T2, T7 | `test_abandoned_after_21_days`, `test_abandon_clock_starts_at_next_air_date`, `test_not_abandoned_during_midseason_break`, `test_not_abandoned_if_caught_up`, `test_not_abandoned_if_show_gone`, `test_pre_launch_only_never_abandoned`, `test_abandoned_row_fields`, `test_plex_or_tmdb_failure_retries_next_pass`, `test_no_dm_no_cap_effect` |
| TF3.4 comeback (Q3) | T5 | `test_comeback_withdraws_and_prompts`, `test_comeback_flag_off_withdraws_without_prompt` |
| TF4.1–4.2 finished a season | T4, T8 | `test_every_season_finish_recorded_live_only`, `test_quiet_inputs_one_finish_per_show` |
| TF5.1–5.7 scoring | T8 (reader), T10 (T35/T36 amendments) | `test_quiet_inputs_answer_wins`, `test_quiet_inputs_withdrawn_excluded`, `test_quiet_inputs_scope_linked`; the rest are T35's tests |
| TF6.1–6.4 wording, buttons | T6 | `test_show_prompt_text`, `test_show_buttons_present_tense_same_ids`, `test_movie_and_old_season_text_unchanged`, `test_answer_note_and_closing_note_use_show_labels`, `test_asklog_show_answer_label` |
| TF7.1–7.3 switch-over | T4, T5, T6 | `test_switchover_copies_tv_watch_events_once`, `test_pending_old_event_still_sent_and_blocks_show_prompt` |
| TF8.1–8.2 console | T9 | `test_feedback_week_show_columns`, `test_median_first_episode_to_prompt_post_launch_only`, `test_quiet_list_labelled_not_answers`, `test_pick_page_quiet_signals_separate` |
| TF8.3 multipliers/why quiet share | T10 (amends T36) | T36's tests |
| §5 privacy (owner-only) | T6, T9 | `test_quiet_signals_never_reach_discord` (asklog, digest and DM renderers produce identical output with and without `quiet_signal` rows), `test_no_viewer_ids_in_logs` |
| §5 kids | T5, T7 | `test_kids_show_event_ineligible`, `test_reflag_marks_progress_and_signals` |
| T-S1, T-S6 | T5, T6 | covered by the once-per-show and pipeline tests above |

## 4. Test strategy

**Unit tests, no network** (repo convention: fakes and synthetic fixtures with invented names and ids):
- `shows.py` is pure: table-driven tests over TMDB `tv_status` dicts (finished show, airing season with announced unaired episodes, missing season, season 0).
- Poller tests extend `tests/test_watch.py`'s fakes. `FakeTautulli` gains `show_history`, and the TMDB fake gains airing variants. Cases: first sight with pre-launch history, rescan duplicates, a Tautulli outage on first sight (cursor stops, no partial progress), a busy DB (nothing half-written: episodes and progress are in the same transaction as the cursor), go-live boundary rows (`stopped` exactly at and just before go-live), switch-over idempotence over two passes.
- `QuietPass` with a fake clock, fake TMDB and fake `Plex.existing_keys`.
- DM tests in `tests/test_dm.py` style (the pure `prompt_text`/`build_view` and `_claim` against a temp DB).
- Migration: v7 fixture DB → v8; v8 idempotent; **the deployed engine's 7-entry SCHEMA returns early on a v8 file**; `PRAGMA user_version` checks updated in the existing store tests.
- Console pages via the existing FastAPI test client, against seeded temp DBs.
- `uv run pytest -q` stays green (baseline today: 3234 passed, 1 xfailed, verified 2026-12-05).

**Live checks (read-only, GET only), done during planning and repeated before deploy:**
- Tautulli `get_history` with `user_id` and `grandparent_rating_key` returns only that pair (verified, §6).
- After deploy, the quick check reads `/healthz` and the `/feedback` page, and runs `sqlite3 -readonly` counts on `show_progress`/`quiet_signal` (no viewer names in the ops log).

## 5. Deployment and ops

- **Where:** console only (`media_plex-recommender-console` on nuc8-2, 384 MB limit). The engine stays on `65b652f`. It opens a v8 file and returns early (`_migrate` skips when `user_version >= len(SCHEMA)`; verified in `db.py`). The console's Swarm service has no `update_config`, so the default stop-first order applies: the old and new pollers never overlap (verified in `media.yaml`).
- **Memory:** a few thousand extra small rows. One `show_history` call per new pair reads at most a few hundred rows. Peak RSS shouldn't move measurably. The tester records RSS for a synthetic 500-pair pass.
- **Load:** Tautulli gets one extra call per new (person, show) pair. TMDB `tv_status` is already fetched per episode row (cached a day). Plex gets one batched `existing_keys` call per abandoned pass.
- **Secrets:** none new (`TAUTULLI_API_KEY`, `PLEX_TOKEN`, `TMDB_API_KEY`, `DISCORD_BOT_TOKEN`, already in nuc8-1's `.env`).
- **Exposure:** unchanged (LAN-only console, no new endpoints except reads on existing pages).
- **Monitoring:** the `show_quiet` loop joins `/healthz` with a 13 h age limit. `tautulli_poll` keeps its 30 min limit. A Tautulli outage on first-sight lookups fails the pass like any transient error.
- **Backups:** before the v8 migration, an `engine-backup-<date>-pre-v8.db` copy on nuc8-2 plus an off-node copy. The process also writes `engine.db.pre-v8` itself (verified, `_premigration_copy`). Rollback: pin console `1458878` again. It runs on v8, because v8 is additive and the old code ignores the new tables. Old code would resume season-finish DMs for shows, which is acceptable for a rollback.
- **Timing:** not during the Monday run and digest (about 09:45–11:00 Chicago). Any other time is fine (start-up style, owner decision 2026-12-01).

## 6. Risks and unknowns

| # | Risk | Status |
|---|---|---|
| R1 | Tautulli `get_history` filters by `user_id` + `grandparent_rating_key` | **Verified** (Tautulli v2.18.2, live GET on 2026-12-05: 68 rows, all the same show and user) |
| R2 | `watched_status` can be fractional; only 1 counts | **Verified** (values 0, 0.25, 0.5, 0.75, 1 seen). The existing `!= 1` check already handles it. |
| R3 | TMDB `seasons[].episode_count` for an airing season includes announced, unaired episodes, so "aired" must come from `last_episode_to_air` | **Verified** (eight `on_the_air` shows: e.g. last aired E5 of a season listed as 8). A season with few episodes announced yet can look "short" (≤ 6), which gives threshold 2. That's accepted, since the threshold only decides when to ask. |
| R4 | Plex (TVDB-order) vs TMDB season/episode numbering, mostly anime with absolute numbering: wrong short-season, caught-up or finish decisions | **Unverified**. It's an existing risk (today's `season_finished` has it too). Mitigation: a missing TMDB season gives the default threshold 3 and never "caught up". |
| R5 | A show re-added in Plex gets a new `grandparent_rating_key`, so first-sight history misses plays under the old key. The viewer is asked after 3 more episodes. | **Unverified** frequency. The spec accepts the effect ("reads fine"). |
| R6 | The literal 21-day rule would mark a caught-up viewer of a weekly show as abandoned within a week of a new episode airing | **Resolved** by owner decision 3: the clock starts at the next unwatched episode's air date (§2.5). Residual: TMDB air dates can be missing or late for anime, so a missing date counts as "not aired" (no signal). That fails safe. |
| R7 | Old events dropped as "unlinked" or "too old" also block a show prompt (no stored drop reason) | Accepted (§2.4). The affected viewers are nearly all past the threshold at go-live. |
| R8 | The first pass after deploy does first-sight lookups for every pair seen in the 2-day window (possibly dozens): a slower first pass | **Unverified** size. Bounded by the window. Each lookup is one GET with Tautulli's 120 s timeout. A failure stops the cursor and the pass retries. |
| R9 | The engine at `65b652f` running against v8 | **Verified** by reading `_migrate`. A test pins the 7-entry SCHEMA behaviour. |
| R10 | Quiet signals leaking into Discord through #ask-log (it reads `feedback` and DM labels) | Mitigated by design (separate table) plus a test (§3, privacy). |

## 7. Decisions for the owner

**Decided by the owner on 2026-12-05 (plan approved):**
- **1, per-viewer view:** the default. A "Quiet signals (not answers)" list on `/feedback` plus a section on the pick page. No per-viewer page in this feature.
- **2, TF5 and TF8.3 with T35/T36:** the default. Storage and the `quiet_inputs` reader here; T35/T36 amended in T10.
- **3, abandoned clock:** **the alternative.** For a viewer caught up on an airing show, the 21 days start at the later of their last episode and the air date of the first episode of the starting season they haven't watched. The air date comes from a cached TMDB season call (§2.1 `tv_season`, §2.5 step 3).
- **4, old dropped season events:** the default. Any old event or prompt for that person and show blocks the show prompt.

The options as they were put to the owner:

1. **Per-viewer view of quiet signals (TF8.2).** The console has no per-viewer page today. *Default:* a "Quiet signals (not answers)" list on `/feedback` (last 30 days, with viewer names), plus a section on each pick's page. A real per-viewer page waits for its own feature. *Alternative:* add a small `/viewers/{id}` page now (about one more task).
2. **TF5 and TF8.3 land with T35/T36, not in this feature.** The multipliers and their page don't exist yet. *Default:* this feature stores the signals and ships the tested `quiet_inputs` reader. T35/T36's "done when" are amended (T10). Until T35 ships, quiet signals are visible in the console but affect no picks. *Alternative:* hold this feature until T35, which delays the earlier-DM benefit for no gain.
3. **The abandoned clock for a viewer caught up on an airing show (R6).** *Default:* the spec's literal rule (21 days from their last episode). It's simple and needs no extra TMDB data. *Alternative:* start the 21 days at the later of their last episode and the air date of the first episode they haven't watched. That's fairer to weekly viewers, and costs a cached TMDB season call per such candidate plus a few tests.
4. **Old dropped season events block the show prompt (§2.4, R7).** *Default:* any old event for that person and show blocks, because drop reasons weren't stored. *Alternative:* only prompts and pending events block; old drops of any kind don't. That risks re-asking someone whose season-finish DM was dropped by the cap, which the spec counts as their prompt.

## 8. Notes from the build (2026-12-05)

- **Guard scope (Phase C review):** the once-per-show guard in `_claim` also drops a second old per-season event, for example S1 and S2 both pending at go-live. TF2.1 and TF7.1 override TF7.2's "still sent" for the second one; the drop is counted as `once_per_show` in the DM log line.
- **Abandoned after a season finish (Phase C review, finding 4):** a pair with any finished-a-season signal is never an abandoned candidate (the viewer is waiting for more), and `quiet_inputs` drops an abandoned signal for a show the person finished a season of. A small rule, so it's applied rather than raised as an owner decision.
- **No Plex key (finding 2):** "left the server" can't be checked without a numeric Plex key, so such pairs are skipped (fail closed, counted `unverified`). Shows that left the server are filtered before any TMDB call (finding 1); they stay `watching` and cost one batched Plex lookup per pass.
- **Rewatches (Phase B review):** only a play that's new to `episode_watch` has live effects (`live_at`, the finish signal).
