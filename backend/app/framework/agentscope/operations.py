"""Bind approved tools to the run's operation coordinator."""
from contextlib import asynccontextmanager

from ..extensions import DirectCallError
from ..runtime.contracts import BoundCall
from .tool_access import authorize, finish_error, local_source, recheck


@asynccontextmanager
async def controlled(attempt, invocation, policy, source, arguments, *, authorize, revalidate, version=None):
    call = BoundCall(
        invocation_id=invocation.invocation_id, initiator=invocation.initiator, source=source,
        arguments=arguments, policy=policy, authorize=authorize, revalidate=revalidate,
        version=version, check_active=attempt.check_active,
        on_error=lambda exc: finish_error(invocation, exc),
    )
    try:
        async with attempt.operations.execute(call) as permit:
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
                      version=invocation.audit.ref.tool_version)
