"""Offline async SDK, blocking vendor SDK, and read-only paginated query view stubs."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from app.extensions import QueryPage
from integrations.gateway import AcknowledgeReceipt, AlarmRecord, DeviceStatus
from integrations.mock.data import MockEquipmentDataset


class AsyncEquipmentSdk:
    """Simulated asynchronous vendor SDK (e.g., FDC gRPC/WebSocket client)."""

    SOURCE_CODE = "fdc_async_sdk"
    SOURCE_NAME = "FDC 异步传感器接口"

    def __init__(self, dataset: MockEquipmentDataset) -> None:
        self._dataset = dataset
        self.started = False
        self.closed = False

    async def connect(self) -> None:
        await asyncio.sleep(0)
        self.started = True

    async def disconnect(self) -> None:
        await asyncio.sleep(0)
        self.closed = True

    async def fetch_device(self, device_id: str) -> DeviceStatus | None:
        await asyncio.sleep(0)
        return self._dataset.get_device(
            device_id,
            source_code=self.SOURCE_CODE,
            source_name=self.SOURCE_NAME,
            source_ref=f"fdc://devices/{device_id}",
        )

    async def fetch_alarm(self, alarm_id: str) -> AlarmRecord | None:
        await asyncio.sleep(0)
        return self._dataset.get_alarm(alarm_id)

    async def fetch_alarms(self, site_id: str) -> list[AlarmRecord]:
        await asyncio.sleep(0)
        return self._dataset.list_alarms_for_site(site_id)

    async def submit_ack(
        self,
        *,
        alarm_id: str,
        operator: str,
        operation_id: str,
    ) -> tuple[AcknowledgeReceipt | None, str | None]:
        await asyncio.sleep(0)
        return self._dataset.acknowledge_alarm(
            alarm_id=alarm_id,
            operator=operator,
            operation_id=operation_id,
            source_code=self.SOURCE_CODE,
            source_name=self.SOURCE_NAME,
        )

    async def find_receipt(self, operation_id: str) -> AcknowledgeReceipt | None:
        await asyncio.sleep(0)
        return self._dataset.get_receipt(operation_id)


class BlockingEquipmentSdk:
    """Simulated synchronous blocking vendor SDK (e.g., legacy PLC/C-extension driver)."""

    SOURCE_CODE = "plc_sync_sdk"
    SOURCE_NAME = "PLC 同步阻塞驱动"
    SLOW_DEVICE_ID = "EQ-SLOW"

    def __init__(self, dataset: MockEquipmentDataset) -> None:
        self._dataset = dataset
        self.connected = False
        self.closed = False

    def connect(self) -> None:
        self.connected = True

    def disconnect(self) -> None:
        self.closed = True

    def fetch_device_blocking(self, device_id: str) -> DeviceStatus | None:
        if device_id == self.SLOW_DEVICE_ID:
            self._dataset.slow_sdk_started.set()
            try:
                # Wait until released (with safety cap so orphaned threads never hang forever)
                self._dataset.slow_sdk_gate.wait(timeout=5.0)
            finally:
                self._dataset.slow_sdk_finished.set()
            return DeviceStatus(
                device_id=self.SLOW_DEVICE_ID,
                site_id="FAB-A",
                line_code="ETCH-01",
                name="慢响应老旧控制器",
                status="running",
                temperature_c=55.0,
                updated_at=datetime.now(UTC),
                source_code=self.SOURCE_CODE,
                source_name=self.SOURCE_NAME,
                source_ref="plc://EQ-SLOW",
            )
        return self._dataset.get_device(
            device_id,
            source_code=self.SOURCE_CODE,
            source_name=self.SOURCE_NAME,
            source_ref=f"plc://{device_id}",
        )

    def fetch_alarm_blocking(self, alarm_id: str) -> AlarmRecord | None:
        return self._dataset.get_alarm(alarm_id)

    def fetch_alarms_blocking(self, site_id: str) -> list[AlarmRecord]:
        return self._dataset.list_alarms_for_site(site_id)

    def submit_ack_blocking(
        self,
        *,
        alarm_id: str,
        operator: str,
        operation_id: str,
    ) -> tuple[AcknowledgeReceipt | None, str | None]:
        return self._dataset.acknowledge_alarm(
            alarm_id=alarm_id,
            operator=operator,
            operation_id=operation_id,
            source_code=self.SOURCE_CODE,
            source_name=self.SOURCE_NAME,
        )

    def find_receipt_blocking(self, operation_id: str) -> AcknowledgeReceipt | None:
        return self._dataset.get_receipt(operation_id)


class ReadOnlyAlarmView:
    """Simulated read-only paginated view (e.g., data warehouse / reporting replica)."""

    SOURCE_CODE = "dw_readonly_query"
    SOURCE_NAME = "设备主题只读视图"
    PAGE_SIZE = 2

    def __init__(self, dataset: MockEquipmentDataset) -> None:
        self._dataset = dataset
        self.opened = False
        self.closed = False

    def open(self) -> None:
        self.opened = True

    def close(self) -> None:
        self.closed = True

    def fetch_device_row(self, device_id: str) -> DeviceStatus | None:
        return self._dataset.get_device(
            device_id,
            source_code=self.SOURCE_CODE,
            source_name=self.SOURCE_NAME,
            source_ref=f"vw_equipment_status/{device_id}",
        )

    def fetch_alarm_page(
        self,
        site_id: str,
        cursor: str | None,
        remaining: int,
    ) -> QueryPage[AlarmRecord]:
        all_rows = self._dataset.list_alarms_for_site(site_id)
        offset = int(cursor) if cursor is not None else 0
        # Return strictly bounded pages with deterministic cursors and exact total
        batch_size = max(1, min(self.PAGE_SIZE, remaining))
        chunk = all_rows[offset : offset + batch_size]
        next_offset = offset + len(chunk)
        has_more = next_offset < len(all_rows)
        next_cursor = str(next_offset) if has_more else None
        return QueryPage(
            items=chunk,
            has_more=has_more,
            next_cursor=next_cursor,
            total=len(all_rows),
        )
