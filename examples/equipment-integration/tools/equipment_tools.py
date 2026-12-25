"""In-process and embedded-/mcp read-only and confirmed-write Agent tools over EquipmentGateway."""
from __future__ import annotations

from app.extensions import (
    ExposedMCPTool,
    HttpClient,
    MCPAccessContext,
    MCPAccessDecision,
    MCPPrincipal,
    OperationContext,
    OperationKey,
    OperationReceipt,
    Preview,
    ReadOnly,
    ResultSource,
    SubjectKind,
    ToolResultRule,
    TruncationReason,
    UpstreamExecutionState,
    WriteEvidence,
    WriteOperation,
    build_result_meta,
    current_mcp_access_context,
    current_resource,
    current_tool_call,
    current_tool_principal,
    direct_tool,
)
from integrations.adapters.http import SOURCE_CODE as HTTP_SOURCE_CODE
from integrations.adapters.http import SOURCE_NAME as HTTP_SOURCE_NAME
from integrations.adapters.http import HttpEquipmentAdapter
from integrations.gateway import EquipmentMode, OverflowMode
from integrations.resources import resolve_gateway
from tools.schemas import AckResult, AlarmItem, AlarmListResult, DeviceStatusResult

# Default demo site scope granted to the local in-process development operator.
DEFAULT_ALLOWED_SITES: frozenset[str] = frozenset({"FAB-A"})

# Demo employee -> authorized plant scopes for delegated inbound /mcp calls.
MCP_USER_SITES: dict[str, frozenset[str]] = {
    "alice": frozenset({"FAB-A"}),
    "bob": frozenset({"FAB-B"}),
}


def _resolve_allowed_sites() -> frozenset[str]:
    """Use authorized plant scope from active /mcp call, or default local scope in-process."""
    mcp_ctx = current_mcp_access_context()
    if mcp_ctx is None:
        return DEFAULT_ALLOWED_SITES
    if mcp_ctx.result_scope is not None and "allowed_sites" in mcp_ctx.result_scope:
        raw_sites = mcp_ctx.result_scope["allowed_sites"]
        if isinstance(raw_sites, (tuple, list, set, frozenset)):
            return frozenset(str(site) for site in raw_sites)
    return MCP_USER_SITES.get(mcp_ctx.principal.subject_id, frozenset())


def authorize_equipment_mcp(ctx: MCPAccessContext) -> MCPAccessDecision:
    """Enforce employee identity and plant-level scope for inbound /mcp equipment tools."""
    if ctx.principal.subject_kind is SubjectKind.SERVICE:
        return MCPAccessDecision(allowed=False, business_code="SERVICE_ACCOUNT_FORBIDDEN")
    sites = MCP_USER_SITES.get(ctx.principal.subject_id)
    if not sites:
        return MCPAccessDecision(allowed=False, business_code="USER_SITE_SCOPE_MISSING")
    requested_site = ctx.arguments.get("site_id")
    if isinstance(requested_site, str) and requested_site not in sites:
        return MCPAccessDecision(allowed=False, business_code="SITE_SCOPE_DENIED")
    return MCPAccessDecision(allowed=True, result_scope={"allowed_sites": tuple(sorted(sites))})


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
    status = await gateway.get_device_status(device_id, allowed_sites=_resolve_allowed_sites())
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
        result_meta=meta,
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
        allowed_sites=_resolve_allowed_sites(),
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
        result_meta=meta,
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
        meta = build_result_meta(
            sources=[ResultSource(code=receipt.source_code, name=receipt.source_name)],
            data_time=receipt.acknowledged_at,
            source_ref=f"GET /receipts/{receipt.operation_id}",
        )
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
                "result_meta": meta.model_dump(mode="json"),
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
    mcp_ctx = current_mcp_access_context()
    allowed_sites = _resolve_allowed_sites()
    if mcp_ctx is not None:
        call = current_tool_call()
        operator = mcp_ctx.principal.subject_id
        operation_id = mcp_ctx.operation_id or call.operation_id or call.invocation_id
        owner_application_id: str | None = mcp_ctx.principal.application_id
        owner_subject_kind: str | None = mcp_ctx.principal.subject_kind.value
        owner_subject_id: str | None = mcp_ctx.principal.subject_id
    else:
        call = current_tool_call()
        operator = current_tool_principal().user_id
        operation_id = call.operation_id or call.invocation_id
        owner_application_id = None
        owner_subject_kind = None
        owner_subject_id = None
    adapter = HttpEquipmentAdapter(client)
    receipt = await adapter.acknowledge_alarm(
        alarm_id=alarm_id,
        operator=operator,
        reason=reason,
        operation_id=operation_id,
        allowed_sites=allowed_sites,
        owner_application_id=owner_application_id,
        owner_subject_kind=owner_subject_kind,
        owner_subject_id=owner_subject_id,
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
        result_meta=meta,
    )


class EquipmentMCPReceiptProvider:
    """MCP write-receipt provider reusing HttpEquipmentAdapter with strict 4-tuple owner isolation."""

    def __init__(self) -> None:
        self.source = ResultSource(code=HTTP_SOURCE_CODE, name=HTTP_SOURCE_NAME)

    def authorize(self, context: MCPAccessContext) -> MCPAccessDecision:
        if context.principal.subject_kind is SubjectKind.SERVICE:
            return MCPAccessDecision(allowed=False, business_code="SERVICE_ACCOUNT_FORBIDDEN")
        if context.principal.subject_id not in MCP_USER_SITES:
            return MCPAccessDecision(allowed=False, business_code="USER_SITE_SCOPE_MISSING")
        return MCPAccessDecision(allowed=True)

    async def lookup(self, operation_id: str, *, principal: MCPPrincipal) -> OperationReceipt | None:
        http_client: HttpClient = current_resource("equipment.http")
        adapter = HttpEquipmentAdapter(http_client)
        receipt = await adapter.lookup_ack_receipt(
            operation_id=operation_id,
            owner_application_id=principal.application_id,
            owner_subject_kind=principal.subject_kind.value,
            owner_subject_id=principal.subject_id,
        )
        if receipt is None:
            return None
        return OperationReceipt(
            operation_id=receipt.operation_id,
            execution_state=UpstreamExecutionState.COMPLETED,
            recorded_at=receipt.acknowledged_at,
            public_message=f"已确认告警 {receipt.alarm_id}",
            business_reference=f"{receipt.alarm_id}:{receipt.operation_id}",
        )


EXPOSED_EQUIPMENT_MCP_TOOLS: tuple[ExposedMCPTool, ...] = (
    ExposedMCPTool(
        get_equipment_status,
        required_scopes=("equipment.read",),
        authorize=authorize_equipment_mcp,
    ),
    ExposedMCPTool(
        list_equipment_alarms,
        required_scopes=("equipment.read",),
        authorize=authorize_equipment_mcp,
    ),
    ExposedMCPTool(
        acknowledge_equipment_alarm,
        required_scopes=("equipment.write",),
        authorize=authorize_equipment_mcp,
    ),
)
