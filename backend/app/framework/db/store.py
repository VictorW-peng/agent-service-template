"""Persistent session commands and snapshots. Serialize mutations by session on PostgreSQL and by file on SQLite."""

import json
import sqlite3
from contextlib import asynccontextmanager
from functools import wraps
from uuid import uuid4

import sqlalchemy as sa
from asyncpg import PostgresError

from . import thinking, observation, operation_recovery, operations
from .schema import observations, steps, projection, thinking_parts, thinking_segments
from .schema import sessions as s, runs as r, events as e, fragments as parts, active
from ..runtime.contracts import ApprovedBatch, ApprovedProgress, thinking_identity
from ..runtime.contracts import Fragment, RetryInput, StreamHead, TERMINAL, canonical_json as _canonical_json
from ..runtime.errors import (
    valid_public_text, AdmissionUnconfirmed, AgentStopped, Busy, ContextChanged, DatabaseUnavailable, Missing, OutputConflict,
    OutputTypeUnavailable, StorageError,
)

STATUS = {
    name: i
    for i, name in enumerate(
        ("accepted", "running", "stopping", "completed", "failed", "stopped", "interrupted"), 1
    )
}
NAMES = {v: k for k, v in STATUS.items()}
PURGE_BATCH_SIZE = 1000
RUN_COLUMNS = tuple(c for c in r.c if c.name not in ("success_state", "access_manifest", "internal_reason"))


def canonical_json(value):
    """A type-preserving JSON spelling; invalid values cannot be compared."""
    try:
        return _canonical_json(value)
    except (TypeError, ValueError):
        return None


async def lock_admission(conn, rid):
    # A replacement connection must wait for the original COMMIT or rollback.
    if conn.dialect.name == "postgresql":
        await conn.execute(sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:rid, 0))"), {"rid": rid})


