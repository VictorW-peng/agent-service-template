import asyncio
import json
import logging
import os
import re
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from uuid import uuid4

from agentscope.exception import ToolNotFoundError
from agentscope.message import TextBlock, ToolResultState
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import FunctionTool, RegisteredTool, ToolBase, ToolChunk, Toolkit, ToolResponse
from mcp.types import Tool
from jsonschema.protocols import Validator
from referencing.exceptions import Unresolvable
from jsonschema import SchemaError, validators
from referencing import Registry
from referencing.jsonschema import specification_with

from ..framework.config.settings import timeout_seconds
from .mcp_transport import DiscoveryTiming, MCPTransport, ToolCallError, contracts_match, transient_transport_error
from .nacos import Binding, Endpoint, NacosRegistry, RegistryError


logger = logging.getLogger(__name__)
audit_logger = logging.getLogger("uvicorn.error.mcp_audit")


def _reason(exc):
    # Registry failures carry only their category. Transport exceptions may contain credentials.
    return str(exc) if isinstance(exc, RegistryError) else type(exc).__name__


def _transient(exc):
    return isinstance(exc, TimeoutError) or isinstance(exc, RegistryError) and getattr(exc, "transient", False)


def checked_validator(schema):
    default = None if "$schema" in schema else validators.Draft202012Validator
    cls = validators.validator_for(schema, default=default)
    if cls is None:
        raise ValueError("Unknown JSON Schema dialect")
    cls.check_schema(schema)
    dialect = cls.META_SCHEMA.get("$id") or cls.META_SCHEMA["id"]
    resource = specification_with(dialect).create_resource(schema)
    registry = Registry()
    pending = [(resource, registry.resolver_with_root(resource))]
    while pending:
        part, resolver = pending.pop()
        if isinstance(part.contents, dict):
            for key in ("$ref", "$dynamicRef", "$recursiveRef"):
                if key in part.contents:
                    resolver.lookup(part.contents[key])
        pending.extend((child, resolver.in_subresource(child)) for child in part.subresources())
    return cls(schema, registry=registry, format_checker=cls.FORMAT_CHECKER)


@dataclass
class Target:
    binding: Binding
    endpoint: Endpoint
    definition: Tool
    validator: Validator
    watch: object

    def matches(self, binding, endpoint):
        schema = endpoint.schemas.get(self.definition.name)
        return (self.binding.version == binding.version
                and self.binding.same_credentials(binding)
                and self.endpoint.url == endpoint.url
                and self.endpoint.transport == endpoint.transport
                and self.endpoint.headers == endpoint.headers
                and schema is not None and contracts_match(self.definition.input_schema, schema))

    @property
    def model_allowed(self):
        return self.binding.model_tools is None or self.definition.name in self.binding.model_tools


@dataclass
class Service:
    binding: Binding
    watch: object | None = None
    endpoint: Endpoint | None = None
    targets: dict[str, Target] = field(default_factory=dict)
    pending: asyncio.Task | None = None
    checking: asyncio.Task | None = None
    candidates: list[Endpoint] = field(default_factory=list)
    epoch: int = 0
    retry: bool = False
    dirty: bool = False
    notified: bool = False
    verified: bool = False
    list_failed: bool = False
    failure: tuple[str, str] | None = None
    failures: int = 0
    skip_retries: int = 0


@dataclass
class Invocation:
    run_id: str
    name: str
    initiator: str
    source: str
    service: str = "-"
    version: str = "-"
    invocation_id: str = field(default_factory=lambda: uuid4().hex)
    status: str | None = None

    def audit(self, status=None):
        if self.status is not None:
            return
        self.status = status
        name = self.name if re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", self.name) else "-"
        audit_logger.info("Tool call run=%s initiator=%s source=%s service=%s version=%s tool=%s status=%s "
                          "invocation_id=%s phase=%s",
                          self.run_id, self.initiator, self.source, self.service, self.version, name,
                          status or "unknown", self.invocation_id, "finished" if status else "started")


