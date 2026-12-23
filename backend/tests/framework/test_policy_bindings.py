"""Trusted deployment metadata used by MCP and Skill snapshots."""
import asyncio
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp.types import Tool

from app.framework.tools.catalog import open_catalog
from app.framework.tools.nacos import Endpoint, parse_bindings
from app.framework.tools.static_mcp import load_static


def static_file(tmp_path, **fields):
    path = tmp_path / "services.json"
    service = {"url": "https://plant.test/mcp", "transport": "streamable_http",
               "tools": ["repair", "receipt"], **fields}
    path.write_text(json.dumps({"plant": service}), encoding="utf-8")
    return path


def test_static_binding_keeps_immutable_policy_and_signing_configuration(tmp_path):
    policies = {"repair": {"operation": "request", "result": "summary", "writeContract": "mcp-05",
                           "audience": "equipment", "receiptTool": "receipt"}}
    path = static_file(tmp_path, policies=policies, issuer="planning", ttlSeconds=60)
    binding, _ = load_static(path)["plant"]
    ref = binding.policies["repair"]
    assert (ref.operation, ref.result) == ("request", "summary")
    assert (ref.write_contract, ref.audience, ref.receipt_tool) == ("mcp-05", "equipment", "receipt")
    assert (binding.issuer, binding.ttl_seconds) == ("planning", 60)
    assert "receipt" not in binding.policies
    with pytest.raises(TypeError):
        binding.policies["receipt"] = ref


@pytest.mark.parametrize("fields", [
    {"issuer": None}, {"ttlSeconds": True}, {"ttlSeconds": 0}, {"ttlSeconds": 3601},
    {"policies": []}, {"policies": {"repair": None}},
    {"policies": {"*": {"operation": "private"}}},
    {"policies": {"other": {"operation": "private"}}},
    {"policies": {"repair": {"writeContract": "private"}}},
    {"policies": {"repair": {"operation": " "}}},
    {"policies": {"repair": {"result": 3}}},
    {"policies": {"repair": {"receiptTool": ""}}},
    {"policies": {"repair": {"script": "private"}}},
])
def test_invalid_static_declarations_identify_location_without_values(tmp_path, fields):
    with pytest.raises(ValueError, match="service entry 1: (policies|issuer|ttlSeconds)") as failure:
        load_static(static_file(tmp_path, **fields))
    assert "private" not in str(failure.value)


def test_nacos_wildcard_only_binds_explicit_policy_names():
    service = {"version": "2.1", "tools": "*", "policies": {"status": {"operation": "query"}}}
    binding = parse_bindings(json.dumps({"plant": service}))["plant"]
    assert binding.version == "2.1" and binding.tools is None
    assert binding.policies["status"].operation == "query"
    assert "repair" not in binding.policies
    assert (binding.issuer, binding.ttl_seconds) == ("agent-service-template", 300)


def discovery(service, **options):
    endpoint = Endpoint("https://plant.test/mcp", "streamable_http", {}, {
        "status": {"type": "object", "properties": {"operation_id": {"type": "string"}},
                   "required": ["operation_id"]},
        "repair": {"type": "object"},
    })
    registry = SimpleNamespace(
        namespace="test", configured=True,
        watch_bindings=AsyncMock(), watch_service=AsyncMock(),
        read_bindings=AsyncMock(side_effect=lambda: parse_bindings(
            service if isinstance(service, str) else json.dumps({"plant": service}))),
        resolve=AsyncMock(return_value=[endpoint]))
    listed = [Tool(name=name, input_schema=schema) for name, schema in endpoint.schemas.items()]
    transport = SimpleNamespace(list_tools=AsyncMock(return_value=listed))
    return open_catalog(registry=nullcontext(registry), transport=transport, **options)


