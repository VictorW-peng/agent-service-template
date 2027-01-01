"""Authorize one bound invocation before dispatch and before consuming results."""
import asyncio
import json
from contextlib import ExitStack, contextmanager, nullcontext
from copy import deepcopy
from dataclasses import replace
from functools import partial
from uuid import uuid4
from inspect import iscoroutine, signature

import httpx

from ..extensions import (
    DirectCallError, ToolAuditView, ToolCallRef, current_delegation, current_tool_call,
    current_tool_principal, http_request_kind, tool_identity,
)
from ..integrations import (
    classify_integration_error, execution_budget, integration_call_context, pause_execution_budget,
)
from ..integrations.context import app_resources_context
from ..runtime.contracts import (
    ToolOutcome, ToolRef, WriteEvidence, canonical_json, operation_digest, receipt_rule_ref, valid_write_evidence,
)
from ..runtime.errors import AccessDenied, AccessUnavailable, AuditUnavailable, OperationNotExecuted
from ..tools.policy import authorized, checked_validator
from ..tools.runtime import pause_transport_timeout, remote_source


TRANSPORT_ERRORS = (ConnectionError, httpx.NetworkError, httpx.RemoteProtocolError)


def local_source(fn):
    kind = "direct" if hasattr(fn, "__direct_tool__") else "local"
    return kind, fn.__module__, fn.__qualname__


def function_revision(attempt, invocation, fn):
    # A business-only closure must never resolve through a registered sibling.
    return operation_digest(fn in attempt.policies.local, fn.__name__, invocation.audit.versions.get(fn))


def tool_available(catalog, source):
    kind, *parts = source.source
    if kind in ("local", "direct"):
        # Direct functions may be called by business code without registration.
        if kind == "direct" and source.initiator == "business":
            return True
        return any(local_source(fn) == source.source for fn in catalog.local_tools.values())
    service, _, name = parts
    state = catalog.services.get(service)
    target = state.targets.get(name) if state else None
    if source.initiator == "model" and name in catalog.local_tools:
        return False
    return (target is not None and remote_source(target) == source.source
            and authorized(catalog, target, source.initiator))


def bind_arguments(business, schema, arguments):
    try:
        sig = signature(business)
        sig.bind(**arguments)
        if arguments.keys() - schema.get("properties", {}).keys():
            raise ValueError
        # apply_defaults() also inserts empty *args and **kwargs as named values.
        defaults = {p.name: p.default for p in sig.parameters.values() if p.default is not p.empty}
        values = deepcopy(defaults | arguments)
        checked_validator(schema).validate(values)
        canonical_json(values)
        return values
    except Exception:
        raise DirectCallError("invalid_arguments") from None


def _audit_identifier(value):
    # Match the storage columns without truncating two distinct bindings to the same name.
    if isinstance(value, str) and len(value) <= 255 and value.strip() and value.isprintable():
        return value
    return None


