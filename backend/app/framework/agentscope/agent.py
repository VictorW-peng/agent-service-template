from contextlib import aclosing

from agentscope.agent import Agent
from agentscope.message import TextBlock, ToolResultState
from agentscope.middleware import MiddlewareBase

from .context import window
from .context.prompt import BasePrompt, assemble_system_message
from .context.readback import knowledge_turn_tools
from .events import active_attempt
from .reasoning import without_thinking
from .results import ToolResultUnavailable, record_outcome
from .structured import INTERNAL_TOOL_NAME, KnowledgeOutput, StructuredRun
from .tools import RunToolkit


class MemoryView:
    """Give the memory hook a separate view of the in-progress reply."""

    def __init__(self, memory, attempt):
        self.memory = memory
        self.attempt = attempt

    def __getattr__(self, name):
        # Keep the original middleware's hook selection and all other SDK hooks.
        return getattr(self.memory, name)

    def _visible(self, message):
        attempt = self.attempt
        if not attempt.knowledge:
            return without_thinking(message)
        tools = []
        for block in knowledge_turn_tools(message.content):
            key = message.id, block.id
            if key in attempt.internal_calls or (attempt.structured and attempt.structured.is_internal(*key)):
                continue
            tools.append(block)
        return message.model_copy(update={"content": tools, "structured_output": None})

    async def on_model_call(self, agent, input_kwargs, next_handler):
        messages = input_kwargs["messages"]
        replies = {msg.id: msg for msg in messages
                   if msg.role == "assistant" and msg.id in self.attempt.reply_ids
                   and (self.attempt.knowledge or any(b.type == "thinking" for b in msg.content))}
        visible = [self._visible(msg) if msg.id in replies else msg for msg in messages]
        view = dict(input_kwargs, messages=visible)

        async def delegate(**kwargs):
            # Restore the SDK's original tool exchanges for the rest of the chain.
            # A memory hook can still add messages and narrow the tool selection.
            request = view | kwargs
            request["messages"] = [replies.get(msg.id, msg) for msg in request["messages"]]
            return await next_handler(**request)

        return await self.memory.on_model_call(agent=agent, input_kwargs=view, next_handler=delegate)


class RunToolBinding(MiddlewareBase):
    def __init__(self, attempt):
        self.attempt = attempt
        self.toolkit = RunToolkit(attempt.tools, attempt)

    async def list_tools(self):
        return []

    async def on_compress_context(self, agent, input_kwargs, next_handler):
        # Defer until the SDK has injected its hints and business middleware has selected tools.
        self.attempt.compression = (input_kwargs["context_config"], input_kwargs["instructions"])

    async def on_reasoning(self, agent, input_kwargs, next_handler):
        async for event in next_handler():
            yield event
        # TOOL_CALL_START binds IDs before the usage tail. Check the entire
        # pending batch after reasoning, before SDK validation or dispatch.
        await self.attempt.check_model_actions(self.attempt.tools.pending_model_calls)

    async def on_model_call(self, agent, input_kwargs, next_handler):
        self.attempt.check_budget()
        if self.attempt.knowledge:
            await self.attempt.knowledge.prequery(self.attempt.run.input)
        tools, choice = self.toolkit.model_input(input_kwargs["tools"], input_kwargs["tool_choice"])
        messages, tools, choice = await window.prepare(agent, self.attempt, input_kwargs["messages"],
                                                       tools, choice)
        skills = self.attempt.skills
        if skills.pending or skills.pending_pages:
            # Budget against all candidates, then grant only the main pages actually delivered.
            candidates = skills.selected
            delivered = {(msg.id, block.id) for msg in messages for block in msg.content
                         if block.type == "tool_result" and (msg.id, block.id) in self.attempt.offloader.pages}
            skills.sent_pages.update((key, step) for key, step in skills.pending_pages.items() if key in delivered)
            skills.pending_pages.clear()
            skills.sent_selected = skills.sent_selected.union(
                name for key, name in skills.pending.items() if key in delivered)
            skills.pending.clear()
            if skills.sent_selected != candidates:
                tools, choice = self.toolkit.model_input(tools, choice)
                messages[0] = assemble_system_message(self.attempt, input_kwargs["messages"], tools).message
        if self.attempt.knowledge:
            messages = await window.include_knowledge(agent, self.attempt, messages, tools, choice)
        self.attempt.sent_tools = frozenset(item["function"]["name"] for item in tools)
        self.attempt.business_prompt_id = messages[0].id
        try:
            return await next_handler(messages=messages, tools=tools, tool_choice=choice)
        finally:
            self.attempt.business_prompt_id = None

    async def on_reply(self, agent, input_kwargs, next_handler):
        # Bind the live token counter before any tool result reaches the SDK.
        self.attempt.agent_name = agent.name
        self.attempt.count_tokens = agent.model.count_tokens
        self.attempt.tool_result_limit = agent.context_config.tool_result_limit
        expected = self.attempt.output_schema
        supplied = input_kwargs.get("structured_schema")
        if supplied is not None and supplied is not expected:
            raise RuntimeError("Business middleware cannot replace the selected structured schema")
        if expected is not None and self.attempt.knowledge:
            expected = KnowledgeOutput[expected]
        run = self.attempt.structured
        if run is None or run.schema is not expected:
            run = StructuredRun(expected) if expected is not None else None
            self.attempt.structured = run
        kwargs = dict(input_kwargs)
        kwargs["structured_schema"] = expected
        try:
            async for event in next_handler(**kwargs):
                yield event
        finally:
            if run is not None:
                run.release()


