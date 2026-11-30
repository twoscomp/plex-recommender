Task: T2    Date: 2026-11-30    Result: PASS (after review re-run; see last section)
Suite: 96/96 passed  (command: uv run pytest -q)

New/changed tests (all added to tests/test_web.py; existing tests untouched):
- test_token_after_large_field_still_accepted — urlencoded token after a 500 KB field is found (M1.10 CSRF)
- test_origin_port_or_host_mismatch_refused — Origin with another port, suffix host, path trick, userinfo trick all 403
- test_origin_and_host_case_insensitive — Host/Origin case differences accepted
- test_origin_scheme_behind_tls_proxy_accepted — https Origin with same host passes (scheme is deliberately not compared; NPM may terminate TLS)
- test_head_healthz_allowed — HEAD /healthz returns 200 (FAILS, see below)
- test_safe_methods_not_blocked — GET passes; OPTIONS isn't refused by the CSRF layer
- test_csrf_failure_blocks_route_side_effects — a refused POST never runs the route
- test_multi_message_body_token_in_last_chunk_and_replayed — raw ASGI, 3 body messages, token in 2nd chunk, route still receives full form
- test_multi_message_body_without_token_refused_and_oversize_413 — chunked without token 403; chunked >1 MB 413
- test_crashing_loop_does_not_stop_web_app — supervisor with a crashing loop runs alongside the app; / and /healthz stay 200, failures visible in /healthz loops (T5 decides 503)

Covered by existing tests: M1.10 scaffold and CSRF matrix (test_post_requires_csrf), M1.1 app side (unknown Host 400, no /docs), G1 (test_engine_import_does_not_load_web_deps), supervisor isolation/backoff/SystemExit/thread (test_supervisor.py), ConsoleSecrets (no Radarr/Sonarr/LiteLLM keys, names-only errors), healthz 200/503, config defaults and example file.

Failures:
- tests/test_web.py::test_head_healthz_allowed — HEAD /healthz gives 405 Method Not Allowed. Cause: src/recommender/console/web.py `@app.get("/healthz")` (FastAPI GET routes don't answer HEAD). Impact: any HEAD-based healthcheck (busybox `wget --spider`, a Kuma HTTP monitor set to HEAD) would report the console down. Not a stated acceptance criterion; fix with `@app.api_route("/healthz", methods=["GET","HEAD"])` or delete the test if the probe is known to use GET. Left failing on purpose rather than weakened.

Untested criteria (and why):
- Real uvicorn/SIGTERM exit 0 and port 8080 binding: not in pytest (needs a live socket and process); covered only by the main session's manual smoke test on 127.0.0.1:18080. I did not start the server.
- "Not reachable from the internet" (M1.1): ops, verified in T27.
- Cross-user/wrong-token-key across restart: covered at unit level only (test_csrf_token_expiry_and_forgery).
- Dockerfile install with uv 0.5.11: not run (no network).

Re-run (2026-11-30, after source fix):
Result: PASS    Suite: 77/77  (command: uv run pytest -q)
The HEAD /healthz finding is fixed (web.py:188 `api_route("/healthz", methods=["GET","HEAD"])`); tests/test_web.py::test_head_healthz_allowed now passes. No test was changed or weakened. The "Failures" section above describes the first run only.

Re-run after review (2026-11-30):
Result: PASS    Suite: 96/96  (command: uv run pytest -q)
Review fix -> test that fails if it regresses (no new tests needed; no test weakened):
1. Backoff overflow / serve stops if supervisor ends -> test_backoff_never_overflows, test_long_failure_streak_leaves_siblings_running (supervisor); test_serve_exits_1_when_loops_die (web)
2. No route call after http.disconnect mid-body -> test_disconnect_mid_body_never_reaches_route
3. Non-ASCII token is 403 not 500 -> test_non_ascii_csrf_token_is_403_not_500
4. Sync callable returning an awaitable is awaited -> test_sync_callable_returning_coroutine_is_awaited
5. last_error holds only the exception type -> test_last_error_is_type_only
6. CSRF on every method except GET/HEAD/OPTIONS -> test_custom_methods_need_csrf (PROPFIND 403)
7. allowed_hosts default and example config -> test_default_allowed_hosts_are_local_only, test_example_config_allows_deployment_hosts, test_allowed_hosts_from_config
8. `[::]:8080` listen -> test_listen_parsing (parametrized, includes [::]:8080)
9. Register after run() starts raises -> test_register_after_start_refused
Also present: test_real_process_sigterm_exits_0 (real process, SIGTERM -> exit 0), test_cli_console_uses_console_secrets. No leftover console process after the run.
Still untested: Dockerfile build with uv 0.5.11 (no network); T27 internet-reachability check.
