import asyncio
import logging
from collections import defaultdict
from uuid import uuid4

from asyncpg import PostgresError
from openai import APITimeoutError, AuthenticationError, PermissionDeniedError
from sqlalchemy.exc import DBAPIError, TimeoutError as PoolTimeout

from .agent import AcceptedRun, AgentStopped, IncompleteModelReply
from .db.schema import runs as run_table
from .extensions import BusinessFailure, ContextPolicy
from .run_content import tool_identity, tool_key
from .store import AdmissionUnconfirmed, Missing

logger = logging.getLogger(__name__)
RUN_TIMEOUT_SECONDS = 90


def public_run(run):
    fields = ("run_id", "session_id", "input", "answer", "status", "error", "base_run_id", "retry_of_run_id",
              "original_run_id")
    result = {field: run[field] for field in fields}
    result["tools"] = [
        {**tool_identity(tool), **{field: tool.get(field) for field in ("reply_id", "tool_call_id", "status", "output")}}
        for tool in run["tools"]
    ]
    return result


def valid_public_text(value):
    return (isinstance(value, str) and bool(value.strip()) and "\x00" not in value
            and all(not 0xD800 <= ord(char) <= 0xDFFF for char in value))


def failure(error):
    if isinstance(error, BusinessFailure):
        code, message = type(error).code, type(error).public_message
        if not valid_public_text(code) or len(code) > run_table.c.error_code.type.length:
            code = BusinessFailure.code
        return code, message if valid_public_text(message) else BusinessFailure.public_message
    if isinstance(error, (TimeoutError, APITimeoutError)):
        return "timeout", "本次请求超时。"
    if isinstance(error, (AuthenticationError, PermissionDeniedError)):
        return "model_access_denied", "模型服务拒绝访问，请检查后端 API Key 和模型权限。"
    if isinstance(error, IncompleteModelReply):
        return "incomplete_reply", "模型回答未完整结束，请重新提问。"
    return "agent_error", "Agent 运行失败，请检查模型端点、凭据及工具支持。"


