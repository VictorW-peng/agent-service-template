"""Offline httpx.MockTransport simulating an internal MES equipment HTTP service."""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import httpx

from integrations.gateway import AcknowledgeReceipt, ReceiptOwner
from integrations.mock.data import MockEquipmentDataset

SOURCE_CODE = "mes_http"
SOURCE_NAME = "MES 设备 HTTP 服务"


def _parse_owner(fields: Mapping[str, Any]) -> tuple[ReceiptOwner | None, bool]:
    app_id = fields.get("owner_application_id")
    kind = fields.get("owner_subject_kind")
    subject_id = fields.get("owner_subject_id")
    raw = (app_id, kind, subject_id)
    if all(value is None for value in raw):
        return None, True
    if not all(isinstance(value, str) and value for value in raw):
        return None, False
    return ReceiptOwner(application_id=app_id, subject_kind=kind, subject_id=subject_id), True


def _serialize_receipt(receipt: AcknowledgeReceipt) -> dict[str, Any]:
    return {
        "alarm_id": receipt.alarm_id,
        "device_id": receipt.device_id,
        "operation_id": receipt.operation_id,
        "acknowledged_by": receipt.acknowledged_by,
        "acknowledged_at": receipt.acknowledged_at.isoformat(),
        "owner_application_id": receipt.owner.application_id if receipt.owner else None,
        "owner_subject_kind": receipt.owner.subject_kind if receipt.owner else None,
        "owner_subject_id": receipt.owner.subject_id if receipt.owner else None,
    }


def build_mock_transport(dataset: MockEquipmentDataset) -> httpx.MockTransport:
    """Build a deterministic offline MockTransport backed by MockEquipmentDataset."""

    async def handler(request: httpx.Request) -> httpx.Response:
        dataset.record_correlation(
            request.headers.get("X-Agent-Run-ID"),
            request.headers.get("X-Agent-Invocation-ID"),
        )
        path = request.url.path

        if request.method == "GET" and path.startswith("/devices/"):
            device_id = path.removeprefix("/devices/")
            device = dataset.get_device(
                device_id,
                source_code=SOURCE_CODE,
                source_name=SOURCE_NAME,
                source_ref=f"GET {path}",
            )
            if device is None:
                return httpx.Response(404, json={"error": "DEVICE_NOT_FOUND"})
            return httpx.Response(
                200,
                json={
                    "device_id": device.device_id,
                    "site_id": device.site_id,
                    "line_code": device.line_code,
                    "name": device.name,
                    "status": device.status,
                    "temperature_c": device.temperature_c,
                    "updated_at": device.updated_at.isoformat() if device.updated_at else None,
                },
            )

        if request.method == "GET" and path == "/alarms":
            site_id = request.url.params.get("site_id", "")
            cursor = request.url.params.get("cursor")
            page_size = int(request.url.params.get("page_size", "3"))
            offset = int(cursor) if cursor else 0
            all_rows = dataset.list_alarms_for_site(site_id)
            chunk = all_rows[offset : offset + page_size]
            next_offset = offset + len(chunk)
            has_more = next_offset < len(all_rows)
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "alarm_id": item.alarm_id,
                            "device_id": item.device_id,
                            "site_id": item.site_id,
                            "severity": item.severity,
                            "message": item.message,
                            "raised_at": item.raised_at.isoformat(),
                            "acknowledged": item.acknowledged,
                            "acknowledged_by": item.acknowledged_by,
                            "operation_id": item.operation_id,
                        }
                        for item in chunk
                    ],
                    "has_more": has_more,
                    "next_cursor": str(next_offset) if has_more else None,
                    "total": len(all_rows),
                },
            )

        if request.method == "GET" and path.startswith("/alarms/"):
            alarm_id = path.removeprefix("/alarms/")
            alarm = dataset.get_alarm(alarm_id)
            if alarm is None:
                return httpx.Response(404, json={"error": "ALARM_NOT_FOUND"})
            return httpx.Response(
                200,
                json={
                    "alarm_id": alarm.alarm_id,
                    "device_id": alarm.device_id,
                    "site_id": alarm.site_id,
                    "severity": alarm.severity,
                    "message": alarm.message,
                    "raised_at": alarm.raised_at.isoformat(),
                    "acknowledged": alarm.acknowledged,
                    "acknowledged_by": alarm.acknowledged_by,
                    "operation_id": alarm.operation_id,
                },
            )

        if request.method == "POST" and path.startswith("/alarms/") and path.endswith("/ack"):
            alarm_id = path.removeprefix("/alarms/").removesuffix("/ack")
            body = json.loads(request.content.decode("utf-8"))
            owner, owner_valid = _parse_owner(body)
            if not owner_valid:
                return httpx.Response(400, json={"error": "INVALID_RECEIPT_OWNER"})
            receipt, err = dataset.acknowledge_alarm(
                alarm_id=alarm_id,
                operator=str(body.get("operator", "")),
                operation_id=str(body.get("operation_id", "")),
                source_code=SOURCE_CODE,
                source_name=SOURCE_NAME,
                owner=owner,
            )
            if err == "ALARM_NOT_FOUND":
                return httpx.Response(404, json={"error": err})
            if err == "ALARM_ALREADY_ACKNOWLEDGED":
                return httpx.Response(409, json={"error": err})
            assert receipt is not None
            # Simulate an ambiguous upstream timeout AFTER server-side commit!
            if dataset.consume_timeout_fault(alarm_id):
                raise httpx.ReadTimeout("Simulated timeout after upstream commit", request=request)
            return httpx.Response(200, json=_serialize_receipt(receipt))

        if request.method == "GET" and path.startswith("/receipts/"):
            operation_id = path.removeprefix("/receipts/")
            owner, owner_valid = _parse_owner(request.url.params)
            if not owner_valid:
                return httpx.Response(404, json={"error": "RECEIPT_NOT_FOUND"})
            receipt = dataset.get_receipt(operation_id, owner=owner)
            if receipt is None:
                return httpx.Response(404, json={"error": "RECEIPT_NOT_FOUND"})
            return httpx.Response(200, json=_serialize_receipt(receipt))

        return httpx.Response(404, json={"error": "UNKNOWN_ENDPOINT"})

    return httpx.MockTransport(handler)
