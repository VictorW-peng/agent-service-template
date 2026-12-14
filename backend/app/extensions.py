"""Public declarations for the business application."""
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import KW_ONLY, dataclass, field

from agentscope.agent import Agent
from agentscope.middleware import MiddlewareBase
from agentscope.app.storage import AgentData
from fastapi import APIRouter, Request
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from .db.business import BusinessSchema, TableGrant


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
    _engine: AsyncEngine = field(repr=False, compare=False)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection]:
        self._check_active()
        async with self._engine.begin() as conn:
            self._check_active()
            yield conn


@asynccontextmanager
async def business_transaction(request: Request) -> AsyncIterator[AsyncConnection]:
    async with request.app.state.runs.store.engine.begin() as conn:
        yield conn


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
    database: BusinessSchema | None = None
