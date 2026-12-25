"""Concurrency building blocks for link-swap (pure asyncio, no Telegram imports).

HelperPool  - one or more helper accounts; picks the least busy one that is not
              cooling down, and spaces out requests per account.
BotGates    - never two requests to the same foreign bot at the same time, with
              a minimum gap between requests to it.
InFlight    - the same link requested twice at once is fetched only once.
"""
import asyncio
import time
from contextlib import asynccontextmanager


class Helper:
    """One helper account (a started Pyrogram user client)."""

    def __init__(self, client, name: str, primary: bool = False, slots: int = 2):
        self.client = client
        self.name = name
        self.primary = primary            # the AutoPost account (may copy into DEST)
        self.slots = asyncio.Semaphore(slots)
        self.busy = 0
        self.next_ok = 0.0                # monotonic time before which it must rest
        self.done = 0
        self.failed = 0

    def resting(self) -> float:
        return max(0.0, self.next_ok - time.monotonic())


class HelperPool:
    def __init__(self, interval: float = 5.0):
        self.helpers = []
        self.interval = interval          # minimum gap between two requests of one account
        self._changed = asyncio.Event()

    def add(self, helper: Helper) -> None:
        self.helpers.append(helper)
        self._changed.set()

    def __len__(self) -> int:
        return len(self.helpers)

    def penalize(self, helper: Helper, seconds: float) -> None:
        """FloodWait or similar: let this account rest, others carry on."""
        helper.next_ok = max(helper.next_ok, time.monotonic() + seconds)

    def _pick(self):
        ready = sorted(self.helpers, key=lambda h: (h.resting() > 0, h.busy, h.done))
        return ready[0] if ready else None

    @asynccontextmanager
    async def acquire(self):
        if not self.helpers:
            raise RuntimeError("no helper account available")
        helper = self._pick()
        await helper.slots.acquire()
        helper.busy += 1
        try:
            wait = helper.resting()
            if wait > 0:
                await asyncio.sleep(wait)
            helper.next_ok = time.monotonic() + self.interval
            yield helper
        finally:
            helper.busy -= 1
            helper.slots.release()


class BotGates:
    """Serialises requests per foreign bot and keeps a gap between them."""

    def __init__(self, gap: float = 5.0):
        self.gap = gap
        self._locks = {}
        self._last = {}

    @asynccontextmanager
    async def gate(self, bot: str):
        lock = self._locks.setdefault(bot, asyncio.Lock())
        async with lock:
            wait = self.gap - (time.monotonic() - self._last.get(bot, -1e9))
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                yield
            finally:
                self._last[bot] = time.monotonic()


class InFlight:
    """run(key, factory): callers with the same key share one running task."""

    def __init__(self):
        self._tasks = {}

    async def run(self, key, factory):
        task = self._tasks.get(key)
        if task is None:
            task = asyncio.ensure_future(factory())
            self._tasks[key] = task
            task.add_done_callback(lambda _t, k=key: self._tasks.pop(k, None))
        # shield: one waiter being cancelled must not cancel the shared work
        return await asyncio.shield(task)

    def __len__(self) -> int:
        return len(self._tasks)
