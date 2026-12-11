Verdict: CHANGES REQUESTED
Task: T1–T10 (ask-discuss)
Findings (most severe first):
- [major] src/recommender/cli.py:508: `cmd_ask` opens `DB(cfg.db_path)`, and `DB.__init__` runs `_migrate()` (writes a `.pre-v10` copy, `BEGIN IMMEDIATE`, applies v10, creates the file if missing). T10's done-when "read-only… no DB writes" and the T16 checklist line are false. Scenario: T11 step 2 ("five `recommender ask` questions") runs before step 3 (backup) and step 6 (deploy); pointed at prod `engine.db` (or any v9 file) the CLI migrates prod to v10 before the backup and before the console that owns v10 is deployed; a mistyped `db_path` silently creates an empty DB and answers with no snapshot. `test_cli_ask_prints_rendered_text` itself creates `tmp_path/"x.db"` this way. Fix: open `mode=ro` like `_open_backfill_target(dry_run=True)`, refuse a missing file, refuse schema < `len(SCHEMA)`; everything `ask_answer` touches is SELECT-only (`names()`, `cached_details`, `hist.*`).
- [major] src/recommender/ask/render.py:227 and :366: label + escaped paragraph is cut with `_clip(…, PARAGRAPH_MAX=1100)`. The label prefix is 104 chars and the cleaned paragraph may be 1000 raw chars before escaping, so the cut falls on the escaped string (violates checklist "budget escaped text by its escaped length"). Verified: a 997-char paragraph ending `||the narrator was dead all along…||.` renders `…||the narrator was dead all along, revealed at the end|…` — the closing bars are gone, so Discord shows the spoiler as plain text, and Share to channel (line 366) posts it in the clear (B3.4). Escapes (`\_`, `\-`) push it further; the cut can also split a `\|` pair. Fix: budget the raw paragraph so `len(label)+len(safe_paragraph(p))` fits (binary search like `safe_cut`), and re-balance `||` after any cut.
- [major] src/recommender/ask/model.py:166/178 with discuss.py:146: any whole-word match of a known viewer name rejects the whole paragraph (`bad_answer` → "No answer" with Try again). Names come from `display_names` + `identity.plex_name` with none of the router's `_COMMON` filtering (router.py:61 exists precisely because viewer names like "kids"/"family" occur). Verified: `clean_paragraph("…most kids around 7 enjoy it…", ["Kids"])` → None; `clean_paragraph("Directed by Dana Conroy…", ["Dana"])` → None. Discuss paragraphs routinely name cast/crew and say "kids", so with a viewer named after a common word or first name B1's own examples ("is Coraline too scary for a 7-year-old", "tell me about Broken Eyes") fail every time, and Try again fails identically — the checklist's "guard wedges forever on legitimate input". Notes (15 words, note dropped only) tolerated this; whole answers don't. Fix: apply the `_COMMON` exclusion, and consider matching only names not also present in this answer's TMDB cast/crew/titles, or dropping the sentence rather than the answer; count it either way.
- [major] src/recommender/ask/answer.py:657-680: `_discuss_answer` never calls `_same_name`, so B5.1 "or a discuss mention" is unmet. Scenario (the motivating fixture): model is about 1268062 and mentions both 2023 *Broken Eyes* (1197845 drama, 1451984 art film) "so you don't grab the wrong one" — the two mention rows render identically "Broken Eyes (2023) · Movie", both requestable, with no detail line to tell them apart. Fix: run `_same_name` over cards+mentions (no hints/preselect).
- [minor] src/recommender/ask/answer.py:416-420 (used at :435): `hint_pick` counts only rows whose facts came back; a dupe whose fetch failed/timed out scores 0 and is treated as "doesn't fit", violating B5.3 "the others don't". Verified: hints "2023", facts for 1451984 raise → 1197845 preselected although 1451984 is also 2023. Fix: preselect only when every dupe has a score.
- [minor] src/recommender/ask/service.py:182: a routed status capture that is not `open` but has no exact match falls through to the model (`_build`); if the parse says `discuss`, the row is stored as `kind='status'` with `rounds`/`answer_text` set. KD1/KD5 exclude it (`views_ask.py` filters `kind == 'discuss'`), and `_share`'s server-side `used_viewing` check (service.py:289) is skipped because the stored kind isn't `discuss` — the paragraph isn't posted, but the cards from a viewing-based answer are. Fix: take `ans.kind` whenever `ans.kind == "discuss"`.
- [minor] src/recommender/console/views_ask.py:121: `kd5_limit` counts only `error == 'rounds'` (the model kept looking after the wrap-up). Answers that hit the round limit (or FORCE_S) and then answered aren't recorded anywhere, so "answers that hit the round limit are listed for the owner" (KD5) undercounts and lists nothing. Record a "wrapped" flag/reason in the row and count/list from it (checklist: store what the rate means).
- [minor] src/recommender/ask/answer.py:694 and discuss.py:141-144: only `Unavailable` keeps the meter; any other exception from the loop (sqlite busy in `my_viewing`, a `ValueError` from an odd TMDB id in `person_search`) or the service's `asyncio.timeout` yields an Answer with `model_calls=0`, and `finish_question` records MAX(0, reserved 2) after up to 8 billed calls — checklist "cost meter outside the try". Also, tool execution is not deadline-bounded: one round of 4 details calls (each a TMDB GET 5 s + Seerr GET) started just above FORCE_S can run past the deadline, and the service timeout then discards a paid answer. Check `_left(deadline)` between tool calls and stamp the meter in a `finally`.
- [minor] src/recommender/ask/discuss.py:85-88: `_assistant` replays the model's raw `arguments` string. When it's invalid JSON, `ToolBox` returns an error result (B2.3) but the next request still carries the malformed `function.arguments`; LiteLLM's Anthropic conversion `json.loads` those arguments, so on the Haiku fallback the next round is likely a 400 → no answer instead of "the model continues". Unverified; worth the T11 live check, or safer to replay `"{}"` when `parse_args` fails.
- [minor] src/recommender/ask/tools.py:224: `used_viewing = True` is set before the read, even when `viewing()` returns `[]` (view not personalised): nothing personal reached the model, but the answer becomes unshareable. Set it only when titles were returned.
- [minor] src/recommender/ask/discuss.py:124: `rounds += 1` also runs when `chat_round` returned `no_time` (no call made), so KD5 rounds are off by one on timeouts.
- [minor] plan §5 rollback: pinning the console back to 2e01b45 means its `prune` never nulls `answer_text`, so paragraphs outlive `question_days` (B6.2). Add `UPDATE ask SET answer_text = NULL` to the rollback steps (or note it).

