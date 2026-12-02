# Review: pick-explainer T3 "From TMDB" section

**Final verdict: PASS** (one re-check; suite 1401/1401)

## First review: CHANGES REQUESTED (all fixed)
1. [major] The show branch (season count, plural) and the year were never checked on the rendered HTML. **Fixed:** TV and movie pages assert the full line ("2018 · Drama · 1 season · English").
Minors fixed: the spec's E1.3 sentence ("No TMDB description stored for this title.") instead of a promise the engine doesn't keep; `xx` = "No language"; the page tests guard every `BaseClient` request; the fresher of the engine and console cache rows wins (a tie goes to the engine's); a malformed stored body gives a message (logged), never a 500; the muted line built without stray separators.

## Re-check: PASS
Notes applied: deterministic tie-break, a log line for unreadable bodies. Left as recorded: genres via `genres_of`, the section's position until T10, year_of ignoring the release_dates list.

Tester first pass: PASS (1398), mutation check on the console-row fallback.
