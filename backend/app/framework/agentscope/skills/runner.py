"""Validated model dispatch for reviewed Python scripts in a run-local snapshot."""
import asyncio
import logging
import os
import sys
from dataclasses import replace
from pathlib import Path

from agentscope.message import TextBlock, ToolResultState
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import ToolBase, ToolChunk

from ...extensions import ScriptReceipt
from ...runtime.contracts import canonical_json
from ..results import DEFAULT_SCRIPT_RULE, filtered_chunk, record_outcome
from .catalog import joined
from .package import parse_object, script_validator, verify_package
from .resources import resolve

logger = logging.getLogger(__name__)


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
            invocation.audit("invalid_arguments")
            record_outcome(attempt, invocation, "invalid_arguments")
            return ToolChunk(content=[TextBlock(text="脚本或参数无效。")], state=ToolResultState.ERROR)
        skill, script = call["skill"], call["script"]
        receipt = ScriptReceipt(invocation_id=invocation.invocation_id, skill=skill, script=script,
                                status="error", model_complete=False, output_status=None)
        started = attempt.loop.time()
        try:
            raw = await execute(attempt, invocation, skill, path, call["arguments"])
        except (ValueError, OSError, RecursionError):
            invocation.audit("failed")
            record_outcome(attempt, invocation, receipt.status)
            attempt.script_receipts[invocation.invocation_id] = receipt
            logger.warning("run=%s invocation=%s skill=%s reason=execution_failed seconds=%.3f",
                           attempt.run_id, invocation.invocation_id, skill, attempt.loop.time() - started)
            return ToolChunk(content=[TextBlock(text="脚本执行失败。")], state=ToolResultState.ERROR)
        invocation.audit("success")
        rule = attempt.tool_rules.scripts.get(skill, DEFAULT_SCRIPT_RULE)
        receipt = replace(receipt, status="success")
        return await filtered_chunk(rule, attempt, raw, invocation, receipt=receipt)


async def execute(attempt, invocation, skill, path, arguments):
    root = attempt.skills.packages[skill].root
    await joined(asyncio.to_thread(verify_package, root, skill))
    attempt.check_active()
    work = root.parent.parent / attempt.run_id / invocation.invocation_id
    work.mkdir(parents=True)
    env = {"LANG": "C.UTF-8", "TEMP": str(work), "TMP": str(work), "TMPDIR": str(work)}
    if os.name == "nt":
        env["SystemRoot"] = os.environ["SystemRoot"]
    invocation.dispatched = True
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-B", Path(__file__).with_name("bootstrap_script.py"), root, path,
        cwd=work, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout, _ = await process.communicate(canonical_json(arguments).encode())
    if process.returncode != 0:
        raise ValueError
    return parse_object(stdout.decode())