Missing tests:
- Tasks' standing rule "a test asserts that no POST, PUT or DELETE reaches any fake": `test_no_tool_can_write` only greps tool descriptions; nothing records HTTP methods on the TMDB/Seerr fakes across a full discuss run.
- CLI opens the DB read-only / refuses a missing file / doesn't migrate a v9 file (would have caught the cli.py:508 finding); `test_cli_ask_answer_reads_only` checks only asker and deps.
- `test_discuss_exception_is_failed_line` asserts only that `build_answer` raises; neither the FAILED line nor the recorded `model_calls` for a discuss loop that fails after N rounds is tested.
- A paragraph at the 1000-char limit with a trailing spoiler and escape-needing characters, rendered in `answer_view` and `share_view`, within budget and with balanced `||`.
- `clean_paragraph` with a viewer name that is a common word or a cast first name.
- Same-named discuss mentions get detail lines.
- Hint preselect when one dupe's facts fail.
- Routed non-open status capture that falls through to discuss: recorded kind and share refusal with `used_viewing`.
- `person_credits` top-15 cap and popularity order with >15 credits (`test_person_search_and_credits` has 2).
- Malformed tool arguments followed by another round: the request body sent next is still valid.

Notes (non-blocking):
- Tests went into new `tests/test_discuss_*.py` files rather than the `test_ask_*.py` files named in tasks.md, and several named tests were renamed or merged; coverage is otherwise present.
- answer.py `_HINT_STOP` contains "film"/"movie", so those words never reach `_HINT_TYPES["movie"]`; "the show" orders toward TV but "the film" doesn't order toward movies.
- The console's existing answer-time median (K) now includes discuss answers (multi-round); if K's baseline should stay comparable, filter `rounds IS NULL`.
- cli.py `ask_answer` routes with `names=[]`, so router-level `other_person` detection differs from the bot.
- `_same_name` waits at least 1 s even when the deadline has passed (`max(1.0, _left)`); harmless but adds to router-only status answers too.
- Verified OK: v10 additive with no NOT NULL/CHECK and old v9 code early-returns; `SELECT *` feeds the share check; the model can't preselect; requests need confirm on seen ids only; adult filtered in search/facts/credits/collection; `my_viewing` uses `Asker.viewer_id` (none for unlinked/flagged), kids titles excluded; Resolver reads use `Tmdb.fetch` with no DB cache and `details_path` untouched; discord.py `escape_markdown` (default, not `as_needed`) escapes every `|`, so balanced spoiler restore works; the concurrency slot is held per round only.

