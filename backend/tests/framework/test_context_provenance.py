"""Regression tests for provenance across SDK history, summaries and readback."""
import json
from dataclasses import replace

import pytest
from pydantic import BaseModel, ConfigDict

from app.bootstrap import application
from app.extensions import ContextPolicy, Keep, OutputType, ReadOnly, ToolResultRule, tool_policy
from support.runs import find_first, find_response, model_stream, structured_call, wait_run, with_model
from .test_context_readback import directory_entries, invoke, tool_result
from .test_context_retention import Device, REPORT
from .test_context_window import SMALL, ask, is_summary, summary_response


@pytest.mark.parametrize("restriction", ["page", "ref", "missing"])
def test_recheck_each_delivered_page_for_followup_summary_and_retry(tmp_path, restriction):
    access = "full"
    requests, summaries, checks, pages = [], [], [], []

    async def authorize(request, obj):
        async def recheck(target):
            if target.ref is not None:
                checks.append(target)
                if access == "ref" or (access == "page" and target.start == 1):
                    return False
            return True

        if access != "missing":
            return recheck

    @tool_policy(ReadOnly())
    def records():
        """Read records."""
        return [{"note": "x" * 31000}, {"id": "restricted-row"}, {"id": "allowed-row"}]

    @find_first("records")
    def respond(request):
        body = json.loads(request.content)
        if is_summary(body):
            summaries.append(body)
            return summary_response()
        requests.append(body)
        if len(requests) == 1:
            return invoke("records")
        if len(requests) == 3:
            return invoke("read_context", ref=ref, start=1, count=1)
        if len(requests) == 4:
            pages.append(tool_result(body))
            return invoke("read_context", ref=ref, start=2, count=1)
        if len(requests) == 5:
            pages.append(tool_result(body))
            call = structured_call({"id": "derived-field", "offset": 1.25})
            return model_stream({"role": "assistant", "content": "derived-answer", "tool_calls": [call]},
                                "tool_calls")
        if access == "page" and len(requests) == 6:
            return invoke("read_context", ref=ref, start=2, count=1)
        return model_stream({"content": "ok"}, "stop")

    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 12000
    business = replace(application, agent=agent, context=ContextPolicy(Device, authorize),
                       output_types=(REPORT,), local_tools=(records,),
                       tool_results={records: ToolResultRule(model=lambda run, raw: raw)})
    options = dict(business=business, default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path))
    context = {"device": "A"}
    with with_model(respond, **options, **SMALL) as client:
        first = ask(client, "load", context=context)
        assert first["status"] == "completed", first["error"]
        ref = directory_entries(requests[-1])[0]["ref"]
    follow = dict(context=context, session_id=first["session_id"])
    with with_model(respond, **options) as client:
        delivered = ask(client, "compare" + "文" * 6200, output_type="analysis", **follow)
        assert delivered["status"] == "completed", delivered["error"]
        assert [page["data"] for page in pages] == [[{"id": "restricted-row"}], [{"id": "allowed-row"}]]

    checks.clear()
    access = restriction
    with with_model(respond, **options) as client:
        normal = ask(client, "follow", **follow)
        assert normal["status"] == "completed", normal["error"]
        if access == "page":
            assert tool_result(requests[-1])["data"] == [{"id": "allowed-row"}]
            assert any(t.start == t.count == 1 and t.ref == ref for t in checks)
        else:
            assert ref not in str(requests[-1])
    with with_model(respond, **options, **SMALL) as client:
        retry = client.post("/api/runs/" + normal["run_id"] + "/retry").json()
        result = wait_run(client, retry["run_id"])
        assert result["status"] == "completed", result["error"]
        assert result["base_run_id"] == delivered["run_id"]
        assert client.get("/api/runs/" + delivered["run_id"]).json() == delivered
        assert summaries
    for body in requests[5:] + summaries:
        assert all(marker not in str(body) for marker in ("restricted-row", "derived-field", "derived-answer"))


class Item(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    id: str
    detail: str


def test_identical_prose_prefix_never_hides_required_field_after_offload(tmp_path):
    requests = []
    prose = '上一轮结构化结果：{"status":"待复核"}'
    detail = "x" * 4800

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            call = structured_call(dict(id="required-id", detail=detail))
            return model_stream({"role": "assistant", "content": prose, "tool_calls": [call]}, "tool_calls")
        return model_stream({"content": "ok"}, "stop")

    output = OutputType(name="item", description="Item", schema=Item,
                        retain=(Keep(scope="session", fields=("/id",)),))
    options = dict(business=replace(application, output_types=(output,)),
                   default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path))
    with with_model(respond, **options) as client:
        first = ask(client, "item", output_type="item")
        assert first["status"] == "completed", first["error"]
        sid = first["session_id"]
        assert ask(client, "before", session_id=sid)["status"] == "completed"
        assert detail in str(requests[-1])
    with with_model(respond, **options, MODEL_CONTEXT_WINDOW="1300", MODEL_OUTPUT_RESERVE="500") as client:
        run = ask(client, "offload", session_id=sid)
        assert run["status"] == "completed", run["error"]
        assert directory_entries(requests[-1])[0]["origin"] == ["output", "item"]
    with with_model(respond, **options) as client:
        assert ask(client, "again", session_id=sid)["status"] == "completed"
    for body in requests[1:]:
        assert prose in str(body) and str(body).count("required-id") == 1
    assert detail not in str(requests[2:])


