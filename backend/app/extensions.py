"""Public declarations for the business application."""
from collections.abc import Callable
from dataclasses import KW_ONLY, dataclass, field

from agentscope.agent import Agent
from agentscope.middleware import MiddlewareBase
from agentscope.app.storage import AgentData
from fastapi import APIRouter


@dataclass(frozen=True, kw_only=True)
class Branding:
    name: str | None = None
    welcome: str = ""
    suggestions: tuple[str, ...] = ()


@dataclass(frozen=True)
class Run[C]:
    input: str
    session_id: str
    run_id: str
    retry_of_run_id: str | None
    original_run_id: str
    context: C | None
    _check_active: Callable[[], None] = field(repr=False, compare=False)


def run_for(agent: Agent) -> Run:
    run = getattr(agent, "_business_run", None)
    if run is None:
        raise RuntimeError("Agent is not bound to a run")
    run._check_active()
    return run


@dataclass(frozen=True, kw_only=True)
class RunHooks:
    middlewares: tuple[MiddlewareBase, ...] = ()


@dataclass(frozen=True)
class BusinessApp[C]:
    agent: AgentData
    _: KW_ONLY
    branding: Branding
    local_tools: tuple[Callable, ...] = ()
    agent_cls: type[Agent] = Agent
    bind: Callable[[Run[C]], RunHooks] | None = None
    router: APIRouter | None = None
