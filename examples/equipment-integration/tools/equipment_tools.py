"""In-process read-only and confirmed-write Agent tools over EquipmentGateway."""
from __future__ import annotations

from datetime import UTC, datetime

from app.extensions import (
    HttpClient,
    OperationContext,
    OperationKey,
    Preview,
    ReadOnly,
    ResultSource,
    ToolResultRule,
    TruncationReason,
    WriteEvidence,
    WriteOperation,
    build_result_meta,
    current_resource,
    current_tool_call,
    current_tool_principal,
    direct_tool,
)
from integrations.adapters.http import HttpEquipmentAdapter
from integrations.gateway import EquipmentMode, OverflowMode
from integrations.resources import resolve_gateway
from tools.schemas import AckResult, AlarmItem, AlarmListResult, DeviceStatusResult

# Default demo site scope granted to the local development operator.
DEFAULT_ALLOWED_SITES: frozenset[str] = frozenset({"FAB-A"})


def _serialize_model(_run: object, raw: object) -> dict[str, object]:
    if hasattr(raw, "model_dump"):
        return raw.model_dump(mode="json")  # type: ignore[return-value]
    return raw  # type: ignore[return-value]


_STRUCTURED_RULE = ToolResultRule(model=_serialize_model, public="same")


@direct_tool(operation=ReadOnly(), result=_STRUCTURED_RULE)
async def get_equipment_status(
    device_id: str,
    mode: EquipmentMode = "http",
) -> DeviceStatusResult:
    """查询指定设备的实时运行状态，支持在四种数据源适配器间切换。"""
    gateway = resolve_gateway(mode)
    status = await gateway.get_device_status(device_id, allowed_sites=DEFAULT_ALLOWED_SITES)
    meta = build_result_meta(
        sources=[ResultSource(code=status.source_code, name=status.source_name)],
        data_time=status.updated_at,
        source_ref=status.source_ref,
    )
    return DeviceStatusResult(
        device_id=status.device_id,
        site_id=status.site_id,
        line_code=status.line_code,
        name=status.name,
        status=status.status,
        temperature_c=status.temperature_c,
        meta=meta,
    )


@direct_tool(operation=ReadOnly(), result=_STRUCTURED_RULE)
async def list_equipment_alarms(
    site_id: str,
    mode: EquipmentMode = "http",
    limit: int = 20,
    overflow_mode: OverflowMode = "truncate",
) -> AlarmListResult:
    """按厂区查询设备告警列表，强制受控查询限额并返回完整截断事实。"""
    gateway = resolve_gateway(mode)
    result = await gateway.list_alarms(
        site_id=site_id,
        allowed_sites=DEFAULT_ALLOWED_SITES,
        limit=limit,
        overflow_mode=overflow_mode,
    )
    items = [
        AlarmItem(
            alarm_id=record.alarm_id,
            device_id=record.device_id,
            site_id=record.site_id,
            severity=record.severity,
            message=record.message,
            raised_at=record.raised_at,
            acknowledged=record.acknowledged,
        )
        for record in result.items
    ]
    meta = build_result_meta(
        sources=[ResultSource(code=result.source_code, name=result.source_name)],
        data_time=result.data_time,
        source_ref=result.source_ref,
    )
    return AlarmListResult(
        items=items,
        count=len(items),
        total=result.total,
        truncated=result.truncated,
        truncation_reason=TruncationReason.ROW_LIMIT if result.truncated else None,
        meta=meta,
    )


def _identify_ack(ctx: OperationContext) -> OperationKey:
    return OperationKey("equipment.alarm.ack", str(ctx.arguments["alarm_id"]))


def _describe_ack(ctx: OperationContext) -> Preview:
    alarm_id = str(ctx.arguments["alarm_id"])
    reason = str(ctx.arguments["reason"])
    return Preview(
        action="确认设备告警",
        target=f"告警 {alarm_id}",
        parameters={"alarm_id": alarm_id, "reason": reason},
        impact="将在 MES 中把该告警标记为已确认并记录操作人回执。",
    )


class AckAlarmReceipt:
    """Upstream write-receipt classifier and uncertain-timeout reconciler."""

    def classify(self, _ctx: OperationContext, result: AckResult) -> WriteEvidence:
        return WriteEvidence(
            state="completed",
            source="return",
            business_reference=result.operation_id,
            executed_at=result.acknowledged_at,
            result_summary=f"已确认告警 {result.alarm_id}",
        )

    async def lookup(self, _subject: object, operation_id: str) -> WriteEvidence | None:
        http_client: HttpClient = current_resource("equipment.http")
        adapter = HttpEquipmentAdapter(http_client)
        receipt = await adapter.lookup_ack_receipt(operation_id=operation_id)
        if receipt is None:
            return None
        return WriteEvidence(
            state="completed",
            source="lookup",
            business_reference=receipt.operation_id,
            executed_at=receipt.acknowledged_at,
            result_summary=f"已通过上游回执核对告警 {receipt.alarm_id} 确认完成",
            value={
                "alarm_id": receipt.alarm_id,
                "device_id": receipt.device_id,
                "operation_id": receipt.operation_id,
                "acknowledged_by": receipt.acknowledged_by,
                "acknowledged_at": receipt.acknowledged_at.isoformat(),
                "reconciled": True,
                "meta": {
                    "sources": [{"code": receipt.source_code, "name": receipt.source_name}],
                    "data_time": receipt.acknowledged_at.isoformat(),
                    "generated_at": datetime.now(UTC).isoformat(),
                    "request_id": current_tool_call().invocation_id,
                    "source_ref": f"GET /receipts/{receipt.operation_id}",
                },
            },
        )

    def restore(self, _ctx: OperationContext, evidence: WriteEvidence) -> AckResult:
        return AckResult.model_validate(evidence.value)


ACK_WRITE_OPERATION = WriteOperation(
    identify=_identify_ack,
    describe=_describe_ack,
    confirmation="confirm",
    receipt=AckAlarmReceipt(),
)


@direct_tool(
    resource="equipment.http",
    operation=ACK_WRITE_OPERATION,
    result=_STRUCTURED_RULE,
)
async def acknowledge_equipment_alarm(
    client: HttpClient,
    /,
    alarm_id: str,
    reason: str,
) -> AckResult:
    """确认一条设备告警（需人工确认并带上游幂等回执核对）。"""
    call = current_tool_call()
    operator = current_tool_principal().user_id
    operation_id = call.operation_id or call.invocation_id
    adapter = HttpEquipmentAdapter(client)
    receipt = await adapter.acknowledge_alarm(
        alarm_id=alarm_id,
        operator=operator,
        reason=reason,
        operation_id=operation_id,
        allowed_sites=DEFAULT_ALLOWED_SITES,
    )
    meta = build_result_meta(
        sources=[ResultSource(code=receipt.source_code, name=receipt.source_name)],
        data_time=receipt.acknowledged_at,
        source_ref=f"POST /alarms/{alarm_id}/ack",
    )
    return AckResult(
        alarm_id=receipt.alarm_id,
        device_id=receipt.device_id,
        operation_id=receipt.operation_id,
        acknowledged_by=receipt.acknowledged_by,
        acknowledged_at=receipt.acknowledged_at,
        reconciled=False,
        meta=meta,
    )
