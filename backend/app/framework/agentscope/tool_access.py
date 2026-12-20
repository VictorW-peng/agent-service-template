"""Authorize one bound invocation before dispatch and before consuming results."""
import json
from copy import deepcopy
from functools import partial
from inspect import signature

from ..extensions import DirectCallError, tool_identity
from ..runtime.contracts import canonical_json
from ..runtime.errors import AccessDenied
from ..tools.mcp_transport import ToolCallError
from ..tools.policy import authorized, checked_validator
from ..tools.runtime import remote_source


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
    async def before_send(invocation, source, arguments, available):
        try:
            permit = await authorize(attempt, invocation, source, arguments, delegated=True)
        except DirectCallError:
            raise ToolCallError("无权调用该工具。", kind="denied") from None
        attempt.access.track_tool(source, invocation.initiator, available)
        return permit.delegation

    attempt.tools.authorize = before_send
    attempt.tools.check_result = partial(check_result, attempt)
