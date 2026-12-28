import asyncio
from collections import defaultdict
from contextvars import ContextVar
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from agentscope.app.message_bus import InMemoryMessageBus

from ..integrations.errors import CapabilityNotReadyError
from ..runtime.contracts import KnowledgeResult, Outcome
from ..runtime.errors import AgentStopped, BudgetExceeded
from .discovery import SearchKnowledge
from .structured import INTERNAL_TOOL_NAME

active_attempt = ContextVar("agent_service_attempt")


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
    def __init__(self, run_id, input_id, emit, *, timeouts=None, expires_at=None, generation=None,
                 debug_secrets=None, observation=None, operations=None, resources=None,
                 execution_policy=None):
        self.operations = operations
        self.observation = observation
        self.resources = resources
        self.execution_policy = execution_policy
        self.debug_secrets = debug_secrets
        self.request_sequence = 0
        self.generation = generation or {}
        self.compression = (None, None)
        self.timeouts = timeouts
        self.expires_at = expires_at
        self.run_id = run_id
        self.input_id = input_id
        self.access = None
        self.knowledge = None
        self.knowledge_tool = None
        self.knowledge_message = None
        self.model_arguments = {}
        self.delivering = False
        self.queue_id = None
        self.sink = emit
        self.loop = asyncio.get_running_loop()
        self.started = self.loop.create_future()
        self.task = None
        self.stopping = False
        self.reply_ids = []
        self.seen = set()
        self.processing = {}
        self.clients = []
        self.text_indices = {}
        self.preview_delta = None
        self.publish_outline = None
        self.public_instructions = False
        self.approved_tools = ()
        self.public_results = {}
        self.visible_outputs = {}
        self.business_prompt_id = None
        self.completed_public_tool = False
        self.outline_call = 0
        self.outline = None
        self.thinking_indices = {}
        self.thinking_started = {}
        self.tools = None
        self.tool_rules = None
        self.tool_outcomes = {}
        self.call_ids = {}
        self.script_calls = set()
        self.script_receipts = {}
        self.internal_tools = {}
        self.internal_calls = {}
        self.sent_tools = None
        self.model_parents = {}
        self.filtered_invocations = set()
        self.count_tokens = None
        self.tool_result_limit = None
        self.agent_name = ""
        self._sdk_ids = defaultdict(set)
        self.failure = None
        self.closed = False
        self.structured = None
        self.structured_enabled = False
        self.output_schema = None
        self.rebuilt_messages = 0

        self.requirements = ""
        self.prompt_revision = 0
        self.prompt_versions = {}
        self.custom_compression = False
        self.data_json = ""

    def get_resource(self, name: str):
        if self.resources is None:
            raise CapabilityNotReadyError(name)
        return self.resources.get(name)

    async def search_knowledge(self, query, *, libraries, for_model):
        if self.knowledge is None:
            return KnowledgeResult((Outcome(None, "disabled"),), ())
        return await self.knowledge.search(query, libraries=libraries, for_model=for_model)

    def requires_model_arguments(self, name):
        return self.knowledge is not None and (
            name == SearchKnowledge.name or (self.output_schema is not None and name == INTERNAL_TOOL_NAME)
        )

    def check_knowledge_action(self):
        # Once the SDK has finished, only the business delivery hook is running.
        if self.delivering:
            self.check_active()
        else:
            self.check_budget()

    def update_prompt(self, requirements, data_json):
        if requirements is not None:
            self.requirements = requirements.strip()
            self.prompt_revision += 1
        if data_json is not None:
            self.data_json = data_json

    async def internal_result(self, kind, key, action, args, *, resources=None):
        """Record only framework-defined outcomes, never lookup arguments or page contents."""
        if self.observation is None:
            return await action(args, key)
        step = self.observation.start_step(kind, parent_step_id=self.model_parents.get(key))
        try:
            result = await action(args, key)
        except asyncio.CancelledError:
            await step.close("interrupted", resources=resources)
            raise
        except Exception:
            await step.close("failed", resources=resources)
            raise
        await step.close(result["status"], resources=resources)
        return result

    def sdk_call_id(self, reply, call):
        # AgentScope skips execution if a prior step already produced a result for this ID.
        if call in self._sdk_ids[reply]:
            call = uuid4().hex
        self._sdk_ids[reply].add(call)
        return call

    def check_budget(self):
        self.check_active()
        if self.observation is not None:
            try:
                self.observation.check_budget()
            except BudgetExceeded as exc:
                self.failure = exc
                raise

    async def check_model_actions(self, pending):
        if not pending:
            return
        try:
            self.check_budget()
        except BudgetExceeded:
            for call in pending:
                await call.finish("not_sent", reason="budget_exceeded")
            raise

    def check_active(self):
        # Synchronous business code can reach another entry point before
        # cancellation runs. Use the same clock as the owning run.
        if self.access is not None:
            self.access.check_active()
        expired = self.expires_at is not None and self.loop.time() >= self.expires_at
        if self.closed or self.stopping or expired:
            raise RuntimeError("Run is no longer active")

    async def event(self, event):
        entry = event["_entry_id"]
        if entry in self.seen:
            return
        if entry in self.processing:
            await asyncio.shield(self.processing[entry])
            return
        result = self.processing[entry] = asyncio.get_running_loop().create_future()
        try:
            await self._receive(event, entry)
        except asyncio.CancelledError:
            # A large delta may already have been partially accepted. Never restart it.
            result.cancel()
            raise
        except Exception as exc:
            result.set_exception(exc)
            result.exception()  # also observed here when there are no other publishers
            raise
        else:
            self.seen.add(entry)
            del self.processing[entry]
            result.set_result(None)

    async def finish_thinking(self, reply, key, finished, *, emit=None):
        started = self.thinking_started[reply].pop(key)
        if key in self.thinking_indices[reply]:
            payload = dict(reply_id=reply, block_index=self.thinking_indices[reply][key])
            if duration := thinking_duration_ms(started, finished):
                payload["duration_ms"] = duration
            await (emit or self.sink)("thinking.finished", payload)

    async def _receive(self, event, entry):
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
                if value["message_ids"] != [self.input_id] or self.queue_id not in (None, value["queue_item_id"]):
                    self.failure = RuntimeError("Unexpected SDK input claim")
                    if not self.started.done():
                        self.started.set_exception(self.failure)
                    raise self.failure
                self.queue_id = value["queue_item_id"]
                self.task = asyncio.current_task()
                self.started.set_result(self.task)
                await emit("queue.bound", {"queue_item_id": value["queue_item_id"]})
                await emit("run.started", {})
                if self.stopping:
                    self.task.cancel()
            else:
                if self.failure is None:
                    self.failure = AgentStopped() if name == "chat_input_cancelled" else RuntimeError("SDK input failed")
                if not self.started.done():
                    self.started.set_exception(self.failure)
        elif kind == "REPLY_START":
            if reply in self.text_indices:
                return
            self.reply_ids.append(reply)
            self.text_indices[reply] = {}
            self.thinking_indices[reply] = {}
            self.thinking_started[reply] = {}
            await emit("reply.bound", payload)
        elif kind.startswith("THINKING_BLOCK_") and reply in self.thinking_started:
            key = event.get("block_id")
            starts = self.thinking_started[reply]
            indices = self.thinking_indices[reply]
            if key is None or key == "":
                return
            if kind == "THINKING_BLOCK_START":
                if key not in indices:
                    starts.setdefault(key, event.get("created_at"))
            elif key in starts and kind == "THINKING_BLOCK_DELTA":
                # The public event contains identity only. A separate bound stream can
                # consume a matching wire delta once, never the accumulated SDK block.
                if key not in indices and isinstance(event.get("delta"), str) and event["delta"]:
                    outline = self.outline
                    if outline and not outline.closed and reply == outline.reply:
                        if outline.block is None:
                            outline.block = key
                            outline.index = len(indices)
                        else:
                            await outline.close()
                    indices[key] = len(indices)
                    await emit("thinking.started", {**payload, "block_index": indices[key]})
                    if self.completed_public_tool and self.publish_outline and not outline:
                        await self.access.recheck()
                        await self.publish_outline(reply, indices[key], "工具已执行完成，正在整理结果。\n")
                    self.completed_public_tool = False
                current = self.outline
                if (self.preview_delta and current and not current.closed and current.wire_delta
                        and self.access is not None and not self.access.restricted
                        and (reply, key) == (current.reply, current.block)
                        and event.get("delta") == current.wire_delta):
                    self.preview_delta(reply, indices[key], current.wire_delta)
                    current.wire_delta = None
            elif key in starts and kind == "THINKING_BLOCK_END":
                outline = self.outline
                if outline and not outline.closed and (reply, key) == (outline.reply, outline.block):
                    if outline.cutoff is None:
                        outline.cutoff = event.get("created_at")
                else:
                    await self.finish_thinking(reply, key, event.get("created_at"), emit=emit)
        elif kind == "TEXT_BLOCK_START":
            indices = self.text_indices[reply]
            indices[event["block_id"]] = len(indices)
        elif kind == "TEXT_BLOCK_DELTA":
            index = self.text_indices[reply][event["block_id"]]
            text = event["delta"]
            if self.knowledge:
                await self.access.recheck()
                text = self.knowledge.verify_text(reply, index, text)
                if not text:
                    return
            await emit("answer.delta", {**payload, "block_index": index, "text": text})
        elif kind == "MODEL_CALL_END" and self.knowledge:
            text = self.knowledge.finish_step(reply)
            if text:
                await self.access.recheck()
                index = len(self.text_indices[reply]) - 1
                await emit("answer.delta", {**payload, "block_index": index, "text": text})
        elif kind == "TOOL_CALL_START" or kind.startswith("TOOL_RESULT_"):
            call = event["tool_call_id"]
            if kind == "TOOL_CALL_START":
                if event.get("tool_call_name") in self.internal_tools:
                    self.internal_calls[reply, call] = self.internal_tools[event["tool_call_name"]]
                    return
                if self.structured is not None and event.get("tool_call_name") == INTERNAL_TOOL_NAME:
                    self.structured.mark_call(reply, call)
                    return
            elif (reply, call) in self.internal_calls or event.get("tool_call_name") in self.internal_tools:
                # Suppress all deltas even if the start of an internal call never reached the bus.
                self.internal_calls.setdefault((reply, call), None)
                return
            elif self.structured is not None and self.structured.is_internal(reply, call):
                return
            state = event["state"] if kind == "TOOL_RESULT_END" else None
            invocation = await self.tools.model_event(reply, call, event.get("tool_call_name"), state)
            if invocation.source == "knowledge":
                self.filtered_invocations.add(invocation.invocation_id)
                if kind == "TOOL_RESULT_END":
                    self.internal_calls[reply, call] = self.knowledge_tool
            if invocation.name and invocation.name == getattr(self.tools, "script_name", None):
                self.script_calls.add((reply, call))
                self.filtered_invocations.add(invocation.invocation_id)
            self.call_ids.setdefault(invocation.invocation_id, (reply, call))
            payload.update(tool_call_id=call, name=invocation.name, initiator="model",
                           source=invocation.source, invocation_id=invocation.invocation_id)
            if kind == "TOOL_RESULT_START":
                rule = (self.tool_rules.for_invocation(self.tools, invocation)
                        if self.tool_rules is not None else None)
                if rule is not None:
                    self.filtered_invocations.add(invocation.invocation_id)
                payload["result_source"] = "public_event" if invocation.invocation_id in self.filtered_invocations else "sdk"
                if self.publish_outline and payload["result_source"] == "sdk" and invocation.source == "local":
                    self.visible_outputs[invocation.invocation_id] = sha256()
                await emit("tool.started", payload)
            elif kind == "TOOL_RESULT_TEXT_DELTA":
                if invocation.invocation_id not in self.filtered_invocations:
                    await emit("tool.output", {**payload, "output": event["delta"]})
                    if invocation.invocation_id in self.visible_outputs:
                        self.visible_outputs[invocation.invocation_id].update(event["delta"].encode())
            elif kind == "TOOL_RESULT_END":
                digest = self.visible_outputs.pop(invocation.invocation_id, None)
                self.completed_public_tool = (state == "success" and invocation.source in ("local", "mcp")
                                              and invocation.invocation_id not in self.filtered_invocations)
                if invocation.invocation_id in self.filtered_invocations:
                    # Operation feedback can become model-only after the SDK start.
                    payload["result_source"] = "public_event"
                    self.filtered_invocations.discard(invocation.invocation_id)
                    outcome = self.tool_outcomes.pop(invocation.invocation_id, None)
                    if outcome is None:
                        status = state if state in ("denied", "interrupted", "error") else "unknown"
                        await emit("tool.finished", {**payload, "status": status,
                                                     "output_status": None, "output": None})
                    else:
                        await emit("tool.finished", {**payload, "status": outcome.status,
                                                     "output_status": outcome.output_status,
                                                     "output": outcome.output})
                else:
                    if state == "success" and hasattr(self, "retention") and invocation.source in ("local", "mcp"):
                        self.retention.record_tool(None, invocation)
                    if "structured_content" in event["metadata"]:
                        payload["output"] = event["metadata"]["structured_content"]
                    await emit("tool.finished", {**payload, "status": event["state"]})
                    if self.completed_public_tool and digest and "output" not in payload:
                        self.public_results[reply, call] = (invocation.name, digest.digest())


def thinking_duration_ms(started, finished):
    """Measure one thinking block from the SDK's event timestamps."""
    if not isinstance(started, str) or not isinstance(finished, str):
        return None
    try:
        elapsed = datetime.fromisoformat(finished) - datetime.fromisoformat(started)
    except (TypeError, ValueError, OverflowError):
        return None
    ms = elapsed // timedelta(milliseconds=1)
    return ms if ms > 0 else None