def test_discovery_filters_disabled_tools_for_both_callers():
    service = {"version": "2.1", "tools": "*", "policies": {"status": {"operation": "query"}}}

    async def exercise():
        async with discovery(service, allow_tool=lambda binding, name: name in binding.policies) as catalog:
            run = await catalog.for_run("run")
            assert set(run.targets) == {("plant", "status")}
            assert set(run.model_targets) == {"status"}

    asyncio.run(exercise())


def validate_alias(binding, name, ref):
    if ref.operation not in {"query", "confirm"}:
        raise ValueError("unknown operation")


@pytest.mark.parametrize("bad", [{"operation": "private"}, {"operation": 9}, {"result": []}])
def test_nacos_startup_rejects_invalid_declaration_before_use(bad):
    service = {"version": "2.1", "tools": "*", "policies": {"status": bad}}

    async def exercise():
        with pytest.raises(ValueError, match="nacos service entry 1: policies entry 1") as failure:
            async with discovery(service, validate_policy=validate_alias):
                pytest.fail("startup accepted invalid deployment policy")
        assert "private" not in str(failure.value)

    asyncio.run(exercise())


@pytest.mark.parametrize("new_ref", [{"operation": "confirm"}, {"operation": "private"}, {"operation": 9}])
def test_nacos_change_invalidates_old_choice_without_affecting_neighbor(new_ref, caplog):
    policies = {"status": {"operation": "query"}, "repair": {"operation": "query"}}
    service = {"version": "2.1", "tools": "*", "policies": policies}

    async def exercise():
        async with discovery(service, validate_policy=validate_alias) as catalog:
            before = await catalog.for_run("before")
            assert before.model_available("repair")
            policies["repair"] = new_ref
            after = await catalog.for_run("after")
            assert not before.model_available("repair")
            assert before.model_available("status")
            enabled = new_ref["operation"] == "confirm"
            assert (("plant", "repair") in after.targets) is enabled
            assert ("repair" in after.model_targets) is enabled
            assert after.model_available("status")
            policies["repair"] = {"operation": "query"}
            restored = await catalog.for_run("restored")
            assert restored.model_available("repair")
            assert not before.model_available("repair")

    asyncio.run(exercise())
    assert "private" not in caplog.text


def test_script_overrides_are_fixed_per_snapshot_and_cannot_enable_scripts(tmp_path):
    from app.framework.agentscope.skills.catalog import open_skills
    from .test_local_skills import enable, package

    folder = package(tmp_path, "plant", release="r1")
    (folder / "scripts" / "ops").mkdir(parents=True)
    (folder / "scripts" / "ops" / "repair.py").write_text("pass", encoding="utf-8")
    entry = {"name": "plant", "release": "r1", "operation": "query", "result": "summary",
             "scripts": {"ops/repair.py": {"operation": "confirm"}}}
    enable(tmp_path, entry)

    async def exercise():
        async with open_skills(tmp_path, "before", app_id="test") as before:
            entry.update(allow_scripts=True, scripts={"ops/repair.py": {"result": "detail"}})
            enable(tmp_path, entry)
            async with open_skills(tmp_path, "after", app_id="test") as after:
                old, new = before.packages["plant"], after.packages["plant"]
                assert not old.allow_scripts and new.allow_scripts
                assert old.policy_for("status.py").operation == "query"
                first = old.policy_for("ops/repair.py")
                second = new.policy_for("ops/repair.py")
                assert (first.operation, first.result) == ("confirm", "summary")
                assert (second.operation, second.result) == ("query", "detail")

    asyncio.run(exercise())


@pytest.mark.parametrize("bad", [
    {"scripts": {"../outside.py": {"operation": "query"}}},
    {"scripts": {"ops//repair.py": {"operation": "query"}}},
    {"scripts": {"repair.py": {"operation": "private"}}},
    {"scripts": {"repair.py": {"result": None}}},
    {"scripts": []},
    {"operation": "private"},
])
def test_invalid_skill_policy_fails_startup_without_echoing_values(tmp_path, bad):
    from app.framework.agentscope.skills.catalog import validate_skill_policies
    from .test_local_skills import enable

    enable(tmp_path, {"name": "plant", **bad})
    with pytest.raises(ValueError, match="enabled.json entry 1") as failure:
        validate_skill_policies(tmp_path, validate_alias)
    assert "private" not in str(failure.value)