def template_agent(agent_cls: type[Agent], role: str) -> type[Agent]:
    base = BasePrompt(role)

    class TemplateAgent(agent_cls):
        def __init__(self, **kwargs):
            middlewares = kwargs["middlewares"]
            binding = next(item for item in middlewares if isinstance(item, RunToolBinding))
            middlewares.remove(binding)
            attempt = binding.attempt
            # Pin trusted inputs before installing business middleware. Window
            # assembly and the HTTP adapter must independently match these.
            if attempt.public_instructions:
                attempt.public_base = base.text
                attempt.public_schemas = binding.toolkit.public_schemas()
            kwargs["toolkit"] = binding.toolkit
            attempt.offloader.backend = kwargs["offloader"]
            kwargs["offloader"] = attempt.offloader
            middlewares[:0] = [base, binding.toolkit.call_binding]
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

        async def _split_tool_result_for_compression(self, tool_result):
            # AgentScope 2.0.12 saves any returned tail and inserts its path in the prompt.
            # A projected result has already passed the same SDK token check. Never allow
            # an unexpected second split to turn its JSON into an incomplete object.
            kept, tail = await super()._split_tool_result_for_compression(tool_result)
            if tail is None:
                return kept, None
            attempt = active_attempt.get()
            invocation = self.toolkit.run.active_model_call(self.state.reply_id, tool_result.id)
            if (tool_result.name in self.toolkit.private or (invocation and invocation.source == "knowledge") or
                    attempt.tool_rules.for_invocation(self.toolkit.run, invocation) is not None):
                raise ToolResultUnavailable()
            # Legacy tools keep their SDK prefix. Their unseen tail is not eligible for recall.
            notice = "\n<<<TRUNCATED>>>\n[结果已截断，内容不完整。]"
            attempt.retention.notice_lengths[self.state.reply_id, tool_result.id] = len(notice)
            kept.output.append(TextBlock(text=notice))
            return kept, None

        async def _handle_error_tool_call(self, tool_call, message, state):
            # SDK preflight can include raw input in its validation message.
            if (tool_call.name == INTERNAL_TOOL_NAME
                    and self.toolkit.structured_run is not None
                    and self.toolkit.structured_run.schema is not None):
                async for event in super()._handle_error_tool_call(tool_call, message, state):
                    yield event
                return
            attempt = active_attempt.get(None)
            invocation = self.toolkit.run.active_model_call(self.state.reply_id, tool_call.id)
            rules = getattr(attempt, "tool_rules", None) if attempt is not None else None
            filtered = ((invocation is not None and invocation.source == "knowledge")
                        or (rules is not None and rules.for_invocation(self.toolkit.run, invocation) is not None))
            if tool_call.name in self.toolkit.private:
                message = '{"status":"unavailable"}'
            elif filtered or self.toolkit.approved_tool(tool_call.name) is not None:
                # SDK preflight reports unoffered tools as lookup errors.
                if not self.toolkit.selected(tool_call.name):
                    state = ToolResultState.DENIED
                status = "denied" if state == ToolResultState.DENIED else "invalid_arguments"
                if invocation is not None:
                    await invocation.finish(status)
                    if filtered:
                        record_outcome(attempt, invocation, status)
                message = "工具不可用。" if status == "denied" else "参数无效。"
            else:
                message = "ToolNotFoundError: 工具不可用。"
            async for event in super()._handle_error_tool_call(tool_call, message, state):
                yield event

        async def reply_stream(self, *args, **kwargs):
            try:
                async with aclosing(super().reply_stream(*args, **kwargs)) as stream:
                    async for event in stream:
                        yield event
            except Exception as exc:
                # Preserve the real error even after ReplyEnd, but the SDK logs
                # the full exception chain of anything escaping this generator.
                active_attempt.get().failure = exc
                raise RuntimeError("stage=reply result=failed") from None

    return TemplateAgent
