"""Managed resource registration and gateway resolution for the 4-source equipment example."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.extensions import HttpClient, ResourceRegistry, current_resource
from integrations.adapters.async_sdk import AsyncSdkEquipmentAdapter
from integrations.adapters.http import HttpEquipmentAdapter
from integrations.adapters.query import QueryEquipmentAdapter
from integrations.adapters.sync_sdk import SyncSdkEquipmentAdapter
from integrations.gateway import EquipmentGateway, EquipmentMode
from integrations.mock.data import MockEquipmentDataset
from integrations.mock.sdk import AsyncEquipmentSdk, BlockingEquipmentSdk, ReadOnlyAlarmView
from integrations.mock.transport import build_mock_transport

RESOURCE_NAMES: dict[EquipmentMode, str] = {
    "http": "equipment.http",
    "async_sdk": "equipment.async_sdk",
    "sync_sdk": "equipment.sync_sdk",
    "query": "equipment.query",
}


class _DisabledArchiveClient:
    """Placeholder optional resource demonstrating enabled=False status in /api/health."""

    def start(self) -> None:
        return None

    def close(self) -> None:
        return None


def make_equipment_resources(
    *,
    dataset: MockEquipmentDataset | None = None,
    sync_workers: int | None = None,
    sync_queue_max_size: int | None = None,
    sync_timeout_seconds: float | None = None,
    enable_optional_archive: bool = False,
) -> Callable[[ResourceRegistry], None]:
    """Create a BusinessApp.resources registration callback with configurable offline policies."""
    shared_dataset = dataset if dataset is not None else MockEquipmentDataset()

    def register(registry: ResourceRegistry) -> None:
        base_policy = registry.execution
        http_policy = base_policy.with_overrides(http_max_concurrency=8)
        async_policy = base_policy.with_overrides(async_max_concurrency=8)
        sync_policy = base_policy.with_overrides(
            timeout_seconds=sync_timeout_seconds,
            blocking_max_workers=sync_workers,
            queue_max_size=sync_queue_max_size,
        )
        query_policy = base_policy.with_overrides(query_max_rows=50)

        registry.register(
            "equipment.http",
            factory=lambda: HttpClient(
                "https://mes-equipment.internal",
                policy=http_policy,
                transport=build_mock_transport(shared_dataset),
                propagate_correlation=True,
                name="equipment.http",
            ),
            required=True,
        )
        registry.register(
            "equipment.async_sdk",
            factory=lambda: AsyncSdkEquipmentAdapter(
                AsyncEquipmentSdk(shared_dataset),
                policy=async_policy,
            ),
            required=True,
        )
        registry.register(
            "equipment.sync_sdk",
            factory=lambda: SyncSdkEquipmentAdapter(
                BlockingEquipmentSdk(shared_dataset),
                policy=sync_policy,
            ),
            required=True,
        )
        registry.register(
            "equipment.query",
            factory=lambda: QueryEquipmentAdapter(
                ReadOnlyAlarmView(shared_dataset),
                policy=query_policy,
            ),
            required=True,
        )
        registry.register(
            "equipment.optional_archive",
            factory=_DisabledArchiveClient,
            required=False,
            enabled=enable_optional_archive,
        )

    return register


def register_equipment_resources(registry: ResourceRegistry) -> None:
    """Default 1-argument BusinessApp.resources callback using an offline mock dataset."""
    make_equipment_resources()(registry)


def resolve_gateway(
    mode: EquipmentMode,
    *,
    getter: Callable[[str], Any] = current_resource,
) -> EquipmentGateway:
    """Resolve one of the 4 managed adapters behind the unified EquipmentGateway interface."""
    if mode not in RESOURCE_NAMES:
        raise ValueError(f"Unsupported equipment data-source mode: {mode}")
    resource = getter(RESOURCE_NAMES[mode])
    if mode == "http":
        return HttpEquipmentAdapter(resource)
    return resource
