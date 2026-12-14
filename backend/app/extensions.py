"""Public declarations for the business application."""
from collections.abc import Callable
from dataclasses import KW_ONLY, dataclass

from agentscope.app.storage import AgentData
from fastapi import APIRouter


@dataclass(frozen=True, kw_only=True)
class Branding:
    name: str | None = None
    welcome: str = ""
    suggestions: tuple[str, ...] = ()


@dataclass(frozen=True)
class BusinessApp:
    agent: AgentData
    _: KW_ONLY
    branding: Branding
    local_tools: tuple[Callable, ...] = ()
    router: APIRouter | None = None
