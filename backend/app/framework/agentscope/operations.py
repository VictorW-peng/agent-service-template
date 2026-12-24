"""Bind approved tools to the run's operation coordinator."""
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import partial

from ..extensions import DirectCallError
from ..runtime.contracts import BoundCall
from .tool_access import authorize, check_result, finish_error, function_revision, local_source, lookup_receipt, recheck


async def dispatch_result(attempt, invocation, permit, dispatch, *, audit_receipt=True, streaming=False):
    """Settle transport before querying an uncertain write, still inside its run queue."""
    if permit.restored:
        await invocation.finish(reason="already_completed")
    else:
        try:
            result = await dispatch()
        except Exception as exc:
            if not permit.write or not permit.claimed:
                raise
            await finish_error(invocation, exc)
            await permit.reconcile()
            if not permit.restored:
                raise
        else:
            if streaming and isinstance(result, AsyncGenerator):
                # The SDK holds the permit until it closes the local stream.
                return result
            await check_result(attempt)
            await invocation.finish(receipt=result if audit_receipt else None)
            await permit.reconcile()
            if not permit.restored:
                return result
    await check_result(attempt)
    return permit.result


@asynccontextmanager
async def controlled(attempt, invocation, policy, source, arguments, *, authorize, revalidate, version=None):
    invocation.audit.bind_operation(policy)
    call = BoundCall(
        invocation_id=invocation.invocation_id, initiator=invocation.initiator, source=source,
        arguments=arguments, policy=policy, authorize=authorize, revalidate=revalidate,
        version=version, check_active=attempt.check_active,
        on_error=lambda exc: finish_error(invocation, exc),
        lookup=partial(lookup_receipt, attempt, invocation),
    )
    try:
        async with attempt.operations.execute(call) as permit:
            if permit.operation_id is not None:
                invocation.operation_id = permit.operation_id
            yield permit
    except BaseException as exc:
        if not invocation.settled:
            await finish_error(invocation, exc)
        raise


def controlled_function(attempt, invocation, fn, arguments, *, delegated=False):
    policy = attempt.policies.for_local(fn)
    if policy is None:
        raise DirectCallError("denied")
    source = local_source(fn)
    registered = not delegated or invocation.initiator == "model"
    direct = getattr(fn, "__direct_tool__", None)

    async def validate(check):
        permit = await check(attempt, invocation, source, arguments, delegated=delegated)
        if (local_source(fn) != source or invocation.name != fn.__name__
                or (registered and attempt.tools.local_tools.get(invocation.name) is not fn)
                or getattr(fn, "__direct_tool__", None) is not direct
                or attempt.policies.for_local(fn) != policy):
            raise DirectCallError("denied")
        return permit

    return controlled(attempt, invocation, policy, source, arguments,
                      authorize=lambda: validate(authorize), revalidate=lambda: validate(recheck),
                      version=function_revision(attempt, invocation, fn))
