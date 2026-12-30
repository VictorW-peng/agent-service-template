import os
from dataclasses import replace

from agentscope.app.storage import AgentData

from app.business.access import build_access
from app.business.foundation_client import build_client
from app.extensions import Branding, BusinessApp, BusinessPrompts, ReadOnly, ToolAdapterSet


def build_application(*, include_tooling: bool = True) -> BusinessApp:
    if os.getenv("AGENT_LIGHT_ENABLED", "false") != "false":
        from app.business import light

        light.load_settings(os.environ)
    return _declaration(include_tooling=include_tooling)


def _declaration(*, include_tooling: bool) -> BusinessApp:
    light = os.getenv("AGENT_LIGHT_ENABLED", "false")
    if light not in ("true", "false"):
        raise ValueError("Invalid AGENT_LIGHT_ENABLED")
    if light == "true" and os.getenv("AGENT_BRIDGE_ENABLED") == "true":
        raise ValueError("AGENT_API_PREFIX conflicts with bridge and light mode")
    assistant = BusinessApp(
        tool_adapters=(ToolAdapterSet(operations={"query": ReadOnly()}),),
        agent=AgentData(name="assistant"),
        prompts=BusinessPrompts(instructions=("agent.md",)),
        branding=Branding(
            welcome="有什么可以帮你？",
            suggestions=("帮我起草一封工作邮件", "如何把一个复杂任务拆成可执行的步骤？"),
        ),
    )
    if light == "true":
        client = None
    else:
        client = build_client()
        if client is None:
            return assistant
    if include_tooling:
        from app.business.tooling import list_in_use_tooling

        assistant = replace(assistant, local_tools=(list_in_use_tooling,))
    return _with_client(assistant, client) if client is not None else assistant


def _with_client(assistant, client):
    assistant = replace(assistant, access=build_access(client))
    if not assistant.local_tools:
        return assistant

    from app.business.tooling import bind_tooling, list_in_use_tooling

    if list_in_use_tooling not in assistant.local_tools:
        return assistant
    ledger = bind_tooling(client)
    if assistant.bind is None:
        return replace(assistant, bind=ledger)

    def bind(run):
        hooks = assistant.bind(run)
        return replace(hooks, middlewares=(*ledger(run).middlewares, *hooks.middlewares))

    return replace(assistant, bind=bind)


def bind_application(business: BusinessApp, begin, prefix: str):
    from app.business import light

    from app.business.light_extensions import query

    settings = light.load_settings(os.environ, query=query)
    if prefix != "/api/agent":
        raise ValueError("AGENT_API_PREFIX must be /api/agent")
    # The host may select light mode after importing the default declaration.
    if business is application and business.database is None:
        business = _declaration(include_tooling=True)
    if business.database is light.schema:
        business = replace(business, database=None)
    client = light.LocalClient(settings, begin)
    bound = _with_client(business, client)

    async def verify_admin(transaction):
        await light.verify_admin(transaction)
        if getattr(settings, "xinjing", None) is not None:
            await light.verify_xinjing_admin(transaction, settings)

    return bound, light.build_router(settings), verify_admin


# Keep light settings validation inside create_app so production checks can identify the invalid key.
_template_application = _declaration(include_tooling=True)
application = _template_application