class Table(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    rows: list[Item]


class Report(Table):
    notes: list[str]
    nested: Table


@pytest.mark.parametrize("path", ["/rows", "/nested/rows"])
@pytest.mark.parametrize("summarize", [True, False])
def test_delivered_array_has_its_own_reference_and_exact_rows(tmp_path, path, summarize):
    requests, summaries = [], []
    rows = [dict(id="needed-first", detail="x" * (18500 if summarize else 31000)),
            dict(id="needed-second", detail="second-only")]
    report = dict(notes=["sibling-only"], rows=[], nested={"rows": []})
    (report if path == "/rows" else report["nested"])["rows"] = rows
    prose = "上一轮结构化结果：待复核"

    def respond(request):
        body = json.loads(request.content)
        if is_summary(body):
            summaries.append(body)
            return summary_response()
        requests.append(body)
        if len(requests) == 1:
            return model_stream({"role": "assistant", "content": prose,
                                 "tool_calls": [structured_call(report)]}, "tool_calls")
        if len(requests) == 2:
            entry = next(e for e in directory_entries(body) if e["path"] == path)
            return invoke("read_context", ref=entry["ref"], start=1, count=1)
        return model_stream({"content": "ok"}, "stop")

    output = OutputType(name="report", description="Report", schema=Report,
                        retain=(Keep(scope="session", fields=("/id",), each=path),))
    options = dict(business=replace(application, output_types=(output,)),
                   default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path))
    with with_model(respond, **options) as client:
        first = ask(client, "report", output_type="report")
        assert first["status"] == "completed", first["error"]
    with with_model(respond, **options, **SMALL) as client:
        result = ask(client, "second row", session_id=first["session_id"])
        assert result["status"] == "completed", result["error"]
        assert ask(client, "again", session_id=first["session_id"])["status"] == "completed"
    assert ("needed-first" in str(summaries)) is summarize
    entry = next(e for e in directory_entries(requests[1]) if e["path"] == path)
    assert entry["total"] == 2 and entry["unit"] == "row" and entry["origin"] == ["output", "report"]
    assert tool_result(requests[2])["data"] == [rows[1]]
    assert "sibling-only" not in str(requests[1:])
    for body in (requests[1], requests[-1]):
        assert str(body).count("needed-first") == str(body).count("needed-second") == 1


def test_readback_permissions_follow_new_business_tool_references():
    requests = []
    revoked = False

    async def authorize(request, obj):
        async def recheck(target):
            return not (revoked and target.source == ("local", "records") and target.start == 1)
        return recheck

    @tool_policy(ReadOnly())
    def records():
        """Read measurement records."""
        return ["x" * 20000, "row-2"]

    @tool_policy(ReadOnly())
    def analyze():
        """Analyze a measurement."""
        return ["y" * 20000, "derived-from-2"]

    @find_first("records")
    def respond(request):
        body = json.loads(request.content)
        if is_summary(body):
            return summary_response()
        requests.append(body)
        if len(requests) == 1:
            return invoke("records")
        if len(requests) == 2:
            return invoke("read_context", ref=directory_entries(body)[0]["ref"], start=1, count=1)
        if len(requests) == 3:
            return find_response("analyze")
        if len(requests) == 4:
            assert "analyze" in {t["function"]["name"] for t in body["tools"]}
            return invoke("analyze")
        if len(requests) == 6:
            return invoke("read_context", ref=derived, start=1, count=1)
        return model_stream({"content": "ok"}, "stop")

    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 8000
    rule = ToolResultRule(model=lambda run, raw: raw)
    business = replace(application, agent=agent, context=ContextPolicy(Device, authorize),
                       local_tools=(records, analyze), tool_results={records: rule, analyze: rule})
    with with_model(respond, business=business, **SMALL) as client:
        context = {"device": "A"}
        first = ask(client, "inspect", context=context)
        assert first["status"] == "completed", first["error"]
        assert tool_result(requests[2])["data"] == ["row-2"]
        derived = next(e["ref"] for e in directory_entries(requests[4]) if e["origin"] == ["local", "analyze"])
        revoked = True
        follow = ask(client, "again", session_id=first["session_id"], context=context)
        assert follow["status"] == "completed", follow["error"]
    assert derived not in str(requests[5])
    assert tool_result(requests[6]) == {"status": "unavailable"}
