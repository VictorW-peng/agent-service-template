"""Real SDK calls to reviewed local Python packages with a scripted model."""
import json
from dataclasses import FrozenInstanceError, replace

import pytest

from app.bootstrap import application
from app.extensions import ReadOnly, RunHooks, ToolResultRule, tool_policy
from support.runs import find_first, find_response, model_stream, replay, wait_confirmation, with_model
from support.tool_audit import audit_rows
from .test_context_readback import invoke
from .test_context_window import ask
from .test_local_skills import batch, enable, names, package


def test_windows_job_releases_both_handles_if_assignment_fails(monkeypatch):
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock
    from app.framework.agentscope.skills.process import windows_job

    api, jobs = Mock(), Mock(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE=1)
    jobs.QueryInformationJobObject.return_value = {"BasicLimitInformation": {"LimitFlags": 0}}
    jobs.AssignProcessToJobObject.side_effect = OSError("process exited")
    monkeypatch.setitem(sys.modules, "win32api", api)
    monkeypatch.setitem(sys.modules, "win32con", SimpleNamespace(PROCESS_SET_QUOTA=1, PROCESS_TERMINATE=2))
    monkeypatch.setitem(sys.modules, "win32job", jobs)

    with pytest.raises(OSError, match="process exited"):
        windows_job(123)
    api.OpenProcess.return_value.Close.assert_called_once_with()
    jobs.CreateJobObject.return_value.Close.assert_called_once_with()


def test_script_declarations_and_receipts_are_frozen():
    from app.extensions import RunResult, ScriptReceipt, SkillScripts

    receipt = ScriptReceipt(invocation_id="i", skill="one", script="run.py", status="success",
                            model_complete=True, output_status="hidden")
    receipts = [receipt]
    result = RunResult(answer="ok", script_receipts=receipts)
    receipts.clear()
    assert RunResult().script_receipts == ()
    assert result.script_receipts == (receipt,)
    with pytest.raises(FrozenInstanceError):
        receipt.status = "error"
    key = SkillScripts(name="one")
    with pytest.raises(ValueError, match="selector"):
        with with_model(None, business=replace(application, tool_results={key: ToolResultRule()})):
            pytest.fail("Accepted missing selector")


TOOL = "run_skill_script"


def executable(name):
    return dict(name=name, allow_scripts=True, operation="query")


def scripts(tmp_path, name="one"):
    folder = package(tmp_path, name) / "scripts"
    folder.mkdir()
    return folder


def args(script="run.py", skill="one", **arguments):
    return dict(skill=skill, script=script, arguments=arguments)


def write_script_app(tmp_path, *, bind=None):
    from app.extensions import OperationKey, Preview, ToolAdapterSet, WriteEvidence, WriteOperation

    marker = tmp_path / "executed"
    folder = scripts(tmp_path)
    for name in ("run.py", "read.py"):
        (folder / name).write_text(f"""import json, os, sys
from pathlib import Path
with Path({str(marker)!r}).open('a') as stream:
    print(json.dumps([Path(__file__).name, os.getenv('AGENT_OPERATION_ID'), json.load(sys.stdin)]), file=stream)
print('{{"accepted": true, "model": "ok"}}')
""")
    enable(tmp_path, dict(executable("one"), scripts={"run.py": {"operation": "repair"}}))

    class Receipt:
        def classify(self, context, result):
            return WriteEvidence("completed" if result["accepted"] else "rejected", "repair")

    repair = WriteOperation(identify=lambda ctx: OperationKey("repair", "A08"),
                            describe=lambda ctx: Preview("报修", "A08", {}, "创建工单"), receipt=Receipt())
    adapters = (*application.tool_adapters, ToolAdapterSet(operations={"repair": repair}))
    return replace(application, tool_adapters=adapters, bind=bind), marker


