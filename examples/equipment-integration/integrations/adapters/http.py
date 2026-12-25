"""Adapter 1: Managed HTTP client (HttpClient) implementing EquipmentGateway."""
from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import quote

from app.extensions import (
    BusinessError,
    DependencyError,
    DependencyErrorCode,
    HttpClient,
    QueryLimits,
    QueryPage,
    UpstreamExecutionState,
    read_request_extensions,
    write_request_extensions,
)
from integrations.gateway import (
    AcknowledgeReceipt,
    AlarmQueryResult,
    AlarmRecord,
    DeviceStatus,
    OverflowMode,
    ensure_site_allowed,
)

SOURCE_CODE = "mes_http"
SOURCE_NAME = "MES 设备 HTTP 服务"


def _optional_read_extensions() -> dict[str, object] | None:
    try:
        return read_request_extensions()
    except RuntimeError:
        return None


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    raise DependencyError(
        DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE,
        UpstreamExecutionState.UNKNOWN,
        "上游 HTTP 服务返回了非法时间戳格式。",
    )


def _parse_alarm(item: dict[str, Any]) -> AlarmRecord:
    raised_at = _parse_dt(item.get("raised_at"))
    if raised_at is None:
        raise DependencyError(
            DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE,
            UpstreamExecutionState.UNKNOWN,
            "上游告警记录缺少发生时间。",
        )
    return AlarmRecord(
        alarm_id=str(item["alarm_id"]),
        device_id=str(item["device_id"]),
        site_id=str(item["site_id"]),
        severity=str(item["severity"]),
        message=str(item["message"]),
        raised_at=raised_at,
        acknowledged=bool(item["acknowledged"]),
        acknowledged_by=item.get("acknowledged_by"),
        operation_id=item.get("operation_id"),
    )