class InvocationAudit:
    """Adapt one trusted binding to the runtime. Keep raw values out of observation."""

    def __init__(self, attempt, versions, invocation, function):
        self.attempt = attempt
        self.versions = versions
        self.call = invocation
        self.audit = None
        self.confirmed = False
        self.input_uncertain = False
        source = invocation.source
        service_name = service_version = None
        if function is not None:
            source = local_source(function)[0]
        elif source == "mcp":
            target = attempt.tools.targets.get((invocation.service, invocation.name))
            source = target.binding.source if target else "unknown"
            if target:
                service_name = _audit_identifier(target.binding.name)
                service_version = _audit_identifier(target.binding.version)
        elif invocation.name == attempt.tools.script_name and source == "local":
            source = "skill"
        self.ref = ToolRef(
            invocation_id=invocation.invocation_id, initiator=invocation.initiator, source=source,
            tool_name=_audit_identifier(invocation.name) if source != "unknown" else None,
            service_name=service_name, service_version=service_version,
            tool_version=versions.get(function) if function is not None else None,
        )

    def bind_operation(self, policy):
        self.ref = replace(self.ref, effect=policy.kind, confirmation_mode=policy.confirmation,
                           original_run_no=self.attempt.run.original_run_id)

    def bind_script(self, skill, script, release):
        self.ref = replace(self.ref, skill_name=skill, script=script, skill_release=release)

    @contextmanager
    def script_input(self):
        # A failed pipe may already have delivered bytes to the bootstrap.
        self.input_uncertain = True
        yield
        self.input_uncertain = False

    def observation(self):
        if self.audit is None:
            attempt = self.attempt
            if attempt.observation is None:
                raise AuditUnavailable()
            sdk_key = attempt.call_ids.get(self.call.invocation_id)
            parent = attempt.model_parents.get(sdk_key)
            self.audit = attempt.observation.tool(self.ref, started=self.call.started, parent_step_id=parent)
        return self.audit

    @property
    def dispatch(self):
        if self.input_uncertain:
            return "uncertain"
        return "dispatched" if self.call.dispatched else "not_sent"

    def fields(self, phase, outcome, receipt=None):
        selector = self.attempt.hooks.audit_fields
        if selector is None:
            return None
        view = ToolAuditView(
            phase=phase, run_id=self.call.run_id, invocation_id=self.ref.invocation_id,
            initiator=self.ref.initiator, source=self.ref.source, tool_name=self.ref.tool_name,
            service_name=self.ref.service_name, authorization=self.call.authorization, basis=self.call.basis,
            dispatch=self.dispatch, operation_id=self.call.operation_id,
            outcome=outcome, reason=self.call.reason, receipt=receipt,
        )
        try:
            value = selector(view)
            if iscoroutine(value):
                value.close()
            return value
        except Exception:
            # Use the runtime's single field-rejection path without exposing the exception.
            return False

    async def prepare(self):
        await self.observation().prepare(self.call.basis, self.fields("prepare", "pending"))

    def dispatched(self):
        self.observation().dispatched()

    async def finish(self, receipt):
        call = self.call
        status = call.status
        outcome = "not_executed"
        if self.input_uncertain:
            outcome = "unknown"
        elif call.dispatched:
            if status in ("success", "failed", "unknown"):
                outcome = status
            elif call.upstream_state == "not_sent":
                outcome = "not_executed"
            elif call.upstream_state in ("rejected", "completed"):
                outcome = "failed"
            else:
                outcome = "unknown"
        evidence = "response" if call.upstream_state and self.ref.effect == "write" else None
        if self.ref.related_invocation_id:
            evidence = "receipt"
        record = ToolOutcome(authorization=call.authorization, basis=call.basis,
                             dispatch=self.dispatch,
                             outcome=outcome, reason=call.reason, duration_ms=call.duration_ms,
                             request_id=call.request_id, upstream_state=call.upstream_state,
                             evidence_source=evidence)
        # Revocation can cancel the SDK task during this write. Join the write
        # before propagating cancellation, without retrying an uncertain commit.
        fields = self.fields("finish", outcome, receipt)
        confirmation = self.attempt.operations.confirmation_result(self.ref.invocation_id) if call.operation_id else None
        pending = asyncio.create_task(self.observation().finish(record, fields, confirmation=confirmation))
        try:
            self.confirmed = await asyncio.shield(pending)
        except asyncio.CancelledError:
            await asyncio.gather(pending, return_exceptions=True)
            raise


@contextmanager
def _record_access_failure(attempt, invocation):
    try:
        yield
    except AccessDenied:
        invocation.record("denied")
        attempt.check_active()
        raise DirectCallError("denied") from None
    except AccessUnavailable:
        invocation.record("access_unavailable")
        raise


async def recheck(attempt, invocation, source, arguments, *, delegated):
    attempt.check_active()
    sending = source, invocation.initiator, canonical_json(arguments)
    with _record_access_failure(attempt, invocation):
        permit = await attempt.access.recheck(sending=sending)
        attempt.check_active()
        if permit is None or (delegated and not permit.public and not permit.delegation):
            raise AccessDenied()
    if invocation.initiator == "model":
        await attempt.check_model_actions((invocation,))
    return permit


async def authorize(attempt, invocation, source, arguments, *, delegated):
    attempt.check_active()
    if (invocation is None or invocation.dispatched or invocation.status is not None
            or attempt.access is None):
        raise DirectCallError("denied")
    with _record_access_failure(attempt, invocation):
        permit = await attempt.access.require(
            "tool", source, initiator=invocation.initiator,
            arguments=json.loads(canonical_json(arguments)), delegated=delegated,
        )
    attempt.check_active()
    try:
        await invocation.prepare("public" if permit.public else "restricted")
    except AuditUnavailable:
        invocation.record("not_sent", reason="audit_unavailable")
        raise
    current = await recheck(attempt, invocation, source, arguments, delegated=delegated)
    if permit.public and current.public:
        attempt.public_permits.add(invocation.invocation_id)
    return current


