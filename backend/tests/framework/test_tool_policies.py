import json
from dataclasses import replace
from inspect import signature
from unittest import TestCase

from app.bootstrap import application, create_app
from app.extensions import (
    OperationKey, Preview, ReadOnly, RequireConfirmation, WriteOperation, direct_tool, read_only_tools, tool_policy,
)
from app.framework.agentscope.policies import compile_policies


def preview(ctx):
    return Preview("Read", "alarm", {}, "View details")


def key(ctx):
    return OperationKey("repair", ctx.arguments["alarm"])


class PolicyTests(TestCase):
    def test_application_can_only_tighten_the_function_declaration(self):
        def lookup(alarm: str):
            return alarm

        original = signature(lookup)
        read_only_tools(lookup)
        self.assertEqual(original, signature(lookup))
        self.assertEqual("A1", lookup("A1"))

        @tool_policy(ReadOnly(confirmation="confirm", describe=preview))
        def costly():
            pass

        @tool_policy(WriteOperation(identify=key, describe=preview))
        def repair(alarm: str):
            pass

        @direct_tool(operation=WriteOperation(identify=key, low_risk=True, confirmation="direct"))
        def reserve(alarm: str):
            pass

        base = replace(application, local_tools=(lookup, costly, repair))
        strict = replace(base, require_confirmation=(RequireConfirmation(lookup, preview),
                                                      RequireConfirmation(reserve, preview)))
        first, second = compile_policies(base), compile_policies(strict)
        for fn, kind, default, tightened in (
            (lookup, "read", "direct", "confirm"), (costly, "read", "confirm", "confirm"),
            (repair, "write", "confirm", "confirm"), (reserve, "write", "direct", "confirm"),
        ):
            with self.subTest(fn=fn):
                self.assertEqual((kind, default), (first.for_local(fn).kind, first.for_local(fn).confirmation))
                self.assertEqual((kind, tightened), (second.for_local(fn).kind, second.for_local(fn).confirmation))
                self.assertIs(second.for_local(fn).describe, preview)
        self.assertNotIn(reserve, strict.local_tools)

    def test_malformed_or_conflicting_rules_fail_at_definition_or_startup(self):
        from app.extensions import ToolAdapterSet, ToolResultRule

        def lookup():
            return "ok"

        read_only_tools(lookup)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            tool_policy(ReadOnly())(lookup)

        async def identify(ctx):
            return key(ctx)

        class SyncReceipt:
            def classify(self, ctx, result):
                pass

            def lookup(self, subject, operation_id):
                return None

        for configure, field in [
            (lambda: WriteOperation(identify=key, confirmation="direct"), "low_risk"),
            (lambda: WriteOperation(identify=identify, describe=preview), "identify"),
            (lambda: WriteOperation(identify=key, describe=preview, receipt=SyncReceipt()), "receipt.lookup"),
            (lambda: ReadOnly(confirmation="confirm"), "describe"),
            (lambda: ReadOnly(confirmation="auto"), "confirmation"),
            (lambda: ReadOnly(recheck=lambda ctx: True), "recheck"),
            (lambda: direct_tool(operation="read")(lambda: None), "operation"),
            (lambda: direct_tool(operation=ReadOnly(), result=ToolResultRule())(lambda: None), "model"),
            (lambda: create_app(business=replace(application, local_tools=(lookup,),
                                                 require_confirmation=(RequireConfirmation(lookup),))), "describe"),
            (lambda: create_app(business=replace(application, tool_adapters=(
                ToolAdapterSet(operations={"read": ReadOnly()}),
                ToolAdapterSet(operations={"read": ReadOnly()})))), "duplicate"),
            (lambda: create_app(business=replace(application, tool_adapters=(
                ToolAdapterSet(results={"safe": ToolResultRule(model=lambda x: x)}),))), "accept"),
        ]:
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                configure()

    def test_missing_policy_blocks_both_callers_and_confirmed_tools_are_available(self):
        from app.extensions import DirectCallError, RunHooks
        from support.runs import model_stream, wait_confirmation, wait_run, with_model

        effects, outcomes = [], []

        def absent():
            effects.append("absent")

        @direct_tool()
        def undeclared():
            effects.append("direct")

        @direct_tool(operation=ReadOnly())
        def private():
            effects.append("private")

        @tool_policy(ReadOnly())
        def allowed():
            return "allowed"

        @tool_policy(ReadOnly(confirmation="confirm", describe=preview))
        def costly():
            effects.append("costly")

        def bind(run):
            async def saved(answer):
                for call, fn in ((run.call_local, absent), (run.call_direct, undeclared),
                                 (run.call_local, costly), (run.call_direct, private), (run.call_local, allowed)):
                    try:
                        outcomes.append(await call(fn))
                    except DirectCallError as exc:
                        outcomes.append(exc.kind)
            return RunHooks(after_saved=saved)

        business = replace(application, bind=bind, local_tools=(absent, allowed, costly),
                           require_confirmation=(RequireConfirmation(private, preview),))
        with with_model(lambda request: model_stream({"content": "ok"}, "stop"), business=business) as client:
            names = [item["name"] for item in client.get("/api/app").json()["tools"]]
            rid = client.post("/api/runs", json={"input": "go"}).json()["run_id"]
            cid = None
            for expected in ([], ["costly"]):
                cid = wait_confirmation(client, rid, previous=cid)["confirmation_id"]
                self.assertEqual(effects, expected)
                response = client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"})
                self.assertEqual(response.status_code, 200)
            self.assertEqual(wait_run(client, rid)["status"], "completed")
        self.assertEqual(names, ["allowed", "costly"])
        self.assertEqual(effects, ["costly", "private"])
        self.assertEqual(outcomes, ["denied", "denied", None, None, "allowed"])

    def test_two_applications_project_independent_views_of_shared_direct_tool(self):
        from app.extensions import ToolResultRule
        from support.runs import find_first, model_stream, replay, wait_run, with_model

        summary = ToolResultRule(model=lambda run, value: "summary", public="same")
        details = ToolResultRule(model=lambda run, value: value["detail"], public="same")

        @direct_tool(operation=ReadOnly(), result=summary)
        def alarm():
            return {"detail": "detail", "secret": "private-value"}

        base = replace(application, local_tools=(alarm,))
        other = replace(base, tool_results={alarm: details})
        for business, expected in ((base, "summary"), (other, "detail"), (base, "summary")):
            requests = []

            @find_first("alarm")
            def respond(request):
                requests.append(request.content)
                if len(requests) == 1:
                    call = dict(index=0, id="a", type="function", function=dict(name="alarm", arguments="{}"))
                    return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
                return model_stream({"content": "ok"}, "stop")

            with with_model(respond, business=business) as client:
                ids = client.post("/api/runs", json={"input": "go"}).json()
                run = wait_run(client, ids["run_id"])
                self.assertEqual(run["tools"][0]["output"], expected)
                self.assertIn(expected.encode(), requests[-1])
                self.assertNotIn("private-value", str((run, requests, replay(client, ids["session_id"]))))

    def test_remote_configuration_needs_known_aliases_and_an_explicit_operation(self):
        from app.extensions import ToolAdapterSet, ToolResultRule
        from app.framework.tools.nacos import Binding
        from app.framework.tools.declarations import PolicyRef
        from support.mcp import Registry, catalog_factory, endpoint
        from support.runs import find_first, model_stream, replay, wait_run, with_model
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from mcp.types import CallToolResult, Tool
        from app.extensions import RunHooks
        from app.framework.tools.mcp_transport import ToolCallError

        remote = endpoint("plant", "alarm", "missing", "repair", "submit", "receipt")
        remote.schemas["receipt"] = {"type": "object", "properties": {"operation_id": {"type": "string"}},
                                     "required": ["operation_id"]}
        listed = [Tool(name=name, input_schema=schema, annotations={"readOnlyHint": True})
                  for name, schema in remote.schemas.items()]
        requests, sent, denied = [], [], []

        async def call(endpoint, name, arguments, *, before_send, received):
            await before_send()
            sent.append(name)
            result = CallToolResult(content=[], structured_content={"private": "raw-value", "total": 4})
            received(result)
            return result

        @find_first("alarm")
        def respond(request):
            requests.append(request.content)
            if len(requests) == 1:
                fn = dict(name="alarm", arguments=json.dumps({"id": 1}))
                tool = dict(index=0, id="alarm-1", type="function", function=fn)
                return model_stream({"role": "assistant", "tool_calls": [tool]}, "tool_calls")
            return model_stream({"content": "ok"}, "stop")

        def bind(run):
            async def saved(answer):
                for name in ("missing", "repair", "submit"):
                    try:
                        await run.call_mcp("plant", name, {"id": 1})
                    except ToolCallError as exc:
                        denied.append(exc.kind)
            return RunHooks(after_saved=saved)

        transport = SimpleNamespace(list_tools=AsyncMock(return_value=listed), call=call)
        binding = Binding("plant", "v1", None, frozenset({"alarm", "missing", "repair", "submit"}), "Plant",
                          policies={"alarm": PolicyRef("query", "summary"), "repair": PolicyRef("write"),
                                    "submit": PolicyRef("write", write_contract="mcp-05", audience="plant",
                                                        receipt_tool="receipt"),
                                    "receipt": PolicyRef("query")})
        registry = Registry("tools", {"tools": {"plant": binding}}, {"plant/v1": [remote]})
        factory = catalog_factory(registry, transport=transport)
        summary = ToolResultRule(model=lambda run, raw: {"count": raw.structured_content["total"]}, public="same")
        adapter = ToolAdapterSet(operations={"query": ReadOnly(), "write": WriteOperation(identify=key, describe=preview)},
                                 results={"summary": summary})
        business = replace(application, tool_adapters=(adapter,), bind=bind)
        with self.assertRaisesRegex(ValueError, "operation"), with_model(
                None, business=replace(application, tool_adapters=()), catalog_factory=factory):
            self.fail("unregistered alias")
        with with_model(respond, catalog_factory=factory, business=business) as client:
            tools = client.portal.call(client.app.state.catalog.for_run, "test")
            self.assertEqual(set(tools.targets), {("plant", "alarm"), ("plant", "receipt")})
            self.assertEqual(set(tools.model_targets), {"alarm"})
            self.assertEqual([t["name"] for t in client.get("/api/app").json()["tools"]], ["alarm"])
            ids = client.post("/api/runs", json={"input": "go"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["tools"][0]["output"], {"count": 4})
            self.assertEqual(sent, ["alarm"])
            self.assertEqual(denied, ["denied"] * 3)
            self.assertNotIn("raw-value", str((run, requests, replay(client, ids["session_id"]))))


def test_skill_policy_and_projection_are_bound_to_specific_script(tmp_path):
    from app.extensions import ToolAdapterSet, ToolResultRule
    from support.runs import find_response, model_stream, wait_confirmation, wait_run, with_model
    from .test_skill_scripts import args, scripts, enable, invoke, TOOL

    folder = scripts(tmp_path)
    for script in ("base.py", "detail.py", "costly.py"):
        (folder / script).write_text('print(\'{"model":"private","detail":"item"}\')')
    enable(tmp_path, dict(name="one", allow_scripts=True, operation="query", result="summary", scripts={
        "detail.py": {"result": "details"}, "costly.py": {"operation": "costly"},
    }))
    adapter = ToolAdapterSet(
        operations={"query": ReadOnly(), "costly": ReadOnly(confirmation="confirm", describe=preview)},
        results={"summary": ToolResultRule(model=lambda run, raw: "one", public="same"),
                 "details": ToolResultRule(model=lambda run, raw: raw["detail"], public="same")})
    steps = [find_response(skills=("one",)), invoke("Skill", skill="one"),
             invoke(TOOL, **args("base.py")), invoke(TOOL, **args("detail.py")), invoke(TOOL, **args("costly.py")),
             model_stream({"content": "ok"}, "stop")]
    with with_model(lambda request: steps.pop(0), business=replace(application, tool_adapters=(adapter,)),
                    AGENT_SKILLS_DIR=str(tmp_path)) as client:
        rid = client.post("/api/runs", json={"input": "check"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        assert client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).status_code == 200
        run = wait_run(client, rid)
    assert [tool["status"] for tool in run["tools"]] == ["success"] * 3
    assert [tool["output"] for tool in run["tools"]] == ["one", "item", "one"]
    assert "private" not in str(run)


def test_skill_startup_rejects_unknown_alias_and_invalid_confirmation_selector(tmp_path):
    import pytest
    from app.extensions import SkillScripts
    from support.runs import with_model
    from .test_local_skills import enable

    enable(tmp_path, dict(name="one", allow_scripts=True, result="private-alias"))
    with pytest.raises(ValueError, match=r"enabled.json.*result") as raised:
        with with_model(None, AGENT_SKILLS_DIR=str(tmp_path)):
            pytest.fail("missing alias")
    assert "private-alias" not in str(raised.value)
    for target in (SkillScripts(name="one", script="../elsewhere.py"), lambda: None, ("", "tool"), []):
        with pytest.raises(ValueError, match="require_confirmation"):
            create_app(business=replace(application, require_confirmation=(RequireConfirmation(target, preview),)))


def test_disabling_script_on_manifest_change_does_not_disable_the_skill(tmp_path):
    from support.runs import find_response, model_stream, with_model
    from .test_skill_scripts import scripts, enable, invoke, ask, TOOL

    marker = tmp_path / "launched"
    folder = scripts(tmp_path)
    (folder / "run.py").write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\nprint('{{}}')")
    entry = dict(name="one", allow_scripts=True, operation="query")
    enable(tmp_path, entry)
    requests = []

    def respond(request):
        requests.append({entry["function"]["name"] for entry in json.loads(request.content).get("tools", [])})
        return steps.pop(0)

    with with_model(respond, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        for override in ({"scripts": {"run.py": {"operation": "unregistered"}}}, {"operation": None}):
            enable(tmp_path, entry | override)
            steps = [find_response(skills=("one",)), invoke("Skill", skill="one"),
                     invoke(TOOL, skill="one", script="run.py", arguments={}), model_stream({"content": "ok"}, "stop")]
            run = ask(client, "read")
            assert run["status"] == "completed"
            assert "read_skill_file" in requests[-1]
            assert TOOL not in requests[-1]
            assert not marker.exists()


def test_signer_must_expose_async_sign_method():
    import pytest
    from types import SimpleNamespace

    for invalid in (object(), SimpleNamespace(sign=lambda grant: "value")):
        with pytest.raises(ValueError, match="confirmation_signer.sign"):
            create_app(business=replace(application, confirmation_signer=invalid))


def test_declaring_policy_later_does_not_change_the_already_created_application():
    from support.runs import with_model

    @direct_tool()
    def unregistered():
        return "private"

    def initial():
        return "ok"

    business = replace(application, local_tools=(initial, unregistered))
    with with_model(None, business=business) as original:
        read_only_tools(initial)
        assert original.get("/api/app").json()["tools"] == []
    with with_model(None, business=business) as updated:
        assert [t["name"] for t in updated.get("/api/app").json()["tools"]] == ["initial"]


def test_script_confirmation_requires_a_preview_even_when_inheriting_package_default(tmp_path):
    import pytest
    from app.extensions import SkillScripts
    from support.runs import with_model
    from .test_skill_scripts import scripts, enable

    (scripts(tmp_path) / "run.py").write_text("pass")
    enable(tmp_path, dict(name="one", allow_scripts=True, operation="query"))
    target = SkillScripts(name="one", script="run.py")
    business = replace(application, require_confirmation=(RequireConfirmation(target),))
    with pytest.raises(ValueError, match="describe"):
        with with_model(None, business=business, AGENT_SKILLS_DIR=str(tmp_path)):
            pytest.fail("missing script confirmation preview")


def test_skill_switch_after_selection_never_runs_new_code_from_old_choice(tmp_path):
    from support.runs import find_response, model_stream, with_model
    from .test_local_skills import package
    from .test_skill_scripts import args, enable, invoke, ask, TOOL

    marker = tmp_path / "version"
    for version in ("r1", "r2"):
        folder = package(tmp_path, "one", release=version) / "scripts"
        folder.mkdir()
        (folder / "run.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).write_text({version!r})\nprint('{{\"model\":\"ok\"}}')")
    entry = dict(name="one", allow_scripts=True, operation="query")
    enable(tmp_path, entry | {"release": "r1"})
    steps = [find_response(skills=("one",)), invoke("Skill", skill="one"),
             invoke(TOOL, **args()), model_stream({"content": "ok"}, "stop")]

    def respond(request):
        if len(steps) == 2:
            enable(tmp_path, entry | {"release": "r2"})
        return steps.pop(0)

    with with_model(respond, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        run = ask(client, "execute")
    assert run["status"] == "completed"
    assert marker.read_text() == "r1"
