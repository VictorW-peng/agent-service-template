"""Optional read-only ledger example for a foundation-backed assistant."""
from collections.abc import Callable
from contextlib import aclosing
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Protocol

from agentscope.message import TextBlock, ToolCallBlock, ToolResultState
from agentscope.middleware import MiddlewareBase
from agentscope.model import FinishedReason
from agentscope.tool import ToolResponse

from app.extensions import (
    DirectCallError, ReadOnly, Run, RunHooks, ToolResultRule, current_delegation,
    current_tool_call, current_tool_principal, tool_policy,
)


class ToolingClient(Protocol):
    async def in_use(self, *, user_id: str, session_ref: str, run_id: str,
                     invocation_id: str) -> list[dict]: ...


_DENIED = "无权查询在用工装。"
_UNAVAILABLE = "暂时无法查询在用工装，请稍后重试。"
_active: ContextVar["LedgerDispatch"] = ContextVar("ledger_call")


def _model_result(run: Run, names: tuple[str, ...]) -> dict:
    # The framework projects results only after the dispatch-time grant is rechecked.
    ledger = _active.get()
    if not ledger.list_question:
        return {"names": list(names)}
    ledger.answer = ("目前正在使用的工装有" + "、".join(names) + "。" if names else "暂无正在使用的工装。")
    return {"count": len(names)}


@tool_policy(ReadOnly(), result=ToolResultRule(model=_model_result))
async def list_in_use_tooling() -> tuple[str, ...]:
    """查询产线工装台账中目前正在使用的工装。"""
    call = current_tool_call()
    session_ref = current_delegation()
    principal = current_tool_principal()
    ledger = _active.get()
    if not session_ref or not principal.user_id or not call.invocation_id or call.run_id != ledger.run_id:
        raise DirectCallError("denied")
    try:
        items = await ledger.client.in_use(
            user_id=principal.user_id, session_ref=session_ref,
            run_id=call.run_id, invocation_id=call.invocation_id,
        )
    except PermissionError:
        raise DirectCallError("denied") from None
    except RuntimeError:
        raise DirectCallError("failed") from None
    return tuple(item["name"] for item in items)


class LedgerDispatch(MiddlewareBase):
    """Only supplies the client during tool dispatch. No model or prompt hooks."""
    list_question = False

    def __init__(self, run: Run, client: ToolingClient):
        self.client = client
        self.run_id = run.run_id
        self.answer = _UNAVAILABLE

    async def on_acting(self, agent, input_kwargs, next_handler):
        if input_kwargs["tool_call"].name != list_in_use_tooling.__name__:
            async for item in next_handler():
                yield item
            return
        token = _active.set(self)
        try:
            async for item in next_handler():
                if isinstance(item, ToolResponse) and item.state != ToolResultState.SUCCESS:
                    self.answer = _DENIED if item.state == ToolResultState.DENIED else _UNAVAILABLE
                yield item
        finally:
            _active.reset(token)


class _LedgerList(LedgerDispatch):
    list_question = True

    def __init__(self, run: Run, client: ToolingClient):
        super().__init__(run, client)
        run.update_prompt(requirements=(
            "请先发现并调用一次 list_in_use_tooling 查询当前在用工装。"
            "名单由系统根据本次结果生成，不要引用历史名单或猜测。"
        ))

    async def on_model_call(self, agent, input_kwargs, next_handler):
        stream = await next_handler()
        # AgentScope emits preview from deltas and saves the complete response separately.
        # Return only the complete, filtered response so both use the same content.
        async with aclosing(stream):
            async for response in stream:
                if response.is_last:
                    calls = [block for block in response.content if isinstance(block, ToolCallBlock)]
                    if not calls and response.finished_reason == FinishedReason.COMPLETED:
                        return replace(response, content=[TextBlock(text=self.answer)])
                    return replace(response, content=calls)
        raise RuntimeError("Incomplete ledger response")


@dataclass(frozen=True, slots=True)
class LedgerBinding:
    client: ToolingClient

    def __call__(self, run: Run) -> RunHooks:
        listing = run.input.strip().rstrip("?？").rstrip() == "目前有哪些工装正在使用"
        middleware = _LedgerList if listing else LedgerDispatch
        return RunHooks(middlewares=(middleware(run, self.client),))


def bind_tooling(client: ToolingClient) -> Callable[[Run], RunHooks]:
    """Register alongside local_tools=(list_in_use_tooling,) for each enabled app."""
    return LedgerBinding(client)
