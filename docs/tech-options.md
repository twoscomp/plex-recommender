---
title: Recommendation console, feedback loop and viewer portal: technical options
summary: Gap analysis of what the engine persists, options with recommendations for a control API, admin UI with lineage graph, Discord feedback loop and Plex-OAuth viewer portal, plus deployment, a phased plan and the questions only the owner can answer.
status: proposal (2026-11-30), nothing built
author: lead technical architect (agent), for the owner and the product lead
---

# Console, feedback and portal: technical options

> **History (2026-12-04):** research input from 2026-11-30, superseded by `docs/team/console-feedback/plan.md` (the console became a separate service, not part of the engine container; schema numbering differs). Not current; for the system as built see [architecture.md](architecture.md).

The owner asked for four things: a **portal** that eventually replaces Plex's discovery surfaces, **observability** of the recommendations (a graph from viewing behaviour to picks, and how past picks feed current ones), an **admin console** to tune the engine without code changes, and a way for viewers to **give feedback**, probably through Discord.

**Short version:**

1. Persist lineage first (half a day). It's cheap, everything else depends on it, and part of it is time-sensitive (§1.4).
2. Build one FastAPI app inside the existing engine container: a LAN-only owner console with explain views, a lineage graph, and versioned config with what-if previews.
3. Build a Discord bot that runs over an outbound gateway connection, so nothing new is exposed to the internet. It DMs mapped viewers after they finish a title and posts a weekly digest with "seen it elsewhere" buttons.
4. Leave the viewer portal until Discord shows people actually engage. When it comes, run it as a separate public service with Plex sign-in.

The orchestrator's hypothesis holds, with two corrections:

- **Prompting only after a finished *pick* is too sparse to learn from.** The data says roughly 1–2 prompts a week (§2c.1).
- **The feedback loop should start no later than the tuning UI.** Feedback is limited by elapsed time; the UI is limited by build effort. Every week without collection is data lost.

Everything below was checked against the live system on 2026-11-30 with read-only calls, unless it's marked **unverified**.

---

## 1. Current state: what the engine persists and what's missing

### 1.1 What exists today

| Table / artifact | Contents | Good for |
|---|---|---|
| `snapshot` (per collecting run) | Every input as JSON: plays (with `user_id`, `user`, `tmdb_id`, `percent_complete`, season/episode), library, Radarr/Sonarr state, exclusions, Seerr requests. About 2.3 MB per run | Replay. This is the root of all lineage |
| `run` | Kind, status, timestamps, and a `summary` JSON: per lane, the picks (features, sources, reason), drop-reason **counts**, the candidate count and LLM stats | Run history, pick explanations |
| `recommendation` (live picks only) | Lane, IDs, score, sources, reason **text**, features, `added_at`, `imported_at`, `status` (latest value only) | Ever-recommended filter, lifecycle, watch rate |
| `http_cache` | TMDB and LLM responses (TMDB lists 7 days, details 30 days, trending 1 day, LLM 6 days), **overwritten on refresh** | Makes replays reproducible, but only inside the cache window |
| `id_map` | Plex GUID → TMDB | |
| `reports/*.md` | Top 20 per lane with feature columns, drop counts, LLM nominations | Reading only; not queryable |

Production DB, read from a copy on 2026-11-30: 3 runs (2 live, including the topoff), 31 picks, 3 snapshots, 33 MB (+6 MB WAL).

### 1.2 What a graph and a tuning console need that isn't stored

