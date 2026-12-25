"""Atomic operations on a locked, owner-scoped run. Never wait for the user here."""
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa

from ..runtime.errors import AgentStopped, Missing, OperationNotExecuted, StorageError
from .schema import audits, confirmation_audits as log, confirmations as requests, runs, writes


def iso(value):
    if value is not None:
        return value.replace(tzinfo=UTC).isoformat()


def public(row):
    view = dict(row["preview"], confirmation_id=row["confirmation_id"],
                requested_at=iso(row["requested_at"]), expires_at=iso(row["expires_at"]))
    if row["resolution"] != "pending":
        view.update(resolution=row["resolution"], resolved_at=iso(row["resolved_at"]),
                    reason=row["invalid_reason"], execution=row["execution"],
                    executed_at=iso(row["executed_at"]), result_summary=row["result_summary"])
    return view


async def populate(conn, session_id, views):
    for view in views.values():
        view.update(pending_confirmation=None, confirmations=[])
    query = sa.select(requests).where(requests.c.session_id == session_id)
    if len(views) == 1:
        query = query.where(requests.c.run_id == next(iter(views)))
    for row in (await conn.execute(query.order_by(requests.c.id))).mappings():
        view = views[row["run_id"]]
        if row["resolution"] == "pending":
            view["pending_confirmation"] = public(row)
        else:
            view["confirmations"].append(public(row))


async def update_one(conn, table, match, **values):
    updated = await conn.execute(table.update().where(match).values(**values, updated_at=sa.func.now()))
    if updated.rowcount != 1:
        raise StorageError("Operation transition rejected")


