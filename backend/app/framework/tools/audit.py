import json
import logging
import re
import time
from dataclasses import dataclass, field
from uuid import uuid4

audit_logger = logging.getLogger("uvicorn.error.mcp_audit")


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

    @property
    def interrupted_status(self):
        return "unknown" if self.dispatched else "not_sent"

    def audit(self, status=None):
        if self.status is not None:
            return
        self.status = status
        name = self.name if self.source != "unknown" and re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", self.name) else "-"
        audit_logger.info("Tool call run=%s initiator=%s source=%s service=%s version=%s tool=%s status=%s "
                          "invocation_id=%s phase=%s elapsed_ms=%.0f",
                          self.run_id, self.initiator, self.source, self.service, self.version, name,
                          status or "unknown", self.invocation_id, "finished" if status else "started",
                          (time.monotonic() - self.started) * 1000)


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
        audit_logger.debug("Tool summary disabled run=%s invocation_id=%s", invocation.run_id, invocation.invocation_id)
        return
    try:
        output = summarize(result)
        output = public_copy(output)
    except Exception:
        audit_logger.warning("Tool summary omitted run=%s invocation_id=%s", invocation.run_id, invocation.invocation_id)
        return
    payload = dict(invocation_id=invocation.invocation_id, tool_call_id=uuid4().hex, name=name,
                   reply_id=None, initiator="business", source=invocation.source)
    await emit("tool.started", {**payload, "_entry_id": invocation.invocation_id + "/tool.started"})
    await emit("tool.finished", {**payload, "_entry_id": invocation.invocation_id + "/tool.finished",
                                 "status": "success", "output": output})
