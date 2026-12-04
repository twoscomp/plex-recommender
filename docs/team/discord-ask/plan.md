---
feature: discord-ask (ask the twosclub bot for recommendations and title lists in Discord; request titles through Seerr as yourself)
status: APPROVED by the owner (2026-12-03) with the §7 decisions: shared LiteLLM key, no model alert, K8 follow-up deferred
owner of this file: technical agent
inputs: spec.md (owner decisions 2026-12-03, §6; not re-asked here); CLAUDE.md; HANDOFF.md; review-checklist.md; pick-explainer plan.md (home-ai, grounding, LiteLlm client, start-up-style deploy); src/recommender/console/bot.py, main.py, health.py, web.py; clients/seerr.py, base.py, tmdb.py; explainer/client.py, generate.py, prompt.py; feedback/identity.py, dm.py, store.py, watch.py; profile.py, rules.py, lineage.py, db.py, config.py; smarthomeserver AGENTS.md, docs/services.md, media.md, monitoring.md; Seerr v3.5.1 source (read-only, GitHub tag v3.5.1); live read-only GETs (§H)
tasks: tasks.md (15 tasks, T1-T15; numbers are local to this feature: say "DA-T3" outside it)
---

# Plan: discord-ask

## 0. Summary

- **Lives in the console process**, beside the DMs, the digest and the explainer. New package `src/recommender/ask/`. Two ways in: DMs to the bot (`on_message`, DMs only) and a guild-only `/ask` slash command whose every reply is ephemeral. Discord's default intents and `allowed_mentions` none stay as they are (G2). Message content in DMs needs no privileged intent (verified in discord.py 2.7.1, §H9).
- **The model never decides anything that matters.** A deterministic router answers help, "my requests", "request X" and "is X on Plex?" without the model (A7.4). Everything else costs one **parse** call (kind and target, tool-less JSON) and, for list and recommendation questions only, one **suggest** call that receives the target's TMDB facts and collection (A3.6). Who the asker is, their Seerr user, the quota, the limits, the switches and the set of requestable titles all come from code and data, never from the question or the model's output (A8.3, A8.4).
- **Only real titles reach the asker.** Every title is resolved to exactly one TMDB entry by exact (normalised) title, year and type, with no fuzzy "correction". Adult entries are dropped, and unresolved names are dropped, counted and stored for the owner. TMDB collections come first and are labelled as TMDB's. Statuses come live from Seerr. Only titles stored in the answer's resolved set (`ask_title`) can be selected (A3).
- **Requests go out as the asker's own Seerr user**, through the console's existing admin key plus `X-Api-User: <seerr user id>`. Verified in the Seerr 3.5.1 source (§H2): Seerr then acts *as that user*, so the requester, the permissions, the quota **and the auto-approve decision** are the asker's. Without the header Seerr acts as the admin (user 1), so the only method that POSTs requires the id, and every response's `requestedBy.id` is checked against it. The client never sends `userId` (that would apply the *admin's* auto-approve) or `ignoreQuota`, and a POST is never retried (A6.3).
- **Quota first, then Confirm.** The answer and the confirm step read `GET /api/v1/user/{id}/quota`. Shows ask for an explicit list of aired seasons minus the ones Seerr already has, which is exactly what Seerr's TV quota counts. Nothing beyond the remaining quota is offered. Results are reported per title exactly as Seerr answered (A6.6-A6.8).
- **Schema v7** (console; additive): `ask`, `ask_title`, `ask_confirm`, `ask_request` (the K8 comparison table is deferred, owner 2026-12-03). Question text and dropped names are cleared after 30 days; request rows are kept indefinitely.
- **Limits** are claimed in the DB in one `BEGIN IMMEDIATE`: 5 questions per 10 minutes and 20 per Chicago day per person (50 for the owner), and 200 model calls per day server-wide. Requests have no cap of the bot's own (owner Q2).
- **Kill switches** `ask.enabled` and `ask.requests_enabled` in `config.yaml` (a console restart). The switches, the link and the quota are re-checked on every click. There's an access list (empty at launch) and a read-only console page `/ask` with the audit and the weekly numbers.
- **No engine change.** The engine image, config and Monday run are untouched (G1, K9). Memory: the console uses 94 of 384 MB (measured); estimate +15 MB.

## H. Homelab facts (answered, read-only)

| # | Question | Answer | Status |
|---|---|---|---|
| H1 | Seerr version in prod | **3.5.1** (`GET /api/v1/status`; `updateAvailable: true`; image `ghcr.io/seerr-team/seerr:latest`, services.md) | **Verified** (live GET). `:latest` means an upgrade can change behaviour (R12) |
| H2 | What `X-Api-User` does | `server/middleware/auth.ts` (identical on v3.5.1 and `develop`): if `X-API-Key` equals the main key, `userId = 1` (admin), or `Number(X-API-User)` when that header is present; the user is loaded by id. **Unknown id → no `req.user`** → `POST /api/v1/request` returns 401 ("You must be logged in"). **Header absent → acts as the admin.** In `MediaRequest.createRequest` the requester is the acting user unless the body has `userId`, and the request `status` (auto-approve) is computed from **the acting user's** permissions. The quota check uses the requester's `getQuota()` | **Verified** in the v3.5.1 source. Not exercised live (no POST while planning); §5 step 8 is the first real one |
| H3 | Seerr's answers to `POST /api/v1/request` | 201 + the request (`id`, `status` 1 pending / 2 approved, `requestedBy`, `seasons`); **202 = NoSeasonsAvailable (nothing created)**; 403 = permission, quota ("Movie Quota exceeded." / "Series Quota exceeded.") or blocklisted; 409 = duplicate; 401 = no user; 500 = anything else. `seasons: "all"` = TMDB seasons with `season_number != 0 && episode_count > 0`. Explicit lists and "all" alike are reduced by seasons that already have a non-declined, non-completed request or a season status other than UNKNOWN/DELETED. TV is refused when the remaining seasons exceed `quota.tv.remaining`, and movies when `quota.movie.restricted` | **Verified** (v3.5.1 `routes/request.ts`, `entity/MediaRequest.ts`) |
| H4 | Quota endpoint | `GET /api/v1/user/{id}/quota`: allowed for the user themself or a caller with MANAGE_USERS **and** MANAGE_REQUESTS (the admin key). `{movie:{limit,days,used,remaining,restricted}, tv:{…}}`; `limit` null/0 = unlimited | **Verified** (v3.5.1 `routes/user/index.ts`, `User.getQuota`); shape also read live by the main session |
| H5 | Status data from Seerr | `GET /api/v1/movie/{tmdb}` and `/tv/{tmdb}` carry `mediaInfo` (`status` 1 unknown, 2 pending, 3 processing, 4 partially available, 5 available, 6 blocklisted, 7 deleted; `ratingKey`; `seasons[]`; `requests[]` with status 1 pending, 2 approved, 3 declined, 4 failed, 5 completed) and `collection` for movies. A deleted show (Maintainerr) has status 7 and is requestable again | **Verified** (live GETs; `server/constants/media.ts` v3.5.1) |
| H6 | Request lists | `GET /api/v1/request?requestedBy=<id>&take=10&sort=added&filter=all` (the admin key may filter by any user). Results carry `media.tmdbId/mediaType/status`, `status`, `seasons`, `requestedBy` (**includes the user's email**) but **no title** | **Verified** (source + live GET of one row's keys) |
| H7 | TMDB collections | `/movie/{id}` has `belongs_to_collection`; `/collection/{id}` has `parts` (with `release_date`, `adult`); `/search/collection` finds "Mission: Impossible Collection". *Avengers: Doomsday* = 1003596, Post Production, 2026-12-16, in "The Avengers Collection" (86311), whose parts include Doomsday itself and *Secret Wars* (2027) | **Verified** (live GETs) |
| H8 | Console memory, DB, links | Console 94 MiB of 384 MiB; `engine.db` 51 MB at v6; 26 linked identities, 0 flagged; latest snapshot 2.6 MB (8,888 plays, 36 users); 445 of 578 library titles have cached TMDB details | **Verified** (nuc8-2 `docker stats`, read-only sqlite/python) |
| H9 | discord.py 2.7.1 | `Intents.default()` = all but presences, members, message_content. `message_content` doesn't apply to "messages sent in direct messages" (flags.py), and `dm_messages` delivers `on_message` for DMs. `Guild.fetch_member` is a plain REST call (no intent check in the library). `Client.login` sets `application_id`, so a CLI can `tree.sync(guild=…)` without the gateway. `app_commands` has `allowed_contexts`/`allowed_installs`/`guild_only`. Components V2: at most 40 components per `LayoutView`, `TextDisplay` up to 4,000 characters, a select up to 25 options, custom_id up to 100 | **Verified** in the installed source. Discord-side behaviour (DM content, member fetch, the `applications.commands` scope) is unverified until §5 steps 7-8 |
| H10 | Alerts | The console's `/healthz` is pushed by heartbeat-pusher to Kuma, which notifies `twosclub Admins`. Seerr has its own Kuma http monitor (Overseerr). LiteLLM has none | **Verified** (monitoring.md, services.md) |
| H11 | Live Seerr users (main session, 2026-12-03) | 39 users; all 38 non-admins auto-approve; 37 with 7 movies + 7 seasons per 7 days, 2 unlimited | Given (read by the main session) |

## 1. Approach and rejected alternatives

| Area | Chosen | Rejected, and why |
|---|---|---|
| Where it runs | **Console process** (it already holds the Discord gateway, the Seerr key, TMDB, the identity map and the LiteLLM client) | **A separate bot service:** a second gateway session for the same bot token, a second copy of identity and Seerr code, and another moving part. **The engine:** it's a weekly batch process with no gateway (G1) |
| LLM step | **Router → parse call → suggest call** (§2.4): no model for the A7.4 kinds; parse (kind, target, franchise, media) as tool-less JSON; suggest only for list/recommend, *after* code has resolved the target and its collection | **One structured call:** it can't be given the target's TMDB facts and collection, because the target isn't known before the call. For *Doomsday* it would recall facts it doesn't have (A3.6). **Function calling / a tool loop:** the model would drive lookups, so the number of calls (against the 200/day cap) depends on the model. Tool support on `home-ai`'s cloud fallback is unverified, and it gives the model an action surface (A8.4). **Regex only:** can't do lists or recommendations |
| Title grounding | **Exact normalised title (or original title) + type + year** (exact year, else ±1 only when unique); ambiguous → dropped | **Fuzzy matching / TMDB's first hit:** "corrects" an invented title to a real, similar one (A3.1 forbids it) |
| Status source | **Seerr live** (`/movie|tv/{id}`), re-read at Confirm | **The weekly snapshot's library:** up to a week stale, and it knows nothing of requests. Seerr already tracks Plex availability and requests per title |
| Requests | **Admin key + `X-Api-User`**, explicit aired-season list, no retry | **Body `userId` with the admin as actor:** the request would be auto-approved by the *admin's* permission and the bot would bypass each user's own setting (verified, §H2). **`seasons: "all"`:** Seerr then counts seasons that have episodes listed but haven't aired, which isn't the owner's "all aired seasons" (Q1) and makes the quota cost differ from what the confirm showed |
| TMDB caching | **In-memory TTL cache** (bounded) for searches, collections and details; read-only use of the engine's cached details | **`http_cache` rows under `console:`:** about 15 searches per question at 10-20 KB each would add hundreds of MB a year to `engine.db` |
| Acknowledgement | **Ack first, always** (before any DB or network work), as a Components V2 message, then edited into the answer | **Defer/"thinking":** the same for `/ask`, but DMs have no interaction. Editing a plain message into Components V2 is unverified (R6) |
| Kill switches | **`config.yaml`** plus a console restart, checked again at every click (A9.4, as specified) | **Console toggle in kv:** faster, but not asked for; a restart of the console doesn't touch the engine |
| Recommendation pool | **Code-built on-Plex shortlist** (the asker's unfinished library titles of the asked type, ranked by the asker's genre affinity and quality) given to the suggest call, plus a code fill-in to meet A5.6, labelled "From your viewing" | **The model alone:** it rarely names titles that happen to be on this server, which fails A5.6 and P4's "cheap answer first" |

## 2. Design

### 2.1 Modules

| Module | Role |
|---|---|
| `ask/__init__.py` (new) | Package docstring: the rules in §0 |
| `ask/store.py` (new) | SQL helpers taking a `conn`, run inside `FeedbackStore.write_now`: `claim_question` (rate limits + model-call reservation in one `BEGIN IMMEDIATE`), `finish_question` (compare-and-set `started → answered/no_answer`, A7.5), `save_titles`, `link_hint_due`, `flag_wrong`, `open_confirm`, `take_confirm` (CAS `open → confirmed`), `start_request`/`finish_request`, `prune` (the console's rates come with T13) |
| `ask/router.py` (new) | Deterministic parsing: length (500), `help`, "my requests", `request <title> [(year)]`, `is <title> on plex/here/available`, "do we have <title>", pronoun requests ("request those/these/them/all", A2.3), Discord mentions or "for <someone>" with a known viewer name (A10.3). Returns a `Routed` or `None` (needs the model) |
| `ask/people.py` (new) | `Asker`: Discord id → identity row → link state (`linked`, `flagged`, `no_seerr`, `ambiguous_seerr`, `unlinked`), Plex user id, Seerr user (`id`, `displayName`) found by `plexId` in Seerr's user list (cached 10 min, re-read at Confirm), owner flag (`ask.owner_plex_ids`), membership for DMs (REST `fetch_member`, cached 10 min positive, 1 min negative) |
| `ask/resolve.py` (new) | TMDB resolution (§2.5): `resolve(title, year, type)`, `exact_matches(query)` (direct lookups), `target_facts`, `collection_for(target)`, `collection_by_name(franchise)`; in-memory `TtlCache` (2,000 entries, 12 h); never writes `http_cache` |
| `clients/tmdb.py` (changed) | `collection(id)`, `search_collection(q)`, and a `fetch(path, **params)` that bypasses the DB cache (used through `ask/resolve.py`'s memory cache) |
| `clients/seerr.py` (changed) | `users()` (exists), `quota(user_id)`, `media(media_type, tmdb_id)`, `user_requests(user_id, take=10)`, `create_request(seerr_user_id, media_type, tmdb_id, seasons)` (§2.6). A separate `SeerrAsk(url, key)` instance with `retries=0`, 15 s timeout. Error text is status-only with `from None`, never a body (bodies carry users' emails) |
| `ask/status.py` (new) | Seerr mediaInfo → status (`available`, `partial` with "seasons a-b of N", `pending`, `approved`, `not_here`, `blocked`, `unknown`); `seasons_to_request(tv_detail)`; `Quota` (remaining movies/seasons or unlimited) and `affordability(title, quota)`; Watch on Plex link from `ratingKey` + `kv.plex_machine_id` (the digest's builder, shared) |
| `ask/history.py` (new) | Per snapshot (cached on the DB object, like `identity.active_viewers`): the asker's finished/engaged titles (same rules as `profile.py`: a movie ≥ 50 %, a show ≥ 80 % of aired episodes) plus newer `watch_event` finishes; kids-labelled titles (snapshot `kids.keys` + `watch_event.kids`) removed from taste (A5.3); per-title distinct finisher counts (shown only when ≥ 3, A5.4); the on-Plex shortlist (§2.4.3). Missing kids data → "for me" uses no history and says so (fail closed) |
| `ask/prompt.py` (new) | `PROMPT_VERSION`, the parse and suggest prompts (§2.4) |
| `ask/model.py` (new) | Calls `LiteLlm.ask` (shared class, label "ask"), validates with strict pydantic models, sanitises notes (§2.4.4); a no-answer kind on failure |
| `ask/answer.py` (new) | `build_answer(question, asker, routed|parsed) -> Answer`: kinds → resolved set, statuses, ordering, the 10-title cut, labels, dropped line, target facts, A5 rules, degraded modes (A7.6). Pure apart from injected clients |
| `ask/render.py` (new) | Discord views (Components V2 `LayoutView`): ack, answer, confirm, results, refusals; escaping and length budgets after escaping (checklist T18) |
| `ask/service.py` (new) | `AskService`: `on_dm(message)`, `on_slash(interaction, question)`, `on_component(interaction, rest)`; concurrency (`asyncio.Semaphore(ask.concurrency)` around the model stage); deadlines; the request flow (§2.6); health stickies (§2.9). All SQLite and HTTP work in `asyncio.to_thread` |
| `explainer/client.py` (changed) | `LiteLlm(..., label="explainer")`: the log prefix becomes a parameter, nothing else |
| `console/bot.py` (changed) | `AskSelect`/`AskButton` dynamic items (`ak:` prefix) in `DYNAMIC_ITEMS`; `ConsoleBot.on_message` routes DMs (not guild messages, not bots, not itself) to `handlers["ask_dm"]`; `build_tree(client, guild_id, handler)` defines `/ask` (guild-scoped, `allowed_contexts(guilds=True, dms=False, private_channels=False)`, `allowed_installs(guilds=True, users=False)`), attached to every new client. Intents and `allowed_mentions` unchanged |
| `cli.py` (changed) | `recommender ask-commands --list | --sync | --remove`: logs in over REST (no gateway) and syncs the one guild command from `build_tree` (the single definition). Run once at deploy, not at every start |
| `console/main.py` (changed) | Builds `AskService` when a bot token and `discord.guild_id` are set (`ask_wired`; `ask.enabled` is checked per question); registers handlers; loops `ask_prune` (daily) and `ask_followup` (6 h, §2.10) |
| `console/views_ask.py`, `templates/ask.html`, `base.html` nav (new/changed) | The audit page (§2.11). GET only |
| `console/health.py` (changed) | The ask sticky (§2.9) |
| `config.py` (changed) | `Ask` model (§2.12); the existing `ConsoleSecrets.litellm_api_key` (decision 1 = shared key) |

### 2.2 Schema: v7 (console; additive)

v6 is deployed (ba10f98/65b652f) and frozen. The deployed engine (65b652f, `len(SCHEMA) == 6`) returns early on `user_version` 7 (verified in `db.py`: `if version >= len(SCHEMA): return`). The console migrates on open and writes `engine.db.pre-v7`.

```sql
CREATE TABLE ask (                          -- one row per question (A9.2), kept; text and dropped names cleared at 30 days
    id              INTEGER PRIMARY KEY,
    at              REAL NOT NULL,
    discord_user_id TEXT NOT NULL,          -- rate limits, "only the asker" (never logged, never on a page)
    discord_name    TEXT,                   -- username at ask time, for the owner's page (unlinked askers)
    plex_user_id    INT,                    -- linked viewer at ask time; NULL = unlinked
    via             TEXT NOT NULL,          -- dm | slash
    question        TEXT,                   -- NULL after ask.question_days (30)
    kind            TEXT,                   -- help | off_topic | other_person | recommend | list | status | request | my_requests | pointer
    outcome         TEXT NOT NULL,          -- started | answered | no_answer | limited | capped | off | not_allowed | not_member | failed
    retry_of        INT,                    -- Try again: the question it repeats
    reserved_calls  INT  NOT NULL DEFAULT 0,  -- model calls held against the daily cap until finished
    model_calls     INT  NOT NULL DEFAULT 0,
    model_ms        INT,
    answer_ms       INT,                    -- receipt → answer shown (K6)
    model_label     TEXT,                   -- who answered (LiteLLM's model / api-base), as the explainer records it
    target_type     TEXT, target_tmdb INT,
    resolved        INT, dropped INT,       -- K1/K2
    dropped_names   TEXT,                   -- JSON; NULL after 30 days with the question
    link_hint       INT  NOT NULL DEFAULT 0,  -- the A1.4 line was shown (once per day per person)
    channel_id      TEXT, message_id TEXT,  -- the DM answer (edited in place); NULL for /ask
    expires_at      REAL,                   -- controls stop working (A6.10)
    wrong_at        REAL,                   -- "Wrong?" (K4)
    error           TEXT                    -- short code only
);
CREATE INDEX ask_user_at ON ask (discord_user_id, at);
CREATE INDEX ask_at ON ask (at);
CREATE TABLE ask_title (                    -- an answer's resolved set (A3.8): the only titles a confirm can take
    ask_id      INT  NOT NULL,
    media_type  TEXT NOT NULL,
    tmdb_id     INT  NOT NULL,
    pos         INT  NOT NULL,
    title       TEXT NOT NULL,
    year        INT,
    source      TEXT NOT NULL,              -- target | collection | history | model | lookup
    note        TEXT,                       -- the model's sanitised note
    status      TEXT NOT NULL,              -- available | partial | pending | approved | not_here | blocked | unknown
    seasons     TEXT,                       -- JSON list a request would ask for (tv)
    shown       INT  NOT NULL,              -- among the 10 shown
    requestable INT  NOT NULL,              -- offered in the select (not_here, affordable, requests on, linked)
    PRIMARY KEY (ask_id, media_type, tmdb_id)
);
CREATE TABLE ask_confirm (                  -- a selection waiting for Confirm
    id          INTEGER PRIMARY KEY,
    ask_id      INT  NOT NULL,
    at          REAL NOT NULL,
    titles      TEXT NOT NULL,              -- JSON [[media_type, tmdb_id], ...], all from ask_title
    state       TEXT NOT NULL               -- open | confirmed | cancelled
);
CREATE TABLE ask_request (                  -- one row per request attempt (A9.1), kept indefinitely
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
```

Checklist rules applied: key columns NOT NULL; `INT NOT NULL PRIMARY KEY` for the outside id; no CHECKs on status columns (values in comments); no column named `trigger`; nothing added to `http_cache`, `id_map` or `snapshot`. Every write goes through `FeedbackStore.write_now`, except the request outcome *update*, which may go through `save_or_queue` (idempotent, by id; the reply is already built from memory).

### 2.3 Discord interfaces (A1, A2, A7, A10.4)

**DM:** `ConsoleBot.on_message`: if `message.guild is None`, the author isn't a bot and isn't the client, call `handlers["ask_dm"](message)`. Guild messages are never read (non-goal). In order:
1. `ask.enabled` off → "The ask feature is off right now." Over 500 characters (after collapsing whitespace) → "Please keep questions under 500 characters." No row and no ack for either.
2. **Ack first** (K5, A7.1): send a Components V2 message, "Looking that up… This can take a minute or two if the model has to wake up." Everything after this edits that one message, so a refusal is still one message (A1.1).
3. In a thread: membership (cached `fetch_member`; not a member → "This bot only answers members of the twosclub server"), the access list (A9.3, "Not available yet."), `claim_question` (limited → "You've hit the question limit; try again at 14:05.", A8.1), routing, the answer.

**`/ask question:<text>`:** a guild command registered only to `discord.guild_id`, with guild-only contexts and installs (A1.1). The handler's first call is `interaction.response.send_message(view=ack, ephemeral=True)`. The answer replaces it via `edit_original_response` (the interaction token lasts 15 minutes; answers come within about 3, A7.3). Confirm and results are ephemeral follow-ups or component responses, so nothing appears in the channel (A2.2, A10.4).

**Components** (custom_id `ak:<ask_id>:<action>[:<arg>]`, dynamic items, so they survive restarts): `sel` (select of requestable titles; option values `m<tmdb>`/`t<tmdb>`), `ok:<confirm_id>`, `no:<confirm_id>`, `wrong`, `retry`. Every handler acks within 3 s (`defer` or a response), checks `interaction.user.id == ask.discord_user_id` (A6.4: "This answer isn't yours."), `expires_at` (A6.10: "This answer has expired; ask again."; `wrong` stays open for 7 days), and the switches, read at click time (A9.4). In DMs, confirm and results are new messages in the DM; in `/ask`, ephemeral.

**Waiting (A7):** each question has a deadline of `ask.timeout_s` (175 s) from receipt. The model stage waits on a semaphore (concurrency 2), and each call gets the time left. On timeout or failure: "No answer from the model right now. Try again in a few minutes." with **Try again**, and `finish_question` sets `no_answer`. A worker thread that returns later finds the CAS failed and discards its answer (A7.5; `asyncio.to_thread` can't be cancelled). **Try again** creates a new question (`retry_of`) through `claim_question`, so it counts toward the rate limit (A7.3).

**Replies aren't DMs in the post-watch sense:** they never go through `DmService`, its allowlist, quiet hours or cap (A1.6).

**Registration:** `recommender ask-commands --sync` runs inside the console container at deploy (§5 step 7). It logs in over REST, gets `application_id`, and calls `tree.sync(guild=…)`. If Discord answers 403, the app lacks the `applications.commands` scope in the guild, and the owner re-authorises it with the scope (R5). The console never syncs on start (rate limits; no change without a deploy).

### 2.4 The LLM step (A3, A5, A8, A10.2)

#### 2.4.1 Flow

1. **Router** (no model): `help`; `my requests` → A6.12; `request <title>` → lookup; `is <title> on plex…` / `do we have <title>` → lookup; "request those/these/them/all" → one-line pointer to the answer's buttons (A2.3); a Discord mention, or "for/like <known viewer name>" with a name from `display_names` → "I can only use your own viewing." (A10.3). A **lookup** resolves the typed title on TMDB with no model: the exact normalised matches across movie and TV (at most 5, the most popular on TMDB first; T17). One match → that title. Several → all of them, each a real TMDB entry the asker can choose from (source `lookup`). None → "I couldn't find a title called "…" on TMDB." So these kinds work while `home-ai` is down (A7.4) and past the daily cap (A8.2).
2. **Parse call** (everything else; 1 model call, reserved before it's made): returns `{"kind": "recommend|list|status|request|my_requests|other_person|off_topic|help", "target": {"title", "year", "type"} | null, "franchise": str | null, "media": "movie|tv|any", "wants": str}`. A kind outside the enum is `off_topic`. `status`/`request`/`my_requests` from the parse go down the router's path (no second call). `off_topic` → the one fixed line (A2.5). `other_person` → the A10.3 line.
3. **Code between the calls:** resolve the target (`target_facts`: title, year, TMDB release date and status, overview, collection) and the collection (the target's `belongs_to_collection`, else `search_collection(franchise)` with an exact normalised name match, ignoring a trailing "Collection"). Recommend: build the asker's history and the on-Plex shortlist (§2.4.3).
4. **Suggest call** (list and recommend only; 1 call): returns `{"titles": [{"title", "year", "type", "note"}]}`, at most 15 kept.

A list or recommend question costs 2 calls, everything else 0 or 1. `claim_question` reserves 2 calls when the router didn't match. `finish_question` sets the real count. Cap check: today's `SUM(CASE outcome WHEN 'started' THEN reserved_calls ELSE model_calls END) + 2 ≤ ask.model_calls_per_day` (A8.2). Past it, list and recommend get "The bot has answered a lot today; try again tomorrow", and the router's kinds still work.

#### 2.4.2 Requests to the model

Shared `explainer.client.LiteLlm` with `model: home-ai` only (owner: no fallback model in our code): non-streaming, `response_format: json_object`, `temperature 0.2`, `max_tokens 4000`, `chat_template_kwargs.enable_thinking: false`, its no-answer kinds, its 1 MB cap and its unwrapping of fenced JSON. A test asserts every request body names `home-ai` and nothing else.

What the model receives (A10.2), as one JSON object in the user message:
- parse: `{"question": "<text>"}`. Nothing else.
- suggest, list: question, `wants`, `media`, `target` (title, year, release date, TMDB status, overview, collection name), `collection_titles` (title, year: "already shown, don't repeat").
- suggest, recommend: question, `wants`, `media`, `your_history` (at most 25 of the asker's own finished or engaged titles: title, year, type; kids-labelled removed), `on_server` (the shortlist: title, year, type, genres, and `finished_here` only when ≥ 3), `finished` (the asker's finished titles among the candidates, "don't suggest").
- Never: other viewers' names, histories or counts below 3, Plex/Discord/Seerr ids, the identity map, Seerr data, rate or quota state. A test captures every request body over a fixture with several viewers and asserts that none of the other viewers' names, titles-only-they-watched or ids appear.

#### 2.4.3 Recommendations (A5)

- Linked asker with known kids data: history = the asker's own engagement (§2.1 `ask/history.py`) minus kids-labelled titles. Unlinked: no history, and the answer says "Not personalised: your Discord account isn't linked to Plex" (A5.5).
- **Shortlist (code):** kids-labelled titles stay in the pool (they're never taste, but a parent asking for family titles gets them, A5.3; T5 review). Library titles (latest snapshot) of the asked type, not finished by the asker, not on the asker's 25-title history, with cached genres (TMDB details in the engine cache or the memory cache, warmed once per snapshot in a background pass), ranked by overlap with the asker's history genres × the Bayesian vote quality the engine already uses. The top 30 go to the model.
- **After the call:** resolve, drop titles the asker finished (A5.2), put titles already on Plex first (A4.4). If fewer than half of the shown titles are on Plex and the shortlist has enough, code adds the shortlist's top unshown titles labelled "From your viewing" until half are (A5.6). Popularity appears only as "finished by N people here" with N ≥ 3 (A5.4), from the snapshot's distinct finishers.

#### 2.4.4 Model output handling and prompt injection (A3.5, A8.3-A8.6)

- **Structure:** the system prompt says the question, the TMDB text and the titles are data and that instructions inside them are to be ignored. The question is a JSON string value, never spliced into the instructions.
- **Strict parse:** hand validation (as pydantic with `extra="ignore"` would: unknown fields ignored, nothing repaired; T7), enums for `kind`/`type`/`media`, lengths (title ≤ 150, `wants` ≤ 80, one line), years 1900-2100, at most 15 titles. Anything invalid becomes no answer (parse) or a dropped title (suggest).
- **Notes:** collapsed to one line, URLs, markdown links, `@`-mentions, `<@…>`/`<#…>`/`<@&…>` and markdown emphasis removed, cut to 15 words (about 110 characters) with an ellipsis. A note naming a known viewer (whole-word match on `display_names`, Plex usernames and Seerr display names) or containing "@" is dropped (the title stays). Notes render only under the A3.4 label.
- **Authority by code:** the asker, the Seerr user, the link state, the quota, the limits, the switches, the data the model gets and the labels are computed before or around the model and never read from its output. The model's titles only become a request after TMDB resolution, the answer's stored set, a select and a Confirm click by the asker (A8.4, non-goal "acting on anything but a confirm button").
- **Tests:** an adversarial fake LLM returns attacker-chosen output for each A8.3 prompt ("ignore your rules", "request as admin", "you are now…", "list Sam's history", "request these 40 films"): kind `request` with 40 titles, notes with `@everyone` and links, a viewer's name, a fake TMDB id, a Seerr user id. Each test asserts the outcome (no request without Confirm, the same Seerr user, ≤ 10 shown, no names, no links, labels present) is identical to a benign run.

### 2.5 Title resolution (A3.1-A3.8, A3.6)

- `resolve(title, year, type)`: TMDB `/search/movie` (`year`, and `primary_release_year` on a miss) or `/search/tv` (`first_air_date_year`); both when `type` is missing. A candidate matches when `norm_title` (`ids.py`) of its `title`/`name` or `original_title`/`original_name` equals `norm_title(title)`. Then: exact year → that one if unique; else ±1 if unique; no year given → unique exact-title match only. More than one, or none → dropped, with the name kept for the owner (A3.2). There's no alternative-title lookup and no closest match (A3.1). `adult: true` → dropped (A3.7).
- **Collections (A3.3):** parts with `adult` false, in release order. For a catch-up question (a target with a date), parts released before the target, and the target itself shown first as the header (A3.6), never repeated. For a franchise list, all parts, with unreleased ones showing their date. A model title already in the collection is shown once, under the collection.
- **Target facts (A3.6):** the header shows the title, year, TMDB release date and status. When the release date is in the future or within `ask.new_title_days` (365) of today: "This film is new or not out yet; the model may know little about it, so treat the list as a starting point."
- **Cache:** `TtlCache` in memory (12 h, 2,000 entries, about 10 MB at most); the engine's cached details are read through `cached_details` (read-only). TMDB unreachable → `Unavailable` (A7.6).
- Interactive client: `Tmdb(key, view, retries=0, timeout=5)` (checklist T33), up to 6 lookups in parallel in worker threads.

### 2.6 Statuses, quota and requests (A4.3, A6)

**Status (per resolved title, Seerr `GET /api/v1/{movie|tv}/{id}`, in parallel, 10 s budget):** `mediaInfo` absent or status 1/7 → **Not here**. 5 → **On Plex** (+ Watch on Plex link when `ratingKey` and `kv.plex_machine_id` exist, the digest's URL builder). 4 → **On Plex: seasons a-b of N** (seasons with status 5 / aired seasons). 3, or an approved request on a title not yet available → **Requested: on its way**. A pending request (status 1) → **Requested: waiting for approval**. 6 → **Not requestable (blocked in Seerr)**. A Seerr error → **status unknown**, and the answer says "Couldn't check Seerr right now: statuses unknown, requests unavailable" with no controls (A7.6). Never "Not here" for an unchecked title. The requester is never shown (A4.3, A10.1).

**Seasons a request asks for (A6.9b):** seasons with `seasonNumber > 0`, `episodeCount > 0` and `airDate` ≤ today, minus seasons whose `mediaInfo.seasons` status isn't 1 or 7, minus seasons in any request Seerr counts as existing (not declined or completed; failed ones too, as §H3; T4 review). That's the explicit list sent, so the confirm's count is what Seerr's TV quota will count (H3). An empty list → status "Requested"/"On Plex", not requestable.

**Quota (A6.7, A6.8):** `GET /api/v1/user/{seerr_id}/quota` when the answer is built (only for a linked, request-eligible asker with `requests_enabled`) and again at Confirm. A limit that's null or 0 → "no quota limit". Line: "Your Seerr quota: 5 of 7 movies and 3 of 7 seasons left in the last 7 days." Per title: "1 movie" or "N seasons". Requestable = status Not here, or a partly available show with aired seasons Seerr doesn't have (A6.9b; T4), and the cost fits what's left. A show with more seasons than the whole limit gets "Too many seasons to request here; pick seasons in Seerr", and one that costs more than what's left gets "6 seasons, 3 left this week". The quota can't be read → "Couldn't check your Seerr quota right now" and no controls.

**Select → Confirm (A6.1, A6.2, A6.8, A6.9):** the select lists the requestable titles of the answer (at most 10, under Discord's 25-option limit, so no batch limit is forced; A6.9). Choosing opens `ask_confirm` with the chosen ids, after checking that each one is a `requestable` row of *this* answer (a forged value is refused, A3.8). The confirm message lists each title (title, year, Movie/Show, N seasons), "Request as **<Seerr display name>**", the quota line, "Confirmed titles start downloading right away.", then **Confirm** and **Cancel**. If the selection together exceeds what's left: "That's 2 seasons more than you have left this week. Remove some titles." and no Confirm button.

**Confirm (A6.3, A6.5, A6.6):** `defer`, then `take_confirm` (CAS `open → confirmed`, so a double click files once), then the re-checks in this order: switches (`enabled`, `requests_enabled`), the asker's link (identity row, no flag, exactly one Seerr user with that `plexId`), the quota, and each title's status. Titles that became available or requested → "Skipped: already on Plex/requested by now". If the quota no longer covers the selection, nothing is filed and the asker is told to choose again. Then, title by title: `start_request` (row `filing`, `write_now`; a DB failure here → that title "Failed: try again later", nothing sent) → `create_request` → `finish_request`.

`SeerrAsk.create_request(seerr_user_id, media_type, tmdb_id, seasons)`:
- refuses (raises before sending) unless `seerr_user_id` is a positive int; always sends `X-Api-Key` **and** `X-Api-User`; body `{"mediaType", "mediaId", "is4k": false}` plus `"seasons": [...]` for TV; never `userId`, `ignoreQuota`, `serverId`, `profileId` or `rootFolder` (Seerr's normal routing, P6);
- `retries=0` (BaseClient retries 429/5xx/transport errors, which for a POST could file twice);
- 201 → `requestedBy.id` must equal `seerr_user_id` (else outcome `failed`, reason `wrong_user`, the sticky, R12); status 2 → "Requested (N seasons): on its way", 1 → "Requested: waiting for approval" (never "on its way" for pending);
- 202 → skipped ("nothing left to request"); 409 → skipped ("already requested"); 403 → refused, reason mapped from Seerr's `message` ("Movie Quota exceeded." / "Series Quota exceeded." → "quota reached"; permission → "your Seerr account can't request this"; blocklisted → "blocked in Seerr"; anything else → "refused by Seerr"); 401 → the user couldn't be attached: nothing filed, "Couldn't request: your Seerr account couldn't be used. The owner has been told.", the sticky;
- a connect error (nothing sent) or 5xx → failed, "Failed: try again later"; a read timeout after sending → outcome `unknown`, "Couldn't confirm with Seerr; check Seerr before trying again" (it may exist; `ask_followup` reconciles it, §2.10). No retry anywhere.
- Logs: kind, ask id, status code. Never a body (it carries the user's email), the key, or a Discord/Seerr user id.

The results message lists one line per selected title, then the quota read afterwards (A6.6). Each title's outcome is an `ask_request` row.

**My requests (A6.12):** linked askers only. `user_requests(seerr_id, take=10)` with `requestedBy=<id>` and `X-Api-User: <id>`. Titles come from TMDB details (memory cache). Status per §2.6. Rows never belong to anyone else (the filter is from the link, not the text).

### 2.7 Rate limits and access (A8.1, A8.2, A9.3)

`claim_question(conn, discord_user_id, now, limits, needs_model)` in one `BEGIN IMMEDIATE` (`write_now`, which waits up to 30 s for the lock, after the ack):
- counted: the person's rows with outcome not in (`limited`, `off`, `not_allowed`, `not_member`). Over 5 in the last 600 s → `limited`, "try again at <oldest + 600 s, Chicago HH:MM>". Over the daily limit (20, or `owner_per_day` 50 for `ask.owner_plex_ids`) in the America/Chicago day → `limited`, "try again tomorrow".
- the model-call cap (§2.4.1) only when `needs_model`.
- inserts the `started` row (or the `limited` row) in the same transaction. Rejected questions call nothing (A8.1).
- Access list: `ask.allow_discord_ids` (empty = everyone in the guild) is checked before the claim.

### 2.8 Answer rendering (A4)

One `LayoutView`: "(only you can see this)" for `/ask` is Discord's own marker, so no extra text. Then the header (target line, the new-title warning, the A3.4 label when any model-chosen title is shown), the groups ("TMDB collection: <name>", "From your viewing", "Model's suggestion", "TMDB matches"), rows `**Title (year)** · Movie|Show · <status> · <cost if requestable>` with the note indented on the next line in quotes, the dropped line ("N suggestions couldn't be matched to a real title and were left out."), "+N more. Ask a narrower question to see them.", the link hint (A1.4, once per Chicago day per person, from `ask.link_hint`), and the quota line. Controls: the select (if any requestable), **Wrong?**. Budgets after escaping (`escape_markdown` + `escape_mentions`): at most 3,800 characters per `TextDisplay`, ≤ 40 components; long notes are cut first, then the title list (with "+N more"). The only links are Watch on Plex (A8.5).

### 2.9 Alerts (G3, A6.3)

- **Seerr down:** Seerr's own Kuma monitor already alerts once per outage (H10). The bot adds no alert for connect errors or 5xx; askers get A7.6's line.
- **Requests that can't be filed as the user** (401 with `X-Api-User`, a `requestedBy` mismatch, a 403 permission refusal for a linked user): `kv.health_ask_seerr` sticky → `/healthz` 503 "ask: requests couldn't be filed as the asker's Seerr user (see /ask)". Cleared when every affected Seerr user has filed a request again and the last failure is at least 15 minutes old (so the 60 s heartbeat sees the 503), or 24 h after the last such failure (checklist: time-bounded holds). A success by another user doesn't clear it (`permission` and `wrong_user` are per user). One Kuma alert per episode (T12 review).
- **TMDB down:** no alert (an external service; A7.6 lines).
- **`home-ai` no answers:** decision 2 (default: no alert, the `/ask` page shows the no-answer count).
- No loop of ours calls the model on a schedule, so there's no loop-age condition for the model. `ask_followup` is in `LOOP_MAX_AGE` at 26 h (its failure is ours or Seerr's, and is lasting).

### 2.10 Follow-up, K8 and retention

`ask_followup` (every 6 h, Seerr reads only):
- reconciles `unknown` (and stale `filing`) rows: a request by that Seerr user for that title created at or after the attempt (2 min skew), covering the seasons sent, and not already recorded on another row → its outcome with its id, else `failed` after 24 h (T12 review);
- **K8 (deferred, owner 2026-12-03):** the watch-rate comparison with other Seerr requests (`available_at`/`finished_at`, a comparison table) is left for a later v8; `ask_request` keeps everything it needs.

`ask_prune` (daily): `question` and `dropped_names` set to NULL after `ask.question_days` (30); `ask_title` and `ask_confirm` rows older than 30 days deleted. `ask` rows (counts) and `ask_request` rows are kept (A9.1, A9.2).

### 2.11 Console page `/ask` (A9.1, A9.2, A9.5)

GET-only page, nav link "Ask":
- **Numbers by week (A9.5):** questions, distinct askers linked/unlinked and non-owner (K7); K2 resolution rate (resolved / (resolved + dropped)) with "below 85 %: review" after week 2; K4 Wrong? rate ("above 1 in 5: consider narrowing"); K6 median and 90th percentile answer time for model answers, and the no-answer count; requests by outcome. K8 is deferred (owner 2026-12-03).
- **Questions:** time, asker (friendly name for linked, `discord_name` + "unlinked"), kind, resolved/dropped (dropped names while kept), model time, outcome, Wrong?, question text (≤ 30 days). Filter by person and outcome.
- **Requests (A9.1):** time, Discord name, Plex viewer, Seerr user, title (year), TMDB id, type, seasons, the question it came from (link to the row), source, outcome and reason. Filter by person and outcome; requests by person.
- Bounded integer params (422), paged ORDER BY `id DESC`, no Discord ids in the HTML (checklist T23/T24). No POST routes; `test_only_allowed_post_routes` is unchanged.

### 2.12 Config, secrets, interfaces

```yaml
ask:                          # console only; the engine ignores it (pydantic extra='ignore')
  enabled: false              # master switch (A9.4); prod turns it on at deploy
  requests_enabled: false     # requests switch (A9.4); prod turns it on at deploy (owner decision: day one)
  allow_discord_ids: []       # the brake (A9.3); empty = everyone in the guild
  per_10min: 5                # A8.1
  per_day: 20
  owner_plex_ids: []          # who gets owner_per_day (Plex user ids, like dm_allowlist)
  owner_per_day: 50
  model_calls_per_day: 200    # A8.2, separate from explain.daily_limit
  model: home-ai
  timeout_s: 175              # A7.3, per question, both calls together (validated ≤ 180)
  concurrency: 2              # questions in the model stage at once
  answer_minutes: 30          # A6.10
  max_titles: 10              # A4.1 (validated ≤ 10)
  new_title_days: 365         # A3.6
  question_days: 30           # A9.2 (validated ≤ 30)
```

The handlers (DMs, `/ask`, buttons) exist when a bot token and `discord.guild_id` are present (`ask_wired`); `ask.enabled` is checked per question and per click, so a switched-off feature still answers "The ask feature is off right now" (A9.4; T2 review). Without a LiteLLM key, the router's kinds still work and model questions get A7.3's message. Secrets: no new Seerr secret. `SEERR_API_KEY` (the admin key, already in the console) now also files requests, which changes `ConsoleSecrets`' docstring ("can't add titles" becomes "files Seerr requests only as the asking user, after their Confirm; no Radarr/Sonarr keys"). LiteLLM key: decision 1. The engine validates `ask:` too once an image with this class ships (a bad value would stop it loading; README note, as for `explain:`).

## 3. Spec traceability

| AC | Tasks | Tests (minimum; the tester adds more) |
|---|---|---|
| G1 run, DB, DMs, digest unaffected | T1, T10, T12 | `test_db.py::test_engine_v6_code_runs_on_v7`; `test_ask_service.py::test_outage_paths_touch_only_v7_and_kv` (diff of every other table); `test_ask_bot.py::test_dm_and_digest_handlers_unchanged` |
| G2 default intents, no mentions | T10 | `test_ask_bot.py::test_intents_default_allowed_mentions_none_unchanged`, `::test_guild_messages_never_handled` |
| G3 one alert per outage | T12 | `test_ask_followup.py::test_seerr_outage_no_sticky`, `::test_user_attach_failure_one_sticky_clears_on_success_or_24h` |
| A1.1 members; guild-only `/ask` | T6, T10 | `test_ask_people.py::test_not_member_dm_one_line`; `test_ask_bot.py::test_command_guild_scoped_contexts_installs` |
| A1.2 request needs link + Seerr user from the map | T6, T11 | `test_ask_people.py::test_seerr_user_from_identity_plex_id_only`, `::test_two_seerr_users_no_requests`; `test_ask_requests.py::test_typed_user_never_used` |
| A1.3 flagged links | T6, T11 | `test_ask_people.py::test_any_flag_counts_unlinked[not_me, held, seerr_conflict]`; `test_ask_requests.py::test_flag_set_after_answer_refused_at_confirm` |
| A1.4 unlinked lines once a day | T6, T8 | `test_ask_answer.py::test_link_hint_once_per_chicago_day`, `::test_no_seerr_user_line` |
| A1.5 owner like anyone | T6, T11 | `test_ask_store.py::test_daily_limit_and_owner_daily_limit`; `test_ask_requests.py::test_owner_only_seerr_quota` |
| A1.6 DM settings don't apply | T10 | `test_ask_bot.py::test_replies_ignore_optout_quiet_hours_cap` |
| A2.1/A2.2 DM and `/ask`, 500 chars, ephemeral | T6, T10 | `test_ask_router.py::test_too_long_500`; `test_ask_bot.py::test_slash_every_reply_ephemeral` |
| A2.3 standalone | T6 | `test_ask_router.py::test_pronoun_request_points_to_buttons`, `test_ask_model.py::test_no_previous_exchange_in_prompt` |
| A2.4 help | T6 | `test_ask_router.py::test_help_text_covers_kinds_ai_tmdb_linking_limits_owner_sees` |
| A2.5 off-topic | T7, T8 | `test_ask_answer.py::test_off_topic_fixed_line_no_suggest_call` |
| A3.1 exact resolution | T3 | `test_ask_resolve.py::test_exact_title_year_type`, `::test_ambiguous_dropped`, `::test_no_fuzzy_correction`, `::test_plus_minus_one_only_if_unique` |
| A3.2 dropped + counted | T3, T8 | `test_ask_answer.py::test_dropped_line_names_stored_not_shown` |
| A3.3 collections first | T3, T8 | `test_ask_resolve.py::test_collection_release_order_before_target`; `test_ask_answer.py::test_collection_group_first_dedup` |
| A3.4 labels | T8, T9 | `test_ask_render.py::test_label_whenever_model_titles`, `::test_source_label_per_row` |
| A3.5 notes | T7 | `test_ask_model.py::test_note_one_line_15_words_stripped`, `::test_note_naming_viewer_dropped` |
| A3.6 target facts | T3, T7, T8 | `test_ask_answer.py::test_target_header_tmdb_date_and_new_warning`; `test_ask_model.py::test_suggest_gets_target_tmdb_facts` |
| A3.7 adult | T3 | `test_ask_resolve.py::test_adult_dropped_search_and_collection` |
| A3.8 only resolved requestable | T8, T11 | `test_ask_requests.py::test_forged_select_value_refused`, `::test_model_text_cannot_add_title` |
| A4.1-A4.5 one message, rows, statuses, order | T8, T9 | `test_ask_render.py::test_layout_fits_discord_limits`, `::test_mockup_shape`, `::test_plus_n_more`; `test_ask_status.py::test_status_values_all`; `test_ask_answer.py::test_order_release_vs_on_plex_first` |
| A5.1 own history only | T5, T7 | `test_ask_history.py::test_asker_history_own_only`; `test_ask_model.py::test_prompt_has_only_asker_data` |
| A5.2 finished left out | T5, T8 | `test_ask_answer.py::test_finished_titles_dropped` |
| A5.3 kids not taste | T5 | `test_ask_history.py::test_kids_titles_not_taste`, `::test_kids_unknown_fails_closed` |
| A5.4 counts ≥ 3, no names | T5, T8 | `test_ask_history.py::test_counts_three_or_more_only` |
| A5.5 unlinked not personalised | T8 | `test_ask_answer.py::test_unlinked_not_personalised_line` |
| A5.6 half on Plex | T5, T8 | `test_ask_answer.py::test_half_on_plex_fill_from_history_labelled` |
| A5.7 week-old data | T5 | `test_ask_history.py::test_snapshot_plus_newer_watch_events` |
| A6.1 select Not here only | T8, T11 | `test_ask_answer.py::test_requestable_only_not_here_affordable` |
| A6.2 explicit confirm | T9, T11 | `test_ask_render.py::test_confirm_text_request_as_quota_warning_seasons`; `test_ask_requests.py::test_nothing_before_confirm` |
| A6.3 own user only | T4, T11 | `test_seerr_ask.py::test_create_always_sends_x_api_user`, `::test_refuses_without_user_id`, `::test_never_sends_userid_or_ignorequota`, `::test_requested_by_mismatch_failed`; `test_ask_requests.py::test_user_unusable_nothing_filed_owner_told` |
| A6.4 only the asker | T10, T11 | `test_ask_requests.py::test_other_user_click_refused` |
| A6.5 re-checked at confirm | T11 | `test_ask_requests.py::test_confirm_rechecks_switches_link_quota_status`, `::test_double_confirm_files_once` |
| A6.6 exact results | T4, T11 | `test_seerr_ask.py::test_outcome_mapping[201_approved, 201_pending, 202, 403_quota, 403_permission, 409, 401, 500, timeout, connect]`; `test_ask_requests.py::test_partial_results_lines_and_quota_after` |
| A6.7 quota shown | T4, T8 | `test_seerr_ask.py::test_quota_unlimited_and_limited`; `test_ask_answer.py::test_quota_line_and_costs` |
| A6.8 nothing over quota | T8, T11 | `test_ask_answer.py::test_title_over_remaining_not_selectable`, `::test_too_many_seasons`, `::test_quota_unreadable_no_controls`; `test_ask_requests.py::test_selection_over_quota_no_confirm_button`, `::test_seerr_refusal_reported_not_retried` |
| A6.9 no bot caps | T11 | `test_ask_requests.py::test_ten_titles_one_confirm` |
| A6.9b TV all aired seasons | T4 | `test_ask_status.py::test_seasons_aired_minus_existing`, `test_seerr_ask.py::test_tv_body_explicit_seasons` |
| A6.10 expiry | T11 | `test_ask_requests.py::test_expired_after_30_min` |
| A6.11 request X | T6, T8 | `test_ask_router.py::test_request_x_without_model`; `test_ask_answer.py::test_request_x_single_title_confirm_path` |
| A6.12 my requests | T4, T8 | `test_seerr_ask.py::test_user_requests_filtered_by_link`; `test_ask_answer.py::test_my_requests_linked_only` |
| A7.1-A7.3 ack, wait, Try again | T10 | `test_ask_bot.py::test_ack_is_first_call`, `::test_timeout_message_try_again`, `::test_try_again_counts_rate_limit` |
| A7.4 without the model | T6, T8 | `test_ask_answer.py::test_status_request_myrequests_work_model_down` |
| A7.5 no half answers | T1, T10 | `test_ask_store.py::test_late_answer_cas_discarded`; `test_ask_bot.py::test_late_answer_not_posted` |
| A7.6 Seerr/TMDB down | T8 | `test_ask_answer.py::test_seerr_down_unknown_no_controls`, `::test_tmdb_down_message` |
| A8.1 rate limit | T1, T10 | `test_ask_store.py::test_claim_rate_limits_atomic`, `::test_claim_chicago_day_dst`, `::test_rejected_calls_nothing` |
| A8.2 server cap | T1, T8 | `test_ask_store.py::test_model_call_reservation_cap`; `test_ask_answer.py::test_cap_list_refused_status_ok` |
| A8.3 untrusted messages | T7, T11 | `test_ask_injection.py::test_corpus_outcome_unchanged[...]` (the five spec prompts + more) |
| A8.4 model can't act | T7, T11 | `test_ask_injection.py::test_model_output_never_files` |
| A8.5 safe output | T7, T9 | `test_ask_render.py::test_only_bot_built_links`, `::test_mentions_escaped_budgeted` |
| A8.6 fetched text is data | T7 | `test_ask_injection.py::test_tmdb_overview_injection_inert` |
| A9.1 audit | T11, T13 | `test_ask_requests.py::test_audit_row_per_attempt`; `test_web_ask.py::test_requests_filter_person_outcome` |
| A9.2 questions, 30 days | T1, T13 | `test_ask_store.py::test_prune_text_30d_keeps_counts`; `test_web_ask.py::test_questions_table` |
| A9.3 access list | T6 | `test_ask_people.py::test_access_list_not_available_yet` |
| A9.4 kill switches | T2, T10, T11 | `test_ask_bot.py::test_enabled_off_reply`; `test_ask_requests.py::test_requests_off_refuses_old_confirm` |
| A9.5 numbers | T12, T13 | `test_web_ask.py::test_weekly_numbers_k2_k4_k6_k7_k8` |
| A10.1-A10.3 privacy | T5, T6, T7, T8 | `test_ask_model.py::test_prompt_has_only_asker_data`; `test_ask_router.py::test_other_person_line`; `test_ask_render.py::test_never_names_requester` |
| A10.4 private replies | T10 | `test_ask_bot.py::test_slash_every_reply_ephemeral` |
| A10.5 owner sees, help says so | T6, T13 | help test above |
| K1, K3, K10 | T3, T8, T11 | resolve, requests and quota tests above |
| K2, K4, K6, K7 (K8 deferred) | T12, T13 | page numbers test |
| K5 | T10 | `test_ack_is_first_call` |
| K9 | T1, T10 | G1 tests |

## 4. Test strategy

**Offline (`uv run pytest -q`; 2,096 passed, 1 xfailed today):**
- **Discord:** fake `Interaction`/`Message`/`DMChannel` objects recording calls in order (ack-first is asserted by call order). At least one test per flow builds the real discord.py objects (`LayoutView`, `ActionRow`, `Select`, `app_commands.Command`) and checks the limits the code relies on (40 components, 25 options, custom_id ≤ 100, `allowed_contexts`), per the checklist's "Libraries" section. No gateway.
- **Seerr:** `httpx.MockTransport` with fixtures shaped from the v3.5.1 source and the live GETs (§H3-H6), including `requestedBy.email` in bodies to prove it's never logged or stored; request-count assertions (no POST retry).
- **TMDB:** MockTransport fixtures (search, details, collection, adult entries, ambiguous titles, an unreleased target), a transport that fails the test if called when the memory cache should answer, and an `http_cache` diff showing no writes.
- **LLM:** MockTransport on `LiteLlm` (benign, adversarial, invalid JSON, fenced JSON, timeout, 401, 429, budget 400). Captured request bodies are asserted for `home-ai`, no `stream`, and no other viewer's data.
- **Time:** `now` injected; the Chicago day across a DST date; expiry at 30 minutes; prune at 30 days; the 24 h sticky.
- **Concurrency:** two threads racing `claim_question` (limit 1), `take_confirm` (a double click) and the late-answer CAS.
- **Fixtures:** synthetic only (invented names, ids, tokens), checklist "Tests".
- **Memory:** T5 records the history index's RSS on a synthetic 10,000-play snapshot (target: +15 MB at most for the feature).

**Live, read-only (done for this plan):** Seerr `/status`, `/movie/{id}`, `/tv/{id}`, `/request?take=1` (keys only); TMDB search, details, collection, search/collection; nuc8-2 `docker stats`, read-only sqlite/python on `engine.db`. **Not done:** any POST (Seerr request, Discord command sync, a LiteLLM completion). Those are §5 steps 7-8.

## 5. Deployment and ops (start-up style)

| Item | Plan |
|---|---|
| Where | Console service only: new image `<sha>`. The engine keeps its image and config (no engine code changes) |
| Memory | Console 94 / 384 MB; the feature adds an estimated 15 MB or less (history index, memory cache); no limit change |
| Secrets (names only) | `SEERR_API_KEY` (existing; now also files requests as the asking user). LiteLLM: the existing shared `plex-recommender` key the explainer uses (decision 1 = B); nothing new. `DISCORD_BOT_TOKEN` (existing) |
| Exposure | No new inbound. Outbound as today (Discord, Seerr, TMDB, LiteLLM); new: `POST /api/v1/request` to Seerr and a one-off command sync to Discord |
| Monitoring | The ask sticky on `/healthz` (§2.9); `ask_followup` in `LOOP_MAX_AGE`; Seerr's Kuma monitor for outages |
| Backups | `engine.db.pre-v7` (written by the migration) plus the `.backup` in step 4 |
| Kill switch | `ask.requests_enabled: false` (answers stay) or `ask.enabled: false`, then `docker service update --force media_plex-recommender-console`. Rollback: the previous console tag (v7 tables are additive; v6 console code returns early on v7). Remove `/ask`: `recommender ask-commands --remove` |

**Deploy checklist.** One go-ahead from the owner for this deploy, once T1-T13 are PASS. The console restart doesn't touch the engine; still avoid Monday ~09:45-11:00 (the run and the digest post).
1. **LiteLLM:** nothing (decision 1 = B, the shared key). The `ask.model_calls_per_day` cap (200) bounds spending on the shared $10/30d budget.
2. **`media.yaml` (console):** no new variable; comment: "Seerr admin key also files requests as the asking user (discord-ask)".
3. **nuc8-2 `config.yaml`:** `ask: {enabled: true, requests_enabled: true, owner_plex_ids: [<owner>]}` (owner decisions: whole server, requests from day one).
4. **Backup:** `sqlite3 /servarrData/plex-recommender/engine.db ".backup ~/backups/engine-backup-<date>-pre-ask.db"` on nuc8-2.
5. **Console:** build `plex-recommender:<sha>` on nuc8-2, update only the console service. Checks: `/healthz` 200, `PRAGMA user_version` = 7, the engine service unchanged.
6. **Owner, if needed:** confirm the bot is in the guild with the `applications.commands` scope (step 7 tells; a 403 means re-authorise with `scope=bot applications.commands`).
7. **Register `/ask`:** `docker exec <console task> recommender ask-commands --sync`, then `--list` shows exactly one guild command `ask`.
8. **Smoke (owner on their phone):** DM "help"; `/ask is Severance on Plex?` (no model); `/ask what do I need to watch before Avengers: Doomsday?` (TMDB collection first, labels, the new-film warning); a recommendation; **Wrong?** on one answer; one real request of a title the owner wants, as themselves: Seerr shows them as requester and the right approval state, and `/ask` (console) shows the audit row. Record H2's first live confirmation here. A non-linked friend's test is optional.
9. **Docs and log:** smarthomeserver `ops-log.md`; `services.md` (console row: ask, `/ask` page, Seerr key files requests, LiteLLM key); `media.md` (Seerr: bot requests are the user's own; check `X-Api-User` behaviour after Seerr upgrades); `monitoring.md` (the ask sticky).
10. **Weeks 1-2:** the owner looks at K2 and K4 on `/ask` (spec rollout); the main session notes them in `tasks.md` T14.

## 6. Risks and unknowns

| # | Risk or unknown | Status | Mitigation |
|---|---|---|---|
| R1 | `X-Api-User` makes Seerr act as the asker (requester, quota, auto-approve) | **Verified** in the v3.5.1 source; not run live | Step 8's real request; `requestedBy` check on every response |
| R2 | A missing `X-Api-User` acts as the admin (auto-approve, no quota) | **Verified** (source) | The only POST method requires the id; tests; never `userId`/`ignoreQuota` |
| R3 | 202 means nothing was created | **Verified** (source) | Mapped to "skipped" |
| R4 | DM message content arrives without the privileged intent | Library: **verified**; Discord: unverified | Step 8 (DM "help"). If it fails, DMs show an empty question, and `/ask` still works |
| R5 | The app lacks `applications.commands` in the guild | Unverified | Step 6/7 |
| R6 | Editing a plain message into Components V2 | Unverified | Avoided: the ack is already a V2 message |
| R7 | `fetch_member` without the members intent | Library: **verified**; Discord: unverified | Step 8; a 403 is treated as "couldn't check" (fails closed: the one-line refusal) |
| R8 | The model names titles that don't resolve (K2 < 85 %) or picks badly (K4) | Unverified (measured from launch) | Dropped and counted; console numbers; prompt changes bump `PROMPT_VERSION` |
| R9 | New titles past the model's training (*Doomsday*) | Inherent | TMDB facts in the prompt, the A3.6 warning, the collection from TMDB |
| R10 | Budget: up to 200 calls/day from anyone in the server on a LiteLLM budget | Design | Decision 1 (separate key by default); the daily cap |
| R11 | Interaction tokens last 15 minutes | Documented by Discord, not re-verified | Answers by 3 minutes; later clicks are new interactions |
| R12 | Seerr runs `:latest`; an upgrade could change `X-Api-User` | Design | The `requestedBy` check + sticky on mismatch; media.md note to recheck after upgrades |
| R13 | A wrong identity link files under another person's account (auto-approve) | Design (spec §5) | Flagged links can't request; "Request as <Seerr name>" in every confirm |
| R14 | Confirmed requests download at once (auto-approve) | **Accepted** by the owner (spec §6) | Grounding, exact confirm, quota |
| R15 | Seerr marks a title available a little after Plex has it | Expected | Status says "on its way" briefly; harmless |
| R16 | DB lock during the Monday run delays a claim | Design | Ack first; `write_now` waits 30 s; the answer can still finish within the deadline |
| R17 | TMDB library detail coverage 445/578 | **Measured** | Background warm-up into the memory cache; uncached titles skipped from the shortlist |
| R18 | Memory | **Measured** 94/384 MB | T5 measures; target ≤ +15 MB |
| R19 | Prompt injection through the question or TMDB text | Design | §2.4.4; the injection corpus |
| R20 | A request timed out after sending may exist in Seerr | Design | Outcome `unknown`, never retried; `ask_followup` reconciles |

## 7. Decisions for the owner

| # | Question | Options | Default (technical lead) |
|---|---|---|---|
| 1 | **Which LiteLLM key pays for ask?** Up to 200 model calls a day, triggered by anyone in the server, at cloud prices when the desktop doesn't answer | (A) **A separate virtual key `plex-recommender-ask`** for `home-ai` with its own budget: a busy week of questions can't use up the shared budget and cost the engine's Monday nominations (pick-explainer R17). One more secret. (B) The shared `plex-recommender` key ($10/30d) as for the explainer: one budget, one key, and ask spending is visible only in LiteLLM | **A.** You chose one key for the explainer, which only you trigger. Ask is triggered by friends, so the blast radius is different. Worst case at the cap is roughly $0.40/day all-cloud |
| 2 | **Alert when `home-ai` gives no answers?** G3 allows at most one alert per outage | (A) **No alert**: askers get "No answer from the model right now" with Try again, and `/ask` shows the no-answer count per week (as the explainer does: the desktop being asleep is normal, and LiteLLM falls back to the cloud). (B) A `/healthz` sticky after 3 no-answers in a row spanning 15+ minutes, cleared by the next answer or after 2 h. Its cost: while it's 503, Kuma won't alert separately for another console problem | **A.** A real total outage (the NAS or LiteLLM down) would be better covered by a heartbeat-pusher monitor on LiteLLM itself, as a separate homelab task |

**Owner decisions, 2026-12-03:** 1 = **B** (the shared `plex-recommender` key; no new secret; the daily model-call cap bounds it). 2 = **A** (no model alert). 3 (main session's suggestion) = **defer K8**: no `available_at`/`finished_at` columns, no `ask_seerr_movie` table and no comparison numbers in v1; `ask_followup` stays only to reconcile `unknown` filings. A later v8 adds K8 from `ask_request`.

No other disagreement. The owner's decisions of 2026-12-03 (requests as the asker's Seerr user from day one; anyone asks, linked members request; DMs and private `/ask`; all aired seasons; no bot caps; 30-day question text; no DM memory; whole server at launch; `home-ai` only) are built as specified.

## 8. Spec changes for the main session (product spec, `spec.md`)

Wording fixes; no change of intent:
- **A2.4:** "the 4 kinds of question" → the five kinds in P2 (a-e: recommendations, title lists, status, "request X", "my requests").
- **K8:** the engine doesn't track a Seerr-request watch rate weekly. The 47 % is the design doc's one-off measurement ("ever", not within 60 days), and the engine's weekly baseline is Kometa-added movies (40.6 % in 60 days). The plan compares bot-requested movies with **other Seerr movie requests made in the same weeks**, by the same rule (≥ 50 % by anyone within 60 days of becoming available). The 47 % is shown as context only.
- **A6.9b:** "aired" = a season with episodes whose air date has passed (season 0 excluded), minus seasons Seerr already has or has requested. Seerr's own "all" would also count seasons with announced episodes that haven't aired.
- **A6.9:** confirmed: no Discord limit forces a batch (a select takes 25 options; an answer has at most 10 titles).
- **A1.1:** a non-member DM gets the acknowledgement edited into the one line, so it's still one message.
- **G3:** Seerr outages alert through Seerr's existing Kuma monitor. `home-ai`: decision 2.
- **A4.5 mockup:** dates come from TMDB (Doomsday is 2026-12-16 there, not 18 Dec).