@contextmanager
def function_identity(attempt, invocation, permit):
    call = ToolCallRef(run_id=attempt.run_id, invocation_id=invocation.invocation_id,
                       operation_id=invocation.operation_id)

    async def progress(text):
        if (not getattr(attempt, "publish_progress", None) or not invocation.dispatched or invocation.status
                or invocation.source != "local" or invocation.initiator != "model"
                or attempt.tool_rules.for_invocation(attempt.tools, invocation) is not None):
            return
        await attempt.access.recheck()
        attempt.check_active()
        if invocation.status is None and current_tool_call() == call:
            await attempt.publish_progress(invocation.invocation_id, text)

    with tool_identity(attempt.access.principal, permit.delegation, attempt.check_active, call, progress=progress):
        if attempt.resources is not None:
            with app_resources_context(attempt.resources):
                yield
        else:
            yield


def lightweight_http_guard(attempt, invocation, permit, *, timer=None):
    """Verify active run, principal, delegation, and read-only write-marker ban before HTTP send."""

    async def check(sender, request):
        attempt.check_active()
        if (current_tool_principal() is not attempt.access.principal
                or current_tool_call().invocation_id != invocation.invocation_id):
            raise DirectCallError("denied")
        kind = http_request_kind(request.extensions)
        if not permit.write and kind == "write":
            raise DirectCallError("denied")
        with (
            pause_transport_timeout(timer) if timer is not None else nullcontext(),
            pause_execution_budget() if timer is not None else nullcontext(),
        ):
            access = await permit.revalidate()
        if access.delegation != current_delegation():
            raise DirectCallError("denied")

    return check


def write_dispatch_guard(attempt, permit):
    """Block CallRunner(..., write=True) from executing inside a read-only tool invocation."""

    def check():
        attempt.check_active()
        if not permit.write:
            raise DirectCallError("denied")

    return check


@contextmanager
def tool_budget_context(attempt, timeout_seconds: float | None = None):
    """Return a shrink-only execution budget bounded by tool timeout and remaining run time."""
    remaining_run = None
    if attempt.expires_at is not None:
        remaining_run = attempt.expires_at - attempt.loop.time()
        if remaining_run <= 0:
            attempt.check_active()
            raise TimeoutError
    with ExitStack() as stack:
        if remaining_run is not None:
            stack.enter_context(execution_budget(remaining_run))
        if timeout_seconds is not None:
            stack.enter_context(execution_budget(timeout_seconds, pausable=True))
        yield


def handle_integration_error(
    invocation,
    permit,
    exc: BaseException,
    *,
    request_id: str | None = None,
) -> DirectCallError | None:
    """Project structured integration exceptions to audit state, write evidence, and safe DirectCallError."""
    failure = classify_integration_error(exc)
    if failure is None:
        return None
    if request_id and not invocation.request_id:
        invocation.request_id = request_id
    invocation.upstream_state = failure.upstream_state.value
    if failure.audit_status == "unknown":
        status = "unknown" if invocation.dispatched else "failed"
    else:
        status = failure.audit_status
    invocation.record(status, reason=failure.audit_reason)
    if permit is not None and permit.write and permit.claimed:
        permit.evidence = WriteEvidence(failure.upstream_state.value, "error")
    return DirectCallError(
        failure.direct_kind,
        failure.public_message,
        code=failure.public_code.value,
        execution_state=failure.upstream_state.value,
    )


async def finish_error(invocation, exc):
    if isinstance(exc, OperationNotExecuted):
        return await invocation.finish(reason=exc.kind)
    if isinstance(exc, DirectCallError):
        status = exc.kind
    elif isinstance(exc, AccessDenied):
        status = "denied"
    elif isinstance(exc, AccessUnavailable):
        status = "access_unavailable"
    elif isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
        return await invocation.finish(reason="cancelled")
    elif isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        status = "timeout"
    elif invocation.dispatched and isinstance(exc, TRANSPORT_ERRORS):
        return await invocation.finish("unknown", reason="transport_error")
    else:
        status = "failed"
    await invocation.finish(status)


async def check_result(attempt):
    attempt.check_active()
    await attempt.access.recheck()
    attempt.check_active()


def bind_remote_access(attempt, business):
    from .mcp_operations import execute_remote

    attempt.tools.audit_factory = partial(InvocationAudit, attempt, business.local_tool_versions)
    attempt.tools.mcp_result_meta_aliases = business.mcp_result_meta_aliases
    attempt.tools.execute_remote = partial(execute_remote, attempt)


