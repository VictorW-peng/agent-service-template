import asyncio
import logging
from contextlib import asynccontextmanager
from functools import partial

from .contracts import AcceptedRun, Executor, ReplyReader, RunStore, canonical_json
from .errors import AgentStopped, failure
from .events import Events
from .output import UnconfirmedOutput
from .recovery import Recovery, commit_with_retry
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
        self.events.deleted(sid)
        await self.purge(sid)

    async def revision(self, sid):
        return await self.store.revision(sid)

    def subscribe(self, sid, seq, *, live=False):
        return self.events.subscribe(sid, seq, live=live)

    async def accept(self, question, sid=None, saved=None, context=None, *, output_type=None, recheck=None):
        ids = await self.recovery.admit(self.store.accept(question, sid, saved, output_type=output_type))
        return self.dispatch(ids, context, recheck)

    async def retry_input(self, rid):
        return await self.store.retry_input(rid)

    async def retry(self, rid, saved=None, context=None, *, output_type=None, recheck=None):
        ids = await self.recovery.admit(self.store.retry(rid, saved, output_type=output_type))
        return self.dispatch(ids, context, recheck)

    def begin_shutdown(self):
        if self.closing:
            return
        self.closing = True
        self.events.close()
        for _, _, task in self.active.values():
            task.cancel()

    async def close(self):
        self.begin_shutdown()
        active = self.active.copy()
        tasks = [task for _, _, task in active.values()]
        for task in self.recovery.reconciliations:
            task.cancel()
            tasks.append(task)
        await asyncio.gather(*tasks, return_exceptions=True)
        self.active.clear()

        # A task cancelled before its first await may never enter execute().
        for rid, (sid, _, task) in active.items():
            if task.cancelled():
                try:
                    await self.store.finish(rid, "interrupted", recovery=True, error_code="service_interrupted",
                                            error_message="服务关闭，运行已中断。")
                except Exception as exc:
                    logger.error("Recovery required for run %s (%s)", rid, type(exc).__name__)
                self.events.notify(sid)

    def dispatch(self, ids, context, recheck):
        sid, rid = ids["session_id"], ids["run_id"]
        stopping = asyncio.Event()
        task = asyncio.create_task(self.execute(sid, rid, stopping, context, recheck))
        self.active[rid] = (sid, stopping, task)
        if self.closing:
            # Admission may have committed while HTTP requests were draining.
            task.cancel()

        def finished(task):
            # Keep cancelled runs until close() persists their terminal status.
            if not self.closing:
                self.active.pop(rid, None)
            if not task.cancelled() and (error := task.exception()):
                logger.error("Could not persist run %s (%s)", rid, type(error).__name__)

        task.add_done_callback(finished)
        self.events.notify(sid)
        return ids

    async def finish(self, rid, status, **details):
        return await commit_with_retry(self.store.finish, rid, status, **details)

    @asynccontextmanager
    async def execution_deadline(self, rid, stopping):
        loop = asyncio.get_running_loop()
        started = loop.time()
        expires = started + self.timeout
        deadline = asyncio.timeout_at(expires)

        def check_outcome():
            if self.closing:
                raise asyncio.CancelledError
            if stopping.is_set():
                raise AgentStopped()
            # Synchronous work can outlast the deadline before the timer fires.
            now = loop.time()
            if deadline.expired() or now >= expires:
                logger.warning("run_id=%s stage=run elapsed_ms=%.0f", rid, (now - started) * 1000)
                raise TimeoutError

        try:
            async with deadline:
                yield expires
        except Exception:
            # A business hook may translate cancellation into its own error.
            check_outcome()
            raise
        check_outcome()

    async def execute(self, sid, rid, stopping, context, recheck=None):
        try:
            info = await self.store.execution(rid)
            if info["status"] == "stopping":
                raise AgentStopped()
            authorized = self.dump_context(context) if context is not None else None
            if canonical_json(info["context"]) != canonical_json(authorized):
                raise ValueError("Persisted reference differs from authorized context")
            accepted = AcceptedRun(info["original_run_id"], info["retry_of_run_id"], context,
                                   info["output_type"], recheck=recheck, base_context=info.get("base_context"),
                                   base_run_id=info.get("base_run_id"),
                                   read_fragments=partial(self.store.read_fragments, rid),
                                   can_read=partial(self.store.can_read, rid))
            async with self.events.record(sid, rid) as emit:
                async with self.execution_deadline(rid, stopping) as expires:
                    state = await self.service.execute(sid, rid, info["input"], info["input_msg_id"],
                                                       info["base_state"], emit, stopping.is_set,
                                                       accepted=accepted, expires_at=expires)
        except UnconfirmedOutput as exc:
            logger.error("Output unconfirmed for run %s (%s)", rid, type(exc.__cause__).__name__)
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
            await self.finish(rid, "completed", state=state.snapshot, fragments=state.fragments)
        finally:
            self.events.notify(sid)

    async def stop(self, rid):
        status = await self.store.stop(rid)
        if status == "stopping" and (active := self.active.get(rid)):
            sid, stopping, _ = active
            stopping.set()
            self.events.stop(sid, rid)
            self.events.notify(sid)
            await self.service.stop(rid)
        return status