class HttpEquipmentAdapter:
    """Anti-corruption adapter over a managed HttpClient (shared by tools and routes)."""

    def __init__(self, client: HttpClient) -> None:
        self._client = client

    async def get_device_status(
        self,
        device_id: str,
        *,
        allowed_sites: frozenset[str],
    ) -> DeviceStatus:
        encoded_device_id = quote(device_id, safe="")
        response = await self._client.get(
            f"/devices/{encoded_device_id}",
            extensions=_optional_read_extensions(),
        )
        if response.status_code == 404:
            raise BusinessError(
                business_code="EQUIPMENT_NOT_FOUND",
                public_message=f"未找到设备 {device_id}。",
                execution_state=UpstreamExecutionState.REJECTED,
            )
        if response.status_code >= 500:
            raise DependencyError(
                DependencyErrorCode.DEPENDENCY_UNAVAILABLE,
                UpstreamExecutionState.UNKNOWN,
                "MES 设备 HTTP 服务暂时不可用。",
            )
        if response.status_code >= 400:
            raise DependencyError(
                DependencyErrorCode.DEPENDENCY_REJECTED,
                UpstreamExecutionState.REJECTED,
                "MES 设备 HTTP 服务拒绝了本次查询。",
            )
        data = response.json()
        site_id = str(data["site_id"])
        ensure_site_allowed(site_id, allowed_sites)
        return DeviceStatus(
            device_id=str(data["device_id"]),
            site_id=site_id,
            line_code=str(data["line_code"]),
            name=str(data["name"]),
            status=str(data["status"]),
            temperature_c=float(data["temperature_c"]),
            updated_at=_parse_dt(data.get("updated_at")),
            source_code=SOURCE_CODE,
            source_name=SOURCE_NAME,
            source_ref=f"GET /devices/{device_id}",
        )

    async def list_alarms(
        self,
        *,
        site_id: str,
        allowed_sites: frozenset[str],
        limit: int = 20,
        overflow_mode: OverflowMode = "truncate",
    ) -> AlarmQueryResult:
        ensure_site_allowed(site_id, allowed_sites)
        policy_cap = QueryLimits(max_rows=self._client.policy.query_max_rows)
        checked_limit = policy_cap.validate_requested(limit)
        limits = QueryLimits(max_rows=checked_limit, overflow_mode=overflow_mode)

        async def fetch_page(cursor: str | None) -> QueryPage[AlarmRecord]:
            params: dict[str, Any] = {"site_id": site_id, "page_size": 3}
            if cursor is not None:
                params["cursor"] = cursor
            response = await self._client.get(
                "/alarms",
                params=params,
                extensions=_optional_read_extensions(),
            )
            if response.status_code >= 500:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_UNAVAILABLE,
                    UpstreamExecutionState.UNKNOWN,
                    "MES 告警 HTTP 服务暂时不可用。",
                )
            if response.status_code >= 400:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_REJECTED,
                    UpstreamExecutionState.REJECTED,
                    "MES 告警 HTTP 服务拒绝了本次查询。",
                )
            payload = response.json()
            return QueryPage(
                items=[_parse_alarm(item) for item in payload.get("items", ())],
                has_more=payload.get("has_more"),
                next_cursor=payload.get("next_cursor"),
                total=payload.get("total"),
            )

        window = await limits.collect(fetch_page)
        latest = max((item.raised_at for item in window.items), default=None)
        return AlarmQueryResult(
            items=window.items,
            truncated=window.truncated,
            total=window.total,
            data_time=latest,
            source_code=SOURCE_CODE,
            source_name=SOURCE_NAME,
            source_ref=f"GET /alarms?site_id={site_id}",
        )

    async def acknowledge_alarm(
        self,
        *,
        alarm_id: str,
        operator: str,
        reason: str,
        operation_id: str,
        allowed_sites: frozenset[str],
        owner_application_id: str | None = None,
        owner_subject_kind: str | None = None,
        owner_subject_id: str | None = None,
    ) -> AcknowledgeReceipt:
        # 1. Pre-flight read to check existence and site ownership BEFORE issuing write
        encoded_alarm_id = quote(alarm_id, safe="")
        check_resp = await self._client.get(
            f"/alarms/{encoded_alarm_id}",
            extensions=_optional_read_extensions(),
        )
        if check_resp.status_code == 404:
            raise BusinessError(
                business_code="ALARM_NOT_FOUND",
                public_message=f"未找到告警 {alarm_id}，未发起确认。",
                execution_state=UpstreamExecutionState.NOT_SENT,
            )
        if check_resp.status_code >= 400:
            raise DependencyError(
                DependencyErrorCode.DEPENDENCY_UNAVAILABLE,
                UpstreamExecutionState.NOT_SENT,
                "告警前置核验失败，未发起确认。",
            )
        alarm_data = check_resp.json()
        ensure_site_allowed(str(alarm_data["site_id"]), allowed_sites)

        # 2. Single marked write request (triggers deferred write guard when inside @direct_tool)
        try:
            write_ext: dict[str, object] | None = write_request_extensions()
        except RuntimeError:
            write_ext = None
        request_body: dict[str, object] = {
            "operator": operator,
            "reason": reason,
            "operation_id": operation_id,
        }
        if owner_application_id is not None:
            request_body["owner_application_id"] = owner_application_id
        if owner_subject_kind is not None:
            request_body["owner_subject_kind"] = owner_subject_kind
        if owner_subject_id is not None:
            request_body["owner_subject_id"] = owner_subject_id
        response = await self._client.post(
            f"/alarms/{encoded_alarm_id}/ack",
            json=request_body,
            headers={"Idempotency-Key": operation_id},
            extensions=write_ext,
        )
        if response.status_code == 409:
            raise BusinessError(
                business_code="ALARM_ALREADY_ACKNOWLEDGED",
                public_message=f"告警 {alarm_id} 已被确认，无需重复操作。",
                execution_state=UpstreamExecutionState.REJECTED,
            )
        if response.status_code >= 500:
            raise DependencyError(
                DependencyErrorCode.DEPENDENCY_UNAVAILABLE,
                UpstreamExecutionState.UNKNOWN,
                "MES 确认告警接口返回服务异常，执行结果未知。",
            )
        if response.status_code >= 400:
            raise DependencyError(
                DependencyErrorCode.DEPENDENCY_REJECTED,
                UpstreamExecutionState.REJECTED,
                "MES 拒绝了本次告警确认请求。",
            )
        payload = response.json()
        acked_at = _parse_dt(payload.get("acknowledged_at"))
        if acked_at is None:
            raise DependencyError(
                DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE,
                UpstreamExecutionState.UNKNOWN,
                "上游确认回执缺少确认时间。",
            )
        return AcknowledgeReceipt(
            alarm_id=str(payload["alarm_id"]),
            device_id=str(payload["device_id"]),
            operation_id=str(payload["operation_id"]),
            acknowledged_by=str(payload["acknowledged_by"]),
            acknowledged_at=acked_at,
            source_code=SOURCE_CODE,
            source_name=SOURCE_NAME,
            owner_application_id=payload.get("owner_application_id"),
            owner_subject_kind=payload.get("owner_subject_kind"),
            owner_subject_id=payload.get("owner_subject_id"),
        )

    async def lookup_ack_receipt(
        self,
        *,
        operation_id: str,
        owner_application_id: str | None = None,
        owner_subject_kind: str | None = None,
        owner_subject_id: str | None = None,
    ) -> AcknowledgeReceipt | None:
        encoded_operation_id = quote(operation_id, safe="")
        params: dict[str, str] = {}
        if owner_application_id is not None:
            params["owner_application_id"] = owner_application_id
        if owner_subject_kind is not None:
            params["owner_subject_kind"] = owner_subject_kind
        if owner_subject_id is not None:
            params["owner_subject_id"] = owner_subject_id
        response = await self._client.get(
            f"/receipts/{encoded_operation_id}",
            params=params or None,
            extensions=_optional_read_extensions(),
        )
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise DependencyError(
                DependencyErrorCode.DEPENDENCY_UNAVAILABLE,
                UpstreamExecutionState.NOT_SENT,
                "查询上游确认回执失败。",
            )
        payload = response.json()
        acked_at = _parse_dt(payload.get("acknowledged_at"))
        if acked_at is None:
            return None
        receipt = AcknowledgeReceipt(
            alarm_id=str(payload["alarm_id"]),
            device_id=str(payload["device_id"]),
            operation_id=str(payload["operation_id"]),
            acknowledged_by=str(payload["acknowledged_by"]),
            acknowledged_at=acked_at,
            source_code=SOURCE_CODE,
            source_name=SOURCE_NAME,
            owner_application_id=payload.get("owner_application_id"),
            owner_subject_kind=payload.get("owner_subject_kind"),
            owner_subject_id=payload.get("owner_subject_id"),
        )
        if owner_application_id is not None or owner_subject_kind is not None or owner_subject_id is not None:
            if (
                receipt.owner_application_id != owner_application_id
                or receipt.owner_subject_kind != owner_subject_kind
                or receipt.owner_subject_id != owner_subject_id
                or receipt.operation_id != operation_id
            ):
                return None
        return receipt