class ModelTool(ToolBase):
    is_concurrency_safe = False
    is_read_only = False
    is_mcp = True

    def __init__(self, run, target):
        super().__init__()
        self.run = run
        self.mcp_name = target.binding.name
        self.name = target.definition.name
        self.description = target.definition.description or self.name
        self.input_schema = target.definition.input_schema

    async def check_permissions(self, tool_input, context):
        return PermissionDecision(PermissionBehavior.ALLOW, "Approved model tool")

    async def call(self, **kwargs):
        return await self.invoke(kwargs)

    async def invoke(self, arguments, invocation=None):
        try:
            result, _ = await self.run._call(self.mcp_name, self.name, arguments, "model", invocation)
        except ToolCallError as exc:
            return ToolChunk(content=[TextBlock(text=str(exc))], state=ToolResultState.ERROR)
        blocks = [TextBlock(text=item.text if item.type == "text" else item.model_dump_json(by_alias=True))
                  for item in result.content]
        if result.structured_content is not None:
            blocks.append(TextBlock(text=json.dumps(result.structured_content, ensure_ascii=False)))
        return ToolChunk(content=blocks, state=ToolResultState.SUCCESS,
                         metadata={"structured_content": result.structured_content} if result.structured_content is not None else {})


class RunToolkit(Toolkit):
    """Keep the model's original arguments at the remote authorization boundary."""

    def __init__(self, local, remote, run):
        super().__init__(tools=[*local.values(), *remote])
        self.local_names = frozenset(local)
        self.remote = {tool.name: tool for tool in remote}
        self._approved = {**local, **self.remote}
        self.run = run

    def approved_tool(self, name):
        tool = self._approved.get(name)
        return tool if tool is not None and tool.name == name else None

    async def _get_available_tools(self, groups):
        # AgentScope 2.0.12 uses this lookup for schemas, permission checks and
        # local dispatch. Never take replacements from mutable SDK tool groups.
        return {name: RegisteredTool(tool=tool, group="basic")
                for name, tool in self._approved.items() if tool.name == name}

    async def check_tool_available(self, tool_name, activated_groups):
        try:
            return await super().check_tool_available(tool_name, activated_groups)
        except ToolNotFoundError:
            # AgentScope rejects unknown model names before it enters call_tool.
            if not self.run.tracks_model_events:
                self.run.model_invocation(tool_name).audit("denied")
            raise

    async def call_tool(self, tool_call, state):
        tool = self.approved_tool(tool_call.name)
        invocation = self.run.active_model_call(state.reply_id, tool_call.id)
        if tool is None:
            (invocation or self.run.model_invocation(tool_call.name)).audit("denied")
            chunk = ToolChunk(content=[TextBlock(text="工具不可用。")], state=ToolResultState.ERROR)
            yield chunk
            yield ToolResponse(id=tool_call.id).append_chunk(chunk)
            return
        if tool_call.name in self.local_names:
            async for item in super().call_tool(tool_call, state):
                yield item
            return
        try:
            arguments = json.loads(tool_call.input)
        except ValueError:
            arguments = None
        chunk = await tool.invoke(arguments, invocation)
        yield chunk
        yield ToolResponse(id=tool_call.id).append_chunk(chunk)


