"""Offline thread-safe equipment dataset shared across all four mock data sources."""
from __future__ import annotations

import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from integrations.gateway import AcknowledgeReceipt, AlarmRecord, DeviceStatus

BASE_TIME = datetime(2026, 12, 20, 8, 30, 0, tzinfo=UTC)


class MockEquipmentDataset:
    """Deterministic in-memory MES/FDC/PLC/DW dataset for offline verification."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._devices: dict[str, dict[str, object]] = {
            "EQ-101": {
                "device_id": "EQ-101",
                "site_id": "FAB-A",
                "line_code": "ETCH-01",
                "name": "刻蚀机 #101",
                "status": "alarm",
                "temperature_c": 68.4,
                "updated_at": BASE_TIME,
            },
            "EQ-102": {
                "device_id": "EQ-102",
                "site_id": "FAB-A",
                "line_code": "ETCH-01",
                "name": "刻蚀机 #102",
                "status": "running",
                "temperature_c": 42.1,
                "updated_at": BASE_TIME + timedelta(minutes=1),
            },
            "EQ-201": {
                "device_id": "EQ-201",
                "site_id": "FAB-B",
                "line_code": "LITHO-02",
                "name": "光刻机 #201",
                "status": "running",
                "temperature_c": 39.5,
                "updated_at": BASE_TIME + timedelta(minutes=2),
            },
        }
        self._alarms: dict[str, AlarmRecord] = {
            f"ALM-100{i}": AlarmRecord(
                alarm_id=f"ALM-100{i}",
                device_id="EQ-101" if i % 2 == 1 else "EQ-102",
                site_id="FAB-A",
                severity="critical" if i <= 2 else "warning",
                message=f"腔室温度波动告警 #{i}",
                raised_at=BASE_TIME + timedelta(minutes=i),
                acknowledged=False,
            )
            for i in range(1, 7)
        }
        self._alarms["ALM-2001"] = AlarmRecord(
            alarm_id="ALM-2001",
            device_id="EQ-201",
            site_id="FAB-B",
            severity="warning",
            message="FAB-B 光学对准偏移",
            raised_at=BASE_TIME + timedelta(minutes=10),
            acknowledged=False,
        )
        self._receipts: dict[str, AcknowledgeReceipt] = {}
        self._scoped_receipts: dict[tuple[str, str, str, str], AcknowledgeReceipt] = {}
        self._timeout_fault_alarms: set[str] = set()
        self.observed_correlation_headers: list[dict[str, str]] = []
        self.ack_attempts: dict[str, int] = {}

        # Synchronization events for deterministic slow blocking SDK verification
        self.slow_sdk_started = threading.Event()
        self.slow_sdk_gate = threading.Event()
        self.slow_sdk_finished = threading.Event()

    def reset_slow_gate(self) -> None:
        self.slow_sdk_started.clear()
        self.slow_sdk_gate.clear()
        self.slow_sdk_finished.clear()

    def arm_timeout_fault(self, alarm_id: str) -> None:
        with self._lock:
            self._timeout_fault_alarms.add(alarm_id)

    def consume_timeout_fault(self, alarm_id: str) -> bool:
        with self._lock:
            if alarm_id in self._timeout_fault_alarms:
                self._timeout_fault_alarms.remove(alarm_id)
                return True
            return False

    def record_correlation(self, run_id: str | None, invocation_id: str | None) -> None:
        if run_id or invocation_id:
            with self._lock:
                self.observed_correlation_headers.append(
                    {"run_id": run_id or "", "invocation_id": invocation_id or ""}
                )

    def get_device(
        self,
        device_id: str,
        *,
        source_code: str,
        source_name: str,
        source_ref: str | None = None,
    ) -> DeviceStatus | None:
        with self._lock:
            raw = self._devices.get(device_id)
            if raw is None:
                return None
            return DeviceStatus(
                device_id=str(raw["device_id"]),
                site_id=str(raw["site_id"]),
                line_code=str(raw["line_code"]),
                name=str(raw["name"]),
                status=str(raw["status"]),
                temperature_c=float(raw["temperature_c"]),
                updated_at=raw["updated_at"],  # type: ignore[arg-type]
                source_code=source_code,
                source_name=source_name,
                source_ref=source_ref,
            )

    def get_alarm(self, alarm_id: str) -> AlarmRecord | None:
        with self._lock:
            return self._alarms.get(alarm_id)

    def list_alarms_for_site(self, site_id: str) -> list[AlarmRecord]:
        with self._lock:
            return [
                alarm
                for alarm in sorted(self._alarms.values(), key=lambda item: item.alarm_id)
                if alarm.site_id == site_id
            ]

    def acknowledge_alarm(
        self,
        *,
        alarm_id: str,
        operator: str,
        operation_id: str,
        source_code: str,
        source_name: str,
        owner_application_id: str | None = None,
        owner_subject_kind: str | None = None,
        owner_subject_id: str | None = None,
    ) -> tuple[AcknowledgeReceipt | None, str | None]:
        """Apply idempotent alarm acknowledgement. Returns (receipt, error_code)."""
        owner_fields = (owner_application_id, owner_subject_kind, owner_subject_id)
        is_scoped = any(field is not None for field in owner_fields)
        if is_scoped and not all(field for field in owner_fields):
            raise ValueError("Scoped receipt ownership requires application_id, subject_kind, and subject_id")
        scoped_key = (
            (str(owner_application_id), str(owner_subject_kind), str(owner_subject_id), operation_id)
            if is_scoped
            else None
        )
        with self._lock:
            existing = self._scoped_receipts.get(scoped_key) if scoped_key is not None else self._receipts.get(operation_id)
            if existing is not None:
                return existing, None
            alarm = self._alarms.get(alarm_id)
            if alarm is None:
                return None, "ALARM_NOT_FOUND"
            if alarm.acknowledged:
                return None, "ALARM_ALREADY_ACKNOWLEDGED"
            self.ack_attempts[alarm_id] = self.ack_attempts.get(alarm_id, 0) + 1
            now = datetime.now(UTC)
            updated = replace(
                alarm,
                acknowledged=True,
                acknowledged_by=operator,
                operation_id=operation_id,
            )
            self._alarms[alarm_id] = updated
            receipt = AcknowledgeReceipt(
                alarm_id=alarm.alarm_id,
                device_id=alarm.device_id,
                operation_id=operation_id,
                acknowledged_by=operator,
                acknowledged_at=now,
                source_code=source_code,
                source_name=source_name,
                owner_application_id=owner_application_id,
                owner_subject_kind=owner_subject_kind,
                owner_subject_id=owner_subject_id,
            )
            if scoped_key is not None:
                self._scoped_receipts[scoped_key] = receipt
            else:
                self._receipts[operation_id] = receipt
            return receipt, None

    def get_receipt(
        self,
        operation_id: str,
        *,
        owner_application_id: str | None = None,
        owner_subject_kind: str | None = None,
        owner_subject_id: str | None = None,
    ) -> AcknowledgeReceipt | None:
        owner_fields = (owner_application_id, owner_subject_kind, owner_subject_id)
        if any(field is not None for field in owner_fields):
            if not all(field for field in owner_fields):
                return None
            scoped_key = (str(owner_application_id), str(owner_subject_kind), str(owner_subject_id), operation_id)
            with self._lock:
                return self._scoped_receipts.get(scoped_key)
        with self._lock:
            return self._receipts.get(operation_id)
