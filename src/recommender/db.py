"""SQLite state shared by the engine and the console: schema migrations, ID mappings, the API cache, runs,
snapshots, picks and the console's tables. Table-by-table guide: docs/data-model.md."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# Seconds a connection waits for another writer's lock before raising "database is locked".
# The engine and the console share this file, so waits must outlast the other side's short transactions.
BUSY_TIMEOUT_S = 30

SCHEMA = [
    # v1
    """
    CREATE TABLE id_map (
        key         TEXT PRIMARY KEY,   -- e.g. 'plexguid:plex://movie/abc', 'plexshow:plex://show/x'
        tmdb_id     INTEGER,            -- NULL = looked up, not resolvable
        media_type  TEXT,               -- 'movie' | 'tv'
        source      TEXT NOT NULL,      -- how it was resolved
        resolved_at REAL NOT NULL
    );
    CREATE TABLE http_cache (
        key        TEXT PRIMARY KEY,
        body       TEXT NOT NULL,
        fetched_at REAL NOT NULL
    );
    CREATE TABLE run (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at  REAL NOT NULL,
        finished_at REAL,
        kind        TEXT NOT NULL,      -- collect | run | dry-run | baseline
        status      TEXT NOT NULL,      -- running | ok | failed
        summary     TEXT                -- JSON
    );
    CREATE TABLE snapshot (
        run_id INTEGER PRIMARY KEY REFERENCES run(id),
        body   TEXT NOT NULL            -- JSON of the collected inputs, for replay
    );
    """,
    # v2: picks the engine actually added (live runs only; dry runs never write here)
    """
    CREATE TABLE recommendation (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id       INTEGER NOT NULL REFERENCES run(id),
        lane         TEXT NOT NULL,
        media_type   TEXT NOT NULL,
        tmdb_id      INTEGER NOT NULL,
        tvdb_id      INTEGER,
        title        TEXT NOT NULL,
        year         INTEGER,
        score        REAL NOT NULL,
        sources      TEXT NOT NULL,     -- JSON list
        reason       TEXT,
        features     TEXT NOT NULL,     -- JSON
        added_at     REAL NOT NULL,
        arr_id       INTEGER,
        imported_at  REAL,
        status       TEXT NOT NULL,     -- added | imported | converted | not_converted | failed_download
        UNIQUE (media_type, tmdb_id)
    );
    """,
    # v3: viewer feedback (console). Additive only: the engine's v2 code ignores these tables.
    # Key columns are NOT NULL because SQLite lets NULLs into a composite PRIMARY KEY or UNIQUE.
    # Status columns are free TEXT with the values listed; no CHECK, because widening a CHECK later
    # means rebuilding the table, and v3 is frozen once the console is deployed (T9).
    """
    CREATE TABLE identity (
        plex_user_id    INT NOT NULL PRIMARY KEY,   -- INT, not INTEGER: not a rowid alias, so NULL fails
        --                                             instead of inventing an account id
        plex_name       TEXT,
        discord_user_id TEXT UNIQUE,            -- NULL = not linked
        source          TEXT,                   -- seerr | manual
        manual_lock     INTEGER NOT NULL DEFAULT 0,
        flagged         TEXT,                   -- e.g. not_me, conflict
        updated_at      REAL                    -- first contact comes from prompt (per Plex+Discord pair)
    );
    CREATE TABLE discord_optout (               -- current state: who gets no DMs now
        discord_user_id TEXT PRIMARY KEY,
        reason          TEXT NOT NULL,          -- stop | not_me
        at              REAL NOT NULL
    );
    CREATE TABLE dm_event (                     -- append-only history, for weekly stops (M1.9)
        id              INTEGER PRIMARY KEY,
        discord_user_id TEXT NOT NULL,
        plex_user_id    INTEGER,
        prompt_id       INTEGER,
        kind            TEXT NOT NULL,          -- stop | not_me | resume
        at              REAL NOT NULL
    );
    CREATE INDEX dm_event_at ON dm_event (at);
    CREATE TABLE watch_event (                  -- one row per person per movie or season, ever
        plex_user_id    INTEGER NOT NULL,
        media_type      TEXT NOT NULL,
        tmdb_id         INTEGER NOT NULL,
        season          INTEGER NOT NULL,       -- 0 = movie
        finished_at     REAL NOT NULL,
        tautulli_row_id INTEGER,
        rec_id          INTEGER,                -- recommendation.id when the title was a pick
        kids            INTEGER NOT NULL DEFAULT 0,
        state           TEXT NOT NULL,          -- new | prompted | dropped | ineligible (first finish wins)
        PRIMARY KEY (plex_user_id, media_type, tmdb_id, season)
    );
    CREATE INDEX watch_event_state ON watch_event (state, finished_at);
    CREATE TABLE prompt (
        id              INTEGER PRIMARY KEY,
        plex_user_id    INTEGER NOT NULL,
        discord_user_id TEXT NOT NULL,
        media_type      TEXT NOT NULL,
        tmdb_id         INTEGER NOT NULL,
        season          INTEGER NOT NULL,
        rec_id          INTEGER,
        first_contact   INTEGER NOT NULL DEFAULT 0,
        due_at          REAL,
        sent_at         REAL,
        status          TEXT NOT NULL,          -- queued | sending | sent | expired | undeliverable | dropped
        channel_id      TEXT,
        message_id      TEXT,
        expires_at      REAL,
        UNIQUE (plex_user_id, media_type, tmdb_id, season)
    );
    CREATE INDEX prompt_status_due ON prompt (status, due_at);
    CREATE INDEX prompt_user_sent ON prompt (discord_user_id, sent_at);
    CREATE TABLE feedback (
        id              INTEGER PRIMARY KEY,
        source          TEXT NOT NULL,          -- dm | digest
        ref_id          INTEGER NOT NULL,       -- prompt.id | digest.id
        rec_id          INTEGER,                -- NULL for a DM about a title that wasn't a pick
        media_type      TEXT,
        tmdb_id         INTEGER,
        season          INTEGER,
        discord_user_id TEXT NOT NULL,
        plex_user_id    INTEGER,                -- NULL = anonymous: not linked (M6.13)
        answer          TEXT NOT NULL,
        created_at      REAL NOT NULL,
        updated_at      REAL NOT NULL
    );
    -- One answer per person per pick (per prompt for DMs). IFNULL because rec_id is NULL for
    -- DMs about non-picks, and a plain UNIQUE would let duplicates through.
    CREATE UNIQUE INDEX feedback_one_answer ON feedback (source, ref_id, IFNULL(rec_id, 0), discord_user_id);
    CREATE INDEX feedback_rec ON feedback (rec_id);
    CREATE TABLE digest (
        id              INTEGER PRIMARY KEY,
        run_id          INTEGER UNIQUE NOT NULL,
        channel_id      TEXT,
        message_id      TEXT,
        nonce           TEXT,
        state           TEXT NOT NULL,          -- posting | posted | closed | failed | deleted
        posted_at       REAL,
        closes_at       REAL,
        dirty           INTEGER NOT NULL DEFAULT 0,
        last_edit_at    REAL,
        error           TEXT
    );
    CREATE TABLE digest_pick (
        digest_id       INTEGER NOT NULL,
        rec_id          INTEGER NOT NULL,
        position        INTEGER NOT NULL,
        status          TEXT NOT NULL,          -- coming | playable | not_coming
        rating_key      TEXT,
        PRIMARY KEY (digest_id, rec_id)
    );
    CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT);  -- poll cursors, launch timestamps, health stickies
    """,
    # v4: lineage (engine; first deployed with the engine in T17). Additive: the engine image in prod
    # until then (db.py at accc5a7) and the T8 console keep working on it. Frozen once deployed.
    """
    ALTER TABLE run ADD COLUMN run_trigger TEXT;      -- schedule | manual | topoff (NULL: dry-run, preview, collect)
    ALTER TABLE run ADD COLUMN snapshot_run_id INTEGER;
    ALTER TABLE run ADD COLUMN lineage TEXT;          -- native | backfill | none (NULL = none: runs before v4)
    ALTER TABLE run ADD COLUMN lineage_gaps TEXT;     -- JSON list, e.g. ["seed weights not recorded"]
    -- run.kind gains 'preview'
    CREATE TABLE run_input (
        run_id          INT NOT NULL PRIMARY KEY,     -- = run.id; INT, not a rowid alias: NULL must fail
        config          TEXT NOT NULL,                -- JSON: the effective config
        config_hash     TEXT NOT NULL,
        inputs          TEXT NOT NULL                 -- JSON: recommended keys, rules, kids keys, multipliers,
    );                                                --   feedback exclusions, LLM suggestion keys
    CREATE TABLE profile (
        run_id          INTEGER NOT NULL,
        lane            TEXT NOT NULL,
        body            TEXT NOT NULL,                -- JSON
        PRIMARY KEY (run_id, lane)
    );
    CREATE TABLE seed (
        run_id          INTEGER NOT NULL,
        lane            TEXT NOT NULL,
        media_type      TEXT NOT NULL,
        tmdb_id         INTEGER NOT NULL,
        title           TEXT,
        year            INTEGER,
        rank            INTEGER,
        strength        REAL,
        rank_score      REAL,
        finishers       INTEGER,
        engagers        INTEGER,
        genres          TEXT,                         -- JSON list
        excluded_by     TEXT,                         -- NULL, or the rule/kids reason it was left out
        PRIMARY KEY (run_id, lane, media_type, tmdb_id)
    );
    CREATE INDEX seed_title ON seed (media_type, tmdb_id);
    CREATE TABLE seed_user (                          -- keyed by name: the profile keys engagement by Tautulli user
        run_id          INTEGER NOT NULL,
        lane            TEXT NOT NULL,
        media_type      TEXT NOT NULL,
        tmdb_id         INTEGER NOT NULL,
        plex_user_id    INTEGER,                      -- where plays give it
        user_name       TEXT NOT NULL,
        engagement      REAL,                         -- raw decayed engagement with the title
        finished        INTEGER,
        share           REAL,                         -- contribution to the seed's strength
        PRIMARY KEY (run_id, lane, media_type, tmdb_id, user_name)
    );
    CREATE INDEX seed_user_viewer ON seed_user (plex_user_id);   -- a viewer across runs (console views)
    CREATE TABLE candidate (
        run_id          INTEGER NOT NULL,
        lane            TEXT NOT NULL,
        media_type      TEXT NOT NULL,
        tmdb_id         INTEGER NOT NULL,
        title           TEXT,
        year            INTEGER,
        sources         TEXT,                         -- JSON list
        outcome         TEXT NOT NULL,                -- picked | ranked | dropped | pinned | displaced_by_pin
        drop_reason     TEXT,
        score           REAL,
        base_score      REAL,
        rank            INTEGER,
        features        TEXT,                         -- JSON
        multipliers     TEXT,                         -- JSON
        mmr_penalty     REAL,                         -- NULL unless picked
        new_release     INTEGER,
        reason          TEXT,
        pick_rank       INTEGER,                      -- pick order, NULL unless picked
        slot            TEXT,                         -- new_release | mmr | pinned (T30), NULL unless picked
        main_genre      TEXT,                         -- the genre bucket feedback multipliers use (T35)
        genres          TEXT,                         -- JSON list (explaining an MMR skip needs it)
        PRIMARY KEY (run_id, lane, media_type, tmdb_id)
    );
    CREATE INDEX candidate_outcome ON candidate (run_id, lane, outcome);
    CREATE TABLE candidate_seed (
        run_id          INTEGER NOT NULL,
        lane            TEXT NOT NULL,
        media_type      TEXT NOT NULL,
        cand_tmdb_id    INTEGER NOT NULL,
        seed_tmdb_id    INTEGER NOT NULL,
        direction       TEXT NOT NULL,                -- forward | reverse
        weight          REAL,
        PRIMARY KEY (run_id, lane, media_type, cand_tmdb_id, seed_tmdb_id, direction)
    );
    CREATE TABLE recommendation_event (
        rec_id          INTEGER NOT NULL,
        at              REAL NOT NULL,
        status          TEXT NOT NULL,
        detail          TEXT
    );
    CREATE INDEX recommendation_event_rec ON recommendation_event (rec_id, at);
    CREATE TABLE response_blob (
        hash            TEXT NOT NULL PRIMARY KEY,    -- non-INTEGER PKs accept NULL unless told not to
        body            BLOB NOT NULL                 -- zlib(JSON)
    );
    CREATE TABLE run_response (
        run_id          INTEGER NOT NULL,
        key             TEXT NOT NULL,
        hash            TEXT NOT NULL,
        archived_at     REAL,                         -- when the run's archive was saved (not the fetch time)
        PRIMARY KEY (run_id, key)
    );
    CREATE TABLE run_followup (                       -- digest and summaries outcomes per run
        run_id          INTEGER NOT NULL,
        kind            TEXT NOT NULL,                -- digest | summaries
        status          TEXT NOT NULL,
        detail          TEXT,
        at              REAL NOT NULL
    );
    -- one row per run and kind, its latest status (upserted); the daily summaries drift check logs in kv
    CREATE UNIQUE INDEX run_followup_one ON run_followup (run_id, kind);
    -- digest (console tables from v3; v3 is frozen once T9 deploys, so additions go here)
    ALTER TABLE digest ADD COLUMN attempted_at REAL;       -- start of the current send epoch (T19)
    ALTER TABLE digest ADD COLUMN claimed_at REAL;         -- when the digest row was claimed (T19)
    ALTER TABLE digest ADD COLUMN retry_after REAL;        -- a refusal or unreadable history: not before (T19)
    ALTER TABLE digest ADD COLUMN edit_failed_at REAL;     -- first failure of the owed edit since the last success (T20)
    ALTER TABLE digest_pick ADD COLUMN reason TEXT;        -- the display reason, fixed at post time (T19)
    ALTER TABLE digest_pick ADD COLUMN missing_since REAL; -- a playable title's key first missing from Plex (T21)
    ALTER TABLE seed_user ADD COLUMN display_name TEXT;    -- Tautulli's friendly name, for display only (T24b)
    """,
    # v5: owner rules (T28; engine + console). v4 is frozen from the T17 deploy (3418a24): additions go here.
    # The standing kids rule isn't a row: it's code, shown as a fixed rule (M3.6).
    """
    CREATE TABLE owner_rule (
        id              INTEGER PRIMARY KEY,
        kind            TEXT NOT NULL,          -- block | pin | seed_title | seed_genre
        media_type      TEXT,                   -- movie | tv (title rules)
        tmdb_id         INTEGER,                -- title rules: chosen from TMDB search, never free text
        genre_id        INTEGER,                -- seed_genre: a TMDB genre id (a profile.GENRE_NAMES key; names are display only)
        lane            TEXT,                   -- pin: the lane whose slot it takes
        title           TEXT,                   -- TMDB's title when it was saved (from details, not the form)
        note            TEXT,
        created_at      REAL NOT NULL,
        removed_at      REAL,                   -- soft removal: removed rules stay in the history (M3.5)
        consumed_run_id INTEGER                 -- pin: the live run that used it up, used or not (M3.2)
    );
    CREATE INDEX owner_rule_active ON owner_rule (removed_at, consumed_run_id);
    CREATE TABLE run_rule (                     -- per run, what each active rule did (T31, M2.2)
        run_id          INTEGER NOT NULL,
        rule_id         INTEGER NOT NULL,
        effect          TEXT NOT NULL,          -- changed_outcome | applied_no_change | skipped:<reason> | not_computed
        detail          TEXT,
        PRIMARY KEY (run_id, rule_id)
    );
    """,
    # v6: the pick explainer (console; additive). v5 is frozen from the T34 deploy (796daa1).
    """
    CREATE TABLE explanation (                  -- append-only: the current one is the latest row for the pick
        id              INTEGER PRIMARY KEY,
        run_id          INT  NOT NULL,          -- the pick: live, dry-run and preview picks alike
        media_type      TEXT NOT NULL,
        tmdb_id         INT  NOT NULL,
        facts_hash      TEXT NOT NULL,
        prompt_version  INT  NOT NULL,
        origin          TEXT NOT NULL,          -- batch | backfill | on_demand | rewrite
        created_at      REAL NOT NULL,
        why_status      TEXT NOT NULL,          -- ok | withheld | no_answer
        why_template    TEXT,                   -- the model's fields with tokens (JSON), for audit
        why_text        TEXT,                   -- rendered; NULL unless ok
        why_failures    TEXT,                   -- JSON list of check codes (withheld)
        why_model       TEXT,                   -- LiteLLM's reported model, or NULL
        why_label       TEXT,                   -- the page's words for who answered (model field or api-base host)
        about_status    TEXT NOT NULL,          -- ok | unknown_film | withheld | no_answer | off
        about_text      TEXT,
        about_model     TEXT,
        about_label     TEXT,
        based_on        TEXT NOT NULL,          -- JSON: the facts payload sent (audit, flags)
        first_shown_at  REAL,                   -- set once when the why part is first rendered
        about_shown_at  REAL                    -- set once when the About part is first rendered (it can be off)
    );
    CREATE INDEX explanation_pick ON explanation (run_id, media_type, tmdb_id, id);
    CREATE TABLE explanation_flag (
        id              INTEGER PRIMARY KEY,
        explanation_id  INT  NOT NULL,
        part            TEXT NOT NULL,          -- about | why
        note            TEXT,
        created_at      REAL NOT NULL
    );
    CREATE INDEX explanation_flag_expl ON explanation_flag (explanation_id);
    CREATE TABLE explanation_attempt (          -- one row per generation unit: the daily limit and the rates
        id              INTEGER PRIMARY KEY,
        at              REAL NOT NULL,
        run_id          INT  NOT NULL,
        media_type      TEXT NOT NULL,
        tmdb_id         INT  NOT NULL,
        origin          TEXT NOT NULL,
        outcome         TEXT NOT NULL,          -- started | ok | withheld | no_answer | not_saved
        calls           INT  NOT NULL DEFAULT 0,
        detail          TEXT                    -- short codes only, never response bodies
    );
    CREATE INDEX explanation_attempt_at ON explanation_attempt (at);
    """,
    # v7: discord-ask (console; additive). v6 is frozen from the pick-explainer deploys (ba10f98/65b652f).
    """
    CREATE TABLE ask (                          -- one row per question; text and dropped names cleared at 30 days
        id              INTEGER PRIMARY KEY,
        at              REAL NOT NULL,
        discord_user_id TEXT NOT NULL,          -- rate limits, "only the asker" (never logged, never on a page)
        discord_name    TEXT,                   -- username at ask time, for the owner's page
        plex_user_id    INT,                    -- linked viewer at ask time; NULL = unlinked
        via             TEXT NOT NULL,          -- dm | slash
        question        TEXT,                   -- NULL after ask.question_days
        kind            TEXT,                   -- help | off_topic | other_person | recommend | list | status | request | my_requests | pointer
        outcome         TEXT NOT NULL,          -- started | answered | no_answer | limited | capped | off | not_allowed | not_member | failed
        retry_of        INT,                    -- Try again: the question it repeats
        reserved_calls  INT  NOT NULL DEFAULT 0,  -- model calls held against the daily cap until finished
        model_calls     INT  NOT NULL DEFAULT 0,
        model_ms        INT,
        answer_ms       INT,                    -- receipt to answer shown
        model_label     TEXT,                   -- who answered (LiteLLM's model or api-base)
        target_type     TEXT,
        target_tmdb     INT,
        resolved        INT,                    -- model-named titles that matched TMDB (K2); NULL: no model titles
        dropped         INT,                    -- model-named titles that didn't (names in dropped_names)
        dropped_names   TEXT,                   -- JSON; NULL after 30 days with the question
        link_hint       INT  NOT NULL DEFAULT 0,  -- the link line was shown (once per Chicago day per person)
        channel_id      TEXT,                   -- the DM answer (edited in place); NULL for /ask
        message_id      TEXT,
        expires_at      REAL,                   -- controls stop working
        wrong_at        REAL,                   -- "Wrong?"
        error           TEXT                    -- short code only
    );
    CREATE INDEX ask_user_at ON ask (discord_user_id, at);
    CREATE INDEX ask_at ON ask (at);
    CREATE TABLE ask_title (                    -- an answer's resolved set: the only titles a confirm can take
        ask_id          INT  NOT NULL,
        media_type      TEXT NOT NULL,
        tmdb_id         INT  NOT NULL,
        pos             INT  NOT NULL,
        title           TEXT NOT NULL,
        year            INT,
        source          TEXT NOT NULL,          -- target | collection | history | model | lookup
        note            TEXT,                   -- the model's sanitised note
        status          TEXT NOT NULL,          -- available | partial | pending | approved | not_here | blocked | unknown
        seasons         TEXT,                   -- JSON list a request would ask for (tv)
        shown           INT  NOT NULL,          -- among the titles shown
        requestable     INT  NOT NULL,          -- offered in the select
        PRIMARY KEY (ask_id, media_type, tmdb_id)
    );
    CREATE TABLE ask_confirm (                  -- a selection waiting for Confirm
        id              INTEGER PRIMARY KEY,
        ask_id          INT  NOT NULL,
        at              REAL NOT NULL,
        titles          TEXT NOT NULL,          -- JSON [[media_type, tmdb_id], ...], all from ask_title
        state           TEXT NOT NULL           -- open | confirmed | cancelled
    );
    CREATE INDEX ask_confirm_ask ON ask_confirm (ask_id);
    CREATE TABLE ask_request (                  -- one row per request attempt, kept indefinitely
        id              INTEGER PRIMARY KEY,
        ask_id          INT  NOT NULL,
        confirm_id      INT  NOT NULL,
        at              REAL NOT NULL,
        discord_user_id TEXT NOT NULL,
        plex_user_id    INT  NOT NULL,
        seerr_user_id   INT  NOT NULL,
        media_type      TEXT NOT NULL,
        tmdb_id         INT  NOT NULL,
        title           TEXT NOT NULL,
        year            INT,
        seasons         TEXT,                   -- JSON list sent (tv); NULL for movies
        source          TEXT NOT NULL,          -- as ask_title.source
        outcome         TEXT NOT NULL,          -- filing | filed_pending | filed_approved | refused | skipped | failed | unknown
        reason          TEXT,                   -- Seerr's reason mapped to fixed words, or the skip reason
        seerr_request_id INT
    );
    CREATE UNIQUE INDEX ask_request_once ON ask_request (confirm_id, media_type, tmdb_id);
    CREATE INDEX ask_request_at ON ask_request (at);
    """,
    # v8: tv-feedback (console; additive). v7 is frozen from the discord-ask deploy (1458878).
    # watch_event / prompt rows with media_type 'tv' and season 0 are the show-level prompt.
    """
    CREATE TABLE episode_watch (                -- distinct counted episodes per person per show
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
        title           TEXT,                   -- TMDB name at first sight, for the console
        start_season    INT  NOT NULL,          -- fixed at first sight
        threshold       INT  NOT NULL,          -- fixed at first sight
        episodes        INT  NOT NULL,          -- = COUNT(episode_watch) for the pair
        start_episodes  INT  NOT NULL,          -- of those, in start_season
        first_at        REAL NOT NULL,
        last_at         REAL NOT NULL,          -- latest counted episode
        live_at         REAL,                   -- first counted episode at/after go-live; NULL = none
        reached_at      REAL,                   -- the episode that reached the threshold (after go-live)
        state           TEXT NOT NULL,          -- watching | reached | past_at_launch | abandoned
        rec_id          INT,                    -- recommendation.id if the show was a pick
        kids            INT  NOT NULL DEFAULT 0,
        PRIMARY KEY (plex_user_id, tmdb_id)
    );
    CREATE INDEX show_progress_state ON show_progress (state, last_at);
    CREATE TABLE quiet_signal (                 -- owner-only; never in Discord, Plex or reason text
        id              INTEGER PRIMARY KEY,
        plex_user_id    INT  NOT NULL,
        media_type      TEXT NOT NULL,          -- 'tv'
        tmdb_id         INT  NOT NULL,
        kind            TEXT NOT NULL,          -- abandoned | finished_season
        season          INT  NOT NULL,          -- finished_season: that season; abandoned: the starting season
        at              REAL NOT NULL,          -- finished: the finishing episode; abandoned: last counted episode
        recorded_at     REAL NOT NULL,
        episodes        INT,                    -- abandoned: count and threshold at the time
        threshold       INT,
        rec_id          INT,
        kids            INT  NOT NULL DEFAULT 0,  -- informational; scoring applies the current labels
        origin          TEXT NOT NULL,          -- live | switchover
        withdrawn_at    REAL                    -- abandoned only: the viewer came back and reached the threshold
    );
    CREATE UNIQUE INDEX quiet_signal_once ON quiet_signal (plex_user_id, media_type, tmdb_id, kind, season);
    CREATE INDEX quiet_signal_recorded ON quiet_signal (recorded_at);
    """,
    # v9: resurface (engine + console; additive). v8 is frozen from the tv-feedback deploy (afdcfeb).
    """
    ALTER TABLE recommendation ADD COLUMN kind TEXT NOT NULL DEFAULT 'new';   -- new | resurfaced
    CREATE TABLE resurface_run (                -- one row per run that evaluated resurfacing (run, dry-run, preview)
        run_id          INT  NOT NULL PRIMARY KEY,
        enabled         INT  NOT NULL,          -- the switch at run time (0 = shadow: chosen and reported, never marked)
        per_week        INT  NOT NULL,
        cycle_start     INT  NOT NULL,          -- rotation position this run started from (0..6)
        cycle_next      INT  NOT NULL,          -- where the next live run starts (only live, marked runs advance it)
        outcome         TEXT NOT NULL,          -- chosen | none | off | shadow | inputs_missing | kids_unknown
                                                -- | blocks_unknown | failed | mark_failed | topoff
        pool            TEXT NOT NULL,          -- JSON per library: {arr_managed, eligible, drops: {rule: n}}; not_in_arr
        inputs          TEXT,                   -- JSON: what replay needs beyond run_input (cycle_start, settings)
        detail          TEXT                    -- error type or note, never a response body
    );
    CREATE TABLE resurface_candidate (          -- the eligible pool per run and library: R-S2 runners-up, why page
        run_id          INT  NOT NULL,
        lane            TEXT NOT NULL,
        media_type      TEXT NOT NULL,
        tmdb_id         INT  NOT NULL,
        title           TEXT,
        year            INT,
        score           REAL,
        rank            INT,                    -- 1-based within (run, lane)
        outcome         TEXT NOT NULL,          -- chosen | eligible
        source          TEXT NOT NULL,          -- request | pmm | other
        plex_added_at   REAL,
        features        TEXT,                   -- JSON
        reason          TEXT,
        main_genre      TEXT,
        genres          TEXT,                   -- JSON list
        seeds           TEXT,                   -- JSON [{seed_tmdb_id, direction, weight}]
        PRIMARY KEY (run_id, lane, media_type, tmdb_id)
    );
    CREATE INDEX resurface_candidate_title ON resurface_candidate (media_type, tmdb_id);
    CREATE TABLE resurface_pick (               -- one row per resurfaced recommendation
        rec_id          INT  NOT NULL PRIMARY KEY,
        run_id          INT  NOT NULL,
        cycle_pos       INT  NOT NULL,          -- rotation position used
        lane_wanted     TEXT NOT NULL,          -- the rotation's library that week (differs when it was skipped)
        source          TEXT NOT NULL,          -- request | pmm | other
        requested_by    TEXT,                   -- JSON list of Plex user ids in request order (names resolved at display)
        plex_rating_key TEXT,                   -- Watch on Plex from the first post
        plex_added_at   REAL,                   -- days on the server = run start - this
        maintainerr     TEXT,                   -- at pick: kept_label | kept_collection | unprotected
        marked_at       REAL NOT NULL,
        unmarked_at     REAL,                   -- moved to resurfaced-past
        unmarked_why    TEXT                    -- rotation | kids | block | entry_gone
    );
    """,
    # v10: ask-discuss (console; additive). v9 is frozen from the resurface deploy (df5cb9e).
    """
    ALTER TABLE ask ADD COLUMN answer_text  TEXT;   -- discuss paragraph as shown; NULL after question_days, like question
    ALTER TABLE ask ADD COLUMN rounds       INT;    -- model rounds in the discuss loop (KD5); NULL for other kinds
    ALTER TABLE ask ADD COLUMN lookups      INT;    -- lookups (tool calls) run in the discuss loop
    ALTER TABLE ask ADD COLUMN used_viewing INT;    -- 1: the asker's own viewing went to the model (not shareable)
    ALTER TABLE ask ADD COLUMN wrapped      INT;    -- 1: the round limit or the clock forced the wrap-up (KD5)
    """,
    # v11: web-search (console; additive). v10 is frozen from the ask-discuss deploy (46f7de8).
    """
    ALTER TABLE ask ADD COLUMN web_searches INT;    -- web_search attempts (incl. cached/refused/limit; W10); NULL: other kinds
    CREATE TABLE ask_web (
        id      INTEGER PRIMARY KEY,
        ask_id  INT  NOT NULL,
        pos     INT  NOT NULL,                  -- order within the answer
        at      REAL NOT NULL,
        query   TEXT,                           -- NULL when refused (named a viewer) and after question_days
        urls    TEXT,                           -- JSON list; NULL after question_days
        status  TEXT NOT NULL,                  -- ok | empty | error | cached | limit | invalid | refused
        ms      INT,
        cached  INT  NOT NULL DEFAULT 0
    );
    CREATE INDEX ask_web_ask ON ask_web(ask_id);
    CREATE INDEX ask_web_at ON ask_web(at);
    """,
]


_COMMENTS = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)


def _has_sql(text: str) -> bool:
    return bool(_COMMENTS.sub("", text).strip(" \t\n;"))


def _statements(script: str) -> list[str]:
    """Split a schema script into single statements (executescript would COMMIT our open transaction).

    Comment-only remainders, e.g. a note after the last statement, are dropped.
    """
    out, buf = [], ""
    for piece in script.split(";"):
        buf += piece + ";"
        if sqlite3.complete_statement(buf):
            if _has_sql(buf):
                out.append(buf.strip())
            buf = ""
    if _has_sql(buf):
        raise ValueError(f"incomplete SQL statement in schema: {buf.strip()[:80]}")
    return out


class DB:
    """One connection per thread on a shared SQLite file (WAL, 30 s busy timeout).

    The weekly engine and the console process both open this file, so every write transaction must
    stay short: commit before any network call.
    """

    def __init__(self, path: str | Path):
        self.path = str(path)
        self._memory = self.path == ":memory:"
        self._local = threading.local()
        self._shared: sqlite3.Connection | None = None
        if self._memory:  # separate connections would be separate databases
            self._shared = self._connect(check_same_thread=False)
        self._migrate()

    def _connect(self, check_same_thread: bool = True) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_S, check_same_thread=check_same_thread)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    @property
    def conn(self) -> sqlite3.Connection:
        if self._shared is not None:
            return self._shared
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._local.conn = self._connect()
        return conn

    def _migrate(self) -> None:
        conn = self.conn
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version >= len(SCHEMA):
            return
        if version > 0 and not self._memory:
            self._premigration_copy(version + 1)
        conn.execute("BEGIN IMMEDIATE")  # one migrator at a time, across processes
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]  # someone may have migrated meanwhile
            for i, script in enumerate(SCHEMA[version:], start=version + 1):
                for stmt in _statements(script):
                    conn.execute(stmt)
                conn.execute(f"PRAGMA user_version = {i}")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise

    def _premigration_copy(self, next_version: int) -> None:
        """Copy the DB to <path>.pre-v<next_version> before changing its schema. Never overwrites a copy."""
        target = f"{self.path}.pre-v{next_version}"
        if os.path.exists(target):
            log.info("pre-migration copy %s already exists, keeping it", target)
            return
        tmp = f"{target}.{uuid.uuid4().hex}.tmp"  # unique even across containers that are all PID 1
        try:
            self.conn.execute("VACUUM INTO ?", (tmp,))
            try:
                os.link(tmp, target)  # atomic, and fails instead of replacing if another process got there first
                log.info("pre-migration copy written: %s", target)
            except FileExistsError:
                log.info("pre-migration copy %s written by another process, keeping it", target)
        finally:  # never leave a partial copy behind, e.g. after ENOSPC
            if os.path.exists(tmp):
                os.remove(tmp)

    # --- id_map -------------------------------------------------------------
    def get_id(self, key: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM id_map WHERE key = ?", (key,)).fetchone()

    def put_id(self, key: str, tmdb_id: int | None, media_type: str | None, source: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO id_map VALUES (?, ?, ?, ?, ?)",
            (key, tmdb_id, media_type, source, time.time()),
        )
        self.conn.commit()

    # --- http cache -----------------------------------------------------------
    def cache_get(self, key: str, max_age_s: float | None) -> Any | None:
        row = self.conn.execute("SELECT body, fetched_at FROM http_cache WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        if max_age_s is not None and time.time() - row["fetched_at"] > max_age_s:
            return None
        return json.loads(row["body"])

    def cache_put(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO http_cache VALUES (?, ?, ?)", (key, json.dumps(value), time.time())
        )
        self.conn.commit()

    # --- recommendations ------------------------------------------------------------
    def recommended_keys(self) -> set[tuple[str, int]]:
        return {(r["media_type"], r["tmdb_id"]) for r in self.conn.execute("SELECT media_type, tmdb_id FROM recommendation")}

    # --- runs -----------------------------------------------------------------
    def start_run(self, kind: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO run (started_at, kind, status) VALUES (?, ?, 'running')", (time.time(), kind)
        )
        self.conn.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, status: str, summary: dict | None = None) -> None:
        self.conn.execute(
            "UPDATE run SET finished_at = ?, status = ?, summary = ? WHERE id = ?",
            (time.time(), status, json.dumps(summary or {}), run_id),
        )
        self.conn.commit()

    def save_snapshot(self, run_id: int, body: dict) -> None:
        self.conn.execute("INSERT OR REPLACE INTO snapshot VALUES (?, ?)", (run_id, json.dumps(body)))
        self.conn.commit()

    def load_snapshot(self, run_id: int) -> dict:
        row = self.conn.execute("SELECT body FROM snapshot WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(f"no snapshot for run {run_id}")
        return json.loads(row["body"])
