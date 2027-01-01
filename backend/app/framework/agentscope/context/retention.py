"""Run-local selection of history and exact evidence from a single successful branch."""
from datetime import UTC, datetime
import json
import logging

from agentscope.message import Msg
from agentscope.state import AgentState

from ...extensions import ContextPolicy, select
from ...runtime.contracts import ReadTarget, canonical_json
from ...runtime.errors import AgentStopped, BusinessFailure, StorageError
from ...tools.runtime import remote_source
from ..reasoning import protocol_messages, without_thinking
from ..results import TRUNCATED_NOTICE
from ..structured import prepare_follow_up
from ..tool_access import local_source
from .prompt import history_evidence_message

logger = logging.getLogger(__name__)


class RetentionFailed(BusinessFailure):
    code = "retention_failed"
    public_message = "完整结果缺少声明的必保字段。"


def extract(retain, value, context):
    result = []
    for number, keep in enumerate(retain):
        if keep.scope == "object" and context is None:
            continue
        try:
            rows = [value] if keep.each is None else select(value, keep.each)
            if not isinstance(rows, list):
                raise ValueError
            for index, row in enumerate(rows):
                result.append(dict(scope=keep.scope, each=keep.each, index=index,
                                   fields={p: select(row, p) for p in keep.fields},
                                   evidence={p: select(row, p) for p in keep.evidence}))
        except (KeyError, ValueError, IndexError):
            logger.warning("Missing required evidence for retain[%s]", number)
            raise RetentionFailed(f"retain[{number}]") from None
    return result


def covers(msg, origin):
    if "call" in origin:
        return any(b.type == "tool_result" and b.id == origin["call"] for b in msg.content)
    return any(b.type == "text" and b.id == origin.get("block_id") for b in msg.content)


def whole_sources(origin):
    # An intact result containing both scopes must pass both checks. A separately
    # selected field only needs its own scope when the full result is unavailable.
    yield origin
    if origin.get("mixed"):
        yield dict(origin, scope="session", object_key=None)


def authorization_source(origin):
    # The model sees a message role. Policy checks must identify the individual message.
    if origin["source"][0] == "message":
        return "message", origin["id"]
    return tuple(origin["source"])


def distinct(origins):
    # Two pages of the same source can have independent permissions.
    return list({(authorization_source(o), o["run_id"], o["scope"], o.get("ref"),
                  o.get("start"), o.get("count")): o for o in origins}.values())


def object_bound(sources):
    # Restore has already restricted object sources to the currently authorized object.
    return any(source["scope"] == "object" for source in sources)


