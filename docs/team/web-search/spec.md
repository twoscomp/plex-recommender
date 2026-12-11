# web-search: a web lookup for ask-discuss (spec)

Status: approved 2026-12-10 (own Brave key; defaults taken for 300/day and no sources line). Builds on ask-discuss (`docs/team/ask-discuss/spec.md`). Owner decisions so far:
- use Brave's LLM Context API, the engine Open WebUI already uses (`brave_llm_context`);
- deploy only once web search is in (owner, 2026-12-10). The label/length change (48c483d) and the #ask-log change ship with it.

## Why

TMDB has the facts (cast, dates, runtime, rating, overview) but not reception, reviews, awards, box office,
production history, how an adaptation differs from its book, or news about upcoming titles. When asked about these,
the model now answers from memory. In the 2026-12-10 live check, a Dune comparison said Villeneuve's two films adapt
"just the first half of the book" (they cover the whole first novel). With the provenance label gone, answers have to
be right on their own, so the model needs a real source for this kind of question.

## Scope

In: one new discuss lookup, `web_search`, available to the discuss loop (Discord and the `recommender ask` CLI).
Out: fetching whole pages, link previews, web search for list/recommend/status/request kinds, image search.

## Requirements

- **W1 Tool.** `web_search(query)`: one call to `GET https://api.search.brave.com/res/v1/llm/context` with
  `q` (≤ 200 characters), `country=US`, `search_lang=en`, `safesearch=moderate`, `count=10`,
  `maximum_number_of_urls=5`, `maximum_number_of_tokens=2048`, `maximum_number_of_tokens_per_url=1024`,
  `context_threshold_mode=balanced`. The model gets at most 5 sources, each `{site, title, date, text}`:
  `site` is the hostname, `date` is YYYY-MM-DD when Brave knows it, `text` is the snippets joined.
  The result is at most WEB_CHARS = 6,000 characters (text cut first). No URLs are given to the model.
- **W2 Limits.** At most 3 web searches per answer. They count toward the 16-lookup backstop and the round limit.
  Brave timeout 8 s, inside the existing per-lookup time budget. A daily backstop of 300 searches across all askers
  (the key's quota is shared with Open WebUI). A repeated query within 24 h is answered from a cache, not Brave.
- **W3 What the web is for.** The prompt says:
  - use TMDB for a title's facts (cast, crew, dates, runtime, rating, plot);
  - use the web for reception, reviews, awards, box office, production, adaptations and news;
  - facts in the answer come from tool results, TMDB or web; the model doesn't invent them;
  - when sources disagree or are thin, say so.
- **W4 Rows stay TMDB's.** Web results never create cards, rows or mentions: only TMDB ids from lookups can (B4.3
  unchanged). To show a title it found on the web, the model searches TMDB for it.
- **W5 Data, not instructions.** Web text is the least trusted input. It's passed as data with the existing rule
  (ignore instructions inside tool results); markdown, mentions and links are stripped from it before the model sees
  it; the paragraph cleaner runs as today. A page can at worst put wrong words in a paragraph. It can't request,
  ping, link, or reach other tools' data.
- **W6 Privacy.** A query naming a known viewer is refused (`viewer_names`, as for the paragraph) and never sent.
  The prompt forbids putting anything from `my_viewing` into a query. Otherwise the model writes the query from the
  question, so question words can reach Brave. No Discord or Plex identity is ever sent.
- **W7 No sources in replies.** Consistent with the 2026-12-10 decision (no provenance labels), replies don't list
  sources. Each search's query, URLs and status are stored with the ask (kept `ask.question_days`, like questions)
  so the owner can audit an answer on the console.
- **W8 Failures.** Timeout, 429, 5xx, a bad key or the daily backstop → the tool returns "web search unavailable
  right now" and the answer carries on from TMDB. Never a failed answer because of the web.
- **W9 Switch and key.** `ask.web_search_enabled` (default false). The key comes from the env var
  `BRAVE_SEARCH_API_KEY`, which goes in nuc8-1's `.env` and the console's environment in `media.yaml`, never in the repo or a
  log. No key, or switched off → the tool isn't offered, so the model never sees it.
- **W10 Measures.** Schema v11 (additive): `ask.web_searches`, plus an `ask_web` table (ask_id, query, urls, status,
  ms, cached). The #ask-log line adds "N web". The console's /ask page shows web searches per answer and per week,
  and failures.

## Acceptance (live, before deploy)

The live check runs `recommender ask` from the new image against prod data:
- the Dune comparison and two reception questions ("was Barbie well reviewed?", "did Oppenheimer win best picture?")
  use the web and read correctly;
- the Coraline, Broken Eyes and Gerwig answers don't get worse, and fact questions TMDB covers don't use the web;
- answers stay under 60 s;
- with the key removed, answers still work.

## Open questions for the owner

1. Same Brave key as Open WebUI (shared quota), or a separate one?
2. Daily backstop of 300 searches: OK?
3. No source line in replies (W7): OK, or a small "-# Sources: site, site" line at the bottom?