class Runs:
    def __init__(self, store, service):
        self.store = store
        self.service = service
        self.boot_id = uuid4().hex
        self.active = {}
        self.reconciliations = set()
        self.waiters = defaultdict(set)

    def notify(self, sid):
        for signal in self.waiters.get(sid, ()):
            signal.set()

    async def restore(self):
        for sid in await self.store.pending_deletions():
            await self.purge(sid)
        await self.store.recover()

    async def purge(self, sid):
        await self.service.delete_session(sid)
        await self.store.purge(sid)

    async def close(self):
        tasks = [task for _, _, task in self.active.values()] + list(self.reconciliations)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def admit(self, admission, context=None):
        try:
            ids = await admission
        except AdmissionUnconfirmed as exc:
            task = asyncio.create_task(self.interrupt_unconfirmed(exc.ids))
            self.reconciliations.add(task)
            task.add_done_callback(self.reconciliations.discard)
            # Bound the HTTP wait. Reconciliation continues through a database outage.
            await asyncio.wait({task}, timeout=1)
            raise
        return self.dispatch(ids, context)

    async def interrupt_unconfirmed(self, ids):
        try:
            await self.finish(ids["run_id"], "interrupted", error_code="admission_unconfirmed",
                              error_message="提交确认丢失，运行已中断。")
        except Missing:
            return  # The transaction rolled back.
        except Exception as error:
            logger.error("Could not reconcile run %s (%s)", ids["run_id"], type(error).__name__)
        else:
            self.notify(ids["session_id"])

    def dispatch(self, ids, context):
        sid, rid = ids["session_id"], ids["run_id"]
        stopping = asyncio.Event()
        task = asyncio.create_task(self.execute(sid, rid, stopping, context))
        self.active[rid] = (sid, stopping, task)

        def finished(task):
            self.active.pop(rid, None)
            if not task.cancelled() and (error := task.exception()):
                logger.error("Could not persist run %s (%s)", rid, type(error).__name__)

        task.add_done_callback(finished)
        self.notify(sid)
        return ids

    async def finish(self, rid, status, **details):
        delay = 0.1
        while True:
            try:
                return await self.store.finish(rid, status, **details)
            except (DBAPIError, PostgresError) as exc:
                # asyncpg connection establishment can raise before SQLAlchemy
                # creates its DBAPI adapter. Both forms carry a PG SQLSTATE.
                sqlstate = getattr(getattr(exc, "orig", exc), "sqlstate", "") or ""
                disconnected = isinstance(exc, DBAPIError) and exc.connection_invalidated
                if not (disconnected or sqlstate.startswith("08") or sqlstate in {"53300", "57P01", "57P02", "57P03"}):
                    raise
            except (OSError, PoolTimeout):
                # A dual-stack connection failure can arrive as one plain OSError.
                pass
            if delay == 0.1:
                logger.warning("Connection unavailable while finalizing run %s; retrying", rid)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 5)

    async def execute(self, sid, rid, stopping, context):
        async def emit(kind, data):
            data = data.copy()
            if kind in ("queue.bound", "reply.bound"):
                data.pop("_entry_id", None)
                await self.store.bind(rid, **data)
            else:
                entry = data.pop("_entry_id")
                await self.store.append(rid, kind, data, boot_id=self.boot_id, source_entry_id=entry)
                self.notify(sid)

        try:
            info = await self.store.execution(rid)
            if info["status"] == "stopping":
                raise AgentStopped()
            if info["context"] != (ContextPolicy.dump(context) if context is not None else None):
                raise ValueError("Persisted reference differs from authorized context")
            accepted = AcceptedRun(info["original_run_id"], info["retry_of_run_id"], context)
            async with asyncio.timeout(RUN_TIMEOUT_SECONDS):
                state = await self.service.execute(sid, rid, info["input"], info["input_msg_id"],
                                                   info["base_state"], emit, stopping.is_set,
                                                   accepted=accepted)
        except AgentStopped:
            await self.finish(rid, "stopped")
        except asyncio.CancelledError:
            await self.store.finish(rid, "interrupted", error_code="service_interrupted",
                                    error_message="服务关闭，运行已中断。")
            raise
        except Exception as exc:
            code, message = failure(exc)
            logger.warning("Run %s failed (%s)", rid, type(exc).__name__)
            await self.finish(rid, "failed", error_code=code, error_message=message)
        else:
            await self.finish(rid, "completed", state=state)
        finally:
            self.notify(sid)

    async def stop(self, rid):
        status = await self.store.stop(rid)
        if status == "stopping" and (active := self.active.get(rid)):
            sid, stopping, _ = active
            stopping.set()
            self.notify(sid)
            await self.service.stop(rid)
        return status

    async def subscribe(self, sid, seq):
        signal = asyncio.Event()
        self.waiters[sid].add(signal)
        try:
            starts = {}
            if seq:
                for start in await self.store.tool_starts_at_cursor(sid, seq):
                    starts[tool_key(start)] = tool_identity(start)
            while True:
                signal.clear()
                rows = await self.store.events(sid, seq)
                for row in rows:
                    seq = row["seq"]
                    if row["type"].startswith("tool."):
                        key = tool_key(row)
                        if row["type"] == "tool.started":
                            starts[key] = tool_identity(row)
                        else:
                            row.update(starts.get(key, {}))
                    elif row["type"] == "run.ended":
                        starts.clear()
                    yield row
                try:
                    await asyncio.wait_for(signal.wait(), timeout=15)
                except TimeoutError:
                    yield None
        except Missing:
            yield {"type": "session.deleted", "session_id": sid, "seq": seq + 1}
        finally:
            self.waiters[sid].discard(signal)
            if not self.waiters[sid]:
                del self.waiters[sid]
