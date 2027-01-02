"""One queue per run. No database transaction spans a decision or a tool call."""
import asyncio
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from inspect import isawaitable
from threading import Lock
from time import monotonic
from uuid import uuid4

from .access import access_timeout
from .contracts import (
    BoundCall, Changed, ConfirmationResult, OperationContext, OperationKey, Preview, Proceed, Unnecessary,
    WriteEvidence, canonical_json,
    operation_digest as digest, receipt_rule_ref, valid_write_evidence,
)
from .errors import AgentStopped, OperationNotExecuted, valid_public_text


async def _settle_error(outcome):
    # Both the owning run and the SDK can cancel the tool worker. Join the
    # same audit write across repeated cancellation, never replay the write.
    pending = asyncio.ensure_future(outcome)
    cancelled = None
    while not pending.done():
        try:
            await asyncio.wait({pending})
        except asyncio.CancelledError as exc:
            cancelled = exc
    pending.result()
    if cancelled is not None:
        raise cancelled


def checked_json(value):
    if isinstance(value, dict):
        return all(valid_public_text(k) and checked_json(v) for k, v in value.items())
    if isinstance(value, list):
        return all(checked_json(v) for v in value)
    return value is None or type(value) in (int, bool, float) or valid_public_text(value, allow_blank=True)


def preview_fields(item):
    if not isinstance(item, Preview) or not all(valid_public_text(v) for v in (item.action, item.target, item.impact)):
        raise ValueError
    if item.revision is not None and not valid_public_text(item.revision):
        raise ValueError
    if not isinstance(item.parameters, dict) or not checked_json(item.parameters):
        raise ValueError
    fields = dict(action=item.action, target=item.target, parameters=deepcopy(item.parameters), impact=item.impact)
    if len(canonical_json(fields).encode()) > 16384:
        raise ValueError
    return fields


class DispatchPermit:
    def __init__(self, ops, call: BoundCall, context):
        self.ops = ops
        self.call = call
        self.context = context
        self.write = call.policy.kind == "write"
        self.bound_digest = digest(call.source, call.version, context.arguments)
        self.operation_id = self.confirmation_id = self.binding_digest = None
        self.namespace = None
        self.retry_rejected = None
        self.claimed = self.armed = self.closed = False
        self.evidence = None
        self.reconciling = False
        self.restored = False
        self.result = None

    def _check_call(self):
        self.call.check_active()
        if self.closed or self.bound_digest != digest(self.call.source, self.call.version, self.call.arguments):
            raise OperationNotExecuted("changed")

    async def revalidate(self):
        await self.ready()
        value = await self.call.revalidate()
        await self.ready()
        return value

    async def ready(self):
        await self.ops.ready(self.write)
        self._check_call()

    async def arm(self):
        if self.armed or self.restored:
            raise OperationNotExecuted("verification_failed")
        current = await self.revalidate()
        if self.write or self.confirmation_id:
            await self.ops.store.arm_dispatch(
                self.context.run_id, self.call.invocation_id, confirmation_id=self.confirmation_id,
                binding_digest=self.binding_digest, operation_id=self.operation_id, bound_digest=self.bound_digest,
                retry_rejected=self.retry_rejected,
            )
            current = await self.revalidate()
        self.armed = True
        return current

    def claim(self, dispatch):
        with self.ops.lock:
            self.ops.check(self.write)
            self._check_call()
            if not self.armed or self.claimed:
                raise OperationNotExecuted("verification_failed")
            dispatch()
            self.claimed = True

    def classify(self, result):
        receipt = self.call.policy.receipt
        if receipt is None:
            state = "completed" if self.call.source[0] == "local" else "unknown"
            self.evidence = WriteEvidence(state, "return")
        else:
            try:
                evidence = receipt.classify(deepcopy(self.context), result)
                if not valid_write_evidence(evidence):
                    raise ValueError
                self.evidence = evidence
            except Exception:
                self.evidence = WriteEvidence("unknown", "classification")
        return self.evidence.state

    async def restore(self, evidence):
        restore = getattr(self.call.policy.receipt, "restore", None)
        if evidence is not None and evidence.state == "completed" and restore:
            try:
                self.result = await self.ops.hook(restore, self.context, evidence)
            except OperationNotExecuted:
                pass
            else:
                self.restored = True
                return
        raise OperationNotExecuted("already_completed", evidence)

    async def reconcile(self):
        """The adapter has released the client and settled the original transport audit."""
        if not self.write or not self.claimed or (self.evidence and self.evidence.state != "unknown"):
            return
        self.reconciling = True
        verified = await self.ops.verify_pending(self)
        self.evidence = verified.get(self.operation_id)
        if not self.evidence or self.evidence.state == "unknown":
            raise OperationNotExecuted("unknown")
        if self.evidence.state == "rejected":
            raise OperationNotExecuted("upstream_rejected", self.evidence)
        if self.evidence.state == "not_sent":
            raise OperationNotExecuted("not_sent", self.evidence)
        return await self.restore(self.evidence)

    async def lookup(self, row):
        await self.ready()
        if self.call.lookup is None:
            return None
        try:
            async with access_timeout(min(self.ops.access_limit, self.ops.deadline - monotonic())):
                evidence = await self.call.lookup(self.call, row, self.namespace)
        except Exception:
            await self.ready()
            return None
        await self.ready()
        return evidence


