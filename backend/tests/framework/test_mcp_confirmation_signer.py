"""MCP-05 sender contracts checked at the token and catalog boundaries."""
import asyncio
import json
from contextlib import nullcontext
from dataclasses import FrozenInstanceError, replace
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock

import jwt
import pytest
from mcp.types import Tool

from app.bootstrap import application
from app.extensions import ConfirmationGrant, Owner, ReadOnly, RequireConfirmation, ToolAdapterSet, WriteOperation
from app.framework.agentscope.confirmation_signer import confirmation_grant
from app.framework.agentscope.policies import compile_policies
from app.framework.agentscope.tools import public_tools
from app.framework.tools.catalog import open_catalog
from app.framework.tools.mcp_transport import ContractChanged, MCPTransport
from app.framework.tools.nacos import Endpoint, parse_bindings
from app.framework.tools.static_mcp import load_static
from .test_tool_policies import key, preview

SECRET = "confirmation-tests-only-" * 2
WRITE = {"operation": "write", "writeContract": "mcp-05", "audience": "equipment",
         "receiptTool": "get_operation_receipt"}
OWNER = Owner(app_id="dispatch", kind="user", user_id="operator")


def test_signed_grant_matches_receiver_before_sdk_conversions(monkeypatch):
    monkeypatch.setenv("MCP_DELEGATION_SECRET", SECRET)
    signer = compile_policies(application).signer
    service = {"version": "1", "tools": "*", "issuer": "planner", "ttlSeconds": 90,
               "policies": {"ack": WRITE}}
    binding = parse_bindings(json.dumps({"plant": service}))["plant"]
    arguments = {"设备": "A08", "options": [1, True, {"remark": None, "count": 1.0}]}
    grant = confirmation_grant(binding, "ack", OWNER, "op-1", arguments)
    assert isinstance(grant, ConfirmationGrant)
    with pytest.raises(FrozenInstanceError):
        grant.tool = "repair"
    arguments.clear()
    token = asyncio.run(signer.sign(grant))
    claims = jwt.decode(token, SECRET, algorithms=["HS256"], issuer="planner", audience="equipment")
    issued, expires, jti = claims.pop("iat"), claims.pop("exp"), claims.pop("jti")
    assert type(issued) is type(expires) is int and expires - issued == 90
    raw = '{"options":[1,true,{"count":1.0,"remark":null}],"设备":"A08"}'
    assert claims == {
        "typ": "confirmation", "iss": "planner", "aud": "equipment", "sub": "operator",
        "app": "dispatch", "tool": "ack", "operation_id": "op-1", "decision": "approved",
        "args_digest": "sha256:" + sha256(raw.encode()).hexdigest(),
    }
    second = asyncio.run(signer.sign(grant))
    assert jti and jti != jwt.decode(second, SECRET, algorithms=["HS256"], audience="equipment")["jti"]
    assert SECRET not in repr(signer) and "operator" not in repr(grant)


RECEIPT = {"type": "object", "properties": {"operation_id": {"type": "string"}},
           "required": ["operation_id"]}
ADAPTER = ToolAdapterSet(operations={
    "write": WriteOperation(identify=key, describe=preview),
    "direct": WriteOperation(identify=key, confirmation="direct", low_risk=True),
    "query": ReadOnly(),
    "recheck": ReadOnly(recheck=lambda ctx, summary: None),
})


def discovery(tmp_path, source, listed, *, business=application, write=WRITE, receipt="query"):
    app = replace(business, tool_adapters=(ADAPTER,))
    policies = compile_policies(app)
    service = {"tools": ["ack", "get_operation_receipt", "status"], "modelTools": ["ack", "status"],
               "policies": {"ack": write, "status": {"operation": "query"},
                            "get_operation_receipt": {"operation": receipt}}}
    endpoint = Endpoint("https://plant.test/mcp", "streamable_http", {},
                        {tool.name: tool.input_schema for tool in listed})
    static = None
    if source == "static":
        path = tmp_path / "mcp.json"
        path.write_text(json.dumps({"plant": dict(service, url=endpoint.url, transport=endpoint.transport)}))
        static = load_static(path)
    registry = SimpleNamespace(
        namespace="test", configured=source == "nacos", watch_bindings=AsyncMock(), watch_service=AsyncMock(),
        read_bindings=AsyncMock(return_value=parse_bindings(json.dumps({"plant": dict(service, version="2.1")}))),
        resolve=AsyncMock(return_value=[endpoint]))
    return open_catalog(static_bindings=static, registry=nullcontext(registry),
                        transport=SimpleNamespace(list_tools=AsyncMock(return_value=listed)),
                        allow_tool=policies.allow_tool, validate_policy=policies.validate_remote)


def tools():
    return [Tool(name=name, input_schema={"type": "object", "properties": {}}) for name in ("ack", "status")] + [
        Tool(name="get_operation_receipt", input_schema=RECEIPT)]


