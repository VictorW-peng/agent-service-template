"""Standalone BusinessApp factory assembling the 4-source equipment integration demo.

This module is intentionally kept outside backend/app/business/agent.py so the
default minimal assistant and business template mounts remain completely pure.
"""
from __future__ import annotations

from agentscope.app.storage import AgentData

from app.extensions import Branding, BusinessApp
from integrations.mock.data import MockEquipmentDataset
from integrations.resources import make_equipment_resources
from tools.equipment_tools import (
    EXPOSED_EQUIPMENT_MCP_TOOLS,
    EquipmentMCPReceiptProvider,
    acknowledge_equipment_alarm,
    get_equipment_status,
    list_equipment_alarms,
)
from tools.routes import router as equipment_router


def build_equipment_application(
    *,
    dataset: MockEquipmentDataset | None = None,
    sync_workers: int | None = None,
    sync_queue_max_size: int | None = None,
    sync_timeout_seconds: float | None = None,
    enable_optional_archive: bool = False,
) -> BusinessApp:
    """Assemble a standalone BusinessApp demonstrating 4-source system integration and /mcp exposure."""
    return BusinessApp(
        agent=AgentData(name="equipment-assistant"),
        branding=Branding(
            name="设备巡检集成示范助手",
            welcome="可按 HTTP / 异步 SDK / 同步阻塞 SDK / 只读视图查询设备状态与告警，并支持人工确认写入。",
        ),
        resources=make_equipment_resources(
            dataset=dataset,
            sync_workers=sync_workers,
            sync_queue_max_size=sync_queue_max_size,
            sync_timeout_seconds=sync_timeout_seconds,
            enable_optional_archive=enable_optional_archive,
        ),
        local_tools=(
            get_equipment_status,
            list_equipment_alarms,
            acknowledge_equipment_alarm,
        ),
        exposed_mcp_tools=EXPOSED_EQUIPMENT_MCP_TOOLS,
        mcp_receipt_provider=EquipmentMCPReceiptProvider(),
        router=equipment_router,
    )


application = build_equipment_application()
