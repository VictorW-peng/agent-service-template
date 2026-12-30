"""Trusted task-context variables supplied by the platform for one run."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Asia/Shanghai"


def trusted_task_context_variables(now: datetime | None = None, *, timezone: str | None = None) -> dict[str, str]:
    """Return the only variables a task-context template may render."""
    name = timezone or DEFAULT_TIMEZONE
    try:
        zone = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Unknown task context time zone: {name}") from exc
    moment = (now or datetime.now(zone)).astimezone(zone)
    return {"current_date": moment.strftime("%Y-%m-%d"), "timezone": name}
