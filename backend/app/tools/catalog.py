import asyncio
import json
import logging
import re
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from dataclasses import dataclass


from agentscope.exception import ToolNotFoundError
from agentscope.message import TextBlock, ToolResultState
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import FunctionTool, ToolBase, ToolChunk, Toolkit, ToolResponse
from mcp.types import Tool
from jsonschema.protocols import Validator
from referencing.exceptions import Unresolvable
from jsonschema import SchemaError, validators
from referencing import Registry
from referencing.jsonschema import specification_with

from .clock import get_current_time
from .mcp_transport import MCPTransport, ToolCallError, contracts_match
from .nacos import Binding, Endpoint, NacosRegistry, RegistryError


logger = logging.getLogger(__name__)
audit_logger = logging.getLogger("uvicorn.error.mcp_audit")


def _reason(exc):
    # Registry failures carry only their category. Transport exceptions may contain credentials.
    return str(exc) if isinstance(exc, RegistryError) else type(exc).__name__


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

    async def invoke(self, arguments):
        try:
            result = await self.run._call(self.mcp_name, self.name, arguments, "model")
        except ToolCallError as exc:
            return ToolChunk(content=[TextBlock(text=str(exc))], state=ToolResultState.ERROR)
        blocks = [TextBlock(text=item.text if item.type == "text" else item.model_dump_json(by_alias=True))
                  for item in result.content]
        if result.structured_content is not None:
            blocks.append(TextBlock(text=json.dumps(result.structured_content, ensure_ascii=False)))
        return ToolChunk(content=blocks, state=ToolResultState.SUCCESS)


class RunToolkit(Toolkit):
    """Keep the model's original arguments at the remote authorization boundary."""

    def __init__(self, local, remote, run):
        super().__init__(tools=[local, *remote])
        self.local_name = local.name
        self.remote = {tool.name: tool for tool in remote}
        self.run = run

    async def check_tool_available(self, tool_name, activated_groups):
        try:
            return await super().check_tool_available(tool_name, activated_groups)
        except ToolNotFoundError:
            # AgentScope rejects unknown model names before it enters call_tool.
            self.run.audit_denied_model_call(tool_name)
            raise

    async def call_tool(self, tool_call, state):
        tool = self.remote.get(tool_call.name)
        if tool is None:
            if tool_call.name != self.local_name:
                self.run.audit_denied_model_call(tool_call.name)
            async for item in super().call_tool(tool_call, state):
                yield item
            return
        try:
            arguments = json.loads(tool_call.input)
        except ValueError:
            arguments = None
        chunk = await tool.invoke(arguments)
        yield chunk
        yield ToolResponse(id=tool_call.id).append_chunk(chunk)


class RunTools:
    def __init__(self, catalog, run_id):
        self.catalog = catalog
        self.run_id = run_id
        self.targets = {}
        self.unavailable = list(catalog.unavailable())
        self.origins = defaultdict(list)
        for service, binding in catalog.bindings.items():
            endpoint = catalog.endpoints.get(service)
            known_names = set(binding.tools or ()) | set(binding.model_tools or ())
            if endpoint is not None:
                known_names.update(endpoint.schemas)
            for name in known_names:
                self.origins[name].append(binding)
        models = defaultdict(list)
        for service, targets in catalog.targets.items():
            for name, target in targets.items():
                self.targets[service, name] = target
                allowed = target.binding.model_tools
                if allowed is None or name in allowed:
                    models[name].append(target)
        local = FunctionTool(get_current_time, is_read_only=True,
                             permission=PermissionDecision(PermissionBehavior.ALLOW, "Read the UTC clock"))
        remote = []
        for name, candidates in models.items():
            if len(candidates) == 1 and name != local.name and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
                remote.append(ModelTool(self, candidates[0]))
            else:
                origins = [c.binding.name for c in candidates]
                if name == local.name:
                    origins.append("local")
                logger.warning("MCP model name unavailable tool=%s services=%s", name, origins)
                self.unavailable.append(name)
        self.remote_model_names = frozenset(tool.name for tool in remote)
        self.toolkit = RunToolkit(local, remote, self)

    def audit_denied_model_call(self, name):
        candidates = self.origins.get(name)
        if candidates:
            for binding in candidates:
                self.audit(binding.name, binding.version, name, "model", "denied")
        else:
            self.audit("-", "-", name, "model", "denied")

    def audit(self, service, version, name, source, status):
        audit_logger.info("MCP call run=%s source=%s service=%s version=%s tool=%s status=%s",
                    self.run_id, source, service, version, name, status)

    async def call(self, service, name, arguments):
        return await self._call(service, name, arguments, "business")

    async def _call(self, service, name, arguments, source):
        target = self.targets.get((service, name))
        current = self.catalog.targets.get(service, {}).get(name)
        binding = self.catalog.bindings.get(service)
        version = binding.version if binding else "-"
        status = "denied"
        try:
            if target is None or current is None or current.endpoint is not target.endpoint:
                raise ToolCallError(f"{service}/{name} 无法核实结果：工具不可用。")
            status = "invalid_arguments"
            try:
                json.dumps(arguments, allow_nan=False)
                valid = isinstance(arguments, dict) and target.validator.is_valid(arguments)
            except (TypeError, ValueError, Unresolvable):
                valid = False
            if not valid:
                raise ToolCallError(f"{service}/{name} 无法核实结果：参数无效。")
            status = "failed"
            try:
                async with asyncio.timeout(self.catalog.call_timeout):
                    result = await self.catalog.transport.call(target.endpoint, name, arguments)
            except ToolCallError:
                raise
            except Exception as exc:
                if self.catalog.endpoints.get(service) is target.endpoint:
                    self.catalog.offline(service, exc)
                raise ToolCallError(f"{service}/{name} 无法核实结果：工具调用失败。") from None
            if result.is_error:
                raise ToolCallError(f"{service}/{name} 无法核实结果：工具执行失败。")
            status = "success"
            return result
        finally:
            self.audit(service, version, name, source, status)


