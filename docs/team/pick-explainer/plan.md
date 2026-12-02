---
feature: pick-explainer (plain-language "what is it and why was it picked" on the console why page)
status: draft for owner approval (2026-12-01)
owner of this file: technical agent
inputs: spec.md (final, owner decisions 2026-12-01); console-feedback plan.md (architecture, schema rules, start-up-style ops); src/recommender/explain.py, llm.py, config.py, console/*, feedback/store.py, clients/tmdb.py; review-checklist.md; smarthomeserver docs; local-ai repo (LiteLLM config, desktop_probe.py, README)
tasks: tasks.md (13 tasks, T1-T13; numbers are local to this feature: say "PE-T3" outside it)
---

# Plan: pick-explainer

## 0. Summary

- **Everything lives in the console process.** The why page gets three new parts: "From TMDB" (cached details, verbatim, no LLM), "About the film" (model knowledge, labelled, its own switch) and "Why it was picked" (grounded, checked, with a "Based on" list), plus Previous/Next. A background worker in the console writes the text through LiteLLM's `home-ai`, one call at a time. The engine image, service and schedule don't change. **No engine deploy and no rehearsal are needed.**
- **Grounding is built in, not just checked afterwards.** The model never types a viewer name, title or number. It writes sentences with **tokens** (`{seed1_finished}`, `{rank}`, `{pick}`). Code fills each token from the recorded facts, and the token carries the right verb: "Sam, Priya and 4 others finished *Knives Out*". Free text that contains a digit, a known viewer or title, an unrecorded claim word (pinned, trending, new release, variety...), a sentiment verb or a raw key is withheld. The E2.2 order is put together by code from separate JSON fields, and the no-seed sentence is fixed text. §2.3.
- **Verified: a `home-ai` call can wake the gaming desktop.** LiteLLM's `desktop_probe` callback sends a Wake-on-LAN packet whenever a `home-ai` request finds the desktop asleep (the owner tested this on 2026-11-27: Claude answers in 1.4 s and the desktop is up 4 s later). So a click must not call `home-ai` blindly. Default (Decision 1, option b): clicks call `home-ai` only when a TCP check (connect only; it can't wake the NIC) shows the desktop already awake. Otherwise the page shows stored text, or the facts. The weekly batch is allowed to wake it (E5.1). §H, §2.4.
- **New LiteLLM virtual key for the console, limited to `home-ai`** (Decision 2). Verified: the engine's key `plex-recommender` allows only `qwen3.6-35b-a3b`, so it can't be reused for `home-ai`. **Owner-visible change:** the console stops being the process with no LLM access (console-feedback §2.9). It still has no Radarr or Sonarr key and still can't add titles.
- **Schema v6**: three additive tables (`explanation`, `explanation_flag`, `explanation_attempt`), applied by the console. It's not added to v5. Why: §2.2.
- **The weekly batch runs in the console**, in a 2-hour window after any live run (schedule, manual, topoff) finishes. The launch backfill (about 39 live picks) runs in the first such window after deploy by default. It can also start earlier from the console, under the same "desktop already awake" rule, if the owner presses the button at deploy (Decision 3).
- **Memory:** the console uses 92 MB of 384 MB today (measured 2026-12-01). The explainer adds an estimated 10 MB or less (no new dependencies, one call at a time, small JSON).

## H. Homelab facts asked for (answered, read-only)

| # | Question | Answer | Status |
|---|---|---|---|
| H1 | What `home-ai` routes to, and how it falls back | `home-ai` = `openai/qwen3.6-35b-a3b` on llama-swap at the desktop (`192.168.0.99:9292`, RX 7900 XTX, Vulkan, about 95 tok/s, 12 s cold load), with `desktop_probe: true`. Router `fallbacks: home-ai → claude-haiku-5-5 → gemini-3.6-flash` (also `context_window_fallbacks` above 60k input tokens). `num_retries: 0`, `allowed_fails: 1`, `cooldown_time: 180`. `desktop_probe.py` TCP-checks the desktop (0.6 s). If the desktop doesn't answer, it removes the desktop deployment, so LiteLLM goes straight to Haiku. `fallback_marker.py` appends "*— answered by …*" **only to streaming** `home-ai` replies, so the explainer must not stream. LiteLLM 1.111.0 per the local-ai README | **Verified** in `~/src/local-ai/truenas/litellm/config.yaml`, `desktop_probe.py`, `fallback_marker.py`, README. That the NAS runs exactly this file is unverified (the repo is its source; the README records the tests) |
| H2 | Can a `home-ai` call wake the desktop? | **Yes.** `desktop_probe._maybe_wake` sends a magic packet to `192.168.0.255:9` and `192.168.0.99:9` (at most once per 5 min) whenever a probed deployment is skipped. The engine's own model (`qwen3.6-35b-a3b`) has the same wake, which is why Monday's run wakes it (media.md). **A second effect, from the desktop side:** when the desktop is awake and not on hold, a call loads Qwen into VRAM, and `ai-keepawake` then blocks idle suspend while the model stays loaded (15-min ttl). On hold (`ai-unload --hold`, the "Hold" launcher meant for gaming), llama-swap refuses requests and LiteLLM falls back to Haiku | **Verified** in code and config (the wake was tested by the owner on 2026-11-27). The desktop NIC is `wake-on-lan magic` (`Wake-on: g`), so a TCP connect can't wake it (README §Wake-on-LAN). Hold → fallback is documented in the README and untested for chat |
| H2b | Can the console tell whether the desktop is awake without waking it? | Yes: a TCP connect to `192.168.0.99:9292`, the same check `desktop_probe` makes, without the wake. Port 9292 has no firewall rule (local-ai decision 2026-11-26) | **Verified** 2026-12-01: connect succeeded from nuc8-2 and from inside the console container. It **can't** tell "awake and gaming" from "awake and idle". That's the residual risk in Decision 1 |
| H3 | May the launch backfill (~40 picks) run at launch, or only after a Monday run? | Under the no-wake rule it may run at launch **only if the desktop is already awake** (the same gate as clicks). It must not wake it, and it would load Qwen if the owner is gaming without Hold. Default: it runs in the first post-run window after deploy (the desktop was just woken for nominations, so a wake is accepted there). The owner can start it at deploy from `/explanations` ("Write missing explanations now", gated) when he's at the desktop and not gaming. About 39 units, about 10 min on Qwen | Decision 3 |
| H4 | Engine's current LLM settings | Prod `config.yaml` has no `llm:` section, so the defaults apply: model `qwen3.6-35b-a3b`, timeout 300 s. Key alias `plex-recommender`, models `['qwen3.6-35b-a3b']`, budget $1/30d, spend $0 | **Verified** (nuc8-2 config grep; `GET /key/info` with the dev key, nothing printed) |

## 1. Approach and rejected alternatives

| Area | Chosen | Rejected, and why |
|---|---|---|
| Where generation runs | **Console** (batch and on demand), one worker | **Engine writes the batch at the end of `run_once`:** puts the LLM on the run's process (G1), needs an engine deploy with a T17-style rehearsal, and still needs a second code path in the console for clicks. The engine's key is local-only on purpose (design risk table), so it can't call `home-ai` anyway. **Separate explainer service:** a fourth moving part for about 10 calls a week |
| Grounding | **Token templates + checks on the rendered text** (§2.3) | **Free prose + post-hoc checks only (E2.8 literally):** "every title it names" needs title detection in free prose, and a wrong friend's name is caught only if the checker happens to recognise it. Tokens make names, verbs, titles and numbers correct by construction, and the checks catch everything else. **Fully templated text with no model:** that's today's `reason`; the owner asked for explanation |
| About vs why | **Two separate calls** (the why prompt never asks for or sees general knowledge; the About prompt sees no facts and no names) | **One call returning both:** the why part could borrow the About part's director or reputation, which breaks E2.1. Cost of two calls: about 5 s more on Qwen |
| Page loading | Server-rendered page from stored data. htmx (already vendored, 2.0.4) **only** for write, poll and controls | **Long-held request waiting on the model:** holds a threadpool worker for up to 60 s per open tab, and a slow model would look like a slow page. **SSE/streaming:** no gain for 150 words, and it would bring `fallback_marker` into play |
| Clicks vs the desktop | **TCP gate before any on-demand call** (Decision 1 b) | Options a, c, d in Decision 1 |
| Model access | **New virtual key `plex-recommender-console`, `home-ai` only** (Decision 2) | **Reuse the engine key:** verified qwen-only. Widening it would let the nomination prompt fall back to the cloud. **Master key:** every power |
| Schema | **v6, new SCHEMA entry** (§2.2) | **Add to v5 before its first deploy:** couples this feature's review state to T34's timing (below) |

## 2. Design

### 2.1 Modules

| Module | Role |
|---|---|
| `explain.py` (changed) | `rules` filled from `run_rule` + `owner_rule` (kind, created date, effect; **never `note`**). New `FEATURE_WORDS` and `SLOT_WORDS` (plain labels, one map shared by the page, the facts and the checker). The why page's feature table shows label + key. `KEYS` unchanged |
| `clients/tmdb.py` (changed) | `details_key(media_type, tmdb_id)`: the one place the details cache key (with its `append_to_response`) is built, used by `Tmdb.details` and by the cache-only reader. `cached_details(view, mt, id)` reads engine then `console:` rows, **any age, never the network** (E1.3) |
| `explainer/facts.py` (new) | `build_facts(db, explain_dict, tmdb_view) -> Facts`: the allowlisted payload (§2.3.1), stable refs (S1-S3, R1-R5, U1..), computed fields (shared genres per seed, `chosen_over_higher_ranked`, top factor), `facts_hash` (§2.3.2), and the "Based on" list (E3.2). `what_it_is(...)` for E1 |
| `explainer/render.py` (new) | Token table and rendering: tokens → text with the record's verb (§2.3.3). Max 3 names per seed, then "and N others" (shares `reasons.py`'s rule) |
| `explainer/check.py` (new) | `check_why(fields, facts, viewers) -> Verdict` and `check_about(text, facts, viewers) -> Verdict`; failure reasons are short codes (§2.3.4) |
| `explainer/prompt.py` (new) | `PROMPT_VERSION`; why prompt (facts JSON + token rules + 2 examples); About prompt (title, original title, year, kind only) |
| `explainer/client.py` (new) | `LiteLlm(base_url, key, transport=None)`: non-streaming `/chat/completions`, `model: home-ai`, JSON mode, timeouts; classifies errors into "no answer"; `model_label(response)` (§2.4) |
| `explainer/service.py` (new) | `ExplainService`: in-memory priority queue, one worker, the daily limit (claimed in the DB), `DesktopGate`, the About switch, stale detection, `batch_pass` (§2.5), job states for the page |
| `explainer/store.py` (new) | SQL helpers that take a `conn` (they run inside `FeedbackStore.write_now`): `claim_attempt`, `finish_attempt`, `save_explanation`, `current_for`, `add_flag`, `mark_shown`, `rates`, `prune` |
| `console/views_explain.py` (new) | Fragment and POST routes, `/explanations` page (§2.6, §2.7) |
| `console/views_picks.py` (changed) | `why_context` adds `what_it_is`, `explanation` (stored state), `prev`/`next`. One shared ORDER BY with `picks_context` (`LIVE_ORDER`, `NOT_LIVE_ORDER`) |
| `console/main.py` (changed) | Builds `ExplainService` when `explain.enabled` and a key are present; loops `explain_work` (2 s) and `explain_batch` (60 s); daily prune |
| `config.py` (changed) | `Explain` model (§2.8); `ConsoleSecrets.litellm_api_key: str = ""` (absent: no LLM calls; the pages still show TMDB, the facts and stored text) |
| templates | `picks_why.html` (new top section, Previous/Next), `_explanation.html` (fragment), `explanations.html`, `base.html` (htmx script + meta config on pages that use it, nav link) |

### 2.2 Schema: v6 (console; additive)

**Why v6 and not v5:** v5 (owner rules) is committed but not deployed. Its deploy is T34, an owner-gated step whose date doesn't depend on this feature. Every console image built from `main` already carries v5. So this feature's deploy migrates v4 → v5 → v6 if T34 hasn't run yet, or v5 → v6 if it has. With v6, either order works and nothing waits. Folding the tables into v5 would mean: if T34 deploys first, they must move to v6 anyway (v5 freezes at its deploy). If this feature deploys first, v5's deploy happens as a side effect of an explainer deploy. Cost of v6: one more `engine.db.pre-v6` copy (the DB is 47 MB; disk is fine). **Numbering note:** console-feedback plan §2.2 calls T35's feedback multipliers "v6". That isn't built. Whichever migration lands on `main` first takes v6 and the other takes the next number. The main session updates console-feedback plan §2.2 when this lands.

```sql
CREATE TABLE explanation (              -- append-only; the current one = latest row for the pick
    id            INTEGER PRIMARY KEY,
    run_id        INT  NOT NULL,         -- the pick: works for live, dry-run and preview picks alike
    media_type    TEXT NOT NULL,
    tmdb_id       INT  NOT NULL,
    facts_hash    TEXT NOT NULL,         -- §2.3.2
    prompt_version INT NOT NULL,
    origin        TEXT NOT NULL,         -- batch | backfill | on_demand | rewrite  (not "trigger": SQL keyword)
    created_at    REAL NOT NULL,
    why_status    TEXT NOT NULL,         -- ok | withheld | no_answer
    why_template  TEXT,                  -- the model's fields with tokens (JSON), for audit
    why_text      TEXT,                  -- rendered; NULL unless ok
    why_failures  TEXT,                  -- JSON list of check codes (withheld)
    why_model     TEXT,                  -- LiteLLM's reported model, or NULL
    about_status  TEXT NOT NULL,         -- ok | unknown_film | withheld | no_answer | off
    about_text    TEXT,
    about_model   TEXT,
    based_on      TEXT NOT NULL,         -- JSON: the facts payload sent (E3.2, audit, flags)
    first_shown_at REAL                  -- set once when a part is first rendered (X2/X2b denominators)
);
CREATE INDEX explanation_pick ON explanation (run_id, media_type, tmdb_id, id);
CREATE TABLE explanation_flag (
    id INTEGER PRIMARY KEY, explanation_id INT NOT NULL, part TEXT NOT NULL,   -- about | why
    note TEXT, created_at REAL NOT NULL);         -- model label and facts version live on the explanation row
CREATE INDEX explanation_flag_expl ON explanation_flag (explanation_id);
CREATE TABLE explanation_attempt (                -- one row per generation unit: the daily limit, X1, X2, X5
    id INTEGER PRIMARY KEY, at REAL NOT NULL, run_id INT NOT NULL, media_type TEXT NOT NULL, tmdb_id INT NOT NULL,
    origin TEXT NOT NULL, outcome TEXT NOT NULL,  -- started | ok | withheld | no_answer | not_saved
    calls INT NOT NULL DEFAULT 0, detail TEXT);   -- detail: short codes only, no response bodies
CREATE INDEX explanation_attempt_at ON explanation_attempt (at);
-- kv gains 'explain_about' = on | off (E1.8; missing = on)
```

Rules applied (checklist): NOT NULL keys; no CHECK on status columns; no `ADD COLUMN` to `http_cache`/`id_map`/`snapshot`; old engine code (3418a24, v4) returns early on a newer `user_version` (verified in `db.py`: `if version >= len(SCHEMA): return`). All writes go through `FeedbackStore.write_now`.

### 2.3 Facts and grounding (E2, E1.5, E1.6)

#### 2.3.1 The payload (E2.1; privacy §5)

Built from `explain()`'s dict (so it is what the why page shows) plus the TMDB cache and `run_input`. **Allowlisted keys only.** Anything not listed is never sent:

- `pick`: title, year, kind (film/series), library (plain), genres, TMDB overview, original language. The template `reason` is also sent, so the text can stay consistent with it.
- `run`: live / dry run / preview, trigger in words, date (day only).
- `selection`: rank N of M, pick order in its library, slot in words (`SLOT_WORDS`: "the new-release slot", "chosen by score, with variety"), diversity penalty (rounded), `chosen_over_higher_ranked` (the runners-up R-refs ranked above it but not picked: computed from candidate ranks, so the model never infers it), top factor (plain label of the feature table's first row), and the top 3 features with label, value and contribution (rounded to 2 decimals).
- `sources`: each in words (`SOURCE_WORDS`). For `llm`: the nomination note from `run_input.inputs.llm[lane].suggestions[].why` where `result.id` matches, or "not recorded".
- `seeds` (top 3 by weight; `others_count` for the rest): ref S1-S3, title, year, weight (rounded), link kind (`forward` = "recommended from it on TMDB", `reverse` = "its TMDB recommendations include it", both), finished_by and engaged_by (friendly names, as the page shows them), genres, TMDB overview, `shared_genres` with the pick (computed).
- `runners_up`: R1-R5 title and rank.
- `rules`: effects by rule kind and date (from the changed `explain.rules`), never notes.
- `multipliers` (as `explain` gives them), `gaps` (verbatim).
- **Never:** `feedback` (answers, responders), `added` (lifecycle and outcome), Plex/Discord ids, tmdb ids, rule notes, `run_input.config`. A test asserts this on the captured request body.

#### 2.3.2 Facts version (E5.4, E5.5)

`facts_hash` = sha256 of the canonical JSON (sorted keys) of the payload's **engine part**: everything above except the TMDB overviews and genres, which are stored in `based_on` as they were sent. So a 30-day TMDB refresh or an edit to TMDB's text doesn't mark the why part as outdated. A rule effect recorded later, a corrected backfill, a renamed viewer or a pruned preview does. On every view, the hash is recomputed from the current `explain()`. A mismatch shows the stored why part marked "Written from an older version of the facts" and queues a replacement when allowed (§2.4). It's never shown as current.

#### 2.3.3 What the model returns, and rendering (E2.2, E2.4, E2.6, E2.9)

The why call returns JSON `{"main": str, "lineage": str|null, "selection": str|null, "gaps": str|null}`. Code joins the fields in that order (E2.2 a-d). If the facts have no seeds, code drops `lineage` and inserts the fixed sentence "It wasn't picked because of anything people here watched." (E2.2 b, E2.3). Tokens:

| Token | Renders as (from the facts) | Exists only if |
|---|---|---|
| `{pick}` | *Title* | always |
| `{seedN}` | *Seed title* | seed N exists |
| `{seedN_finished}` | "Sam, Priya and 4 others finished *Knives Out*" | seed N has finishers |
| `{seedN_engaged}` | "Alex started or requested *Knives Out*" (never "watched") | seed N has engaged-only viewers |
| `{seedN_link}` | "recommended from *X* on TMDB" / "*X* is in its TMDB recommendations" | seed N |
| `{seedN_shared}` | "shares Comedy and Mystery with *X*" | shared genres non-empty |
| `{rank}`, `{order}` | "ranked 9th of 41 in Movies", "the 2nd Movies pick" | recorded |
| `{top_factor}` | plain label, e.g. "rating quality" | features recorded |
| `{slot}` | slot words | picked |
| `{higher_ranked}` | "ahead of 3 higher-ranked titles, such as *A*" | `chosen_over_higher_ranked` non-empty |
| `{runnerN}` | *Title* | runner N |
| `{llm_note}` | "the LLM's note said: “…”" (verbatim, quoted) | llm source + note recorded |
| `{ruleN}` | "pinned by owner rule, 2 Dec" | rule effect N |
| `{others}` | "and N others" count for a seed (only inside seed tokens) | n/a |

#### 2.3.4 Checks (E2.8; every failure has a code and a fixture test)

Run on the model's fields and again on the rendered text. **Any failure withholds the whole why part.**

| Code | Check | Spec |
|---|---|---|
| `token_unknown` / `token_absent` | Unknown token, or one whose fact doesn't exist (e.g. `{seed1}` with no seeds, `{seed2_shared}` with nothing shared) | E2.8 titles/viewers, E2.3, E2.5 |
| `digit` / `number_word` | A digit, or a number word from two to twenty / an ordinal from second up, in free text (numbers only through tokens, which come from the facts) | E2.8 numbers, E2.6, "and N others" |
| `viewer_free` | Any known viewer name (`display_names(db)` values + the run's `seed_user` names, word-bounded, case-sensitive) in free text. Names appear only inside tokens, so the verb is the record's | E2.4, E2.8 (worst failure) |
| `verb` | `finished`, `watched`, `started`, `requested`, `loved`, `liked`, `enjoyed`, `fans?`, `adored`, `hooked`, `favourite` (except the discover phrase) in free text | E2.4 |
| `title_free` | A title from the facts outside a token; quotes, `*`, `_` or a capitalised multi-word run mid-sentence not in an allowlist (genre names, language names, library names, TMDB, LLM, months, weekdays) | E2.8 titles, E2.1 (no general knowledge: "Rian Johnson" fails) |
| `claim` | Claim words need their fact: pinned/pin → pin source or rule; "new release" → slot or source; trending; LLM/"suggested"; variety/diverse → `chosen_over_higher_ranked` or penalty > 0; anticipated/sequel; "highly rated in a favourite genre" → discover; "recommended from" → seed link; rule/blocked → rule effect | E2.3, E2.8 sources/slot/pin/rule |
| `similarity` | similar, alike, resembl*, "same tone", "in the vein" without a `{seedN_shared}` in the same field | E2.5 |
| `raw_key` | snake_case words; raw feature, slot or source keys (`seed_affinity`, `mmr`, `seed_recs`) | E2.6 |
| `main_factor` | `main` names a feature label other than `{top_factor}` | E2.7 |
| `shape` | Over 130 rendered words, a newline, a heading or bullet marker, or an empty `main` | E2.9 |
| `no_seed` | Facts have no seeds and the text mentions seeds or people here | E2.2 b, E2.8 last clause |

About checks: `about_viewer` (any known viewer name), `about_engine` (seed, pick(ed), server, recommend*, score, rank, slot, rule, pin, trending, LLM, engine, viewers, "people here", finished), `about_shape` (over 70 words, braces/tokens), `about_year` (a 4-digit year in the text more than 1 from the release year: a cheap wrong-film guard for E1.6). `{"known": false}` renders the fixed "The model has no description of this title." (E1.6). The About prompt gets title, original title, year and kind only: no overview (so it can't pad from TMDB), no facts, no names.

**Corrective retry:** when the why part fails, one more call with the failure codes in plain words ("you wrote a number outside a token"). It's still one generation unit. If it fails again, the why part is withheld with both sets of codes. The page shows E2.8's exact message plus the facts. The withheld count is X2's automatic part.

### 2.4 Generation, the model and the no-wake gate (P6, E3.1, E4, E7)

- **Request:** `POST {urls.litellm}/chat/completions`, `model: home-ai` (config), non-streaming, `response_format: json_object`, `temperature: 0.2` (Haiku's deployment drops it), `max_tokens: 4000` (Haiku 5.5's thinking counts against it, per local-ai config), `chat_template_kwargs: {enable_thinking: false}` (as the engine sends; the Haiku fallback's handling is unverified, R5). Timeouts: on demand 60 s total (E4.3), batch 180 s.
- **No answer** = timeout, connection error, 5xx, 429, 401/403 (bad or revoked key), budget exceeded (LiteLLM 400 with a budget message), or unparsable JSON. All are logged as status/kind only (no body, no key; `from None`) and recorded as `no_answer`. The page says E4.3's text and offers **Try again** (gated).
- **Model label (E3.1):** from the response's `model` field (and `x-litellm-model-api-base` if present): `qwen…` or the desktop's address → "the desktop model (Qwen 3.6)", `claude-haiku…` → "Claude Haiku 5.5 (cloud)", `gemini…` → "Gemini (cloud)", else "provider chosen by LiteLLM". Shown as "Written by home-ai · <model> · <date> · from the recorded facts" (why) and "… · from the model's general knowledge" (About). What LiteLLM 1.111.0 reports for a fallback answer is unverified (R4). The label degrades to the spec's fallback wording.
- **One call at a time:** a single `explain_work` loop drains an in-memory priority queue (rewrite and on-demand before batch; dedup by pick). The page shows "Writing an explanation… (N ahead)".
- **Daily limit (E7.1):** a *unit* is one generation for one pick: the About call + the why call + at most one corrective retry (at most 3 HTTP calls). `claim_attempt` counts today's units (America/Chicago calendar day, from `explanation_attempt.at`) and inserts `started` **in one `BEGIN IMMEDIATE`**, so it survives restarts and can't overshoot. The limit is `explain.daily_limit` (validated ≤ 100). Past it, pages say "Today's limit of 100 explanations is used up; the facts below are the full record." Expected use: about 7 a week + a one-off 39 + a few opens (E7.3).
- **Only complete, checked text is stored or shown (E4.4):** the result is written in one `write_now` after both calls and the checks. A timeout or closed page leaves only the attempt row (`no_answer` / `started` → swept to `no_answer` after 10 min).
- **DesktopGate (E4.5):** `awake()` = TCP connect to `explain.desktop_probe` (`host:port`), 0.6 s, cached 10 s. Connect only, never UDP and never a magic packet (tested). Empty config or any error = closed (fail closed). Gate rules by origin:

| Origin | Gate | Why |
|---|---|---|
| `batch`, `backfill` in a post-run window | none: may wake | E5.1: the run just used the desktop |
| `on_demand` (opening), `rewrite`, Try again, "Write missing now" | `explain.on_demand = when_awake`: only if `awake()`; `off`: never | E4.5 (Decision 1) |

  Closed gate: "Not written yet. The desktop model is asleep, and opening a page never wakes it. It'll be written after the next live run." Residual (Decision 1): an awake desktop that's gaming without Hold would load Qwen. With Hold on, llama-swap refuses and LiteLLM answers with Haiku.
- **About switch (E1.8):** `kv.explain_about` on/off from `/explanations`. Off = the About call isn't made (`about_status='off'`) and the part isn't shown, including stored ones. The why part and TMDB part are unaffected.

### 2.5 Weekly batch and launch backfill (E5.1, E5.2, G1, X1)

- `explain_batch` (every 60 s): a **post-run window** is open for `explain.batch_window_h` (2) hours after a run with `kind='run'`, `status='ok'` and `run_trigger` in (schedule, manual, topoff) finishes. While it's open, it queues (1) that run's added picks (`recommendation` rows) without a current explanation, then (2) **every other live pick** without a current one, or with an outdated one, newest first. Part (2) is the backfill on the first window after deploy (origin `backfill`), and the "retried at the next run" of E5.1 afterwards. Per pick and window: at most 2 units (`no_answer` retried after 10 min; `withheld` not retried until the next window or a click). Bounded by the daily limit.
- **Run report (G1, E5.1):** the console can't write into the engine's report (that's finished before the batch starts), so the count goes to `run_followup (run_id, kind='explain')`: "7 of 7 written" / "5 of 7 written; 2 not: model didn't answer (1), withheld by the checks (1)". It's updated as the window progresses and shown on `/runs/<id>` beside the digest line and on `/explanations`. Reading of the spec: "run report" = the run page. It isn't in the engine's markdown report or the Kuma message.
- **G1 by construction:** a separate process. It reads `run`, `recommendation`, `candidate` etc. only, writes only v6 tables, `kv` and `run_followup`, and never holds a transaction across a call. No `/healthz` condition: a model being down is normal (G2). A crashing loop shows in the supervisor state, and the last window's result shows on `/explanations`.
- **Volume:** on Qwen, about 10-15 s per unit (two short answers at about 95 tok/s, prompt about 2-3k tokens). 7 picks ≈ 2 min, the backfill ≈ 10 min, inside the 15-min keep-awake window the run already started.

### 2.6 The why page (E1, E3, E4.1, E8; htmx under the CSP)

Order on the page: title line, **Previous / Next** (E8.1: same run, the picks list's order: live = `rec.lane, rec.score DESC, rec.id`; not live = `c.lane, c.pick_rank, c.tmdb_id`, from one shared constant; "Movies · run 12 · 3 of 7"), **From TMDB** (E1.1-E1.3), **About the film** (E1.4), **Why it was picked** + **Based on** (E3.2), the template reason labelled "What viewers see" (E3.3), then everything shown today, unchanged.

- **Instant (E4.1, X3):** the page renders only from `explain()`, cached TMDB rows and the stored explanation row (no network, no LLM). Stored, current text is rendered server-side in the first response.
- **Fill-in:** when nothing is current, the area renders a fragment with `hx-post=".../explanation/write" hx-trigger="load"` (gated server-side; on a closed gate it returns the message and no poll). While a job is queued or running, the fragment polls `GET .../explanation` with `hx-trigger="load delay:3s" hx-swap="outerHTML"` until done, failed or 75 s have passed (E4.3's 60 s plus queue slack). Leaving the page just stops polling: the job finishes in the background, and only checked text is stored (E4.4). Next/Previous are plain links that never wait (E8.2).
- **CSP (unchanged: `default-src 'self'`):** `/static/vendor/htmx.min.js` loaded from self on the why and explanations pages. `<meta name="htmx-config" content='{"includeIndicatorStyles":false,"allowEval":false,"allowScriptTags":false}'>`. Verified in the vendored 2.0.4: it reads that meta tag, and its default indicator CSS is an inline `<style>` the CSP would block. `hx-headers` on `<body>` is plain JSON (no `js:` prefix), so no eval is needed. No inline scripts or styles anywhere. CSRF: htmx POSTs carry `X-CSRF-Token` from `base.html`'s existing `hx-headers`. GETs stay side-effect free, apart from `first_shown_at` (best-effort `write_now`, 1 s busy, skipped on busy).
- Routes, for live picks (`/picks/{rec_id}/explanation…`) and for dry-run/preview picks (`/runs/{run}/why/{mt}/{tmdb}/explanation…`): `GET` (fragment state), `POST …/write` (on load, Try again), `POST …/rewrite`, `POST /explanations/{id}/flag`, `POST /explanations/about` (switch), `POST /explanations/write-missing` (gated). `test_only_allowed_post_routes` (M1.10) is updated to this list.

### 2.7 Owner controls and rates (E6, X2, X2b, X5)

- **Flag as wrong** per part, optional note (≤ 500 chars, one line), stored as `explanation_flag` against the explanation row, which carries the text, model label and facts hash. A flagged part stays visible, marked "Flagged by you", until a rewrite adds a newer row.
- **Rewrite**: queues a `rewrite` unit (gate + limit). The old row stays for the rates.
- `/explanations` (nav link): today's units out of 100; per live run the follow-up line; X1 (share of each live run's picks with a why part within 2 h of the run); X2 = withheld units and flagged why parts / why parts shown (`first_shown_at`); X2b = flagged About parts / About parts shown, with "above 1 in 5: consider turning About off"; the About switch; on-demand mode and gate state ("desktop awake: yes/no", from the cached probe); "Write missing explanations now" (gated).
- E6.3: these routes write only v6 tables and `kv.explain_about`. A test diffs every other table before and after.

### 2.8 Config, secrets, interfaces

```yaml
explain:
  enabled: false              # master switch (no LLM calls when false; stored text still shows)
  model: home-ai
  on_demand: when_awake       # when_awake | off   (Decision 1)
  desktop_probe: ""           # "192.168.0.99:9292" on nuc8-2; empty = gate closed (on-demand never)
  timeout_s: 60
  batch_timeout_s: 180
  batch_window_h: 2
  daily_limit: 100            # validated 1..100 (E7.1)
```
The engine ignores the section (pydantic default `extra='ignore'`). Secret: `ConsoleSecrets.litellm_api_key` from env `LITELLM_API_KEY` in the console service only, fed from nuc8-1 `.env` `RECOMMENDER_CONSOLE_LITELLM_API_KEY` (name in `.env.orig`, value in 1Password). It's never in the repo, a log, an exception or a page. `ConsoleSecrets`' docstring changes to "No Radarr or Sonarr keys, so it can't add titles; a LiteLLM key limited to `home-ai`, for explanations only". No new Python dependencies (`httpx` present).

## 3. Spec traceability

| AC | Tasks | Tests (minimum; the tester adds more) |
|---|---|---|
| G1 run never affected | T8, T9 (console process; v6 additive) | `test_db.py::test_old_engine_v4_code_runs_on_v6`; `test_explain_batch.py::test_batch_writes_only_v6_kv_followup`, `::test_model_down_run_rows_untouched` |
| G2 desktop asleep → page complete | T3, T10 | `test_web_explain.py::test_why_page_complete_with_model_down`, `test_web_perf.py::test_why_page_under_2s_with_explainer` |
| E1.1-E1.3 From TMDB | T3 | `test_web_picks.py::test_what_it_is_from_cache_no_network`, `::test_overview_verbatim`, `::test_no_overview_message_page_unaffected` |
| E1.4 About, labelled | T7, T10 | `test_web_explain.py::test_about_label_text` |
| E1.5 About stays about the film | T6 | `test_explain_check.py::test_about_names_viewer_withheld`, `::test_about_engine_words_withheld` |
| E1.6 unknown film | T6, T7 | `::test_about_unknown_film_fixed_sentence`, `::test_about_wrong_year_withheld`; `test_explain_client.py::test_about_prompt_has_no_overview_facts_or_names` |
| E1.7 stored together, same controls | T1, T8, T11 | `test_explain_service.py::test_about_and_why_one_row`; `test_web_explain.py::test_flag_about_part` |
| E1.8 About off switch | T8, T11 | `test_explain_service.py::test_about_off_not_generated_not_shown`; `test_web_explain.py::test_about_switch_kv_roundtrip` |
| E2.1 inputs only | T2, T5 | `test_explain_facts.py::test_payload_allowlist_no_feedback_ids_notes`, `::test_llm_note_from_run_input`, `test_explain.py::test_rules_effects_without_notes`; `test_explain_client.py::test_request_body_has_no_feedback_or_ids` |
| E2.2 coverage and order | T6 | `test_explain_check.py::test_fields_joined_in_order`, `::test_no_seed_fixed_sentence` |
| E2.3 non-lineage cases named | T5, T6 | `::test_good_outputs_pass[new_release, diversity, llm, discover, trending, anticipated, pin, multi_source]`, `::test_claim_without_fact_withheld[...]` |
| E2.4 honest verbs | T6 | `::test_viewer_name_in_free_text_withheld`, `::test_finished_token_only_for_finishers`, `::test_engaged_never_watched`, `::test_sentiment_words_withheld` |
| E2.5 similarity ≤ evidence | T5, T6 | `::test_similarity_without_shared_genres_withheld`, `::test_tmdb_link_wording` |
| E2.6 plain words | T2, T6 | `test_explain.py::test_feature_words_cover_every_weight_key`; `test_explain_check.py::test_raw_keys_withheld` |
| E2.7 consistent with table | T5, T6 | `::test_main_reason_not_top_factor_withheld` |
| E2.8 automatic checks | T6, T8, T10 | the whole `test_explain_check.py` corpus; `test_explain_service.py::test_withheld_not_stored_as_ok_and_counted`; `test_web_explain.py::test_withheld_message` |
| E2.9 length, shape, 3 names | T6 | `::test_shape_length_newline_bullets`, `::test_three_names_then_others` |
| E2.10 older picks | T5, T6 | `test_explain_facts.py::test_partial_lineage_gaps_carried`; `test_explain_check.py::test_gap_wording_from_facts` |
| E3.1 label | T7, T10 | `test_explain_client.py::test_model_label_mapping`; `test_web_explain.py::test_labels_model_date_basis` |
| E3.2 Based on | T5, T10 | `test_web_explain.py::test_based_on_list` |
| E3.3 template reason shown | T10 | `test_web_explain.py::test_template_reason_still_shown` |
| E4.1 instant | T3, T10 | `test_web_perf.py::test_why_page_under_2s_with_explainer` (synthetic year, model hung) |
| E4.2 writing, then shown and stored | T8, T10 | `test_web_explain.py::test_writing_then_filled_via_poll` |
| E4.3 60 s, Try again | T7, T10 | `test_explain_client.py::test_timeout_is_no_answer`; `test_web_explain.py::test_unavailable_offers_try_again` |
| E4.4 no half text | T8 | `test_explain_service.py::test_timeout_midway_nothing_stored` |
| E4.5 never wakes | T8 | `test_explain_service.py::test_gate_closed_makes_no_request` (MockTransport counts 0), `::test_gate_is_tcp_connect_only`, `::test_on_demand_off_mode`, `::test_rewrite_and_try_again_gated`, `::test_empty_probe_fails_closed` |
| E5.1 after each live run | T9 | `test_explain_batch.py::test_window_after_schedule_manual_topoff`, `::test_followup_counts` |
| E5.2 launch backfill | T9, T11 | `::test_backfill_all_live_picks_once_within_limit`; `test_web_explain.py::test_write_missing_gated` |
| E5.3 on demand (dry/preview/missing) | T8, T10 | `test_web_explain.py::test_dry_run_pick_on_demand_when_awake`, `::test_closed_gate_message` |
| E5.4 written once, kept | T1, T8 | `test_explain_service.py::test_reused_across_restart` |
| E5.5 facts changed | T5, T8, T10 | `test_explain_facts.py::test_hash_changes_with_rule_effects_not_feedback_or_tmdb_text`; `test_web_explain.py::test_stale_label_and_requeue` |
| E6.1 flag | T1, T11 | `test_web_explain.py::test_flag_part_with_note_stored`, `::test_flagged_mark_until_rewrite` |
| E6.2 rewrite | T8, T11 | `::test_rewrite_gated_and_limited` |
| E6.3 nothing else changes | T11 | `::test_controls_change_no_other_table` |
| E7.1 100/day | T1, T8 | `test_explain_store.py::test_claim_limit_atomic`; `test_explain_service.py::test_limit_chicago_day_then_facts` |
| E7.2 home-ai only, key | T7, T12 | `test_explain_client.py::test_request_model_home_ai`, `::test_key_never_logged`; deploy check (key models) |
| E7.3 sizing | §2.4, §2.5 | n/a |
| E8.1 Previous/Next | T4 | `test_web_picks.py::test_prev_next_matches_picks_list_order_live`, `::test_prev_next_not_live`, `::test_ends_have_one_link` |
| E8.2 next doesn't wait | T4, T10 | `test_web_explain.py::test_page_renders_while_job_running` |
| X1 | T9, T11 | `test_web_explain.py::test_rates_x1_x2_x2b` |
| X2, X2b | T6, T11 | same |
| X3 | T10 | perf test above |
| X4 | T9 | G1 tests |
| X5 | T8, T11 | limit tests |
| X6 | owner, 4 weeks after launch | n/a |
| §5 names to the model, never feedback/ids/notes | T5, T7 | `test_explain_facts.py::test_payload_allowlist_no_feedback_ids_notes`, `test_explain_client.py::test_request_body_has_no_feedback_or_ids` |

## 4. Test strategy

**Offline unit tests (`uv run pytest -q`; 1,262 pass today outside the in-progress `test_web_rules.py`):**
- **LiteLLM:** `httpx.MockTransport` injected into `explainer.client.LiteLlm` (the engine's `llm.py` calls `httpx.post` directly, so the explainer has its own client). Canned responses for Qwen-labelled, Haiku-labelled and unlabelled answers, a timeout, 401, 429, a budget-exceeded 400, invalid JSON. Tests assert the request body (model, no `stream`, JSON mode, no feedback or ids) and count requests (0 when the gate is closed).
- **Gate:** `DesktopGate(probe=...)` takes an injectable connect function. One test uses a real local listening socket and a closed port, and asserts that only `socket.create_connection` is used (monkeypatched `socket.socket.sendto` raises).
- **Grounding corpus:** `tests/fixtures/explainer/` holds synthetic facts (invented names: lineage with finishers and engagers, no-seed picks for every source, partial-lineage pick, pin) and model outputs, good and adversarial, each with its expected verdict and codes. The checker must pass every good one and withhold every bad one. A test asserts the corpus covers every check code (non-vacuous).
- **Time:** `now` injected. The day boundary is tested in America/Chicago across a DST date.
- **Concurrency:** a second connection holding the write lock during `save_explanation` (30 s busy, then `not_saved` and logged, never a half row); a claim race (two threads, limit 1 → one unit).
- **Perf and memory:** `test_web_perf.py` synthetic year with the explainer wired and a hung transport (page < 2 s). T10 records peak RSS of the console app over 20 MockTransport generations (target: +15 MB at most).

**Live, read-only (done for this plan):** LiteLLM `/health/readiness`, `/key/info` and `/v1/models` with the dev key; nuc8-2 config grep, `free`, `docker stats`; TCP connect to the desktop port from nuc8-2 and the console container. **Not done (POSTs):** a real `home-ai` completion. That's step 6 of the deploy checklist, with the owner.

## 5. Deployment and ops (start-up style)

| Item | Plan |
|---|---|
| Where | Console service only (`media_plex-recommender-console`, nuc8-2). The engine service, image and schedule are untouched |
| Memory | Console limit 384 MB; 92 MB in use (2026-12-01); explainer about +10 MB; T33 previews (two cycles, about 100 MB peak) remain the larger consumer. No limit change |
| Secrets (names only) | New: `RECOMMENDER_CONSOLE_LITELLM_API_KEY` (nuc8-1 `~/smarthomeserver/.env`, name in `.env.orig`, value in 1Password) → `LITELLM_API_KEY` in the console service. LiteLLM virtual key alias `plex-recommender-console`, models `home-ai` only, budget set in LiteLLM by the owner (suggested $1/30d; expected cloud spend even if every call fell back is about $0.10/month) |
| Exposure | Unchanged: LAN/tailnet via NPM host 71, CSRF, Host allowlist. New outbound: console → LiteLLM (`192.168.0.196:30528`), console → desktop TCP probe (`:9292`, connect only) |
| Monitoring | No new Kuma monitor or `/healthz` condition (a sleeping model is normal). `/explanations` and the run page show the batch outcome |
| Backups | `engine.db.pre-v5`/`pre-v6` copies are written by the migration; plus the owner's `.backup` before deploy (below). The nightly dump covers v6 |
| Kill switch | `explain.enabled: false` + console restart (stored text still shows; no calls), or remove the env key. Rollback: redeploy the previous console tag (v6 tables are additive; older code ignores them) |
| Privacy note for the owner | When `home-ai` falls back, viewer names in the facts go to Anthropic (Haiku) and, if Haiku fails, Google (Gemini 3.6 Flash). Accepted in Q1/Q2 |

**Deploy checklist (one go-ahead from the owner; not during a Monday run):**
1. Owner: create the LiteLLM key `plex-recommender-console` (models `home-ai`, budget). Put it in nuc8-1 `.env` as `RECOMMENDER_CONSOLE_LITELLM_API_KEY`, the name in `.env.orig`, the value in 1Password. **Check:** `GET /key/info` with it shows `models: ['home-ai']`.
2. `media.yaml` (console service): add `LITELLM_API_KEY=${RECOMMENDER_CONSOLE_LITELLM_API_KEY}`; change the comment "No Radarr/Sonarr/LiteLLM keys" to "No Radarr/Sonarr keys; LiteLLM key limited to home-ai (explanations)".
3. nuc8-2 `config.yaml`: the `explain:` section with `enabled: true`, `desktop_probe: "192.168.0.99:9292"`, `on_demand` per Decision 1.
4. Backup: `sqlite3 /servarrData/plex-recommender/engine.db ".backup ~/backups/engine-backup-<date>-pre-explainer.db"` on nuc8-2.
5. Build `plex-recommender:<sha>` on nuc8-2 (no `:latest` retag). Update the console's image only. Post-check: `/healthz` 200, `PRAGMA user_version` = 6, the engine task unchanged (same image and task id).
6. With the owner at the desktop (awake, not gaming): open a live pick. TMDB + facts appear at once, and the explanation fills in labelled "the desktop model". Then the owner turns on **Hold** and presses Rewrite. Expected: Haiku-labelled text. This verifies the fallback with this key (R3), the request params on Anthropic (R5) and the label (R4). Then **Resume**. If the fallback fails, set `on_demand: off` until fixed; the batch still works on Qwen.
7. Backfill per Decision 3 (default: nothing to do; the next live run's window writes it). Afterwards: `/explanations` shows 39 of 39 (or the reasons).
8. Log in smarthomeserver `ops-log.md`; update `services.md` (console: LiteLLM key, explain), `media.md` (recommender section), local-ai README's list of `home-ai` users (one line).

## 6. Risks and unknowns

| # | Risk or unknown | Status | Mitigation |
|---|---|---|---|
| R1 | A `home-ai` call wakes the desktop | **Verified** (local-ai config, `desktop_probe.py`, README test 2026-11-27) | Gate before every click-originated call (§2.4); Decision 1 |
| R2 | The engine's key can't call `home-ai` | **Verified** (`/key/info`: `['qwen3.6-35b-a3b']`) | New key (Decision 2) |
| R3 | A key limited to `home-ai` may not be allowed to use the fallback models | Unverified (LiteLLM 1.111.0 behaviour) | Deploy step 6. If refused, add `claude-haiku-5-5` and `gemini-3.6-flash` to the key's models (the owner sees the wider list) |
| R4 | What `model` LiteLLM reports for a fallback answer, non-streaming | Unverified | The label falls back to "provider chosen by LiteLLM" (E3.1 allows it); step 6 shows it |
| R5 | `chat_template_kwargs` / `response_format` on the Haiku fallback | Unverified (`drop_params: true` is set) | Step 6. If it breaks, send `chat_template_kwargs` only when the gate says the desktop is up, or drop it (Qwen then thinks: slower, same text) |
| R6 | On Hold, llama-swap refuses and LiteLLM falls back | Documented (README), untested for chat | Step 6 |
| R7 | Residual of Decision 1 (b): an awake desktop, gaming without Hold, loads Qwen on a click, and keep-awake then holds the desktop up about 15 min | **Verified mechanism** (keepawake source). Owner behaviour unknown | Use Hold while gaming, or choose option (a) or (d) |
| R8 | The local model doesn't follow the token format well → many withholds → X1 below 95% | Unverified | Two examples in the prompt, one corrective retry, the withheld rate on `/explanations` in week 1; prompt changes bump `PROMPT_VERSION` |
| R9 | False withholds: a viewer whose friendly name is a common word ("Will", "Max"); strict title heuristic | Expected, in the safe direction | Case-sensitive, word-bounded; counted with codes so the owner sees them |
| R10 | The console can reach the desktop port; a TCP probe can't wake it | **Verified** 2026-12-01 (connect from the console container; NIC `Wake-on: g`) | Gate fails closed on any error |
| R11 | Prompt injection through TMDB overviews or the LLM note | Design | The why part's checks apply whatever the text says; the About part is labelled unchecked and can't name viewers or the engine |
| R12 | T33 is in progress in the working tree on `explain.py`, `base.html`, `web.py`, `main.py` | **Verified** (`git status`) | Start T1 after T33 is committed; T2 and T10 rebase on it |
| R13 | Schema number collides with console-feedback T35 ("v6") | Design | First to land takes v6 (§2.2); the main session updates that plan |
| R14 | Memory | **Measured** 92/384 MB | T10 measures; no limit change expected |
| R15 | LiteLLM budget exhausted | Expected edge | "No answer" → facts; `/explanations` shows the code |
| R16 | The model names a friend wrongly (the worst failure) | Design: names only via tokens | `viewer_free` + token rendering from `seed_user`; corpus tests |

## 7. Decisions for the owner

1. **Clicks and the desktop (E4.5).** Verified: any `home-ai` call that finds the desktop asleep sends it a Wake-on-LAN packet (LiteLLM's `desktop_probe`), and on an awake desktop it loads Qwen unless Hold is on. Options: (a) no on-demand writing: stored text, else the facts; dry-run/preview picks and Rewrite wait for the next live run. (b) **Default:** on-demand only when a TCP check shows the desktop already awake (it can't wake it). Never sent while it sleeps. Residual: if you're gaming without Hold, a click loads Qwen and keeps the PC from idle-sleeping for about 15 min. (c) Like (b), plus a LiteLLM model `home-ai-nowake` (no `wake_mac`) in the local-ai repo, for a LiteLLM-side guarantee. It's an infra change, with the same gaming residual. (d) Clicks call `claude-haiku-5-5` directly: they never touch the desktop, but this departs from your "home-ai only" (Q1). (a) and (b) are one config switch (`explain.on_demand: off | when_awake`).
2. **The console's LiteLLM key (E7.2, owner-visible).** Default: a new virtual key `plex-recommender-console`, models `home-ai` only, budget set by you in LiteLLM (suggested $1/30 days). The console gains LLM access for explanations. It still has no Radarr or Sonarr key and can't add titles. Rejected: reusing the engine's key (verified qwen-only; widening it would let the nomination prompt fall back to the cloud) and moving generation into the engine (needs an engine deploy, and clicks need the console anyway).
3. **Launch backfill (~39 live picks, E5.2).** Default: written in the first 2-hour window after the next live run following deploy, with that run's picks (desktop already awake from nominations, about 10 min on Qwen, about 46 of the 100 a day). Option: you start it at deploy from `/explanations` while you're at the desktop and not gaming (gated like a click; needs Decision 1 b or c).
4. **About the film at launch (spec §6's open reading of Q6).** Default: built and **on**, per the coordinator's reading (model knowledge allowed in the labelled part). If you meant "TMDB only", it ships with the switch off. Either way it's one toggle on `/explanations`, and its flag rate (X2b) is tracked from day one.
