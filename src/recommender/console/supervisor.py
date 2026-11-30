"""Background loops for the console, each isolated: a crash is logged and retried with backoff.

A loop is one pass of work (`fn`) repeated every `every` seconds. A pass that raises never stops
the other loops, the web server or the bot: the supervisor logs it, waits (doubling from
`backoff_min` up to `backoff_max`) and tries again. Sync passes run in a worker thread, so a slow
SQLite write or HTTP call never blocks the event loop (DB connections are per thread).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

log = logging.getLogger(__name__)

Pass = Callable[[], Awaitable[Any] | Any]


@dataclass
class LoopState:
    name: str
    every: float
    runs: int = 0
    failures: int = 0              # consecutive; reset by a good pass
    last_ok_at: float | None = None
    last_error: str | None = None
    last_error_at: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"every_s": self.every, "runs": self.runs, "failures": self.failures,
                "last_ok_at": self.last_ok_at, "last_error": self.last_error, "last_error_at": self.last_error_at}


@dataclass
class _Loop:
    state: LoopState
    fn: Pass
    initial_delay: float


@dataclass
class Supervisor:
    backoff_min: float = 5.0
    backoff_max: float = 600.0
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    _loops: dict[str, _Loop] = field(default_factory=dict)
    _started: bool = False

    def every(self, name: str, seconds: float, fn: Pass, initial_delay: float = 0.0) -> None:
        if self._started:
            raise RuntimeError(f"loop {name!r} registered after the supervisor started; it would never run")
        if name in self._loops:
            raise ValueError(f"loop {name!r} already registered")
        self._loops[name] = _Loop(LoopState(name, seconds), fn, initial_delay)

    def states(self) -> dict[str, LoopState]:
        return {n: lp.state for n, lp in self._loops.items()}

    def backoff(self, failures: int) -> float:
        return min(self.backoff_max, self.backoff_min * 2 ** min(max(0, failures - 1), 30))

    async def run_pass(self, name: str) -> bool:
        """Run one pass of a loop and record the outcome. Never raises (except cancellation)."""
        lp = self._loops[name]
        st = lp.state
        try:
            if inspect.iscoroutinefunction(lp.fn):
                await lp.fn()
            else:
                res = await asyncio.to_thread(lp.fn)
                if inspect.isawaitable(res):   # e.g. a lambda wrapping an async call
                    await res
        except asyncio.CancelledError:
            raise
        except (Exception, SystemExit) as e:  # noqa: BLE001 - isolation is the point; logged with traceback
            st.runs += 1
            st.failures += 1
            # Only the type: /healthz is readable by any LAN device, and exception text can carry
            # URLs with API keys or Discord IDs. The full message and traceback go to the log.
            st.last_error = type(e).__name__
            st.last_error_at = self.clock()
            log.exception("loop %s failed (%d in a row); retrying in %.0f s", name, st.failures, self.backoff(st.failures))
            return False
        st.runs += 1
        if st.failures:
            log.info("loop %s recovered after %d failures", name, st.failures)
        st.failures = 0
        st.last_ok_at = self.clock()
        return True

    async def _run_loop(self, name: str) -> None:
        lp = self._loops[name]
        if lp.initial_delay:
            await self.sleep(lp.initial_delay)
        while True:
            ok = await self.run_pass(name)
            await self.sleep(lp.state.every if ok else self.backoff(lp.state.failures))

    async def run(self) -> None:
        """Run every registered loop until cancelled."""
        self._started = True
        if not self._loops:
            log.info("no background loops registered")
            await asyncio.Event().wait()
        tasks = [asyncio.create_task(self._run_loop(n), name=f"loop:{n}") for n in self._loops]
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