@pytest.mark.parametrize("source", ["static", "nacos"])
@pytest.mark.parametrize("secret, enabled", [("", False), ("x" * 31 + " ", False), ("x" * 32, True)])
def test_only_confirmed_writes_require_signing_material(tmp_path, source, secret, enabled, monkeypatch):
    monkeypatch.setenv("MCP_DELEGATION_SECRET", secret)

    async def exercise():
        async with discovery(tmp_path, source, tools()) as catalog:
            run = await catalog.for_run("run")
            assert (("plant", "ack") in run.targets) is enabled
            names = {"status", "ack"} if enabled else {"status"}
            assert set(run.model_targets) == names
            assert {tool["name"] for tool in await public_tools(catalog)} == names
            assert ("plant", "get_operation_receipt") in run.targets

    asyncio.run(exercise())


@pytest.mark.parametrize("source", ["static", "nacos"])
@pytest.mark.parametrize("missing", [None, "writeContract", "receiptTool", "audience"])
def test_direct_writes_need_the_contract_even_without_a_signer(tmp_path, source, missing):
    write = dict(WRITE, operation="direct")
    if missing:
        del write[missing]

    async def exercise():
        async with discovery(tmp_path, source, tools(), write=write) as catalog:
            run = await catalog.for_run("run")
            assert (("plant", "ack") in run.targets) is (missing is None)
            assert ("ack" in run.model_targets) is (missing is None)
            assert run.model_available("status")

    asyncio.run(exercise())


@pytest.mark.parametrize("source", ["static", "nacos"])
@pytest.mark.parametrize("bad_schema", [
    None, {"type": "object"}, {"type": "object", "properties": {"operation_id": {"type": "string"}}},
    dict(RECEIPT, properties={"operation_id": {"type": "integer"}}),
    dict(RECEIPT, properties={"operation_id": {"type": "string", "maxLength": 3}}),
    dict(RECEIPT, required=["operation_id", "other"]),
])
def test_write_needs_discovered_receipt_accepting_operation_id(tmp_path, source, bad_schema, monkeypatch):
    monkeypatch.setenv("MCP_DELEGATION_SECRET", SECRET)
    listed = tools()[:-1]
    if bad_schema:
        listed.append(Tool(name="get_operation_receipt", input_schema=bad_schema))

    async def exercise():
        async with discovery(tmp_path, source, listed) as catalog:
            run = await catalog.for_run("run")
            assert ("plant", "ack") not in run.targets
            assert set(run.model_targets) == {"status"}

    asyncio.run(exercise())


@pytest.mark.parametrize("source", ["static", "nacos"])
@pytest.mark.parametrize("receipt", ["query", "recheck"])
def test_receipt_requires_effective_direct_read_access(tmp_path, source, receipt, monkeypatch):
    monkeypatch.setenv("MCP_DELEGATION_SECRET", SECRET)
    required = RequireConfirmation(("plant", "get_operation_receipt"), preview)
    business = replace(application, require_confirmation=(required,)) if receipt == "query" else application

    async def exercise():
        async with discovery(tmp_path, source, tools(), business=business, receipt=receipt) as catalog:
            run = await catalog.for_run("run")
            assert set(run.targets) == {("plant", "status"), ("plant", "get_operation_receipt")}
            assert set(run.model_targets) == {"status"}

    asyncio.run(exercise())


@pytest.mark.parametrize("source", ["static", "nacos"])
def test_write_checks_receipt_again_in_sending_session(tmp_path, source, monkeypatch):
    monkeypatch.setenv("MCP_DELEGATION_SECRET", SECRET)

    async def exercise():
        async with discovery(tmp_path, source, tools()) as catalog:
            run = await catalog.for_run("run")
            target = run.targets["plant", "ack"]
            listed = SimpleNamespace(tools=tools()[:-1], next_cursor=None)
            client = SimpleNamespace(list_tools=AsyncMock(return_value=listed))
            sender = MCPTransport()
            monkeypatch.setattr(sender, "connect", lambda endpoint: nullcontext(client))

            async def dispatch():
                pytest.fail("write signed after losing the receipt tool")

            with pytest.raises(ContractChanged):
                await sender.call(target.endpoint, "ack", {}, before_send=dispatch, received=None)
            await sender.aclose()

    asyncio.run(exercise())


def test_losing_static_receipt_revokes_old_writes_even_after_rediscovery(tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_DELEGATION_SECRET", SECRET)

    async def exercise():
        async with discovery(tmp_path, "static", tools()) as catalog:
            initial = await catalog.for_run("initial")
            assert initial.model_available("ack")
            catalog.contract_changed(initial.targets["plant", "get_operation_receipt"])
            assert not initial.model_available("ack")
            assert initial.model_available("status")
            assert ("plant", "ack") not in catalog.snapshot("paused").targets
            restored = await catalog.for_run("restored")
            assert restored.model_available("ack") and not initial.model_available("ack")

    asyncio.run(exercise())
