import asyncio
import os
from contextlib import aclosing, asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from agentscope.agent import Agent
from agentscope.app import create_app
from agentscope.app._bus_ops import delete_chat_input, enqueue_chat_input
from agentscope.app.message_bus import InMemoryMessageBus, MessageBusKeys
from agentscope.app.storage import (AgentRecord, AsyncSQLAlchemyStorage,
                                   ChatModelConfig, SessionConfig)
from agentscope.app.workspace_manager import LocalWorkspaceManager
from agentscope.app.storage._sql._tables import MessageRow
from sqlalchemy import select
from agentscope.credential import CredentialBase, OpenAICredential
from agentscope.message import UserMsg
from agentscope.middleware import MiddlewareBase
from agentscope.model import OpenAIChatModel
from agentscope.state import AgentState
from agentscope.workspace._utils import DEFAULT_SESSIONS_DIR

from .extensions import Run, RunHooks
from .settings import PROJECT
from .store import PURGE_BATCH_SIZE


@dataclass(frozen=True)
class AcceptedRun:
    original_run_id: str
    retry_of_run_id: str | None
    context: object | None


class AgentStopped(Exception):
    pass


class IncompleteModelReply(RuntimeError):
    pass


async def completed_chunks(stream, attempt):
    finish_reason = None
    calls = {}
    async for chunk in stream:
        if chunk.choices:
            choice = chunk.choices[0]
            if choice.finish_reason is not None:
                finish_reason = choice.finish_reason
            # AgentScope merges deltas by ID even within a single chunk.
            # OpenAI's index identifies the call until this response ends.
            for call in getattr(choice.delta, "tool_calls", None) or []:
                index = call.index
                name = getattr(call.function, "name", None)
                if type(index) is not int or index < 0:
                    raise IncompleteModelReply("Invalid tool call index")
                if index not in calls:
                    if not call.id or not name:
                        raise IncompleteModelReply("Missing tool call identity")
                    sdk_id = attempt.tools.sdk_call_id(attempt.reply_ids[-1], call.id)
                    calls[index] = call.id, name, sdk_id
                original, tool_name, sdk_id = calls[index]
                if (call.id and call.id != original) or (name and name != tool_name):
                    raise IncompleteModelReply("Inconsistent tool call identity")
                call.id = sdk_id
        yield chunk
    if finish_reason not in {"stop", "tool_calls"}:
        raise IncompleteModelReply("Chat completion did not finish normally")


_active_attempt = ContextVar("agent_service_attempt")


class EnvironmentModel(OpenAIChatModel):
    def __init__(self, *, credential, model, parameters):
        super().__init__(
            credential=OpenAICredential(api_key=os.environ["OPENAI_API_KEY"],
                                        base_url=os.environ["OPENAI_BASE_URL"]),
            model=model, parameters=parameters, stream=True, max_retries=0,
            client_kwargs={"timeout": 60.0, "max_retries": 0},
        )
        self.attempt = _active_attempt.get()
        self.attempt.clients.append(self.client)

    async def _call_api(self, *args, **kwargs):
        try:
            return await super()._call_api(*args, **kwargs)
        except Exception as exc:
            self.attempt.failure = exc
            raise

    async def _parse_stream_response(self, start_datetime, response):
        @asynccontextmanager
        async def checked_response():
            async with response as stream:
                yield completed_chunks(stream, self.attempt)

        try:
            async for delta in super()._parse_stream_response(start_datetime, checked_response()):
                yield delta
        except Exception as exc:
            self.attempt.failure = exc
            raise


class EnvironmentCredential(CredentialBase):
    type: Literal["environment_openai"] = "environment_openai"

    @classmethod
    def get_chat_model_class(cls):
        return EnvironmentModel


class RunToolBinding(MiddlewareBase):
    def __init__(self, attempt):
        self.attempt = attempt

    async def list_tools(self):
        return []

    async def on_model_call(self, agent, input_kwargs, next_handler):
        # Business middleware may narrow the list but cannot add new names.
        toolkit = self.attempt.tools.toolkit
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
            kwargs["toolkit"] = tools.toolkit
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

        async def reply_stream(self, *args, **kwargs):
            try:
                async with aclosing(super().reply_stream(*args, **kwargs)) as stream:
                    async for event in stream:
                        yield event
            except Exception as exc:
                # SDK keeps a completed reply when middleware fails after ReplyEnd.
                _active_attempt.get().failure = exc
                raise

    return TemplateAgent