class OperationTransaction:
    def __init__(self, conn, session, run, owner, audit, event):
        self.conn = conn
        self.session = session
        self.run = run
        self.owner = owner
        self.audit = audit
        self.app = audit["created_by"]
        self.event = event
        self.current = sa.and_(requests.c.run_id == run["id"], requests.c.created_by == self.app)
        self.original = run["original_run_id"] or run["id"]
        self.scope = sa.and_(writes.c.created_by == self.app, writes.c.session_id == session["id"],
                             writes.c.original_run_id == self.original)

    def pending_audit(self, invocation_id):
        c = audits.c
        return sa.and_(c.created_by == self.app, c.run_no == self.run["run_no"],
                       c.owner_kind == self.owner["owner_kind"], c.owner_id == self.owner["owner_id"],
                       c.invocation_id == invocation_id, c.outcome == "pending",
                       c.authorization == "allowed", c.dispatch_reserved_at.is_(None))

    async def publish(self, event_type, view):
        revision = await self.event(self.conn, self.session, self.run["id"], event_type, {"confirmation": view})
        self.session = dict(self.session, revision=revision)

    async def open(self, cid, *, invocation_id, binding_digest, preview, expires_at, operation_id=None):
        now = datetime.now(UTC)
        if expires_at <= now:
            raise TimeoutError
        if self.run["status"] != 2:
            raise AgentStopped()
        await update_one(self.conn, audits, self.pending_audit(invocation_id), confirmation_mode="confirm",
                         effect="write" if operation_id else "read", operation_id=operation_id)
        common = dict(self.audit, confirmation_id=cid, invocation_id=invocation_id, operation_id=operation_id,
                      requested_at=now, expires_at=expires_at, resolution="pending")
        await self.conn.execute(requests.insert().values(
            **common, session_id=self.session["id"], run_id=self.run["id"], preview=preview,
            binding_digest=binding_digest, execution="pending"))
        await self.conn.execute(log.insert().values(**common, **self.owner, agent_id=self.app, run_no=self.run["run_no"]))
        view = public(dict(common, preview=preview))
        await self.publish("confirmation.requested", view)
        return view

    async def resolve(self, cid, decision=None, *, reason=None):
        query = sa.select(requests).where(self.current, requests.c.confirmation_id == cid).with_for_update()
        row = (await self.conn.execute(query)).mappings().one_or_none()
        if row is None:
            raise Missing(cid)
        if row["resolution"] != "pending":
            return public(row)
        now = datetime.now(UTC)
        decider = {}
        if self.run["status"] != 2 or reason not in (None, "cancelled"):
            state, reason = "invalidated", reason or "stopped"
        elif now >= row["expires_at"].replace(tzinfo=UTC):
            state, reason = "expired", None
        elif reason:
            state = "invalidated"
        elif decision is None:
            return public(row)
        else:
            state = {"approve": "approved", "reject": "rejected"}[decision]
            decider = dict(decider_kind=self.owner["owner_kind"], decider_id=self.owner["owner_id"])
        common = dict(resolution=state, resolved_at=now, invalid_reason=reason)
        changes = dict(common, execution="pending" if state == "approved" else "not_sent")
        await update_one(self.conn, requests, sa.and_(requests.c.id == row["id"], requests.c.resolution == "pending"),
                         **changes)
        await update_one(self.conn, log, sa.and_(log.c.created_by == self.app, log.c.confirmation_id == cid,
                         log.c.resolution == "pending"), **common, **decider)
        view = public(dict(row, **changes))
        await self.publish("confirmation.resolved", view)
        return view

    async def invalidate(self, reason):
        cid = await self.conn.scalar(sa.select(requests.c.confirmation_id).where(
            self.current, requests.c.resolution == "pending"))
        if cid:
            await self.resolve(cid, reason=reason)
        await self.conn.execute(requests.update().where(
            self.current, requests.c.resolution == "approved", requests.c.execution == "pending",
            requests.c.consumed_at.is_(None),
        ).values(execution="not_sent", invalid_reason=reason, updated_at=sa.func.now()))
        # Both reads and writes consume approval at dispatch. Keep the
        # reservation intact for a late settlement or an authorized receipt.
        await self.conn.execute(requests.update().where(
            self.current, requests.c.resolution == "approved", requests.c.execution == "pending",
            requests.c.consumed_at.is_not(None),
        ).values(execution="unknown", updated_at=sa.func.now()))
        return self.session

    async def unverified(self):
        if self.run["status"] != 2:
            raise AgentStopped()
        if self.run["original_run_id"] is not None:
            # Before 0009 there was neither a read/write classification nor a
            # receipt key. Never treat an empty operations table as proof of no handoff.
            legacy = sa.select(audits.c.id).join(runs, runs.c.run_no == audits.c.run_no).where(
                runs.c.created_by == self.app, runs.c.session_id == self.session["id"],
                sa.func.coalesce(runs.c.original_run_id, runs.c.id) == self.original,
                runs.c.id != self.run["id"], audits.c.created_by == self.app, audits.c.agent_id == self.app,
                audits.c.owner_kind == self.owner["owner_kind"], audits.c.owner_id == self.owner["owner_id"],
                audits.c.effect.is_(None), audits.c.operation_id.is_(None),
                audits.c.dispatch != "not_sent", audits.c.upstream_state.is_distinct_from("not_sent"),
            )
            if await self.conn.scalar(sa.select(legacy.exists())):
                raise OperationNotExecuted("unknown")
        query = sa.select(writes).where(self.scope, writes.c.state.in_(("armed", "unknown")))
        return [dict(row) for row in (await self.conn.execute(query.order_by(writes.c.id))).mappings()]

    async def reserve(self, invocation_id, *, key_digest, source_ref, rule_ref):
        if self.run["status"] != 2:
            raise AgentStopped()
        found = (await self.conn.execute(sa.select(writes).where(
            self.scope, writes.c.key_digest == key_digest).with_for_update())).mappings().one_or_none()
        if not found:
            found = (await self.conn.execute(writes.insert().values(
                **self.audit, session_id=self.session["id"], original_run_id=self.original,
                key_digest=key_digest, operation_id=uuid4().hex, state="unsent",
                source_ref=source_ref, rule_ref=rule_ref,
            ).returning(writes))).mappings().one()
        elif found["state"] == "unsent" and found["bound_digest"] is None:
            await update_one(self.conn, writes, writes.c.id == found["id"],
                             source_ref=source_ref, rule_ref=rule_ref)
            found = dict(found, source_ref=source_ref, rule_ref=rule_ref)
        await update_one(self.conn, audits, self.pending_audit(invocation_id), effect="write",
                         original_run_no=await self.original_run_no(), operation_id=found["operation_id"])
        return dict(found, same_attempt=found["last_run_id"] == self.run["id"])

    async def original_run_no(self):
        if self.run["id"] == self.original:
            return self.run["run_no"]
        return await self.conn.scalar(sa.select(runs.c.run_no).where(
            runs.c.session_id == self.session["id"], runs.c.id == self.original))

    async def abandon(self, invocation_id, cid, reason):
        await update_one(self.conn, requests, sa.and_(
            self.current, requests.c.confirmation_id == cid, requests.c.invocation_id == invocation_id,
            requests.c.resolution == "approved", requests.c.execution == "pending",
            requests.c.consumed_at.is_(None)), execution="not_sent", invalid_reason=reason)
        await update_one(self.conn, log, sa.and_(log.c.created_by == self.app, log.c.confirmation_id == cid),
                         invalid_reason=reason)

    async def arm(self, invocation_id, *, confirmation_id=None, binding_digest=None, operation_id=None,
                  bound_digest=None, retry_rejected=None):
        if self.run["status"] != 2:
            raise AgentStopped()
        now = datetime.now(UTC)
        if operation_id:
            if not bound_digest or await self.conn.scalar(sa.select(writes.c.id).where(
                    self.scope, writes.c.state.in_(("unknown", "armed"))).limit(1)):
                raise StorageError("Unverified operation")
            if retry_rejected:
                # Reopen only at dispatch. A declined or abandoned confirmation
                # must not leave a reusable permission on the old operation.
                await update_one(self.conn, writes, sa.and_(
                    self.scope, writes.c.operation_id == operation_id, writes.c.state == "rejected",
                    writes.c.bound_digest == bound_digest, writes.c.last_invocation_id == retry_rejected,
                    writes.c.last_run_id != self.run["id"]), state="unsent")
            await update_one(self.conn, writes, sa.and_(
                self.scope, writes.c.operation_id == operation_id, writes.c.state == "unsent",
                sa.or_(writes.c.bound_digest.is_(None), writes.c.bound_digest == bound_digest)),
                state="armed", bound_digest=bound_digest, last_invocation_id=invocation_id,
                last_run_id=self.run["id"])
        if confirmation_id:
            c = requests.c
            await update_one(self.conn, requests, sa.and_(
                self.current, c.confirmation_id == confirmation_id, c.invocation_id == invocation_id,
                c.operation_id == operation_id, c.binding_digest == binding_digest, c.resolution == "approved",
                c.execution == "pending", c.consumed_at.is_(None)), consumed_at=now)
            await update_one(self.conn, log, sa.and_(
                log.c.created_by == self.app, log.c.confirmation_id == confirmation_id,
                log.c.resolution == "approved", log.c.consumed_at.is_(None)), consumed_at=now)
        mode = "confirm" if confirmation_id else "direct"
        await update_one(self.conn, audits, sa.and_(
            self.pending_audit(invocation_id), audits.c.operation_id == operation_id,
            sa.or_(audits.c.confirmation_mode.is_(None), audits.c.confirmation_mode == mode)),
            dispatch_reserved_at=now, effect="write" if operation_id else "read",
            confirmation_mode=mode, original_run_no=await self.original_run_no())


