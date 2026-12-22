"""One JSON line per observation. Callers supply verified names and classifications."""
import json
import logging
import re
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from threading import Lock


_FIELDS = frozenset({
    "app_name", "app_version", "template_version", "agent_id", "session_id", "run_id",
    "stage", "status", "reason", "step_id", "model_call_id", "invocation_id",
    "elapsed_ms", "first_response_ms", "tool_name", "service_name",
})
_logger = logging.getLogger(__name__)
_logger.propagate = False
_logger.setLevel(logging.INFO)
# Both the catalog's change notices and its failure diagnostics already contain
# complete JSON records. Keep the host's formatters from wrapping those lines.
_catalog = (logging.getLogger("uvicorn.error.mcp_audit"), logging.getLogger("app.framework.tools"))
_previous = {}
_lock = Lock()
_users = 0


class _Console(logging.Handler):
    def emit(self, record):
        print(record.getMessage(), file=sys.stderr, flush=True)


_console = _Console()


@asynccontextmanager
async def console_logging():
    """Share a single handler across overlapping application lifespans."""
    global _users
    with _lock:
        if not _users:
            _logger.addHandler(_console)
            for logger in _catalog:
                _previous[logger] = logger.propagate, logger.level
                logger.propagate = False
                logger.setLevel(logging.INFO)
                logger.addHandler(_console)
        _users += 1
    try:
        yield
    finally:
        with _lock:
            _users -= 1
            if not _users:
                _logger.removeHandler(_console)
                for logger in _catalog:
                    logger.removeHandler(_console)
                    logger.propagate, level = _previous.pop(logger)
                    logger.setLevel(level)


def emit(event: str, *, level="INFO", **fields):
    if type(event) is not str or not _logger.handlers:
        return  # Avoid logging.lastResort outside an application lifespan.
    try:
        payload = {"time": datetime.now(UTC).isoformat(), "level": level, "event": event}
        for key, value in fields.items():
            if key not in _FIELDS or type(value) not in (str, int, float):
                continue
            if key in ("tool_name", "service_name") and not (
                type(value) is str and re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", value)
            ):
                continue
            payload[key] = value
        _logger.log(logging.getLevelName(level), json.dumps(payload, allow_nan=False))
    except Exception:
        # A broken console must not abort delivery or cause a second diagnostic.
        pass
