import json
from contextlib import aclosing
from contextvars import ContextVar
from copy import deepcopy
from inspect import signature

from agentscope.exception import ToolNotFoundError
from agentscope.message import TextBlock, ToolResultState
from agentscope.middleware import MiddlewareBase
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import FunctionTool, RegisteredTool, ToolBase, ToolChoice, ToolChunk, Toolkit, ToolResponse

from ..integrations import validate_resource_name
from ..knowledge.run import select_all, validate_search
from ..runtime.contracts import canonical_json
from ..runtime.errors import OperationNotExecuted
from ..tools.mcp_transport import ToolCallError
from . import direct, structured
from .capabilities import Capabilities
from .discovery import DiscoverCapabilities, SearchKnowledge
from .context.readback import ReadContext, UNAVAILABLE
from .skills.resources import ReadSkillFile, SkillReader
from .skills.package import parse_object
from .skills.runner import RunSkillScript
from .results import (
    ToolResultUnavailable, authorized_local_tool, budget_for, direct_status, local_scope,
    filtered_chunk, operation_feedback, record_outcome,
)
from .tool_access import local_source


def _reserved_names(skills_enabled):
    reserved = {ReadContext.name, DiscoverCapabilities.name, SearchKnowledge.name}
    if skills_enabled:
        reserved.update(("Skill", ReadSkillFile.name, RunSkillScript.name))
    return reserved


def validate_internal_names(functions, bindings, *, skills_enabled):
    reserved = _reserved_names(skills_enabled)
    for index, function in enumerate(functions):
        if function.__name__ in reserved:
            raise ValueError(f"app.business.application.local_tools[{index}] ({function.__name__}): reserved name")
    for service, (binding, _) in bindings.items():
        for name in reserved.intersection(binding.model_tools):
            raise ValueError(f"AGENT_STATIC_MCP_FILE service={service!r} modelTools ({name}): reserved name")


class ModelTool(ToolBase):
    is_concurrency_safe = False
    is_read_only = False
    is_mcp = True

    def __init__(self, run, target, attempt=None):
        super().__init__()
        self.run = run
        self.target = target
        self.attempt = attempt
        self.mcp_name = target.binding.name
        self.name = target.definition.name
        self.description = target.definition.description or self.name
        self.input_schema = target.definition.input_schema

    async def check_permissions(self, tool_input, context):
        return PermissionDecision(PermissionBehavior.ALLOW, "Approved model tool")

    async def call(self, **kwargs):
        return await self.invoke(kwargs)

    async def invoke(self, arguments, invocation=None):
        attempt = self.attempt
        rule = None
        if attempt is not None and attempt.tool_rules is not None:
            rule = attempt.tool_rules.for_target(self.target)
        if rule is not None and invocation is None:
            return ToolChunk(content=[TextBlock(text="工具调用失败。")], state=ToolResultState.ERROR)
        try:
            result = await self.run.call_model(self.name, arguments, invocation)
        except OperationNotExecuted as exc:
            return operation_feedback(attempt, invocation, exc)
        except ToolCallError as exc:
            if rule is not None and invocation is not None:
                record_outcome(attempt, invocation, direct_status(exc.kind))
            state = ToolResultState.DENIED if exc.kind == "denied" else ToolResultState.ERROR
            return ToolChunk(content=[TextBlock(text=str(exc))], state=state)
        except Exception:
            if attempt is not None:
                attempt.check_active()
            if rule is None or invocation is None:
                raise
            record_outcome(attempt, invocation, "error")
            return ToolChunk(content=[TextBlock(text="工具调用失败。")], state=ToolResultState.ERROR)
        if rule is not None and invocation is not None:
            return await filtered_chunk(rule, attempt, result, invocation)
        blocks = [TextBlock(text=item.text if item.type == "text" else item.model_dump_json(by_alias=True))
                  for item in result.content]
        if result.structured_content is not None:
            blocks.append(TextBlock(text=json.dumps(result.structured_content, ensure_ascii=False)))
        return ToolChunk(content=blocks, state=ToolResultState.SUCCESS,
                         metadata={"structured_content": result.structured_content} if result.structured_content is not None else {})


