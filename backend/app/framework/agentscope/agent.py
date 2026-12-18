from contextlib import aclosing

from agentscope.agent import Agent
from agentscope.middleware import MiddlewareBase

from .events import active_attempt
from .prompt import BasePrompt, model_messages
from .tools import RunToolkit


class RunToolBinding(MiddlewareBase):
    def __init__(self, attempt):
        self.attempt = attempt
        self.toolkit = RunToolkit(attempt.tools)

    async def list_tools(self):
        return []

    async def on_model_call(self, agent, input_kwargs, next_handler):
        tools, choice, missing = self.toolkit.model_input(input_kwargs["tools"], input_kwargs["tool_choice"])
        messages = model_messages(self.attempt, input_kwargs["messages"], tools, missing)
        return await next_handler(messages=messages, tools=tools, tool_choice=choice)


def template_agent(agent_cls: type[Agent], role: str) -> type[Agent]:
    base = BasePrompt(role)

    class TemplateAgent(agent_cls):
        def __init__(self, **kwargs):
            middlewares = kwargs["middlewares"]
            binding = next(item for item in middlewares if isinstance(item, RunToolBinding))
            middlewares.remove(binding)
            attempt = binding.attempt
            kwargs["toolkit"] = binding.toolkit
            middlewares.insert(0, base)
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
