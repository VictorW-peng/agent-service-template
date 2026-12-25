"""Database adapter implementing the embedded MCP persistence port (SQLite & PostgreSQL)."""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.dialects import postgresql, sqlite

from ..mcp_service.store import InboundAuditRecord
from ..runtime.errors import valid_public_text
from .schema import audits, mcp_confirmation_jtis
from .store import _Database, storage_operation


def _require_aware_utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def _require_key_part(value: object, name: str) -> str:
    if not valid_public_text(value):
        raise ValueError(f"{name} must be a non-empty valid string")
    text = value.strip()
    if len(text) > 255:
        raise ValueError(f"{name} exceeds maximum length of 255")
    return text


class DBMCPStore(_Database):
    """Multi-instance-safe persistence for MCP confirmation JTIs and inbound audit records."""

    @storage_operation
    async def consume_confirmation_jti(
        self,
        *,
        issuer: str,
        audience: str,
        jti: str,
        expires_at: datetime,
        now: datetime,
    ) -> bool:
        issuer = _require_key_part(issuer, "issuer")
        audience = _require_key_part(audience, "audience")
        jti = _require_key_part(jti, "jti")
        expires_utc = _require_aware_utc(expires_at, "expires_at")
        now_utc = _require_aware_utc(now, "now")

        async with self._write() as conn:
            dialect_insert = postgresql.insert if conn.dialect.name == "postgresql" else sqlite.insert
            stmt = (
                dialect_insert(mcp_confirmation_jtis)
                .values(
                    created_by=self.app_id,
                    issuer=issuer,
                    audience=audience,
                    jti=jti,
                    expires_at=expires_utc,
                    consumed_at=now_utc,
                )
                .on_conflict_do_nothing(index_elements=["created_by", "issuer", "audience", "jti"])
                .returning(mcp_confirmation_jtis.c.jti)
            )
            consumed = (await conn.execute(stmt)).scalar_one_or_none() is not None
            await conn.execute(
                mcp_confirmation_jtis.delete().where(
                    mcp_confirmation_jtis.c.created_by == self.app_id,
                    mcp_confirmation_jtis.c.expires_at <= now_utc,
                )
            )
            return consumed

    @storage_operation
    async def record_inbound_audit(self, record: InboundAuditRecord) -> None:
        if not isinstance(record, InboundAuditRecord):
            raise ValueError("record must be an InboundAuditRecord")
        async with self._write() as conn:
            await conn.execute(
                audits.insert().values(
                    created_by=self.app_id,
                    updated_by=self.app_id,
                    is_deleted=0,
                    agent_id=self.app_id,
                    app_name=record.app_name,
                    app_version=record.app_version,
                    run_no=record.run_no,
                    invocation_id=record.invocation_id,
                    related_invocation_id=record.related_invocation_id,
                    owner_kind=record.owner_kind,
                    owner_id=record.owner_id,
                    initiator=record.initiator,
                    source=record.source,
                    service_name=record.service_name,
                    service_version=record.service_version,
                    tool_name=record.tool_name,
                    effect=record.effect,
                    confirmation_mode=record.confirmation_mode,
                    operation_id=record.operation_id,
                    request_id=record.request_id,
                    authorization=record.authorization,
                    basis=record.basis,
                    dispatch=record.dispatch,
                    outcome=record.outcome,
                    reason=record.reason,
                    duration_ms=record.duration_ms,
                    upstream_state=record.upstream_state,
                    evidence_source=record.evidence_source,
                )
            )


__all__ = ["DBMCPStore"]
