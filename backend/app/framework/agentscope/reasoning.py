"""Keep protocol-only reasoning outside generic SDK state and display storage."""
import asyncio
import json
from collections import OrderedDict
from dataclasses import dataclass, field
from hashlib import sha256

from ..runtime.contracts import Login, Owner
from ..runtime.errors import BusinessFailure


def without_thinking(message):
    if not any(block.type == "thinking" for block in message.content):
        return message
    return message.model_copy(update={"content": [b for b in message.content if b.type != "thinking"]})


def protocol_messages(messages):
    return [without_thinking(message) for message in messages]


@dataclass(frozen=True)
class ProtocolKey:
    owner: Owner
    login: Login = field(repr=False)
    session: str
    endpoint: str
    model: str
    run: str
    reply: str


@dataclass(frozen=True)
class ProtocolMessage:
    identity: bytes
    body: str | None = field(repr=False)
    discovery: bool = False


def identity(text, calls):
    payload = json.dumps([text, calls], ensure_ascii=False, separators=(",", ":"))
    return sha256(payload.encode()).digest()


class ProtocolCache:
    """One service instance owns a byte-limited LRU. Expiry never slides on reads."""

    def __init__(self, limit=8 * 1024 * 1024, lifetime=900):
        self.limit = limit
        self.lifetime = lifetime
        self.rows = OrderedDict()
        self.size = 0

    def discard(self, key):
        if row := self.rows.pop(key, None):
            self.size -= row[1]
            row[2].cancel()

    def invalidate(self, *, access=None, session=None):
        for key in list(self.rows):
            if (session is None or key.session == session) and (
                    access is None or (key.owner == access.owner and key.login == access.login)):
                self.discard(key)

    def put(self, key, records, deadline):
        loop = asyncio.get_running_loop()
        size = 256 + sum(128 + len(r.body.encode()) for r in records)
        if size > self.limit or loop.time() >= deadline:
            return
        self.discard(key)
        while self.size + size > self.limit:
            self.discard(next(iter(self.rows)))
        self.rows[key] = records, size, loop.call_at(deadline, self.discard, key)
        self.size += size

    def get(self, key):
        row = self.rows.get(key)
        if not row:
            return ()
        if asyncio.get_running_loop().time() >= row[2].when():
            self.discard(key)
            return ()
        self.rows.move_to_end(key)
        return row[0]


class MissingProtocol(BusinessFailure):
    """Only complete past turns can be summarized when pairing is unavailable."""
    code = "thinking_history_unavailable"
    public_message = "无法安全配对工具会话的思考字段，请新建会话。"


class MissingHistory(MissingProtocol):
    """An old turn can be summarized. A current tool chain cannot."""


class OfficialHistory:
    def __init__(self, cache, access, session, endpoint, model, branch):
        self.cache = cache
        self.access = access
        self.scope = (access.owner, access.login, session, endpoint, model)
        self.model = model
        self.branch = frozenset(branch)
        self.pending = {}
        self.checked = {}
        self.deadline = asyncio.get_running_loop().time() + cache.lifetime

    def record(self, reply, text, calls, reasoning):
        discovery = bool(calls) and all(name == "discover_capabilities" for _, name, _ in calls)
        row = ProtocolMessage(identity(text, calls), reasoning, discovery)
        self.pending.setdefault(reply, []).append(row)

    def publication(self, state, reply, run):
        entry = next((item for item in state["history"] if item["id"] == reply), {})
        records = tuple(self.pending.get(reply, ()))
        if (not entry.get("native_projection_v1") or entry.get("native_withheld")
                or not records or any(row.body is None for row in records)):
            return None
        key = ProtocolKey(*self.scope, run, reply)
        cache, deadline = self.cache, self.deadline
        return lambda: cache.put(key, records, deadline)

    async def previous(self, attempt, key):
        """Check the public receipt, never the presentation text, once per run."""
        rows = self.cache.get(key)
        if not rows:
            raise MissingHistory()
        now = asyncio.get_running_loop().time()
        if key not in self.checked:
            if not attempt.read_delivered:
                raise MissingHistory()
            run = await attempt.read_delivered(key.run)
            blocks = [b for b in run["thinking"] if b["reply_id"] == key.reply]
            if (run["status"] != "completed" or run["session_id"] != key.session
                    or any(b["body_status"] != "available" for b in blocks)
                    or (not blocks and any(r.body for r in rows))):
                self.cache.discard(key)
                raise MissingHistory()
            remaining = min((b["remaining_ms"] / 1000 for b in blocks), default=self.cache.lifetime)
            self.checked[key] = now + remaining
        if self.checked[key] <= now:
            self.cache.discard(key)
            raise MissingHistory()
        return rows

    def valid(self, keys):
        now = asyncio.get_running_loop().time()
        # Login providers expose a recheck interval, not an absolute expiry.
        # A cached copy never extends the current runtime authorization.
        return (now < self.access.authorization_deadline
                and all(now < self.checked[k] and self.cache.get(k) for k in keys))

    async def attach(self, attempt, formatter, messages, wire, keys=None):
        """Match formatted assistant messages in order, including parallel calls."""
        from .outline import delivered

        index = 0
        for msg in messages:
            if msg.role != "assistant":
                continue
            formatted = [m for m in await formatter.format([msg]) if m["role"] == "assistant"]
            if not formatted:
                continue
            current = msg.id in attempt.reply_ids
            if current:
                records = self.pending.get(msg.id, ())
            else:
                entry = attempt.retention.history.get(msg.id, {})
                run = entry.get("message", {}).get("run_id")
                if run not in self.branch or not entry.get("native_projection_v1") or not await delivered(attempt, msg):
                    raise MissingHistory()
                key = ProtocolKey(*self.scope, run, msg.id)
                records = await self.previous(attempt, key)
                if keys is not None:
                    keys.add(key)
            # Internal discovery pairs can be trimmed before dispatch or save.
            if len(records) != len(formatted):
                records = [record for record in records if not record.discovery]
            if len(records) != len(formatted):
                raise MissingProtocol() if current else MissingHistory()
            for raw, record in zip(formatted, records):
                while index < len(wire) and wire[index]["role"] != "assistant":
                    index += 1
                content = raw.get("content") or []
                calls = [(c["id"], c["function"]["name"], c["function"]["arguments"])
                         for c in raw.get("tool_calls", ())]
                if (index == len(wire) or wire[index] != raw or record.body is None
                        or any(part["type"] != "text" for part in content)
                        or identity("".join(part["text"] for part in content), calls) != record.identity):
                    raise MissingProtocol() if current else MissingHistory()
                wire[index]["reasoning_content"] = record.body
                index += 1
        if any(m["role"] == "assistant" for m in wire[index:]):
            raise MissingProtocol()