| Needed for | Missing data | Where it lives today |
|---|---|---|
| "Why this pick": the edge from seed to candidate | **Which seeds produced each candidate, with weights.** `Candidate.seeds` (`seed tmdb_id → contribution`) is computed and then thrown away. `recommendation.reason` only names the top seed, as text. Forward edges (a seed's TMDB recs) and reverse edges (the candidate recommends a seed) are summed into one number | In memory, `discover.py` / `score.py` |
| The edge from viewers to taste | **The seed set and the profile per run.** The design doc says "the profile is written to the DB every run". It isn't: `TasteProfile` is only rendered to markdown by `recommender profile`. **Per-user contributions to each seed** aren't kept at all | In memory, `profile.py` |
| "Why not X?" and tuning | **The full candidate pool with per-candidate drop reasons.** Only counts are stored (`drops: {low_rating: 77, …}`), plus the top 20 in markdown | In memory, `score_lane` |
| Diversity tuning | The MMR penalty per pick (why #15 beat #2) | In memory, `select` |
| LLM evaluation | Each nomination's text, whether it resolved, and whether it survived. Only aggregate counts are kept | `llm.py` cache plus counts |
| "How past picks feed current ones" | **The history of status transitions** (added → imported → converted, with dates; `status` is overwritten). Also which converted picks **became seeds** in later runs. That second one can be derived from the seed rows once they're stored | `lifecycle.py` |
| Config provenance | **Which config produced a run.** Config is a file with no version and no history | `/data/config.yaml` |
| Feedback | Nothing yet | n/a |

### 1.3 Proposed schema (migration v3)

These tables are append-only per run, and every kind of run writes them, including dry runs and what-ifs. That way a what-if can be diffed against a real run with the same queries.

```sql
ALTER TABLE run ADD COLUMN snapshot_run_id   INTEGER;   -- which snapshot it scored
ALTER TABLE run ADD COLUMN config_version_id INTEGER;   -- effective config (see 2a)
ALTER TABLE run ADD COLUMN config_hash       TEXT;      -- sha256 of the effective tunables JSON
-- run.kind gains 'whatif' (pruned after 30 days)

CREATE TABLE profile (            -- one row per run x lane; small JSON
  run_id INTEGER, lane TEXT, body TEXT NOT NULL,          -- genres, languages, decades, user_shares, media_mix
  PRIMARY KEY (run_id, lane));

CREATE TABLE seed (               -- ~65 rows per run
  run_id INTEGER, lane TEXT, media_type TEXT, tmdb_id INTEGER, title TEXT, year INTEGER,
  rank INTEGER, strength REAL, rank_score REAL, finishers INTEGER, engagers INTEGER, genres TEXT,
  PRIMARY KEY (run_id, lane, media_type, tmdb_id));

CREATE TABLE seed_user (          -- who drove each seed (owner-only view); ~1-2k rows per run
  run_id INTEGER, lane TEXT, media_type TEXT, tmdb_id INTEGER,
  plex_user_id INTEGER, engagement REAL,                  -- decayed, normalized contribution
  PRIMARY KEY (run_id, lane, media_type, tmdb_id, plex_user_id));

CREATE TABLE candidate (          -- ~1,200 rows per run (300 per lane), ~300 B each, ~20 MB/year
  run_id INTEGER, lane TEXT, media_type TEXT, tmdb_id INTEGER, title TEXT, year INTEGER,
  sources TEXT,                   -- JSON list
  outcome TEXT NOT NULL,          -- picked | ranked | dropped
  drop_reason TEXT,               -- NULL unless dropped (same codes as today's Counter)
  score REAL, rank INTEGER, features TEXT, mmr_penalty REAL, new_release INTEGER, reason TEXT,
  PRIMARY KEY (run_id, lane, media_type, tmdb_id));

CREATE TABLE candidate_seed (     -- the graph's key edges; ~3-5k rows per run
  run_id INTEGER, lane TEXT, media_type TEXT, cand_tmdb_id INTEGER, seed_tmdb_id INTEGER,
  direction TEXT,                 -- 'forward' (seed's TMDB recs) | 'reverse' (cand recommends seed)
  weight REAL,
  PRIMARY KEY (run_id, lane, media_type, cand_tmdb_id, seed_tmdb_id, direction));

CREATE TABLE llm_nomination (
  run_id INTEGER, lane TEXT, title TEXT, year INTEGER, why TEXT,
  tmdb_id INTEGER, outcome TEXT);  -- unresolved | dropped:<reason> | ranked | picked

CREATE TABLE recommendation_event (   -- lifecycle history; recommendation.status stays the "current" view
  rec_id INTEGER, at REAL, status TEXT, detail TEXT);

CREATE TABLE config_version (
  id INTEGER PRIMARY KEY, created_at REAL, author TEXT, note TEXT,
  parent_id INTEGER, body TEXT NOT NULL,                  -- JSON of the tunables override only
  active INTEGER NOT NULL DEFAULT 0);                     -- exactly one active row

CREATE TABLE owner_rule (         -- manual knobs that aren't weights
  id INTEGER PRIMARY KEY, kind TEXT,  -- ban_title | mute_seed | boost_seed | ban_keyword | ban_genre
  media_type TEXT, ref INTEGER, lane TEXT, note TEXT, created_at REAL, expires_at REAL);

-- feedback side (phase 2)
CREATE TABLE identity (
  plex_user_id INTEGER PRIMARY KEY, plex_username TEXT,
  discord_user_id TEXT, source TEXT,          -- seerr | manual | self_link
  prompts TEXT NOT NULL DEFAULT 'all',        -- all | picks | off
  updated_at REAL);

CREATE TABLE watch_event (        -- finished titles seen by the poller; dedupe key for prompts
  plex_user_id INTEGER, media_type TEXT, tmdb_id INTEGER, season INTEGER,
  finished_at REAL, rec_id INTEGER,           -- set when it's an engine pick
  PRIMARY KEY (plex_user_id, media_type, tmdb_id, season));

CREATE TABLE prompt (
  id INTEGER PRIMARY KEY, kind TEXT,          -- post_watch | digest
  plex_user_id INTEGER, media_type TEXT, tmdb_id INTEGER, rec_id INTEGER,
  discord_channel_id TEXT, discord_message_id TEXT, sent_at REAL, status TEXT);  -- sent | answered | expired | undeliverable

CREATE TABLE feedback (
  id INTEGER PRIMARY KEY, created_at REAL, plex_user_id INTEGER NOT NULL,
  media_type TEXT, tmdb_id INTEGER, rec_id INTEGER, prompt_id INTEGER,
  verdict TEXT NOT NULL,          -- up | down | seen_elsewhere | not_for_me | interested
  channel TEXT NOT NULL,          -- discord | console | portal
  UNIQUE (plex_user_id, media_type, tmdb_id, verdict));   -- latest click wins via upsert per (user,title)
```

Storage stays small: lineage adds about 1–2 MB per weekly run, and snapshots are already 2.3 MB per run, so roughly 200 MB a year all told. Snapshots could be pruned after 18 months if needed.

**Code changes this implies (all small):**

- `Candidate` keeps forward and reverse seed weights separately. `score_lane` returns every candidate with its outcome instead of a `Counter`, and `select` records the MMR penalty.
- `build_profiles` exposes per-user seed engagement.
- One function `persist_cycle(run_id, results)` is called from `run_once`, `cmd_dry_run` and what-if.
- `lifecycle.update` writes a `recommendation_event` row on every transition.

### 1.4 Time-sensitive: backfill lineage for the existing picks before Monday 7 December

The two live runs (1 and 3) produced all 31 picks. Their snapshots are stored, but replay only reproduces them while the TMDB list cache (7 days, from 2026-11-29 ~19:30 UTC) and the LLM cache (6 days) still hold the same responses.

The next scheduled run (Mon 7 Dec 10:00 Chicago) refreshes and **overwrites** those rows. Today's slot is skipped by the "ran within 4 days" guard.

Two fixes:

- **(a)** Build v3 and replay runs 1 and 3 in a cache-only mode before then.
- **(b)** Take a one-off `sqlite3 engine.db ".backup ~/backups/engine-20261130.db"` on nuc8-2 now, so the backfill can run against that frozen copy whenever it's ready.

(b) costs nothing, so do it regardless. The nightly dump plus the 2-week ZFS snapshot also keep a copy, but only for 14 days.

---

## 2. Component options

### 2a. Control service and API

| Option | For | Against |
|---|---|---|
| **A. FastAPI inside the existing engine container and process** (uvicorn as the main process; the weekly scheduler, the Tautulli poller and the Discord client as background tasks) | One SQLite writer, so no cross-process locking. Reuses `Config`, the clients and `run_cycle` directly. One image, one service, one place for secrets | The web server and weekly runs share a process: a crash takes both down. Swarm restarts it, and Kuma's push and heartbeat catch it. The memory limit has to go up |
| B. Separate `recommender-api` service from the same image, sharing `/data` | A web-layer crash can't stop the weekly run | Two processes writing one SQLite file on a bind mount: workable with WAL and `busy_timeout`, but it's another class of bug. What-if has to be in-process anyway (it needs the cache and `run_cycle`), so B ends up running the engine twice |
| C. Separate service that edits `config.yaml` and calls `docker exec` | No engine changes | Needs the Docker socket on nuc8-2; no previews, no lineage. Rejected |

**Recommendation: A.**

The current `serve` loop is a blocking `sleep`. Turn it into an asyncio task that runs `run_once` in a worker thread behind one process-wide `run_lock`, so a what-if can't overlap a live run.

Measured: a full four-lane cycle replayed from a snapshot with a warm cache and no LLM took **0.8 s wall time and 92 MB peak RSS** locally. That figure includes the uv launcher, and the test used a scratch copy of the dev DB.

FastAPI, uvicorn, Jinja2 and discord.py add about 80–100 MB. **Raise the limit from 256 MB to 384 MB.** nuc8-2 has about 2.1 GB available (`free -m`, 2026-11-30).

Two existing traps to fix along the way:

- `DB` holds a single `sqlite3` connection without `check_same_thread=False` or `busy_timeout`. Use one connection per thread and `PRAGMA busy_timeout=5000`.
- `cmd_topoff` mutates `cfg.output.lanes` in place. What-ifs must `model_copy(deep=True)` the config.

**How config edits become versioned, validated, previewable and applied:**

1. **Split the config into two layers.**
   - *Bootstrap* stays in `config.yaml`: `urls`, `data_dir`, `plex_sections`, `schedule`, lane `app`/`root`/`profile`.
   - *Tunables* get versioned in `config_version`: `history`, `discover`, `filters`, `scoring`, lane `cap`/`new_release_slots`, `collection_size`, `uhd_shows`, `llm.enabled`/`suggestions`.
   - The effective config is the YAML, deep-merged with the active override, then validated by the same pydantic `Config` model. The UI shows which values are overridden, and `config.yaml` stays the readable baseline.
   - *Rejected:* writing back into the YAML. It loses comments, the file belongs to `dlin` while the container runs as 568, there's no history, and runs can't be joined to it.
2. **Guardrails in code, not just in the UI.** A pydantic validator on the override model sets per-lane `cap ≤ 5` and a total of `≤ 12/week` (disk: about 28 GB per movie pick); weights each in [−1, 1]; `half_life_days` in [30, 720]; filter floors in sane ranges. The weekly run refuses an override that fails validation and falls back to the last valid one.
3. **Preview (what-if).** `POST /api/whatif {override}` runs `run_cycle` twice on the **latest snapshot**, once with the active config and once with the candidate, both in cache-first mode: TMDB/LLM cache rows are used regardless of age, there are no LLM calls, and TMDB is fetched only on a miss.
   - It returns per-lane diffs: picks in and out, rank moves in the top 20, drop-count deltas, and the feature contribution that explains each move.
   - Comparing two fresh computations on the same snapshot, rather than against the historical run, keeps the diff honest when caches have changed.
   - Persisted as `run.kind='whatif'` with full lineage, so the graph works for hypotheticals too.
4. **Apply.** Insert a new `config_version` (note required) and flip `active`. The next weekly run records `config_version_id` and `config_hash`. **Rollback** is activating an older row.
5. **Run now** (optional, owner only): a live `run_once` with confirmation. Its guards are the existing preflight, the "ran within 4 days" check (overridable with a typed confirmation), and the same lock.
6. **Owner rules** (`owner_rule`) are the knobs weights can't express: *mute a seed* (for example, when *Project Hail Mary* floods the movie lane), *ban a title*, *ban a keyword or genre in one lane*, and *boost a seed*. Each is applied in `profile`/`score` and shown in the explain view as "owner rule #12".

**API surface (JSON; the UI uses the same endpoints):**

- `GET /api/runs`, `GET /api/runs/{id}`, `GET /api/runs/{id}/lanes/{lane}/candidates?outcome=&reason=`
- `GET /api/titles/{media_type}/{tmdb_id}`: every run it appeared in, its outcome and rank each time, feedback, status history
- `GET /api/runs/{id}/lanes/{lane}/graph?top=40` returns Cytoscape-format `{nodes, edges}`
- `GET/POST /api/config` (active, history, validate), `POST /api/config/{id}/activate`, `POST /api/whatif`
- `GET/POST/DELETE /api/rules`, `GET /api/metrics` (watch rates by source, lane and familiarity band; feedback rates)
- `GET /healthz`: scheduler alive, last poll, Discord gateway state

### 2b. Admin UI and graph visualization

| Option | For | Against |
|---|---|---|
| **Server-rendered: Jinja2 + htmx + vendored Cytoscape.js** | Python-only image; no Node build stage on nuc8-2 (images are built there by hand). Pages are mostly tables and forms, which htmx handles well. Static assets get vendored into the image, so the UI works without CDNs | Richer interactions mean hand-written JS. Fine for one user |
| SPA (React/Vite) | Nicer interactive editing | Adds a Node toolchain, a build stage and a second language to a one-person homelab repo. Overkill for one admin |

**Recommendation: server-rendered.**

**Graph library:**

| Library | Verdict |
|---|---|
| **Cytoscape.js (+ `cytoscape-dagre` for layered layout)** | **Recommended.** Typed nodes and edges, styles keyed on data, compound nodes (group dropped candidates by reason), layered and force layouts, and good performance at a few hundred nodes. MIT. About 400 KB minified |
| vis-network | Easier physics demos, weaker styling and layering. Fine, but no advantage here |
| D3 force | Most flexible, most code. Force layouts turn into hairballs for this shape of data |
| Apache ECharts | Worth it only if we want Sankey and time-series charts from the same library. Possible second choice for the "flow over time" view |

The data is **layered**, not a social network: viewers → seeds → candidates → picks → outcomes, and back into later runs as seeds. Use a left-to-right layered (dagre) layout by default, with force layout as a toggle.

**Graph model:**

| Node type | Key | Shown as |
|---|---|---|
| `viewer` | plex_user_id | Username in the owner console only (a hash-coloured alias elsewhere) |
| `seed` | (run, lane, tmdb) | Watched title; size = rank_score; label shows finishers |
| `candidate` | (run, lane, tmdb) | Colour = outcome (picked / ranked / dropped); dropped ones collapsed into one compound node per reason |
| `source` | discover, trending, llm, new_release | For candidates that have no seed edge |
| `pick` | recommendation.id | Badge = status (pending / imported / converted / not_converted) plus feedback counts |
| `run` | run.id | Timeline anchor |

| Edge | From → to | Weight |
|---|---|---|
| `engaged` | viewer → seed | `seed_user.engagement` |
| `recommends` | seed → candidate | `candidate_seed.weight`, solid = forward, dashed = reverse |
| `nominated` | source → candidate | n/a |
| `became` | candidate → pick | n/a |
| `finished` / `feedback` | viewer → pick | Watch event or verdict |
| **`feeds`** | **pick (run A) → seed (run B)** | **How past picks feed current ones: a converted pick becomes a seed later. Derived by joining `recommendation` to `seed` on tmdb_id with run B > run A** |

**Three views, in build order:**

1. **Pick explain (ego graph):** one pick ← its seeds ← the viewers behind them, plus a bar chart of feature × weight contributions, its rank and MMR penalty, and the candidates it beat. Answers "why this?"
2. **Run × lane:** all seeds plus the top 40 candidates, picks highlighted, drops collapsed by reason. Answers "what's driving this lane?"
3. **Lineage over time:** runs on the x-axis, picks flowing to outcomes, and `feeds` edges back into later runs' seed sets, plus a watch-rate-by-source panel. This is the "how previous recommendations fold in" view. It stays mostly empty until picks resolve (first conversions are due late January to February 2027).

Size check: view 2 is about 25 seeds + 40 candidates + 6 drop groups + about 10 viewers, roughly 80 nodes and 200 edges. Trivial for Cytoscape.

Other pages: runs list; run detail (the current markdown report, as sortable tables); title search ("why wasn't X picked?" from `candidate.drop_reason`); config editor with what-if diff; owner rules; feedback inbox; identity mapping.

### 2c. Discord feedback loop

#### 2c.1 What the data says (measured 2026-11-30)

- **Plex's own ratings are not a channel.** Plex's DB backup (2026-11-30) has 72 rated items, 65 of them by the owner; just 7 come from all 45 friend accounts combined. Friends don't rate in Plex.
- **Volume:** in the last 365 days about **5.9 finished movies a week across the whole server** (≥85%), plus about 6 user-season touches a week on TV.
  - Picks are 7 a week. At the ~40% baseline that's about 3 conversions a week, and only the share by Discord-mapped viewers can be prompted, so **picks-only prompting yields about 1–2 prompts a week**. That's too thin for the ≥8-resolved-per-bucket multipliers this year.
  - Prompting on any finished movie or season is still only **about 6–8 a week** among mapped viewers: low enough not to annoy (about one prompt per viewer every few weeks).
- **Identity coverage:** Seerr 3.5.1 holds `discordIds` for **15 of 39** Seerr users. Of the **29 Plex users active in the last year**, 25 are in Seerr and **12 have a Discord ID, covering 62% of plays**. The mapping is free for most of the signal; the long tail needs manual mapping. Seerr's global Discord agent is disabled, so these IDs were entered by the users themselves.
- **Tautulli v2.18.2** has an `on_watched` trigger and template parameters `user_id`, `username`, `rating_key`, `grandparent_rating_key`, `themoviedb_id`, `thetvdb_id`, `media_type`, `season_num`, `episode_num`, `plex_url`.
  - An existing Discord notifier, "Activity Feed" (id 1), **already posts "{user} ({player}) has watched {title}" on every watched event**. So per-user watch activity is already broadcast to some Discord channel (which one, and who can see it, is unknown).
  - Tautulli's watched threshold is **85%**; the engine counts a movie as finished at **50%**.

#### 2c.2 Trigger: poll Tautulli, don't use a webhook (for the MVP)

| Option | For | Against |
|---|---|---|
| **Engine polls Tautulli `get_history` every 10 min** (`after` = last seen) | No change to Tautulli and no inbound auth surface. Survives engine downtime (it catches up). Reuses the existing client and ID resolution. Dedupe via `watch_event` | Up to 10 min latency (irrelevant for a "how was it?" DM) |
| Tautulli Webhook agent on `on_watched` → `http://media_plex-recommender:8080/hooks/tautulli` over the overlay, with a shared-secret header | Immediate; event-driven | Changes a live service's config. Missed while the engine is down. One more secret |

**Recommendation: polling.** Revisit only if latency matters. "Finished" for prompting means `watched_status == 1` (Tautulli's 85%). For TV, prompt once per user per season, when the season's last aired episode is watched. Conversion accounting stays at the design's 50%.

#### 2c.3 Delivery: a bot is required, and gateway mode avoids exposure

Interactive buttons need messages sent by a Discord **application**. A plain channel webhook (like "twosclub Admins") can post, but it can't receive button clicks. So there are two ways to receive interactions:

| Option | For | Against |
|---|---|---|
| **Gateway bot** (discord.py 2.x, default non-privileged intents, member cache off) on the engine's event loop | **Outbound websocket only: no public hostname, no tunnel change.** Button clicks arrive over the same connection. About 30–50 MB | A long-lived connection to babysit (reconnects are handled by the library). The bot shows as "online" |
| HTTP interactions endpoint (Discord POSTs to a public URL, Ed25519-signed) | Stateless; no persistent connection | Needs a **public** path through the Cloudflare tunnel and NPM to the engine. A WAN-exposure change on a service that can add titles to Radarr |

**Recommendation: gateway bot.**

Owner one-time steps: create the application in the Discord developer portal and invite it to the server with `Send Messages` + `Use Application Commands`. The token goes in nuc8-1 `.env` as `RECOMMENDER_DISCORD_BOT_TOKEN`.

DMs only reach users who **share a server with the bot** and allow DMs from server members. **Unverified:** how many mapped users are in the twosclub Discord server. When a DM fails (Discord error 50007), mark the prompt `undeliverable` and fall back to the weekly digest only.

#### 2c.4 Two message types

1. **Post-watch DM** to a mapped viewer when they finish any movie or season (all titles by default; per-user setting `all | picks | off`). At most 1 per user per day and 3 per week; prompts expire after 7 days.
   - Text: "You finished *The Capture* S1 on twosclub. How was it?"
   - Buttons: **👍 Loved it**, **👎 Not for me**, **🔕 Stop asking**.
   - If the title is an engine pick, the line adds "(a twosclub Collection pick)".
2. **Weekly digest**, posted to one channel by the bot after the Monday run, listing the new picks with their template reasons ("Because 13 people watched *Severance*").
   - Each title gets a select menu or buttons: **👀 Interested**, **✅ Seen it elsewhere**, **🙅 Not for me**.
   - Anyone can click. The interaction carries the Discord user ID, which is mapped to Plex; unmapped clickers get an ephemeral "ask the owner to link you".
   - **This is where "seen elsewhere" really belongs.** After someone finishes a title on Plex, "seen it elsewhere" makes no sense. Before they watch, it's exactly the signal the `saturation` feature only guesses at.

Also: a `/twosclub` slash command (`settings`, `why <title>`) that answers ephemerally from the same explain API.

#### 2c.5 Identity mapping (Plex user ↔ Discord user)

The order of truth:

1. **Seerr `discordIds`**, synced read-only each poll: `GET /api/v1/user` → `plexId`, then `GET /api/v1/user/{id}/settings/notifications` → `discordIds`. Tautulli's `user_id` and Seerr's `plexId` are both the plex.tv account ID, so the join is exact.
2. **Manual mapping** in the console: a dropdown of active Plex users × the bot's guild members. That's 17 active users to map by hand at most.
3. **Self-serve** later, through the portal's Plex sign-in (phase 4). Never a bare `/link <plexname>` command, which anyone could spoof.

Encouraging friends to fill in their Discord ID in Seerr also helps Seerr's own notifications.

#### 2c.6 How feedback becomes a signal

| Verdict | Effect | Where |
|---|---|---|
| 👍 on a finished title | Engagement +0.5 on top of the finished 1.0 for that user and title. The title ranks higher as a seed | `profile.py` step 1 (it already handles owner ratings ±1) |
| 👎 on a finished title | Engagement −1.0 for that user and title, the same as the design's thumbs-down. A disliked finished title stops being a seed, and its genres lose weight for that user | `profile.py` |
| 👍/👎 on a **pick** | Also counts in the §4.7 feedback buckets (source, top genre, familiarity band) as an **early** outcome. 👍 = success, 👎 = failure, weighted 0.5 against a real 60-day conversion, same Beta(2,2) smoothing and [0.7, 1.3] clamp | `lifecycle.py` multipliers |
| ✅ Seen elsewhere | 1) Counts as a finished play for that user's taste profile (they watched it, just not here). 2) The pick is **excluded from the conversion denominator**: it's not a miss, it's a discovery failure. 3) Per familiarity band, the seen-elsewhere rate calibrates the `saturation` weight or band multiplier, replacing the guess in design §4.5 with data | `profile.py`, `lifecycle.py`, report |
| 👀 Interested / 🙅 Not for me (digest) | Weak ±0.25 signal per user and title. Reported per pick, so the owner sees early reception weeks before conversion resolves | report and console only at first |

Everything goes through the existing per-user normalization and the 15% user cap, so one enthusiastic clicker can't steer the server.

The LLM prompt keeps its no-usernames rule. Feedback text is never sent to the LLM.

### 2d. Viewer portal

**What Plex allows (verified where marked):**

- **Sign-in with Plex (PIN/OAuth flow):** `POST https://plex.tv/api/v2/pins?strong=true` with `X-Plex-Client-Identifier` and `X-Plex-Product`, then redirect to `https://app.plex.tv/auth#?clientID=…&code=…&forwardUrl=…`, then poll `GET /api/v2/pins/{id}` for `authToken`, then `GET https://plex.tv/api/v2/user` for the account ID and username.
  - Seerr already uses this flow for the same friends (`newPlexLogin: true`, 38 of 39 Seerr users are Plex users, verified). The exact endpoint shapes are **unverified here** (testing would have created a PIN on plex.tv).
  - **Authorization:** allow only plex.tv account IDs present in Tautulli's user list (57, verified) or in the server's shared-users list. Keep the token only for the session (or not at all). Issue our own signed session cookie holding the Plex account ID.
- **Per-user library access:** friends can be shared different libraries. The portal must filter by each friend's shared sections, from plex.tv's shared-servers list via the owner token (**unverified** endpoint and shape), or it will show titles a friend can't open.
- **Deep links:** `https://app.plex.tv/desktop/#!/server/{machineIdentifier}/details?key=%2Flibrary%2Fmetadata%2F{ratingKey}`. That's the form behind Tautulli's `{plex_url}` parameter (verified that the parameter exists). It opens Plex Web on desktop. On phones it may hand off to the Plex app (**unverified**).
  - **There's no way to open a title on a TV's Plex app from a web page.** This is the core adoption problem the owner already suspects.
- **Reaching the TV after all (unverified, unofficial):** a portal or Discord button "Add to my Plex Watchlist" via plex.tv's Discover API, using the viewer's own token. The title then appears in their Watchlist row on every Plex client, TVs included. It needs the viewer's Plex token at click time, and the API is undocumented and has changed before. Worth a spike before the portal is greenlit, because it turns a phone tap into something on the TV.
- **The other TV path needs no portal:** per-user Plex playlists (Kometa `playlist_files` can sync to named users, or the Plex API with each user's server token). That would be "For you" rows on TVs. It conflicts with the PRD's household-only scope and shows TV as episodes, so it's listed only as an option.

**Hosting and exposure (when built):**

- **A separate service** from the same image (`recommender portal`) on nuc8-2. It reads `engine.db` in read-only mode (same uid, so WAL readers work) and writes feedback by calling the engine's internal API over the overlay. A portal bug can then never reach the config, the scheduler or the Radarr keys.
- Public hostname through the Cloudflare tunnel → NPM (for example `picks.whatasave.space`), **no** LAN access list, with the existing direct-path guard and real-IP config applied unchanged. Only the portal's routes exist on that service. The admin app is never proxied publicly.
- **Cloudflare Access is not a fit for viewers:** the free Zero Trust plan is 50 seats, there are 57 Plex users, and Access gives an email, not a Plex identity. It *is* a good fit for remote owner access to the console (1 seat) if Tailscale isn't enough.
- Kuma: a public HTTP monitor on the portal URL, like Seerr's.

**My read:** the portal's value depends on adoption, and the measured behaviour says friends live in Plex clients and Discord, not in web tools (Seerr has 39 users, Tautulli guest access is off, Plex ratings are unused). Gate it on phase 2 numbers: if fewer than about a third of mapped viewers ever click a Discord button within 6 weeks, a portal won't do better.

---

## 3. Deployment and operations

| Piece | Runs where | Memory | Exposure | Auth |
|---|---|---|---|---|
| Engine + control API + console + Discord bot (one process) | `media_plex-recommender`, nuc8-2 (unchanged placement) | Limit 256 → **384 MB** | `recommender.swarm.localdomain` → NPM (nuc8-1) → `media_plex-recommender:8080` on the `smarthomeserver` overlay. **NPM access list 1 (LAN).** Remote: Tailscale, which already advertises the LAN | LAN ACL plus **CSRF protection** (Origin/Referer check and a token on every POST: a LAN-only, no-login admin with state-changing POSTs can otherwise be triggered from any web page opened on the LAN). Phase 3: owner-only Plex sign-in (owner's plex.tv ID), reusing the portal's auth code |
| Discord gateway | Same process, outbound only | Included | None | Bot token |
| Viewer portal (phase 4) | Separate service, nuc8-2, same image | about 80 MB | Public through tunnel → NPM | Plex sign-in, allow-list of server users |

Nothing goes on nuc8-1 except an NPM proxy host. nuc8-1 has about 1.5 GB free, and the decisions log says to keep load off the manager.

**Secrets (AGENTS.md rule 3):**

- New values go in nuc8-1 `~/smarthomeserver/.env` with their names in `.env.orig`: `RECOMMENDER_DISCORD_BOT_TOKEN`, `RECOMMENDER_SESSION_SECRET` (cookie signing), and later `RECOMMENDER_PLEX_CLIENT_ID` (not secret, but keep it with the others). Wire them in `media.yaml` the same way as the existing `RECOMMENDER_*`, and update the 1Password copy.
- Nothing secret goes in `config.yaml`, `config_version` or the repo. The Discord application's public key and IDs aren't secrets.
- Discord and Plex user IDs count as "user IDs" under rule 3: they stay in `engine.db`, never in repo files or commit messages.

**Monitoring (Uptime Kuma):**

- Keep the weekly push monitor (8-day interval).
- Add one **heartbeat-pusher** entry (`KUMA_MONITORS`, the existing pattern for LAN services, since Fly-hosted Kuma can't reach LAN names): `http://media_plex-recommender:8080/healthz`. It returns 200 only if the scheduler task is alive, the last Tautulli poll is under 30 min old, and (once enabled) the Discord gateway is connected or reconnecting for under 15 min. Discord admins notification only.
- The portal, later, gets a public HTTP monitor.

**Backups:**

- `engine.db` is already covered by the nightly `VACUUM INTO` dump, rsync and the 2-week ZFS snapshots. Feedback and config versions are the only irreplaceable new data, and up to 24 h loss is acceptable.
- Before migration v3: a one-off `.backup` copy (also see §1.4). Put a pre-migration copy in code: `DB._migrate` should `VACUUM INTO engine.db.pre-v{N}` before it runs a new migration.

**Deploys** don't change: rsync the repo to nuc8-2, `docker build`, then `docker service update --force` from nuc8-1. Adding port 8080 to the service needs no published port: NPM reaches it over the overlay.

---

## 4. Phased plan

Agent-days assume the current code quality and test setup (pytest with recorded fixtures).

| Phase | Work | Effort | Done when |
|---|---|---|---|
| **0. Now (owner, 1 min)** | One-off `.backup` of prod `engine.db` on nuc8-2 (§1.4) | 1 min | Copy exists before Mon 7 Dec |
| **1. Lineage (MVP part 1)** | Migration v3 (lineage, config_version, owner_rule tables); `persist_cycle`; `recommendation_event`; `busy_timeout`, per-thread connections, `run_lock`; pre-migration copy; cache-first replay mode; **backfill runs 1 and 3**; report shows "why not X" | 1 day | `SELECT` gives the seed edges for all 31 live picks; tests show replay gives identical lineage |
| **2. Console (MVP part 2)** | FastAPI + Jinja/htmx in the container; uvicorn main with scheduler task; runs, run detail, title search, **pick explain graph** (Cytoscape), run × lane graph; `/healthz`; NPM host `recommender.swarm.localdomain` with LAN ACL; heartbeat-pusher entry; limit 384 MB; docs (services.md, media.md, ops-log) | 1.5 days | Owner opens the console on the LAN and sees why each live pick was made |
| **3. Tuning (MVP part 3)** | Override layer with guardrail validators; config editor; **what-if diff**; apply and rollback; owner rules (mute seed, ban title or keyword); optional "run now"; CSRF | 1 day | Owner changes a weight, previews the diff, applies it; the next run records the version |
| **4. Discord loop** (in parallel with 2–3 if two agents) | Owner creates the Discord app (manual). Tautulli poller and `watch_event`; identity sync from Seerr plus manual mapping page; gateway bot; post-watch DM; weekly digest with seen-elsewhere; rate limits and opt-out; feedback table and inbox; 👍/👎 into `profile.py`; feedback columns in the report | 2–2.5 days | First real responses recorded; the weekly report shows reception per pick |
| 5. Feedback into scoring | Early-outcome weighting in the multipliers; seen-elsewhere denominator rule and saturation calibration; lineage-over-time view | 1 day, **after about 8 weeks of data** | Multipliers move off 1.0 with data behind them |
| 6. Portal (gated) | Only if phase 4 engagement clears the bar in §2d. Spike first: Plex sign-in, shared-section filtering, Watchlist add. Then a separate public service | 3–5 days | n/a |

**The MVP is phases 1–3 (about 3.5 agent-days).** With a second agent, run phase 4 in parallel: it touches `profile.py` and new modules, while the console work touches `cli.py`/`db.py`/web, so the overlap is only in `db.py` migrations. Settle that by agreeing the v3 schema above first.

### Risks and unknowns

**Verified on 2026-11-30 (read-only):**

- What the engine persists (code and both DBs): the gaps in §1.2 are real, and the profile isn't stored despite the design doc.
- Replay determinism depends on cache rows that get overwritten (deadline Mon 7 Dec).
- Warm-cache what-if is about 0.8 s and about 92 MB RSS.
- nuc8-2 has about 2.1 GB available; the engine container is idle between runs.
- Tautulli 2.18.2 `on_watched` and its template parameters; the existing "Activity Feed" watched notifier; the 85% watched threshold.
- Seerr 3.5.1 field is `discordIds` (a list); coverage is 12 of 29 active users, 62% of plays.
- Plex friend ratings are near zero (7 rows from 45 friend accounts).
- Prompt volume estimates (from 365 days of plays in the prod snapshot).
- Tautulli guest access is off; `twosclub.whatasave.space` is Tautulli behind its own login.
- The engine is on the `smarthomeserver` overlay (`media.yaml` default network), so NPM can reach it by service name.

**Not verified:**

- How many mapped users share a Discord server the bot can join, and their DM settings. This decides DM reach.
- Exact plex.tv PIN, shared-servers and Discover-watchlist API shapes (not tested to avoid writes to plex.tv).
- Whether `app.plex.tv` links open the mobile app.
- Discord's rule that a bot must have connected to the gateway at least once before REST DMs work. Moot with a gateway bot.
- The Tautulli Webhook agent's availability. It's standard in 2.x, but the agent list isn't enumerable through the API without creating one; it isn't needed with polling.

**Risks:**

| Risk | Mitigation |
|---|---|
| One process: a web or bot bug crashes the weekly run | asyncio task isolation with exception logging; Swarm `restart_policy: any`; heartbeat and weekly Kuma monitors; the run itself stays in a worker thread behind a lock |
| SQLite contention (what-if or feedback writes during a run) | WAL + `busy_timeout`; what-ifs blocked while a live run holds the lock |
| Low feedback volume: multipliers stay at 1.0 for months | Prompt on all finished titles; feed 👍/👎 into the profile (useful immediately) rather than only into multipliers; report reception per pick |
| Prompts feel intrusive to friends | Caps (1/day, 3/week), one-click stop, digest-only fallback; the owner decides scope (Q2) |
| Gaming or skew from one heavy clicker | Existing per-user normalization and 15% cap apply to feedback too |
| Console changes cause disk blow-ups | Hard caps in the validator (≤5 per lane, ≤12 per week); preflight unchanged |
| Usernames leak beyond the owner | Viewer-facing surfaces (digest, portal, `/twosclub why`) use counts only ("4 people watched"), the same as today's reasons |

---

## 5. Questions for the owner

1. **Discord bot account.** Can we create a Discord application ("twosclub" bot) and add it to the server your friends are in? Is there one server most viewers belong to? *Default: yes, one bot in the existing twosclub server, gateway mode (no public endpoint), permissions limited to sending messages and slash commands.*
2. **What triggers a prompt, and where.** DM viewers after *any* finished movie or TV season (about 6–8 prompts a week server-wide, at most 1 per person per day, one-click stop), or only after finishing a twosclub pick (about 1–2 a week, likely too few to learn from)? Plus a weekly digest of new picks in a channel: which channel? *Default: any finished title, by DM; digest in the channel where Tautulli's "Activity Feed" already posts.*
3. **Identity mapping.** OK to treat the Discord IDs friends entered in Seerr as the link to their Plex account (covers 12 of 29 active viewers, 62% of plays), map the rest by hand in the console, and ask friends to add their Discord ID in Seerr? *Default: yes; no self-serve linking until a portal exists.*
4. **Exposure.** Keep the console LAN-only (`recommender.swarm.localdomain` with the LAN access list; remote use over Tailscale), with no new public hostname until a viewer portal is approved? *Default: LAN-only.*
5. **Tuning authority.** May a console change take effect on the next Monday run without any other review, and do you want a "run live now" button that adds titles immediately? I'd enforce hard ceilings in code: at most 5 picks per library per week, 12 total. *Default: yes to both, with a typed confirmation for "run now" and those ceilings.*
6. **Per-person visibility.** In your console, may the graph name which viewers drove a pick ("alice and bob finished *Severance*"), with feedback stored per Plex account? Everything viewer-facing would show counts only. *Default: names visible to you only; counts everywhere else.*
