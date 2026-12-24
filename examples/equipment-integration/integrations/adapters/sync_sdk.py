"""Adapter 3: Synchronous blocking vendor SDK isolated via CallRunner.run_blocking."""
from __future__ import annotations

from app.extensions import (
    BusinessError,
    CallRunner,
    ExecutionPolicy,
    QueryLimits,
    UpstreamExecutionState,
)
from integrations.gateway import (
    AcknowledgeReceipt,
    AlarmQueryResult,
    DeviceStatus,
    OverflowMode,
    ensure_site_allowed,
)
from integrations.mock.sdk import BlockingEquipmentSdk


class SyncSdkEquipmentAdapter:
    """Managed blocking SDK adapter isolating slow threads with bounded worker slots."""

    def __init__(self, sdk: BlockingEquipmentSdk, *, policy: ExecutionPolicy) -> None:
        self._sdk = sdk
        self._policy = policy
        self._runner = CallRunner(policy, name="equipment.sync_sdk")

    def start(self) -> None:
        self._sdk.connect()

    async def close(self) -> None:
        # Defer SDK teardown until any abandoned late blocking thread actually exits.
        await self._runner.finish_with(self._sdk.disconnect)

    async def get_device_status(
        self,
        device_id: str,
        *,
        allowed_sites: frozenset[str],
    ) -> DeviceStatus:
        device = await self._runner.run_blocking(lambda: self._sdk.fetch_device_blocking(device_id))
        if device is None:
            raise BusinessError(
                business_code="EQUIPMENT_NOT_FOUND",
                public_message=f"未找到设备 {device_id}。",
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
        rows = await self._runner.run_blocking(lambda: self._sdk.fetch_alarms_blocking(site_id))
        window = QueryLimits(max_rows=checked_limit, overflow_mode=overflow_mode).select(
            rows,
            has_more=False,
            total=len(rows),
        )
        latest = max((item.raised_at for item in window.items), default=None)
        return AlarmQueryResult(
            items=window.items,
            truncated=window.truncated,
            total=window.total,
            data_time=latest,
            source_code=self._sdk.SOURCE_CODE,
            source_name=self._sdk.SOURCE_NAME,
            source_ref=f"plc://alarms/{site_id}",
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
        alarm = await self._runner.run_blocking(lambda: self._sdk.fetch_alarm_blocking(alarm_id))
        if alarm is None:
            raise BusinessError(
                business_code="ALARM_NOT_FOUND",
                public_message=f"未找到告警 {alarm_id}，未发起确认。",
                execution_state=UpstreamExecutionState.NOT_SENT,
            )
        ensure_site_allowed(alarm.site_id, allowed_sites)
        receipt, err = await self._runner.run_blocking(
            lambda: self._sdk.submit_ack_blocking(
                alarm_id=alarm_id,
                operator=operator,
                operation_id=operation_id,
            ),
            write=True,
        )
        if err is not None or receipt is None:
            raise BusinessError(
                business_code=err or "ALARM_ACK_REJECTED",
                public_message=f"告警 {alarm_id} 确认失败。",
                execution_state=UpstreamExecutionState.REJECTED,
            )
        return receipt

    async def lookup_ack_receipt(self, *, operation_id: str) -> AcknowledgeReceipt | None:
        return await self._runner.run_blocking(lambda: self._sdk.find_receipt_blocking(operation_id))
