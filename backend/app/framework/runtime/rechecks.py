"""One monotonic schedule per active run or subscription."""
import asyncio


class Rechecks:
    def __init__(self, interval, check):
        self.loop = asyncio.get_running_loop()
        self.due = self.loop.time() + interval
        self.idle = asyncio.Event()
        self.idle.set()
        self.task = asyncio.create_task(self._run(interval, check))

    async def _run(self, interval, check):
        try:
            while True:
                await asyncio.sleep(self.due - self.loop.time())
                self.idle.clear()
                await check()
                self.due += interval
                now = self.loop.time()
                if self.due <= now:
                    # Coalesce missed ticks into one immediate check. If that
                    # also runs late, release delivery before starting a new cycle.
                    self.due = now + interval
                    await check()
                    now = self.loop.time()
                    if self.due <= now:
                        self.due = now + interval
                self.idle.set()
        finally:
            self.idle.set()

    async def ready(self):
        if self.loop.time() >= self.due and not self.task.done():
            self.idle.clear()
        await self.idle.wait()

    async def close(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
