Task: T5    Date: 2026-11-30    Result: PASS
Suite: 243/243  (command: uv run pytest -q)

New/changed tests (the implementer's tests in tests/test_bot.py and tests/test_health.py already cover the four named tests; I added probes):
- tests/test_bot.py::test_gateway_blips_reset_the_15min_clock — repeated 14 min blips never alert; exactly 15 min is not yet, +1 s is (G3 boundary, no flapping)
- ::test_fatal_persists_and_wins_over_connected, ::test_disabled_state_never_reports — fatal is a permanent problem; bot off never reports
- ::test_template_length_limits_fit_custom_id_100 — rest of 96 chars matches and builds a custom_id <= 100; 97 does not match
- ::test_raising_handler_answers_privately (replaced my propagate test after the review fix) — a raising handler is logged and answered privately, before and after defer
- ::test_run_bot_backoff_is_capped, ::test_run_bot_cancelled_during_backoff_sleep, ::test_run_bot_cancelled_inside_start_propagates, ::test_run_bot_close_failure_is_swallowed — restart loop behavior
- ::test_token_not_in_logs_on_errors — logs on retry and fatal paths carry no token or exception text
- ::test_serve_exit_code_0_when_bot_gives_up_but_web_runs, ::test_serve_bot_crash_with_exception_doesnt_stop_console — bot task ending early leaves exit code 0 on later stop (T2 note)
- ::test_serve_close_timeout_doesnt_hang — a bot.close() that hangs doesn't block shutdown (5 s timeout)
- tests/test_health.py::test_digest_failure_and_gateway_clear_independently — digest and gateway problems clear independently
- ::test_fatal_bot_is_503_even_when_connected_flag_set, ::test_healthz_http_503_for_gateway — fatal gives HTTP 503
- ::test_identity_stale_boundary_and_recorded_at_wins — exactly 3 h is healthy, +1 s is not (T4 note)
- ::test_poller_not_registered_is_not_a_problem — T6 loop absent is healthy

Acceptance check: G3 (gateway 15 min, digest sticky, poller 30 min, identity 3 h), M6.2 (allowed_mentions none, default intents), M4.2 (REST search endpoint, limit clamp, bots filtered, guild id validated), dynamic items registered for dm/dg/dgc, token flag (off without token), T2 notes (timeout_graceful_shutdown=5, return 1 on self-stop, bot closed on shutdown): each has a failing-if-broken test.

Failures: none.

Untested criteria (and why):
- A real gateway connection (no network). Dispatch through discord.py's view store is covered with fakes.
- The tautulli_poll registration and the digest mark/clear callers: T6 and T19.

Review-fix coverage (after the reviewer's blocker): test_restart_uses_a_fresh_client_with_a_working_loop (factory builds a new client per attempt, real ConsoleBot), test_repeated_restarts_keep_the_first_down_time, test_dispatch_through_discord_view_store (real discord.py dispatch), test_dispatched_items_keep_the_real_look, test_bad_custom_ids_fail_at_build_time, test_templates_parse_their_prefix_only and test_template_length_limits_fit_custom_id_100 (`\Z` anchoring), test_token_not_in_logs_on_errors (restart log now carries the redacted message). All pass.

Notes (not failures):
- `run_bot`'s `failures` counter never resets, since `start()` only returns on close; backoff is capped at 600 s, so it's harmless.

Re-run after the re-review minor (2026-11-30): PASS, 243/243 (uv run pytest -q).
- tests/test_bot.py::test_store_shutdown_runs_even_if_bot_close_is_cancelled — a bot close cancelled mid-way no longer skips `store.shutdown` (serve shutdown).
- tests/test_bot.py::test_ready_client_only_when_usable — `BotHolder.ready_client()` returns a client only when it is usable (for T8).
No failures; no tests added by me.
