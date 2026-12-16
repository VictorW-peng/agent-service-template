import asyncio
import logging
from uuid import uuid4

from .contracts import AcceptedRun, Executor, ReplyReader, RunStore
from .errors import AgentStopped, DatabaseUnavailable, failure
from .events import Events
from .recovery import Recovery
from .sessions import Sessions

logger = logging.getLogger(__name__)


class Runs:
    def __init__(self, store: RunStore, service: Executor, reader: ReplyReader, *,
                 dump_context=None, timeout=600):
        self.timeout = timeout
        self.store = store
        self.service = service
        self.dump_context = dump_context
        self.history = Sessions(store, read_replies=reader.read_replies, title=reader.title)
        self.events = Events(store)
        self.boot_id = uuid4().hex
        self.active = {}
        self.closing = False
        self.reader = reader
        self.recovery = Recovery(store, self.purge, self.finish, self.events.notify)

    async def restore(self):
        await self.recovery.restore()

    async def purge(self, sid):
        await self.reader.delete_session(sid)
        await self.store.purge(sid)

    async def delete(self, sid):
        await self.store.delete(sid)
        self.events.notify(sid)
        await self.purge(sid)

    async def revision(self, sid):
        return await self.store.revision(sid)

    def subscribe(self, sid, seq):
        return self.events.subscribe(sid, seq)

    async def accept(self, question, sid=None, saved=None, context=None):
        ids = await self.recovery.admit(self.store.accept(question, sid, saved))
        return self.dispatch(ids, context)

    async def retry_context(self, rid):
        return await self.store.retry_context(rid)

    async def retry(self, rid, saved=None, context=None):
        ids = await self.recovery.admit(self.store.retry(rid, saved))
        return self.dispatch(ids, context)

    async def close(self):
        self.closing = True
        active = self.active.copy()
        tasks = [task for _, _, task in active.values()]
        tasks.extend(self.recovery.reconciliations)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

        # A task cancelled before its first await may never enter execute().
        for rid, (sid, _, task) in active.items():
            if task.cancelled():
                try:
                    await self.store.finish(rid, "interrupted", recovery=True, error_code="service_interrupted",
                                            error_message="服务关闭，运行已中断。")
                except Exception as exc:
                    logger.error("Recovery required for run %s (%s)", rid, type(exc).__name__)
                self.events.notify(sid)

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
        self.events.notify(sid)
        return ids

    async def finish(self, rid, status, **details):
        delay = 0.1
        while True:
            try:
                return await self.store.finish(rid, status, **details)
            except DatabaseUnavailable:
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
                self.events.notify(sid)

        try:
            info = await self.store.execution(rid)
            if info["status"] == "stopping":
                raise AgentStopped()
            if info["context"] != (self.dump_context(context) if context is not None else None):
                raise ValueError("Persisted reference differs from authorized context")
            accepted = AcceptedRun(info["original_run_id"], info["retry_of_run_id"], context)
            loop = asyncio.get_running_loop()
            started = loop.time()
            deadline = asyncio.timeout(self.timeout)
            try:
                async with deadline:
                    state = await self.service.execute(sid, rid, info["input"], info["input_msg_id"],
                                                       info["base_state"], emit, stopping.is_set,
                                                       accepted=accepted)
            except TimeoutError:
                if deadline.expired():
                    logger.warning("run_id=%s stage=run elapsed_ms=%.0f", rid, (loop.time() - started) * 1000)
                raise
        except AgentStopped:
            await self.finish(rid, "stopped")
        except asyncio.CancelledError:
            # A cancelled child can unwind the executor even while the service
            # stays online. During shutdown close() owns the bounded final write.
            if not self.closing and stopping.is_set():
                await self.finish(rid, "stopped")
            elif not self.closing:
                await self.finish(rid, "interrupted", error_code="service_interrupted",
                                  error_message="运行已中断。")
            raise
        except Exception as exc:
            code, message = failure(exc)
            logger.warning("Run %s failed (%s)", rid, type(exc).__name__)
            await self.finish(rid, "failed", error_code=code, error_message=message)
        else:
            await self.finish(rid, "completed", state=state)
        finally:
            self.events.notify(sid)

    async def stop(self, rid):
        status = await self.store.stop(rid)
        if status == "stopping" and (active := self.active.get(rid)):
            sid, stopping, _ = active
            stopping.set()
            self.events.notify(sid)
            await self.service.stop(rid)
        return status
