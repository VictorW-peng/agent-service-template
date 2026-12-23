import json
import logging
import re
import time
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from threading import Lock
from typing import Protocol
from uuid import uuid4

audit_logger = logging.getLogger("uvicorn.error.mcp_audit")


class AuditSink(Protocol):
    def bind_script(self, skill: str, script: str, release: str | None) -> None: ...
    def script_input(self) -> AbstractContextManager[None]: ...
    async def prepare(self) -> None: ...
    def dispatched(self) -> None: ...
    async def finish(self, receipt) -> None: ...


@dataclass
class Invocation:
    run_id: str
    name: str
    initiator: str
    source: str
    service: str = "-"
    version: str = "-"
    invocation_id: str = field(default_factory=lambda: uuid4().hex)
    status: str | None = None
    dispatched: bool = False
    started: float = field(default_factory=time.monotonic, repr=False)

    audit: AuditSink | None = field(default=None, repr=False)
    authorization: str = "not_checked"
    basis: str | None = None
    reason: str | None = None
    duration_ms: int | None = None
    settled: bool = False
    request_id: str | None = None
    upstream_state: str | None = None
    operation_id: str | None = field(default=None, kw_only=True)
    _transition: Lock = field(default_factory=Lock, init=False, repr=False, compare=False)

    @property
    def interrupted_status(self):
        return "unknown" if self.dispatched else "not_sent"

    async def prepare(self, basis):
        self.authorization = "allowed"
        self.basis = basis
        if self.audit is None:
            raise RuntimeError("Tool audit is required")
        await self.audit.prepare()

    def dispatch(self, *, check_active=None, notify=None):
        # A synchronous SDK worker can race cancellation on the event loop.
        with self._transition:
            if self.status or self.dispatched or self.audit is None:
                raise RuntimeError("No execution permit")
            if check_active is not None:
                check_active()
            self.dispatched = True
            if notify is not None:
                # Queue the notice before settlement can run. The worker goes
                # straight to the business function without waiting for log I/O.
                notify(self.audit.dispatched)
                return
        self.audit.dispatched()

    def record(self, status, *, reason=None):
        """Freeze execution facts before any result authorization or projection."""
        with self._transition:
            if self.status is not None:
                return
            self.status = status = status or self.interrupted_status
        self.duration_ms = max(0, int((time.monotonic() - self.started) * 1000))
        self.reason = reason
        if (reason is None and status not in ("not_sent", "success", "unknown")
                and not (self.source == "mcp" and status == "failed")):
            self.reason = status
        if status == "denied":
            self.authorization = "denied"
        elif status == "access_unavailable":
            self.authorization = "unavailable"

    async def finish(self, status=None, *, reason=None, receipt=None):
        if self.settled:
            return
        self.record(status, reason=reason)
        self.settled = True
        if self.audit is not None:
            await self.audit.finish(receipt)


def public_copy(output):
    if not ((isinstance(output, str) and output.strip()) or (isinstance(output, dict) and output)):
        raise ValueError
    # Freeze the public copy before yielding control to the event sink.
    encoded = json.dumps(output, allow_nan=False, ensure_ascii=False)
    if re.search(r"(?<!\\)(?:\\\\)*\\u0000", encoded):  # PostgreSQL JSONB rejects U+0000.
        raise ValueError
    return json.loads(encoded.encode())


async def publish_summary(invocation, result, summarize, emit):
    name = invocation.name
    if summarize is None:
        return
    try:
        output = summarize(result)
        output = public_copy(output)
    except Exception:
        # A malformed optional summary is omitted without changing the execution outcome.
        return
    payload = dict(invocation_id=invocation.invocation_id, tool_call_id=uuid4().hex, name=name,
                   reply_id=None, initiator="business", source=invocation.source)
    await emit("tool.started", {**payload, "_entry_id": invocation.invocation_id + "/tool.started"})
    await emit("tool.finished", {**payload, "_entry_id": invocation.invocation_id + "/tool.finished",
                                 "status": "success", "output": output})
