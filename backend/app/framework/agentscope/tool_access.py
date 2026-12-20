"""Authorize one bound invocation before dispatch and before consuming results."""
import json
from copy import deepcopy
from functools import partial
from inspect import signature

from ..extensions import DirectCallError, tool_identity
from ..runtime.contracts import canonical_json
from ..runtime.errors import AccessDenied
from ..tools.mcp_transport import ToolCallError
from ..tools.policy import checked_validator


def local_source(fn):
    kind = "direct" if hasattr(fn, "__direct_tool__") else "local"
    return kind, fn.__module__, fn.__qualname__


def bind_arguments(business, schema, arguments):
    try:
        bound = signature(business).bind(**arguments)
        if arguments.keys() - schema.get("properties", {}).keys():
            raise ValueError
        bound.apply_defaults()
        values = deepcopy(bound.arguments)
        checked_validator(schema).validate(values)
        canonical_json(values)
        return values
    except Exception:
        raise DirectCallError("invalid_arguments") from None


async def authorize(attempt, invocation, source, arguments, *, delegated):
    attempt.check_active()
    if invocation is None or invocation.dispatched or attempt.access is None:
        raise DirectCallError("denied")
    try:
        permit = await attempt.access.require(
            "tool", source, initiator=invocation.initiator,
            arguments=json.loads(canonical_json(arguments)), delegated=delegated,
        )
    except AccessDenied:
        attempt.check_active()  # A revoked run must not become a recoverable tool denial.
        raise DirectCallError("denied") from None
    attempt.check_active()
    return permit


async def authorize_function(attempt, invocation, fn, arguments, *, delegated=False):
    source = local_source(fn)
    permit = await authorize(attempt, invocation, source, arguments, delegated=delegated)
    if (local_source(fn) != source or invocation.name != fn.__name__
            or (not delegated or invocation.initiator == "model")
            and attempt.tools.local_tools.get(invocation.name) is not fn):
        raise DirectCallError("denied")
    return partial(tool_identity, attempt.access.principal, permit.delegation, attempt.check_active)


async def check_result(attempt):
    attempt.check_active()
    await attempt.access.recheck()
    attempt.check_active()


def bind_remote_access(attempt):
    async def before_send(invocation, source, arguments):
        try:
            permit = await authorize(attempt, invocation, source, arguments, delegated=True)
        except DirectCallError:
            raise ToolCallError("无权调用该工具。", kind="denied") from None
        return permit.delegation

    attempt.tools.authorize = before_send
    attempt.tools.check_result = partial(check_result, attempt)
