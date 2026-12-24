"""Adapter 4: Controlled read-only paginated query view using CallRunner + QueryLimits.collect."""
from __future__ import annotations

from app.extensions import (
    BusinessError,
    CallRunner,
    ExecutionPolicy,
    QueryLimits,
    QueryPage,
    UpstreamExecutionState,
)
from integrations.gateway import (
    AcknowledgeReceipt,
    AlarmQueryResult,
    AlarmRecord,
    DeviceStatus,
    OverflowMode,
    ensure_site_allowed,
)
from integrations.mock.sdk import ReadOnlyAlarmView


class QueryEquipmentAdapter:
    """Managed read-only query adapter enforcing cursor integrity and row limits."""

    def __init__(self, view: ReadOnlyAlarmView, *, policy: ExecutionPolicy) -> None:
        self._view = view
        self._policy = policy
        self._runner = CallRunner(policy, name="equipment.query")

    def start(self) -> None:
        self._view.open()

    async def close(self) -> None:
        await self._runner.finish_with(self._view.close)

    async def get_device_status(
        self,
        device_id: str,
        *,
        allowed_sites: frozenset[str],
    ) -> DeviceStatus:
        device = await self._runner.run_blocking(lambda: self._view.fetch_device_row(device_id))
        if device is None:
            raise BusinessError(
                business_code="EQUIPMENT_NOT_FOUND",
                public_message=f"只读视图中未找到设备 {device_id}。",
                execution_state=UpstreamExecutionState.REJECTED,
            )
        ensure_site_allowed(device.site_id, allowed_sites)
        return device

    async def list_alarms(
        self,
        *,
        site_id: str,
        allowed_sites: frozenset[str],
        limit: int = 20,
        overflow_mode: OverflowMode = "truncate",
    ) -> AlarmQueryResult:
        ensure_site_allowed(site_id, allowed_sites)
        checked_limit = QueryLimits(max_rows=self._policy.query_max_rows).validate_requested(limit)
        limits = QueryLimits(max_rows=checked_limit, overflow_mode=overflow_mode)

        async def fetch_page(cursor: str | None, remaining: int) -> QueryPage[AlarmRecord]:
            return await self._runner.run_blocking(
                lambda: self._view.fetch_alarm_page(site_id, cursor, remaining)
            )

        window = await limits.collect(fetch_page)
        latest = max((item.raised_at for item in window.items), default=None)
        return AlarmQueryResult(
            items=window.items,
            truncated=window.truncated,
            total=window.total,
            data_time=latest,
            source_code=self._view.SOURCE_CODE,
            source_name=self._view.SOURCE_NAME,
            source_ref=f"vw_equipment_alarms?site_id={site_id}",
        )

    async def acknowledge_alarm(
        self,
        *,
        alarm_id: str,
        operator: str,
        reason: str,
        operation_id: str,
        allowed_sites: frozenset[str],
    ) -> AcknowledgeReceipt:
        raise BusinessError(
            business_code="READ_ONLY_DATASOURCE",
            public_message="受控只读查询数据源不支持写入操作。",
            execution_state=UpstreamExecutionState.NOT_SENT,
        )

    async def lookup_ack_receipt(self, *, operation_id: str) -> AcknowledgeReceipt | None:
        return None