## Fixes (main session, 2026-12-10)
Tests: `tests/test_discuss_review.py` (23), full suite 3897 passed, 1 xfailed.
- cli.py read-only: fixed. `open_readonly` opens `mode=ro`, refuses a missing file and a file without the discord-ask tables, and never migrates. TMDB goes through `_NoCache`, so the command neither reads nor writes `http_cache`. **Deviation from the suggested fix:** a schema older than v10 is *not* refused, because T11 step 1 runs the live checks against prod at v9, before the deploy. Read-only SQLite makes that safe, and the command reads only identity, the snapshot and the details cache. The router now gets the viewer names too.
- Paragraph budget: fixed. `render.paragraph_block` searches over the raw text by escaped length, and a spoiler the cut would open is dropped from its bars on. Both the answer and Share use it.
- Viewer-name guard: fixed. The router's `_COMMON` words are excluded. A name found in this answer's tool results (TMDB text) isn't treated as a viewer, and a sentence naming a viewer is dropped instead of the answer. The count is logged.
- Same-named mentions: fixed. `_same_name` runs over cards and mentions with the cards' facts reused, no hints and no reordering.
- hint_pick: fixed. No pick unless every dupe has a score.
- Kind: fixed. Any `discuss` answer is recorded as `discuss`.
- KD5: fixed. New v10 column `wrapped` (still additive, v10 not yet deployed), set when the round limit or the clock forced the wrap-up. The console and #ask-log count and mark it. The weekly answer time leaves discuss out, and the Discuss column shows its own median.
- Meter: fixed. The service owns the `_Meter`, so a failed or timed-out answer keeps the calls made. `ToolBox.run` turns one lookup's non-`Unavailable` exception into an error result. No lookup starts with less than `LOOKUP_S + MIN_CALL_S` left.
- Malformed arguments: fixed. They're replayed as `"{}"`.
- used_viewing: fixed. It's set only when titles were sent.
- rounds: fixed. A round the clock stopped before sending isn't counted.
- Rollback: plan §5 now nulls `answer_text`.
- Notes taken: "film"/"movie" now count as hints, and the CLI router gets the names. `_same_name`'s 1 s floor is left as is.
- Missing tests: all added except a dedicated FAILED-line render test (the service's generic FAILED path is unchanged and covered in test_ask_bot); `test_failed_discuss_records_model_calls` covers the recorded calls.

## Re-check 1 (reviewer, 2026-12-10): CHANGES REQUESTED
- [major] model.py `clean_paragraph`: an odd `||` left by the word or character cut, or by `_drop_named`, dropped only the bar, so the spoiler's words showed in plain text before render. Verified with two inputs, one a 130-word paragraph ending in a spoiler and one a viewer-named sentence holding one bar.
- [minor] discuss.py `LOOKUP_S = 6` was below a `details` lookup's worst case: TMDB 5 s plus the Seerr status read at 15 s.
- [minor] The viewer-name allow list read every tool message, including error text that echoes the model's tool name, plus roles and `my_viewing` titles.
- Notes:
  - Any DB that reached the pre-fix v10 lacks `wrapped`.
  - #ask-log said "hit the limit" for clock-forced wrap-ups too.
- Verified fixed: all round-1 findings, plus the v9 deviation for the CLI.

### Fixes
- Spoiler: fixed. An unmatched bar now cuts the text from that bar on, adding "…", so none of the spoiler's words remain. Tests cover the word-limit cut, the dropped sentence, and a balanced spoiler being kept.
- Time budget: fixed. `LOOKUP_S = 22` covers TMDB 5 s + Seerr 15 s, and the year retry. `FORCE_S = 30` is above `LOOKUP_S + MIN_CALL_S`, so a round is never spent on lookups that would only be skipped (ask.timeout_s is 175 s). A test ties `LOOKUP_S` to both clients' timeouts.
- Allow list: fixed. `ToolBox.public` holds TMDB titles, directors or creators, cast, overviews and person names only. Tested with an error that echoes a viewer's name.
- Notes:
  - No DB outside tests ever reached the pre-fix v10: `recommender ask` was never run against a real file, and prod is at v9.
  - The #ask-log wording now reads "forced to wrap up".
- Full suite: 3902 passed, 1 xfailed.

## Re-check 2 (reviewer, 2026-12-10): PASS
- [minor] A viewer-named sentence holding a spoiler's closing bar, followed by a later balanced spoiler, left that later spoiler in the clear, because Discord pairs bars left to right. **Fixed:** `_drop_named` ends the text at such a sentence, and the odd-bar rule then removes the open spoiler. Regression test `test_dropped_closing_bar_before_a_later_spoiler`.
- Notes:
  - With `FORCE_S = 30`, a slow parse leaves round 1 already wrapped up, with no lookups. Watch the "forced to wrap up" rows with 0 lookups in the first weeks (T11 follow-up).
  - config.example.yaml now says to keep `ask.timeout_s` well above 32.
- Final suite: see tasks.md T10.

## T11 live-check follow-up (quick Sonnet review, 2026-12-10)
Live check: "what else has Denis Villeneuve directed?" took 7 rounds and 16 lookups, because the model searched each credit by name. It answered in plain text with no ids, so no rows were drawn, and it called a non-directing credit "directed". The fix:
- person credits carry every role per title, key jobs first, with self-appearances dropped;
- the prompt answers person questions from those credits and always ends with final_answer;
- `discuss.named_in` recovers mention rows from looked-up titles the paragraph names, when no ids were listed.

Spec B4.3 and KD2 are amended to match.

Review (Sonnet): CHANGES REQUESTED.
- [major] B4.3 contradicted the code. **Fixed:** spec amended.
- [major] Common-word titles ("It") matched at sentence starts. **Fixed:** one-word titles under 5 characters, or opening a sentence, need their year right after.
- [minor] A year written after a single looked-up title wasn't checked. **Fixed:** a contradicting year skips it.
- [minor] Only the first occurrence was year-checked. **Fixed:** each occurrence is tried.
- [minor] Roles were cut to 4 in TMDB's order, which could drop Director. **Fixed:** key jobs come first.
- [minor] KD2 no longer counts titles from memory in plain-text answers. **Noted** in KD2.
- [minor] The "Self" filter drops any role containing the word. **Accepted.**
- Missing tests: added to the end of tests/test_discuss_review.py.

Live after the fix:
- Villeneuve and Gerwig each come back with 3 cards and 5 mentions, roles read correctly, in 2–5 rounds.
- The other four checks are unchanged.
- The wrap-up works on Qwen4. The Haiku `fallback-test` model isn't allowed for the bot's key (403); tool calls through the fallback were verified earlier.