@pytest.mark.parametrize("bad", [{"operation": "private"}, {"operation": 9}])
def test_invalid_script_override_never_inherits_more_permissive_default(tmp_path, bad, caplog):
    from app.framework.agentscope.skills.catalog import open_skills
    from .test_local_skills import enable, package

    package(tmp_path, "plant")
    enable(tmp_path, {"name": "plant", "operation": "query", "allow_scripts": True, "scripts": {"repair.py": bad}})

    async def exercise():
        async with open_skills(tmp_path, "run", app_id="test", validate_policy=validate_alias) as snapshot:
            plant = snapshot.packages["plant"]
            assert plant.policy_for("repair.py").operation is None
            assert plant.policy_for("status.py").operation == "query"

    asyncio.run(exercise())
    assert "invalid_policy" in caplog.text
    assert "private" not in caplog.text


def test_duplicate_nacos_reference_does_not_silently_choose_last_rule():
    bindings = parse_bindings('''{"plant": {"version": "2.1", "tools": "*", "policies": {
        "repair": {"operation": "confirm", "operation": "query"}, "status": {"operation": "query"}
    }}}''')
    assert set(bindings["plant"].policies) == {"status"}
    assert bindings["plant"].invalid_policies == {"repair"}
    assert "policies entry 1" in bindings.errors[0]


@pytest.mark.parametrize("key", ["MCP_DELEGATION_SECRET", "MCP_delegation_secret"])
def test_signing_secret_is_never_an_endpoint_header(tmp_path, monkeypatch, key):
    monkeypatch.setenv(key, "test-value")
    fields = {"headersFromEnv": {"Authorization": key}, "credentialOrigin": "https://plant.test"}
    with pytest.raises(ValueError, match="headersFromEnv"):
        load_static(static_file(tmp_path, **fields))
    assert not parse_bindings(json.dumps({"plant": {"version": "2.1", "tools": "*", **fields}}))


def test_unreadable_nacos_declaration_is_distinct_from_registry_outage():
    async def exercise():
        with pytest.raises(ValueError, match="invalid binding configuration"):
            async with discovery('{"plant":{"policies":{'):
                pytest.fail("bad configuration was treated like an unavailable registry")

    asyncio.run(exercise())


def test_invalid_signing_update_preserves_unrelated_queries():
    service = {"version": "2.1", "tools": "*", "policies": {
        "status": {"operation": "query"},
        "repair": {"operation": "confirm", "writeContract": "mcp-05", "receiptTool": "status", "audience": "plant"},
    }}

    async def exercise():
        async with discovery(service, validate_policy=validate_alias) as catalog:
            before = await catalog.for_run("before")
            assert before.model_available("repair")
            service["ttlSeconds"] = 3601
            after = await catalog.for_run("after")
            assert not before.model_available("repair")
            assert before.model_available("status")
            assert set(after.targets) == {("plant", "status")}

    asyncio.run(exercise())


def test_startup_exposes_effective_script_policies_for_application_tightening(tmp_path):
    from app.framework.agentscope.skills.catalog import validate_skill_policies
    from .test_local_skills import enable

    assert validate_skill_policies(tmp_path, validate_alias) == {}
    enable(tmp_path, {"name": "plant", "operation": "query", "result": "summary",
                      "scripts": {"repair.py": {"operation": "confirm"}}})
    default, overrides = validate_skill_policies(tmp_path, validate_alias)["plant"]
    assert default.operation == "query"
    assert (overrides["repair.py"].operation, overrides["repair.py"].result) == ("confirm", "summary")
