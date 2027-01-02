import asyncio
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field, replace
from functools import partial

from .access import access_timeout
from .contracts import AcceptedRun, ApplicationStore, DeliveredTurn, Executor, ReplyReader, RunStore, canonical_json
from .errors import (
    AccessDenied, AccessUnavailable, AgentStopped, BudgetExceeded, BusinessFailure, Busy,
    ConfirmationConflict, Missing, ObjectDenied, StorageError, failure,
)
from .rechecks import Rechecks
from .run_access import BoundAccess, authorize_object, for_run, requires_reuse
from .events import Events
from .manifest import decode, encode
from .observation import RunObservation
from .observation_log import emit as log_event
from .operations import DispatchGate, RunOperations
from .output import UnconfirmedOutput
from .recovery import Recovery, commit_with_retry
from .sessions import Sessions


@dataclass
class Active:
    sid: str
    stopping: asyncio.Event
    task: asyncio.Task
    store: RunStore
    access: BoundAccess
    observation: RunObservation
    committed_status: str | None = None
    recheck_task: asyncio.Task | None = None
    executing: bool = False
    interrupt: asyncio.Task | None = None
    operations: RunOperations | None = None
    gate: DispatchGate = field(default_factory=DispatchGate)


class Runs:
    def __init__(self, store: ApplicationStore, service: Executor, reader: ReplyReader, *,
                 dump_context=None, timeout=600, app_name=None, app_version=None,
                 template_version=None, token_limit=None, confirmation_timeout=120):
        self.app_name = app_name
        self.app_version = app_version
        self.template_version = template_version
        self.token_limit = token_limit
        self.confirmation_timeout = confirmation_timeout
        self.timeout = timeout
        self.store = store
        self.service = service
        self.dump_context = dump_context
        self.events = Events(store, self.deny_login)
        self.active = {}
        # Keep cancelled writes alive until their driver releases the connection.
        self.observation_cleanup = set()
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
        self.forget_protocol(access=access)
        self.events.close_login(access, reason)
        for run in self.active.values():
            if run.access.access.same_login(access):
                run.access.invalidate(reason)

    def forget_protocol(self, **scope):
        forget = getattr(self.service, "forget_protocol", None)
        if forget:
            forget(**scope)

    def begin_shutdown(self):
        if self.closing:
            return
        self.closing = True
        self.forget_protocol()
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
            if run.committed_status is not None:
                continue
            await run.observation.cancel()
            if run.task.cancelled():
                try:
                    run.committed_status = await run.store.finish(
                        rid, "interrupted", recovery=True, error_code="service_interrupted",
                        error_message="服务关闭，运行已中断。")
                except Exception:
                    run.observation.log("run.recovery", level="ERROR", stage="shutdown", status="failed")
                else:
                    await run.observation.end(run.committed_status, stage="shutdown")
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
        self.manager.forget_protocol(session=sid)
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

    async def check_object(self, sid, saved, context):
        object_type = type(context).__name__ if context is not None else None
        try:
            async with access_timeout(self.access.timeout, deadline=self.admission_deadline):
                permit = await authorize_object(self.access, saved, sid, object_type=object_type)
        except TimeoutError:
            raise AccessUnavailable from None
        except AccessDenied:
            raise ObjectDenied from None
        return object_type, permit

    async def _admit(self, command, args, sid, saved, context, output_type, recheck):
        object_type, permit = await self.check_object(sid, saved, context)
        ids = await self.manager.recovery.admit(command(*args, saved, output_type=output_type), self.finish)
        return self.dispatch(ids, context, saved=saved, object_type=object_type, permit=permit, recheck=recheck)

    def dispatch(self, ids, context, *, saved=None, object_type=None, permit=None, recheck=None):
        sid, rid = ids["session_id"], ids["run_id"]
        access = for_run(self.access, **ids, context=saved, permit=permit, object_type=object_type)
        agent_id = self.access.owner.app_id
        observation = RunObservation(self.store, agent_id=agent_id, session_id=sid, run_id=rid,
                                     app_name=self.manager.app_name or agent_id, app_version=self.manager.app_version,
                                     template_version=self.manager.template_version, token_limit=self.manager.token_limit,
                                     cleanup_tasks=self.manager.observation_cleanup)
        stopping = asyncio.Event()
        task = asyncio.create_task(self.execute(sid, rid, stopping, context, access, recheck=recheck))
        active = self.active[rid] = Active(sid, stopping, task, self.store, access, observation)

        def invalidated(reason, admission):
            self.manager.forget_protocol(session=sid)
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
            if not task.cancelled() and task.exception() is not None:
                stage = "observation" if active.committed_status is not None else "commit"
                active.observation.log("run.error", level="ERROR", stage=stage, reason="storage_error")

        task.add_done_callback(finished)
        self.events.notify(sid)
        return ids

    def log(self, rid, event, **fields):
        if active := self.active.get(rid):
            active.observation.log(event, **fields)
        else:
            log_event(event, run_id=rid, **fields)

    async def finish(self, rid, status, *, stage="commit", on_committed=None, **details):
        committed = await commit_with_retry(self.store.finish, rid, status, **details)
        if active := self.active.get(rid):
            # A follow-up can already subscribe while this run's observation is draining.
            active.committed_status = committed
            if committed == "completed" and not active.access.failure and not self.closing and on_committed:
                # No await between durable completion and publication. A
                # subscriber may start another turn as soon as we notify it.
                on_committed()
            active.access.on_failure = None
            if active.recheck_task:
                active.recheck_task.cancel()
            self.events.notify(active.sid)
            await active.observation.end(committed, stage=stage if committed == status else "commit")
        return committed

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
                self.log(rid, "run.timeout", level="WARNING", stage="run", elapsed_ms=round((now - started) * 1000))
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
        base = info["base_state"]
        if base is None:
            return None
        can_restore = getattr(self.service, "can_restore", None)
        uncertain = can_restore is not None and not can_restore(base)
        if not uncertain and self.access.decide is None:
            return base
        branch = info["base_branch"]
        sources = decode(info["base_manifest"], branch)
        if not uncertain and sources is not None and await access.adopt(sources, available=self.service.can_reuse):
            access.check_active()
            return info["base_state"]
        access.check_active()
        turns = []
        manifests = None
        ancestors = set()
        for index, rid in enumerate(branch):
            ancestors.add(rid)
            run = await self.history.run(rid)
            access.check_active()
            # Rebuilding drops the manifest. Do not reintroduce these answers
            # on this or a later rebuild, including answers derived by reuse.
            if run.get("requires_reuse"):
                continue
            if run["structured_output"] is not None:
                # A structured-only result may have acquired a scope after
                # run.started without ever emitting a protected event. Its
                # direct successor's base branch ends at this run, inclusive.
                original = sources
                if index + 1 < len(branch):
                    if manifests is None:
                        manifests = await self.store.structured_manifests(info["session_id"], branch[index:-1])
                        access.check_active()
                    if rid not in manifests:
                        raise StorageError("Invalid run starting point")
                    original = decode(manifests[rid], ancestors)
                if original is None or requires_reuse(original):
                    continue
            turns.append(DeliveredTurn(run_id=rid, question=run["input"], answer=run["answer"],
                                       structured_output=run["structured_output"], citations=run["citations"]))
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
        if active:
            active.recheck_task = checks.task
        stage = "prepare"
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
                                   base_branch=tuple(info.get("base_branch") or ()),
                                   observation=active.observation if active else None,
                                   base_context=info.get("base_context"), base_run_id=info.get("base_run_id"),
                                   read_fragments=partial(self.store.read_fragments, rid),
                                   can_read=partial(self.store.can_read, rid))
            async with self.events.record(sid, rid, checks=checks, access=access) as emit:
                output = self.events.outputs[sid, rid]
                accepted = replace(accepted, publish_thinking=output.publish_thinking,
                                   publish_progress=output.publish_progress, read_delivered=self.history.run)
                async with self.execution_deadline(rid, stopping) as expires:
                    access.check_active()
                    if active:
                        active.operations = RunOperations(
                            self.store, access, rid, info["original_run_id"], saved, expires,
                            self.manager.confirmation_timeout, self.access.timeout, self.access.recheck_seconds,
                            lambda: stopping.is_set() or self.closing, partial(self.events.notify, sid),
                            self.events.outputs[sid, rid].open_confirmation, gate=active.gate,
                        )
                        accepted = replace(accepted, operations=active.operations)
                        active.executing = True
                    try:
                        base_state = await self._starting_point(info, access)
                        stage = "execute"
                        state = await self.service.execute(sid, rid, info["input"], info["input_msg_id"],
                                                           base_state, emit, stopping.is_set,
                                                           accepted=accepted, expires_at=expires)
                    finally:
                        if active:
                            active.executing = False
            stage = "commit"
            await access.recheck()
            manifest = encode(access.sources) if self.access.decide is not None else None
            await self.finish(rid, "completed", state=state.snapshot, fragments=state.fragments,
                              knowledge_delivery=state.knowledge_delivery, on_committed=state.on_committed,
                              manifest=manifest, check_active=access.check_active)
        except UnconfirmedOutput:
            self.log(rid, "run.error", level="ERROR", stage="output", reason="unconfirmed")
        except (asyncio.CancelledError, Exception) as exc:
            if active and active.committed_status is not None:
                raise
            if self.closing:
                raise asyncio.CancelledError
            if access.failure:
                if access.failure is AccessDenied:
                    code, message = "access_revoked", "无权继续访问。"
                else:
                    code, message = failure(AccessUnavailable())
                await self.finish(rid, "failed", stage="authorization", error_code=code, error_message=message)
            elif isinstance(exc, asyncio.CancelledError):
                if stopping.is_set():
                    await self.finish(rid, "stopped", stage=stage)
                else:
                    await self.finish(rid, "interrupted", stage=stage, error_code="service_interrupted",
                                      error_message="运行已中断。")
                raise
            elif isinstance(exc, AgentStopped):
                await self.finish(rid, "stopped", stage=stage)
            else:
                code, message = failure(exc)
                details = dict(error_code=code, error_message=message)
                if isinstance(exc, BudgetExceeded):
                    details["internal_reason"] = "budget_exceeded"
                reason = "business_error" if isinstance(exc, BusinessFailure) else code
                self.log(rid, "run.error", level="WARNING", stage=stage, reason=reason)
                await self.finish(rid, "failed", stage=stage, **details)
        finally:
            access.on_failure = None
            await checks.close()
            access.release_knowledge()
            if active and active.interrupt:
                await asyncio.gather(active.interrupt, return_exceptions=True)
            if active is None or active.committed_status is None:
                if active:
                    await active.observation.cancel()
                self.events.notify(sid)

    def _active_for_login(self, rid, conflict):
        active = self.active.get(rid)
        if active is None or active.committed_status is not None:
            return None
        if active.access.owner != self.access.owner:
            raise Missing(rid)
        if not active.access.access.same_login(self.access):
            raise conflict
        return active

    async def decide(self, rid, cid, decision):
        active = self._active_for_login(rid, ConfirmationConflict())
        if active:
            await active.gate.wait()
        # A retry may race finalization after a failed dispatch review. Read
        # the existing decision, but never accept a new one in that window.
        command = None if active and (active.access.failure or active.gate.closed) else decision
        try:
            view = await self.store.resolve_confirmation(rid, cid, command)
        except StorageError:
            # A lost commit acknowledgement must not issue a second command.
            view = await self.store.resolve_confirmation(rid, cid)
            if "resolution" not in view:
                raise
        if active and command:
            self.events.notify(active.sid)
            if active.operations:
                active.operations.wake(cid)
        if view.get("resolution") != {"approve": "approved", "reject": "rejected"}[decision]:
            raise ConfirmationConflict()
        return dict(run_id=rid, confirmation_id=cid, decision=decision, resolved_at=view["resolved_at"])

    async def stop(self, rid):
        active = self._active_for_login(rid, Busy(rid))
        if active and active.access.failure:
            raise Busy(rid)
        async with active.gate.stopping() if active else nullcontext():
            try:
                status = await self.store.stop(rid)
            except StorageError:
                # Only a confirmed rollback may reopen dispatch. A lost
                # acknowledgement or a failed read-back must stay fenced.
                status = (await self.store.execution(rid))["status"]
                if status in ("accepted", "running"):
                    if active:
                        active.gate.reopen()
                    raise
        if status == "stopping" and (active := self.active.get(rid)):
            sid = active.sid
            active.stopping.set()
            self.events.stop(sid, rid)
            self.events.notify(sid)
            await self.service.stop(rid)
        return status
