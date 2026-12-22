"""Validated model dispatch for reviewed Python scripts in a run-local snapshot."""
import asyncio
import logging
from dataclasses import replace

from agentscope.message import TextBlock, ToolResultState
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import ToolBase, ToolChunk

from ...extensions import DirectCallError, ScriptReceipt
from ...runtime.contracts import canonical_json
from ..results import DEFAULT_SCRIPT_RULE, filtered_chunk, record_outcome
from ..tool_access import authorize, check_result
from .catalog import joined
from .package import IncompatibleTarget, parse_object, script_validator, verify_package
from .process import OutputLimitExceeded, run_process
from .resources import resolve

logger = logging.getLogger(__name__)
SCRIPT_TIMEOUT = 30


class InvalidPackage(Exception):
    pass


class RunSkillScript(ToolBase):
    name = "run_skill_script"
    description = "调用已选 Skill 的受信 Python 脚本。script 相对于 scripts/，arguments 按说明传入，无参数时传 {}。"
    is_read_only = False
    is_concurrency_safe = True
    input_schema = {
        "type": "object", "additionalProperties": False, "required": ["skill", "script", "arguments"],
        "properties": {"skill": {"type": "string"}, "script": {"type": "string"}, "arguments": {"type": "object"}},
    }

    async def check_permissions(self, tool_input, context):
        return PermissionDecision(PermissionBehavior.ALLOW, "Approved Skill entry")

    async def invoke(self, attempt, invocation, text):
        try:
            if len(text.encode()) > 65536:
                raise ValueError
            call = parse_object(text)
            if call.keys() != self.input_schema["properties"].keys() or not isinstance(call["arguments"], dict):
                raise ValueError
            path = resolve(attempt.skills, call["skill"], call["script"], "script")
            script_validator(path).validate(call["arguments"])
        except Exception:
            await invocation.finish("invalid_arguments")
            record_outcome(attempt, invocation, "invalid_arguments")
            return ToolChunk(content=[TextBlock(text="脚本或参数无效。")], state=ToolResultState.ERROR)
        skill, script = call["skill"], call["script"]
        receipt = ScriptReceipt(invocation_id=invocation.invocation_id, skill=skill, script=script,
                                status="error", model_complete=False, output_status=None)
        started = attempt.loop.time()
        try:
            raw = await execute(attempt, invocation, skill, script, path, call["arguments"])
        except DirectCallError:
            await invocation.finish("denied")
            record_outcome(attempt, invocation, "denied")
            return ToolChunk(content=[TextBlock(text="无权调用该工具。")], state=ToolResultState.DENIED)
        except Exception as exc:
            attempt.check_active()
            reason, message = "execution_failed", "脚本执行失败。"
            if isinstance(exc, OutputLimitExceeded):
                reason, message = "output_limit", "脚本输出超限。"
            elif isinstance(exc, TimeoutError):
                reason, message = "timeout", "脚本执行超时。"
            elif isinstance(exc, IncompatibleTarget):
                reason, message = "incompatible_target", "脚本环境不兼容，请核对镜像或重新制包。"
            elif isinstance(exc, InvalidPackage):
                reason, message = "invalid_package", "脚本依赖或清单不完整，请重新制包。"
            await invocation.finish("failed")
            record_outcome(attempt, invocation, receipt.status)
            attempt.script_receipts[invocation.invocation_id] = receipt
            logger.warning("run=%s invocation=%s skill=%s reason=%s seconds=%.3f",
                           attempt.run_id, invocation.invocation_id, skill, reason, attempt.loop.time() - started)
            return ToolChunk(content=[TextBlock(text=message)], state=ToolResultState.ERROR)
        await check_result(attempt)
        await invocation.finish("success")
        rule = attempt.tool_rules.scripts.get(skill, DEFAULT_SCRIPT_RULE)
        receipt = replace(receipt, status="success")
        return await filtered_chunk(rule, attempt, raw, invocation, receipt=receipt)


async def execute(attempt, invocation, skill, script, path, arguments):
    root = attempt.skills.packages[skill].root
    try:
        await joined(asyncio.to_thread(verify_package, root, skill))
    except IncompatibleTarget:
        raise
    except ValueError:
        raise InvalidPackage from None
    await authorize(attempt, invocation, ("skill", skill, script), arguments, delegated=False)
    if resolve(attempt.skills, skill, script, "script") != path:
        raise DirectCallError("denied")
    work = root.parent.parent / attempt.run_id / invocation.invocation_id
    work.mkdir(parents=True)
    deadline = attempt.loop.time() + SCRIPT_TIMEOUT
    if attempt.expires_at is not None:
        deadline = min(deadline, attempt.expires_at)
    invocation.dispatch()
    async with asyncio.timeout_at(deadline):
        task = asyncio.create_task(run_process(root, path, work, canonical_json(arguments).encode()))
        attempt.script_tasks.add(task)
        task.add_done_callback(attempt.script_tasks.discard)
        return parse_object(await task)