class RunTools:
    def __init__(self, catalog, run_id):
        self.catalog = catalog
        self.run_id = run_id
        self._sdk_ids = defaultdict(set)
        self._active_calls = {}
        self.tracks_model_events = False
        self.targets = {}
        self.unavailable = list(catalog.unavailable())
        self.origins = defaultdict(list)
        for service, state in catalog.services.items():
            binding = state.binding
            endpoint = state.endpoint
            known_names = set(binding.tools or ()) | set(binding.model_tools or ())
            if endpoint is not None:
                known_names.update(endpoint.schemas)
            for name in known_names:
                self.origins[name].append(binding)
        models = defaultdict(list)
        for service, state in catalog.services.items():
            if state.endpoint is None:
                continue
            for name, target in state.targets.items():
                self.targets[service, name] = target
                if target.model_allowed:
                    models[name].append(target)
        local = catalog.local_tools
        remote = []
        for name, candidates in models.items():
            if len(candidates) == 1 and name not in local and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
                remote.append(ModelTool(self, candidates[0]))
            else:
                origins = [c.binding.name for c in candidates]
                if name in local:
                    origins.append("local")
                logger.warning("MCP model name unavailable tool=%s services=%s", name, origins)
                self.unavailable.append(name)
        self.remote_model_names = frozenset(tool.name for tool in remote)
        self.toolkit = RunToolkit(local, remote, self)

    def sdk_call_id(self, reply, call):
        # AgentScope skips execution if a prior step already produced a result for this ID.
        if call in self._sdk_ids[reply]:
            call = uuid4().hex
        self._sdk_ids[reply].add(call)
        return call

    def active_model_call(self, reply, call):
        return self._active_calls.get((reply, call))

    def model_event(self, event):
        # The SDK can reuse the pair across reasoning steps in one reply.
        self.tracks_model_events = True
        key = event["reply_id"], event["tool_call_id"]
        invocation = self._active_calls.get(key)
        if invocation is None:
            invocation = self.model_invocation(event["tool_call_name"])
            self._active_calls[key] = invocation
            invocation.audit()
        if event["type"] == "TOOL_RESULT_END":
            del self._active_calls[key]
            if invocation.source != "local" and invocation.name not in self.remote_model_names:
                invocation.audit("denied")
            else:
                invocation.audit({"success": "success", "denied": "denied", "error": "failed"}
                                 .get(event["state"], "unknown"))
        return invocation

    def model_invocation(self, name):
        if name in self.toolkit.local_names:
            return Invocation(self.run_id, name, "model", "local")
        candidates = self.origins.get(name, ())
        model_tool = self.toolkit.remote.get(name)
        if model_tool:
            binding = self.targets[model_tool.mcp_name, name].binding
        else:
            binding = candidates[0] if len(candidates) == 1 else None
        return Invocation(self.run_id, name, "model", "mcp" if candidates else "unknown",
                          binding.name if binding else "-", binding.version if binding else "-")

    async def call(self, service, name, arguments, *, summarize=None, emit=None):
        result, invocation = await self._call(service, name, arguments, "business")
        if summarize is None:
            audit_logger.debug("Tool summary disabled run=%s invocation_id=%s", self.run_id, invocation.invocation_id)
            return result
        try:
            output = summarize(result)
            if not ((isinstance(output, str) and output.strip()) or (isinstance(output, dict) and output)):
                raise ValueError
            # Freeze the public copy before yielding control to the event sink.
            encoded = json.dumps(output, allow_nan=False, ensure_ascii=False)
            if re.search(r"(?<!\\)(?:\\\\)*\\u0000", encoded):  # PostgreSQL JSONB rejects U+0000.
                raise ValueError
            output = json.loads(encoded.encode())
        except Exception:
            audit_logger.warning("Tool summary omitted run=%s invocation_id=%s", self.run_id, invocation.invocation_id)
            return result
        payload = dict(invocation_id=invocation.invocation_id, tool_call_id=uuid4().hex, name=name,
                       reply_id=None, initiator="business", source="mcp")
        await emit("tool.started", {**payload, "_entry_id": invocation.invocation_id + "/tool.started"})
        await emit("tool.finished", {**payload, "_entry_id": invocation.invocation_id + "/tool.finished",
                                     "status": "success", "output": output})
        return result

    async def _call(self, service, name, arguments, initiator, invocation=None):
        target = self.targets.get((service, name))
        state = self.catalog.services.get(service)
        binding = target.binding if target else self.catalog.binding_for(service)
        version = binding.version if binding else "-"
        if invocation is None:
            invocation = Invocation(self.run_id, name, initiator, "mcp", service, version)
            invocation.audit()
        status = "denied"

        def check_access():
            nonlocal status
            if (target is None or not self.catalog.authorized(target, initiator)
                    or initiator == "model" and name not in self.remote_model_names):
                status = "denied"
                raise ToolCallError(f"{service}/{name} 无法核实结果：工具不可用。")

        def before_send():
            nonlocal status
            check_access()
            # No confirmed reply after dispatch means that the operation may have run.
            status = "unknown"

        try:
            check_access()
            status = "invalid_arguments"
            try:
                json.dumps(arguments, allow_nan=False)
                valid = isinstance(arguments, dict) and target.validator.is_valid(arguments)
            except (TypeError, ValueError, Unresolvable):
                valid = False
            if not valid:
                raise ToolCallError(f"{service}/{name} 无法核实结果：参数无效。")
            status = "failed"
            await self.catalog.verify_policy()
            check_access()
            if not await self.catalog.wait_for_check(self.catalog.recheck(state)):
                logger.warning("MCP registration check timed out service=%s version=%s", service, version)
            check_access()
            epoch = state.epoch
            timing = DiscoveryTiming("tool_call")
            try:
                async with asyncio.timeout(self.catalog.call_timeout):
                    result = await self.catalog.transport.call(target.endpoint, name, arguments,
                                                               before_send=before_send)
            except ToolCallError:
                if status == "unknown":
                    status = "failed"  # Explicit endpoint error.
                raise
            except Exception as exc:
                if self.catalog.services.get(service) is state and state.epoch == epoch:
                    self.catalog.offline(state, exc, timing)
                raise ToolCallError(f"{service}/{name} 无法核实结果：工具调用失败。") from None
            if result.is_error:
                status = "failed"
                raise ToolCallError(f"{service}/{name} 无法核实结果：工具执行失败。")
            status = "success"
            return result, invocation
        finally:
            invocation.audit(status)


