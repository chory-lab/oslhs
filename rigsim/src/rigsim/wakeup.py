"""One sleeping thread per device that calls `advance()` at the next modelled deadline (a valve closing), so the
close events are recorded even when nobody polls. Started with the device, never in a request: starting a thread
costs ~10 ms on Windows (far more under load), long enough to make a 20 ms valve look closed before the stack's
first status read. The thread waits on a condition variable; it uses no CPU between deadlines."""

from __future__ import annotations

import threading
import time


class Wakeup:
    def __init__(self, lock: threading.RLock, callback, name: str):
        self._cond = threading.Condition(lock)
        self._callback = callback
        self._due: float | None = None
        threading.Thread(target=self._run, name=f"rigsim-wakeup-{name}", daemon=True).start()

    def at(self, perf_time: float):
        """Call the callback (under the device lock) at or just after `perf_time` (time.perf_counter based)."""
        with self._cond:
            self._due = perf_time if self._due is None else min(self._due, perf_time)
            self._cond.notify()

    def _run(self):
        with self._cond:
            while True:
                if self._due is None:
                    self._cond.wait()
                    continue
                remaining = self._due - time.perf_counter()
                if remaining > 0:
                    self._cond.wait(remaining + 0.0005)
                    continue
                self._due = None
                try:
                    self._callback()
                except Exception as e:  # a model bug must not kill the thread silently
                    print(f"rigsim wakeup callback failed: {type(e).__name__}: {e}")
