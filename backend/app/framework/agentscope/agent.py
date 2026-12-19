from contextlib import aclosing

from agentscope.agent import Agent
from agentscope.message import ToolResultState
from agentscope.middleware import MiddlewareBase

from .events import active_attempt
from .tools import RunToolkit


class RunToolBinding(MiddlewareBase):
    def __init__(self, attempt):
        self.attempt = attempt
        self.toolkit = RunToolkit(attempt.tools, attempt)

    async def list_tools(self):
        return []

    async def on_model_call(self, agent, input_kwargs, next_handler):
        # Business middleware may narrow the list but cannot add new names.
        toolkit = self.toolkit
        for schema in input_kwargs["tools"] or ():
            if schema["type"] != "function" or toolkit.approved_tool(schema["function"]["name"]) is None:
                raise RuntimeError("Unapproved model tool")
        return await next_handler(**input_kwargs)


def template_agent(agent_cls: type[Agent]) -> type[Agent]:
    class TemplateAgent(agent_cls):
        def __init__(self, **kwargs):
            middlewares = kwargs["middlewares"]
            binding = next(item for item in middlewares if isinstance(item, RunToolBinding))
            middlewares.remove(binding)
            attempt = binding.attempt
            tools = attempt.tools
            kwargs["toolkit"] = binding.toolkit
            if tools.unavailable:
                kwargs["system_prompt"] += "\nUnavailable capabilities:\n" + "\n".join(tools.unavailable)
            # Append after SDK tool discovery so list_tools cannot add capabilities.
            middlewares.extend(attempt.hooks.middlewares)
            middlewares.append(binding)
            required = tuple(middlewares)
            super().__init__(**kwargs)
            for key in ("model", "state", "offloader", "toolkit", "model_config", "react_config", "context_config"):
                if getattr(self, key, None) is not kwargs[key]:
                    raise RuntimeError(f"Business Agent replaced service {key}")
            if self.context_config.compression_tool_enabled:
                raise RuntimeError("Business Agent enabled the reserved compression tool")
            # AgentScope 2.0.12 stores middleware chains separately by hook.
            for hook in ("reply", "reasoning", "acting", "check_permission", "model_call",
                         "system_prompt", "compress_context"):
                expected = [m for m in required if m.is_implemented(f"on_{hook}")]
                actual = getattr(self, f"_{hook}_middlewares")
                if list(map(id, actual)) != list(map(id, expected)):
                    raise RuntimeError(f"Business Agent replaced service {hook} middleware")
            self._business_run = attempt.run

        async def _handle_error_tool_call(self, tool_call, message, state):
            # SDK preflight can include raw input in its validation message.
            target = self.toolkit.run.model_targets.get(tool_call.name)
            static_mcp = target is not None and target.binding.version is None
            if static_mcp or tool_call.name in self.toolkit.direct_names:
                status = "denied" if state == ToolResultState.DENIED else "invalid_arguments"
                invocation = self.toolkit.run.active_model_call(self.state.reply_id, tool_call.id)
                if invocation:
                    invocation.audit(status)
                message = "工具不可用。" if status == "denied" else "参数无效。"
            async for event in super()._handle_error_tool_call(tool_call, message, state):
                yield event

        async def reply_stream(self, *args, **kwargs):
            try:
                async with aclosing(super().reply_stream(*args, **kwargs)) as stream:
                    async for event in stream:
                        yield event
            except Exception as exc:
                # SDK keeps a completed reply when middleware fails after ReplyEnd.
                active_attempt.get().failure = exc
                raise

    return TemplateAgent