class DispatchGate:
    """Fence even a worker-thread claim while a stop commit is unresolved."""

    def __init__(self):
        self.lock = Lock()
        self._pending = asyncio.Lock()
        self.closed = False

    @asynccontextmanager
    async def stopping(self):
        async with self._pending:
            with self.lock:
                self.closed = True
            yield

    def reopen(self):
        with self.lock:
            self.closed = False

    async def wait(self):
        if self._pending.locked():
            async with self._pending:
                pass

    def check(self):
        if self.closed:
            # A synchronous claim cannot await a rollback. Deny just this
            # operation until the stop has been confirmed.
            if self._pending.locked():
                raise OperationNotExecuted("verification_failed")
            raise AgentStopped()


class RunOperations:
    def __init__(self, store, access, rid, original, context, deadline, timeout, access_limit, interval,
                 stopped, notify, open_confirmation, *, gate=None):
        self.store = store
        self.access = access
        self.rid = rid
        self.original = original
        self.context = context
        self.deadline = deadline
        self.timeout = timeout
        self.access_limit = access_limit
        self.interval = interval
        self.stopped = stopped
        self.notify = notify
        self.open_confirmation = open_confirmation
        self.gate = gate or DispatchGate()
        self.lock = self.gate.lock
        self.queue = asyncio.Lock()
        self.waiting = {}
        self.blocked = False
        self.current = ContextVar("current_call", default=None)
        self.in_transaction = ContextVar("transaction", default=False)

    def wake(self, cid):
        if event := self.waiting.get(cid):
            event.set()

    def confirmation_result(self, invocation_id):
        current = self.current.get()
        if not current:
            return None
        _, permit = current
        if (permit.call.invocation_id != invocation_id or not permit.confirmation_id
                or permit.reconciling or not permit.evidence or permit.evidence.state != "completed"):
            return None
        evidence = permit.evidence
        when, summary = evidence.executed_at, evidence.result_summary
        try:
            when = when.astimezone(UTC) if isinstance(when, datetime) and when.utcoffset() is not None else None
        except Exception:
            when = None
        if type(summary) is not str or len(summary) > 255 or not valid_public_text(summary) or not summary.isprintable():
            summary = None
        if when is not None or summary is not None:
            return ConfirmationResult(executed_at=when, result_summary=summary)

    @property
    def closed(self):
        return self.gate.closed

    def check(self, write):
        self.access.check_active()
        self.gate.check()
        if self.stopped():
            raise AgentStopped()
        if monotonic() >= self.deadline:
            raise TimeoutError
        if write and self.blocked:
            raise OperationNotExecuted("write_blocked")

    async def ready(self, write):
        # A transaction may already hold the SQLite writer needed by stop().
        if not self.in_transaction.get():
            await self.gate.wait()
        self.check(write)

    async def hook(self, callback, *args):
        try:
            async with access_timeout(min(self.access_limit, self.deadline - monotonic())):
                value = callback(*deepcopy(args))
                return await value if isawaitable(value) else value
        except Exception:
            self.check(False)
            raise OperationNotExecuted("verification_failed") from None

    async def confirm(self, permit, item):
        await permit.ready()
        try:
            fields = preview_fields(item)
        except Exception:
            raise OperationNotExecuted("verification_failed") from None
        cid = uuid4().hex
        ctx = permit.context
        binding = digest(ctx.app_id, self.access.owner.kind, ctx.principal.user_id, self.rid, ctx.invocation_id,
                         cid, permit.operation_id, permit.bound_digest, fields, item.revision)
        event = self.waiting[cid] = asyncio.Event()
        end = min(monotonic() + self.timeout, self.deadline)
        state = None
        try:
            expires_at = datetime.now(UTC) + timedelta(seconds=end - monotonic())
            try:
                await self.open_confirmation(cid, invocation_id=ctx.invocation_id, operation_id=permit.operation_id,
                                             binding_digest=binding, preview=fields, expires_at=expires_at)
            except TimeoutError:
                self.check(False)
                self.blocked = True
                raise OperationNotExecuted("expired") from None
            self.notify()
            while True:
                try:
                    await asyncio.wait_for(event.wait(), max(0, min(self.interval, end - monotonic())))
                except TimeoutError:
                    pass
                event.clear()
                await self.ready(False)
                view = await self.store.resolve_confirmation(self.rid, cid)
                state = view.get("resolution")
                if state:
                    self.notify()
                    break
            if state in ("expired", "rejected"):
                self.blocked = True
                raise OperationNotExecuted(state)
            if state != "approved":
                raise AgentStopped()
            permit.confirmation_id, permit.binding_digest = cid, binding
        finally:
            self.waiting.pop(cid, None)
            if not state:
                # A caller can cancel just this tool while the run continues. Resolve
                # under the queue lock before a later write can pass its check.
                try:
                    self.check(False)  # Run termination owns its own invalidation reason.
                    view = await self.store.resolve_confirmation(self.rid, cid, reason="cancelled")
                    if view["resolution"] not in ("approved", "invalidated"):
                        self.blocked = True
                    self.notify()
                except asyncio.CancelledError:
                    self.blocked = True
                    raise
                except Exception:
                    self.blocked = True

    async def unverified_writes(self):
        try:
            return await self.store.unverified_writes(self.rid)
        except OperationNotExecuted:
            # Legacy handoffs have no operation ID to look up.
            self.blocked = True
            raise

    async def verify_pending(self, permit):
        await permit.ready()
        verified = {}
        for previous in await self.unverified_writes():
            verified[previous["operation_id"]] = await permit.lookup(previous)
        if verified and await self.unverified_writes():
            self.blocked = True
            raise OperationNotExecuted("unknown")
        return verified

    async def reserve(self, permit):
        ctx = permit.context
        key = await self.hook(permit.call.policy.identify, ctx)
        if not isinstance(key, OperationKey) or not all(valid_public_text(k) for k in (key.namespace, key.reference)):
            raise OperationNotExecuted("verification_failed")
        permit.namespace = key.namespace
        verified = await self.verify_pending(permit)
        key_digest = digest(ctx.app_id, self.access.owner.kind, ctx.principal.user_id, key.namespace, key.reference)
        row = await self.store.reserve_write(self.rid, ctx.invocation_id, key_digest=key_digest,
                                             source_ref=digest(ctx.source),
                                             rule_ref=receipt_rule_ref(ctx.source, permit.call.version, key.namespace))
        permit.operation_id = row["operation_id"]
        permit.context = replace(ctx, operation_id=permit.operation_id)
        if row["bound_digest"] not in (None, permit.bound_digest):
            raise OperationNotExecuted("changed")
        if row["state"] == "unsent":
            return
        if row["state"] in ("armed", "unknown"):
            self.blocked = True
            raise OperationNotExecuted("unknown")
        evidence = (verified[permit.operation_id] if permit.operation_id in verified
                    else await permit.lookup(row))
        if row["state"] == "completed":
            return await permit.restore(evidence)
        if (row["same_attempt"] or not evidence or evidence.state != "rejected"
                or evidence.resubmission_allowed is not True):
            raise OperationNotExecuted("upstream_rejected", evidence)
        await permit.revalidate()
        permit.retry_rejected = row["last_invocation_id"]

    async def prepare(self, permit):
        policy = permit.call.policy
        if permit.write:
            await self.reserve(permit)
            if permit.restored:
                return
        item = None
        if policy.confirmation == "confirm":
            item = await self.hook(policy.describe, permit.context)
        while True:
            if policy.confirmation == "confirm" or item is not None:
                await self.confirm(permit, item)
                await permit.revalidate()
            if policy.recheck is None:
                return
            decision = await self.hook(policy.recheck, permit.context, item)
            if isinstance(decision, Proceed):
                return
            reason = ("changed" if isinstance(decision, Changed) else
                      "unnecessary" if isinstance(decision, Unnecessary) else "verification_failed")
            if permit.confirmation_id:
                await self.store.abandon_confirmation(self.rid, permit.call.invocation_id, permit.confirmation_id, reason)
            if not isinstance(decision, Changed) or not isinstance(decision.new_preview, Preview):
                raise OperationNotExecuted(reason)
            item = decision.new_preview

    @asynccontextmanager
    async def execute(self, call):
        write = call.policy.kind == "write"
        serial = write or call.policy.confirmation == "confirm" or call.policy.recheck is not None
        if serial and (self.current.get() or self.in_transaction.get()):
            raise OperationNotExecuted("nested")
        async with self.queue if serial else nullcontext():
            await self.ready(write)
            ctx = OperationContext(
                principal=self.access.principal, app_id=self.access.owner.app_id, run_id=self.rid,
                original_run_id=self.original, initiator=call.initiator, invocation_id=call.invocation_id,
                source=call.source, arguments=deepcopy(call.arguments), context=self.context,
            )
            permit = DispatchPermit(self, call, ctx)
            token = self.current.set((asyncio.current_task(), permit))
            try:
                await call.authorize()
                await permit.ready()
                await self.prepare(permit)
                await permit.ready()
                yield permit
            except BaseException as exc:
                if call.on_error:
                    await _settle_error(call.on_error(exc))
                raise
            finally:
                self.current.reset(token)
                with self.lock:
                    permit.closed = True
                    if write and permit.claimed and (not permit.evidence or permit.evidence.state == "unknown"):
                        self.blocked = True

    @asynccontextmanager
    async def transaction(self, *, readonly):
        current = self.current.get()
        if self.in_transaction.get():
            raise OperationNotExecuted("nested")
        if current and not readonly:
            owner, permit = current
            if (owner != asyncio.current_task() or not permit.write or not permit.claimed
                    or permit.reconciling or permit.closed):
                raise OperationNotExecuted("nested")
        async with self.queue if not readonly and not current else nullcontext():
            await self.ready(not readonly)
            if not readonly and not current and await self.unverified_writes():
                self.blocked = True
                raise OperationNotExecuted("unknown")
            token = self.in_transaction.set("open")
            try:
                yield
            except BaseException:
                if self.in_transaction.get() == "committing":
                    self.blocked = True
                raise
            finally:
                self.in_transaction.reset(token)

    async def before_commit(self):
        await self.access.recheck()
        with self.lock:
            self.check(True)
            self.in_transaction.set("committing")