class RunBus(InMemoryMessageBus):
    def __init__(self):
        super().__init__()
        self.bindings = {}

    async def publish(self, key, payload):
        binding = self.bindings.get(key)
        if binding and "_entry_id" in payload:
            await binding.event(payload)
        await super().publish(key, payload)


class Attempt:
    def __init__(self, run_id, input_id, emit):
        self.run_id = run_id
        self.input_id = input_id
        self.queue_id = None
        self.sink = emit
        self.started = asyncio.get_running_loop().create_future()
        self.task = None
        self.stopping = False
        self.reply_ids = []
        self.seen = set()
        self.clients = []
        self.text_indices = {}
        self.tools = None
        self.failure = None
        self.closed = False

    def check_active(self):
        if self.closed or self.stopping:
            raise RuntimeError("Run is no longer active")

    async def event(self, event):
        entry = event["_entry_id"]
        if entry in self.seen:
            return
        async def emit(kind, payload):
            # A start also binds the queue item. Identify both durable operations.
            await self.sink(kind, {**payload, "_entry_id": f"{entry}/{kind}"})

        kind = event["type"]
        reply = event.get("reply_id")
        payload = {"reply_id": reply}
        value = event.get("value", {})
        name = event.get("name")
        if kind == "CUSTOM" and name in ("chat_input_started", "chat_input_failed", "chat_input_cancelled"):
            if self.input_id not in value["message_ids"] and (
                self.queue_id is None or value.get("queue_item_id") != self.queue_id
            ):
                return
            if name == "chat_input_started":
                self.task = asyncio.current_task()
                self.started.set_result(self.task)
                await emit("queue.bound", {"queue_item_id": value["queue_item_id"]})
                await emit("run.started", {})
                if self.stopping:
                    self.task.cancel()
            else:
                self.failure = AgentStopped() if name == "chat_input_cancelled" else RuntimeError("SDK input failed")
                if not self.started.done():
                    self.started.set_exception(self.failure)
        elif kind == "REPLY_START":
            self.reply_ids.append(reply)
            self.text_indices[reply] = {}
            await emit("reply.bound", payload)
        elif kind == "TEXT_BLOCK_START":
            indices = self.text_indices[reply]
            indices[event["block_id"]] = len(indices)
        elif kind == "TEXT_BLOCK_DELTA":
            await emit("answer.delta", {**payload, "block_index": self.text_indices[reply][event["block_id"]],
                                             "text": event["delta"]})
        elif kind == "TOOL_CALL_START" or kind.startswith("TOOL_RESULT_"):
            call = event["tool_call_id"]
            invocation = self.tools.model_event(event)
            payload.update(tool_call_id=call, name=invocation.name, initiator="model",
                           source=invocation.source, invocation_id=invocation.invocation_id)
            if kind == "TOOL_RESULT_START":
                await emit("tool.started", payload)
            elif kind == "TOOL_RESULT_TEXT_DELTA":
                await emit("tool.output", {**payload, "output": event["delta"]})
            elif kind == "TOOL_RESULT_END":
                if "structured_content" in event["metadata"]:
                    payload["output"] = event["metadata"]["structured_content"]
                await emit("tool.finished", {**payload, "status": event["state"]})
        self.seen.add(entry)