def receipt_binding(attempt, invocation, call, row, namespace):
    """Only the original, currently bound rule may look up this operation."""
    from .mcp_operations import remote_version

    def matches(candidate, revision):
        return (operation_digest(candidate) == row["source_ref"]
                and receipt_rule_ref(candidate, revision, namespace) == row["rule_ref"])

    if matches(call.source, call.version):
        return call.source, call.policy
    candidates = []
    for fn in attempt.policies.local:
        origin = local_source(fn)
        if matches(origin, function_revision(attempt, invocation, fn)):
            candidates.append((origin, attempt.policies.for_local(fn)))
    for (name, script), binding in attempt.bound_scripts.items():
        origin = ("skill", name, script)
        if matches(origin, binding.package.release):
            candidates.append((origin, binding.operation))
    for target in attempt.tools.targets.values():
        origin = remote_source(target)
        ref = target.binding.policies.get(target.definition.name)
        if ref and ref.write_contract and matches(origin, remote_version(target)):
            candidates.append((origin, None))
    return candidates[0] if len(candidates) == 1 else (None, None)


async def lookup_receipt(attempt, invocation, call, row, namespace):
    """A receipt is an independent read, even on a retry of an approved write."""
    origin, rule = receipt_binding(attempt, invocation, call, row, namespace)
    if origin and origin[0] in ("static", "nacos"):
        from .mcp_receipts import lookup_receipt as lookup_mcp
        return await lookup_mcp(attempt, attempt.tools.targets[origin[1], origin[3]], row)
    lookup = getattr(getattr(rule, "receipt", None), "lookup", None)
    if not lookup or not row["last_invocation_id"]:
        return None
    operation_id = row["operation_id"]
    ref = ToolRef(
        invocation_id=uuid4().hex, initiator="business", source=origin[0], tool_name="lookup_receipt",
        original_run_no=attempt.run.original_run_id, operation_id=operation_id, effect="read",
        confirmation_mode="direct", related_invocation_id=row["last_invocation_id"],
    )
    audit = attempt.observation.tool(ref)
    authorization, basis, dispatch, outcome = "not_checked", None, "not_sent", "not_executed"
    state = None
    request_id = uuid4().hex
    try:
        attempt.check_active()
        attempt.check_budget()
        access = attempt.access
        grant = await access.require("data", ("receipt." + ".".join(origin),), initiator="business",
                                     arguments={"operation_id": operation_id})
        authorization = "allowed"
        basis = "public" if grant.public else "restricted"
        await audit.prepare(basis)
        await access.recheck()
        attempt.check_active()
        receipt_call = ToolCallRef(run_id=attempt.run_id, invocation_id=ref.invocation_id, operation_id=operation_id)

        async def _receipt_http_guard(sender, request):
            attempt.check_active()
            if (current_tool_principal() is not access.principal
                    or current_tool_call().invocation_id != ref.invocation_id):
                raise DirectCallError("denied")
            if http_request_kind(request.extensions) == "write":
                raise DirectCallError("denied")
            await access.recheck()
            attempt.check_active()

        def _receipt_write_guard():
            attempt.check_active()
            raise DirectCallError("denied")

        with (
            tool_identity(access.principal, None, attempt.check_active, receipt_call),
            app_resources_context(attempt.resources) if attempt.resources is not None else nullcontext(),
            integration_call_context(
                run_id=attempt.run_id,
                invocation_id=ref.invocation_id,
                request_id=request_id,
                operation_id=operation_id,
                before_http=_receipt_http_guard,
                on_write_dispatch=_receipt_write_guard,
            ),
            tool_budget_context(attempt),
        ):
            audit.dispatched()
            dispatch, outcome = "dispatched", "failed"
            evidence = await lookup(access.principal, operation_id)
        if evidence is not None:
            if not valid_write_evidence(evidence) or type(evidence.resubmission_allowed) is not bool:
                return None
            state = evidence.state
        outcome = "success"
        await check_result(attempt)
    except (AccessDenied, AccessUnavailable) as exc:
        authorization = "denied" if isinstance(exc, AccessDenied) else "unavailable"
        raise
    finally:
        confirmed = await audit.finish(ToolOutcome(
            authorization=authorization, basis=basis, dispatch=dispatch, outcome=outcome,
            request_id=request_id if dispatch == "dispatched" else None,
            upstream_state=state, evidence_source="receipt",
        ))
    return evidence if confirmed else None