async def settle_receipt(conn, app_id, record, audit):
    state = record.upstream_state
    if (audit.effect != "read" or not audit.operation_id or record.authorization != "allowed"
            or record.dispatch != "dispatched" or record.outcome != "success"
            or state not in ("completed", "not_sent", "rejected")):
        return
    # The query audit names a verified owner's run. Match its original
    # question as well as the actual handoff, never just an operation UUID.
    same_question = sa.select(runs.c.id).where(
        runs.c.created_by == app_id, runs.c.run_no == record.run_id,
        runs.c.session_id == writes.c.session_id,
        sa.func.coalesce(runs.c.original_run_id, runs.c.id) == writes.c.original_run_id,
    ).exists()
    updated = await conn.execute(writes.update().where(
        same_question, writes.c.created_by == app_id, writes.c.operation_id == audit.operation_id,
        writes.c.last_invocation_id == audit.related_invocation_id, writes.c.state.in_(("armed", "unknown")),
    ).values(state="unsent" if state == "not_sent" else state, upstream_state=state,
             evidence_at=datetime.now(UTC), updated_at=sa.func.now()))
    if updated.rowcount == 1:
        await conn.execute(requests.update().where(
            requests.c.created_by == app_id, requests.c.invocation_id == audit.related_invocation_id,
            requests.c.operation_id == audit.operation_id, requests.c.resolution == "approved",
            requests.c.execution.in_(("pending", "unknown")), requests.c.consumed_at.is_not(None),
        ).values(execution=state, updated_at=sa.func.now()))


async def settle(conn, app_id, record, audit, *, confirmation=None):
    if not audit.effect:
        return
    if audit.related_invocation_id:
        return await settle_receipt(conn, app_id, record, audit)
    result = "not_sent"
    if record.dispatch != "not_sent":
        if audit.effect == "write":
            result = record.upstream_state if record.upstream_state in {"completed", "not_sent", "rejected"} else "unknown"
        else:
            result = {"success": "completed", "failed": "failed", "not_executed": "not_sent"}.get(record.outcome, "unknown")
    if audit.operation_id and audit.dispatch_reserved_at:
        changes = dict(state="unsent" if result == "not_sent" else result,
                       evidence_at=datetime.now(UTC), upstream_state=record.upstream_state)
        if record.dispatch == "not_sent":
            # No new handoff. An earlier source response still binds these
            # contents, even when that response explicitly said not_sent.
            previous = writes.c.upstream_state
            changes = dict(
                state=sa.case((previous == "rejected", "rejected"), else_="unsent"),
                bound_digest=sa.case((previous.is_not(None), writes.c.bound_digest), else_=None),
            )
        await conn.execute(writes.update().where(
            writes.c.created_by == app_id, writes.c.operation_id == audit.operation_id,
            writes.c.last_invocation_id == record.invocation_id, writes.c.state == "armed",
        ).values(**changes, updated_at=sa.func.now()))
    if audit.confirmation_mode == "confirm":
        public_result = {}
        if confirmation is not None and audit.effect == "write" and result == "completed":
            public_result = dict(executed_at=confirmation.executed_at, result_summary=confirmation.result_summary)
        await conn.execute(requests.update().where(
            requests.c.created_by == app_id, requests.c.invocation_id == record.invocation_id,
            requests.c.resolution == "approved", requests.c.execution.in_(("pending", "unknown")),
        ).values(execution=result, updated_at=sa.func.now(), **public_result))
