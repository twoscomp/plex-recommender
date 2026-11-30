# Review: T5 Discord bot core and health (G3)

**Final verdict: PASS** (third review; tester PASS 243/243)

## Second re-review: PASS
The shutdown flush and `ready_client()` are correct for discord.py 2.7.1. Its note was applied: `test_ready_client_only_when_usable` now also covers a ready client that then closes.

## First re-review: PASS, one minor (fixed)
A stop signal during `run_bot`'s close-after-error could cancel the client's close task, so `serve()`'s `bot.close()` raised `CancelledError` past `except Exception` and skipped `store.shutdown` (held answers lost). **Fixed:** nested try/except BaseException/finally, so the flush always runs. Test: `test_store_shutdown_runs_even_if_bot_close_is_cancelled`. Also from its T8 notes: `BotHolder.ready_client()` (test `test_ready_client_only_when_usable`), and T8 in tasks.md says the sender runs on the event loop and takes it once per send.

## First review: CHANGES REQUESTED

1. **[blocker] The bot could never reconnect after a restart.** In discord.py 2.7.1, `Client.close()` leaves `client.loop = MISSING`, and `login()` re-runs its setup only when `loop` is the original sentinel, so `clear()` + `start()` on the same client fails (heartbeat thread, every dispatch). One failed login at startup (Discord unreachable) would have killed DMs and digest answers until a manual restart. Verified in `client.py`. **Fixed:** `run_bot` takes a factory and builds a fresh `ConsoleBot` per attempt; `BotHolder` exposes the current client and one shared handler map (T8/T20 register handlers once). Each new client re-registers the dynamic items in `setup_hook`. Shutdown cancels the bot task before closing the client. Test: `test_restart_uses_a_fresh_client_with_a_working_loop` (real `ConsoleBot`, patched `static_login`).
2. **[minor] test-results.md was stale** after the post-tester `dispatch` change. Re-run requested.
3. **[minor] Dispatched items lost the real button labels and select options** (`from_custom_id` built placeholders, which discord.py swaps into the view). **Fixed:** built from the real item. Test: `test_dispatched_items_keep_the_real_look`.
4. **[minor] Templates weren't end-anchored**, so a too-long or bad custom_id passed construction and failed later. **Fixed:** `\Z`. Test: `test_bad_custom_ids_fail_at_build_time`.
5. **[minor] `DiscordRest` sleeps on retries.** Noted on T26: call from a worker thread with `retries=0` or 1.

Missing tests added: the real restart test above; `test_dispatch_through_discord_view_store` (legacy and Components V2 messages from component payloads, through discord.py's own `dispatch_view`); `test_repeated_restarts_keep_the_first_down_time`. The restart log now includes the exception message with the token redacted.

Checked by the reviewer: DynamicItem usage otherwise matches 2.7.1 (messages sent days earlier dispatch once the items are registered); `dispatch` meets the 3 s rule; no token logging; `/healthz` conditions hold for the outage and clear by themselves; `serve()` ordering and exit codes. Watch after T9: the T4 `held`/`unreadable` conditions could flip hourly if Seerr fails intermittently for one user.
