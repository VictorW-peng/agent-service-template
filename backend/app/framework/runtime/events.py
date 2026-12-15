import asyncio
from collections import defaultdict

from .content import tool_identity, tool_key
from .errors import Missing


class Events:
    def __init__(self, store):
        self.store = store
        self.waiters = defaultdict(set)

    def notify(self, sid):
        for signal in self.waiters.get(sid, ()):
            signal.set()

    async def subscribe(self, sid, seq):
        signal = asyncio.Event()
        self.waiters[sid].add(signal)
        try:
            starts = {}
            if seq:
                for start in await self.store.tool_starts_at_cursor(sid, seq):
                    starts[tool_key(start)] = tool_identity(start)
            while True:
                signal.clear()
                rows = await self.store.events(sid, seq)
                for row in rows:
                    seq = row["seq"]
                    if row["type"].startswith("tool."):
                        key = tool_key(row)
                        if row["type"] == "tool.started":
                            starts[key] = tool_identity(row)
                        else:
                            row.update(starts.get(key, {}))
                    elif row["type"] == "run.ended":
                        starts.clear()
                    yield row
                try:
                    await asyncio.wait_for(signal.wait(), timeout=15)
                except TimeoutError:
                    yield None
        except Missing:
            yield {"type": "session.deleted", "session_id": sid, "seq": seq + 1}
        finally:
            self.waiters[sid].discard(signal)
            if not self.waiters[sid]:
                del self.waiters[sid]
