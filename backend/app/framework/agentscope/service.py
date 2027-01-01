import asyncio
import os
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from functools import partial
from inspect import isawaitable, iscoroutinefunction, signature

from agentscope.agent import Agent
from agentscope.app import create_app
from agentscope.app._bus_ops import delete_chat_input, enqueue_chat_input
from agentscope.app.message_bus import MessageBusKeys
from agentscope.app.storage import AgentRecord, AsyncSQLAlchemyStorage, ChatModelConfig, SessionConfig
from agentscope.message import AssistantMsg, TextBlock, UserMsg
from agentscope.state import AgentState

from ..extensions import Run, RunHooks, RunResult, ThinkingContext, knowledge_plan
from ..knowledge.run import RunKnowledge
from ..config.paths import workspace_directory
from ..config.settings import TimeoutSettings, resolve_window, service_identity, valid_token_limit
from ..runtime.contracts import AcceptedRun, ExecutionState, canonical_json
from ..runtime.errors import (
    AgentStopped, HookConfigurationError, HookConflict, HookIncompatible, IncompleteModelReply,
    OutputTypeUnavailable, RequiredKnowledgeUnavailable, ThinkingPolicyError,
)
from ..prompts.sections import format_history_citations
from .direct import DirectClients, call_direct
from .agent import MemoryView, RunToolBinding, template_agent
from .generation import RESERVED, official_endpoint, run_generation
from .outline import private_sources_in_input, projection_fingerprint, public_exchange, public_role
from .reasoning import OfficialHistory, ProtocolCache, without_thinking
from .events import Attempt, RunBus, active_attempt
from .context.history_access import RebuiltState
from .context.prompt import compile_business_prompts
from .model import EnvironmentCredential, raise_model_error
from .results import bind_tool_results, call_local, compile_tool_results
from .policies import compile_policies
from .storage import SessionStorage
from .structured import delivered_text, same_json, snapshot
from .context.retention import Retention
from .context.readback import RunOffloader, knowledge_turn_tools
from .skills.catalog import joined, open_skills, recover_skills
from .skills.process import cancel_processes
from .skills.resources import read_asset
from .workspace import SessionWorkspaceManager
from .tool_access import bind_remote_access, tool_available
from .transactions import run_transaction


def validate_run_hooks(hooks, output_type):
    """Reject an incompatible, conflicting or malformed post-save binding before a model call."""
    if not isinstance(hooks, RunHooks):
        raise TypeError("app.business.application.bind must return RunHooks")
    if hooks.token_limit is not None and not valid_token_limit(hooks.token_limit):
        raise HookConfigurationError()
    if hooks.after_saved is not None and hooks.after_result is not None:
        raise HookConflict()
    if output_type is not None and hooks.after_saved is not None:
        raise HookIncompatible()
    for callback in (hooks.after_saved, hooks.after_result, hooks.audit_fields):
        if callback is None:
            continue
        if not callable(callback):
            raise HookConfigurationError()
        try:
            signature(callback).bind(object())
        except (TypeError, ValueError):
            raise HookConfigurationError() from None
    if hooks.audit_fields is not None and (
            iscoroutinefunction(hooks.audit_fields) or iscoroutinefunction(hooks.audit_fields.__call__)):
        raise HookConfigurationError()
    if hooks.after_result is not None and not iscoroutinefunction(hooks.after_result):
        raise HookConfigurationError()


def verified_structured(record, session_id, attempt):
    """Confirm that the saved last reply carries the one receipted object of this run."""
    state = record.state
    reply_id = attempt.reply_ids[-1]
    if state.session_id != session_id:
        raise IncompleteModelReply("Stored session state does not belong to this session")
    context = state.reply_context
    if context.reply_id != reply_id:
        raise IncompleteModelReply("Stored structured result belongs to another reply")
    value = context.structured_output
    if not isinstance(value, dict):
        raise IncompleteModelReply("Model did not produce a validated structured result")
    if attempt.structured is None:
        raise IncompleteModelReply("Model did not produce a validated structured result")
    candidate = attempt.structured.candidate(reply_id)
    if not same_json(value, candidate):
        raise IncompleteModelReply("Stored structured result does not match the validated receipt")
    try:
        return snapshot(value)
    except (TypeError, ValueError):
        raise IncompleteModelReply("Structured result cannot be saved") from None


