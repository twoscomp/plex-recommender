---
feature: pick-explainer (plain-language "what is it and why was it picked" on the console why page)
status: APPROVED 2026-12-01 (owner decided §7, relayed by the coordinator; "Once ready go ahead and run the 39 explanations for existing picks")
owner of this file: technical agent
inputs: spec.md (final, owner decisions 2026-12-01; needs the edits in §8); console-feedback plan.md (architecture, schema rules, start-up-style ops); src/recommender/explain.py, llm.py, config.py, console/*, feedback/store.py, clients/tmdb.py; review-checklist.md; smarthomeserver docs; local-ai repo (LiteLLM config, desktop_probe.py, README)
tasks: tasks.md (14 tasks, T1-T14; numbers are local to this feature: say "PE-T3" outside it)
---

# Plan: pick-explainer

## 0. Summary

- **The explainer lives in the console process.** The why page gets three new parts: "From TMDB" (cached details, verbatim, no LLM), "About the film" (model knowledge, labelled, its own switch, **on at launch**) and "Why it was picked" (grounded, checked, with a "Based on" list), plus Previous/Next. A background worker in the console writes the text through LiteLLM's `home-ai`, one call at a time.
- **Grounding is built in, not just checked afterwards.** The model never types a viewer name, title or number. It writes sentences with **tokens** (`{seed1_finished}`, `{rank}`, `{pick}`). Code fills each token from the recorded facts, and the token carries the right verb: "Sam, Priya and 4 others finished *Knives Out*". Free text that contains a digit, a known viewer or title, an unrecorded claim word (pinned, trending, new release, variety...), a sentiment verb or a raw key is withheld. The E2.2 order is put together by code from separate JSON fields, and the no-seed sentence is fixed text. §2.3.
- **Only `home-ai`, nothing else (owner: "The home-ai group already falls back onto a cloud model. So no need to fall back on your own").** The engine and the console call only the model name `home-ai`. Our code has no second model, no model chain and no retry against another model; LiteLLM's group routing alone decides local or cloud. If a call fails outright (LiteLLM unreachable, timeout, error), the page shows the recorded facts without the written paragraph and offers Try again. That's a display fallback, not a model fallback. The only re-sends in our code go to `home-ai` again: the explainer's one corrective retry after a failed grounding check, and the engine's existing single retry after 180 s.
- **Waking the desktop is allowed (owner, 2026-12-01).** A `home-ai` call that finds the desktop asleep wakes it (verified, §H), and LiteLLM's routing answers from its cloud fallback meanwhile. Opening a pick, Rewrite and Try again always write on demand. There's no awake check and no on-demand switch.
- **One LiteLLM key for both processes (owner).** The engine's existing virtual key `plex-recommender` (`RECOMMENDER_LITELLM_API_KEY`) is widened by the owner to the `home-ai` group with a larger monthly budget, and the console gets the same env var. **The engine's nominations move from `qwen3.6-35b-a3b` to `home-ai`**, so they fall back to the cloud when the desktop doesn't answer (owner's choice; T12). Owner-visible change: the console stops being the process with no LLM access (console-feedback §2.9). It still has no Radarr or Sonarr key and still can't add titles.
- **Schema v6**: three additive tables (`explanation`, `explanation_flag`, `explanation_attempt`), applied by the console. It's not added to v5. Why: §2.2.
- **Weekly batch in the console**, in a 2-hour window after each live run (schedule, manual, topoff). **The launch backfill** (the ~39 existing live picks) is written **right after the deploy**, as a checklist step (§5 step 8; it may wake the desktop).
- **Engine impact:** a config change (`llm.model: home-ai` in nuc8-2's `config.yaml`) plus a restart, because `serve` reads the config only at startup (verified in `cli.py`). There's no engine image deploy now: the code default changes in T12 and ships with the next engine image. New runs get a new `config_hash`. Replay and backfill are unaffected (§2.9).
- **Memory:** the console uses 92 MB of 384 MB (measured 2026-12-01). The explainer adds an estimated 10 MB or less (no new dependencies, one call at a time).

## H. Homelab facts (answered, read-only)

| # | Question | Answer | Status |
|---|---|---|---|
| H1 | What `home-ai` routes to, and how it falls back | `home-ai` = `openai/qwen3.6-35b-a3b` on llama-swap at the desktop (`192.168.0.99:9292`, about 95 tok/s, 12 s cold load), with `desktop_probe: true`. Router `fallbacks: home-ai → claude-haiku-5-5 → gemini-3.6-flash` (also `context_window_fallbacks` above 60k input tokens). `num_retries: 0`, `allowed_fails: 1`, `cooldown_time: 180`. `desktop_probe.py` TCP-checks the desktop (0.6 s). If the desktop doesn't answer, it removes the desktop deployment, so LiteLLM goes straight to Haiku. `fallback_marker.py` appends "*— answered by …*" **only to streaming** `home-ai` replies, so neither the explainer nor the engine may stream. LiteLLM 1.111.0 per the local-ai README | **Verified** in `~/src/local-ai/truenas/litellm/config.yaml`, `desktop_probe.py`, `fallback_marker.py`, README. That the NAS runs exactly this file is unverified (the repo is its source) |
| H2 | Can a `home-ai` call wake the desktop? | **Yes:** a magic packet (at most once per 5 min) whenever the probe finds it asleep. The engine's current `qwen3.6-35b-a3b` group does the same, which is why Monday's run already wakes it. On an awake desktop a call loads Qwen into VRAM unless Hold (`ai-unload --hold`) is on, and `ai-keepawake` then blocks idle suspend while the model stays loaded (15-min ttl). **Owner decision 2026-12-01: allowed** ("It's fine for the system to wake my computer. That's my current setup.") | **Verified** (code and config; the owner tested the wake 2026-11-27) |
| H3 | When may the launch backfill run? | Right after the deploy (owner decision). About 39 units, about 10 min on Qwen, or seconds per unit on Haiku while the desktop wakes | Decided |
| H4 | Engine's current LLM settings | Prod `config.yaml` has no `llm:` section, so the defaults apply: model `qwen3.6-35b-a3b`, timeout 300 s. Key alias `plex-recommender`, models `['qwen3.6-35b-a3b']`, budget $1/30d, spend $0. So today the key can't call `home-ai`, and the owner widens it before anything uses `home-ai` (§5 step 1 comes first) | **Verified** (nuc8-2 config grep; `GET /key/info` with the dev key, nothing printed) |

## 1. Approach and rejected alternatives

| Area | Chosen | Rejected, and why |
|---|---|---|
| Where generation runs | **Console** (batch and on demand), one worker | **Engine writes the batch at the end of `run_once`:** puts more LLM work on the run's process (G1), needs an engine image deploy with a rehearsal, and still needs the console for clicks. **Separate explainer service:** a fourth moving part for about 10 calls a week |
| Grounding | **Token templates + checks on the rendered text** (§2.3) | **Free prose + post-hoc checks only (E2.8 literally):** "every title it names" needs title detection in free prose, and a wrong friend's name is caught only if the checker happens to recognise it. Tokens make names, verbs, titles and numbers correct by construction, and the checks catch the rest |
| About vs why | **Two separate calls** (the why prompt never asks for or sees general knowledge; the About prompt sees no facts and no names) | **One call returning both:** the why part could borrow the About part's director or reputation, which breaks E2.1 |
| Page loading | Server-rendered page from stored data. htmx (already vendored, 2.0.4) **only** for write, poll and controls | **Long-held request waiting on the model:** holds a threadpool worker for up to 60 s per open tab. **SSE/streaming:** no gain for 150 words, and it would bring `fallback_marker` into play |
| Model access | **One key, `plex-recommender`, widened to `home-ai`** (owner) | **A separate console key limited to `home-ai`** (this plan's earlier default): independent budgets and powers. The owner prefers one key and one budget. Trade-off kept in R17 |
| Desktop wake | **Allowed; no awake check** (owner) | The earlier options (TCP awake check, no on-demand, a separate no-wake LiteLLM group) are superseded |
| Model fallback | **None in our code:** `home-ai` only; LiteLLM's group routing does local → cloud (owner) | **A console-side chain** (local model, then a light cloud model): duplicates LiteLLM's routing and was ruled out by the owner (spec Q1, and again 2026-12-01) |
| Schema | **v6, new SCHEMA entry** (§2.2) | **Add to v5 before its first deploy:** couples this feature's review state to T34's timing |

## 2. Design

### 2.1 Modules

| Module | Role |
|---|---|
| `explain.py` (changed) | `rules` filled from `run_rule` + `owner_rule` (kind, created date, effect; **never `note`**). New `FEATURE_WORDS` and `SLOT_WORDS` (plain labels, one map shared by the page, the facts and the checker). The why page's feature table shows label + key. `KEYS` unchanged |
| `clients/tmdb.py` (changed) | `details_key(media_type, tmdb_id)`: the one place the details cache key (with its `append_to_response`) is built, used by `Tmdb.details` and by the cache-only reader. `cached_details(view, mt, id)` reads engine then `console:` rows, **any age, never the network** (E1.3) |
| `explainer/facts.py` (new) | `build_facts(db, explain_dict) -> {payload, facts_hash, based_on}` (TMDB text from the cache via `what_it_is`, never a fetch): the allowlisted payload (§2.3.1), stable refs (S1-S3, R1-R5), computed fields (shared genres per seed, `chosen_over_higher_ranked`, top factor), `facts_hash` (§2.3.2), the "Based on" list (E3.2). `what_it_is(...)` for E1 |
| `explainer/render.py` (new) | Token table and rendering: tokens → text with the record's verb (§2.3.3). Max 3 names per seed, then "and N others" (shares `reasons.py`'s rule) |
| `explainer/check.py` (new) | `check_why(fields, facts, viewers) -> Verdict` and `check_about(text, facts, viewers) -> Verdict`; failure reasons are short codes (§2.3.4) |
| `explainer/prompt.py` (new) | `PROMPT_VERSION`; why prompt (facts JSON + token rules + 2 examples); About prompt (title, original title, year, kind only) |
| `explainer/client.py` (new) | `LiteLlm(base_url, key, transport=None)`: non-streaming `/chat/completions`, `model: home-ai`, JSON mode, timeouts; classifies errors into "no answer"; `model_label(response)` (§2.4) |
| `explainer/service.py` (new) | `ExplainService`: in-memory priority queue, one worker, the daily limit (claimed in the DB), the About switch, stale detection, `batch_pass` (§2.5), `write_missing` (backfill), job states for the page |
| `explainer/store.py` (new) | SQL helpers that take a `conn` (run inside `FeedbackStore.write_now`): `claim_attempt`, `finish_attempt`, `save_explanation`, `current_for`, `add_flag`, `mark_shown`, `rates`, `prune` |
| `console/views_explain.py` (new) | Fragment and POST routes, `/explanations` page (§2.6, §2.7) |
| `console/views_picks.py` (changed) | `why_context` adds `what_it_is`, `explanation` (stored state), `prev`/`next`. One shared ORDER BY with `picks_context` (`LIVE_ORDER`, `NOT_LIVE_ORDER`) |
| `console/main.py` (changed) | Builds `ExplainService` when `explain.enabled` and a key are present; loops `explain_work` (2 s) and `explain_batch` (60 s); daily prune |
| `config.py` (changed) | `Explain` model (§2.8); `ConsoleSecrets.litellm_api_key: str = ""` from `LITELLM_API_KEY` (absent: no LLM calls; the pages still show TMDB, the facts and stored text); `Llm.model` default becomes `home-ai` (T12) |
| `llm.py` (changed, T12) | Records the answering model (`model` of the LiteLLM response, or "cached") in the lane's `llm` stats; no other change |
| templates | `picks_why.html` (new top section, Previous/Next), `_explanation.html` (fragment), `explanations.html`, `base.html` (htmx script + meta config on pages that use it, nav link) |

### 2.2 Schema: v6 (console; additive)

**Why v6 and not v5:** v5 (owner rules) is committed but not deployed. Its deploy is T34, an owner-gated step whose date doesn't depend on this feature. Every console image built from `main` already carries v5. So this feature's deploy migrates v4 → v5 → v6 if T34 hasn't run yet, or v5 → v6 if it has. With v6, either order works. Folding the tables into v5 would mean: if T34 deploys first, they move to v6 anyway (v5 freezes at its deploy). If this feature deploys first, v5's deploy happens as a side effect. Cost of v6: one more `engine.db.pre-v6` copy (the DB is 47 MB). **Numbering note:** console-feedback plan §2.2 calls T35's multipliers "v6". That isn't built. Whichever migration lands on `main` first takes v6 and the other takes the next number. The main session updates console-feedback plan §2.2 when this lands (T14).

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
    first_shown_at REAL,                 -- set once when the why part is first rendered (X2 denominator)
    about_shown_at REAL                  -- set once when the About part is first rendered (X2b; About can be off)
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

Built from `explain()`'s dict (what the why page shows) plus the TMDB cache and `run_input`. **Allowlisted keys only.** Anything not listed is never sent:

- `pick`: title, year, kind (film/series), library (plain), genres, TMDB overview, original language. The template `reason` is also sent, for consistency.
- `run`: live / dry run / preview, trigger in words, date (day only).
- `selection`: rank N of M, pick order in its library, slot in words (`SLOT_WORDS`), diversity penalty (rounded), `chosen_over_higher_ranked` (runners-up R-refs ranked above it but not picked, computed from candidate ranks), top factor (plain label of the first feature row with a **positive** contribution; none when weights weren't recorded: a penalty or a raw value is never the reason), top 3 features with label, value and contribution (2 decimals).
- `sources`: each in words (`SOURCE_WORDS`). For `llm`: the nomination note from `run_input.inputs.llm[lane].suggestions[].why` where `result.id` matches, or "not recorded".
- `seeds` (top 3 by weight; `others_count` for the rest): ref S1-S3, title, year, weight (rounded), link kind (`forward` = "recommended from it on TMDB", `reverse` = "its TMDB recommendations include it", both; verified in `discover.py`/`score.py`), finished_by and engaged_by (friendly names, as the page shows them), genres, TMDB overview, `shared_genres` with the pick (computed).
- `runners_up`: R1-R5 title and rank.
- `rules`: effects by rule kind and date (from the changed `explain.rules`), never notes.
- `multipliers` (as `explain` gives them), `gaps` (verbatim).
- **Never:** `feedback` (answers, responders), `added` (lifecycle and outcome), Plex/Discord ids, tmdb ids, rule notes, `run_input.config`. A test asserts this on the captured request body.

**What the model is sent (T7):** not the payload itself but a view of it (`prompt.why_view`): every placeholder that exists for the pick **with the words it becomes**, the sources, the slot, whether variety may be claimed, whether lineage was recorded, and the pick's kind, library, genres and language. Left out: the template reason ("Because Sam and 4 others finished X": names and a verb the checks withhold; the page shows it), viewer names (code writes the viewer sentences, §2.3.4), overviews, years, dates. The payload and its hash are unchanged. About gets title, original title (from the TMDB cache), year and kind only.

#### 2.3.2 Facts version (E5.4, E5.5)

`facts_hash` = sha256 of the canonical JSON (sorted keys) of the payload's **engine part**: everything above except the TMDB overviews and genres, which are stored in `based_on` as sent. A 30-day TMDB refresh doesn't mark the why part outdated. A rule effect recorded later, a corrected backfill, a renamed viewer or a pruned preview does. On every view the hash is recomputed from the current `explain()`. Every word map (feature, slot, source, link, trigger, run words, `rules.effect_words`) is in the engine part, so a wording edit marks every stored explanation older and requeues all live picks (about 40 today) against the daily limit: accepted, but word edits are batched. A mismatch shows the stored why part marked "Written from an older version of the facts" and queues a replacement (§2.4). It's never shown as current.

#### 2.3.3 What the model returns, and rendering (E2.2, E2.4, E2.6, E2.9)

The why call returns JSON `{"main": str, "lineage": str|null, "selection": str|null, "gaps": str|null}`. Code joins the fields in that order (E2.2 a-d). If the facts have no seeds, code drops `lineage` and inserts the fixed sentence "It wasn't picked because of anything people here watched." (E2.2 b, E2.3). Tokens:

| Token | Renders as (from the facts) | Exists only if |
|---|---|---|
| `{pick}` | *Title* | always |
| `{seedN}` | *Seed title* | seed N exists |
| `{seedN_link}` | "recommended from *X* on TMDB" / "*X* is in its TMDB recommendations" | seed N |
| `{seedN_shared}` | "shares Comedy and Mystery with *X*" | shared genres non-empty |
| `{rank}`, `{order}` | "ranked 9th of 41 in Movies", "the 2nd Movies pick" | recorded |
| `{top_factor}` | plain label, e.g. "rating quality" | features recorded |
| `{slot}` | slot words | picked |
| `{higher_ranked}` | "ahead of 3 higher-ranked titles, such as *A*" | `chosen_over_higher_ranked` non-empty |
| `{runnerN}` | *Title* | runner N |
| `{llm_note}` | "the LLM's note said: “…”" (verbatim, quoted) | llm source + note recorded |
| `{gaps}` | the recorded gaps, in the records' words (T6) | something is missing |
| `{ruleN}` | "pinned by owner rule, 2 Dec" | rule effect N |

#### 2.3.4 Checks (E2.8; every failure has a code and a fixture test)

**Viewers are code's sentences (T6 re-review, a change to §2.3.3's token table):** `{seedN_finished}` and `{seedN_engaged}` are not model tokens. Free words next to "Marisol finished *X*" can always extend it ("…and *Y* too", across fields, by ellipsis), so code appends one sentence per listed seed and verb ("Marisol, Teodor and 2 others finished *X*." / "Linnea started or requested *X*.") **after** everything the model wrote, where nothing can follow or qualify it. That is E2.2 (b)'s "who finished them", in code's words; the model's lineage field keeps seed titles, links and shared genres. The 130-word limit counts the model's part only. Every field must end a sentence (`.`/`!`/`?`), and the sentence-level checks (similarity, strength, title-only fragments) run on the fields joined in render order. Additive words (too, also, again, both...) and time words (recently, this week...) are claims; months and weekdays are not allowlisted. A one-word outside name opening a sentence is a known gap (the caps rule skips sentence starts). Name parts come from whitespace splits only and never a common or engine word, so usernames like "the.cool.dude" or "drama queen" don't withhold everything; code's own text is checked for whole names only. Render and checks use the same NFKC-normalised text.

**Principle (T6 review):** the model's own words only connect tokens. Every statement about people, titles, numbers, sources, slots, rules and gaps comes from a token. So free text may not contain people words (they, who, group, household, friends, everyone, here, crowd, staple...), viewing or feeling verbs in any tense, capitalised words outside a short allowlist (genres, languages, libraries, TMDB, LLM, TV, Plex; no months or weekdays) except a sentence's first word, outside-knowledge cues (directed, starring, award, classic...), numbers or order words (first, twice, top-ranked...), or gap wording. Names match on NFKC-folded text, accent-insensitive; each part of a multi-word name counts, and parts of 5+ characters match in any case. Added codes: `people`, `source_missing` (E2.3: each recorded source mentioned), `gap` (gap wording in free text, or a gaps field with nothing missing). `{gaps}` renders the recorded gaps; `{slot}` is a noun phrase ("in {slot}"); `{seedN_link}` reads after `{pick}` in every form. A pin claim needs the pin source or slot (a pin rule alone may have been skipped; its effect is said only by `{ruleN}`). Strength words ("mostly", "mainly") may only go with S1. Similarity words need `{seedN_shared}` for every seed in the same sentence. `findings_why` returns the words that caused each failure; `describe_findings` is the corrective retry's text.

Run on the model's fields and again on the rendered text. **Any failure withholds the whole why part.**

| Code | Check | Spec |
|---|---|---|
| `token_unknown` / `token_absent` | Unknown token, or one whose fact doesn't exist (e.g. `{seed1}` with no seeds, `{seed2_shared}` with nothing shared) | E2.8 titles/viewers, E2.3, E2.5 |
| `digit` / `number_word` | A digit, or a number word from two to twenty / an ordinal from second up, in free text | E2.8 numbers, E2.6, "and N others" |
| `viewer_free` | Any known viewer name (`display_names(db)` values + the run's `seed_user` names, word-bounded, case-sensitive) in free text. Names appear only inside tokens, with the record's verb | E2.4, E2.8 (worst failure) |
| `verb` | `finished`, `watched`, `started`, `requested`, `loved`, `liked`, `enjoyed`, `fans?`, `adored`, `hooked`, `favourite` (except the discover phrase) in free text | E2.4 |
| `title_free` | A title from the facts outside a token; quotes, `*`, `_` or a capitalised multi-word run mid-sentence not in an allowlist (genres, languages, libraries, TMDB, LLM, months, weekdays) | E2.8 titles, E2.1 (no general knowledge: "Rian Johnson" fails) |
| `claim` | Claim words need their fact: pinned/pin → pin source or slot (not a rule alone, T6); "new release" → slot or source; trending; LLM/"suggested"; variety/diverse → `chosen_over_higher_ranked` or penalty > 0; anticipated/sequel; "highly rated in a favourite genre" → discover; "recommended from" → seed link; rule/blocked → rule effect | E2.3, E2.8 sources/slot/pin/rule |
| `similarity` | similar, alike, resembl*, "same tone", "in the vein" without a `{seedN_shared}` in the same field | E2.5 |
| `raw_key` | snake_case words; raw feature, slot or source keys | E2.6 |
| `main_factor` | `main` names a feature label other than `{top_factor}` | E2.7 |
| `shape` | Over 130 rendered words, a newline, a heading or bullet marker, or an empty `main` | E2.9 |
| `no_seed` | Facts have no seeds and the text mentions seeds or people here | E2.2 b, E2.8 last clause |
| `gap` | A `gaps` field when the facts record no gaps (no `gaps`, seeds recorded, no sources or features note) (added in T6) | E2.10 |

About checks: `about_viewer` (any known viewer name), `about_engine` (seed, pick(ed), server, recommend*, score, rank, slot, rule, pin, trending, LLM, engine, viewers, "people here", finished), `about_shape` (over 70 words, braces/tokens), `about_year` (a 4-digit year more than 1 from the release year: a cheap wrong-film guard for E1.6). The About call returns `{"known": bool, "about": str|null}` (T6). `{"known": false}` renders "The model has no description of this title." `{llm_note}` (T6 decision): the engine's recorded LLM note, shown verbatim in quotes as the LLM's claim; code text, so only the viewer-name check applies to it (on the rendered pass). The About prompt gets title, original title, year and kind only.

**Corrective retry:** when the why part fails, one more call to `home-ai` (the same model name; never another model) with the failure codes in plain words. It's still one unit. If it fails again, the why part is withheld with both sets of codes. The page shows E2.8's message plus the facts. The withheld count is X2's automatic part.

### 2.4 Generation and the model (P6, E3.1, E4, E7)

- **One model name only:** every request from the explainer (and from the engine after T12) names `home-ai`. There's no list of models, no fallback chain and no retry against a different model anywhere in our code (a test asserts every request body's `model` is `home-ai`). Which provider answers is LiteLLM's routing.
- **Display fallback, not model fallback:** when the call fails outright (LiteLLM unreachable, timeout, any error, budget refusal), nothing is stored, and the page shows the recorded facts without the written paragraph, with Try again (which sends to `home-ai` again).
- **Request:** `POST {urls.litellm}/chat/completions`, `model: home-ai` (`explain.model`), non-streaming, `response_format: json_object`, `temperature: 0.2` (Haiku's deployment drops it), `max_tokens: 4000` (Haiku 5.5's thinking counts against it), `chat_template_kwargs: {enable_thinking: false}` (as the engine sends; Haiku-side handling unverified, R5). Timeouts: on demand 60 s total (E4.3), batch/backfill 180 s.
- **No answer** = timeout, connection error, 5xx, 429, 401/403, budget exceeded (LiteLLM 400 with a budget message), or unparsable JSON. All are logged as status/kind only (no body, no key; `from None`) and recorded as `no_answer`. The page shows E4.3's text and **Try again**.
- **Model label (E3.1):** from the response's `model` field (and `x-litellm-model-api-base` if present): `qwen…` or the desktop's address → "the desktop model (Qwen 3.6)", `claude-haiku…` → "Claude Haiku 5.5 (cloud)", `gemini…` → "Gemini (cloud)", else "provider chosen by LiteLLM". Shown as "Written by home-ai · <model> · <date> · from the recorded facts" (why) and "… · from the model's general knowledge" (About). What LiteLLM reports for a fallback answer is unverified (R4); the label degrades to the spec's wording.
- **One call at a time:** a single `explain_work` loop drains an in-memory priority queue (rewrite and on-demand, then backfill and batch; dedup by pick). The page shows "Writing an explanation… (N ahead)".
- **On demand is always allowed** (owner, 2026-12-01): opening a pick without a current explanation, Rewrite and Try again all queue a unit. A sleeping desktop is woken by LiteLLM, and LiteLLM's routing (not our code) answers that request from its cloud fallback. The only limits are `explain.enabled`, the key and the daily limit.
- **Daily limit (E7.1):** a *unit* = one generation for one pick: the About call + the why call + at most one corrective retry (at most 3 HTTP calls). `claim_attempt` counts today's units (America/Chicago day, from `explanation_attempt.at`) and inserts `started` **in one `BEGIN IMMEDIATE`**. Limit `explain.daily_limit` (validated ≤ 100). Past it: "Today's limit of 100 explanations is used up; the facts below are the full record." Expected: about 7 a week + the one-off 39 + a few opens.
- **Only complete, checked text is stored or shown (E4.4):** written in one `write_now` after both calls and the checks. A timeout or closed page leaves only the attempt row (`started` is swept to `no_answer` after 10 min).
- **About switch (E1.8):** `kv.explain_about`, on by default (owner: on at launch), toggled on `/explanations`. Off = the About call isn't made (`about_status='off'`) and the part isn't shown, including stored ones.

### 2.5 Weekly batch and launch backfill (E5.1, E5.2, G1, X1)

- `explain_batch` (every 60 s): a **post-run window** is open for `explain.batch_window_h` (2) hours after a run with `kind='run'`, `status='ok'` and `run_trigger` in (schedule, manual, topoff) finishes. While it's open, it queues (1) that run's added picks (`recommendation` rows) without a current explanation, then (2) every other live pick without a current or with an outdated one, newest first (E5.1's "retried at the next run"). Per pick and window: at most 2 units (`no_answer` retried after 10 min; `withheld` not retried until the next window or a click). Bounded by the daily limit.
- **Launch backfill (E5.2, owner):** right after the deploy, the main session presses "Write missing explanations now" on `/explanations` (§5 step 8). It queues every live pick without a current explanation as `origin='backfill'` (about 39; well inside 100). It runs in the worker like any other job and may wake the desktop.
- **Run report (G1, E5.1):** the console can't write into the engine's report (that's finished before the batch starts), so the count goes to `run_followup (run_id, kind='explain')`: "7 of 7 written" / "5 of 7 written; 2 not: model didn't answer (1), withheld by the checks (1)". It's shown on `/runs/<id>` beside the digest line and on `/explanations`. Reading of the spec: "run report" = the run page.
- **T9 decisions (review):** a live run with a NULL trigger (its lineage write failed) opens a window too. A pick settled in a window isn't re-checked in it (a facts change mid-window is picked up on opening or in the next window). A withheld pick is re-batched once in a later window; after two withheld results for the same facts it waits for a click. A click in the window counts as that pick's unit. The window run's retries go ahead of older picks. Picks the daily limit kept out read "daily limit reached". A follow-up still "writing" keeps being updated after its window closes; a run with no added picks has no line. Health: `explain_batch` by age (30 min; it never calls the model, so a lasting failure is ours) and `explain_work` by 3 failed passes in a row (it raises only after failures on our side); a model being down is still never a health condition (G2).
- **G1 by construction:** a separate process. It reads `run`, `recommendation`, `candidate` etc. only, writes only v6 tables, `kv` and `run_followup`, and never holds a transaction across a call. No `/healthz` condition for the model being down (normal, G2); the two explainer conditions are about our side (see the T9 decisions above).

### 2.6 The why page (E1, E3, E4.1, E8; htmx under the CSP)

Order on the page: title line, **Previous / Next** (E8.1: same run, the picks list's order: live = `rec.lane, rec.score DESC, rec.id`; not live = `c.lane, c.pick_rank, c.tmdb_id`, from one shared constant; "Movies · run 12 · 3 of 7"), **From TMDB** (E1.1-E1.3), **About the film** (E1.4), **Why it was picked** + **Based on** (E3.2), the template reason labelled "What viewers see" (E3.3), then everything shown today, unchanged.

- **Instant (E4.1, X3):** the page renders only from `explain()`, cached TMDB rows and the stored explanation row. Stored, current text is rendered server-side in the first response.
- **Fill-in:** when nothing is current, the area renders a fragment with `hx-post=".../explanation/write" hx-trigger="load"`. While the job is queued or running, the fragment polls `GET .../explanation` with `hx-trigger="load delay:3s" hx-swap="outerHTML"` until done, failed or 75 s have passed. Leaving the page stops polling; the job finishes in the background, and only checked text is stored (E4.4). Next/Previous are plain links (E8.2).
- **CSP (unchanged: `default-src 'self'`):** `/static/vendor/htmx.min.js` loaded from self on the why and explanations pages. `<meta name="htmx-config" content='{"includeIndicatorStyles":false,"allowEval":false,"allowScriptTags":false}'>`. Verified in the vendored 2.0.4: it reads that meta tag, and its default indicator CSS is an inline `<style>` the CSP would block. `hx-headers` on `<body>` is plain JSON, so no eval is needed. No inline scripts or styles. CSRF: htmx POSTs carry `X-CSRF-Token` from `base.html`'s `hx-headers`. GETs stay side-effect free apart from `first_shown_at` (best-effort `write_now`, 1 s busy).
- Routes, for live picks (`/picks/{rec_id}/explanation…`) and for dry-run/preview picks (`/runs/{run}/why/{mt}/{tmdb}/explanation…`): `GET` (fragment state), `POST …/write` (on load), `POST …/again` (Try again: a rewrite when the shown row is current, else a fresh unit that bypasses the 10-minute hold; added in T10), `POST …/rewrite`, `POST /explanations/{id}/flag`, `POST /explanations/about` (switch), `POST /explanations/write-missing` (backfill). `test_only_allowed_post_routes` (M1.10) is updated to this list.

### 2.7 Owner controls and rates (E6, X2, X2b, X5)

- **Flag as wrong** per part, optional note (≤ 500 chars, one line), stored as `explanation_flag` against the explanation row. A flagged part stays visible, marked "Flagged by you", until a rewrite adds a newer row.
- **Rewrite**: queues a `rewrite` unit (limit applies). The old row stays for the rates.
- `/explanations` (nav link): today's units out of 100; per live run the follow-up line; X1 (share of each live run's picks with a why part within 2 h); X2 = withheld units and flagged why parts / why parts shown; X2b = flagged About parts / About parts shown ("above 1 in 5: consider turning About off"); the About switch; "Write missing explanations now" with the count it would queue.
- E6.3: these routes write only v6 tables and `kv.explain_about`. A test diffs every other table before and after.

### 2.8 Config, secrets, interfaces

```yaml
llm:
  model: home-ai              # engine nominations (T12); prod sets this in nuc8-2 config.yaml
explain:
  enabled: false              # master switch (no LLM calls when false; stored text still shows)
  model: home-ai
  timeout_s: 60
  batch_timeout_s: 180
  batch_window_h: 2
  daily_limit: 100            # validated 1..100 (E7.1)
```
The engine ignores `explain:` (pydantic default `extra='ignore'`). Secret: one key. `RECOMMENDER_LITELLM_API_KEY` (nuc8-1 `.env`, already there and in `.env.orig`) is mapped to `LITELLM_API_KEY` in **both** services. The console reads it through `ConsoleSecrets.litellm_api_key`. It's never in the repo, a log, an exception or a page. `ConsoleSecrets`' docstring changes to "No Radarr or Sonarr keys, so it can't add titles; the shared LiteLLM key, used only for explanations". No new Python dependencies.

### 2.9 Engine nominations via `home-ai` (T12; owner's choice)

- **Prod switch:** nuc8-2 `config.yaml` gains `llm: {model: home-ai}`, after the owner has widened the key. The engine reads config only at startup (`cmd_serve` → `_setup` → `load_config` once; verified), so it needs `docker service update --force media_plex-recommender` (same image), never around Monday 10:00. No engine image deploy is needed now. The code default changes in T12 so dev and future images agree; it ships with the next engine image.
- **What changes:** nominations try Qwen first. When the desktop is asleep at 10:00, LiteLLM wakes it and its routing answers from the cloud fallback at once, instead of today's fail → 180 s → retry on the woken desktop. Weekly LLM picks may therefore come from different models. T12 records the answering model in the lane's `llm` stats (run summary and `run_input`) so the owner can tell which weeks were cloud-written. The nomination prompt has titles and aggregates, no usernames. It may now reach Anthropic or Google (owner's choice; the design risk table's "local model only" is superseded, T14).
- **Hashes and caches:** `config_hash` changes for every run after the switch (the `llm` section is in `ENGINE_SECTIONS`), which is correct: the effective config changed. The LLM answer cache key is `llm:` + sha256(model + prompt), so the first run after the switch asks afresh.
- **Replay, backfill, preview are unaffected:** replay uses each run's stored config and its recorded suggestions from `run_input` (no LLM calls). Backfilled runs 1 and 3 are done. Previews hold the latest live run's suggestions.

## 3. Spec traceability

| AC | Tasks | Tests (minimum; the tester adds more) |
|---|---|---|
| G1 run never affected | T8, T9, T12 | `test_db.py::test_old_engine_v4_code_runs_on_v6`; `test_explain_batch.py::test_batch_writes_only_v6_kv_followup`, `::test_model_down_run_rows_untouched`; `test_llm.py::test_home_ai_fallback_answer_used_like_local` |
| G2 desktop asleep → page complete | T3, T10 | `test_web_explain.py::test_why_page_complete_with_model_down`, `test_web_perf.py::test_why_page_under_2s_with_explainer` |
| E1.1-E1.3 From TMDB | T3 | `test_web_picks.py::test_what_it_is_from_cache_no_network`, `::test_overview_verbatim`, `::test_no_overview_message_page_unaffected` |
| E1.4 About, labelled | T7, T10 | `test_web_explain.py::test_about_label_text` |
| E1.5 About stays about the film | T6 | `test_explain_check.py::test_about_names_viewer_withheld`, `::test_about_engine_words_withheld` |
| E1.6 unknown film | T6, T7 | `::test_about_unknown_film_fixed_sentence`, `::test_about_wrong_year_withheld`; `test_explain_client.py::test_about_prompt_has_no_overview_facts_or_names` |
| E1.7 stored together, same controls | T1, T8, T11 | `test_explain_service.py::test_about_and_why_one_row`; `test_web_explain.py::test_flag_about_part` |
| E1.8 About switch (on at launch) | T8, T11 | `test_explain_service.py::test_about_on_by_default`, `::test_about_off_not_generated_not_shown`; `test_web_explain.py::test_about_switch_kv_roundtrip` |
| E2.1 inputs only | T2, T5 | `test_explain_facts.py::test_payload_allowlist_no_feedback_ids_notes`, `::test_llm_note_from_run_input`, `test_explain.py::test_rules_effects_without_notes`; `test_explain_client.py::test_request_body_has_no_feedback_or_ids` |
| E2.2 coverage and order | T6 | `test_explain_check.py::test_fields_joined_in_order`, `::test_no_seed_fixed_sentence` |
| E2.3 non-lineage cases named | T5, T6 | `::test_good_outputs_pass[new_release, diversity, llm, discover, trending, anticipated, pin, multi_source]`, `::test_claim_without_fact_withheld[...]` |
| E2.4 honest verbs | T6 | `::test_viewer_name_in_free_text_withheld`, `::test_finished_token_only_for_finishers`, `::test_engaged_never_watched`, `::test_sentiment_words_withheld` |
| E2.5 similarity ≤ evidence | T5, T6 | `::test_similarity_without_shared_genres_withheld`, `::test_tmdb_link_wording` |
| E2.6 plain words | T2, T6 | `test_explain.py::test_feature_words_cover_every_weight_key`; `test_explain_check.py::test_raw_keys_withheld` |
| E2.7 consistent with table | T5, T6 | `::test_main_reason_not_top_factor_withheld` |
| E2.8 automatic checks | T6, T8, T10 | the `test_explain_check.py` corpus; `test_explain_service.py::test_withheld_not_stored_as_ok_and_counted`; `test_web_explain.py::test_withheld_message` |
| E2.9 length, shape, 3 names | T6 | `::test_shape_length_newline_bullets`, `::test_three_names_then_others` |
| E2.10 older picks | T5, T6 | `test_explain_facts.py::test_partial_lineage_gaps_carried`; `test_explain_check.py::test_gap_wording_from_facts` |
| E3.1 label | T7, T10 | `test_explain_client.py::test_model_label_mapping`; `test_web_explain.py::test_labels_model_date_basis` |
| E3.2 Based on | T5, T10 | `test_web_explain.py::test_based_on_list` |
| E3.3 template reason shown | T10 | `test_web_explain.py::test_template_reason_still_shown` |
| E4.1 instant | T3, T10 | `test_web_perf.py::test_why_page_under_2s_with_explainer` (synthetic year, model hung) |
| E4.2 writing, then shown and stored | T8, T10 | `test_web_explain.py::test_writing_then_filled_via_poll` |
| E4.3 60 s, Try again | T7, T10 | `test_explain_client.py::test_timeout_is_no_answer`; `test_web_explain.py::test_unavailable_offers_try_again` |
| E4.4 no half text | T8 | `test_explain_service.py::test_timeout_midway_nothing_stored` |
| E4.5 (revised: a click may wake; on demand always allowed) | T8, T10 | `test_explain_service.py::test_click_queues_without_any_desktop_check`; `test_web_explain.py::test_dry_run_pick_on_demand` |
| E5.1 after each live run | T9 | `test_explain_batch.py::test_window_after_schedule_manual_topoff`, `::test_followup_counts` |
| E5.2 backfill right after deploy | T9, T11, T13 | `::test_write_missing_queues_all_live_picks_once_within_limit`; deploy step 8 |
| E5.3 on demand (dry/preview/missing) | T8, T10 | `test_web_explain.py::test_dry_run_pick_on_demand` |
| E5.4 written once, kept | T1, T8 | `test_explain_service.py::test_reused_across_restart` |
| E5.5 facts changed | T5, T8, T10 | `test_explain_facts.py::test_hash_changes_with_rule_effects_not_feedback_or_tmdb_text`; `test_web_explain.py::test_stale_label_and_requeue` |
| E6.1 flag | T1, T11 | `test_web_explain.py::test_flag_part_with_note_stored`, `::test_flagged_mark_until_rewrite` |
| E6.2 rewrite | T8, T11 | `::test_rewrite_limited` |
| E6.3 nothing else changes | T11 | `::test_controls_change_no_other_table` |
| E7.1 100/day | T1, T8 | `test_explain_store.py::test_claim_limit_atomic`; `test_explain_service.py::test_limit_chicago_day_then_facts` |
| E7.2 (revised: shared key, home-ai) | T7, T12, T13 | `test_explain_client.py::test_request_model_home_ai_json_mode_not_streaming`, `::test_key_never_logged_or_in_exceptions`; deploy step 1 (`/key/info`) |
| E7.3 sizing | §2.4, §2.5 | n/a |
| E8.1 Previous/Next | T4 | `test_web_picks.py::test_prev_next_matches_picks_list_order_live`, `::test_prev_next_not_live`, `::test_ends_have_one_link` |
| E8.2 next doesn't wait | T4, T10 | `test_web_explain.py::test_page_renders_while_job_running` |
| X1 | T9, T11 | `test_web_explain.py::test_rates_x1_x2_x2b` |
| X2, X2b | T6, T11 | same |
| X3 | T10 | perf test above |
| X4 | T9, T12 | G1 tests |
| X5 | T8, T11 | limit tests |
| X6 | owner, 4 weeks after launch | n/a |
| §5 names to the model, never feedback/ids/notes | T5, T7 | `test_explain_facts.py::test_payload_allowlist_no_feedback_ids_notes`, `test_explain_client.py::test_request_body_has_no_feedback_or_ids` |

## 4. Test strategy

**Offline unit tests (`uv run pytest -q`; 1,262 pass today outside the in-progress `test_web_rules.py`):**
- **LiteLLM:** `httpx.MockTransport` injected into `explainer.client.LiteLlm` (the engine's `llm.py` calls `httpx.post` directly, so the explainer has its own client; T12's engine test monkeypatches `httpx.post` as the existing tests do). Canned responses for Qwen-labelled, Haiku-labelled and unlabelled answers, a timeout, 401, 429, a budget-exceeded 400, invalid JSON. Tests assert the request body (model `home-ai`, no `stream`, JSON mode, no feedback or ids) and count requests.
- **Grounding corpus:** `tests/fixtures/explainer/` holds synthetic facts (invented names: lineage with finishers and engagers, no-seed picks for every source, partial lineage, a pin) and good and adversarial model outputs, each with its expected verdict and codes. The checker must pass every good one and withhold every bad one. A test asserts the corpus covers every check code.
- **Time:** `now` injected. The day boundary is tested in America/Chicago across a DST date.
- **Concurrency:** a second connection holding the write lock during `save_explanation` (30 s busy, then `not_saved` and logged, never a half row); a claim race (two threads, limit 1 → one unit).
- **Perf and memory:** `test_web_perf.py` synthetic year with the explainer wired and a hung transport (page < 2 s). T10 records peak RSS over 20 mocked generations (target: +15 MB at most).
- **Engine (T12):** golden and replay tests unchanged (they pass suggestions in, and `test_archive.py` derives the cache key from `cfg.llm.model`); new tests for the default model and the recorded answering model.

**Live, read-only (done for this plan):** LiteLLM `/health/readiness`, `/key/info`, `/v1/models` with the dev key; nuc8-2 config grep, `free`, `docker stats`; TCP connect to the desktop port from nuc8-2 and the console container. **Not done (POSTs):** a real `home-ai` completion. That's §5 steps 6-7.

## 5. Deployment and ops (start-up style)

| Item | Plan |
|---|---|
| Where | Console service: new image `<sha>`. Engine service: same image, config change + restart (§2.9) |
| Memory | Console limit 384 MB; 92 MB in use; explainer about +10 MB; no limit change |
| Secrets (names only) | No new secret. `RECOMMENDER_LITELLM_API_KEY` (nuc8-1 `.env`, already in `.env.orig` and 1Password) is now also mapped into the console as `LITELLM_API_KEY`. LiteLLM virtual key `plex-recommender`: models widened by the owner to include `home-ai`, budget raised |
| Exposure | Unchanged: LAN/tailnet via NPM host 71, CSRF, Host allowlist. New outbound: console → LiteLLM (`192.168.0.196:30528`) |
| Monitoring | No new Kuma monitor or `/healthz` condition. `/explanations` and the run page show the batch outcome; the engine's run report shows the answering model per lane (T12) |
| Backups | `engine.db.pre-v5`/`pre-v6` copies are written by the migration, plus the `.backup` in step 4 |
| Kill switch | `explain.enabled: false` + console restart (stored text still shows; no calls). Engine: set `llm: {model: qwen3.6-35b-a3b}` in `config.yaml` and restart (once an image with T12 runs, its default is `home-ai`, so removing the line no longer reverts, T12 review). Rollback: redeploy the previous console tag (v6 tables are additive) |
| Privacy note | When `home-ai` falls back, the explainer's facts (viewer names included) and the engine's nomination prompt (no usernames) go to Anthropic (Haiku) and, if Haiku fails, Google (Gemini 3.6 Flash). Accepted by the owner (Q1, Q2, 2026-12-01) |

**Deploy checklist.** The owner's go-ahead was given 2026-12-01 ("go ahead once ready", relayed by the coordinator) for when T1-T12 are PASS. The main session still avoids Monday ~10:00 and asks again only if something below fails.
1. **Owner, in LiteLLM:** widen virtual key `plex-recommender` to models `qwen3.6-35b-a3b` + `home-ai` (if step 7 shows LiteLLM refusing its own fallback for this key, also allow `claude-haiku-5-5` and `gemini-3.6-flash` on the key: a permission LiteLLM's routing needs, never a model our code names; R3). Raise its budget: the owner picks the amount. For sizing: real use is well under $1/month even all-cloud, and the explainer's daily limit caps a runaway at about $0.70/day. **Check:** `GET /key/info` shows `home-ai` in `models` and the new budget. **This must happen before steps 3 and 5,** or the engine's next run and every explanation get a 401.
2. **`media.yaml` (console service):** add `LITELLM_API_KEY=${RECOMMENDER_LITELLM_API_KEY}`. Change the comment "No Radarr/Sonarr/LiteLLM keys" to "No Radarr/Sonarr keys; shares the engine's LiteLLM key (explanations)". Update the `.env.orig` comment on that key ("local Qwen only" → "home-ai and local Qwen; engine + console").
3. **nuc8-2 `config.yaml`:** `llm: {model: home-ai}` (engine), and `explain:` with `enabled: true`.
4. **Backup:** `sqlite3 /servarrData/plex-recommender/engine.db ".backup ~/backups/engine-backup-<date>-pre-explainer.db"` on nuc8-2.
5. **Console:** build `plex-recommender:<sha>` on nuc8-2 (no `:latest` retag), update the console service's image. **Engine:** `docker service update --force media_plex-recommender` (same image) so it rereads `config.yaml`. Checks: console `/healthz` 200; `PRAGMA user_version` = 6; the engine's log shows the next Monday slot; the engine image is unchanged.
6. **Smoke:** open a live pick. TMDB + facts appear at once, and the explanation fills in with a model label (R4).
7. **Fallback check (engine and explainer both rely on it now):** with the owner's help, Hold on the desktop, press Rewrite on one pick (still a `home-ai` request), and expect a cloud-labelled answer from LiteLLM's routing (R3, R5, R6). (The display fallback for an unreachable LiteLLM is covered by unit tests; nobody stops LiteLLM to check it.) Then Resume.
8. **Backfill (owner: "go ahead and run the 39"):** press "Write missing explanations now" on `/explanations` (it shows about 39). May wake the desktop. Done when `/explanations` shows them written, or the reason for each one that isn't.
9. **Next Monday:** the run report shows LLM suggestions resolved per lane and the answering model. `/runs/<id>` shows "N of N written" within 2 h.
10. **Docs and log:** smarthomeserver `ops-log.md`; `services.md` (console: LiteLLM key, explain); `media.md` (the "LLM: local Qwen via LiteLLM key plex-recommender (local model only)" line → `home-ai` with cloud fallback); `recommendation-engine-design.md` risk rows "Desktop asleep/gaming" and "Friends' viewing data leaving the house"; local-ai README (the key's users).

## 6. Risks and unknowns

| # | Risk or unknown | Status | Mitigation |
|---|---|---|---|
| R1 | A `home-ai` call wakes the desktop | **Verified**; **accepted by the owner** 2026-12-01 | n/a |
| R2 | The engine's key can't call `home-ai` today | **Verified** (`/key/info`: `['qwen3.6-35b-a3b']`) | §5 step 1 before steps 3 and 5 |
| R3 | A key whose models include `home-ai` but not the fallback models may be refused the fallback | Unverified (LiteLLM 1.111.0) | Step 7. If refused, allow the group's two fallback models on the key so LiteLLM's routing may use them (our code still names only `home-ai`) |
| R4 | What `model` LiteLLM reports for a fallback answer, non-streaming | Unverified | The label falls back to "provider chosen by LiteLLM"; T12's stats record whatever is reported |
| R5 | `chat_template_kwargs` / `response_format` on the Haiku fallback. **Now affects the engine's nominations too** | Unverified (`drop_params: true` is set) | Step 7. If it breaks, drop `chat_template_kwargs` from both request bodies (Qwen then thinks: slower, same output shape) |
| R6 | On Hold, llama-swap refuses and LiteLLM falls back | Documented (README), untested for chat | Step 7 |
| R7 | Nominations from Haiku: 30 suggestions + thinking within `max_tokens: 4000` may truncate → invalid JSON | Unverified | The engine's existing single retry, to `home-ai` again after 180 s (by then LiteLLM usually routes to the woken desktop); no other model is tried by our code. T12 records the answering model; the owner watches the first two Monday reports |
| R8 | The local model doesn't follow the token format well → many withholds → X1 below 95% | Unverified | Two examples in the prompt, one corrective retry, the withheld rate on `/explanations` in week 1; prompt changes bump `PROMPT_VERSION` |
| R9 | False withholds: a viewer whose friendly name is a common word; strict title heuristic | Expected, in the safe direction | Case-sensitive, word-bounded; counted with codes |
| R10 | Weekly LLM picks now come from different models in different weeks, which muddies the March Steven Lu comparison of sources | Owner's choice | T12 records the answering model per lane per run |
| R11 | Prompt injection through TMDB overviews or the LLM note | Design | The why part's checks apply whatever the text says; the About part is labelled unchecked and can't name viewers or the engine |
| R12 | T33 is in progress in the working tree on `explain.py`, `base.html`, `web.py`, `main.py` | **Verified** (`git status`) | Start T1 after T33 is committed |
| R13 | Schema number collides with console-feedback T35 ("v6") | Design | First to land takes v6 (§2.2) |
| R14 | Memory | **Measured** 92/384 MB | T10 measures |
| R15 | The model names a friend wrongly (the worst failure) | Design: names only via tokens | `viewer_free` + token rendering from `seed_user`; corpus tests |
| R16 | Engine restart lands on a Monday slot | Procedure | Step 5 outside Monday ~10:00; D4 catch-up covers a miss within 12 h |
| R17 | **Shared key, shared budget:** explanations spend from the engine's budget. If it runs out, LiteLLM refuses every call on the key, local Qwen included, and the Monday nominations are lost for that week | Owner's choice (one key) | Daily limit 100 (worst case about $0.70/day at full cloud rates); the owner sizes the budget; `/explanations` shows today's units; a budget error is logged as `no_answer:budget` |

## 7. Decisions (decided by the owner, 2026-12-01)

The owner's words, relayed by the coordinator: "It's fine for the system to wake my computer. That's my current setup. And it's probably better for both the engine and the explainer to use the same home-ai group with a larger monthly budget. Whatever doesn't get caught by my local model will go to the cloud. Once ready go ahead and run the 39 explanations for existing picks."

| # | Question | Decided | What it means for the plan |
|---|---|---|---|
| 1 | Clicks and the desktop (E4.5) | **A `home-ai` call may wake the desktop; on-demand writing on a click is always allowed** | No TCP awake check, no `explain.on_demand` switch (§2.4); spec edits in §8 |
| 2 | Model access (E7.2) | **One key for engine and console:** `plex-recommender` widened to `home-ai` with a larger monthly budget; the console gets `RECOMMENDER_LITELLM_API_KEY`; the engine's nominations move to `home-ai` | T12, §2.9, §5 steps 1-3, R5, R7, R10, R17 |
| 3 | Launch backfill (E5.2) | **Right after the deploy** (it may wake the desktop) | §2.5, §5 step 8 |
| 4 | About the film | **On at launch** | `kv.explain_about` defaults to on |
| 5 | Model fallback (clarified: "The home-ai group already falls back onto a cloud model. So no need to fall back on your own.") | **Only `home-ai` in our code;** no second model, chain or cross-model retry. A failed call shows the facts and Try again (display fallback) | §0, §1, §2.4; T7, T8, T12 tests assert every request names `home-ai` |
| 6 | Prose and comparisons (2026-12-03, after the backfill: "right now the explanations are very clinical and objective. I was hoping that they would be more qualitative and prose like. The explainer part is good, but drawing direct comparisons to the lineage would be useful as well") | **Widen the About part** (option chosen over a separate part, loosening the why part, or wording only): About becomes a short prose paragraph that describes the film and compares it with its two heaviest seed titles; the why part stays grounded | T15. About now gets the TMDB overview and genres of the pick and those seeds (a trial without them got directors, creators and 2026 titles wrong) and names no real person; About's label says it's the model's description and comparison, unchecked |

No decisions are open.

## 8. Spec changes for the main session (product spec, `spec.md`)

The decisions above change these lines. The main session (or the product agent) edits spec.md so it doesn't contradict the approved plan:
- **E4.5:** replace with "A click may wake the desktop (owner decision 2026-12-01). Opening a pick, Rewrite and Try again always write on demand." Retitle E4 to "Never waiting".
- **§2 Users, "never want":** drop "his desktop woken or his gaming session interrupted by a console click".
- **P7, E5.1, E5.3, E6.2:** drop "within the no-wake rule (E4.5)" / "if E4.5 allows" / "within E4.5".
- **E5.2:** "written right after the deploy (owner decision 2026-12-01)".
- **E7.2:** "One LiteLLM virtual key (`plex-recommender`) for the engine and the console, widened to `home-ai` with a larger monthly budget. The engine's nominations also move to `home-ai`, so they may fall back to the cloud (owner decision 2026-12-01)."
- **§5 Privacy:** the engine's nomination prompt (no usernames) may now reach a cloud model; the design's "local model only" for nominations is superseded.
- **§6:** Q3's answer replaced as above; the Q6 reading confirmed (About on at launch).
- **Decided by the owner 2026-12-02 (option A, as built in T10): E2.2 order and E2.9 length.** Viewers are code's sentences, appended after the model's text (§2.3.4), which makes naming a friend against the wrong title impossible by construction. So "who finished them" (E2.2 b) now comes after (c) selection and (d) gaps, and the ~120-word limit (E2.9) covers the model's paragraph, with up to ~6 short viewer sentences (~50 words) on top. Options: **(A, recommended; built in T10)** T10 shows the viewer sentences as a separate line under the paragraph, headed "From the viewing records" (it holds "finished" and "started or requested" sentences, so the heading claims neither, E2.4), and E2.2/E2.9 are reworded to match at T14; (B) count the viewer sentences in the limit (shorter model text); (C) go back to model-written viewer clauses (reopens the E2.4 risk). **Owner: option A** ("Your recommendation is fine"). T14 rewords E2.2 ("who finished them" is a separate line after the paragraph, in code's words) and E2.9 (the ~120-word limit is the model's paragraph).
