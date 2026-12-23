"""Authorize one bound invocation before dispatch and before consuming results."""
import asyncio
import json
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from functools import partial
from uuid import uuid4
from inspect import iscoroutine, signature

import httpx

from ..extensions import DirectCallError, ToolAuditView, ToolCallRef, tool_identity
from ..runtime.contracts import ToolOutcome, ToolRef, WriteEvidence, canonical_json, operation_digest
from ..runtime.errors import AccessDenied, AccessUnavailable, AuditUnavailable, OperationNotExecuted
from ..tools.mcp_transport import ToolCallError
from ..tools.policy import authorized, checked_validator
from ..tools.runtime import remote_source


TRANSPORT_ERRORS = (ConnectionError, httpx.NetworkError, httpx.RemoteProtocolError)


def local_source(fn):
    kind = "direct" if hasattr(fn, "__direct_tool__") else "local"
    return kind, fn.__module__, fn.__qualname__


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
            outcome = status if status in ("success", "failed", "unknown") else "unknown"
        record = ToolOutcome(authorization=call.authorization, basis=call.basis,
                             dispatch=self.dispatch,
                             outcome=outcome, reason=call.reason, duration_ms=call.duration_ms,
                             request_id=call.request_id, upstream_state=call.upstream_state,
                             evidence_source="response" if call.upstream_state and self.ref.effect == "write" else None)
        # Revocation can cancel the SDK task during this write. Join the write
        # before propagating cancellation, without retrying an uncertain commit.
        fields = self.fields("finish", outcome, receipt)
        pending = asyncio.create_task(self.observation().finish(record, fields))
        try:
            await asyncio.shield(pending)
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
    return await recheck(attempt, invocation, source, arguments, delegated=delegated)


def function_identity(attempt, invocation, permit):
    call = ToolCallRef(run_id=attempt.run_id, invocation_id=invocation.invocation_id,
                       operation_id=invocation.operation_id)
    return tool_identity(attempt.access.principal, permit.delegation, attempt.check_active, call)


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
    attempt.tools.audit_factory = partial(InvocationAudit, attempt, business.local_tool_versions)
    attempt.tools.mcp_result_meta_aliases = business.mcp_result_meta_aliases

    async def before_send(invocation, source, arguments, available):
        try:
            permit = await authorize(attempt, invocation, source, arguments, delegated=True)
        except DirectCallError:
            raise ToolCallError("无权调用该工具。", kind="denied") from None
        attempt.access.track_tool(source, invocation.initiator, available)
        return None if permit.public else permit.delegation

    attempt.tools.authorize = before_send
    attempt.tools.check_result = partial(check_result, attempt)


def receipt_binding(attempt, invocation, policy, source, version, row):
    """Only the original, currently bound rule may look up this operation."""
    def matches(candidate, revision):
        return (operation_digest(candidate) == row["source_ref"]
                and operation_digest(candidate, revision) == row["rule_ref"])

    if matches(source, version):
        return source, policy
    candidates = []
    for fn in attempt.policies.local:
        origin = local_source(fn)
        if matches(origin, invocation.audit.versions.get(fn)):
            candidates.append((origin, attempt.policies.for_local(fn)))
    for (name, script), binding in attempt.bound_scripts.items():
        origin = ("skill", name, script)
        if matches(origin, binding.package.release):
            candidates.append((origin, binding.operation))
    return candidates[0] if len(candidates) == 1 else (None, None)


async def lookup_receipt(attempt, invocation, policy, source, version, row):
    """A receipt is an independent read, even on a retry of an approved write."""
    origin, rule = receipt_binding(attempt, invocation, policy, source, version, row)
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
        call = ToolCallRef(run_id=attempt.run_id, invocation_id=ref.invocation_id, operation_id=operation_id)
        with tool_identity(access.principal, None, attempt.check_active, call):
            audit.dispatched()
            dispatch, outcome = "dispatched", "failed"
            evidence = await lookup(access.principal, operation_id)
        if evidence is not None:
            if not isinstance(evidence, WriteEvidence) or evidence.state not in (
                    "completed", "rejected", "not_sent", "unknown") or type(evidence.resubmission_allowed) is not bool:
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
            upstream_state=state, evidence_source="receipt",
        ))
    return evidence if confirmed else None