class AgentService:
    def __init__(self, storage, bus, catalog, workspace, engine):
        self.engine = engine
        self.storage, self.bus, self.catalog, self.workspace = storage, bus, catalog, workspace
        self.user = os.getenv("AGENT_PRINCIPAL_ID") or PROJECT["name"]
        # SDK SQL uses globally unique record IDs even though reads are owner-scoped.
        agent_name = os.getenv("AGENT_ID") or PROJECT["name"]
        self.agent_id = uuid5(NAMESPACE_URL, f"template:{len(self.user)}:{self.user}:{agent_name}").hex
        self.credential_id = self.agent_id + "-environment"
        self.active = {}

    async def middlewares(self, user_id, agent_id, session_id):
        attempt = self.bus.bindings[MessageBusKeys.session_events(session_id)]
        _active_attempt.set(attempt)
        if attempt.tools is None:
            attempt.tools = await self.catalog.for_run(attempt.run_id)
            attempt.hooks = self.business.bind(attempt.run) if self.business.bind is not None else RunHooks()
            if not isinstance(attempt.hooks, RunHooks):
                raise TypeError("app.business.application.bind must return RunHooks")
        return [RunToolBinding(attempt)]

    async def initialize(self, business):
        self.business = business
        await self.storage.upsert_credential(self.user, EnvironmentCredential(id=self.credential_id))
        data = business.agent.model_copy(deep=True, update={"id": self.agent_id})
        data.chat_config.context_config.compression_tool_enabled = False
        await self.storage.upsert_agent(self.user, AgentRecord(id=self.agent_id, user_id=self.user, data=data))

    async def title(self, sid):
        record = await self.storage.get_session(self.user, self.agent_id, sid)
        return record.config.name if record else None

    async def delete_session(self, sid):
        record = await self.storage.get_session(self.user, self.agent_id, sid)
        workspace = await self.workspace.get_workspace(
            self.user, self.agent_id, sid, record.config.workspace_id if record else None
        )
        await workspace.purge_session(agent_id=self.agent_id, session_id=sid)
        # SDK purge logs file-removal errors. Keep the template tombstone until
        # we can confirm the local session directory has actually disappeared.
        try:
            (Path(workspace.workdir) / DEFAULT_SESSIONS_DIR / sid).lstat()
        except FileNotFoundError:
            pass
        else:
            raise OSError("Session workspace cleanup incomplete")
        if record is not None:
            await self._trim_message_batches(sid)
        await self.session_service.delete_session(self.user, self.agent_id, sid)

    async def _trim_message_batches(self, sid):
        # SDK 2.0.12 deletes the entire session in one transaction. Leave it one batch.
        messages = MessageRow.__table__
        owned = messages.c.session_id == sid
        batch = (select(messages.c.msg_id).where(owned).order_by(messages.c.msg_id)
                 .offset(PURGE_BATCH_SIZE).limit(PURGE_BATCH_SIZE))
        while True:
            async with self.engine.begin() as conn:
                result = await conn.execute(messages.delete().where(owned, messages.c.msg_id.in_(batch)))
            if result.rowcount < PURGE_BATCH_SIZE:
                return

    async def read_replies(self, sid, reply_ids):
        blocks = []
        for reply in reply_ids:
            message = await self.storage.get_message(self.user, sid, reply)
            if message is None:
                continue
            text_index = 0
            for block in message.content:
                if block.type == "text":
                    blocks.append(dict(type="text", reply_id=reply, block_index=text_index, text=block.text))
                    text_index += 1
                elif block.type == "tool_result":
                    output = block.output
                    if isinstance(output, list):
                        output = "".join(b.text for b in output if b.type == "text")
                    blocks.append(dict(type="tool", reply_id=reply, tool_call_id=block.id, name=block.name,
                                       output=block.metadata.get("structured_content", output), status=block.state))
        return blocks

    async def execute(self, session_id, run_id, input, input_message_id, base_state, emit, stop_requested=None,
                      *, accepted=None):
        if accepted is None:
            accepted = AcceptedRun(run_id, None, None)
        attempt = Attempt(run_id, input_message_id, emit)
        attempt.run = Run(input=input, session_id=session_id, run_id=run_id,
                          retry_of_run_id=accepted.retry_of_run_id, original_run_id=accepted.original_run_id,
                          context=accepted.context, _check_active=attempt.check_active, _engine=self.engine,
                          _call_mcp=lambda service, name, args, summary: attempt.tools.call(
                              service, name, args, summarize=summary, emit=emit))
        key = MessageBusKeys.session_events(session_id)
        self.active[run_id] = (session_id, attempt)
        self.bus.bindings[key] = attempt
        try:
            existing = await self.storage.get_session(self.user, self.agent_id, session_id)
            workspace_id = await self.workspace.assign_workspace_id(user_id=self.user, agent_id=self.agent_id, session_id=session_id)
            config = SessionConfig(name=existing.config.name if existing else input[:50], workspace_id=workspace_id,
                                   chat_model_config=ChatModelConfig(type="environment_openai", model=os.environ["OPENAI_MODEL"],
                                                                    parameters={}, credential_id=self.credential_id))
            config.naming.auto = False
            state = AgentState.model_validate(base_state) if base_state is not None else AgentState()
            await self.storage.upsert_session(self.user, self.agent_id, config, state, session_id)
            if attempt.stopping or (stop_requested and stop_requested()):
                raise AgentStopped()

            async def enqueue_and_bind():
                item = await enqueue_chat_input(
                    self.bus, self.user, session_id, self.agent_id, UserMsg("user", input, id=input_message_id)
                )
                attempt.queue_id = item["id"]
                await emit("queue.bound", {"queue_item_id": attempt.queue_id})

            enqueue = asyncio.create_task(enqueue_and_bind())
            try:
                await asyncio.shield(enqueue)
                if attempt.stopping and not attempt.started.done():
                    await self._interrupt_attempt(session_id, attempt)
                task = await asyncio.shield(attempt.started)
            except (asyncio.CancelledError, Exception):
                attempt.stopping = True
                # Enqueue may already have handed ownership to the SDK. Wait for
                # its receipt before withdrawing the queued item or joining the worker.
                await asyncio.gather(enqueue, return_exceptions=True)
                if attempt.queue_id or attempt.task:
                    if not attempt.started.done() or attempt.task:
                        await self._interrupt_attempt(session_id, attempt)
                    await asyncio.gather(attempt.started, return_exceptions=True)
                    if attempt.task:
                        await asyncio.gather(attempt.task, return_exceptions=True)
                raise
            try:
                if not await asyncio.shield(task):
                    raise RuntimeError("SDK could not confirm reply and state persistence")
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    attempt.stopping = True
                    if not task.done():
                        task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    raise
                if not attempt.stopping:
                    raise RuntimeError("Agent execution interrupted")
            if attempt.failure:
                raise attempt.failure
            if not attempt.reply_ids:
                if attempt.stopping:
                    raise AgentStopped()
                raise RuntimeError("SDK did not persist a reply")
            texts = []
            for reply in attempt.reply_ids:
                msg = await self.storage.get_message(self.user, session_id, reply)
                if msg is None:
                    raise RuntimeError("SDK reply is missing")
                if msg.finished_reason == "interrupted":
                    raise AgentStopped()
                if msg.finished_reason != "completed":
                    raise RuntimeError("Model reply did not complete")
                final_start = len(texts)
                for block in msg.content:
                    if block.type == "tool_result":
                        final_start = len(texts)
                    elif block.type == "text":
                        texts.append(block.text)
            answer = "".join(texts)
            if not any(text.strip() for text in texts[final_start:]):
                raise IncompleteModelReply("Model returned no answer")
            record = await self.storage.get_session(self.user, self.agent_id, session_id)
            state = record.state.model_dump(mode="json")
            if attempt.hooks.after_saved is not None:
                async def after_saved():
                    if attempt.stopping or (stop_requested and stop_requested()):
                        raise AgentStopped()
                    await attempt.hooks.after_saved(answer)

                # Reuse the stop target after the SDK worker has exited.
                attempt.task = asyncio.create_task(after_saved())
                try:
                    await attempt.task
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                    if attempt.stopping:
                        raise AgentStopped()
                    raise RuntimeError("Business step cancelled")
                if attempt.stopping:
                    raise AgentStopped()
            return state
        finally:
            attempt.closed = True
            self.active.pop(run_id)
            self.bus.bindings.pop(key)
            for client in attempt.clients:
                await client.close()

    async def _interrupt_attempt(self, sid, attempt):
        if attempt.task:
            if not attempt.task.done() and not attempt.task.cancelling():
                attempt.task.cancel()
        elif attempt.queue_id:
            try:
                await delete_chat_input(self.bus, self.user, sid, self.agent_id, attempt.queue_id)
            except LookupError:
                # Already claimed: chat_input_started checks stopping before generation.
                return
            if not attempt.started.done():
                attempt.started.set_exception(AgentStopped())

    async def stop(self, run_id):
        active = self.active.get(run_id)
        if active:
            sid, attempt = active
            if not attempt.stopping:
                attempt.stopping = True
                await self._interrupt_attempt(sid, attempt)


@asynccontextmanager
async def open_agent_service(engine, database_url, catalog, business):
    storage = AsyncSQLAlchemyStorage(database_url, engine=engine, create_tables=False, auto_migrate=False)
    bus = RunBus()
    workspace = LocalWorkspaceManager(os.getenv("AGENT_WORKSPACE_DIR", ".agent-workspace"))
    service = AgentService(storage, bus, catalog, workspace, engine)
    app = create_app(storage, bus, workspace, enable_scheduler=False, enable_channel_worker=False,
                     enable_index_worker=False, tool_offload_timeout_secs=None,
                     extra_credentials=[EnvironmentCredential], extra_agent_middlewares=service.middlewares,
                     custom_agent_cls=template_agent(business.agent_cls))
    async with app.router.lifespan_context(app):
        service.session_service = app.state.session_service
        await service.initialize(business)
        yield service
