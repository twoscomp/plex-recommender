# web-search: plan

Spec: `spec.md` (approved by the owner 2026-12-10, who gave the bot its own Brave key; defaults taken for the daily
backstop of 300 and no sources line).

## Pieces

1. **`clients/brave.py`, `BraveContext`.** A `BaseClient` with no retries and an 8 s timeout. It sends the key in
   the `X-Subscription-Token` header, so it's never in a URL or log. `context(q)` makes one GET to
   `/res/v1/llm/context` with W1's parameters.
2. **`ask/web.py`, `WebSearch`.** One per process, shared by answers (thread-safe):
   - a 24 h in-memory cache, keyed by the normalised query;
   - the daily count, seeded from today's `ask_web` rows the first time each day comes up;
   - result shaping: at most 5 sources `{site, title, date, text}`, with markdown, links, mentions and invisible
     characters stripped, all within WEB_CHARS = 6,000;
   - every failure is turned into an "unavailable" result.
   `search(q)` returns `(result, record)`. The record is `{query, urls, status, ms, cached}`, and `status` is one of
   `ok`, `empty`, `error`, `cached`, `limit`, `refused`. `web_from(cfg, key, db)` returns None when the switch is off
   or there's no key.
3. **`ToolBox`.**
   - Takes `web` and `names`. `specs()` returns the tool list, with `web_search` only when `web` is set; `run`
     refuses `web_search` otherwise.
   - At most MAX_WEB = 3 per answer; every call counts as a lookup.
   - A query naming a viewer (`viewer_names`, with TMDB's names allowed) is refused and never sent.
   - Web results are fitted to WEB_CHARS, not RESULT_CHARS. Web text never joins `public`, the name guard's allow
     list.
   - Its records are kept in `web`.
4. **Loop and prompt.** `loop` uses `box.specs()`. `discuss_messages(..., web=)` adds W3's rules only when the tool
   is offered. `Discussed.web` passes to `Answer.web`.
5. **Storage (v11, additive).** `ask.web_searches` and the `ask_web` table, written in `_finish`'s transaction.
   `prune` clears `query` and `urls` after `question_days`.
6. **Reporting.**
   - The #ask-log line gets ", N web".
   - The console /ask page: per row "N web" and failed searches; per week, web searches and failures.
7. **Wiring.**
   - `Ask.web_search_enabled` (false) and `Ask.web_search_per_day` (300).
   - `ConsoleSecrets.brave_search_api_key`.
   - `Deps.web`, set in the console's main and in `recommender ask`. The CLI has no cache writes; its seed reads
     the database read-only.
   - smarthomeserver: `BRAVE_SEARCH_API_KEY=${RECOMMENDER_BRAVE_API_KEY}` for the console, plus the name in
     `.env.orig`.
