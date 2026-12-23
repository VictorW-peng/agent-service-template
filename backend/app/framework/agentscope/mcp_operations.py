"""Adapt a verified remote binding to a run's single-use dispatch permit."""
from dataclasses import asdict

from ..extensions import DirectCallError
from ..runtime.access import access_timeout
from ..runtime.contracts import WriteEvidence, operation_digest
from ..runtime.errors import OperationNotExecuted
from ..tools.declarations import valid_text
from ..tools.mcp_transport import ToolCallError, contract
from ..tools.policy import authorized, valid_arguments
from ..tools.runtime import remote_source
from .confirmation_signer import confirmation_grant
from .operations import controlled, dispatch_result
from .tool_access import authorize, check_result, recheck


def remote_version(target):
    binding = target.binding
    name = target.definition.name
    ref = binding.policies[name]
    endpoint = target.endpoint
    return operation_digest(endpoint.url, endpoint.transport, contract(endpoint.schemas[name]), asdict(ref),
                            binding.issuer, binding.ttl_seconds, contract(endpoint.schemas.get(ref.receipt_tool)),
                            asdict(binding.policies[ref.receipt_tool]) if ref.receipt_tool else None)


async def execute_remote(attempt, invocation, target, arguments, check_access, binding_valid, dispatch, receipt_state,
                         check_registration):
    source = remote_source(target)
    binding, name = target.binding, target.definition.name
    policy = attempt.policies.validate_remote(binding, name, binding.policies[name])
    restricted = policy.kind == "write" or any(ref.receipt_tool == name for ref in binding.policies.values())

    async def validate(check):
        check_access()
        try:
            current = await check(attempt, invocation, source, arguments, delegated=True)
            if restricted and current.public:
                invocation.record("denied")
                raise DirectCallError("denied")
        except DirectCallError:
            raise ToolCallError("无权调用该工具。", kind="denied") from None
        check_access()
        return current

    async def authorize_binding():
        # Enter the run queue before the first registry round trip.
        await check_registration()
        return await validate(authorize)

    async def send():
        current = await permit.arm()
        meta = {"app/run_id": invocation.run_id, "app/invocation_id": invocation.invocation_id}
        if permit.write:
            meta["app/operation_id"] = permit.operation_id
            if permit.confirmation_id:
                grant = confirmation_grant(binding, name, attempt.access.owner, permit.operation_id, arguments)
                try:
                    async with access_timeout(attempt.access.access.timeout):
                        token = await attempt.policies.signer.sign(grant)
                        if type(token) is not str or not valid_text(token):
                            raise ValueError
                except Exception:
                    attempt.check_active()
                    raise OperationNotExecuted("verification_failed") from None
                meta["app/confirmation"] = token
                current = await permit.revalidate()
        if not current.public:
            meta["app/delegation"] = current.delegation
        if attempt.debug_secrets is not None:
            attempt.debug_secrets.update(meta[key] for key in ("app/delegation", "app/confirmation") if key in meta)
        attempt.access.track_tool(source, invocation.initiator, binding_valid)
        permit.claim(invocation.dispatch)
        return meta

    def evidence(result):
        if receipt_state is not None:
            # Query errors describe the query itself, never the original write.
            invocation.upstream_state = None
        if permit.write:
            if not result.is_error:
                invocation.upstream_state = "completed"
            permit.evidence = WriteEvidence(invocation.upstream_state or "unknown", "response")

    async with controlled(attempt, invocation, policy, source, arguments,
                          authorize=authorize_binding, revalidate=lambda: validate(recheck),
                          version=remote_version(target)) as permit:
        if permit.write and not permit.restored:
            receipt = attempt.tools.targets.get((binding.name, target.endpoint.receipt_tool))
            if (receipt is None or not authorized(attempt.tools.catalog, receipt, "business")
                    or not valid_arguments(receipt, {"operation_id": permit.operation_id})):
                raise OperationNotExecuted("verification_failed")
        if receipt_state is not None:
            result = await dispatch(send, evidence)
            await check_result(attempt)
            check_access()
            invocation.upstream_state = receipt_state(result)
            await invocation.finish()
            if not invocation.audit.confirmed:
                raise ToolCallError("无法核实操作回执。")
            return result
        try:
            return await dispatch_result(attempt, invocation, permit, lambda: dispatch(send, evidence))
        except ToolCallError:
            if invocation.dispatched and invocation.upstream_state:
                await check_result(attempt)
                check_access()
            raise
