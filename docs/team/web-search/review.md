# web-search: review

## Round 1 (2026-12-10, full feature review)

Real findings, all fixed with tests:
1. **Medium, privacy.** The viewer-name refusal checked the raw query, but Brave got the cleaned one. Zero-width
   spaces, markdown or full-width letters could carry a viewer's name through. Now both the raw and the cleaned
   query are checked, and Brave gets the cleaned one (`test_viewer_name_refusal_sees_what_brave_would_get`).
2. **Low.** A stored URL that `urlparse` can't read made the console /ask page return 500. The console now uses
   `web.site` (never raises), and `shape` drops such URLs.
3. **Low, key.** `BaseClient` follows redirects, and httpx keeps `X-Subscription-Token` across hosts. Brave's client
   no longer follows redirects.
4. **Low.** The daily backstop's seed can come out low (timed-out calls, a finish that lost its compare-and-set, CLI
   calls). Accepted and documented in `web.py`.

Nits taken: `web_searches` counts attempts (documented in the DDL comment). Nits left, as the spec intends: names in
TMDB's text are allowed in queries (the same rule as the paragraph guard); `my_viewing` titles are kept out of queries
by the prompt only; two simultaneous identical queries both reach Brave; `ask_web.at` is when the answer was saved.

## Live check (2026-12-10, `recommender ask` from a WIP image on nuc8-2, prod DB read-only)

- **Web used and correct:**
  - Barbie reception: RT 88%, Metacritic 80, 8 nominations, the song win.
  - Oppenheimer: Best Picture, 7 Oscars.
  - Broken Eyes: the festival premiere, the PBS broadcast, the executive producer's stance and the pushback.
  - Coraline for a 7-year-old: parental-guide sources.
  - All 8-24 s, with Brave calls at 0.7-0.9 s.
- **No web where TMDB is enough:** "what year did the matrix come out?" and "what else has greta gerwig directed?",
  4-5 s.
- **Dune vs Lynch:** grounded in critics' pieces, and much better than without the web. In 1 of 2 runs one sentence
  still said the two films cover "roughly the first half" of the book. That's the model, not the sources. Watch it
  with Wrong?.
- **Formatting:** the first Coraline run wrote a bulleted breakdown, which the cleaner flattens into run-on text. The
  prompt now asks for flowing prose explicitly; the rerun came back as prose.
- **No key:** answers still work, vaguer (no scores or awards).