class Retention:
    def __init__(self, attempt, accepted, output_types):
        self.attempt = attempt
        self.recheck = accepted.recheck
        self.output_types = output_types
        self.context = ContextPolicy.dump(accepted.context) if accepted.context is not None else None
        self.history = {}
        self.facts = []
        self.refs = []
        self.calls = {}
        self.notice_lengths = {}
        self.supplements = {}
        self.reply_sources = []
        self.summaries = []
        self.pending_summary_sources = []
        self.hidden_summaries = []

    def origin(self, source, reply, identifier, scope):
        return dict(source=source, run_id=self.attempt.run_id, reply=reply, id=identifier,
                    at=datetime.now(UTC).isoformat(), scope=scope,
                    object_key=self.context if scope == "object" else None)

    def retain(self, origin, declarations, value):
        paths = {k.each for k in declarations if k.each is not None and
                 (k.scope != "object" or self.context is not None)}
        if paths:
            origin["each"] = paths.pop() if len(paths) == 1 else False
        # A field extracted from a derived answer must not bypass a revoked read
        # when the original answer has been filtered out of the restored history.
        reads = [source for source in self.reply_sources if "ref" in source]
        for row in extract(declarations, value, self.context):
            scope = row.pop("scope")
            self.facts.append(dict(origin=origin, scope=scope, reads=reads,
                                   object_key=self.context if scope == "object" else None, **row))

    def tool_binding(self, source):
        # Keep the public ReadTarget stable while matching the exact registered
        # function, MCP binding/version or authorized script in this attempt.
        tools = self.attempt.tools
        if source[0] == "local":
            fn = tools.local_tools.get(source[1])
            return local_source(fn) if fn is not None else None
        if source[0] == "mcp":
            target = tools.model_targets.get(source[2])
            if target and target.binding.name == source[1] and tools.model_available(source[2]):
                return remote_source(target)
        if source[0] == "skill":
            from ..skills.resources import script_available

            if ((source[1], source[2]) in self.attempt.bound_scripts
                    and script_available(self.attempt.skills, source[1], source[2])):
                return source
        return None

    def record_tool(self, rule, invocation, projection=None):
        key = invocation.invocation_id
        reply, call = self.attempt.call_ids[key]
        retain = rule.retain if rule else ()
        scoped = any(keep.scope == "object" for keep in retain)
        if receipt := self.attempt.script_receipts.get(key):
            source = ("skill", receipt.skill, receipt.script)
        elif invocation.source == "local":
            source = ("local", invocation.name)
        else:
            source = ("mcp", invocation.service, invocation.name)
        origin = self.origin(source, reply, key, "object" if scoped else "session")
        origin["binding"] = self.tool_binding(source)
        # A later business result may depend on an earlier private page even
        # when no exact fields were declared. Its new references inherit those checks.
        origin["sources"] = [item for item in self.reply_sources if "ref" in item]
        origin["call"] = call
        origin["readable"] = projection is None or projection.ok
        if projection is None:
            origin["notice_chars"] = self.notice_lengths.pop((reply, call), 0)
        elif projection.ok and not projection.model_complete:
            origin["notice_chars"] = len(TRUNCATED_NOTICE)
        value = projection.model_value if projection and projection.model_complete else None
        origin["json"] = isinstance(value, (dict, list))
        origin["read_context"] = self.context
        origin["mixed"] = scoped and any(keep.scope == "session" for keep in retain)
        self.calls[key] = origin
        if value is not None and retain:
            try:
                self.retain(origin, retain, value)
            except RetentionFailed as error:
                self.attempt.failure = error

    async def allowed(self, origin, *, scope=None):
        attempt = self.attempt
        attempt.check_active()
        scope = scope or origin["scope"]
        context = origin["object_key"] if scope == "object" else None
        if scope == "object" and canonical_json(context) != canonical_json(self.context):
            return False
        if "ref" in origin and (not attempt.offloader.enabled or
                                canonical_json(origin.get("read_context")) != canonical_json(self.context)):
            return False
        source = authorization_source(origin)
        if source[0] == "output" and source[1] not in self.output_types:
            return False
        if source[0] in ("local", "mcp", "skill"):
            binding = self.tool_binding(source)
            if binding is None or binding != tuple(origin.get("binding") or ()):
                return False
            if (origin.get("readable") and attempt.access is not None
                    and not attempt.access.allows_tool_origin(origin["run_id"], binding)):
                return False
        if self.recheck is None:
            return True
        target = ReadTarget(session_id=attempt.run.session_id, run_id=attempt.run_id,
                            origin_run_id=origin["run_id"], scope=scope,
                            context=json.loads(canonical_json(context)), source=source,
                            ref=origin.get("ref"), start=origin.get("start"), count=origin.get("count"))
        try:
            result = await self.recheck(target)
        except (AgentStopped, TimeoutError):
            raise
        except Exception:
            logger.warning("Read authorization unavailable for run %s", attempt.run_id)
            return False
        attempt.check_active()
        return result is True

    async def permitted(self, sources):
        for origin in sources:
            if not await self.allowed(origin):
                return False
        return True

    async def before_send(self, messages, *, summary):
        """Recheck the actual SDK request, including any derived summaries and analysis."""
        if not summary:
            await self.attempt.offloader.before_send(messages)
        origins = (list(self.pending_summary_sources) if summary else
                   [source for item in self.summaries for source in item["sources"]])
        for msg in messages:
            origins.extend(self.history.get(msg.id, {}).get("sources", ()))
            origins.extend(self.supplements.get(msg.id, ()))
            for origin in self.calls.values():
                if origin["reply"] == msg.id:
                    origins.extend(whole_sources(origin))
        if not summary:
            origins.extend(self.reply_sources)
        sources = distinct(origins)
        if not await self.permitted(sources):
            # An MCP binding can change between discovery and the next
            # inference. Let the run classify a revoked grant before aborting.
            if self.attempt.access is not None:
                await self.attempt.access.recheck()
            raise PermissionError("Context authorization changed before model request")
        if summary:
            self.pending_summary_sources = sources
        else:
            self.reply_sources = sources

    async def restore(self, base, accepted):
        if base is None:
            return AgentState()
        try:
            return await self._restore(base, accepted)
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            raise StorageError("Invalid successful context") from None

    async def _restore(self, base, accepted):
        if "version" not in base:
            state = AgentState.model_validate(base)
            if state.summary:
                self.summaries.append(dict(text=state.summary, sources=[]))
            self.history = {m.id: dict(id=m.id, sources=[]) for m in state.context}
            if state.reply_context.structured_output is not None:
                prepare_follow_up(state)
                # Only the final reply can be attributed to the legacy run's object.
                key = state.reply_id
                self.history[key]["sources"].append(dict(
                    source=("message", key), run_id=accepted.base_run_id, reply=key, id=key,
                    scope="object" if accepted.base_context is not None else "session",
                    object_key=accepted.base_context))
                state.reply_context.structured_output = None
                state.reply_context.structured_schema = None
        else:
            if type(base["version"]) is not int or base["version"] != 1:
                raise StorageError("Unsupported context version")
            state = AgentState.model_validate(base["sdk"])
            self.history = {entry["id"]: entry for entry in base["history"]}
            self.facts, self.refs = base["facts"], base["refs"]
            summaries = base["hidden_summaries"]
            if state.summary:
                summaries.append(dict(text=state.summary, sources=base["summary_sources"]))
            state.summary = ""
            for item in summaries:
                if await self.permitted(item["sources"]):
                    state.summary = "\n".join(filter(None, (state.summary, item["text"])))
                    self.summaries.append(item)
                else:
                    self.hidden_summaries.append(item)
        if state.session_id != self.attempt.run.session_id:
            raise StorageError("Invalid context session")
        stored = {msg.id: msg for msg in state.context}
        if len(stored) != len(state.context) or not stored.keys() <= self.history.keys():
            raise StorageError("Invalid history mapping")
        state.context = []
        for key, entry in self.history.items():
            msg = stored[key] if key in stored else Msg.model_validate(entry.pop("hidden"))
            msg = without_thinking(msg)
            if msg.id != key:
                raise StorageError("Invalid history message")
            if await self.permitted(entry["sources"]):
                state.context.append(msg)
            else:
                entry["hidden"] = msg.model_dump(mode="json")
        return state

    async def supplement(self, messages):
        visible = {msg.id: msg for msg in messages}
        self.sort_facts()
        removed = {entry["origin"]["id"] for entry in self.refs if "call" in entry["origin"]}
        rows, sources = [], []
        for fact in self.facts:
            origin = fact["origin"]
            msg = visible.get(origin["reply"])
            if msg and origin["id"] not in removed and covers(msg, origin):
                continue
            reads = fact.get("reads", ())
            if not await self.permitted(reads) or not await self.allowed(origin, scope=fact["scope"]):
                continue
            sources.extend(reads)
            sources.append(dict(origin, scope=fact["scope"], object_key=fact["object_key"]))
            rows.append(dict(source=origin["source"], id=origin["id"], at=origin["at"],
                             kind="已交付分析" if origin["source"][0] == "output" else "工具观测",
                             each=fact["each"], index=fact["index"],
                             fields=fact["fields"], evidence=fact["evidence"]))
        if not rows:
            return messages
        facts = history_evidence_message(self.attempt.agent_name, rows)
        self.supplements[facts.id] = distinct(sources)
        index = next(i for i, msg in enumerate(messages) if msg.id == self.attempt.input_id)
        return [*messages[:index], facts, *messages[index:]]

    def sort_facts(self):
        order = {key: i for i, key in enumerate(self.attempt.call_ids)}
        self.facts.sort(key=lambda f: order.get(f["origin"]["id"], -1))

    def save(self, state, declaration, value):
        state = state.model_copy(deep=True)
        state.context = protocol_messages(state.context)
        self.sort_facts()
        if value is not None:
            block_id = prepare_follow_up(state)
            state.reply_context.structured_output = None
            state.reply_context.structured_schema = None
            origin = self.origin(("output", declaration.name), state.reply_id, state.reply_id,
                                 "object" if self.context is not None else "session")
            origin["block_id"] = block_id
            origin["read_context"] = self.context
            origin["mixed"] = self.context is not None and any(k.scope == "session" for k in declaration.retain)
            self.retain(origin, declaration.retain, value)
        state.context = self.attempt.offloader.project(state.context, save=True)
        present = {msg.id for msg in state.context}
        self.history = {k: entry for k, entry in self.history.items() if k in present or "hidden" in entry}
        for msg in state.context:
            entry = self.history.setdefault(msg.id, dict(id=msg.id, sources=[]))
            if msg.id in (self.attempt.input_id, state.reply_id):
                entry["message"] = self.origin(("message", msg.role), msg.id, msg.id,
                                               "object" if self.context is not None else "session")
                entry["message"]["read_context"] = self.context
            if msg.id == state.reply_id:
                entry["sources"] = self.reply_sources
                entry["observations"] = [o for o in self.calls.values() if o["reply"] == msg.id]
            if "observations" in entry:
                entry["observations"] = [o for o in entry["observations"]
                                         if (msg.id, o["call"]) not in self.attempt.offloader.offloaded]
            if value is not None and msg.id == state.reply_id:
                entry["sources"].extend(whole_sources(origin))
        # The SDK holds one combined string at runtime. Persist its segments with independent permissions.
        sdk = state.model_dump(mode="json")
        latest = self.summaries[-1] if self.summaries else dict(text="", sources=[])
        sdk["summary"] = latest["text"]
        return dict(version=1, reasoning_filtered=True, sdk=sdk, history=list(self.history.values()),
                    facts=self.facts, refs=self.refs, summary_sources=latest["sources"],
                    hidden_summaries=[*self.hidden_summaries, *self.summaries[:-1]])