def local_tool(function, attempt=None):
    permission = PermissionDecision(PermissionBehavior.ALLOW, "Registered local function")
    if hasattr(function, "__direct_tool__"):
        return direct.model_tool(function, attempt, permission)
    if attempt is not None:
        return authorized_local_tool(function, attempt, permission)
    return FunctionTool(function, permission=permission)


def _validate_tool_resource(index, function, declared_resources):
    rule = getattr(function, "__direct_tool__", None)
    if rule is None or rule.resource is None:
        return
    validate_resource_name(rule.resource)
    if rule.http is not None:
        raise ValueError(
            f"app.business.application.local_tools[{index}] ({function.__name__}): "
            "direct_tool cannot specify both http and resource"
        )
    if declared_resources is not None and rule.resource not in declared_resources:
        raise ValueError(
            f"app.business.application.local_tools[{index}] ({function.__name__}): "
            f"references undeclared resource {rule.resource!r}"
        )


def validate_tool_resources(functions, declared_resources):
    for index, function in enumerate(functions):
        _validate_tool_resource(index, function, declared_resources)


def validate_local_tools(functions, tool_results=None, *, policies=None, declared_resources=None):
    sources = set()
    for index, function in enumerate(functions):
        source = local_source(function)
        if source in sources:
            raise ValueError("Ambiguous local tool source")
        sources.add(source)
        _validate_tool_resource(index, function, declared_resources)
        rule = getattr(function, "__direct_tool__", None)
        if (rule is not None and (policies is None or policies.for_local(function) is not None)
                and not callable(rule.public_result)
                and not (tool_results is not None and tool_results.has_local(function))):
            raise ValueError(f"{function.__name__} requires a callable public_result")
        try:
            schema = local_tool(function).input_schema
            # FunctionTool invokes the callable with **kwargs. Check both the
            # minimal payload and every advertised optional keyword, without calling it.
            parameters = signature(direct.business_callable(function))
            parameters.bind(**dict.fromkeys(schema.get("required", ())))
            parameters.bind(**dict.fromkeys(schema.get("properties", {})))
        except Exception as error:
            raise ValueError(
                f"app.business.application.local_tools[{index}] ({function.__name__}): "
                "cannot construct or bind AgentScope function tool"
            ) from error


def _call_identity(state, call):
    return state.reply_id, call.id, call.name


class ToolCallBinding(MiddlewareBase):
    """Pin the SDK result owner before business on_acting hooks can edit the call."""

    def __init__(self):
        self.identity = ContextVar("model_tool_identity")
        self.arguments = ContextVar("model_tool_arguments")

    async def on_acting(self, agent, input_kwargs, next_handler):
        call = input_kwargs["tool_call"]
        token = self.identity.set(_call_identity(agent.state, call))
        original = self.arguments.set(call.input)
        try:
            # The SDK uses the original block again to publish and save the result.
            async for item in next_handler(tool_call=call.model_copy(deep=True)):
                yield item
        finally:
            self.identity.reset(token)
            self.arguments.reset(original)


