"""AgentScope 2.0.12 structured-output adapter.

All assumptions about the SDK's private built-in output tool live here. Only
the exact class instance the SDK binds for the current reply may validate
arguments; it validates the model's original JSON without SDK type repair.
"""
import inspect
import json
from typing import Generic, TypeVar

from agentscope.agent._structured_output_tool import _GenerateStructuredOutput
from agentscope.message import HintBlock, TextBlock, ToolResultState
from agentscope.tool import RegisteredTool, ToolChunk
from pydantic import BaseModel, ConfigDict

from ..extensions import select
from ..runtime.errors import IncompleteModelReply
from ..runtime.contracts import canonical_json
from .context.prompts.wrappers import format_follow_up_structured

INTERNAL_TOOL_NAME = _GenerateStructuredOutput.name
_CALL_PARAMETERS = inspect.signature(_GenerateStructuredOutput.call).parameters
RESERVED_ARGUMENTS = frozenset(name for name in _CALL_PARAMETERS if name != "kwargs")

Result = TypeVar("Result", bound=BaseModel)


class FieldEvidence(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    path: str
    numbers: list[int]


class KnowledgeOutput(BaseModel, Generic[Result]):
    model_config = ConfigDict(strict=True, extra="forbid")
    result: Result
    citations: list[FieldEvidence]


def has_field(result, path):
    if not path:
        return False
    try:
        select(result, path)
    except (KeyError, IndexError, ValueError):
        return False
    return True


def snapshot(value):
    """Return an independent JSON snapshot of a validated object."""
    return json.loads(canonical_json(value))


def same_json(left, right):
    try:
        return canonical_json(left) == canonical_json(right)
    except (TypeError, ValueError):
        return False


def trusted_instance(tool, schema):
    """Whether this is the SDK's native output tool bound for one reply."""
    return (
        type(tool) is _GenerateStructuredOutput
        and tool.name == INTERNAL_TOOL_NAME
        and tool.schema is schema
        and not getattr(tool, "_middlewares", None)
        and "call" not in vars(tool)
        and type(tool).call is _GenerateStructuredOutput.call
    )


def tool_schema(tool):
    return RegisteredTool(tool=tool, group="basic").get_tool_schema()


def parse_arguments(raw):
    """Decode the model's original arguments without the SDK's type repair."""
    if not isinstance(raw, str):
        raise ValueError("arguments must be JSON text")

    def reject_constant(token):
        raise ValueError(f"invalid JSON number: {token}")

    try:
        parsed = json.loads(raw, parse_constant=reject_constant)
    except (TypeError, ValueError):
        raise ValueError("arguments must be valid JSON") from None
    if not isinstance(parsed, dict):
        raise ValueError("arguments must be a JSON object")
    if RESERVED_ARGUMENTS.intersection(parsed):
        raise ValueError("arguments contain a reserved field")
    return parsed


def error_chunk(message):
    return ToolChunk(content=[TextBlock(text=message)], state=ToolResultState.ERROR)


def success_chunk():
    return ToolChunk(content=[TextBlock(text="Structured output generated successfully.")],
                     state=ToolResultState.SUCCESS)


class StructuredRun:
    """Per-reply receipt ledger for the trusted built-in output tool."""

    def __init__(self, schema):
        self.schema = schema
        self.tool = None
        self._native_call = None
        self.calls = set()
        self.successes = []

    def bind(self, tool):
        if not trusted_instance(tool, self.schema):
            raise RuntimeError("Unexpected structured output tool instance")
        if self.tool is not None:
            raise RuntimeError("Structured output tool is already bound for this reply")
        self.tool = tool
        self._native_call = _GenerateStructuredOutput.call.__get__(tool)

    def release(self):
        self.tool = None
        self._native_call = None

    def verify(self):
        """Reject a bound instance whose native implementation was replaced."""
        if self.tool is None or not trusted_instance(self.tool, self.schema):
            raise RuntimeError("Unexpected structured output tool instance")

    async def native_call(self, **kwargs):
        self.verify()
        return await self._native_call(**kwargs)

    def mark_call(self, reply_id, call_id):
        self.calls.add((reply_id, call_id))

    def is_internal(self, reply_id, call_id):
        return (reply_id, call_id) in self.calls

    def record_success(self, reply_id, call_id, value):
        self.successes.append((reply_id, call_id, snapshot(value)))

    def validated(self, reply_id, call_id):
        return any(reply == reply_id and call == call_id for reply, call, _ in self.successes)

    def candidate(self, reply_id):
        """Return the one validated object receipted for the last reply."""
        matches = [value for reply, _, value in self.successes if reply == reply_id]
        if not matches:
            raise IncompleteModelReply("Model did not produce a validated structured result")
        encoded = {canonical_json(value) for value in matches}
        if len(encoded) != 1:
            raise IncompleteModelReply("Model produced multiple different structured results")
        return json.loads(encoded.pop())


def is_structured_hint(block):
    if not isinstance(block, HintBlock):
        return False
    source = getattr(block, "source", None)
    if isinstance(source, str):
        try:
            source = json.loads(source)
        except ValueError:
            return False
    return isinstance(source, dict) and source.get("sublabel") == "Structured Output Requirement"


def delivered_text(value):
    return format_follow_up_structured(value)


def prepare_follow_up(state):
    """Replace internal output-tool history and return the delivered text block's ID."""
    context = state.reply_context
    value = context.structured_output
    if value is None:
        return
    message = next((item for item in state.context if item.id == context.reply_id and item.role == "assistant"), None)
    if message is None:
        return
    kept = []
    for block in message.content:
        if getattr(block, "name", None) == INTERNAL_TOOL_NAME and block.type in ("tool_call", "tool_result"):
            continue
        if is_structured_hint(block):
            continue
        kept.append(block)
    message.content = kept
    delivered = TextBlock(text=delivered_text(value))
    message.content.append(delivered)
    return delivered.id