class Catalog:
    def __init__(self, registry, transport, discovery_timeout, call_timeout, registry_timeout=5):
        self.registry = registry
        self.transport = transport
        self.services: dict[str, Service] = {}
        self.discovery_timeout = discovery_timeout
        self.registry_timeout = registry_timeout
        self.call_timeout = call_timeout
        self.policy_failed = False
        self.resync = False
        self.retry_policy = False
        self.policy_watch = None
        self.policy_task = None
        self.revision = 0
        self.applied_revision = 0
        self.closed = False
        self.tasks = set()
        self.retiring = set()

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def binding_for(self, service):
        state = self.services.get(service)
        return state.binding if state else None

    def authorized(self, target, source):
        name = target.definition.name
        state = self.services.get(target.binding.name)
        current = state.targets.get(name) if state else None
        if (self.closed or current is None or state.endpoint is None or current.watch is not target.watch
                or not target.matches(state.binding, current.endpoint)):
            return False
        if source == "business":
            return True
        candidates = [other.targets[name] for other in self.services.values()
                      if name in other.targets and other.targets[name].model_allowed]
        return len(candidates) == 1 and candidates[0] is current

    def unavailable(self):
        if self.policy_failed:
            yield "远程工具配置暂不可用"
        for name, state in self.services.items():
            binding = state.binding
            if state.endpoint is None:
                if binding.model_tools != frozenset() and binding.tools != frozenset():
                    yield binding.description or name
                continue
            approved = binding.tools if binding.tools is not None else state.endpoint.schemas.keys()
            missing = set(approved) - state.targets.keys()
            if binding.model_tools is not None:
                missing.intersection_update(binding.model_tools)
            yield from sorted(missing)

    async def policy_changed(self, event="changed"):
        if self.closed:
            return
        settings = getattr(self.registry, "settings", None)
        audit_logger.info("MCP bindings instance=%s namespace=%s group=%s data_id=%s event=%s revision=%s",
                          os.getpid(), self.registry.namespace, getattr(settings, "config_group", "-"),
                          getattr(settings, "data_id", "-"), event, self.revision + 1)
        if event == "disconnected":
            self.resync = True
            logger.warning("MCP configuration disconnected, retaining verified bindings")
            return
        if event == "reconnected":
            self.resync = True
        self.revision += 1
        self.ensure_policy_read()

    def ensure_policy_read(self):
        if self.policy_task is None or self.policy_task.done():
            self.policy_task = self.spawn(self.read_policy())
        return self.policy_task

    async def wait_for_check(self, check):
        # A caller timing out must not cancel a check shared with other callers.
        _, pending = await asyncio.wait([check], timeout=self.registry_timeout)
        if pending:
            return False
        check.result()
        return True

    async def verify_policy(self):
        # Listener failures can be silent. Share one authoritative read across callers.
        if not await self.wait_for_check(self.ensure_policy_read()):
            self.resync = True
            logger.warning("MCP policy check timed out, retaining verified bindings")

    async def read_policy(self):
        timing = DiscoveryTiming("nacos_config")
        try:
            async with asyncio.timeout(self.registry_timeout):
                if self.policy_watch is None:
                    self.policy_watch = await self.registry.watch_bindings(self.policy_changed)
                while True:
                    revision = self.revision
                    try:
                        bindings = await self.registry.read_bindings()
                    except Exception:
                        if revision != self.revision:
                            continue
                        raise
                    if revision == self.revision:
                        break
        except Exception as exc:
            if not _transient(exc):
                self.apply_bindings({})
            self.policy_failed = not self.services
            self.resync = True
            self.retry_policy = getattr(exc, "retryable", True)
            logger.warning("MCP binding discovery failed reason=%s %s", _reason(exc), timing)
            return
        self.policy_failed = self.retry_policy = False
        if self.applied_revision == self.revision and not self.resync:
            # Routine checks must not retry unrelated offline or denied services.
            if bindings == {name: state.binding for name, state in self.services.items()}:
                return
            self.revision += 1
        self.applied_revision = self.revision
        self.apply_bindings(bindings)
        self.resync = False
        audit_logger.info("MCP bindings applied instance=%s revision=%s services=%s",
                          os.getpid(), self.revision, len(bindings))

    def audit_service(self, state, event):
        model = sorted(name for name, target in state.targets.items() if target.model_allowed)
        audit_logger.info("MCP catalog instance=%s revision=%s event=%s service=%s version=%s "
                          "epoch=%s business=%s model=%s", os.getpid(), self.revision, event,
                          state.binding.name, state.binding.version, state.epoch, sorted(state.targets), model)

    def apply_bindings(self, bindings):
        for name, state in list(self.services.items()):
            binding = bindings.get(name)
            if binding is None or binding.version != state.binding.version:
                del self.services[name]
                state.epoch += 1
                state.targets.clear()
                self.audit_service(state, "removed")
                task = asyncio.create_task(self.retire(state))
                self.retiring.add(task)
                task.add_done_callback(self.retiring.discard)
        for name, binding in bindings.items():
            state = self.services.get(name)
            if state is None:
                state = self.services[name] = Service(binding)
                self.refresh(state)
                continue
            if state.binding != binding:
                self.restrict(state, binding)
                self.audit_service(state, "restricted")
            elif not self.resync and state.endpoint is not None:
                continue
            if state.watch is None:
                state.epoch += 1
                state.dirty = True
                self.refresh(state)
            else:
                self.recheck(state, notified=True)

    def restrict(self, state, binding):
        previous = state.binding
        state.binding = binding
        state.verified = False
        state.candidates = []
        if not previous.same_credentials(binding):
            state.endpoint = None
            state.targets.clear()
            return
        # New permissions become visible only after both registration and listing succeed.
        retained = {}
        for name, target in state.targets.items():
            if binding.tools is not None and name not in binding.tools:
                continue
            if binding.model_tools is not None and name not in binding.model_tools:
                target = replace(target, binding=binding)
            retained[name] = target
        state.targets = retained

    async def retire(self, state):
        if state.pending is not None:
            await asyncio.gather(state.pending, return_exceptions=True)
        await self.unsubscribe(state.watch)

    async def unsubscribe(self, watch):
        if watch is not None:
            try:
                await watch.aclose()
            except Exception as exc:
                logger.warning("MCP unsubscribe failed reason=%s", _reason(exc))

    def offline(self, state, exc, timing):
        state.epoch += 1
        state.endpoint = None
        state.candidates = []
        state.targets.clear()
        state.list_failed = False
        state.retry = getattr(exc, "retryable", True)
        failure = (timing.stage, _reason(exc))
        if state.failure != failure:
            self.audit_service(state, "offline")
            state.failure = failure
            state.failures = 0
        state.failures += 1
        # One, two, then four recovery ticks. Registration notifications bypass the delay.
        state.skip_retries = 2 ** min(state.failures - 1, 2) - 1
        if state.failures == 1 or state.failures % 5 == 0:
            logger.warning("MCP %s failed service=%s version=%s reason=%s attempts=%s %s",
                           "call" if timing.stage == "tool_call" else "discovery",
                           state.binding.name, state.binding.version, failure[1], state.failures, timing)

    def recheck(self, state, *, notified=False):
        if notified:
            state.epoch += 1
            state.notified = True
        if state.checking is None or state.checking.done():
            state.checking = self.spawn(self.check_registration(state))
        return state.checking

    async def check_registration(self, state):
        while self.services.get(state.binding.name) is state:
            epoch = state.epoch
            timing = DiscoveryTiming("nacos_resolve")
            try:
                async with asyncio.timeout(self.registry_timeout):
                    candidates = await self.registry.resolve(state.binding)
            except Exception as exc:
                if state.epoch != epoch:
                    continue
                state.notified = False
                if _transient(exc) and state.endpoint is not None:
                    state.retry = True
                    state.verified = False
                    logger.warning("MCP retaining verified tools service=%s version=%s reason=%s %s",
                                   state.binding.name, state.binding.version, _reason(exc), timing)
                else:
                    self.offline(state, exc, timing)
                return
            if state.epoch != epoch:
                continue
            logger.debug("MCP registration verified service=%s version=%s %s",
                         state.binding.name, state.binding.version, timing)
            state.retry = state.list_failed
            state.verified = True
            changed = state.endpoint not in candidates
            if changed:
                state.epoch += 1
                state.endpoint = None
                # A live AI connection may revoke tools during a policy outage.
                # Keep only previously approved calls still valid on this registration.
                state.targets = {
                    name: target for name, target in state.targets.items()
                    if self.resync and any(target.matches(state.binding, endpoint) for endpoint in candidates)
                }
            if changed or state.notified:
                state.notified = False
                state.candidates = candidates
                state.dirty = True
                self.refresh(state)
            return

    def refresh(self, state):
        if state.pending is None or state.pending.done():
            state.pending = self.spawn(self._refresh(state))
        return state.pending

    async def _refresh(self, state):
        while self.services.get(state.binding.name) is state:
            state.dirty = False
            await self.discover(state)
            if not state.dirty:
                return

    async def subscribe(self, state):
        binding = state.binding
        watch = None

        async def changed(event="changed"):
            if self.closed or watch is None or self.services.get(binding.name) is not state:
                return
            self.audit_service(state, event)
            if event == "disconnected":
                state.verified = False
                logger.warning("MCP subscription disconnected service=%s version=%s",
                               binding.name, binding.version)
            else:
                self.recheck(state, notified=True)

        key = (self.registry.namespace, binding.name, binding.version)
        watch = await self.registry.watch_service(key, changed)
        state.watch = watch

    async def discover(self, state):
        binding = state.binding
        epoch = state.epoch
        timing = DiscoveryTiming("nacos_subscribe")
        try:
            async with asyncio.timeout(self.registry_timeout):
                if state.watch is None:
                    await self.subscribe(state)
                endpoint = state.endpoint
                candidates = [endpoint] if endpoint is not None else state.candidates
                if not candidates:
                    timing.enter("nacos_resolve")
                    candidates = await self.registry.resolve(binding)
                    if epoch != state.epoch:
                        return
                    state.verified = True
                if not candidates:
                    raise RegistryError("no active endpoint", retryable=True)
            async with asyncio.timeout(self.discovery_timeout) as budget:
                for index, candidate in enumerate(candidates):
                    remaining = budget.when() - asyncio.get_running_loop().time()
                    try:
                        async with asyncio.timeout(remaining / (len(candidates) - index)):
                            with timing.listing():
                                listed = await self.transport.list_tools(candidate)
                    except Exception:
                        if index + 1 == len(candidates):
                            raise
                        continue
                    endpoint = candidate
                    break
                timing.enter("contract")
                targets = self.match(state, endpoint, listed)
        except Exception as exc:
            if state.epoch == epoch:
                if (state.endpoint is not None and state.targets and not state.list_failed
                        and transient_transport_error(exc)):
                    state.list_failed = state.retry = True
                    logger.warning("MCP retaining verified tools service=%s version=%s reason=%s %s",
                                   binding.name, binding.version, _reason(exc), timing)
                else:
                    self.offline(state, exc, timing)
            return
        if state.epoch == epoch:
            logger.debug("MCP discovery succeeded service=%s version=%s %s", binding.name, binding.version, timing)
            previous = state.targets
            changed = state.endpoint != endpoint or state.list_failed
            state.list_failed = False
            state.failure = None
            state.failures = state.skip_retries = 0
            state.endpoint = endpoint
            state.candidates = []
            if state.verified and not self.resync:
                state.targets = targets
                state.retry = False
            else:
                state.targets = {name: target for name, target in state.targets.items()
                                 if name in targets and target.matches(binding, endpoint)}
            if (changed or previous.keys() != state.targets.keys()
                    or any(previous[name].model_allowed != target.model_allowed
                           for name, target in state.targets.items())):
                self.audit_service(state, "ready")

    def match(self, state, endpoint, listed):
        binding = state.binding
        service = binding.name
        targets = {}
        counts = Counter(tool.name for tool in listed)
        for tool in listed:
            schema = endpoint.schemas.get(tool.name)
            if schema is not None and binding.tools is not None and tool.name not in binding.tools:
                continue
            try:
                if schema is None or counts[tool.name] != 1:
                    raise ValueError
                validator = checked_validator(schema)
                if not contracts_match(schema, tool.input_schema):
                    raise ValueError
                targets[tool.name] = Target(binding, endpoint, tool, validator, state.watch)
            except (SchemaError, TypeError, ValueError, Unresolvable, AttributeError):
                logger.warning("MCP contract mismatch service=%s version=%s tool=%s", service, binding.version, tool.name)
        expected = set(endpoint.schemas) if binding.tools is None else binding.tools
        for name in sorted(expected - counts.keys()):
            logger.warning("MCP tool missing service=%s version=%s tool=%s", service, binding.version, name)
        return targets

    async def recover(self, interval):
        while True:
            await asyncio.sleep(interval)
            if self.retry_policy and self.policy_task.done():
                await self.policy_changed("retry")
            self.recover_services()

    def recover_services(self):
        for state in self.services.values():
            if state.endpoint is not None:
                if state.list_failed and state.pending is not None and not state.pending.done():
                    continue
                if state.retry or getattr(state.watch, "out_of_sync", False):
                    self.recheck(state, notified=state.list_failed)
            elif state.retry:
                if state.skip_retries:
                    state.skip_retries -= 1
                else:
                    self.refresh(state)

    async def public_tools(self):
        run = await self.for_run("app-info")
        return [{"name": item["function"]["name"], "description": item["function"].get("description", "")}
                for item in await run.toolkit.get_tool_schemas()]

    async def for_run(self, run_id):
        # A rollback to the SDK listener's previous digest may not emit an event.
        if self.applied_revision:
            await self.verify_policy()
        await asyncio.gather(*(asyncio.shield(self.refresh(state))
                               for state in self.services.values() if state.endpoint is not None))
        return RunTools(self, run_id)

    async def close(self):
        self.closed = True
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.unsubscribe(self.policy_watch)
        await asyncio.gather(*self.retiring, *(self.unsubscribe(state.watch) for state in self.services.values()))


