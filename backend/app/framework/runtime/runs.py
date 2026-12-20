import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial

from .access import access_timeout
from .contracts import AcceptedRun, ApplicationStore, Executor, ReplyReader, RunStore, canonical_json
from .errors import AccessDenied, AccessUnavailable, AgentStopped, ObjectDenied, failure
from .rechecks import Rechecks
from .run_access import BoundAccess, authorize_object, for_run
from .events import Events
from .manifest import decode, encode
from .output import UnconfirmedOutput
from .recovery import Recovery, commit_with_retry
from .sessions import Sessions

logger = logging.getLogger(__name__)


@dataclass
class Active:
    sid: str
    stopping: asyncio.Event
    task: asyncio.Task
    store: RunStore
    access: BoundAccess
    executing: bool = False
    interrupt: asyncio.Task | None = None


class Runs:
    def __init__(self, store: ApplicationStore, service: Executor, reader: ReplyReader, *,
                 dump_context=None, timeout=600):
        self.timeout = timeout
        self.store = store
        self.service = service
        self.dump_context = dump_context
        self.events = Events(store, self.deny_login)
        self.active = {}
        self.closing = False
        self.reader = reader
        self.recovery = Recovery(store, self.purge, self.events.notify)

    async def restore(self):
        await self.recovery.restore()

    async def purge(self, sid):
        legacy = await self.store.legacy_deletion(sid)
        await self.reader.delete_session(sid, legacy=legacy)
        await self.store.purge(sid)

    def for_access(self, access, *, admission_deadline=None):
        return UserRuns(self, access, admission_deadline=admission_deadline)

    def deny_login(self, access, reason):
        self.events.close_login(access, reason)
        for run in self.active.values():
            if run.access.access.same_login(access):
                run.access.invalidate(reason)

    def begin_shutdown(self):
        if self.closing:
            return
        self.closing = True
        self.events.close()
        for run in self.active.values():
            run.task.cancel()

    async def close(self):
        self.begin_shutdown()
        active = self.active.copy()
        tasks = [run.task for run in active.values()]
        for task in self.recovery.reconciliations:
            task.cancel()
            tasks.append(task)
        await asyncio.gather(*tasks, return_exceptions=True)
        self.active.clear()

        # A task cancelled before its first await may never enter execute().
        for rid, run in active.items():
            if run.task.cancelled():
                try:
                    await run.store.finish(rid, "interrupted", recovery=True, error_code="service_interrupted",
                                            error_message="服务关闭，运行已中断。")
                except Exception as exc:
                    logger.error("Recovery required for run %s (%s)", rid, type(exc).__name__)
                self.events.notify(run.sid)