class Catalog:
    def __init__(self, registry, transport, discovery_timeout, call_timeout):
        self.registry = registry
        self.transport = transport
        self.endpoints = {}
        self.targets = {}
        self.bindings = {}
        self.pending = {}
        self.failed = {}
        self.epoch = Counter()
        self.discovery_timeout = discovery_timeout
        self.call_timeout = call_timeout
        self.policy_failed = False
        self.retry_policy = False

    def unavailable(self):
        if self.policy_failed:
            yield "远程工具配置暂不可用"
        for name, binding in self.bindings.items():
            if name in self.failed:
                if binding.model_tools != frozenset() and binding.tools != frozenset():
                    yield binding.description or name
                continue
            endpoint = self.endpoints.get(name)
            if endpoint is not None:
                approved = binding.tools if binding.tools is not None else endpoint.schemas.keys()
                missing = set(approved) - self.targets[name].keys()
                if binding.model_tools is not None:
                    missing.intersection_update(binding.model_tools)
                yield from sorted(missing)

    async def discover(self):
        if not self.registry.configured:
            return
        try:
            async with asyncio.timeout(self.discovery_timeout):
                self.bindings = await self.registry.read_bindings()
        except Exception as exc:
            self.policy_failed = True
            self.retry_policy = getattr(exc, "retryable", True)
            logger.warning("MCP binding discovery failed reason=%s", _reason(exc))
            return
        self.policy_failed = self.retry_policy = False
        await asyncio.gather(*(self.refresh(name) for name in self.bindings))

    def offline(self, service, exc):
        self.epoch[service] += 1
        self.endpoints.pop(service, None)
        self.targets.pop(service, None)
        self.failed[service] = getattr(exc, "retryable", True)
        logger.warning("MCP discovery failed service=%s version=%s reason=%s",
                       service, self.bindings[service].version, _reason(exc))

    async def refresh(self, service):
        task = self.pending.get(service)
        if task is None or task.done():
            task = self.pending[service] = asyncio.create_task(self._refresh(service))
        await asyncio.shield(task)

    async def _refresh(self, service):
        binding = self.bindings[service]
        epoch = self.epoch[service]
        try:
            async with asyncio.timeout(self.discovery_timeout) as budget:
                endpoint = self.endpoints.get(service)
                candidates = [endpoint] if endpoint is not None else await self.registry.resolve(binding)
                for index, candidate in enumerate(candidates):
                    remaining = budget.when() - asyncio.get_running_loop().time()
                    try:
                        async with asyncio.timeout(remaining / (len(candidates) - index)):
                            listed = await self.transport.list_tools(candidate)
                    except Exception:
                        if index + 1 == len(candidates):
                            raise
                        continue
                    endpoint = candidate
                    break
                targets = self.match(service, binding, endpoint, listed)
        except Exception as exc:
            if self.epoch[service] == epoch:
                self.offline(service, exc)
            return
        if self.epoch[service] == epoch:
            self.endpoints[service] = endpoint
            self.targets[service] = targets
            self.failed.pop(service, None)

    def match(self, service, binding, endpoint, listed):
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
                targets[tool.name] = Target(binding, endpoint, tool, validator)
            except (SchemaError, TypeError, ValueError, Unresolvable, AttributeError):
                logger.warning("MCP contract mismatch service=%s version=%s tool=%s", service, binding.version, tool.name)
        expected = set(endpoint.schemas) if binding.tools is None else binding.tools
        for name in sorted(expected - counts.keys()):
            logger.warning("MCP tool missing service=%s version=%s tool=%s", service, binding.version, name)
        return targets

    async def recover(self, interval):
        while True:
            await asyncio.sleep(interval)
            if self.retry_policy:
                await self.discover()
            else:
                await asyncio.gather(*(self.refresh(s) for s, retry in self.failed.items() if retry))

    async def for_run(self, run_id):
        await asyncio.gather(*(self.refresh(service) for service in self.endpoints))
        return RunTools(self, run_id)


@asynccontextmanager
async def open_catalog(settings=None, *, registry=None, transport=None, recovery_interval=30, discovery_timeout=5, call_timeout=20):
    if registry is None:
        registry = NacosRegistry(settings)
    async with registry as client:
        catalog = Catalog(client, transport or MCPTransport(), discovery_timeout, call_timeout)
        recovery = None
        try:
            await catalog.discover()
            if client.configured:
                recovery = asyncio.create_task(catalog.recover(recovery_interval))
            yield catalog
        finally:
            tasks = list(catalog.pending.values())
            if recovery is not None:
                tasks.append(recovery)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
