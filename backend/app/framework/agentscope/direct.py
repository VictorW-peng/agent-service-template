import asyncio
import json
from contextlib import AsyncExitStack
from contextvars import ContextVar
from functools import partial
from inspect import Parameter, iscoroutinefunction, signature
from uuid import uuid4

import httpx

from agentscope.message import TextBlock, ToolResultState
from agentscope.tool import FunctionTool, ToolChunk

from ..extensions import (
    DirectCallError, current_delegation, current_tool_call, current_tool_principal, http_request_kind,
)
from ..integrations import HttpClient, integration_call_context, pause_execution_budget, validate_resource_name
from ..runtime.errors import OperationNotExecuted
from ..tools.audit import public_copy, publish_summary
from ..tools.mcp_transport import origin
from ..tools.runtime import pause_transport_timeout
from .operations import controlled_function, dispatch_result
from .results import direct_status, filtered_chunk, operation_feedback, record_outcome
from .tool_access import (
    TRANSPORT_ERRORS, bind_arguments, finish_error, function_identity, handle_integration_error,
    lightweight_http_guard, tool_budget_context, write_dispatch_guard,
)


_before_send = ContextVar("direct_before_send", default=None)


def request_guard(client, attempt, invocation, permit, timer):
    checking = asyncio.Lock()

    async def check(sender, request):
        if (sender is not client or current_tool_principal() is not attempt.access.principal
                or current_tool_call().invocation_id != invocation.invocation_id):
            raise DirectCallError("denied")
        kind = http_request_kind(request.extensions)
        if (permit.write and kind is None) or (not permit.write and kind == "write"):
            raise DirectCallError("denied")
        # Concurrent requests on this call share one timer and one dispatch.
        async with checking:
            if permit.write and invocation.dispatched:
                raise DirectCallError("denied")
            dispatch = not invocation.dispatched and (not permit.write or kind == "write")
            with pause_transport_timeout(timer), pause_execution_budget():
                access = await permit.arm() if dispatch else await permit.revalidate()
            # Only the business adapter knows where it placed the grant.
            if access.delegation != current_delegation():
                raise DirectCallError("denied")
            if dispatch:
                permit.claim(invocation.dispatch)

    return check


class DirectClients:
    def __init__(self, stack):
        self.stack = stack
        self.clients = {}

    def get(self, factory):
        key = id(factory)
        if key not in self.clients:
            client = factory()
            self.stack.push_async_callback(client.aclose)
            expected = origin(client.base_url)
            if expected[0] not in {"http", "https"} or not expected[1]:
                raise ValueError("A fixed HTTP base URL is required")

            async def check_origin(request):
                if origin(request.url) != expected:
                    raise ValueError("HTTP origin changed")
                # A shared client outlives each individual HTTP tool invocation.
                guard = _before_send.get()
                if guard is None:
                    raise DirectCallError("denied")
                await guard(client, request)

            client.event_hooks["request"].append(check_origin)
            # Keep the factory alive so its identity cannot be reused.
            self.clients[key] = (factory, client)
        return self.clients[key][1]


def business_callable(fn):
    rule = getattr(fn, "__direct_tool__", None)
    if rule is None:
        return fn
    parameters = list(signature(fn).parameters.values())
    if rule.http is not None and rule.resource is not None:
        raise ValueError("direct_tool cannot specify both http and resource")
    if rule.http is not None:
        if iscoroutinefunction(rule.http) or iscoroutinefunction(rule.http.__call__):
            raise ValueError("HTTP factory must be synchronous")
        signature(rule.http).bind()
        if not iscoroutinefunction(fn) or not parameters or parameters.pop(0).kind != Parameter.POSITIONAL_ONLY:
            raise ValueError("HTTP tools require an async function with a positional-only client")
        fn = partial(fn, None)
    elif rule.resource is not None:
        validate_resource_name(rule.resource)
        if not iscoroutinefunction(fn) or not parameters or parameters.pop(0).kind != Parameter.POSITIONAL_ONLY:
            raise ValueError("Resource HTTP tools require an async function with a positional-only client")
        fn = partial(fn, None)
    for param in parameters:
        if param.name == "summarize" or param.kind not in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY):
            raise ValueError(f"Invalid direct tool parameter: {param.name}")
    return fn


async def call_direct(attempt, fn, arguments, summarize):
    invocation = attempt.tools.business_invocation(fn, direct=True)
    result = await execute(attempt, fn, arguments, invocation)
    await publish_summary(invocation, result, summarize, attempt.sink)
    return result