def history_answer(run_id, answer, citations):
    return format_history_citations(run_id, answer, citations)


def delivered_state(state, reply_ids, answer):
    """Keep ordinary tool receipts but never restore an unverified SDK draft."""
    state = state.model_copy(deep=True)
    if state.reply_id != reply_ids[-1]:
        raise IncompleteModelReply("Stored answer belongs to another reply")
    found = False
    for message in state.context:
        if message.role == "assistant" and message.id in reply_ids:
            message.content = knowledge_turn_tools(message.content)
            if message.id == state.reply_id:
                found = True
                if answer:
                    message.content.append(TextBlock(text=answer))
    if not found:
        raise IncompleteModelReply("Stored answer is missing")
    return state


class AgentService(SessionStorage):
    def __init__(self, storage, bus, catalog, workspace, engine, transaction, timeouts, generation=None,
                 debug_model_requests=False, output_types=None, tool_results=None, skills_dir=None,
                 knowledge=None, prompts=None, resources=None, execution_policy=None, thinking_field=None):
        self.knowledge = knowledge
        self.prompts = prompts
        self.resources = resources
        self.execution_policy = execution_policy
        self.debug_requests = debug_model_requests
        self.generation = generation or {}
        self.thinking_field = thinking_field
        self.official = official_endpoint(os.getenv("OPENAI_BASE_URL"))
        self.protocol_cache = ProtocolCache()
        self.reviewed_dispatch = None
        self.timeouts = timeouts
        self.engine = engine
        self.transaction = transaction
        self.storage, self.bus, self.catalog, self.workspace = storage, bus, catalog, workspace
        self.user, self.agent_id = service_identity()
        self.skills_dir = skills_dir
        self.skill_workspace = workspace_directory() / ".skill-runs"
        self.credential_id = self.agent_id + "-environment"
        self.active = {}
        self.output_types = output_types if output_types is not None else {}
        self.tool_results = tool_results

    def forget_protocol(self, **scope):
        self.protocol_cache.invalidate(**scope)

    @staticmethod
    def can_restore(base):
        # Only the adapter knows whether older derived material can be trusted.
        if not isinstance(base, dict):
            return False
        sdk = base.get("sdk", base)
        if not isinstance(sdk, dict):
            return False
        return base.get("reasoning_filtered") is True or not (
            sdk.get("summary") or base.get("hidden_summaries") or base.get("refs")
        )

    def can_reuse(self, source):
        if source.kind == "object":
            policy = self.business.context
            return policy is not None and source.source == (policy.schema.__name__,)
        if source.kind == "tool":
            if source.source[0] == "skill":
                # The run-local package is checked by Retention after the snapshot opens.
                return self.skills_dir is not None
            return tool_available(self.catalog, source)
        # Business prequeries have no catalog. Their named operations must
        # still pass the application policy's explicit reuse check.
        return source.kind == "data"

    def rebuild(self, session_id, turns):
        state = AgentState(session_id=session_id)
        for turn in turns:
            text = history_answer(turn.run_id, turn.answer, turn.citations)
            if turn.structured_output is not None:
                text += delivered_text(turn.structured_output)
            state.context.extend([UserMsg("user", turn.question), AssistantMsg(self.business.agent.name, text)])
        return RebuiltState(state.model_dump(mode="json"))

    async def middlewares(self, user_id, agent_id, session_id):
        attempt = self.bus.bindings[MessageBusKeys.session_events(session_id)]
        if ((user_id, agent_id, session_id) != (self.user, self.agent_id, attempt.run.session_id)
                or self.active.get(attempt.run_id) != (session_id, attempt)
                or not attempt.started.done() or not attempt.queue_id):
            raise RuntimeError("Unexpected SDK input binding")
        active_attempt.set(attempt)
        if attempt.tool_rules is None:
            try:
                attempt.tool_rules = bind_tool_results(self.tool_results, attempt.tools, attempt.policies)
                attempt.hooks = self.business.bind(attempt.run) if self.business.bind is not None else RunHooks()
                validate_run_hooks(attempt.hooks, attempt.run.output_type)
                if self.business.bind is not None:
                    dispatch = self.reviewed_dispatch
                    attempt.public_instructions &= bool(
                        dispatch and dispatch.accepts(attempt.hooks.middlewares)
                        and attempt.hooks == RunHooks(middlewares=attempt.hooks.middlewares)
                    )
                if self.knowledge is not None:
                    try:
                        plan = knowledge_plan(self.knowledge.config, self.business.knowledge, attempt.hooks.knowledge)
                    except ValueError:
                        raise HookConfigurationError() from None
                    if plan:
                        attempt.knowledge = RunKnowledge(
                            self.knowledge, attempt.access, plan, invocation=attempt.tools.invocation,
                            emit=attempt.sink, check_budget=attempt.check_knowledge_action,
                        )
                if self.business.memory is not None:
                    memory = self.business.memory(attempt.access.owner)
                    memory = MemoryView(memory, attempt)
                    attempt.hooks = replace(attempt.hooks, middlewares=(memory, *attempt.hooks.middlewares))
                if attempt.hooks.token_limit is not None:
                    if attempt.observation is None:
                        raise HookConfigurationError()
                    attempt.observation.configure(attempt.hooks.token_limit)
            except Exception as exc:
                # The SDK's chat_input_failed notice must not hide this binding error.
                if attempt.failure is None:
                    attempt.failure = exc
                raise RuntimeError("stage=bind result=failed") from None
        return [RunToolBinding(attempt)]

    async def initialize(self, business, window):
        self.business = business
        if self.prompts is None:
            self.prompts = compile_business_prompts(business)
        await recover_skills(self.skill_workspace, self.agent_id)
        await self.storage.upsert_credential(self.user, EnvironmentCredential(id=self.credential_id))
        data = business.agent.model_copy(deep=True, update={"id": self.agent_id})
        data.system_prompt = self.prompts.preview().text
        config = data.chat_config.context_config
        if self.prompts.compression is not None:
            config.compression_prompt = self.prompts.compression
        self.window = window or resolve_window(os.environ, self.generation, config)
        config.trigger_ratio = float(self.window.trigger_ratio)
        config.compression_tool_enabled = False
        config.compression_fallback_to_truncation = False
        await self.storage.upsert_agent(self.user, AgentRecord(id=self.agent_id, user_id=self.user, data=data))

    async def execute(self, session_id, run_id, input, input_message_id, base_state, emit, stop_requested=None,
                      *, accepted=None, expires_at=None):
        if accepted is None:
            accepted = AcceptedRun(run_id, None, None)
        if accepted.access is not None:
            accepted.access.check_active()
        # Resolve the address once per run, keeping the protocol validated at startup.
        endpoint = os.environ["OPENAI_BASE_URL"]
        if official_endpoint(endpoint) != self.official:
            raise ThinkingPolicyError()
        context = ThinkingContext(run_id=run_id, session_id=session_id, original_run_id=accepted.original_run_id,
                                  retry_of_run_id=accepted.retry_of_run_id, context=deepcopy(accepted.context),
                                  output_type=accepted.output_type)
        generation, enabled = run_generation(self.generation, self.thinking_field, self.official,
                                             self.business.resolve_thinking, context, accepted.observation)
        attempt = Attempt(run_id, input_message_id, emit, timeouts=self.timeouts, expires_at=expires_at,
                          generation=generation,
                          debug_requests=self.debug_requests,
                          observation=accepted.observation, operations=accepted.operations,
                          resources=self.resources, execution_policy=self.execution_policy)
        business = self.business
        # Bind one immutable snapshot to this run. Later file or manifest changes
        # cannot alter this run's base prompt; the next run reads a fresh candidate.
        attempt.prompt_snapshot, attempt.prompt_result = self.prompts.build_for_run(run_id)
        attempt.publish_progress = accepted.publish_progress
        attempt.model_endpoint = endpoint
        if self.thinking_field or self.business.resolve_thinking:
            attempt.policy_fields = {k: deepcopy(v) for k, v in generation.get("extra_body", {}).items()
                                     if k in RESERVED}
        if self.official and enabled is True and accepted.access:
            attempt.protocol = OfficialHistory(self.protocol_cache, accepted.access, session_id,
                                               endpoint, os.environ["OPENAI_MODEL"], accepted.base_branch)
        if enabled is True:
            attempt.publish_thinking = accepted.publish_thinking
        attempt.public_instructions = bool(
            public_role(business.prompts, self.prompts, attempt.prompt_snapshot)
            and business.agent_cls is Agent
            and business.memory is None and accepted.context is None
            and accepted.output_type is None and not business.generation_extensions)
        if attempt.public_instructions:
            attempt.public_base = attempt.prompt_result.text
        attempt.approved_tools = business.public_thinking_tools
        attempt.approved_versions = business.local_tool_versions
        attempt.read_delivered = accepted.read_delivered
        attempt.custom_compression = self.prompts.custom_compression if self.prompts is not None else False
        attempt.policies = self.policies
        attempt.access = accepted.access
        if attempt.access is not None:
            attempt.access.check_active()
        attempt.direct_clients = self.direct_clients
        attempt.window = self.window
        attempt.isolate_clients = self.business.access is not None
        declaration = None
        if accepted.output_type is not None:
            declaration = self.output_types.get(accepted.output_type)
            if declaration is None:
                raise OutputTypeUnavailable(accepted.output_type)
            attempt.output_schema = declaration.schema
        attempt.structured_enabled = bool(self.output_types)
        attempt.run = Run(input=input, session_id=session_id, run_id=run_id,
                          retry_of_run_id=accepted.retry_of_run_id, original_run_id=accepted.original_run_id,
                          context=accepted.context, output_type=accepted.output_type,
                          principal=accepted.access.principal if accepted.access else None,
                          _authorize_data=accepted.access.require if accepted.access else None,
                          _check_active=attempt.check_active, _transaction=partial(run_transaction, attempt, self.transaction),
                          _update_prompt=attempt.update_prompt,
                          _render_prompt=self.prompts.render_requirement if self.prompts is not None else None,
                          _get_resource=attempt.get_resource,
                          _search_knowledge=attempt.search_knowledge,
                          _read_asset=lambda name, path: read_asset(attempt, name, path),
                          _call_direct=lambda fn, args, summary: call_direct(attempt, fn, args, summary),
                          _call_local=lambda fn, args, summary: call_local(attempt, fn, args, summary),
                          _call_mcp=lambda service, name, args, summary: attempt.tools.call(
                              service, name, args, summarize=summary, emit=emit))
        key = MessageBusKeys.session_events(session_id)
        self.active[run_id] = (session_id, attempt)
        self.bus.bindings[key] = attempt
        attempt.exit_stack = AsyncExitStack()
        try:
            index = (attempt.observation.start_step("skill_index")
                     if self.skills_dir is not None and attempt.observation is not None else None)
            attempt.skills = await attempt.exit_stack.enter_async_context(
                open_skills(self.skills_dir, run_id, app_id=self.agent_id, private=self.skill_workspace,
                            validate_policy=self.policies.validate_script))
            if index is not None:
                releases = {name: package.release for name, package in attempt.skills.packages.items()}
                await index.close("success", resources={"skills": releases})
            attempt.bound_scripts = (await joined(asyncio.to_thread(attempt.policies.bind_scripts, attempt.skills))
                                     if attempt.skills.packages else {})
            attempt.script_tasks = set()
            attempt.exit_stack.push_async_callback(cancel_processes, attempt.script_tasks)
            existing = await self.session_record(session_id)
            workspace_id = await self.workspace.assign_workspace_id(user_id=self.user, agent_id=self.agent_id, session_id=session_id)
            config = SessionConfig(name=existing.config.name if existing else input[:50], workspace_id=workspace_id,
                                   chat_model_config=ChatModelConfig(type="environment_openai", model=os.environ["OPENAI_MODEL"],
                                                                    parameters={}, credential_id=self.credential_id))
            config.naming.auto = False
            attempt.tools = await self.catalog.for_run(attempt.run_id)
            attempt.policies.bind(attempt.tools)
            bind_remote_access(attempt, self.business)
            attempt.retention = Retention(attempt, accepted, self.output_types)
            attempt.offloader = RunOffloader(attempt, accepted, self.business.context is not None)
            state = await attempt.retention.restore(base_state, accepted)
            if isinstance(base_state, RebuiltState):
                attempt.rebuilt_messages = len(state.context)
            attempt.check_active()
            await self.storage.upsert_session(self.user, self.agent_id, config, state, session_id)
            if attempt.stopping or (stop_requested and stop_requested()):
                raise AgentStopped()

            async def enqueue_and_bind():
                item = await enqueue_chat_input(
                    self.bus, self.user, session_id, self.agent_id, UserMsg("user", input, id=input_message_id)
                )
                if attempt.queue_id not in (None, item["id"]):
                    raise RuntimeError("Unexpected SDK queue receipt")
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
                msg = await self.reply(session_id, reply)
                if msg is None:
                    raise RuntimeError("SDK reply is missing")
                if msg.finished_reason == "interrupted":
                    raise AgentStopped()
                if msg.finished_reason == "exceed_max_iters" and attempt.output_schema is not None:
                    # SDK may exit with no final object instead of requesting a correction.
                    attempt.check_budget()
                    if attempt.knowledge and (gaps := attempt.knowledge.required_gaps()):
                        raise RequiredKnowledgeUnavailable(gaps)
                if msg.finished_reason != "completed":
                    raise RuntimeError("Model reply did not complete")
                reply_start = final_start = len(texts)
                for block in msg.content:
                    if block.type == "tool_result":
                        # Keep prose accompanying a valid report, never a rejected draft.
                        if not (attempt.structured and attempt.structured.validated(reply, block.id)):
                            final_start = len(texts)
                    elif block.type == "text":
                        texts.append(block.text)
            answer = "".join(texts)
            record = await self.session_record(session_id)
            if record is None or record.state.session_id != session_id:
                raise IncompleteModelReply("Unexpected SDK state")
            structured_value = None
            if attempt.output_schema is not None:
                structured_value = verified_structured(record, session_id, attempt)
            elif not any(text.strip() for text in texts[final_start:]):
                raise IncompleteModelReply("Model returned no answer")
            saved_state = record.state
            citations = ()
            delivery = None
            if attempt.knowledge:
                await attempt.access.recheck()
                if structured_value is not None:
                    structured_value = structured_value["result"]
                reply = attempt.reply_ids[-1]
                answer, pending = attempt.knowledge.finalize_text(
                    reply, final_start - reply_start, texts[reply_start:])
                if pending:
                    await emit("answer.delta", dict(reply_id=reply, block_index=len(attempt.text_indices[reply]),
                                                    text=pending))
                citations = attempt.knowledge.citations()
                delivery = attempt.knowledge.delivery(answer, citations)
                history = history_answer(run_id, answer, delivery["citations"])
                saved_state = delivered_state(saved_state, attempt.reply_ids, history)
                saved_state.reply_context.structured_output = structured_value
            state = attempt.retention.save(saved_state, declaration, structured_value)
            if attempt.private_reply:
                # A missing proof on a new private response must not fall back
                # to the legacy delivered-text comparison on a later turn.
                for entry in state["history"]:
                    if entry["id"] == saved_state.reply_id:
                        entry["native_withheld"] = True
            if (attempt.public_instructions and not attempt.knowledge and attempt.access is not None
                    and not attempt.private_reply and not private_sources_in_input(attempt)
                    and not attempt.data_json and not attempt.requirements):
                history = {item["id"]: item for item in state["history"]}
                for message in saved_state.context:
                    if message.id not in (attempt.input_id, saved_state.reply_id) or message.id not in history:
                        continue
                    public = input if message.id == attempt.input_id else answer
                    if ("".join(b.text for b in message.content if b.type == "text") == public
                            and public_exchange(attempt, message)):
                        history[message.id]["native_projection_v1"] = projection_fingerprint(attempt, without_thinking(message))
            receipts = tuple(attempt.script_receipts[key] for key in attempt.call_ids if key in attempt.script_receipts)
            callback = None
            argument = None
            if attempt.output_schema is not None:
                if attempt.stopping or (stop_requested and stop_requested()):
                    raise AgentStopped()
                # Internal save signal: RunOutput seals the committed text, then stages
                # this object. It never becomes a stored or streamed event.
                await emit("reply.saved", {"reply_id": attempt.reply_ids[-1], "value": structured_value})
                attempt.check_active()
                if attempt.hooks.after_result is not None:
                    callback = attempt.hooks.after_result
                    argument = RunResult(output_type=attempt.run.output_type, answer=answer,
                                         structured_output=structured_value, script_receipts=receipts,
                                         citations=citations)
            else:
                if attempt.hooks.after_result is not None:
                    callback = attempt.hooks.after_result
                    argument = RunResult(answer=answer, script_receipts=receipts, citations=citations)
                elif attempt.hooks.after_saved is not None:
                    callback = attempt.hooks.after_saved
                    argument = answer
                if callback is not None:
                    # The hook can outlive the reply. Its caller must be able to read the saved answer.
                    await emit("reply.saved", {})
            if callback is not None:
                async def after_saved():
                    if attempt.stopping or (stop_requested and stop_requested()):
                        raise AgentStopped()
                    attempt.check_active()
                    pending = callback(argument)
                    if not isawaitable(pending):
                        raise HookConfigurationError()
                    attempt.delivering = True
                    try:
                        await pending
                    finally:
                        attempt.delivering = False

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
            publish = (attempt.protocol.publication(state, saved_state.reply_id, run_id)
                       if attempt.protocol and not attempt.private_reply else None)
            return ExecutionState(state, attempt.offloader.fragments, delivery, on_committed=publish)
        finally:
            if attempt.protocol:
                attempt.protocol.pending.clear()
            attempt.closed = True
            attempt.model_arguments.clear()
            attempt.knowledge = None
            try:
                await attempt.exit_stack.aclose()
            finally:
                try:
                    if attempt.tools is not None:
                        await attempt.tools.finish_model_calls()
                finally:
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
                             generation=None, debug_model_requests=False, output_types=None, thinking_field=None,
                             tool_results=None, window=None, skills_dir=None, knowledge=None,
                             policies=None, prompts=None, resources=None, execution_policy=None):
    storage = AsyncSQLAlchemyStorage(database_url, engine=engine, create_tables=False, auto_migrate=False)
    bus = RunBus()
    workspace = SessionWorkspaceManager(workspace_directory(), *service_identity())
    if tool_results is None:
        tool_results = compile_tool_results(business)
    if prompts is None:
        prompts = compile_business_prompts(business)
    service = AgentService(storage, bus, catalog, workspace, engine, transaction, timeouts or TimeoutSettings(),
                           generation, debug_model_requests, output_types=output_types, thinking_field=thinking_field,
                           tool_results=tool_results, skills_dir=skills_dir, knowledge=knowledge, prompts=prompts,
                           resources=resources, execution_policy=execution_policy)
    service.policies = policies if policies is not None else compile_policies(business)
    service.policies.install(catalog)
    app = create_app(storage, bus, workspace, enable_scheduler=False, enable_channel_worker=False,
                     enable_index_worker=False, tool_offload_timeout_secs=None,
                     extra_credentials=[EnvironmentCredential], extra_agent_middlewares=service.middlewares,
                     custom_agent_cls=template_agent(business.agent_cls, prompts.preview().text))
    async with AsyncExitStack() as stack, app.router.lifespan_context(app):
        service.direct_clients = DirectClients(stack)
        service.session_service = app.state.session_service
        await service.initialize(business, window)
        yield service