@asynccontextmanager
async def open_catalog(settings=None, *, registry=None, transport=None, recovery_interval=30,
                       registry_timeout=None, discovery_timeout=None, call_timeout=20, local_tools=()):
    if registry_timeout is None:
        registry_timeout = timeout_seconds("NACOS_QUERY_TIMEOUT_SECONDS", 5)
    if discovery_timeout is None:
        discovery_timeout = timeout_seconds("MCP_DISCOVERY_TIMEOUT_SECONDS", 15)
    if registry is None:
        registry = NacosRegistry(settings)
    async with registry as client:
        catalog = Catalog(client, transport or MCPTransport(), discovery_timeout, call_timeout, registry_timeout)
        catalog.local_tools = {}
        for function in local_tools:
            tool = FunctionTool(function, permission=PermissionDecision(PermissionBehavior.ALLOW, "Registered local function"))
            if tool.name in catalog.local_tools:
                raise ValueError(f"Duplicate local tool: {tool.name}")
            catalog.local_tools[tool.name] = tool

        try:
            if client.configured:
                await catalog.policy_changed("startup")
                await asyncio.wait([catalog.policy_task], timeout=registry_timeout)
                initial = [state.pending for state in catalog.services.values()]
                if initial:
                    # A slow endpoint may finish in the background without delaying local tools.
                    await asyncio.wait(initial, timeout=min(registry_timeout, discovery_timeout))
                catalog.spawn(catalog.recover(recovery_interval))
            yield catalog
        finally:
            try:
                await catalog.close()
            finally:
                if transport is None:
                    await catalog.transport.aclose()
