# Review: discord-ask

## T1: migration v7 and the ask store

**First pass: CHANGES REQUESTED** (reviewer, Opus)
- [blocker] three `test_explain_store.py` tests still assumed v6 was the newest schema. Fixed (`len(SCHEMA)`; the additive test builds v6 from `SCHEMA[:6]`).
- [major] a question that ended `no_answer`/`failed`, or was swept as stale, released its reservation but recorded 0 model calls, although a timed-out worker can't be cancelled and its calls are billed: the daily cap that bounds the shared LiteLLM key (decision 1 = B) would never trip during a slow-model outage. Fixed: unanswered and stale questions count `MAX(calls, reserved_calls)`.
- [minor] the 10-minute window was checked before the daily limit ("try again at 14:05", then "tomorrow"), and `retry_at` was wrong when `per_10min` is lowered. Fixed.
- [minor] tasks.md T1 still described the deferred K8 table, and test names and locations differed from the task. Fixed.
- Missing tests: all added (conservative counting, both limits, lowered window, CAS on limited/capped rows, capped counts toward the person's limits, prune override).

**Re-check: PASS.** No new findings.

Carried forward:
- T10: always pass the real `model_calls` when finishing an answered model question (an answered finish without a count records 0); `save_titles` and `finish_question` in one `write_now`, so a late answer stores no title set; `is_owner` from `owner_plex_ids` and the identity row only.
- T11/T12: `finish_request` gets a state guard (`outcome IN ('filing', 'unknown')`), so a replayed write can't overwrite a reconciled outcome.

## T2: config and secrets

**First pass: CHANGES REQUESTED** (reviewer, Opus)
- [major] `ask_active` required `ask.enabled`, so with the kill switch off the handlers wouldn't exist while `/ask` stays registered in Discord: "The application did not respond" instead of A9.4's "The ask feature is off right now". Fixed: `ask_wired` = bot token + guild; `enabled`/`requests_enabled` are checked per question and per click. Plan §2.12 reworded.
- [minor] the stale-sweep comment overstated the guarantee (the sweep counts from the claim). Fixed: names the real condition; the test asserts the cap plus two 30 s DB waits stays under `STALE_S`.
- [minor] `model: ""` was accepted. Fixed (`min_length=1`).
- Tester: `ask` was missing from `lineage.NON_ENGINE_SECTIONS` (two classification tests failed). Fixed.
- Missing tests: upper bounds, odd allow-list YAML, YAML-number ids through `load_config`. Added.

**Re-check: PASS.** No new findings. README `ask:` keys and the engine-validation note are T15's.

## T3: TMDB resolution and collections

**First pass: CHANGES REQUESTED** (reviewer, Opus)
- [major] the near-miss tests couldn't fail: the fake TMDB search returned only whole-word matches, so "Paper Lantern" got no results and the resolver's exact check was never exercised (real TMDB search is fuzzy). Fixed: the fake is fuzzy and records what each search returned; the tests assert the real entry came back and was rejected.
- [minor] ±1 "unique" was judged from page 1 of a plain search. Fixed: year-filtered searches for year-1 and year+1; the no-year page-1 limit is documented.
- [minor] any 4xx raised `Unavailable`, so one odd title (400/422) aborted the answer. Fixed: 400/404/422 drop that title; 401/403/429/5xx raise.
- [minor] non-JSON or non-dict bodies escaped as raw errors; null `results`/`parts` crashed. Fixed.
- [minor] non-Latin original titles shrank to a fragment under `norm` ("ドラゴンボールZ" → "z") and could match. Fixed (`_latin`).
- [minor] `exact_matches` cut to 5 without a count. Fixed: returns `(titles, total)`.
- Missing tests: all added.

**Re-check: PASS** with two minors (a duplicate test name; `_latin` rejected undecomposed Latin letters such as Æ). Both fixed; **second re-check: PASS.**

Carried forward (tasks.md): T8 bounds resolution by the question's deadline (an untyped year question can make 6 GETs at 5 s each); `cached_details` reads are T5's and T8's.

## T4: Seerr client for ask, statuses, seasons and quota

**First pass: CHANGES REQUESTED** (reviewer, Opus)
- [major] requestability was `status in (not_here, partial)` only: an unaired show, a fully aired partial show or one whose rest was already requested could be offered at "0 seasons", ending in a `filing` row and a ValueError at Confirm. Fixed: `TitleStatus.requestable` is the one rule.
- [minor] requests counted as existing were pending/approved only; Seerr also counts failed ones (§H3). Fixed; a movie with only such a request is `requested`, not offered.
- [minor] the inherited `follow_redirects=True` would re-POST on 307/308 and send the admin key to another host. Fixed: never followed; a 3xx is `failed`/`rejected`.
- [minor] 504 → `unknown` (it may have been filed); `httpx.HTTPError` catch-all; `media()` reduced (no emails) and a non-object 200 raises instead of reading as "not here"; malformed `user_requests` rows skipped; an unreadable 201 is `unknown`/`unreadable`; the wrong-user id guarded. All fixed.
- Tester: `Quota.from_seerr` failed open (odd shapes read as unlimited). Fixed: fails closed.
- Missing tests: all added.

**Re-check: PASS.** No findings.

Carried forward (tasks.md): catch `Quota.from_seerr`'s ValueError like a quota read failure (no controls); the renderer maps `requested` ("Requested in Seerr") with a safe fallback; build `TitleStatus` only through `title_status`; T11/T12 wording for `wrong_user` and the 401 sticky.

## T5: asker history and the on-Plex shortlist

**First pass: CHANGES REQUESTED** (reviewer, Opus). No privacy leaks found.
- [major] kids-labelled titles were removed from the shortlist pool, so a parent's family question couldn't meet the half-on-Plex rule (A5.3 says they still get family titles). Fixed: kept in the pool, still out of taste; plan §2.4.3 records it.
- [major] `warm_details` swallowed a systematic failure with no attempt cap (an outage would try every library title and report nothing), and refetched TMDB's cached "unknown id". Fixed: attempt cap, gives up after 3 failures in a row, reports `Warmed`, slim bodies; gone ids (404/410/422) remembered as `{}` and not counted as an outage (second re-check).
- [major] the RSS test read the process peak and couldn't fail. Fixed: tracemalloc of held memory incl. 500 warm entries (1.9 MB).
- [major] `watch_event.kids` counted only for rows newer than the snapshot, missing the poller's re-flags. Fixed.
- [minor] `finished_count` before `finish`; rule copies diverging from `profile.py`; reasons for no snapshot / no history; per-question details parsing. All fixed; `test_finish_rules_match_profile` pins the shared rule.
- Missing tests: all added.

**Re-check: PASS** with two minors (gone ids in the warm pass; a misnamed test). Fixed; **second re-check: PASS.**

## T6: router, askers and eligibility

**First pass: CHANGES REQUESTED** (reviewer, Opus)
- [major] status/request patterns took open questions as titles ("is there anything good to watch tonight?", "do you have any recommendations?", "can you request something like Arrival"), dead-ending on "couldn't find a title". Fixed: such captures carry `open=True`; names are checked before status.
- [major] the pronoun pattern sent real titles to the "no memory" pointer ("request The Last Duel", "request It"). Fixed: count words only after first/last/top; *It*/*Them!* are requested with a year.
- [minor] "like <name>" without a verb, curly apostrophes, a flagged owner keeping the owner limit, a not_me opt-out not counted as a flag, plexId digit strings, a non-list Seerr user list. All fixed.
- Tester: six router gaps pinned as strict xfails ("is it on plex", generic availability questions, "request those please", "for me" suffixes, my-requests variants, "for <name> tonight"). All fixed; marks removed.

**Re-check: PASS** with two minors: the stoplists also refused real titles (*There Will Be Blood*, *Everything Everywhere All at Once*), which would fail with the model down; "request Paddington for Sam" got the other-person line. Fixed: an open hint instead of None, every capture in `Routed.alts` for exact lookups, request before names.
**Second re-check: PASS** with two minors ("is it available on Plex?" via a second capture; the year of `alts`). Fixed. **Third re-check: PASS.**

Carried forward (tasks.md): T8 tries `Routed.alts` in order and uses the parse call for `open` captures when the model is usable; lines for `ambiguous_seerr`/`seerr_unknown`; T10 uses `SeerrAsk` for `People`, passes `Asker.is_owner` to `claim_question`, treats `empty` as help.

## T7: the model step

**First pass: CHANGES REQUESTED** (reviewer, Opus). The model's output carries no authority (names only; no Seerr, no store).
- [major] `_year` crashed on "²" (`isdigit` but not `int`), killing a whole answer. Fixed (four ASCII digits).
- [major] the parse prompt kept the target "as written", so "before Doomsday" would resolve to the 2008 *Doomsday* or nothing, breaking the headline catch-up case. Fixed: the full official title the question means ("Avengers: Doomsday"), never a title it doesn't refer to; `media` only when the person limits it.
- [major] an answer that isn't the schema became off-topic (parse) or an empty list (suggest). Fixed: `bad_json` no-answers with Try again.
- [minor] note character cap, JSON-style kind list, "released" only, `your_history` not re-suggested, a suggest-call floor, dropped entries counted. All fixed.
- Tester: six note-cleaner bypasses pinned as strict xfails (underscore usernames, zero-width inside names, scheme-less links, no character cap, link debris, lookalike "@"). All fixed; marks removed.

**Re-check: PASS** with two minors (multi-word names split by whitespace or emphasis before the early check; "never invent a target the question doesn't name" contradicting the Doomsday rule). Fixed. **Second re-check: PASS** (note: `clean_note` takes `list(names)`, done).

Carried forward (tasks.md): T8 owns the multi-viewer prompt test and whole-answer injection outcomes; retry a target lookup without the model's year when the asker gave none; `Call.made` counts toward `model_calls`.

## T8: answer builder

**First pass: CHANGES REQUESTED** (reviewer, Opus). No breach of the hard rules (unchecked titles never "Not here"; controls only after status and quota reads; the model gets only the asker's data).
- [major] model calls were lost when TMDB failed after them (the daily cap would under-count). Fixed: a meter stamped on every answer.
- [major] the parse path's NOT_FOUND showed model-written text. Fixed: generic line.
- [major] the list target had a status but wasn't a row, so it couldn't be requested. Fixed: the first row, source `target`, drawn as the header.
- [major] the 10-title cut followed release order, hiding the model's newest picks. Fixed: cut in the model's order, draw by release date.
- [major] recommend groups broke on-Plex-first. Fixed: "On Plex now" / "Not on Plex yet".
- [minor] futures not cancelled and late names called unmatched; two Seerr waits; Watch links kept on partial failure; `too_long`; unresolved list target unexplained; my-requests statuses; TV wording; quota line; `media` ignored. All fixed.
- Tester: my-requests blank when TMDB knows none of the titles (strict xfail). Fixed; mark removed.

**Re-check: PASS** with one minor (A6.7's exact quota wording) and three missing tests. Fixed; **second re-check: PASS.**

Carried forward (tasks.md): T10 reserves model calls for router lookups that can fall through; `resolved = len(rows)`; T9 renders the target row as the header, and `declined`/`blocked`/`requested`.

## T9: Discord rendering

**First pass: CHANGES REQUESTED** (reviewer, Opus)
- [major] header-level warnings (new title, target not found, Seerr down, not personalised) were drawn after the whole list. Fixed: under the target line, before the label.
- [major] `confirm_view` with no quota offered Confirm with no check. Fixed: fails closed (QUOTA_DOWN, Cancel only).
- [major] `escape_markdown` left bare URLs from TMDB, the asker or Seerr clickable. Fixed: every `://` broken.
- [minor] over-quota wording, the target's over reason, "+N more" placement, budget cuts in relevance order, unknown outcomes, an empty answer, group names, `today` required, empty Seerr name, labels only where sources mix, select in screen order. All fixed.
- Tester: overlong lines and unbounded groups could break Discord's limits (strict xfails). Fixed; marks removed.

**Re-check: CHANGES REQUESTED**: the new empty-answer line fired on lines-only "my requests" replies (major); URLs after `_` or a non-ASCII letter weren't broken; a clip edge. Fixed (the first attempt hadn't been written to disk; the reviewer caught it). **Third re-check: PASS.**

## T10: bot wiring, waiting and the command

**First pass: CHANGES REQUESTED** (reviewer, Opus). Nothing touches the DB or network before the ack; worker threads use their own connections; intents, `allowed_mentions` and guild-only `/ask` unchanged; sync only in the CLI.
- [major] past the daily cap, a lookup answer was drawn but never saved (no `ask_title`, no expiry, no preselect). Fixed: a capped question is finished like any other (`error = 'capped'`).
- [major] router lookups queued behind model questions for the semaphore. Fixed: slots around each model call (`AskModel`).
- [major] Wrong? wrote before answering (3 s rule). Fixed: defer first, 1 s busy wait.
- [major] DB errors after the ack left it stuck plus a second message. Fixed: every failure edited into the ack.
- [minor] late compare-and-set, timeout grace, expiry from the answer, Try again expiry and DM reference, names on the event loop, `users_list` partial lists, system DMs, `ask.kind`. All fixed.

**Re-check: PASS** with two minors (Try again on rows closed without an answer; slash retry message ids). Fixed; **second re-check: PASS.**

Carried forward (tasks.md): T11 keeps `open_confirm`'s refusal of picks without `ask_title` rows; T13 counts capped questions from `error`.

## T11: the request flow

**First pass: CHANGES REQUESTED** (reviewer, Opus). Verified: `take_confirm` before the re-checks; the re-check order; the Seerr user from the identity row only, `X-Api-User`, never `userId`; `open_confirm` refuses unrequestable picks; the `finish_request` guard; the audit row before every POST.
- [major] the seasons sent were the list re-read at Confirm, not the confirmed one: a season that aired between the confirm step and Confirm would be filed without consent. Fixed: confirmed ∩ fresh.
- [major] `test_typed_user_never_used` was vacuous. Fixed: an injected parse names user 1; exactly one POST as user 12.
- [minor] a straight-to-confirm failure overwrote the answer; Cancel wrote before answering; duplicate and non-ASCII picks; blocked/unknown statuses reported as "already here"; a lost outcome logged as queued; a relinked asker's select named another account; DM confirms and results were ephemeral. All fixed.
- Tester: the duplicate and non-ASCII picks (strict xfails). Fixed; marks removed.

**Re-check: PASS** with one minor (a retried DM's confirm was private). Fixed; **second re-check: PASS.**

Carried forward (tasks.md): T12's `seerr_problem` sticky and reconcile of old `filing` rows must land before the T14 deploy.

## T12: alerts, follow-up and pruning

**First pass: CHANGES REQUESTED** (reviewer, Opus)
- [major] reconcile took any earlier request for the same title (old seasons, a deleted movie re-requested, an old decline), so a lost attempt could be recorded as filed with another request's id. Fixed: created at or after the attempt, covering the seasons sent, each id once.
- [major] a success seconds after a failure (even another user's) cleared the sticky before the 60 s heartbeat saw it, so "the owner has been told" was false. Fixed: only the affected users' own filings clear it, after a 15 min minimum hold; 24 h from the last failure otherwise.
- [minor] a queued mark vs a skipped clear; sticky writes could raise into the confirm; a changed request-list shape read as "none"; status 4; the main.py docstring. All fixed.
- Tester: a corrupt sticky time broke /healthz (strict xfail). Fixed; mark removed.

**Re-check: PASS** with minors (missing Seerr dates gave up instead of stalling; naive timestamps; a docstring; a vacuous assertion; a misnamed test). Fixed. **Second re-check: PASS** with one test minor (date tests that couldn't fail). Fixed; **third re-check: PASS.**

Carried forward (tasks.md): the T13 page labels the new reasons and counts rows still `unknown`.

## T13: console page /ask

**First pass: CHANGES REQUESTED** (reviewer, Opus). Verified: no POST routes, bounded params, paged `id DESC`, enum filters allow-listed, no Discord ids, labels with fallbacks.
- [major] K2 compared all resolved rows (target, collection, history fills) with dropped model names: the wrong population, overstating the model's accuracy. Fixed: `ask.resolved` holds the model's own matched titles.
- [major] K4's denominator counted answers with no Wrong? button. Fixed: only answer kinds that show it.
- [minor] capped counting/filtering, question links across pages, filters resetting each other, the weekly link state order, the stalled line. All fixed.
- Tester: no source bugs; 26 tests added.

**Re-check: PASS** with two small gaps (not-found lookups in K4's base; the stalled link vs its count). Fixed; **second re-check: PASS** (the stalled link also clears the person filter).

## T16: "Not on Plex" and Share to channel (owner decisions 2026-12-04, after the live smoke test)

**First pass: PASS** (reviewer, Opus) with minors: statuses in the copy could be stale (footer "as of"); the button on history-only answers; an unguarded undo; every send error read "can't post here" (and a timeout undid the mark); no server-side kind check (a forged share on "my requests"); notes on shared recommendations could reveal viewing; replies outside texts.py. All fixed. Tester: the unguarded undo (failing test). Fixed. My edit dropped the Wrong? handler; the suite caught it; restored.
**Re-check: PASS** (note: an unknown send outcome now says it may have posted).

## T17: lookups rank by popularity (live smoke test, 2026-12-04)

"is Severence on Plex?" showed five old films named Severance and cut the 2022 show: `exact_matches` kept the 5 oldest exact matches. Fixed: ranked by TMDB popularity (the 2022 show 47.6, films ≤ 3.0 live), the top 5 shown most popular first, the rest counted.
**First pass: PASS** (reviewer, Opus) with minors: the test couldn't tell popularity from newest-first; NaN unguarded; the plan line. Fixed. Tester: the NaN case (failing test). Fixed. **Re-check: PASS.**

## T18–T20: announcement command, DM pointer, loading lines (2026-12-04)

**First pass: PASS** (reviewer, Opus) with minors: hint mark queued (read-back state belongs in write_now); the wait expectation dropped (owner then overruled: fun lines only); four loading lines swapped (sounded broken, "downloading" before Confirm, "waking" echo); announce tracebacks on LoginFailure/HTTPException/non-text channels. Tester: PASS, no source bugs; noted the hint is dropped on re-render (accepted as intended) and a possible duplicate hint when the mark is busy (accepted: the safe direction). All fixed. **Re-check: PASS**; its two minors (pin `== 0` on re-render; PEP 8 blank lines) and the duplicate announce test fixed.

## T21–T22: clicks edit in place; owner-only #ask-log (2026-12-04)

**First pass: CHANGES REQUESTED** (reviewer, Opus). Majors: a busy DB after a send made #ask-log repost the same batch every retry; `capped` questions (a temporary state) were posted and passed by the cursor; prune could delete any of the bot's messages in a mis-set channel (no check the channel isn't the public digest one); no test exercised the real `LayoutView.from_message`. Minors: send failures swallowed (no health signal), URLs not broken, a `pytest.skip` that could hide the Wrong? test, a hand-patched `asyncio.sleep`, the rebuilt views kept by discord.py's view store (accepted, documented). Tester: PASS, 10 tests, no source bugs. All fixed (memory cursors, HELD includes capped, channel validators + prune only `**#` plain-text bot lines, real round-trip test, raising sends + `ask_log` loop age, `render.safe`). **Re-check: PASS**; its two minors (no write on quiet passes; strip the digest id) fixed and **confirmed PASS**. Full suite 3201 passed, 1 xfailed.

## T23 feedback lines (2026-12-04)

Verdict (first pass): CHANGES REQUESTED
Task: T23 (discord-ask T22 follow-up: feedback answers in #ask-log)
Findings (most severe first):
- [major] asklog.py (scope/privacy): digest answers would name responders in Discord, which console-feedback M6.11 rules out ("No responder names appear on the post or anywhere else in Discord"). The owner asked only for post-watch feedback. Drop digest, and record the DM override of spec line 261 in the change log.
- [major] asklog.py (cursor correctness): `updated_at` is captured before a write that can busy-wait 30 s or be queued, so rows don't commit in `updated_at` order and a late commit can fall behind the cursor and never be logged. Fix: settle window plus skip while `store.pending() > 0`.
- [major] store.py `save_answer`: re-clicking the same answer bumps `updated_at`, which produces a false "changed to" line. Fix: CASE keeps the old time when the answer didn't change.
- [minor] Non-pick titles fall back to "movie tmdb N": use `clients.tmdb.cached_details` first.
- [minor] `candidate` has no (media_type, tmdb_id) index, so a backlog means up to 200 scans a minute: cap f rows per pass, drop the candidate lookup.
Missing tests: late commit older than cursor; same-answer re-click; fractional timestamp tie; restart from kv f cursor; digest answers not posted.
Notes: cursor mechanics otherwise sound (repr round-trip, ties, `_later`, upgrade path, contiguous prefixes); read kv F once on restart; no import cycle; privacy otherwise OK.

Fixes applied (main session): DM answers only (`source = 'dm'`); `SETTLE_S = 120` plus wait while a feedback write is queued; `save_answer` keeps `updated_at` on an identical re-click; title from cached TMDB details before seed/ask_title, candidate lookup dropped; `F_MAX = 50` per pass; kv F cursor seeded into memory once.

Re-check: PASS
Task: T23
Findings:
- [minor] src/recommender/feedback/store.py: the CASE in `save_answer` is covered only through tests/test_ask_log.py. Needs a unit test in tests/test_feedback_store.py covering both cases: the same answer at a later time keeps updated_at and still updates plex_user_id; a different answer moves updated_at and keeps created_at. Fixed: `test_save_answer_identical_reclick_keeps_time_change_moves_it`.
Verified: digest answers excluded (and tested); settle window plus pending() pause close the late-commit gap (each test fails without its guard); save_answer's upsert semantics (plex_user_id still updates; digest dirty count unaffected); titles from cached_details; F_MAX 50 and the burst test; restart, float round-trip, ties, ask.enabled off; no import cycle.
Notes (non-blocking): SETTLE_S 120 assumes writes aren't delayed more than ~90 s past their 30 s busy wait; pending() > 0 also pauses answer lines during unrelated queued writes (delay only); explain.py's "at" now shows when the answer was first given (arguably more correct).

## T23b digest answers back in #ask-log (2026-12-04)

Verdict: PASS
Task: T23b
Findings: none at blocker, major or minor level.
Checked:
- Digest answer path (digest.py:171-207): `now` is taken after the pick read, and only a WAL read and a thread hop come before `save_or_queue` (at most a 30 s busy wait, then the retry queue). That is the same bound as the DM path, so SETTLE_S plus the `pending()` pause cover it. A late answer rejected by the `closes_at > now` check stores no row.
- Things that only held while the log was DM-only, now fine with digest rows too:
  - A re-click on the digest's change buttons keeps updated_at (the `save_answer` CASE).
  - Unlinked digest responders show as anonymous.
  - Digest rows always have a rec_id, so the title comes from `recommendation`.
  - An unknown label falls back to the raw value through `_safe`.
  - Monday bursts are bounded by F_MAX and MAX_MESSAGES.
  - The T22 config check keeps the log out of the public digest channel.
- The owner's exception to M6.11 is recorded in the spec change log and the module docstring, limited to this owner-only channel.
Notes (non-blocking):
- The live `ask_log:f` cursor only moved past DM rows, so digest answers given since the T23 deploy post once as a short backlog. Harmless.
- The test's digest row has season=2, but real digest writes carry no season.
