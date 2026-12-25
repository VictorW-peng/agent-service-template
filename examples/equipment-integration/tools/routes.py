"""Ordinary FastAPI business routes sharing the exact same managed resources and gateway."""
from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.extensions import (
    BusinessError,
    CapabilityUnavailableError,
    DependencyError,
    DependencyErrorCode,
    resource_for,
)
from integrations.gateway import EquipmentMode, OverflowMode
from integrations.resources import resolve_gateway
from tools.equipment_tools import DEFAULT_ALLOWED_SITES

router = APIRouter(prefix="/equipment", tags=["equipment"])


def _error_response(exc: Exception) -> JSONResponse:
    if isinstance(exc, CapabilityUnavailableError):
        return JSONResponse(
            status_code=503,
            content={"code": "DEPENDENCY_UNAVAILABLE", "message": exc.public_message},
        )
    if isinstance(exc, BusinessError):
        return JSONResponse(
            status_code=400,
            content={"code": exc.business_code, "message": exc.public_message},
        )
    if isinstance(exc, DependencyError):
        status = {
            DependencyErrorCode.QUERY_SCOPE_DENIED: 403,
            DependencyErrorCode.QUERY_LIMIT_EXCEEDED: 400,
            DependencyErrorCode.CONCURRENCY_EXCEEDED: 503,
            DependencyErrorCode.DEPENDENCY_TIMEOUT: 504,
        }.get(exc.code, 502)
        return JSONResponse(
            status_code=status,
            content={
                "code": exc.code.value,
                "execution_state": exc.execution_state.value,
                "message": exc.public_message,
            },
        )
    raise exc


@router.get("/alarms")
async def get_alarms_route(
    request: Request,
    site_id: str = Query(default="FAB-A"),
    mode: EquipmentMode = Query(default="http"),
    limit: int = Query(default=20, ge=1),
    overflow_mode: OverflowMode = Query(default="truncate"),
):
    """Query equipment alarms through the same managed resource & gateway as Agent tools."""
    gateway = resolve_gateway(mode, getter=lambda name: resource_for(request, name))
    try:
        result = await gateway.list_alarms(
            site_id=site_id,
            allowed_sites=DEFAULT_ALLOWED_SITES,
            limit=limit,
            overflow_mode=overflow_mode,
        )
    except (DependencyError, BusinessError, CapabilityUnavailableError) as exc:
        return _error_response(exc)
    return {
        "source_code": result.source_code,
        "source_name": result.source_name,
        "count": len(result.items),
        "total": result.total,
        "truncated": result.truncated,
        "items": [
            {
                "alarm_id": item.alarm_id,
                "device_id": item.device_id,
                "site_id": item.site_id,
                "severity": item.severity,
                "message": item.message,
                "raised_at": item.raised_at.isoformat(),
                "acknowledged": item.acknowledged,
            }
            for item in result.items
        ],
    }


@router.get("/{device_id}")
async def get_device_route(
    device_id: str,
    request: Request,
    mode: EquipmentMode = Query(default="http"),
):
    """Query equipment status through the same managed resource & gateway as Agent tools."""
    gateway = resolve_gateway(mode, getter=lambda name: resource_for(request, name))
    try:
        status = await gateway.get_device_status(device_id, allowed_sites=DEFAULT_ALLOWED_SITES)
    except (DependencyError, BusinessError, CapabilityUnavailableError) as exc:
        return _error_response(exc)
    return {
        "device_id": status.device_id,
        "site_id": status.site_id,
        "line_code": status.line_code,
        "name": status.name,
        "status": status.status,
        "temperature_c": status.temperature_c,
        "updated_at": status.updated_at.isoformat() if status.updated_at else None,
        "source_code": status.source_code,
        "source_name": status.source_name,
    }
