# Review: T2 console service skeleton

**Final verdict: PASS** (re-review after fixes; tester PASS 96/96)

## Re-review: PASS

All six first-review findings are fixed correctly, each with a test that fails on the old code. No blocker or major findings. Checked: the `serve()` rewrite (supervisor death → clean uvicorn stop, exit 1; SIGTERM → exit 0; port in use still exits 1), the disconnect handling (the route is never called; the header-token path keeps Starlette's own `ClientDisconnect`), and the fail-closed `allowed_hosts` default (a missing name gives a loud 400 at deploy; the old engine ignores the new keys).

Non-blocking notes, carried into T5:
- `main.py`: set `timeout_graceful_shutdown=5` on `uvicorn.Config`, so a hung request can't block the exit-1 restart and SIGTERM stays inside Swarm's 10 s grace period.
- `main.py`: return 1 whenever uvicorn stops without a stop signal (for example a lifespan startup failure). Today it returns 0, which Swarm's `any` restart condition still restarts.
- `test_real_process_sigterm_exits_0` is timing-dependent (about 10 s to come up); keep it, but it's the likeliest to flake on a loaded machine.

## First review: CHANGES REQUESTED

Findings, most severe first, and what was done:

1. **[major] supervisor.py `backoff()` overflow.** `2 ** (failures - 1)` overflows float at 1,025 failures (about 7 days at the 600 s cap). It raised inside `run_pass`'s `except`, killed `gather`, and cancelled every loop while the web server stayed up, with no trace. **Fixed:** exponent capped at 30. `serve()` now watches the supervisor task: if it ever ends, it logs, stops the web server and exits 1, so Swarm restarts the service. Tests: `test_backoff_never_overflows`, `test_long_failure_streak_leaves_siblings_running`, `test_serve_exits_1_when_loops_die`.
2. **[minor] web.py: `http.disconnect` mid-body was treated as end of body**, so a route could act on a truncated form. **Fixed:** on disconnect the middleware returns without calling the app. Test: `test_disconnect_mid_body_never_reaches_route`.
3. **[minor] web.py: `hmac.compare_digest` on non-ASCII str raised TypeError (500).** **Fixed:** bytes comparison. Test: `test_non_ascii_csrf_token_is_403_not_500`.
4. **[minor] supervisor.py: a sync callable returning a coroutine counted as success without being awaited.** **Fixed:** awaitable results are awaited. Test: `test_sync_callable_returning_coroutine_is_awaited`.
5. **[minor] `/healthz` exposed raw exception text** (could carry API-key URLs or Discord IDs) to every LAN device. **Fixed:** `last_error` holds the exception type only; the full text stays in the log. Test: `test_last_error_is_type_only`.
6. **[minor] config.example.yaml lacked `console.allowed_hosts` and the `feedback:` block.** **Fixed.**

Main-session questions, reviewer's answers:

- **Host allowlist:** sound and necessary against DNS rebinding. The reviewer suggested a restrictive code default with deployment names in `config.yaml`, so a missing name fails loudly at deploy. **Adopted:** default `localhost`, `127.0.0.1`; `config.example.yaml` lists `recommender.swarm.localdomain` and `media_plex-recommender-console`. Recorded in plan §5 Exposure; the NPM Host check was added to T27, and the config step to T9.
- **CSRF tokens:** acceptable as designed (unbound, per-process key, 7 days).
- **Signal override:** correct for uvicorn 0.55. **Added** `test_real_process_sigterm_exits_0` so a uvicorn change that breaks it shows up.
- **Event loop, prod config compatibility:** OK.

Missing tests listed by the reviewer: all added (above, plus `test_custom_methods_need_csrf`, `test_allowed_hosts_from_config`, `test_listen_parsing`, `test_cli_console_uses_console_secrets`, `test_register_after_start_refused`).

Non-blocking notes taken: the CSRF check now applies to every method except GET/HEAD/OPTIONS; `[::]:8080` parses; registering a loop after start raises. Carried forward:
- When htmx is vendored (T24), set `htmx-config` `includeIndicatorStyles: false` (CSP blocks its injected style), and avoid `style=` attributes in swapped HTML.
- Keep sync pass timeouts under Swarm's 10 s stop grace period, or raise it in T9.
- Loops must be registered before `serve()` starts the supervisor (now enforced).
