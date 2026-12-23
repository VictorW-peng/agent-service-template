"""Validated model dispatch for reviewed Python scripts in a run-local snapshot."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace

from agentscope.message import TextBlock, ToolResultState
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import ToolBase, ToolChunk

from ...extensions import DirectCallError, ScriptReceipt
from ...runtime.contracts import canonical_json
from ..results import DEFAULT_SCRIPT_RULE, filtered_chunk, record_outcome
from ..tool_access import authorize, check_result, finish_error, recheck
from .catalog import joined
from .package import IncompatibleTarget, parse_object, script_validator, verify_package
from .process import OutputLimitExceeded, run_process
from .resources import resolve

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
        if invocation.audit is not None:
            invocation.audit.bind_script(skill, script, attempt.skills.packages[skill].release)
        receipt = ScriptReceipt(invocation_id=invocation.invocation_id, skill=skill, script=script,
                                status="error", model_complete=False, output_status=None)
        try:
            raw = await execute(attempt, invocation, skill, script, path, call["arguments"])
        except asyncio.CancelledError as exc:
            await finish_error(invocation, exc)
            raise
        except DirectCallError:
            await invocation.finish("denied")
            record_outcome(attempt, invocation, "denied")
            return ToolChunk(content=[TextBlock(text="无权调用该工具。")], state=ToolResultState.DENIED)
        except Exception as exc:
            message = "脚本执行失败。"
            if isinstance(exc, OutputLimitExceeded):
                message = "脚本输出超限。"
                invocation.record("unknown", reason="output_limit")
            elif isinstance(exc, TimeoutError):
                message = "脚本执行超时。"
            elif isinstance(exc, IncompatibleTarget):
                message = "脚本环境不兼容，请核对镜像或重新制包。"
                invocation.record("not_sent", reason="incompatible_target")
            elif isinstance(exc, InvalidPackage):
                message = "脚本依赖或清单不完整，请重新制包。"
                invocation.record("not_sent", reason="invalid_package")
            await finish_error(invocation, exc)
            attempt.check_active()
            record_outcome(attempt, invocation, receipt.status)
            attempt.script_receipts[invocation.invocation_id] = receipt
            return ToolChunk(content=[TextBlock(text=message)], state=ToolResultState.ERROR)
        invocation.record("success")
        try:
            await check_result(attempt)
        finally:
            await invocation.finish()
        default = attempt.bound_scripts[skill, script].result or DEFAULT_SCRIPT_RULE
        rule = attempt.tool_rules.scripts.get(skill, default)
        receipt = replace(receipt, status="success")
        return await filtered_chunk(rule, attempt, raw, invocation, receipt=receipt)


async def execute(attempt, invocation, skill, script, path, arguments):
    package = attempt.skills.packages[skill]
    binding = attempt.bound_scripts.get((skill, script))
    if binding is None or binding.package is not package:
        raise DirectCallError("denied")
    tool = attempt.script_tool
    root = package.root
    source = ("skill", skill, script)
    await authorize(attempt, invocation, source, arguments, delegated=False)
    try:
        await joined(asyncio.to_thread(verify_package, root, skill))
    except IncompatibleTarget:
        raise
    except ValueError:
        raise InvalidPackage from None

    async def check_binding():
        await recheck(attempt, invocation, source, arguments, delegated=False)
        if (attempt.script_tool is not tool or invocation.name != tool.name
                or attempt.skills.packages.get(skill) is not package
                or resolve(attempt.skills, skill, script, "script") != path):
            raise DirectCallError("denied")
        try:
            script_validator(path).validate(arguments)
        except Exception:
            raise InvalidPackage from None
        attempt.check_active()

    @asynccontextmanager
    async def release_input():
        await check_binding()
        invocation.dispatch()
        with invocation.audit.script_input():
            yield

    await check_binding()
    work = root.parent.parent / attempt.run_id / invocation.invocation_id
    work.mkdir(parents=True)
    deadline = attempt.loop.time() + SCRIPT_TIMEOUT
    if attempt.expires_at is not None:
        deadline = min(deadline, attempt.expires_at)
    async with asyncio.timeout_at(deadline):
        task = asyncio.create_task(run_process(root, path, work, canonical_json(arguments).encode(), release_input))
        attempt.script_tasks.add(task)
        task.add_done_callback(attempt.script_tasks.discard)
        return parse_object(await task)
