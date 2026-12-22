"""Safe catalog diagnostics also used before the first run starts."""
import json
import logging
import re
import time
from datetime import UTC, datetime


def catalog_log(logger, source, reason=None, *, status=None, agent_id=None, run_id=None,
                binding=None, timing=None, level=logging.WARNING):
    try:
        fields = {"time": datetime.now(UTC).isoformat(), "level": logging.getLevelName(level),
                  "event": "catalog", "source": source, "reason": reason, "status": status,
                  "agent_id": agent_id, "run_id": run_id}
        if binding and re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", binding.name):
            fields.update(service_name=binding.name, version=binding.version)
        if timing:
            fields.update(stage=timing.stage, elapsed_ms=round((time.monotonic() - timing.start) * 1000))
        logger.log(level, json.dumps({key: value for key, value in fields.items() if value is not None}))
    except Exception:
        # A broken console must not disable an otherwise usable tool.
        pass
