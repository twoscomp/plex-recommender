# Review checklist

Bug classes that reached review in console-feedback T1–T6. The main session checks a diff against
this list **before** the done gate, and the reviewer uses it as a floor, not a ceiling. Add a line
when a new class of bug gets past the first review.

## Data and SQLite
- [ ] NULLs: a composite `PRIMARY KEY` or `UNIQUE` accepts NULLs (they're distinct). Key columns `NOT NULL`; nullable parts of a uniqueness rule need an expression index (`IFNULL(x, 0)`).
- [ ] `INTEGER PRIMARY KEY` is a rowid alias: a NULL insert invents an id, even with `NOT NULL`. Use `INT NOT NULL PRIMARY KEY` when the id comes from outside.
- [ ] A single-column `TEXT` (any non-INTEGER) `PRIMARY KEY` also accepts NULLs (an SQLite legacy quirk): declare it `NOT NULL`.
- [ ] `INSERT OR IGNORE` also swallows NOT NULL/CHECK violations. Use `ON CONFLICT (cols) DO NOTHING`.
- [ ] A migration that's deployed is frozen. Status columns: free TEXT, values in comments (widening a CHECK means a table rebuild).
- [ ] Never `ADD COLUMN` to `id_map`, `http_cache` or `snapshot`: old and current code insert into them positionally. Avoid SQL keywords as column names (`trigger` only works through a parser fallback).
- [ ] Old-engine compatibility: today's engine image (db.py at accc5a7) must still run on the new schema.

## Transactions
- [ ] `DB(path)` migrates (and writes a pre-v copy) on open. A read-only or `--dry-run` command, or one pointed at prod before its deploy, opens the file `mode=ro` or refuses an older schema; it never creates a missing file. Lesson (T16). and the shared DB
- [ ] Every console write goes through `FeedbackStore.write_now` / `save_or_queue`. Any other write (`DB.put_id`, `cache_put`, raw `execute`) opens an implicit transaction: on a busy timeout it's left open and breaks the thread's later writes. Best-effort writes roll back on failure.
- [ ] Network calls happen outside transactions; one short transaction after.
- [ ] The old engine can hold the write lock for its whole Monday lifecycle loop: what does this code do after a 30 s busy timeout?
- [ ] `save_or_queue` only for idempotent viewer input nothing reads back immediately. State that's read back or acted on (claims, digest rows, cursors, opt-outs) is `write_now`.
- [ ] The console never writes engine cache rows (`http_cache`, `id_map`): `ConsoleCacheView`, `console:` keys.

## Failing safe
- [ ] Unclear identity, kids or eligibility → don't link, don't DM, flag for the owner. Missing data must fail closed (no kids list loaded → record nothing).
- [ ] A guard against bad input must not wedge forever on legitimate input (mass-unlink held for 24 h, not refused forever) or block unrelated progress.
- [ ] One bad item must not stall everything (skip and count) — but a systematic failure must stall, not discard.

## Errors and visibility
- [ ] Lifecycle edits (expiry, closing, status redraws) keep the viewer's way out: a Stop must stay reversible by the viewer after the message closes.
- [ ] Classify errors: transient (status None, 429, 5xx, **401/403/407 credentials**, DB busy) stop and retry; only row-specific data errors (400/404/410/422, KeyError/TypeError/ValueError) skip.
- [ ] Every lasting failure is visible: `/healthz` 503 for as long as it lasts and clears by itself (one Kuma alert per outage). Loops whose silence matters are in `LOOP_MAX_AGE`.
- [ ] Nothing is lost silently: a dropped write/event/answer is logged and counted, and pending work is logged before shutdown.
- [ ] Viewer-facing handlers always answer (3 s rule), privately, even when they fail.

## Secrets and privacy
- [ ] Exception text and logs: no response bodies from endpoints that can hold secrets (Seerr notifications), no API keys (Tautulli/TMDB keys are query params), no tokens, no Discord/Plex user IDs. Re-raise status-only with `from None` (the chained original is printed in tracebacks).
- [ ] `/healthz` and flags are LAN-readable: counts and names only.
- [ ] Log labels carry kinds and prompt/digest ids, never user IDs.

- [ ] A retry-next-run path has an end: classify the error (gone/refused = terminal with a recorded reason; transient = retry), and a repeated failure doesn't write the same event every pass. Lesson (T16b): a deleted series would have been retried and logged weekly for two years.
- [ ] Every explicit `commit()` sequence of two statements uses `with conn:` (commit or roll back), so a failure never leaves the write lock held.

- [ ] A claim about a named person (watched, finished, answered) is backed by data that proves *that* fact for *that* title, not by a per-person attribute that happens to correlate. Lesson (T18): a Plex id is per person, so request-only viewers were still named as having "watched".
- [ ] Text that's escaped for Discord is budgeted by its escaped length (escaping can double it), and user text is collapsed to one line before any line or length limit is checked. Lesson (T18).

- [ ] Idempotency windows (nonces, dedup keys) are measured from when the thing was *created*, never from the latest retry; a retry must not move the window. A search for "did it happen?" reads everything since the first attempt (no small `limit` on a busy channel). Lesson (T19).
- [ ] An error code is classified by context: Discord's NotFound means "deleted" only for a repeat of an earlier send, and a missing channel is a fixable refusal (alert, retry), never a silent terminal state. Lesson (T19).

- [ ] A loop that catches per-item errors still makes a *lasting* failure visible (a sticky or a health condition with an age), gives it an end (terminal reason recorded once), and isolates items (one bad item never stalls the rest). Lesson (T20): Discord edit refusals were swallowed forever with /healthz green.
- [ ] "Open/closed" checks that guard a write are repeated inside the write's transaction, including for writes replayed from a retry queue. Lesson (T20).

- [ ] A follow/observe window is derived from when the upstream state can actually change (e.g. the engine's grace period plus its weekly cadence), not a round number; "never broken" promises are checked with no time limit; and a safety hold against bulk changes has a time bound. Lesson (T21).

- [ ] Console pages: every numeric input (path ids, page numbers) is bounded to SQLite's range (422, never a 500); a paged ORDER BY ends on a unique key; a page showing a structured result renders every field (checked on the HTML, not on the dict the page was built from). Lesson (T23).

- [ ] People are keyed by a stable id (Plex user id), never by a display name: names differ between sources (Tautulli, Seerr) and collide between people; ids never reach unauthenticated output. Aggregations keep every row (no `setdefault` dropping the second answer). Lesson (T24).

- [ ] A comparison against a baseline uses the same population and the same rule as the baseline (movies vs movies, the same finish rule); a page never states behaviour the engine doesn't have yet. Lesson (T25).
- [ ] Once a schema version is deployed, changes go in a new version; never edit a deployed one (v4 freezes at the T17 deploy). Lesson (T17 runbook).

- [ ] An owner action that undoes a viewer's safety signal ("Not me", Stop) restores the safeguard that came with it (re-introduction, the Not me button) for the same pair too, and a UI never offers a one-click action that looks like a no-op. Lesson (T26).
- [ ] Counts match the code's own definitions elsewhere (delivered = `sent_at` recorded, as in dm.py); a status that changes later (sending → expired) never moves a shown week's number into a different bucket. Lesson (T26).

- [ ] Two code paths that identify the same thing (a kids title for DMs and for seeds; a play and a library item) resolve it the same way, through one function; a cache key built from an optional field is never written when the field is empty. Lesson (T29).

- [ ] An override applied in order (pins, rules) is checked for order dependence: protect everything the override covers, not only what this step applied; a dry "probe" step never mutates shared objects before the outcome is decided. Every new value of an enumerated field (a source, an outcome) is added to every map that renders it, with a safe fallback. Lesson (T30).

- [ ] A shortcut that decides "nothing happened" reads complete data, never a display-capped list; a failure on our side (an outage) never consumes the owner's one-shot intent (a pin). A counterfactual is trusted only after the same machinery reproduces the real result. Lesson (T31).

- [ ] A list cut to N for display sorts the most relevant first (what a change removed), and counts what it drops; a best-effort save in the console goes through `write_now` with short waits, returns the result unsaved on busy, and tells busy apart from a bug (`is_busy`, traceback logged). Lesson (T32).

- [ ] An interactive route (someone waiting on the page) uses a client with no retries and a short timeout, never a background loop's retrying client; form input is shape-checked before any outbound request is made from it. Lesson (T33).

- [ ] A label shown beside a number names the measure and is true at any value (never a claim); per-item pages show only what concerns that item; a "none" message is derived from data recorded for every run kind (previews write no run_rule). Lesson (pick-explainer T2).

- [ ] Model-written text built from code tokens (pick-explainer): a token whose text only reads right in one position ("is trending this week" after the pick) is checked for that position, not just documented; normalising the model's text (e.g. typed words taken back as tokens) is re-checked against every positional and sentence-level check (T15).

- [ ] An automatic action on a title (retire, swap, fail) first checks the states that look like "nothing happened" but aren't: in progress (queue, a recent grab), just released, an outage of that one service (judge per service, never run-wide), and the owner's own choices (pins). Lesson (usage tuning 2).

## Concurrency and time
- [ ] Check-then-act: every eligibility input read at the start of a pass (link, opt-out, cap, kids, quiet hours) is re-checked inside the claim transaction, or right before the act. Anything slow in between (network, earlier sends) widens the window.
- [ ] Races between sequential fetches (rows written in between), between threads (a refresh during a poll), and between restarts. Generation counters or re-check windows; idempotent keys make re-checks harmless.
- [ ] Windows/cursors move only after success.
- [ ] A cursor on a timestamp column assumes rows commit in timestamp order. Check where the time is taken: a value captured before a busy wait or a retry queue can commit later than a newer row. Read only rows older than a settle window, and pause while writes are queued (T23).
- [ ] An upsert that sets `updated_at` unconditionally turns a no-op re-click into a "change". Keep the old time when nothing changed (`CASE WHEN old = new`) wherever `updated_at` drives a label or a cursor (T23).
- [ ] Time: `now` injected; America/Chicago wall clock for quiet hours (DST); real clock where the code uses one (cache age).
- [ ] Event loop: blocking SQLite/HTTP runs in worker threads, never in async handlers.
- [ ] A new path that skips a wait (catch-up, retry, backfill) evaluates time-relative guards at the logical time it stands in for (the slot), not at now, and a guard's skip that leaves no row can't be mistaken for "missed". Lesson (T15): a catch-up ran a slot the 4-day guard had skipped.
- [ ] Schedules: compute in local wall-clock time and convert at the end; never add days to a fixed-offset aware datetime (an hour off in the week after a DST change). Tests pin the TZ (`chicago_tz`) so they pass on a UTC host.
- [ ] A test that patches the clock or a slot still compares real ages (a slot in 2000 makes every guard vacuously true).
- [ ] Replays and backfills judge cache freshness as of the run they stand in for (`started_at`), not now and not "any age": a row past its max age then was re-fetched by the run. Lesson (T16).

## Libraries
- [ ] Third-party behaviour is checked in the installed source (`.venv/lib/python3.12/site-packages/...`), not assumed. Lesson: a closed discord.py client can't log in again.
- [ ] At least one test exercises the real library object (not only a fake) for the behaviour the code depends on.

## Tests
- [ ] Each named test in `tasks.md` exists and would fail if its criterion broke.
- [ ] Property/simulation tests assert they exercised something (non-vacuous).
- [ ] Fixtures synthetic: invented names, IDs, tokens.
- [ ] Spending caps count what may have been spent: work that times out or is swept after a crash keeps counting its reserved calls (a cancelled wait doesn't cancel a worker thread's billed call). Lesson (discord-ask T1).
- [ ] A kill switch is checked where the user is answered, not where handlers are registered: anything registered outside the process (a Discord slash command, a webhook) must still get a reply saying the feature is off. Lesson (discord-ask T2).
- [ ] A fake of an outside search API behaves like the real one (fuzzy, near misses, ignored filters), and a test of a rejection asserts the rejected item actually came back from the fake; otherwise the test passes without exercising the check. Lesson (discord-ask T3).
- [ ] A client that sends a privileged key never follows redirects (httpx re-sends a 307/308 POST with its headers to the new host), and a limit or quota parsed from an outside body fails closed on an unexpected shape. Lesson (discord-ask T4).
- [ ] A memory budget is measured with tracemalloc on what's still referenced (including caches the feature fills), not with `ru_maxrss`, which is the process peak and reads near zero inside a full test run. Lesson (discord-ask T5).
- [ ] A rule-based parser that refuses open-ended input hands it on with a hint, not a dead end: a stoplist that turns away questions also turns away real names ("There Will Be Blood"), which must still work when the fallback (the model) is down. Lesson (discord-ask T6).
- [ ] Text from a model shown to people is checked for names after normalising (NFKC, zero-width removed, whitespace collapsed) and again after markup is stripped; and a prompt that extracts an entity asks for its canonical form when the lookup after it is exact. Lesson (discord-ask T7).
- [ ] A cost meter (model calls, spend) lives outside the try block, so an error late in a request still records what was spent; and a ranked list is cut in relevance order before it's re-sorted for display. Lesson (discord-ask T8).
- [ ] `discord.utils.escape_markdown` leaves bare URLs clickable (`ignore_links`): text from outside also has every `://` broken; and a fallback line ("nothing found") is scoped to the answer kinds it describes. Lesson (discord-ask T9).
- [ ] Before telling a reviewer a fix is in, check the edit landed (an aborted edit script writes nothing). Lesson (discord-ask T9).
- [ ] A concurrency limit for an expensive dependency is held only around the calls to it, not around whole requests that may not use it; and once a user has been acknowledged, every later failure is shown in that acknowledgement. Lesson (discord-ask T10).
- [ ] An action the user confirmed is carried out on exactly what they were shown: values re-read at confirm time may only narrow it (intersect), never widen it. Lesson (discord-ask T11).
- [ ] A health condition that a success can clear holds long enough for the monitor's poll to see it (at least one heartbeat), and is cleared only by a success that proves the same thing works again; reconciling against an outside list matches on time and contents, never on the title alone. Lesson (discord-ask T12).
- [ ] A rate's numerator and denominator are stored as what the rate means (e.g. "titles the model named that matched", "answers that showed the button"), not derived from a column that also counts other things. Lesson (discord-ask T13).
- [ ] A "top N" of outside search results is ranked by the source's own relevance (e.g. TMDB popularity), not by date; a test of the ranking uses values that a plausible wrong order (oldest or newest first) would get wrong. Lesson (discord-ask T17, found live).
- [ ] A fix for text the owner saw starts from the code that produced that exact string (grep the wording), and checks for a second formatter doing the same job. Lesson ("and 1 others": two copies of the names formatter; the first fix went into the other one).
- [ ] Anything that posts and then records "posted" in the DB keeps the progress in memory too, so a busy DB never makes it post the same thing again; and every state that is later moved on (started, capped, filing…) is treated as unfinished. Lesson (discord-ask T22).
- [ ] Code that deletes messages in a configurable channel deletes only what it recognisably wrote (author and shape), and the config refuses the obvious wrong channel. Lesson (discord-ask T22).
- [ ] A bulk pre-load (e.g. one history call per new pair) that covers rows the same pass also processes one by one must exclude those rows. Otherwise a retry after a mid-pass failure finds them "already counted" and skips their per-row side effects (tv-feedback T4).
- [ ] SQLite version drift: production's SQLite (3.46.1 in the image) is older than dev's (3.54.1). Outer-query columns go only in a subquery's WHERE, never its ORDER BY, LIMIT, GROUP BY or HAVING; avoid syntax newer than 3.46. Before deploying a change that adds or alters SQL, run the suite inside the production image (tv-feedback hotfix: `/feedback` returned a 500 in production).
