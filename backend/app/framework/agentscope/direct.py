import asyncio
import json
from contextlib import AsyncExitStack
from functools import partial
from inspect import Parameter, iscoroutinefunction, signature

import httpx

from agentscope.message import TextBlock, ToolResultState
from agentscope.tool import FunctionTool, ToolChunk

from ..extensions import DirectCallError, current_delegation, current_tool_principal
from ..runtime.contracts import canonical_json
from ..tools.audit import Invocation, public_copy, publish_summary
from ..tools.mcp_transport import origin
from .results import direct_status, filtered_chunk, record_outcome
from .tool_access import authorize_function, bind_arguments, check_result, local_source


class DirectClients:
    def __init__(self, stack):
        self.stack = stack
        self.clients = {}

    def get(self, factory, *, attempt=None, sending=None, timer=None):
        key = id(factory)
        if key not in self.clients:
            client = factory()
            self.stack.push_async_callback(client.aclose)
            expected = origin(client.base_url)
            if expected[0] not in {"http", "https"} or not expected[1]:
                raise ValueError("A fixed HTTP base URL is required")

            checking = asyncio.Lock()

            async def check_origin(request):
                if origin(request.url) != expected:
                    raise ValueError("HTTP origin changed")
                if attempt is not None:
                    if current_tool_principal() is not attempt.access.principal:
                        raise DirectCallError("denied")
                    # Like MCP, exclude authorization from the transport budget.
                    # Concurrent requests on this call share one tool timer.
                    async with checking:
                        clock = asyncio.get_running_loop().time
                        remaining = timer.when() - clock()
                        if remaining <= 0:
                            raise TimeoutError
                        timer.reschedule(None)
                        try:
                            permit = await attempt.access.recheck(sending=sending)
                        finally:
                            timer.reschedule(clock() + remaining)
                        attempt.check_active()
                    # Only the business adapter knows where it placed the grant.
                    # A prepared request cannot safely be rewritten after rotation.
                    if permit is None or permit.delegation != current_delegation():
                        raise DirectCallError("denied")

            client.event_hooks["request"].append(check_origin)
            # Keep the factory alive so its identity cannot be reused.
            self.clients[key] = (factory, client)
        return self.clients[key][1]


def business_callable(fn):
    rule = getattr(fn, "__direct_tool__", None)
    if rule is None:
        return fn
    parameters = list(signature(fn).parameters.values())
    if rule.http is not None:
        if iscoroutinefunction(rule.http) or iscoroutinefunction(rule.http.__call__):
            raise ValueError("HTTP factory must be synchronous")
        signature(rule.http).bind()
        if not iscoroutinefunction(fn) or not parameters or parameters.pop(0).kind != Parameter.POSITIONAL_ONLY:
            raise ValueError("HTTP tools require an async function with a positional-only client")
        fn = partial(fn, None)
    for param in parameters:
        if param.name == "summarize" or param.kind not in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY):
            raise ValueError(f"Invalid direct tool parameter: {param.name}")
    return fn


async def call_direct(attempt, fn, arguments, summarize):
    invocation = Invocation(attempt.run_id, getattr(fn, "__name__", "-"), "business", "local")
    invocation.audit()
    result = await execute(attempt, fn, arguments, invocation)
    await publish_summary(invocation, result, summarize, attempt.sink)
    return result


async def execute(attempt, fn, arguments, invocation):
    status = "denied"
    try:
        attempt.check_active()
        rule = getattr(fn, "__direct_tool__", None)
        rules = getattr(attempt, "tool_rules", None)
        filtered = rules is not None and rules.for_local(fn) is not None
        if rule is None or (invocation.initiator == "model" and (
            attempt.tools.local_tools.get(invocation.name) is not fn
            or (not filtered and not callable(rule.public_result))
        )):
            raise DirectCallError(status)

        try:
            business = business_callable(fn)
            schema = FunctionTool(business).input_schema
        except Exception:
            raise DirectCallError(status) from None

        status = "invalid_arguments"
        arguments = bind_arguments(business, schema, arguments)
        status = "denied"
        scope = await authorize_function(attempt, invocation, fn, arguments, delegated=True)
        if getattr(fn, "__direct_tool__", None) is not rule:
            raise DirectCallError("denied")

        status = "failed"
        limit = asyncio.timeout(None)
        try:
            async with AsyncExitStack() as stack:
                if rule.http is not None:
                    if attempt.isolate_clients:
                        sending = (local_source(fn), invocation.initiator, canonical_json(arguments))
                        client = DirectClients(stack).get(rule.http, attempt=attempt, sending=sending, timer=limit)
                    else:
                        client = attempt.direct_clients.get(rule.http)
                    fn = partial(fn, client)
                attempt.check_active()
                status = "unknown"
                async with limit:
                    limit.reschedule(asyncio.get_running_loop().time() + rule.timeout)
                    with scope():
                        invocation.dispatched = True
                        if iscoroutinefunction(fn):
                            result = await fn(**arguments)
                        else:
                            def invoke():
                                current_tool_principal()
                                return fn(**arguments)

                            result = await asyncio.to_thread(invoke)
        except Exception as exc:
            # SDK cleanup may replace cancellation with its own error.
            if attempt.stopping:
                raise asyncio.CancelledError from None
            attempt.access.check_active()
            if isinstance(exc, DirectCallError) and exc.kind == "denied":
                status = "denied"
                raise
            if limit.expired() or isinstance(exc, (TimeoutError, httpx.TimeoutException)):
                raise DirectCallError("timeout") from None
            if not isinstance(exc, (ConnectionError, httpx.NetworkError, httpx.RemoteProtocolError)):
                status = "failed"
            raise DirectCallError("failed") from None
        if limit.expired():
            raise DirectCallError("timeout")
        await check_result(attempt)
        if invocation.initiator == "model" and not filtered:
            status = "failed"
            try:
                result = public_copy(rule.public_result(result))
            except Exception:
                raise DirectCallError(status) from None
        status = "success"
        return result
    finally:
        invocation.audit(status)


def model_tool(fn, attempt, permission):
    definition = FunctionTool(business_callable(fn))

    async def invoke(arguments, invocation):
        rule = None
        if attempt is not None and getattr(attempt, "tool_rules", None) is not None:
            rule = attempt.tool_rules.for_local(fn)
        try:
            if invocation is None or invocation.name != fn.__name__:
                raise DirectCallError("denied")
            output = await execute(attempt, fn, arguments, invocation)
        except DirectCallError as error:
            if rule is not None and invocation is not None:
                record_outcome(attempt, invocation, direct_status(error.kind))
            denied = error.kind == "denied"
            return ToolChunk(content=[TextBlock(text="无权调用该工具。" if denied else str(error))],
                             state=ToolResultState.DENIED if denied else ToolResultState.ERROR)
        except asyncio.CancelledError:
            raise
        except Exception:
            attempt.check_active()
            if rule is None or invocation is None:
                raise
            invocation.audit("failed")
            record_outcome(attempt, invocation, "error")
            return ToolChunk(content=[TextBlock(text="工具调用失败。")], state=ToolResultState.ERROR)
        if rule is not None and invocation is not None:
            return await filtered_chunk(rule, attempt, output, invocation)
        structured = isinstance(output, dict)
        text = json.dumps(output, ensure_ascii=False) if structured else output
        return ToolChunk(content=[TextBlock(text=text)], state=ToolResultState.SUCCESS,
                         metadata={"structured_content": output} if structured else {})

    return FunctionTool(invoke, name=definition.name, description=definition.description,
                        input_schema=definition.input_schema, permission=permission)
