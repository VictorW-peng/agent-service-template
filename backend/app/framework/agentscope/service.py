import asyncio
import os
from contextlib import AsyncExitStack, asynccontextmanager

from agentscope.app import create_app
from agentscope.app._bus_ops import delete_chat_input, enqueue_chat_input
from agentscope.app.message_bus import MessageBusKeys
from agentscope.app.storage import AgentRecord, AsyncSQLAlchemyStorage, ChatModelConfig, SessionConfig
from agentscope.app.workspace_manager import LocalWorkspaceManager
from agentscope.message import UserMsg
from agentscope.state import AgentState

from ..extensions import Run, RunHooks
from ..config.paths import workspace_directory
from ..config.settings import TimeoutSettings, service_identity
from ..runtime.contracts import AcceptedRun
from ..runtime.errors import AgentStopped, IncompleteModelReply
from .direct import DirectClients, call_direct
from .agent import RunToolBinding, template_agent
from .events import Attempt, RunBus, active_attempt
from .model import EnvironmentCredential, raise_model_error
from .results import bind_tool_results
from .storage import SessionStorage


class AgentService(SessionStorage):
    def __init__(self, storage, bus, catalog, workspace, engine, transaction, timeouts, generation=None,
                 debug_model_requests=False, output_types=None, tool_results=None):
        # Removed bindings can still have tool results in conversation history.
        self.debug_secrets = set() if debug_model_requests else None
        self.generation = generation or {}
        self.timeouts = timeouts
        self.engine = engine
        self.transaction = transaction
        self.storage, self.bus, self.catalog, self.workspace = storage, bus, catalog, workspace
        self.user, self.agent_id = service_identity()
        self.credential_id = self.agent_id + "-environment"
        self.active = {}
        self.output_types = output_types if output_types is not None else {}
        self.tool_results = tool_results

    async def middlewares(self, user_id, agent_id, session_id):
        attempt = self.bus.bindings[MessageBusKeys.session_events(session_id)]
        active_attempt.set(attempt)
        if attempt.tools is None:
            attempt.tools = await self.catalog.for_run(attempt.run_id)
            attempt.tool_rules = bind_tool_results(self.tool_results, attempt.tools)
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

    async def execute(self, session_id, run_id, input, input_message_id, base_state, emit, stop_requested=None,
                      *, accepted=None, expires_at=None):
        if accepted is None:
            accepted = AcceptedRun(run_id, None, None)
        attempt = Attempt(run_id, input_message_id, emit, timeouts=self.timeouts, expires_at=expires_at,
                          generation=self.generation, debug_secrets=self.debug_secrets)
        attempt.direct_clients = self.direct_clients
        attempt.run = Run(input=input, session_id=session_id, run_id=run_id,
                          retry_of_run_id=accepted.retry_of_run_id, original_run_id=accepted.original_run_id,
                          context=accepted.context, output_type=accepted.output_type,
                          _check_active=attempt.check_active, _transaction=self.transaction,
                          _update_prompt=attempt.update_prompt,
                          _call_direct=lambda fn, args, summary: call_direct(attempt, fn, args, summary),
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
                raise_model_error(attempt.failure)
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
                # The hook can outlive the reply. Its caller must be able to read the saved answer.
                await emit("reply.saved", {})

                async def after_saved():
                    if attempt.stopping or (stop_requested and stop_requested()):
                        raise AgentStopped()
                    attempt.check_active()
                    await attempt.hooks.after_saved(answer)

                # Reuse the stop target after the SDK worker has exited.
                attempt.task = asyncio.create_task(after_saved())
                try:
                    await asyncio.shield(attempt.task)
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        # Revoke access before the hook's cancellation handlers can run.
                        attempt.stopping = True
                        await self._interrupt_attempt(session_id, attempt)
                        await asyncio.gather(attempt.task, return_exceptions=True)
                        raise
                    if attempt.stopping:
                        raise AgentStopped()
                    raise RuntimeError("Business step cancelled")
                if attempt.stopping:
                    raise AgentStopped()
            return state
        finally:
            attempt.closed = True
            if attempt.tools is not None:
                attempt.tools.finish_model_calls()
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
async def open_agent_service(engine, database_url, catalog, business, *, transaction, timeouts=None,
                             generation=None, debug_model_requests=False, output_types=None,
                             tool_results=None):
    storage = AsyncSQLAlchemyStorage(database_url, engine=engine, create_tables=False, auto_migrate=False)
    bus = RunBus()
    workspace = LocalWorkspaceManager(str(workspace_directory()))
    service = AgentService(storage, bus, catalog, workspace, engine, transaction, timeouts or TimeoutSettings(),
                           generation, debug_model_requests, output_types=output_types,
                           tool_results=tool_results)
    app = create_app(storage, bus, workspace, enable_scheduler=False, enable_channel_worker=False,
                     enable_index_worker=False, tool_offload_timeout_secs=None,
                     extra_credentials=[EnvironmentCredential], extra_agent_middlewares=service.middlewares,
                     custom_agent_cls=template_agent(business.agent_cls, business.agent.system_prompt))
    async with AsyncExitStack() as stack, app.router.lifespan_context(app):
        service.direct_clients = DirectClients(stack)
        service.session_service = app.state.session_service
        await service.initialize(business)
        yield service
