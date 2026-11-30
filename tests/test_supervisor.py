import asyncio
import threading

from recommender.console.supervisor import Supervisor


class FakeTime:
    """Clock and sleep that advance instantly, so loop timing is tested without waiting."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self):
        return self.now

    async def sleep(self, s):
        self.sleeps.append(s)
        self.now += s
        await asyncio.sleep(0)


def _run_until(sup, cond, limit=200, timeout=10.0):
    """Let the loops run until cond() holds: at least `limit` event-loop turns, then (for passes in
    worker threads) keep going until `timeout` real seconds."""
    import time as _t

    async def go():
        task = asyncio.create_task(sup.run())
        deadline = _t.monotonic() + timeout
        n = 0
        while not cond() and (n < limit or _t.monotonic() < deadline):
            await asyncio.sleep(0 if n < limit else 0.001)
            n += 1
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())


def test_loop_crash_isolated(caplog):
    """A loop that keeps raising is logged and backed off; the other loop keeps its normal pace."""
    t = FakeTime()
    sup = Supervisor(backoff_min=5, backoff_max=40, clock=t.clock, sleep=t.sleep)
    good = []

    async def crashing():
        raise RuntimeError("boom")

    async def healthy():
        good.append(t.now)

    sup.every("crashing", 60, crashing)
    sup.every("healthy", 60, healthy)
    _run_until(sup, lambda: sup.states()["crashing"].failures >= 5 and len(good) >= 5)

    bad, ok = sup.states()["crashing"], sup.states()["healthy"]
    assert bad.failures >= 5 and bad.last_ok_at is None
    assert bad.last_error == "RuntimeError"   # type only: /healthz is LAN-readable
    assert ok.failures == 0 and ok.runs >= 5 and ok.last_error is None
    assert "loop crashing failed" in caplog.text and "boom" in caplog.text  # with traceback
    assert [sup.backoff(n) for n in range(1, 6)] == [5, 10, 20, 40, 40]   # doubling, capped


def test_backoff_resets_after_success():
    t = FakeTime()
    sup = Supervisor(backoff_min=5, backoff_max=600, clock=t.clock, sleep=t.sleep)
    calls = []

    async def flaky():
        calls.append(1)
        if len(calls) <= 2:
            raise ValueError("not yet")

    sup.every("flaky", 60, flaky)
    _run_until(sup, lambda: len(calls) >= 4)
    st = sup.states()["flaky"]
    assert st.failures == 0 and st.last_ok_at is not None
    assert st.last_error == "ValueError"   # kept until replaced
    assert t.sleeps[:4] == [5, 10, 60, 60]


def test_sync_pass_runs_in_worker_thread():
    """Sync passes (SQLite, HTTP) must not block the event loop."""
    t = FakeTime()
    sup = Supervisor(clock=t.clock, sleep=t.sleep)
    seen = []
    sup.every("sync", 60, lambda: seen.append(threading.current_thread() is threading.main_thread()))

    async def go():
        return await sup.run_pass("sync")

    assert asyncio.run(go()) is True
    assert seen == [False]


def test_system_exit_in_pass_is_isolated():
    t = FakeTime()
    sup = Supervisor(clock=t.clock, sleep=t.sleep)

    def exits():
        raise SystemExit("missing environment variables: X")

    sup.every("exits", 60, exits)
    assert asyncio.run(sup.run_pass("exits")) is False
    assert sup.states()["exits"].failures == 1


def test_initial_delay_and_duplicate_name():
    import pytest
    t = FakeTime()
    sup = Supervisor(clock=t.clock, sleep=t.sleep)
    sup.every("later", 60, lambda: None, initial_delay=30)
    with pytest.raises(ValueError):
        sup.every("later", 60, lambda: None)
    _run_until(sup, lambda: sup.states()["later"].runs >= 1)
    assert t.sleeps[0] == 30


def test_no_loops_runs_until_cancelled():
    sup = Supervisor()

    async def go():
        task = asyncio.create_task(sup.run())
        await asyncio.sleep(0.01)
        assert not task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())


# --- T2 review fixes -------------------------------------------------------------------------------
def test_backoff_never_overflows():
    sup = Supervisor(backoff_min=5, backoff_max=600)
    assert sup.backoff(1025) == sup.backoff(10_000) == 600


def test_long_failure_streak_leaves_siblings_running():
    """Past ~1025 straight failures the old backoff overflowed and took every loop down."""
    t = FakeTime()
    sup = Supervisor(backoff_min=5, backoff_max=600, clock=t.clock, sleep=t.sleep)
    good = []

    async def crashing():          # async: deterministic under the fake clock (no worker thread)
        raise RuntimeError("down for a week")

    async def healthy():
        good.append(1)

    sup.every("crashing", 60, crashing)
    sup.every("healthy", 60, healthy)
    sup._loops["crashing"].state.failures = 1100   # as if it had been failing for days
    _run_until(sup, lambda: sup.states()["crashing"].failures >= 1110, limit=2000)
    assert sup.states()["crashing"].failures >= 1110
    assert len(good) >= 5


def test_sync_callable_returning_coroutine_is_awaited():
    t = FakeTime()
    sup = Supervisor(clock=t.clock, sleep=t.sleep)
    done = []

    async def poll():
        done.append(1)

    async def failing():
        raise ValueError("bad")

    sup.every("wrapped", 60, lambda: poll())
    sup.every("wrapped_fail", 60, lambda: failing())
    assert asyncio.run(sup.run_pass("wrapped")) is True and done == [1]
    assert asyncio.run(sup.run_pass("wrapped_fail")) is False
    assert sup.states()["wrapped_fail"].last_error == "ValueError"


def test_last_error_is_type_only(caplog):
    t = FakeTime()
    sup = Supervisor(clock=t.clock, sleep=t.sleep)

    def leaky():
        raise RuntimeError("GET http://tautulli/api/v2?apikey=SECRET123 failed")

    sup.every("leaky", 60, leaky)
    asyncio.run(sup.run_pass("leaky"))
    assert sup.states()["leaky"].last_error == "RuntimeError"
    assert "SECRET123" not in str(sup.states()["leaky"].as_dict())
    assert "SECRET123" in caplog.text    # the owner can still read it in the service log


def test_register_after_start_refused():
    import pytest
    sup = Supervisor()

    async def go():
        task = asyncio.create_task(sup.run())
        await asyncio.sleep(0)
        with pytest.raises(RuntimeError):
            sup.every("late", 60, lambda: None)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())