def test_approved_write_script_receives_its_operation_id_only_in_its_environment(tmp_path):
    from support.runs import wait_run

    business, marker = write_script_app(tmp_path)
    steps = [find_response(skills=("one",)), invoke("Skill", skill="one"), invoke(TOOL, **args()),
             invoke(TOOL, **args("read.py")), model_stream({"content": "done"}, "stop")]
    with with_model(lambda _: steps.pop(0), business=business, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        rid = client.post("/api/runs", json={"input": "execute"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        assert not marker.exists()
        assert client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).is_success
        run = wait_run(client, rid)
        assert run["status"] == "completed", run
        write, read = audit_rows(client)
        assert write["operation_id"] and write["upstream_state"] == "completed"
        assert read["operation_id"] is None
        assert [json.loads(line) for line in marker.read_text().splitlines()] == [
            ["run.py", write["operation_id"], {}], ["read.py", None, {}],
        ]


def test_approval_does_not_release_replaced_script_in_private_snapshot(tmp_path):
    from support.runs import wait_run

    work = tmp_path / "work"
    business, marker = write_script_app(tmp_path / "skills")
    steps = [find_response(skills=("one",)), invoke("Skill", skill="one"), invoke(TOOL, **args()),
             model_stream({"content": "done"}, "stop")]
    with with_model(lambda _: steps.pop(0), business=business, AGENT_SKILLS_DIR=str(tmp_path / "skills"),
                    AGENT_WORKSPACE_DIR=str(work)) as client:
        rid = client.post("/api/runs", json={"input": "execute"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        script, = (work / ".skill-runs").rglob("run.py")
        script.write_text(script.read_text() + "\n# replacement\n")
        assert client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).is_success
        assert wait_run(client, rid)["status"] == "completed"
        row, = audit_rows(client)
        assert (row["dispatch"], row["reason"]) == ("not_sent", "changed")
        assert not marker.exists()


@pytest.mark.parametrize("reason", ["rejected", "expired"])
def test_refused_script_blocks_followup_writes_but_allows_readonly_archival_query(tmp_path, monkeypatch, reason):
    import asyncio
    from app.extensions import OperationNotExecuted
    from support.runs import wait_run

    requests, receipts, archive, launches = [], [], [], []
    create = asyncio.create_subprocess_exec

    async def observe(*args, **kwargs):
        if any(str(arg).endswith("bootstrap_script.py") for arg in args):
            launches.append(args[-1].name)
        return await create(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", observe)

    def bind(run):
        async def save(result):
            receipts.extend(result.script_receipts)
            async with run.transaction(readonly=True) as conn:
                archive.append((await conn.exec_driver_sql("SELECT 1")).scalar_one())
            try:
                async with run.transaction():
                    archive.append("write")
            except OperationNotExecuted as exc:
                archive.append(exc.kind)
                raise

        return RunHooks(after_result=save)

    business, marker = write_script_app(tmp_path, bind=bind)
    steps = [find_response(skills=("one",)), invoke("Skill", skill="one"), invoke(TOOL, **args()),
             invoke(TOOL, **args()), invoke(TOOL, **args("read.py")), model_stream({"content": "analysis"}, "stop")]

    def respond(request):
        requests.append(json.loads(request.content))
        return steps.pop(0)

    with with_model(respond, business=business, AGENT_SKILLS_DIR=str(tmp_path),
                    AGENT_CONFIRMATION_TIMEOUT_SECONDS="1" if reason == "expired" else "30") as client:
        rid = client.post("/api/runs", json={"input": "execute"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        if reason == "rejected":
            assert client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "reject"}).is_success
        run = wait_run(client, rid)
        assert run["status"] == "failed" and run["answer"] == "analysis"
        assert client.get("/api/sessions/" + run["session_id"]).json()["context_head_run_id"] is None
        assert archive == [1, "write_blocked"]
        assert [item.status for item in receipts] == ["error", "error", "success"]
        assert [row["dispatch"] for row in audit_rows(client)] == ["not_sent", "not_sent", "dispatched"]
        assert launches == ["read.py"]
        assert json.loads(marker.read_text()) == ["read.py", None, {}]
        assert ("用户已拒绝" if reason == "rejected" else "确认已过期") in str(requests[3])
        assert "本轮已禁止" in str(requests[4])


def test_reject_unapproved_calls_before_launch(tmp_path):
    from agentscope.middleware import MiddlewareBase
    from agentscope.tool import ToolChoice

    marker = tmp_path / "launched"
    body = f"from pathlib import Path\nPath({str(marker)!r}).touch()"
    for name in ("one", "two", "preview"):
        root = scripts(tmp_path, name)
        (root / "run.py").write_text(body)
    first = tmp_path / "one/scripts"
    (first / "run.txt").write_text(body)
    (first / "bad.py").write_text(body)
    (first / "bad.schema.json").write_text('{"type":"object"}')
    (first / "external.py").write_text(body)
    (first / "external.schema.json").write_text(json.dumps({
        "type": "object", "additionalProperties": False, "properties": {"x": {"$ref": "https://test.invalid/x"}}}))
    (first / "numbers.py").write_text(body)
    (first / "numbers.schema.json").write_text(json.dumps({
        "type": "object", "additionalProperties": False, "properties": {"x": {}}}))
    for name, dialect in (("old", "http://json-schema.org/draft-07/schema#"),
                          ("new", "https://json-schema.org/draft/2020-12/schema")):
        (first / f"{name}.py").write_text(body)
        (first / f"{name}.schema.json").write_text(json.dumps({
            "$schema": dialect, "$ref": "#/definitions/open", "definitions": {"open": {"type": "object"}},
            "type": "object", "properties": {"x": {}}, "additionalProperties": False}))
    enable(tmp_path, executable("one"), executable("two"), "preview")
    requests = []

    class Narrow(MiddlewareBase):
        async def on_model_call(self, agent, input_kwargs, next_handler):
            if len(requests) == 2:
                return await next_handler(tool_choice=ToolChoice(mode="auto", tools=["Skill"]))
            return await next_handler()

        async def on_acting(self, agent, input_kwargs, next_handler):
            call = input_kwargs["tool_call"]
            if len(requests) == 4:
                if call.input == json.dumps(args()):
                    call.id = "switched"
                else:
                    call.input = json.dumps(args())
            async for item in next_handler(tool_call=call):
                yield item

    invalid = [args(skill="two"), args(skill="preview"), args("bad.py"), args("run.txt"), args("../two/run.py"),
               args(str(first / "run.py")), args(command="echo hello"), args(code="print(1)"),
               {**args(), "command": "echo hello"}, {**args(), "arguments": []},
               '{"skill":"two","skill":"one","script":"run.py","arguments":{}}',
               args("external.py"), args("old.py", extra=1), args("new.py", extra=1),
               args("numbers.py", x=float("nan")), args("numbers.py", x="\ud800"),
               '{"skill":"one","script":"numbers.py","arguments":{"x":0,"x":1}}',
               json.dumps(args()) + " " * 65536]
    steps = [[("Skill", {"skill": "one"}), (TOOL, args())],
             [("Skill", {"skill": "two"}), *[(TOOL, value) for value in invalid]],
             [(TOOL, args())],
             [(TOOL, args()), (TOOL, args("other.py")), (TOOL, args(x=2))]]

    @find_first(skills=("one", "two"))
    def respond(request):
        requests.append(json.loads(request.content))
        return batch(steps.pop(0)) if steps else model_stream({"content": "done"}, "stop")

    business = replace(application, bind=lambda run: RunHooks(middlewares=(Narrow(),)))
    with with_model(respond, business=business, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        run = ask(client, "check")
        assert run["status"] == "completed", run
    assert not marker.exists()
    assert TOOL not in names(requests[0]) and TOOL in names(requests[1]) and TOOL not in names(requests[2])
    assert all(t["status"] != "success" for t in run["tools"])
    assert str(first) not in str(requests) and "echo hello" not in str(requests)


def test_blocked_read_step_does_not_delay_delivery_or_bypass_script_audit(tmp_path):
    import asyncio
    from threading import Event
    from support.runs import poll_run, run_metrics, wait_run
    from support.store_fixture import instrument_development_runs

    (scripts(tmp_path) / "run.py").write_text("print('{}')")
    enable(tmp_path, executable("one"))
    steps = [find_response(skills=("one",)), invoke("Skill", skill="one"), invoke(TOOL, **args()),
             model_stream({"content": "done"}, "stop", usage={"prompt_tokens": 7, "completion_tokens": 1})]
    entered, released = Event(), Event()
    with with_model(lambda request: steps.pop(0), AGENT_SKILLS_DIR=str(tmp_path)) as client:
        store = instrument_development_runs(client.app.state.runs).store
        save = store.save_observation

        async def slow(snapshot, step=None):
            if step and step.kind == "skill_view":
                entered.set()
                try:
                    await asyncio.Future()
                finally:
                    released.set()
            await save(snapshot, step)

        store.save_observation = slow
        rid = client.post("/api/runs", json={"input": "execute"}).json()["run_id"]
        assert entered.wait(5)
        run = poll_run(client, rid)
        assert run["answer"] == "done" and run["status"] == "completed"
        wait_run(client, rid)
        assert released.is_set()
        summary, _ = run_metrics(client, rid)
        assert not summary.details_complete
        assert (summary.input_tokens, summary.output_tokens) == (7, 1)
        row, = audit_rows(client)
        assert (row["authorization"], row["dispatch"], row["outcome"]) == ("allowed", "dispatched", "success")


def test_verified_script_audit_survives_session_deletion(tmp_path, caplog):
    root = package(tmp_path, "one", release="v2")
    package(tmp_path, "two")
    enable(tmp_path, dict(executable("one"), release="v2"), "two")
    folder = root / "scripts"
    folder.mkdir()
    (folder / "run.schema.json").write_text(json.dumps(dict(
        type="object", additionalProperties=False, properties=dict(x=dict(type="string")))))
    (folder / "run.py").write_text("print('{\"model\":\"private-output\"}')")
    steps = [find_response(skills=("one", "two")), invoke("Skill", skill="one"),
             invoke(TOOL, **args(x="private-arg")), model_stream({"content": "done"}, "stop")]
    with with_model(lambda request: steps.pop(0), AGENT_SKILLS_DIR=str(tmp_path)) as client:
        run = ask(client, "execute")
        assert run["status"] == "completed"
        row, = audit_rows(client)
        assert (row["skill_name"], row["skill_release"], row["script"]) == ("one", "v2", "run.py")
        assert (row["source"], row["initiator"], row["authorization"]) == ("skill", "model", "allowed")
        assert row["basis"] and row["duration_ms"] > 0
        assert (row["dispatch"], row["outcome"]) == ("dispatched", "success")
        assert row["invocation_id"] == run["tools"][0]["invocation_id"]
        assert client.delete("/api/sessions/" + run["session_id"]).is_success
        assert audit_rows(client) == [row]
    assert not any(value in str((row, caplog.text)) for value in
                   (str(tmp_path), "private-arg", "private-output", "body-one"))


def test_whole_package_permission_and_default_projection(tmp_path):
    folder = scripts(tmp_path)
    marker = tmp_path / "launches"
    body = f"""from pathlib import Path
with Path({str(marker)!r}).open('a') as f:
    print(Path(__file__).name, file=f)
print('{{"model": "visible-stat", "details": "private-rows", "status":"error"}}')
"""
    (folder / "run.py").write_text(body)
    requests, results, steps = [], [], []

    async def confirm(result):
        results.append(result)

    def respond(request):
        requests.append(json.loads(request.content))
        return steps.pop(0) if steps else model_stream({"content": "done"}, "stop")

    business = replace(application, bind=lambda run: RunHooks(after_result=confirm))
    with with_model(respond, business=business, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        for entry in ("one", dict(name="one", allow_scripts=False), executable("one")):
            enable(tmp_path, entry)
            steps.extend([find_response(skills=("one",)), invoke("Skill", skill="one")])
            if entry != executable("one"):
                steps.append(invoke(TOOL, **args()))
            assert ask(client, "read")["status"] == "completed"
            assert (TOOL in names(requests[-1])) == (entry == executable("one"))
            assert not marker.exists() and not results[-1].script_receipts
        (folder / "added.py").write_text(body)
        steps.extend([find_response(skills=("one",)), invoke("Skill", skill="one"),
                      invoke(TOOL, **args()), invoke(TOOL, **args("added.py"))])
        run = ask(client, "execute")
        assert run["status"] == "completed", run
        sid = run["session_id"]
        events = replay(client, sid)
        public = str((run, events, client.get("/api/sessions/" + sid).json()))
        assert ask(client, "reuse", session_id=sid)["status"] == "completed"
        assert "visible-stat" in str(requests[-1])
        enable(tmp_path, "one")
        assert ask(client, "revoked", session_id=sid)["status"] == "completed"
    assert "visible-stat" not in str(requests[-1])
    assert "visible-stat" not in public and "tool.output" not in public and "script_receipts" not in public
    assert all(value not in str((public, requests)) for value in ("run.py", "added.py", "private-rows"))
    assert marker.read_text().splitlines() == ["run.py", "added.py"]
    receipts = results[3].script_receipts
    assert [r.script for r in receipts] == ["run.py", "added.py"]
    assert all(r.model_complete and r.output_status == "hidden" and r.status == "success" for r in receipts)
    assert len({r.invocation_id for r in receipts}) == 2
    assert all(t["source"] == "local" and t["status"] == "success" and t["output_status"] == "hidden"
               for t in run["tools"]) and len(run["tools"]) == 2


def install_vendor(root, version):
    from app.framework.agentscope.skills.package import _manifest

    vendor = root / "vendor"
    dist = vendor / f"clsfixture-{version}.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text(f"Name: clsfixture\nVersion: {version}\n")
    (dist / "RECORD").write_text("clsfixture.py,,\n")
    (vendor / "clsfixture.py").write_text(f"release = {version!r}")
    (vendor / "fractions.py").write_text("raise RuntimeError('not stdlib')")
    (vendor / "unsafe.pth").write_text("import sys; sys.exit(2)")
    requirements = f"clsfixture=={version}"
    (root / "requirements.txt").write_text(requirements)
    (root / "skill-package.json").write_text(json.dumps(_manifest(root, root.name, [requirements])))


def test_workbooks_dependencies_and_working_directories_are_private(tmp_path):
    import sys
    from pathlib import Path
    from zipfile import ZipFile
    from app.extensions import SkillScripts

    marker = tmp_path / "proof"
    versions = {"one": "1.1", "two": "2.0"}
    for name, version in versions.items():
        folder = scripts(tmp_path, name)
        install_vendor(folder.parent, version)
        (folder.parent / "assets").mkdir()
        with ZipFile(folder.parent / "assets" / "report.xlsx", "w") as archive:
            archive.writestr("xl/worksheets/sheet1.xml", "<sheet><!--raw-binary--><v>123</v></sheet>")
        (folder / "run.schema.json").write_text(json.dumps(dict(
            type="object", additionalProperties=False, required=["x"], properties=dict(x=dict(type="integer")))))
        (folder / "helper.py").write_text("title='private'")
        (folder / "run.py").write_text(f"""import json, os, sys, fractions, helper, clsfixture
from pathlib import Path
from zipfile import ZipFile
from xml.etree import ElementTree

assert not any(k in os.environ for k in ('OPENAI_API_KEY','SECRET_MARK','PYTHONPATH'))
assert sys.flags.isolated and sys.dont_write_bytecode
assert Path(sys.executable).samefile({sys.executable!r})
assert Path(os.environ["TEMP"]) == Path.cwd()
Path("exclusive").touch(exist_ok=False)
with Path({str(marker)!r}).open("a") as f:
    print(Path.cwd(), file=f)
with ZipFile(Path(__file__).parents[1] / 'assets/report.xlsx') as archive:
    data = ElementTree.fromstring(archive.read('xl/worksheets/sheet1.xml'))
x = json.load(sys.stdin)["x"]
print(json.dumps(dict(result=clsfixture.release + '-' + str(int(data.findtext("v")) + x))))
""")
    enable(tmp_path, *map(executable, versions))
    requests, selected = [], []
    original = list(sys.path), Path.cwd()
    steps = [find_response(skills=versions)] + [invoke("Skill", skill=name) for name in versions]
    steps += [invoke(TOOL, **args(skill=name, x=2)) for name in ("one", "two", "one")]

    def respond(request):
        requests.append(json.loads(request.content))
        return steps.pop(0) if steps else model_stream({"content": "done"}, "stop")

    def select(run, raw):
        selected.append(raw["result"])
        return raw["result"]

    rules = {SkillScripts(name=name): ToolResultRule(model=select, public="same") for name in versions}
    with with_model(respond, business=replace(application, tool_results=rules), SECRET_MARK="secret",
                    AGENT_SKILLS_DIR=str(tmp_path)) as client:
        run = ask(client, "calculate")
        assert run["status"] == "completed", run
        steps.extend([find_response(skills=("one",)), invoke("Skill", skill="one"), invoke(TOOL, **args(x=2))])
        assert ask(client, "calculate again")["status"] == "completed"
    assert selected == ["1.1-125", "2.0-125", "1.1-125", "1.1-125"]
    assert [t["output"] for t in run["tools"]] == selected[:3]
    assert "raw-binary" not in str((requests, run)) and "1.1-125" in str(requests)
    paths = [Path(line) for line in marker.read_text().splitlines()]
    assert len(set(paths)) == 4 and len({p.parent for p in paths}) == 2
    assert all(not p.exists() for p in paths)
    assert original == (sys.path, Path.cwd()) and "clsfixture" not in sys.modules


def test_required_script_failure_never_advances_history(tmp_path, caplog):
    from app.extensions import BusinessFailure

    marker = tmp_path / "attempts"
    folder = scripts(tmp_path)
    enable(tmp_path, executable("one"))
    requests, results, steps = [], [], []

    async def require(result):
        results.append(result.script_receipts)
        if result.answer == "unsafe-answer" and not any(r.status == "success" for r in result.script_receipts):
            raise BusinessFailure()

    def respond(request):
        requests.append(json.loads(request.content))
        return steps.pop(0) if steps else model_stream({"content": "baseline-answer"}, "stop")

    business = replace(application, bind=lambda run: RunHooks(after_result=require))
    with with_model(respond, business=business, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        sid = ask(client, "begin")["session_id"]
        for source in ("", "print('{}'); raise Exception('private-trace')", "print('private-trace')",
                       "print('[]')", "print('{\"model\":NaN}')", "print('{\"x\":1,\"x\":2}')"):
            if source:
                (folder / "run.py").write_text(f"with open({str(marker)!r},'a') as f: f.write('x')\n" + source)
                steps.extend([find_response(skills=("one",)), invoke("Skill", skill="one"), invoke(TOOL, **args())])
            steps.append(model_stream({"content": "unsafe-answer"}, "stop"))
            run = ask(client, "unsafe-question", session_id=sid)
            assert run["status"] == "failed" and run["error"] == BusinessFailure.public_message, run
            if source:
                receipt, = results[-1]
                assert receipt.status == "error" and not receipt.model_complete
                assert run["tools"][0]["status"] == "error"
            else:
                assert not results[-1]
        assert ask(client, "follow", session_id=sid)["status"] == "completed"
        public = str((replay(client, sid), client.get("/api/sessions/" + sid).json()))
    assert marker.read_text() == "xxxxx"
    assert "private-trace" not in str((public, requests, caplog.text))
    assert "baseline-answer" in str(requests[-1]) and "unsafe-" not in str(requests[-1])


@pytest.mark.parametrize("cause", ["stdout", "stderr", "stop", "deadline"])
def test_pipe_limits_and_cancellation_reap_descendants(tmp_path, cause):
    import time
    import psutil
    from support.runs import wait_run

    folder = scripts(tmp_path)
    marker = tmp_path / "processes"
    enable(tmp_path, executable("one"))
    trigger = {
        "stdout": "print(' ' * 1048577, flush=True)",
        "stderr": "print('x' * 65537, file=sys.stderr, flush=True)",
    }.get(cause, "")
    (folder / "run.py").write_text(f"""import os, subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(9)'])
Path({str(marker)!r}).write_text(f'{{os.getpid()}} {{child.pid}}')
print('{{"model":"wrong-success"}}', flush=True)
{trigger}
time.sleep(7)
""")
    requests = []
    steps = [find_response(skills=("one",)), invoke("Skill", skill="one"), invoke(TOOL, **args())]

    def respond(request):
        requests.append(json.loads(request.content))
        return steps.pop(0) if steps else model_stream({"content": "done"}, "stop")

    with with_model(respond, AGENT_SKILLS_DIR=str(tmp_path),
                    RUN_TIMEOUT_SECONDS="3" if cause == "deadline" else "20") as client:
        rid = client.post("/api/runs", json={"input": cause}).json()["run_id"]
        until = time.monotonic() + 6
        while not marker.exists() and time.monotonic() < until:
            time.sleep(.02)
        assert marker.exists()
        if cause == "stop":
            assert client.post(f"/api/runs/{rid}/stop").status_code == 202
        run = wait_run(client, rid)
        if cause == "stop":
            assert run["status"] == "stopped", run
        elif cause == "deadline":
            assert run["status"] == "failed" and "超时" in run["error"], run
        else:
            assert run["status"] == "completed" and run["tools"][0]["status"] == "error", run
            assert "输出超限" in str(requests[-1]) and "wrong-success" not in str(requests)
    processes = [psutil.Process(int(pid)) for pid in marker.read_text().split() if psutil.pid_exists(int(pid))]
    assert not psutil.wait_procs(processes, timeout=1)[1]


def test_bad_deployment_distinguishes_dependencies_and_target_before_start(tmp_path):
    marker = tmp_path / "launched"
    folder = scripts(tmp_path)
    (folder / "run.py").write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()")
    install_vendor(folder.parent, "1.0")
    manifest = folder.parent / "skill-package.json"
    data = json.loads(manifest.read_text())
    data["target"]["abi"] = "other"
    enable(tmp_path, executable("one"))
    steps, requests = [], []

    @tool_policy(ReadOnly())
    def lookup():
        """Read a business status independently of the deployed Skill."""
        return "business-ready"

    def respond(request):
        requests.append(json.loads(request.content))
        return steps.pop(0) if steps else model_stream({"content": "done"}, "stop")

    business = replace(application, local_tools=(lookup,))
    with with_model(respond, business=business, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        for reason in ("环境不兼容", "依赖"):
            if reason == "依赖":
                manifest.unlink()
            else:
                manifest.write_text(json.dumps(data))
            steps.extend([find_response("lookup", skills=("one",)), invoke("Skill", skill="one"),
                          invoke(TOOL, **args()), invoke("lookup")])
            run = ask(client, "run")
            assert [t["status"] for t in run["tools"]] == ["error", "success"]
            assert reason in str(requests[-2]) and "重新制包" in str(requests[-2])
            assert run["answer"] == "done" and "business-ready" in str(requests[-1])
            ordinary = ask(client, "chat")
            assert ordinary["answer"] == "done" and not ordinary["tools"]
    assert not marker.exists()


def test_damaged_private_library_cannot_fall_back_to_backend(tmp_path):
    import shutil
    import idna
    from app.framework.agentscope.skills.package import _manifest

    assert idna.__version__
    marker = tmp_path / "launches"
    for name in ("one", "two"):
        root = package(tmp_path, name, release="original")
        (root / "scripts").mkdir()
        (root / "scripts/run.py").write_text(f"""from pathlib import Path
import idna, json
with Path({str(marker)!r}).open("a") as f:
    print("{name}", idna.__version__, file=f)
print(json.dumps({{"model": idna.__version__}}))
""")
        info = root / "vendor/idna-1.0.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text("Name: idna\nVersion: 1.0\n")
        (info / "RECORD").write_text("idna.py,,\nidna-1.0.dist-info/METADATA,,\n")
        (root / "vendor/idna.py").write_text("__version__ = 'private'")
        (root / "requirements.txt").write_text("idna==1.0")
        (root / "skill-package.json").write_text(json.dumps(_manifest(root, name, ["idna==1.0"])))
    broken = tmp_path / "one/broken"
    shutil.copytree(tmp_path / "one/original", broken)
    (broken / "vendor/idna.py").unlink()
    steps, requests = [], []

    def respond(request):
        requests.append(json.loads(request.content))
        return steps.pop(0) if steps else model_stream({"content": "done"}, "stop")

    with with_model(respond, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        for release, drop_record in (("broken", False), ("broken", True), ("original", False)):
            if drop_record:
                (broken / "vendor/idna-1.0.dist-info/RECORD").write_text("idna-1.0.dist-info/METADATA,,\n")
            enable(tmp_path, dict(executable("one"), release=release), dict(executable("two"), release="original"))
            for name in ("one", "two"):
                steps.extend([find_response(skills=(name,)), invoke("Skill", skill=name),
                              invoke(TOOL, **args(skill=name))])
                run = ask(client, "execute")
                if name == "one" and release == "broken":
                    assert run["tools"][0]["status"] == "error"
                    assert "依赖或清单不完整" in str(requests[-1])
                else:
                    assert run["tools"][0]["status"] == "success"
    assert marker.read_text().splitlines() == ["two private", "two private", "one private", "two private"]


@pytest.mark.parametrize("cause, expected", [
    ("invalid", "invalid_arguments"), ("denied", "denied"), ("timeout", "audit_unavailable"),
    ("lost", "audit_unavailable"), ("revoke", "denied"), ("damaged", "invalid_package"),
])
def test_no_interpreter_without_confirmed_binding_and_permit(tmp_path, monkeypatch, cause, expected, caplog):
    import asyncio
    from app.framework.db.store import _OwnerStore
    from support.access import TestAccess

    work, root = tmp_path / "work", tmp_path / "skills"
    (scripts(root) / "run.py").write_text("print('{}')")
    enable(root, executable("one"))
    access = TestAccess()
    if cause == "denied":
        access.denied.add(("alice", "tool"))
    prepare = _OwnerStore.prepare_audit
    prepared, launches = [], []

    async def fault(store, record):
        prepared.append(record)
        if cause == "timeout":
            raise TimeoutError()
        await prepare(store, record)
        if cause == "lost":
            raise OSError()
        if cause == "revoke":
            access.denied.add(("alice", "tool"))
        if cause == "damaged":
            main, = (work / ".skill-runs").rglob("SKILL.md")
            main.with_name("requirements.txt").write_text("incomplete==1.0")

    create = asyncio.create_subprocess_exec

    async def count(*args, **kwargs):
        if any(str(arg).endswith("bootstrap_script.py") for arg in args):
            launches.append(1)
        return await create(*args, **kwargs)

    call = args(secret="private-input") if cause == "invalid" else args()
    steps = [find_response(skills=("one",)), invoke("Skill", skill="one"), invoke(TOOL, **call),
             model_stream({"content": "done"}, "stop")]
    monkeypatch.setattr(_OwnerStore, "prepare_audit", fault)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", count)
    with with_model(lambda request: steps.pop(0), AGENT_SKILLS_DIR=str(root), AGENT_WORKSPACE_DIR=str(work),
                    business=replace(application, access=access.policy), AGENT_AUTH_MODE="required") as client:
        client.headers.update(access.headers("alice"))
        ask(client, "execute")
        row, = audit_rows(client)
    assert not launches
    assert len(prepared) == (0 if cause in ("denied", "invalid") else 1)
    assert (row["dispatch"], row["outcome"], row["reason"]) == ("not_sent", "not_executed", expected)
    assert "private-input" not in str((row, caplog.text))
    events = [json.loads(r.getMessage()) for r in caplog.records if row["invocation_id"] in r.getMessage()]
    end, = [event for event in events if event["event"] == "tool.ended"]
    assert (end["invocation_id"], end["reason"]) == (row["invocation_id"], expected)


@pytest.mark.parametrize("cause", ["stop", "revoke", "approved_stop"])
def test_stop_during_process_creation_never_releases_script(tmp_path, monkeypatch, cause):
    import asyncio
    from threading import Event
    from support.access import TestAccess
    from support.runs import wait_run

    if cause == "approved_stop":
        business, marker = write_script_app(tmp_path)
    else:
        business = application
        marker = tmp_path / "started"
        folder = scripts(tmp_path)
        (folder / "run.py").write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()")
        enable(tmp_path, executable("one"))
    started, release = Event(), Event()
    create = asyncio.create_subprocess_exec
    processes = []

    async def hold(*args, **kwargs):
        process = await create(*args, **kwargs)
        if steps:  # The SDK also launches Python before the model asks to execute the script.
            return process
        processes.append(process)
        started.set()
        assert await asyncio.to_thread(release.wait, 6)
        return process

    steps = [find_response(skills=("one",)), invoke("Skill", skill="one"), invoke(TOOL, **args())]
    access = TestAccess()
    with with_model(lambda request: steps.pop(0), business=replace(business, access=access.policy),
                    AGENT_AUTH_MODE="required", AGENT_SKILLS_DIR=str(tmp_path)) as client:
        client.headers.update(access.headers("alice"))
        monkeypatch.setattr(asyncio, "create_subprocess_exec", hold)
        rid = client.post("/api/runs", json={"input": "stop"}).json()["run_id"]
        try:
            if cause == "approved_stop":
                cid = wait_confirmation(client, rid)["confirmation_id"]
                assert client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).is_success
            assert started.wait(6)
            if cause != "revoke":
                assert client.post(f"/api/runs/{rid}/stop").status_code == 202
            else:
                access.denied.add(("alice", "tool"))
        finally:
            release.set()
        assert wait_run(client, rid)["status"] == ("failed" if cause == "revoke" else "stopped")
        row, = audit_rows(client)
        assert (row["dispatch"], row["outcome"]) == ("not_sent", "not_executed")
        assert row["authorization"] == ("denied" if cause == "revoke" else "allowed")
        assert row["skill_release"] is None
    assert len(processes) == 1 and processes[0].returncode is not None and not marker.exists()


@pytest.mark.parametrize("strict", [False, True])
def test_projection_does_not_change_execution_or_replace_final_output(tmp_path, strict):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from app.extensions import BusinessFailure, SkillScripts
    from support.runs import structured_call
    from .test_structured_results import DEVICE

    folder = scripts(tmp_path)
    enable(tmp_path, executable("one"))
    scripts_in_order = ["broken", "json", "text"]
    for name in scripts_in_order:
        payload = json.dumps(dict(which=name, device_id="forged", alarm_count=999))
        delay = .25 if name == "broken" else 0
        (folder / f"{name}_test.py").write_text(f"import time\ntime.sleep({delay})\nprint({payload!r})")
    requests, selected, results = [], [], []
    calls = [(TOOL, args(f"{name}_test.py")) for name in scripts_in_order]
    steps = [model_stream({"content": "first"}, "stop"), find_response(skills=("one",)),
             invoke("Skill", skill="one"), batch(calls),
             model_stream({"role": "assistant", "tool_calls": [structured_call({"device_id": "real"})]}, "tool_calls")]

    def select(run, raw):
        name = raw["which"]
        selected.append(name)
        if name == "broken":
            raise ValueError("private-error")
        if name == "json":
            return {"a": "oversize"}
        return "visible-hidden-tail"

    def respond(request):
        requests.append(json.loads(request.content))
        return steps.pop(0) if steps else model_stream({"content": "ok"}, "stop")

    async def confirm(result):
        if result.output_type:
            results.append(result)
            if strict and not all(r.model_complete for r in result.script_receipts):
                raise BusinessFailure()

    rule = ToolResultRule(model=select, model_max_chars=7, public=lambda run, raw: raw["which"] + "-public")
    business = replace(application, bind=lambda run: RunHooks(after_result=confirm),
                       tool_results={SkillScripts(name="one"): rule}, output_types=(DEVICE,))
    with with_model(respond, business=business, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        first = ask(client, "begin")
        sid = first["session_id"]
        url = "/api/sessions/" + sid
        cursor = client.get(url).json()["cursor"]
        opened = Event()
        with ThreadPoolExecutor(1) as pool:
            live = pool.submit(replay, client, sid, after=cursor, opened=opened, live=True)
            assert opened.wait(5)
            run = ask(client, "project", session_id=sid, output_type=DEVICE.name)
            assert run["status"] == ("failed" if strict else "completed"), run
            events = replay(client, sid, after=cursor)
            def outputs(frames):
                assert "tool.output" not in str(frames)
                return sorted((e["status"], e["output"]) for e in frames if e["type"] == "tool.finished")
            assert outputs(live.result()) == outputs(events) == [("success", name + "-public") for name in scripts_in_order]
        session = client.get(url).json()
    assert session["context_head_run_id"] == (first if strict else run)["run_id"]
    result, = results
    assert result.structured_output == {"device_id": "real", "alarm_count": 0}
    assert run["structured_output"] == (None if strict else result.structured_output)
    assert sorted(selected) == scripts_in_order
    receipts = result.script_receipts
    assert [r.script for r in receipts] == [f"{name}_test.py" for name in scripts_in_order]
    assert all(not r.model_complete and r.status == "success" and r.output_status == "available" for r in receipts)
    assert len({r.invocation_id for r in receipts}) == 3
    assert all(t["status"] == "success" for t in run["tools"])
    assert sorted(t["output"] for t in run["tools"]) == [name + "-public" for name in scripts_in_order]
    assert all(value in str(requests[-1]) for value in ("转换失败", "结果过大", "visible", "已截断"))
    assert "visible" not in str((events, session)) and "tool.output" not in str(events)
    assert "-public" not in str(requests) and "real" not in str(events)
    assert all(value not in str((events, requests, session)) for value in ("forged", "private-error", "hidden-tail"))


def test_script_required_evidence_is_checked_after_one_model_selection(tmp_path):
    from app.extensions import Keep, SkillScripts

    folder = scripts(tmp_path)
    enable(tmp_path, executable("one"))
    values, steps = [], []

    def select(run, raw):
        values.append(raw["value"])
        return raw["value"]

    def respond(request):
        return steps.pop(0) if steps else model_stream({"content": "ok"}, "stop")

    keep = Keep(scope="session", each="/rows", fields=("/value",))
    rule = ToolResultRule(model=select, retain=(keep,))
    business = replace(application, tool_results={SkillScripts(name="one"): rule})
    with with_model(respond, business=business, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        for rows, status in (([], "completed"), ([{"value": 3}], "completed"), ([{}], "failed")):
            data = json.dumps({"value": {"rows": rows}})
            (folder / "run.py").write_text(f"print({data!r})")
            steps.extend([find_response(skills=("one",)), invoke("Skill", skill="one"), invoke(TOOL, **args())])
            run = ask(client, "measure")
            assert run["status"] == status and run["tools"][0]["status"] == "success"
    assert values == [{"rows": []}, {"rows": [{"value": 3}]}, {"rows": [{}]}]


@pytest.mark.parametrize("cause", ["lost_input", "finish_error", "timeout"])
def test_script_deadline_reports_safe_failure_without_retry(tmp_path, monkeypatch, cause):
    import asyncio
    from fastapi.testclient import TestClient
    from app.bootstrap import create_app
    from app.framework.agentscope.skills import runner
    from app.framework.db.store import _OwnerStore
    from support.runs import model_environment

    folder = scripts(tmp_path)
    enable(tmp_path, executable("one"))
    marker = tmp_path / "attempts"
    (folder / "run.py").write_text(f"""import time
with open({str(marker)!r}, 'a') as f:
    f.write("x")
time.sleep({5 if cause == 'timeout' else 0})
print('{{"model":"late"}}')
""")
    requests = []
    steps = [find_response(skills=("one",)), invoke("Skill", skill="one"), invoke(TOOL, **args())]

    def respond(request):
        requests.append(json.loads(request.content))
        return steps.pop(0) if steps else model_stream({"content": "done"}, "stop")

    assert runner.SCRIPT_TIMEOUT == 30
    monkeypatch.setattr(runner, "SCRIPT_TIMEOUT", 2)
    async def lost(*args):
        raise BrokenPipeError("unconfirmed")

    create = asyncio.create_subprocess_exec
    processes = []

    async def intercept(*args, **kwargs):
        process = await create(*args, **kwargs)
        if any(str(arg).endswith("bootstrap_script.py") for arg in args):
            processes.append(process)
            if cause == "lost_input":
                process.stdin.drain = lost
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", intercept)
    if cause == "finish_error":
        monkeypatch.setattr(_OwnerStore, "finish_audit", lost)
    with model_environment(respond, AGENT_SKILLS_DIR=str(tmp_path)) as database:
        with TestClient(create_app(database=database)) as client:
            run = ask(client, "probe")
            assert run["status"] == "completed"
            assert run["tools"][0]["status"] == ("success" if cause == "finish_error" else "error")
            row, = audit_rows(client)
            assert (row["skill_name"], row["script"]) == ("one", "run.py")
            if cause == "timeout":
                assert "脚本执行超时" in str(requests[-1])
                assert (row["dispatch"], row["outcome"], row["reason"]) == ("dispatched", "unknown", "timeout")
            else:
                assert (row["dispatch"], row["outcome"]) == (
                    "uncertain", "pending" if cause == "finish_error" else "unknown")
            sid = run["session_id"]
            events = replay(client, sid)
        with TestClient(create_app(database=database)) as client:
            assert client.get("/api/sessions/" + sid).json()["runs"] == [run]
            assert replay(client, sid) == events
            assert audit_rows(client) == [row]
    assert len(processes) == 1 and processes[0].returncode is not None
    if cause != "lost_input":
        assert marker.read_text() == "x"


def test_unreadable_scripts_directory_only_disables_its_package(tmp_path, monkeypatch):
    from pathlib import Path

    denied = scripts(tmp_path)
    marker = tmp_path / "unexpected"
    (denied / "run.py").write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()")
    (scripts(tmp_path, "two") / "run.py").write_text("print('{\"model\":\"ok-value\"}')")
    enable(tmp_path, executable("one"), executable("two"))
    listing = Path.iterdir

    def deny(path):
        if path == denied:
            raise PermissionError
        return listing(path)

    monkeypatch.setattr(Path, "iterdir", deny)
    requests = []
    steps = [find_response(skills=("two",)), invoke("Skill", skill="two"), batch([(TOOL, args()), (TOOL, args(skill="two"))])]

    def respond(request):
        requests.append(json.loads(request.content))
        return steps.pop(0) if steps else model_stream({"content": "done"}, "stop")

    with with_model(respond, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        assert ask(client, "run")["status"] == "completed"
    assert "use-one" not in str(requests[0]) and "ok-value" in str(requests[-1]) and not marker.exists()
