"""Load and check the business entry before opening external dependencies."""
from inspect import iscoroutinefunction, isfunction, signature

from agentscope.agent import Agent
from agentscope.app.storage import AgentData
from fastapi import APIRouter

from .business import application
from .extensions import Branding, BusinessApp, BusinessSchema


def validate_business(business: BusinessApp) -> None:
    if not isinstance(business, BusinessApp):
        raise ValueError("app.business.application must be a BusinessApp")
    if not isinstance(business.agent, AgentData):
        raise ValueError("app.business.application.agent must be AgentData")
    branding = business.branding
    if not isinstance(branding, Branding):
        raise ValueError("app.business.application.branding must be Branding")
    if branding.name is not None and not isinstance(branding.name, str):
        raise ValueError("app.business.application.branding.name must be a string")
    if not isinstance(branding.welcome, str):
        raise ValueError("app.business.application.branding.welcome must be a string")
    if not isinstance(branding.suggestions, tuple) or not all(isinstance(s, str) for s in branding.suggestions):
        raise ValueError("app.business.application.branding.suggestions must be a tuple of strings")
    tools = business.local_tools
    if not isinstance(tools, tuple) or not all(isfunction(tool) for tool in tools):
        raise ValueError("app.business.application.local_tools must be a tuple of functions")
    if len({tool.__name__ for tool in tools}) != len(tools):
        raise ValueError("app.business.application.local_tools contains duplicate names")
    if not isinstance(business.agent_cls, type) or not issubclass(business.agent_cls, Agent):
        raise ValueError("app.business.application.agent_cls must be an Agent subclass")
    if business.bind is not None:
        if iscoroutinefunction(business.bind):
            raise ValueError("app.business.application.bind must be synchronous")
        try:
            signature(business.bind).bind(None)
        except (TypeError, ValueError) as exc:
            raise ValueError("app.business.application.bind must accept a run") from exc
    if business.router is not None and not isinstance(business.router, APIRouter):
        raise ValueError("app.business.application.router must be an APIRouter")
    if business.database is not None and not isinstance(business.database, BusinessSchema):
        raise ValueError("app.business.application.database must be BusinessSchema")
