import json
from inspect import signature

from agentscope.exception import ToolNotFoundError
from agentscope.message import TextBlock, ToolResultState
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import FunctionTool, RegisteredTool, ToolBase, ToolChoice, ToolChunk, Toolkit, ToolResponse

from ..tools.mcp_transport import ToolCallError
from . import direct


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
            result = await self.run.call_model(self.name, arguments, invocation)
        except ToolCallError as exc:
            return ToolChunk(content=[TextBlock(text=str(exc))], state=ToolResultState.ERROR)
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
    return FunctionTool(function, permission=permission)


def validate_local_tools(functions):
    for index, function in enumerate(functions):
        rule = getattr(function, "__direct_tool__", None)
        if rule is not None and not callable(rule.public_result):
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


class RunToolkit(Toolkit):
    """Keep the model's original arguments at the remote authorization boundary."""

    def __init__(self, run, attempt=None):
        self.direct_names = frozenset(name for name, fn in run.local_tools.items() if hasattr(fn, "__direct_tool__"))
        local = {name: local_tool(fn, attempt) for name, fn in run.local_tools.items()}
        remote = [ModelTool(run, target) for target in run.model_targets.values()]
        super().__init__(tools=[*local.values(), *remote])
        self.local_names = frozenset(local)
        self.remote = {tool.name: tool for tool in remote}
        self._approved = {**local, **self.remote}
        self.run = run

    def approved_tool(self, name):
        tool = self._approved.get(name)
        return tool if tool is not None and tool.name == name else None

    def model_input(self, schemas, choice):
        # Validate before narrowing so an injected tool cannot bypass the check.
        for schema in schemas or ():
            if schema["type"] != "function" or self.approved_tool(schema["function"]["name"]) is None:
                raise RuntimeError("Unapproved model tool")
        mode = choice.mode if choice else "auto"
        if mode == "none":
            return [], None, []
        selected = set(choice.tools) if choice and choice.tools else None
        if mode not in ("auto", "required"):
            selected = {mode} if selected is None or mode in selected else set()
        unavailable = []
        tools = []
        for schema in schemas or ():
            name = schema["function"]["name"]
            if selected is not None and name not in selected:
                continue
            if self.run.model_available(name):
                tools.append(schema)
            else:
                unavailable.append(name)
        if not tools and mode != "auto":
            raise RuntimeError("Required tool unavailable")
        missing = self.run.unavailable_capabilities(unavailable, selected)
        return tools, ToolChoice(mode=mode) if choice and tools else None, missing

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
        if tool_call.name in self.local_names and tool_call.name not in self.direct_names:
            if invocation is not None:
                invocation.dispatched = True
            async for item in super().call_tool(tool_call, state):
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


async def public_tools(catalog):
    run = await catalog.for_run("app-info")
    return [{"name": item["function"]["name"], "description": item["function"].get("description", "")}
            for item in await RunToolkit(run).get_tool_schemas()]