def storage_operation(operation):
    """Translate driver errors before they cross the storage boundary."""
    @wraps(operation)
    async def translated(*args, **kwargs):
        try:
            return await operation(*args, **kwargs)
        except (OSError, sa.exc.TimeoutError) as exc:
            raise DatabaseUnavailable() from exc
        except (PostgresError, sa.exc.SQLAlchemyError) as exc:
            # asyncpg can fail before SQLAlchemy creates its DBAPI adapter.
            driver_error = getattr(exc, "orig", exc)
            if getattr(driver_error, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY:
                raise DatabaseUnavailable() from exc
            sqlstate = getattr(driver_error, "sqlstate", "") or ""
            disconnected = isinstance(exc, sa.exc.DBAPIError) and exc.connection_invalidated
            if disconnected or sqlstate.startswith("08") or sqlstate in {"53300", "57P01", "57P02", "57P03"}:
                raise DatabaseUnavailable() from exc
            raise StorageError() from exc

    return translated


class _Database:
    def __init__(self, engine, app_id):
        self.engine = engine
        self.app_id = app_id

    @asynccontextmanager
    async def _write(self, check_active=None, *, optional=False):
        transaction = observation.optional_transaction(self.engine) if optional else self.engine.begin()
        async with transaction as conn:
            # SQLite ignores FOR UPDATE. Reserve the writer before reading shared state.
            if conn.dialect.name == "sqlite":
                await conn.exec_driver_sql("BEGIN IMMEDIATE")
            if check_active:
                check_active()
            yield conn
            if check_active:
                check_active()


class Store(_Database):
    """Application maintenance only. User operations require a verified owner."""

    def __init__(self, engine, app_id, *, thinking_policy=None):
        super().__init__(engine, app_id)
        self.thinking_policy = thinking_policy

    def for_owner(self, owner):
        if owner.app_id != self.app_id or owner.kind not in ("development", "user") or not owner.user_id:
            raise ValueError("Invalid owner for application")
        return _OwnerStore(self, owner.kind, owner.user_id)

    @storage_operation
    async def recover(self):
        async with self.engine.connect() as conn:
            rows = (
                await conn.execute(
                    sa.select(r.c.run_no, s.c.owner_kind, s.c.owner_id)
                    .join_from(r, s, r.c.session_id == s.c.id)
                    .where(active, r.c.created_by == self.app_id, s.c.created_by == self.app_id, s.c.is_deleted == 0)
                )
            ).all()
        for rid, kind, user_id in rows:
            # A legacy row can only be interrupted here, never exposed via for_owner().
            binding = _OwnerStore(self, kind, user_id)
            await binding.finish(
                rid, "interrupted", recovery=True, error_code="service_interrupted", error_message="服务重启，运行已中断。"
            )

        async with self._write() as conn:
            await operation_recovery.recover(conn, self.app_id)
            await observation.recover(conn, self.app_id)

    @storage_operation
    async def pending_deletions(self):
        async with self.engine.connect() as conn:
            return list(
                await conn.scalars(
                    sa.select(s.c.session_no).where(s.c.created_by == self.app_id, s.c.is_deleted == 1)
                )
            )

    @storage_operation
    async def legacy_deletion(self, sid):
        async with self.engine.connect() as conn:
            row = (await conn.execute(sa.select(s.c.owner_kind).where(
                s.c.session_no == sid, s.c.created_by == self.app_id, s.c.is_deleted == 1
            ))).one_or_none()
            if row is None:
                raise Missing(sid)
            return row.owner_kind is None

    @storage_operation
    async def purge(self, sid):
        tombstone = sa.and_(s.c.session_no == sid, s.c.created_by == self.app_id, s.c.is_deleted == 1)
        lock_session = sa.select(s.c.id).where(tombstone).with_for_update()
        for table in (operations.requests, operations.writes, steps, observations, parts, thinking_parts, thinking_segments, e, r):
            while True:
                async with self._write() as conn:
                    session_id = await conn.scalar(lock_session)
                    if session_id is None:
                        return
                    batch = (sa.select(table.c.id).where(table.c.session_id == session_id)
                             .order_by(table.c.id).limit(PURGE_BATCH_SIZE))
                    deleted = await conn.execute(table.delete().where(table.c.id.in_(batch)))
                if deleted.rowcount < PURGE_BATCH_SIZE:
                    break
        async with self._write() as conn:
            await conn.execute(s.delete().where(tombstone))


class _OwnerStore(_Database):
    @property
    def thinking_policy(self):
        return self.database.thinking_policy

    def __init__(self, database, kind, user_id):
        self.database = database
        app_id = database.app_id
        super().__init__(database.engine, app_id)
        self._owner = dict(owner_kind=kind, owner_id=user_id)
        self._visible = sa.and_(s.c.created_by == app_id, s.c.is_deleted == 0,
                                s.c.owner_kind == kind, s.c.owner_id == user_id)

    @property
    def _audit(self):
        return {"created_by": self.app_id, "updated_by": self.app_id}

    async def _session(self, conn, sid, *, lock=False):
        stmt = sa.select(s).where(
            s.c.session_no == sid, self._visible
        )
        if lock:
            stmt = stmt.with_for_update()
        row = (await conn.execute(stmt)).mappings().one_or_none()
        if row is None:
            raise Missing(sid)
        return row

    async def _event(self, conn, session, run_id, kind, payload, boot_id=None, source_entry_id=None):
        seq = session["revision"] + 1
        await conn.execute(
            e.insert().values(
                **self._audit,
                session_id=session["id"],
                run_id=run_id,
                seq=seq,
                event_type=kind,
                payload=payload,
                boot_id=boot_id,
                source_entry_id=source_entry_id,
            )
        )
        await conn.execute(
            s.update().where(s.c.id == session["id"]).values(revision=seq, updated_at=sa.func.now())
        )
        return seq

    async def _create(self, conn, session, question, base_id, source=None, context=None, *, output_type=None):
        current = await conn.scalar(sa.select(r.c.run_no).where(r.c.session_id == session["id"], r.c.created_by == self.app_id, active))
        if current:
            raise Busy(current)
        rid = uuid4().hex
        await lock_admission(conn, rid)
        row_id = await conn.scalar(
            r.insert()
            .values(
                **self._audit,
                session_id=session["id"],
                run_no=rid,
                input=question,
                business_context=context if context is not None else sa.null(),
                output_type=output_type,
                input_msg_id=uuid4().hex,
                reply_ids=[],
                base_run_id=base_id,
                retry_of_run_id=source["id"] if source else None,
                original_run_id=(source["original_run_id"] or source["id"]) if source else None,
                status=STATUS["accepted"],
            )
            .returning(r.c.id)
        )
        await self._event(conn, session, row_id, "run.accepted",
                          {"input": question, "require_tool_start": True, "event_only_on_failure": True})
        return {"session_id": session["session_no"], "run_id": rid}

    async def _admit(self, *, question=None, sid=None, retry_of=None, context=None, output_type=None):
        ids = None
        try:
            async with self._write() as conn:
                if retry_of is not None:
                    session, row = await self._locked_run(conn, retry_of)
                    if _canonical_json(row["business_context"]) != _canonical_json(context):
                        raise ContextChanged
                    if row["output_type"] != output_type:
                        raise OutputTypeUnavailable(output_type)
                    ids = await self._create(conn, session, row["input"], row["base_run_id"], row, context,
                                             output_type=row["output_type"])
                else:
                    if sid is None:
                        sid = uuid4().hex
                        await conn.execute(s.insert().values(**self._audit, **self._owner, session_no=sid))
                    session = await self._session(conn, sid, lock=True)
                    ids = await self._create(conn, session, question, session["context_head_run_id"], context=context,
                                             output_type=output_type)
            return ids
        except (OSError, PostgresError, sa.exc.SQLAlchemyError) as exc:
            if ids is not None:
                raise AdmissionUnconfirmed(ids) from exc
            raise DatabaseUnavailable() from exc

    async def accept(self, input, session_id=None, context=None, *, output_type=None):
        return await self._admit(question=input, sid=session_id, context=context, output_type=output_type)

    def _event_query(self, session, after=0):
        return (
            sa.select(e.c.seq, e.c.event_type, e.c.payload, r.c.run_no)
            .join_from(e, r, sa.and_(e.c.run_id == r.c.id, e.c.session_id == r.c.session_id))
            .where(e.c.session_id == session["id"], e.c.seq > after, e.c.seq <= session["revision"],
                   r.c.created_by == self.app_id, e.c.created_by == self.app_id)
            .order_by(e.c.seq)
        )

    @asynccontextmanager
    async def _read_view(self, *, lock_run=False):
        async with self.engine.begin() as conn:
            if conn.dialect.name == "postgresql":
                if not lock_run:
                    await conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            else:
                # SQLite's legacy transaction mode doesn't issue BEGIN for SELECT.
                await conn.exec_driver_sql("BEGIN")
            yield conn

    @storage_operation
    async def stream_head(self, sid):
        async with self._read_view() as conn:
            session = await self._session(conn, sid)
            seq = session["revision"]
            minimum = await conn.scalar(sa.select(sa.func.max(thinking_segments.c.cleaned_seq)).where(
                thinking_segments.c.session_id == session["id"])) or 0
            current = (await conn.execute(
                sa.select(r.c.id, r.c.run_no).where(r.c.session_id == session["id"], r.c.created_by == self.app_id, active)
            )).one_or_none()
            if current is None:
                return StreamHead(seq, None, 0, minimum)
            last = await conn.scalar(
                sa.select(e.c.payload).where(
                    e.c.session_id == session["id"], e.c.run_id == current.id,
                    e.c.event_type == "answer.delta", e.c.seq <= seq,
                ).order_by(e.c.seq.desc()).limit(1)
            )
            return StreamHead(seq, current.run_no, last.get("through", 0) if last else 0, minimum)

    @storage_operation
    async def revision(self, sid):
        async with self.engine.connect() as conn:
            return (await self._session(conn, sid))["revision"]

    @storage_operation
    async def tool_starts_at_cursor(self, sid, seq):
        # A session has one active run. Only the run spanning the cursor can have
        # tool updates ahead whose starts a reconnecting subscriber has missed.
        async with self.engine.connect() as conn:
            session = await self._session(conn, sid)
            cursor = e.alias("cursor_event")
            return (await conn.scalars(
                sa.select(e.c.payload).join(cursor, e.c.run_id == cursor.c.run_id).join(
                    r, sa.and_(e.c.run_id == r.c.id, e.c.session_id == r.c.session_id)).where(
                    r.c.created_by == self.app_id, e.c.created_by == self.app_id,
                    cursor.c.session_id == session["id"], cursor.c.seq == seq, cursor.c.event_type != "run.ended",
                    e.c.session_id == session["id"], e.c.event_type == "tool.started", e.c.seq <= seq,
                ).order_by(e.c.seq)
            )).all()

    async def events(self, sid, after):
        return await self.event_page(sid, after, None, None)

    @storage_operation
    async def event_page(self, sid, after, through, limit, *, live=False):
        async with self._read_view() as conn:
            session = await self._session(conn, sid)
            query = self._event_query(session, after)
            if through is not None:
                query = query.where(e.c.seq <= through)
            if live:
                query = query.add_columns(r.c.base_run_id, r.c.retry_of_run_id, r.c.original_run_id)
            rows = (await conn.execute(query.limit(limit))).mappings().all()
            refs = {}
            if live:
                accepted = (row for row in rows if row.event_type == "run.accepted")
                refs = await self._references(conn, session["id"], accepted)
            if not await thinking.hydrate(conn, session["id"], rows, self.thinking_policy):
                return []
            events = []
            for row in rows:
                event = dict(row.payload, seq=row.seq, type=row.event_type, session_id=sid, run_id=row.run_no)
                if row.event_type == thinking.REFERENCE:
                    event["type"] = "thinking.delta"
                if live and row.event_type == "run.accepted":
                    event.update(self._run_ids(row, refs))
                events.append(event)
            return events

    @storage_operation
    async def snapshot(self, sid):
        async with self._read_view() as conn:
            session = await self._session(conn, sid)
            rows = (
                (
                    await conn.execute(
                        sa.select(*RUN_COLUMNS)
                        .where(r.c.session_id == session["id"], r.c.created_by == self.app_id)
                        .order_by(r.c.id)
                    )
                )
                .mappings()
                .all()
            )
            refs = {row["id"]: row["run_no"] for row in rows}
            history = [self._run_view(sid, row, refs) for row in rows]
            await operations.populate(conn, session["id"], {r["id"]: v for r, v in zip(rows, history)})
            by_run = {row["run_id"]: [] for row in history}
            await thinking.project_segments(conn, session["id"], {v["run_id"]: v for v in history}, self.thinking_policy)
            for event in await conn.execute(self._event_query(session).where(projection)):
                by_run[event.run_no].append(event)
            return dict(
                session_id=sid,
                title=history[0]["input"][:48],
                updated_at=session["updated_at"],
                context_head_run_id=refs.get(session["context_head_run_id"]),
                cursor=session["revision"],
                active_run_id=next((x["run_id"] for x in history if STATUS[x["status"]] <= 3), None),
                runs=history,
            ), by_run

    @staticmethod
    def _run_ids(row, refs):
        return dict(
            run_id=row["run_no"],
            base_run_id=refs.get(row["base_run_id"]),
            retry_of_run_id=refs.get(row["retry_of_run_id"]),
            original_run_id=refs[row["original_run_id"]] if row["original_run_id"] is not None else row["run_no"],
        )

    @staticmethod
    def _run_view(sid, row, refs):
        structured = (row["structured_output"] if row["status"] == STATUS["completed"]
                      and row["output_type"] is not None else None)
        return dict(
            **_OwnerStore._run_ids(row, refs),
            session_id=sid,
            input=row["input"],
            status=NAMES[row["status"]],
            reply_ids=row["reply_ids"],
            answer="",
            tools=[],
            error=row["error_message"],
            error_code=row["error_code"],
            output_type=row["output_type"],
            structured_output=structured,
            knowledge_delivery=row["knowledge_delivery"] if row["status"] == STATUS["completed"] else None,
            created_at=row["created_at"],
            finished_at=row["finished_at"],
        )

    async def _lookup(self, conn, rid):
        sid = await conn.scalar(
            sa.select(s.c.session_no)
            .join_from(s, r, r.c.session_id == s.c.id)
            .where(r.c.run_no == rid, r.c.created_by == self.app_id, self._visible)
        )
        if sid is None:
            raise Missing(rid)
        return sid

    async def _locked_run(self, conn, rid):
        session = await self._session(conn, await self._lookup(conn, rid), lock=True)
        row = (
            (
                await conn.execute(
                    sa.select(*RUN_COLUMNS)
                    .where(r.c.run_no == rid, r.c.session_id == session["id"], r.c.created_by == self.app_id)
                    .with_for_update()
                )
            )
            .mappings()
            .one()
        )
        return session, row

    def _operations(self, conn, session, run):
        return operations.OperationTransaction(conn, session, run, self._owner, self._audit, self._event)

    @storage_operation
    async def open_confirmation(self, rid, cid, **kwargs):
        async with self._write() as conn:
            session, run = await self._locked_run(conn, rid)
            return await self._operations(conn, session, run).open(cid, **kwargs)

    @storage_operation
    async def resolve_confirmation(self, rid, cid, decision=None, *, reason=None):
        async with self._write() as conn:
            session, run = await self._locked_run(conn, rid)
            return await self._operations(conn, session, run).resolve(cid, decision, reason=reason)

    @storage_operation
    async def abandon_confirmation(self, rid, invocation_id, cid, reason):
        async with self._write() as conn:
            session, run = await self._locked_run(conn, rid)
            await self._operations(conn, session, run).abandon(invocation_id, cid, reason)

    @storage_operation
    async def reserve_write(self, rid, invocation_id, **kwargs):
        async with self._write() as conn:
            session, run = await self._locked_run(conn, rid)
            return await self._operations(conn, session, run).reserve(invocation_id, **kwargs)

    @storage_operation
    async def unverified_writes(self, rid):
        async with self._write() as conn:
            session, run = await self._locked_run(conn, rid)
            return await self._operations(conn, session, run).unverified()

    @storage_operation
    async def arm_dispatch(self, rid, invocation_id, **kwargs):
        async with self._write() as conn:
            session, run = await self._locked_run(conn, rid)
            await self._operations(conn, session, run).arm(invocation_id, **kwargs)

    async def _observation_run(self, conn, record):
        session, run = await self._locked_run(conn, record.run_id)
        if record.agent_id != self.app_id or record.session_id != session["session_no"] or run["is_deleted"]:
            raise Missing(record.run_id)
        return run

    @storage_operation
    async def save_observation(self, snapshot, step=None):
        async with self._write(optional=True) as conn:
            if conn.dialect.name == "postgresql":
                if snapshot.agent_id != self.app_id:
                    raise Missing(snapshot.run_id)
                locked = observation.locked_measurement(self._visible, snapshot)
                keys = dict(self._audit, session_id=locked.c.session_id, run_id=locked.c.run_id)
            else:
                run = await self._observation_run(conn, snapshot)
                keys = dict(self._audit, session_id=run["session_id"], run_id=run["id"])
            if not await observation.save(conn, keys, snapshot, step):
                raise Missing(snapshot.run_id)

    async def _insert_audit(self, conn, record):
        run = await self._observation_run(conn, record)
        if record.outcome == "pending" and run["status"] >= STATUS["stopping"]:
            raise AgentStopped()
        await observation.insert_audit(conn, self._audit, self._owner, record)

    @storage_operation
    async def prepare_audit(self, record):
        if (record.outcome, record.dispatch) != ("pending", "uncertain"):
            raise ValueError("Invalid audit preparation")
        async with self._write() as conn:
            # A duplicate key is never permission to execute again.
            await self._insert_audit(conn, record)

    @storage_operation
    async def finish_audit(self, record, *, confirmation=None):
        if record.outcome == "pending":
            raise ValueError("A terminal audit outcome is required")
        async with self._write() as conn:
            if await observation.settle_audit(conn, self.app_id, self._owner, record, confirmation=confirmation):
                return
            if (record.outcome, record.dispatch) != ("not_executed", "not_sent"):
                raise Missing(record.invocation_id)
            await self._insert_audit(conn, record)

    @storage_operation
    async def retry_input(self, rid):
        async with self.engine.connect() as conn:
            row = (await conn.execute(
                sa.select(r.c.business_context, r.c.output_type, s.c.session_no).join_from(r, s, r.c.session_id == s.c.id)
                .where(r.c.run_no == rid, r.c.created_by == self.app_id, self._visible)
            )).one_or_none()
            if row is None:
                raise Missing(rid)
            return RetryInput(row.business_context, row.output_type, session_id=row.session_no)

    async def retry(self, rid, context=None, *, output_type=None):
        return await self._admit(retry_of=rid, context=context, output_type=output_type)

    async def _references(self, conn, session_id, rows):
        links = {row[key] for row in rows for key in ("base_run_id", "retry_of_run_id", "original_run_id")
                 if row[key] is not None}
        if not links:
            return {}
        refs = dict((await conn.execute(
            sa.select(r.c.id, r.c.run_no).where(
                r.c.session_id == session_id, r.c.created_by == self.app_id, r.c.id.in_(links))
        )).all())
        if refs.keys() != links:
            raise StorageError("Invalid run reference")
        return refs

    async def _base_branch(self, conn, row):
        # Descending IDs exclude cycles. A dangling link (including a foreign
        # or unsuccessful ancestor) must never turn into a shorter branch.
        completed = sa.select(r.c.id, r.c.run_no, r.c.base_run_id).where(
            r.c.session_id == row["session_id"], r.c.created_by == self.app_id,
            r.c.is_deleted == 0, r.c.status == STATUS["completed"],
        )
        chain = completed.where(r.c.id == row["base_run_id"]).cte(recursive=True)
        chain = chain.union_all(completed.where(r.c.id == chain.c.base_run_id, r.c.id < chain.c.id))
        rows = (await conn.execute(sa.select(chain).order_by(chain.c.id))).all()
        if not rows or rows[0].base_run_id is not None:
            raise StorageError("Invalid run ancestry")
        return tuple(item.run_no for item in rows)

    @storage_operation
    async def execution(self, rid):
        async with self._read_view(lock_run=True) as conn:
            session, row = await self._locked_run(conn, rid)
            state = manifest = base_context = None
            if row["base_run_id"] is not None:
                base = (await conn.execute(sa.select(r.c.success_state, r.c.access_manifest, r.c.business_context).where(
                    r.c.id == row["base_run_id"], r.c.id < row["id"], r.c.session_id == session["id"],
                    r.c.created_by == self.app_id, r.c.is_deleted == 0, r.c.status == STATUS["completed"],
                ))).one_or_none()
                if base is None or base.success_state is None:
                    raise StorageError("Invalid run starting point")
                state, manifest, base_context = base
            refs = await self._references(conn, session["id"], (row,))
            return dict(
                **self._run_ids(row, refs),
                session_id=session["session_no"],
                input=row["input"],
                input_msg_id=row["input_msg_id"],
                context=row["business_context"],
                base_state=state,
                base_context=base_context,
                base_manifest=manifest,
                base_branch=await self._base_branch(conn, row) if state is not None else (),
                output_type=row["output_type"],
                status=NAMES[row["status"]],
            )

    @storage_operation
    async def structured_manifests(self, sid, run_ids):
        # execution() already validated the immutable base chain. Each parent's
        # access_manifest is its direct successor's base_manifest.
        stmt = sa.select(r.c.run_no, r.c.access_manifest).join_from(r, s, r.c.session_id == s.c.id).where(
            self._visible, s.c.session_no == sid, r.c.created_by == self.app_id, r.c.is_deleted == 0,
            r.c.run_no.in_(run_ids), r.c.status == STATUS["completed"],
            r.c.structured_output.is_not(None), r.c.success_state.is_not(None),
        )
        async with self.engine.connect() as conn:
            return dict((await conn.execute(stmt)).all())

    def _reader(self, rid):
        return sa.select(r.c.id, r.c.session_id, r.c.base_run_id).join_from(r, s, r.c.session_id == s.c.id).where(
            r.c.run_no == rid, r.c.created_by == self.app_id, r.c.is_deleted == 0, self._visible,
            r.c.status.in_((STATUS["accepted"], STATUS["running"])))

    @storage_operation
    async def can_read(self, rid):
        async with self.engine.connect() as conn:
            return await conn.scalar(self._reader(rid)) is not None

    @storage_operation
    async def read_fragments(self, current_run_id, owner_run_id, ref, first_part, last_part):
        async with self._read_view() as conn:
            current = (await conn.execute(self._reader(current_run_id))).mappings().one_or_none()
            if current is None or current.base_run_id is None or current.base_run_id >= current.id:
                return ()
            success = sa.and_(r.c.session_id == current.session_id, r.c.created_by == self.app_id,
                              r.c.is_deleted == 0, r.c.status == STATUS["completed"])
            base = await conn.scalar(sa.select(r.c.success_state).where(success, r.c.id == current.base_run_id))
            if not base or base.get("version") != 1:
                return ()
            matches = [entry for entry in base["refs"] if entry["ref"] == ref]
            if len(matches) != 1 or matches[0]["owner_run_id"] != owner_run_id:
                return ()
            # A later run may offload an earlier message on the same branch.
            origin = matches[0].get("origin", {}).get("run_id")
            branch = await self._base_branch(conn, current)
            if owner_run_id not in branch or origin not in branch[:branch.index(owner_run_id) + 1]:
                return ()
            owner = sa.select(r.c.id).where(success, r.c.run_no == owner_run_id).scalar_subquery()
            c = parts.c
            rows = await conn.execute(
                sa.select(c.ref, c.part_no, c.start_at, c.length, c.kind, c.payload).where(
                    c.session_id == current.session_id, c.run_id == owner, c.ref == ref,
                    c.created_by == self.app_id, c.is_deleted == 0,
                    c.part_no.between(first_part, last_part)).order_by(c.part_no))
            return tuple(Fragment(*row) for row in rows)

    @storage_operation
    async def finish(self, rid, status, *, state=None, manifest=None, fragments=(), knowledge_delivery=None,
                     error_code=None, error_message=None, internal_reason=None, recovery=False, check_active=None):
        if status not in TERMINAL:
            raise ValueError("Invalid terminal status")
        if status == "completed" and state is None:
            raise ValueError("Completed runs require a committed SDK state")
        async with self._write() as conn:
            if error_code == "admission_unconfirmed":
                await lock_admission(conn, rid)
            session, row = await self._locked_run(conn, rid)
            if row["status"] > STATUS["stopping"]:
                return NAMES[row["status"]]
            if error_code in thinking.DENIED:
                await conn.execute(thinking_segments.update().where(
                    thinking_segments.c.run_id == row["id"]).values(proof=None))
            # stop() can commit before the executor sees the in-memory signal.
            if row["status"] == STATUS["stopping"] and not (recovery and status == "interrupted"):
                status = "stopped"
                error_code = error_message = None
            if status != "failed":
                internal_reason = None
            # Terminal repeats and committed stops are settled before success is judged.
            if status == "completed":
                if row["output_type"] is None:
                    if row["structured_output"] is not None:
                        status = "failed"
                        error_code = "agent_error"
                        error_message = "Agent 运行失败，请检查模型端点、凭据及工具支持。"
                elif not isinstance(row["structured_output"], dict):
                    status = "failed"
                    error_code = "incomplete_reply"
                    error_message = "模型回答未完整结束，请重新提问。"
            changes = dict(
                status=STATUS[status],
                finished_at=sa.func.now(),
                updated_at=sa.func.now(),
                internal_reason=internal_reason,
                error_message=error_message,
                error_code=error_code,
            )
            if status == "completed":
                if check_active:
                    check_active()
                if fragments:
                    await conn.execute(parts.insert(), [
                        dict(self._audit, session_id=session["id"], run_id=row["id"], **vars(fragment))
                        for fragment in fragments
                    ])
                changes["success_state"] = state
                changes["knowledge_delivery"] = knowledge_delivery
                changes["access_manifest"] = manifest
                await conn.execute(
                    s.update().where(s.c.id == session["id"]).values(context_head_run_id=row["id"])
                )
            else:
                changes["structured_output"] = sa.null()
            reason = "run_timeout" if error_code == "timeout" else {
                "stopped": "stopped", "interrupted": "interrupted",
            }.get(status, "verification_failed")
            session = await self._operations(conn, session, row).invalidate(reason)
            await conn.execute(r.update().where(r.c.id == row["id"]).values(**changes))
            await self._event(
                conn,
                session,
                row["id"],
                "run.ended",
                {"status": status, "error": error_message, "error_code": error_code},
            )
            if status == "completed" and check_active:
                check_active()
            return status

    @storage_operation
    async def thinking_status(self, rid, reply, index):
        # Revalidate a previously fetched page or SSE batch after asynchronous admission.
        async with self.engine.connect() as conn:
            query = thinking.select_segments().join(s, s.c.id == r.c.session_id).where(
                self._visible, r.c.run_no == rid, r.c.created_by == self.app_id,
                thinking_segments.c.reply_id == reply, thinking_segments.c.block_index == index)
            segment = (await conn.execute(query)).one_or_none()
        return thinking.status(segment, self.thinking_policy)

    @storage_operation
    async def thinking_page(self, rid, reply, index, after, through):
        async with self._read_view(lock_run=True) as conn:
            _, run = await self._locked_run(conn, rid)
            return await thinking.page(conn, run, reply, index, after, through, self.thinking_policy)

    @storage_operation
    async def run_snapshot(self, rid):
        async with self._read_view(lock_run=True) as conn:
            session, row = await self._locked_run(conn, rid)
            sid = session["session_no"]
            refs = await self._references(conn, session["id"], (row,))
            view = self._run_view(sid, row, refs)
            await operations.populate(conn, session["id"], {row["id"]: view})
            await thinking.project_segments(conn, session["id"], {rid: view}, self.thinking_policy, row["id"])
            events = (await conn.execute(self._event_query(session).where(projection, e.c.run_id == row["id"]))).all()
        return view, events

    @storage_operation
    async def bind(self, rid, queue_item_id=None, reply_id=None):
        async with self._write() as conn:
            _, row = await self._locked_run(conn, rid)
            if row["status"] > 3:
                return
            changes = {}
            if queue_item_id is not None:
                if row["queue_item_id"] not in (None, queue_item_id):
                    raise ValueError("Input already bound to a different queue item")
                if row["queue_item_id"] is None:
                    changes["queue_item_id"] = queue_item_id
            if reply_id is not None and reply_id not in row["reply_ids"]:
                changes["reply_ids"] = [*row["reply_ids"], reply_id]
            if changes:
                await conn.execute(
                    r.update().where(r.c.id == row["id"]).values(**changes, updated_at=sa.func.now())
                )

    @storage_operation
    async def stage_output(self, rid, reply_id, value, *, check_active=None):
        if not isinstance(value, dict):
            raise ValueError("Structured output must be a JSON object")
        async with self._write(check_active) as conn:
            session, row = await self._locked_run(conn, rid)
            if row["status"] >= STATUS["stopping"]:
                raise AgentStopped()
            if row["output_type"] is None:
                raise ValueError("Text runs cannot stage a structured result")
            if not row["reply_ids"] or row["reply_ids"][-1] != reply_id:
                raise ValueError("Structured result does not belong to the last bound reply")
            current = row["structured_output"]
            if current is not None:
                if canonical_json(current) is None or canonical_json(current) != canonical_json(value):
                    raise OutputConflict("Conflicting structured result")
                return
            await conn.execute(
                r.update().where(r.c.id == row["id"]).values(
                    structured_output=value, updated_at=sa.func.now())
            )

    @storage_operation
    async def append(self, rid, event_type, payload, *, boot_id=None, source_entry_id=None, check_active=None):
        if event_type not in {"run.started", "answer.delta", "thinking.started", "thinking.delta",
                             "thinking.finished", "tool.started", "tool.output", "tool.finished"}:
            raise ValueError("Unsupported run event")
        delivery = set()
        if payload.get("restricted_delivery") is True and type(payload.get("requires_reuse")) is bool:
            delivery.update(("restricted_delivery", "requires_reuse"))
        if event_type == "tool.output" and "progress_text" in payload:
            text = payload["progress_text"]
            if (not isinstance(payload, ApprovedProgress) or not payload.get("invocation_id")
                    or payload.keys() - delivery - {"invocation_id", "tool_call_id", "reply_id", "name",
                                         "source", "initiator", "progress_text"}
                    or not valid_public_text(text) or len(text.encode()) > 1024):
                raise ValueError("Unapproved tool progress")
            payload = dict(payload, _progress_source="milestone-v1")
        if event_type.startswith("thinking."):
            allowed = {"reply_id", "block_index"} | delivery
            if not thinking_identity(payload):
                raise ValueError("Invalid thinking block")
            if event_type == "thinking.started" and "kind" in payload:
                if payload["kind"] not in ("reasoning", "outline"):
                    raise ValueError("Invalid thinking kind")
                allowed.add("kind")
            if event_type == "thinking.delta":
                text = payload.get("text")
                if (not isinstance(payload, ApprovedBatch) or not text
                        or not valid_public_text(text, allow_blank=True) or len(text.encode()) > 4096):
                    raise ValueError("Unapproved description")
                if (type(payload.get("n")) is not int or payload["n"] <= 0 or not source_entry_id
                        or not self.thinking_policy or not thinking.valid_request(payload.get("proof"))
                        or delivery):
                    raise ValueError("Invalid native proof")
                allowed.update(("text", "n", "proof"))
            elif event_type == "thinking.finished" and "duration_ms" in payload:
                if type(payload["duration_ms"]) is not int or payload["duration_ms"] <= 0:
                    raise ValueError("Invalid duration")
                allowed.add("duration_ms")
            if payload.keys() - allowed:
                raise ValueError("Unexpected thinking fields")
        if (boot_id is None) != (source_entry_id is None):
            raise ValueError("Source identity requires boot_id and source_entry_id")
        async with self._write(check_active) as conn:
            session, row = await self._locked_run(conn, rid)
            if check_active:
                check_active()
            sid = session["session_no"]
            duplicate = None
            if source_entry_id is not None:
                duplicate = (await conn.execute(
                    sa.select(e.c.run_id, e.c.seq, e.c.event_type, e.c.payload).where(
                        e.c.session_id == session["id"],
                        e.c.boot_id == boot_id,
                        e.c.source_entry_id == str(source_entry_id),
                    )
                )).one_or_none()
            if event_type == "thinking.delta":
                seq = await thinking.append(self, conn, session, row, payload, boot_id, source_entry_id, duplicate)
                if seq is None:
                    return None
                return dict(session_id=sid, run_id=rid, seq=seq, type=event_type)
            if duplicate:
                if (duplicate.run_id, duplicate.event_type, duplicate.payload) != (row["id"], event_type, payload):
                    raise StorageError("Conflicting event source")
                return dict(duplicate.payload, session_id=sid, run_id=rid, seq=duplicate.seq, type=event_type)
            if row["status"] > STATUS["stopping"]:
                return
            if event_type == "run.started":
                if row["status"] != STATUS["accepted"]:
                    return
                await conn.execute(
                    r.update()
                    .where(r.c.id == row["id"])
                    .values(status=STATUS["running"], updated_at=sa.func.now())
                )
            if event_type == "thinking.finished":
                await conn.execute(thinking_segments.update().where(
                    thinking_segments.c.run_id == row["id"], thinking_segments.c.reply_id == payload["reply_id"],
                    thinking_segments.c.block_index == payload["block_index"], thinking_segments.c.end_seq.is_(None)
                ).values(end_seq=session["revision"] + 1, duration_ms=payload.get("duration_ms")))
            seq = await self._event(
                conn,
                session,
                row["id"],
                event_type,
                payload,
                boot_id,
                str(source_entry_id) if source_entry_id is not None else None,
            )
        return dict(payload, session_id=sid, run_id=rid, seq=seq, type=event_type)

    @storage_operation
    async def stop(self, rid):
        async with self._write() as conn:
            session, row = await self._locked_run(conn, rid)
            if row["status"] >= STATUS["stopping"]:
                return NAMES[row["status"]]
            await conn.execute(
                r.update()
                .where(r.c.id == row["id"])
                .values(status=STATUS["stopping"], updated_at=sa.func.now())
            )
            session = await self._operations(conn, session, row).invalidate("stopped")
            await self._event(conn, session, row["id"], "run.stopping", {"status": "stopping"})
            return "stopping"

    @storage_operation
    async def sessions(self):
        first = (
            sa.select(r.c.input).where(r.c.session_id == s.c.id, r.c.created_by == self.app_id).order_by(r.c.id).limit(1).scalar_subquery()
        )
        current = sa.select(r.c.run_no).where(r.c.session_id == s.c.id, r.c.created_by == self.app_id, active).scalar_subquery()
        stmt = (
            sa.select(
                s.c.session_no.label("session_id"),
                first.label("title"),
                s.c.updated_at,
                current.label("active_run_id"),
            )
            .where(self._visible)
            .order_by(s.c.updated_at.desc(), s.c.id.desc())
        )
        async with self.engine.connect() as conn:
            summaries = [dict(row) for row in (await conn.execute(stmt)).mappings()]
        for row in summaries:
            row["title"] = row["title"][:48]
        return summaries

    @storage_operation
    async def visible_sessions(self):
        async with self.engine.connect() as conn:
            return set(await conn.scalars(
                sa.select(s.c.session_no).where(self._visible)
            ))

    @storage_operation
    async def delete(self, sid):
        async with self._write() as conn:
            session = await self._session(conn, sid, lock=True)
            current = await conn.scalar(sa.select(r.c.run_no).where(r.c.session_id == session["id"], r.c.created_by == self.app_id, active))
            if current:
                raise Busy(current)
            await conn.execute(
                s.update().where(s.c.id == session["id"]).values(is_deleted=1, updated_at=sa.func.now())
            )
