"""An MCP session boundary for exercising writes through the real Agent API."""
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from mcp.types import Tool

from app.bootstrap import application
from app.extensions import AccessPolicy, OperationKey, Permit, Preview, ReadOnly, ToolAdapterSet, WriteOperation
from app.framework.tools.declarations import PolicyRef
from app.framework.tools.nacos import Binding
from support.access import TestAccess
from support.mcp import Registry, catalog_factory, endpoint
from support.runs import model_stream, with_model


async def delegate(login, target):
    if target.kind == "tool":
        return Permit(scope_ref="plant", delegation="grant-" + target.source[-1])
    return Permit()


def identify(ctx):
    return OperationKey("alarm", str(ctx.arguments["id"]))


def describe(ctx):
    return Preview("确认报警", str(ctx.arguments["id"]), {}, "更新确认状态")


@contextmanager
def write_agent(bind, call_tool, *, signer=None, decide=delegate, source="static", operation=None,
                respond=None, connections=None, receipt_schema=None):
    service = endpoint("equipment", "ack")
    service.schemas["get_operation_receipt"] = receipt_schema or {
        "type": "object", "properties": {"operation_id": {"type": "string"}}, "required": ["operation_id"],
    }
    version = "1" if source == "nacos" else None
    binding = Binding("equipment", version, frozenset(service.schemas), frozenset({"ack"}), "设备", policies={
        "ack": PolicyRef(operation="ack", write_contract="mcp-05", audience="plant", receipt_tool="get_operation_receipt"),
        "get_operation_receipt": PolicyRef(operation="read"),
    })
    fixed = {"equipment": (binding, service)} if version is None else {}
    registry = Registry("plant", {"plant": {} if fixed else {"equipment": binding}}, {"equipment/1": [service]})
    catalog = catalog_factory(registry, static_bindings=fixed)

    @asynccontextmanager
    async def connect(endpoint):
        async def list_tools(cursor):
            tools = [Tool(name=n, input_schema=schema) for n, schema in service.schemas.items()]
            return SimpleNamespace(tools=tools, next_cursor=None)
        if connections is not None:
            connections.append(endpoint)
        try:
            yield SimpleNamespace(list_tools=list_tools, session=SimpleNamespace(call_tool=call_tool))
        finally:
            if connections is not None:
                connections.remove(endpoint)

    access = TestAccess()
    adapter = ToolAdapterSet(operations={
        "ack": operation or WriteOperation(identify=identify, describe=describe), "read": ReadOnly(),
    })
    app = replace(application, bind=bind, access=AccessPolicy(resolve=access.resolve, decide=decide),
                  tool_adapters=(adapter,), confirmation_signer=signer)
    model = respond or (lambda request: model_stream({"content": "analysis"}, "stop"))
    with patch("app.framework.tools.mcp_transport.MCPTransport.connect", staticmethod(connect)):
        with with_model(model, business=app, catalog_factory=catalog, AGENT_AUTH_MODE="required",
                        MCP_DELEGATION_SECRET="fixture-only-" * 3) as client:
            client.headers.update(access.headers("alice"))
            yield client
