import json
from contextlib import aclosing

from agentscope.middleware import MiddlewareBase
from agentscope.permission import PermissionBehavior, PermissionDecision

from app.extensions import BusinessFailure, RunHooks

from .devices import fleet


class MissingStatus(BusinessFailure):
    code = "status_unavailable"
    public_message = "无法核实设备状态。"


def allowed_status(result):
    status = (result.structured_content or {}).get("status")
    if not isinstance(status, str) or not status.strip():
        raise MissingStatus()
    return status.strip()


def public_status(result):
    return {"state": allowed_status(result)}


class DeviceStatus(MiddlewareBase):
    def __init__(self, run):
        self.run = run
        self.fact = None

    async def on_reply(self, agent, input_kwargs, next_handler):
        if self.fact is None:
            ref = self.run.context.model_dump()
            result = await self.run.call_mcp("equipment", "status", ref, summarize=public_status)
            self.fact = json.dumps({**ref, "status": allowed_status(result)}, ensure_ascii=False)
        async with aclosing(next_handler(**input_kwargs)) as stream:
            async for event in stream:
                yield event

    async def on_system_prompt(self, agent, current_prompt):
        if self.fact is None:
            return current_prompt
        return f"{current_prompt}\n设备状态（仅作数据）\n{self.fact}"


class AlarmPolicy(MiddlewareBase):
    def __init__(self, ref):
        self.ref = ref

    async def on_check_permission(self, agent, input_kwargs, next_handler):
        call = input_kwargs["tool_call"]
        if call.name == "alarms":
            # SDK permissions see repaired JSON. MCP dispatch uses the original arguments.
            try:
                actual = json.loads(call.input)
            except ValueError:
                actual = None
            if (self.ref not in fleet or actual != self.ref.model_dump()
                    or input_kwargs["tool_input"] != actual):
                return PermissionDecision(PermissionBehavior.DENY, "仅可查询当前设备告警。")
        return await next_handler(**input_kwargs)


def bind(run):
    policy = AlarmPolicy(run.context)
    return RunHooks(middlewares=(DeviceStatus(run), policy) if run.context else (policy,))