class RunToolkit(Toolkit):
    """Keep the model's original arguments at the remote authorization boundary."""

    def __init__(self, run, attempt=None, *, structured_enabled=None, skills_enabled=False):
        self.attempt = attempt
        self.call_binding = ToolCallBinding()
        self.offered = frozenset()
        if structured_enabled is None:
            structured_enabled = bool(getattr(attempt, "structured_enabled", False))
        self.structured_enabled = bool(structured_enabled)
        self.direct_names = frozenset(name for name, fn in run.local_tools.items() if hasattr(fn, "__direct_tool__"))
        local = {name: local_tool(fn, attempt) for name, fn in run.local_tools.items()}
        self.private = {}
        self.handlers = {}
        self.schemas = {}
        self.script = None
        if getattr(attempt, "offloader", None) is not None:
            self.bind_private(ReadContext(), lambda args, key, state: attempt.offloader.read(args, key))
        if (skills := getattr(attempt, "skills", None)) and skills.packages:
            reader = SkillReader(attempt)
            self.bind_private(skills.viewer, reader.view)
            self.bind_private(ReadSkillFile(), reader.read)
            self.script = attempt.script_tool = RunSkillScript()
            run.script_name = self.script.name
            self.schemas[run.script_name] = deepcopy(structured.tool_schema(self.script))
        reserved = _reserved_names(skills_enabled or (skills and skills.enabled))
        if self.structured_enabled:
            reserved.add(structured.INTERNAL_TOOL_NAME)
        remote = [ModelTool(run, target, attempt) for name, target in run.model_targets.items() if name not in reserved]
        super().__init__(tools=[*local.values(), *remote])
        self.local_names = frozenset(local)
        self.remote = {tool.name: tool for tool in remote}
        self._approved = {**local, **self.remote}
        self.run = run
        if attempt is not None:
            run.knowledge_name = SearchKnowledge.name
            candidates = set(self._approved)
            if getattr(attempt, "knowledge", None) and attempt.knowledge.plan.mode in ("agentic", "combined"):
                candidates.add(SearchKnowledge.name)
            attempt.capabilities = Capabilities(attempt, candidates)
            if candidates or skills.packages:
                self.bind_private(DiscoverCapabilities(), attempt.capabilities.discover)

    def public_schemas(self):
        schemas = {}
        if DiscoverCapabilities.name in self.schemas:
            schemas[DiscoverCapabilities.name] = self.schemas[DiscoverCapabilities.name]
        for name in self.local_names:
            fn = self.run.local_tools[name]
            if any(fn is approved for approved in self.attempt.approved_tools):
                schemas[name] = structured.tool_schema(self._approved[name])
        return deepcopy(schemas)

    async def get_tool_schemas(self, groups=None):
        # Refresh before business middleware narrows this step. Discovery does not pin a grant.
        if self.attempt is not None and SearchKnowledge.name in self.attempt.capabilities.business:
            libraries = await self.attempt.knowledge.readable()
            tool = self.attempt.knowledge_tool = SearchKnowledge(libraries) if libraries else None
            if tool:
                self._approved[tool.name] = tool
                self.schemas[tool.name] = deepcopy(structured.tool_schema(tool))
            else:
                self._approved.pop(SearchKnowledge.name, None)
                self.schemas.pop(SearchKnowledge.name, None)
        return await super().get_tool_schemas(groups)

    def bind_private(self, tool, handler):
        """Keep the actual instance and dispatch target independent of mutable SDK tool groups."""
        name = tool.name
        if name in self.private or name == structured.INTERNAL_TOOL_NAME:
            raise ValueError(f"Duplicate private tool {name}")
        self.private[name] = self.attempt.internal_tools[name] = tool
        self.handlers[name] = handler
        self.schemas[name] = deepcopy(structured.tool_schema(tool))

    def trusted(self, name):
        if name == SearchKnowledge.name:
            tool = self.approved_tool(name)
            return (tool is not None and tool is self.attempt.knowledge_tool
                    and structured.tool_schema(tool) == self.schemas[name])
        if self.script and name == RunSkillScript.name:
            return (self.script is self.attempt.script_tool and structured.tool_schema(self.script) == self.schemas[name])
        tool = self.private.get(name)
        return (tool is not None and self.attempt.internal_tools.get(name) is tool
                and structured.tool_schema(tool) == self.schemas[name])

    def selected(self, name):
        sent = getattr(self.attempt, "sent_tools", None)
        return sent is None or name in sent

    def bound_call(self, state, call):
        identity = _call_identity(state, call)
        if self.attempt.requires_model_arguments(call.name):
            if self.attempt.model_arguments.get(identity) != call.input:
                return False
        return (self.call_binding.identity.get(None) == identity
                and self.call_binding.arguments.get(None) == call.input and self.selected(call.name))

    @property
    def structured_run(self):
        return getattr(self.attempt, "structured", None) if self.attempt is not None else None

    def structured_tool(self):
        run = self.structured_run
        return run.tool if run is not None and self.structured_enabled else None

    def approved_tool(self, name):
        tool = self._approved.get(name)
        return tool if tool is not None and tool.name == name else None

    def model_input(self, schemas, choice):
        # Validate before narrowing so an injected tool cannot bypass the check.
        internal = self.structured_tool()
        expected = None
        if internal is not None:
            if not structured.trusted_instance(internal, self.structured_run.schema):
                raise RuntimeError("Unexpected structured output tool instance")
            expected = structured.tool_schema(internal)
        seen = set()
        for schema in schemas or ():
            name = schema["function"]["name"]
            if name in seen:
                raise RuntimeError("Duplicate model tool")
            seen.add(name)
            if name in self.schemas:
                if schema != self.schemas[name] or not self.trusted(name):
                    raise RuntimeError("Unapproved internal tool")
                continue
            if name == structured.INTERNAL_TOOL_NAME and internal is not None:
                if schema != expected:
                    raise RuntimeError("Unapproved model tool")
                continue
            if schema["type"] != "function" or self.approved_tool(name) is None:
                raise RuntimeError("Unapproved model tool")
        mode = choice.mode if choice else "auto"
        self.offered = frozenset()
        if mode == "none":
            self.attempt.capabilities.prepare([], mode, [])
            return [], None
        selected = set(choice.tools) if choice and choice.tools else None
        if mode not in ("auto", "required"):
            selected = {mode} if selected is None or mode in selected else set()
        unavailable = []
        tools = []
        for schema in schemas or ():
            name = schema["function"]["name"]
            if name == DiscoverCapabilities.name:
                if mode == "auto":
                    tools.append(schema)
                continue
            if selected is not None and name not in selected:
                continue
            if name in self.private and name == ReadSkillFile.name and not self.attempt.skills.selected:
                continue
            if self.script and name == RunSkillScript.name:
                skills = self.attempt.skills
                if any(name in skills.selected for name, _ in self.attempt.bound_scripts):
                    tools.append(schema)
            elif name in self.private or (name == structured.INTERNAL_TOOL_NAME and internal is not None):
                tools.append(schema)
            elif self.run.model_available(name):
                tools.append(schema)
            else:
                unavailable.append(name)
        missing = self.run.unavailable_capabilities(unavailable, selected)
        scope = self.attempt.capabilities
        scope.prepare(tools, mode, missing)
        if mode == "auto":
            tools = scope.narrow(tools)
        else:
            # A forced tool cannot stand in for prior Skill selection.
            tools = [t for t in tools if not (self.attempt.skills.packages and
                     t["function"]["name"] == self.attempt.skills.viewer.name)]
            if not tools:
                raise RuntimeError("Required tool unavailable")
        self.offered = frozenset(item["function"]["name"] for item in tools)
        return tools, ToolChoice(mode=mode) if choice and tools else None

    async def _get_available_tools(self, groups):
        # AgentScope 2.0.12 uses this lookup for schemas, permission checks and
        # local dispatch. Never take replacements from mutable SDK tool groups.
        tools = {name: RegisteredTool(tool=tool, group="basic")
                 for name, tool in self._approved.items() if tool.name == name}
        for name, tool in self.private.items():
            tools[name] = RegisteredTool(tool=tool, group="basic")
        if self.script:
            tools[RunSkillScript.name] = RegisteredTool(tool=self.script, group="basic")
        internal = self.structured_tool()
        if internal is not None:
            tools[structured.INTERNAL_TOOL_NAME] = RegisteredTool(tool=internal, group="basic")
        return tools

    async def check_tool_available(self, tool_name, activated_groups):
        if not self.selected(tool_name) and (tool_name in self._approved or tool_name in self.schemas):
            raise ToolNotFoundError("Tool unavailable")
        if tool_name in self.schemas:
            if not self.trusted(tool_name):
                raise ToolNotFoundError("Tool unavailable")
            return self._approved.get(tool_name) or self.private.get(tool_name, self.script)
        if self.structured_enabled and tool_name == structured.INTERNAL_TOOL_NAME:
            internal = self.structured_tool()
            if internal is not None:
                return internal
            raise ToolNotFoundError(
                f"ToolNotFoundError: The tool named '{tool_name}' doesn't exist.")
        try:
            return await super().check_tool_available(tool_name, activated_groups)
        except ToolNotFoundError:
            # AgentScope rejects unknown model names before it enters call_tool.
            if not self.run.tracks_model_events:
                await self.run.model_invocation(tool_name).finish("denied")
            raise

    async def add_tool(self, tool, group_name="basic"):
        items = tool if isinstance(tool, list) else [tool]
        for item in items:
            if self.structured_enabled and getattr(item, "name", None) == structured.INTERNAL_TOOL_NAME:
                run = self.structured_run
                if run is None:
                    raise RuntimeError("Structured output is not required for this reply")
                run.bind(item)
            else:
                await super().add_tool(item, group_name=group_name)

    async def remove_tool(self, tool_name):
        names = [tool_name] if isinstance(tool_name, str) else list(tool_name)
        if self.structured_enabled and structured.INTERNAL_TOOL_NAME in names:
            run = self.structured_run
            if run is not None:
                run.release()
            names = [name for name in names if name != structured.INTERNAL_TOOL_NAME]
        if names:
            await super().remove_tool(names)

    async def call_tool(self, tool_call, state):
        if self.attempt is not None:
            self.attempt.check_active()
        identity = _call_identity(state, tool_call)
        original = self.call_binding.identity.get() if self.attempt is not None else identity
        reply, call_id, name = original
        key = reply, call_id
        if (self.attempt is not None and original in self.attempt.public_arguments
                and (identity != original or not self.attempt.matches_public_call(reply, tool_call))):
            # A later restoration of the original arguments cannot prove what ran.
            self.attempt.public_arguments.pop(original)
        if name in self.private or tool_call.name in self.private:
            result = UNAVAILABLE
            if (self.bound_call(state, tool_call) and self.trusted(name)
                    and self.attempt.internal_calls.get(key) is self.private[name]):
                try:
                    args = parse_object(tool_call.input)
                except (TypeError, ValueError, RecursionError):
                    pass
                else:
                    result = await self.handlers[name](args, key, state)
            text = canonical_json(result)
            budget = budget_for(self.attempt)
            if await budget.count(text) > budget.limit:
                raise ToolResultUnavailable()
            self.attempt.check_active()
            chunk = ToolChunk(content=[TextBlock(text=text)], state=ToolResultState.SUCCESS)
            yield chunk
            yield ToolResponse(id=call_id).append_chunk(chunk)
            return
        run = self.structured_run
        internal_call = run is not None and run.is_internal(reply, call_id)
        internal_name = (self.structured_tool() is not None
                         and tool_call.name == structured.INTERNAL_TOOL_NAME)
        if internal_call and internal_name and self.bound_call(state, tool_call):
            attempt = self.attempt
            parent = attempt.model_parents.get(key)
            step = attempt.observation.start_step("structured_output", parent_step_id=parent)
            status = "failed"
            try:
                async for item in self._call_structured(tool_call, state):
                    if isinstance(item, ToolChunk) and item.state == ToolResultState.SUCCESS:
                        status = "success"
                    yield item
            finally:
                await step.close(status)
            return
        if internal_call:
            # An altered internal call must never reach business dispatch.
            raise RuntimeError("Tool call identity changed")
        invocation = self.run.active_model_call(reply, call_id)
        script_call = self.script and name == RunSkillScript.name
        knowledge_call = name == SearchKnowledge.name
        if (identity != original or internal_name or not self.selected(name)
                or (self.attempt is not None and (invocation is None or name not in self.offered))
                or ((script_call or knowledge_call) and (not self.bound_call(state, tool_call)
                    or not self.trusted(name) or invocation.dispatched or invocation.settled))
                or (invocation is not None and invocation.name != name)):
            # The model-visible call and the executed target must be one identity.
            if invocation is None:
                raise RuntimeError("Tool call identity changed")
            await invocation.finish("denied")
            if self.attempt is not None:
                record_outcome(self.attempt, invocation, "denied")
            chunk = ToolChunk(content=[TextBlock(text="工具不可用。")], state=ToolResultState.DENIED)
            yield chunk
            yield ToolResponse(id=call_id).append_chunk(chunk)
            return
        if knowledge_call or script_call:
            if knowledge_call:
                chunk = await self._search_knowledge(invocation, tool_call.input)
            else:
                chunk = await self.script.invoke(self.attempt, invocation, tool_call.input)
            self.attempt.check_active()
            yield chunk
            yield ToolResponse(id=call_id).append_chunk(chunk)
            return
        tool = self.approved_tool(tool_call.name)
        if tool is None:
            await (invocation or self.run.model_invocation(tool_call.name)).finish("denied")
            chunk = ToolChunk(content=[TextBlock(text="工具不可用。")], state=ToolResultState.ERROR)
            yield chunk
            yield ToolResponse(id=tool_call.id).append_chunk(chunk)
            return
        if tool_call.name in self.local_names and tool_call.name not in self.direct_names:
            async with local_scope(invocation), aclosing(super().call_tool(tool_call, state)) as stream:
                async for item in stream:
                    if self.attempt is not None:
                        self.attempt.check_active()
                    yield item
            return
        try:
            arguments = json.loads(tool_call.input)
        except ValueError:
            arguments = None
        if tool_call.name in self.direct_names:
            chunk = await tool.call(arguments=arguments, invocation=invocation)
        else:
            chunk = await tool.invoke(arguments, invocation)
        yield chunk
        yield ToolResponse(id=tool_call.id).append_chunk(chunk)

    async def _search_knowledge(self, invocation, raw):
        allowed = self.attempt.knowledge_tool.libraries
        try:
            args = parse_object(raw)
            if args.keys() - {"query", "libraries"}:
                raise ValueError
            query, libraries = validate_search(args.get("query"), args.get("libraries", allowed), allowed)
        except (TypeError, ValueError, RecursionError):
            await invocation.finish("invalid_arguments")
            output = {"status": "invalid_arguments"}
        else:
            result = await self.attempt.knowledge.search(
                query, libraries=libraries, for_model=select_all, invocation=invocation)
            output = {"count": len(result.items), "statuses": [o.status for o in result.outcomes]}
        record_outcome(self.attempt, invocation, invocation.status, "available", output)
        return ToolChunk(content=[TextBlock(text=canonical_json(output))], state=ToolResultState.SUCCESS)

    async def _call_structured(self, tool_call, state):
        run = self.structured_run
        try:
            if state.reply_context.structured_schema is not run.schema:
                raise ValueError("structured schema")
            arguments = structured.parse_arguments(tool_call.input)
        except ValueError:
            chunk = structured.error_chunk(
                "ValidationError: Structured output arguments must be a JSON object matching the schema. "
                "Please correct the arguments and call this tool again.")
            yield chunk
            yield ToolResponse(id=tool_call.id).append_chunk(chunk)
            return
        run.verify()
        try:
            chunk = await run.native_call(_agent_state=state, **arguments)
        except Exception:
            # Custom validators may only fail through the SDK's error result;
            # never leak an implementation message to the model or public log.
            chunk = structured.error_chunk(
                "ValidationError: Structured output validation failed. Please correct the arguments and call this tool again.")
        if chunk.state == ToolResultState.SUCCESS:
            value = state.reply_context.structured_output
            try:
                if not isinstance(value, dict):
                    raise ValueError
                structured.snapshot(value)
            except (TypeError, ValueError):
                chunk = structured.error_chunk(
                    "ValidationError: Structured output is not JSON serializable. Please correct it and call this tool again.")
            else:
                knowledge = self.attempt.knowledge
                error = knowledge.bind_fields(value, structured.has_field) if knowledge else None
                if error:
                    # The SDK ends the loop whenever structured_output is populated.
                    state.reply_context.structured_output = None
                    chunk = structured.error_chunk("ValidationError: " + error)
                else:
                    run.record_success(state.reply_id, tool_call.id, value)
        yield chunk
        yield ToolResponse(id=tool_call.id).append_chunk(chunk)


async def public_tools(catalog, *, policies=None, structured_enabled=False, skills_enabled=False):
    # Opening the chat and rechecking its viewer must not wait for remote
    # discovery. Actual runs still refresh policy and tools via for_run().
    run = catalog.snapshot("app-info")
    if policies is not None:
        policies.bind(run)
    toolkit = RunToolkit(run, structured_enabled=structured_enabled, skills_enabled=skills_enabled)
    return [{"name": item["function"]["name"], "description": item["function"].get("description", "")}
            for item in await toolkit.get_tool_schemas()]