async def execute(attempt, fn, arguments, invocation):
    try:
        attempt.check_active()
        rule = getattr(fn, "__direct_tool__", None)
        rules = getattr(attempt, "tool_rules", None)
        filtered = rules is not None and rules.for_local(fn) is not None
        if rule is None or (invocation.initiator == "model" and (
            attempt.tools.local_tools.get(invocation.name) is not fn
            or (not filtered and not callable(rule.public_result))
        )):
            raise DirectCallError("denied")

        try:
            business = business_callable(fn)
            schema = FunctionTool(business).input_schema
        except Exception:
            raise DirectCallError("denied") from None

        arguments = bind_arguments(business, schema, arguments)
        async with controlled_function(attempt, invocation, fn, arguments, delegated=True) as permit:
            result = await dispatch_result(
                attempt, invocation, permit, lambda: dispatch(attempt, invocation, fn, rule, arguments, permit),
            )
        if invocation.initiator == "model" and not filtered:
            try:
                result = public_copy(rule.public_result(result))
            except Exception:
                raise DirectCallError("failed") from None
        return result
    except BaseException as exc:
        await finish_error(invocation, exc)
        raise


async def dispatch(attempt, invocation, fn, rule, arguments, permit):
    deferred_http = rule.http is not None or rule.resource is not None
    access = await permit.arm() if not deferred_http else await permit.revalidate()
    limit = asyncio.timeout(None)
    request_id = uuid4().hex
    invocation.request_id = request_id
    try:
        async with AsyncExitStack() as stack:
            if rule.http is not None:
                clients = DirectClients(stack) if attempt.isolate_clients else attempt.direct_clients
                client = clients.get(rule.http)
                guard = request_guard(client, attempt, invocation, permit, limit)
                stack.callback(_before_send.reset, _before_send.set(guard))
                fn = partial(fn, client)
            elif rule.resource is not None:
                client = attempt.get_resource(rule.resource)
                if not isinstance(client, HttpClient):
                    raise DirectCallError("failed")
                guard = request_guard(client, attempt, invocation, permit, limit)
                fn = partial(fn, client)
            else:
                guard = lightweight_http_guard(attempt, invocation, permit, timer=limit)
            attempt.check_active()
            async with limit:
                with (
                    function_identity(attempt, invocation, access),
                    integration_call_context(
                        run_id=attempt.run_id,
                        invocation_id=invocation.invocation_id,
                        request_id=request_id,
                        operation_id=invocation.operation_id,
                        before_http=guard,
                        on_write_dispatch=write_dispatch_guard(attempt, permit),
                    ),
                    tool_budget_context(attempt, rule.timeout),
                ):
                    loop = asyncio.get_running_loop()
                    deadline = loop.time() + rule.timeout
                    limit.reschedule(deadline)
                    if iscoroutinefunction(fn):
                        if not deferred_http:
                            permit.claim(invocation.dispatch)
                        result = await fn(**arguments)
                    else:
                        def check_worker():
                            current_tool_principal()
                            if loop.time() >= deadline:
                                raise TimeoutError

                        def invoke():
                            permit.claim(lambda: invocation.dispatch(
                                check_active=check_worker, notify=loop.call_soon_threadsafe))
                            return fn(**arguments)

                        result = await asyncio.to_thread(invoke)
                if permit.write:
                    if not invocation.dispatched:
                        raise DirectCallError("failed")
                    invocation.upstream_state = permit.classify(result)
                if not limit.expired():
                    invocation.record("success")
    except Exception as exc:
        # SDK cleanup may replace cancellation with its own error.
        if attempt.stopping:
            raise asyncio.CancelledError from None
        attempt.access.check_active()
        if isinstance(exc, OperationNotExecuted):
            raise
        handled = handle_integration_error(invocation, permit, exc, request_id=request_id)
        if handled is not None:
            raise handled from None
        if isinstance(exc, DirectCallError) and (exc.kind == "denied" or exc.code is not None):
            raise
        if limit.expired() or isinstance(exc, (TimeoutError, httpx.TimeoutException)):
            raise DirectCallError("timeout") from None
        if isinstance(exc, TRANSPORT_ERRORS):
            invocation.record("unknown", reason="transport_error")
        raise DirectCallError("failed") from None
    if limit.expired():
        raise DirectCallError("timeout")
    return result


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
        except OperationNotExecuted as error:
            return operation_feedback(attempt, invocation, error)
        except DirectCallError as error:
            if rule is not None and invocation is not None:
                record_outcome(attempt, invocation, direct_status(error.kind))
            denied = error.kind == "denied"
            text = "无权调用该工具。" if (denied and error.code is None) else str(error)
            return ToolChunk(content=[TextBlock(text=text)],
                             state=ToolResultState.DENIED if denied else ToolResultState.ERROR)
        except asyncio.CancelledError:
            raise
        except Exception:
            attempt.check_active()
            if rule is None or invocation is None:
                raise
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