class UserRuns:
    def __init__(self, manager, access, *, admission_deadline=None):
        self.admission_deadline = admission_deadline
        self.manager = manager
        self.access = access
        self.store = manager.store.for_owner(access.owner)
        self.events = manager.events.for_store(self.store, access)
        self.history = Sessions(self.store, read_replies=manager.reader.read_replies, title=manager.reader.title)
        self.active = manager.active
        self.service = manager.service
        self.timeout = manager.timeout

    @property
    def closing(self):
        return self.manager.closing

    async def delete(self, sid):
        await self.store.delete(sid)
        self.events.deleted(sid)
        await self.manager.purge(sid)

    async def revision(self, sid):
        return await self.store.revision(sid)

    def subscribe(self, sid, seq, *, live=False, interrupt=None):
        return self.events.subscribe(sid, seq, live=live, interrupt=interrupt)

    async def accept(self, question, sid=None, saved=None, context=None, *, output_type=None, recheck=None):
        return await self._admit(self.store.accept, (question, sid), sid, saved, context, output_type, recheck)

    async def retry_input(self, rid):
        return await self.store.retry_input(rid)

    async def retry(self, rid, saved=None, context=None, *, output_type=None, session_id=None, recheck=None):
        return await self._admit(self.store.retry, (rid,), session_id, saved, context, output_type, recheck)

    async def _admit(self, command, args, sid, saved, context, output_type, recheck):
        object_type = type(context).__name__ if context is not None else None
        try:
            async with access_timeout(self.access.timeout, deadline=self.admission_deadline):
                permit = await authorize_object(self.access, saved, sid, object_type=object_type)
        except TimeoutError:
            raise AccessUnavailable from None
        except AccessDenied:
            raise ObjectDenied from None
        ids = await self.manager.recovery.admit(command(*args, saved, output_type=output_type), self.finish)
        return self.dispatch(ids, context, saved=saved, object_type=object_type, permit=permit, recheck=recheck)

    def dispatch(self, ids, context, *, saved=None, object_type=None, permit=None, recheck=None):
        sid, rid = ids["session_id"], ids["run_id"]
        access = for_run(self.access, **ids, context=saved, permit=permit, object_type=object_type)
        stopping = asyncio.Event()
        task = asyncio.create_task(self.execute(sid, rid, stopping, context, access, recheck=recheck))
        active = self.active[rid] = Active(sid, stopping, task, self.store, access)

        def invalidated(reason, admission):
            if admission:
                self.manager.deny_login(self.access, reason)
            self.events.close_run(sid, rid, reason)
            if active.executing:
                active.interrupt = asyncio.create_task(self.service.stop(rid))
                if task is not asyncio.current_task():
                    task.cancel()

        access.on_failure = invalidated
        if self.closing:
            # Admission may have committed while HTTP requests were draining.
            task.cancel()

        def finished(task):
            # Keep cancelled runs until close() persists their terminal status.
            if not self.closing and self.active.get(rid) is active:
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

    async def _starting_point(self, info, access):
        if info["base_state"] is None or self.access.decide is None:
            return info["base_state"]
        branch = info["base_branch"]
        sources = decode(info["base_manifest"], branch)
        if sources is not None and await access.adopt(sources, available=self.service.can_reuse):
            access.check_active()
            return info["base_state"]
        access.check_active()
        turns = []
        for rid in branch:
            run = await self.history.run(rid)
            access.check_active()
            turns.append((run["input"], run["answer"], run["structured_output"]))
        return self.service.rebuild(info["session_id"], turns)

    async def execute(self, sid, rid, stopping, context, access=None, *, recheck=None):
        if access is None:
            access = for_run(self.access, session_id=sid, run_id=rid, context=None, permit=None)
        active = self.active.get(rid)

        async def review():
            try:
                await access.recheck()
            except (AccessDenied, AccessUnavailable):
                # BoundAccess has already sealed delivery and interrupted the worker.
                return

        checks = Rechecks(self.access.recheck_seconds, review)
        try:
            await access.recheck()
            info = await self.store.execution(rid)
            access.check_active()
            if info["status"] == "stopping":
                raise AgentStopped()
            if info["session_id"] != sid or info["run_id"] != rid:
                raise ValueError("Unexpected execution binding")
            saved = self.manager.dump_context(context) if context is not None else None
            if canonical_json(info["context"]) != canonical_json(saved):
                raise ValueError("Persisted reference differs from authorized context")
            accepted = AcceptedRun(info["original_run_id"], info["retry_of_run_id"], context,
                                   info["output_type"], access=access, recheck=recheck,
                                   base_context=info.get("base_context"), base_run_id=info.get("base_run_id"),
                                   read_fragments=partial(self.store.read_fragments, rid),
                                   can_read=partial(self.store.can_read, rid))
            async with self.events.record(sid, rid, checks=checks) as emit:
                async with self.execution_deadline(rid, stopping) as expires:
                    access.check_active()
                    if active:
                        active.executing = True
                    try:
                        base_state = await self._starting_point(info, access)
                        state = await self.service.execute(sid, rid, info["input"], info["input_msg_id"],
                                                           base_state, emit, stopping.is_set,
                                                           accepted=accepted, expires_at=expires)
                    finally:
                        if active:
                            active.executing = False
            await access.recheck()
            manifest = encode(access.sources) if self.access.decide is not None else None
            await self.finish(rid, "completed", state=state.snapshot, fragments=state.fragments,
                              manifest=manifest, check_active=access.check_active)
        except UnconfirmedOutput as exc:
            logger.error("Output unconfirmed for run %s (%s)", rid, type(exc.__cause__).__name__)
        except (asyncio.CancelledError, Exception) as exc:
            if self.closing:
                raise asyncio.CancelledError
            if access.failure:
                if access.failure is AccessDenied:
                    code, message = "access_revoked", "无权继续访问。"
                else:
                    code, message = failure(AccessUnavailable())
                await self.finish(rid, "failed", error_code=code, error_message=message)
            elif isinstance(exc, asyncio.CancelledError):
                if stopping.is_set():
                    await self.finish(rid, "stopped")
                else:
                    await self.finish(rid, "interrupted", error_code="service_interrupted",
                                      error_message="运行已中断。")
                raise
            elif isinstance(exc, AgentStopped):
                await self.finish(rid, "stopped")
            else:
                code, message = failure(exc)
                logger.warning("Run %s failed (%s)", rid, type(exc).__name__)
                await self.finish(rid, "failed", error_code=code, error_message=message)
        finally:
            access.on_failure = None
            await checks.close()
            if active and active.interrupt:
                await asyncio.gather(active.interrupt, return_exceptions=True)
            self.events.notify(sid)

    async def stop(self, rid):
        status = await self.store.stop(rid)
        if status == "stopping" and (active := self.active.get(rid)):
            sid = active.sid
            active.stopping.set()
            self.events.stop(sid, rid)
            self.events.notify(sid)
            await self.service.stop(rid)
        return status
