"""Exact evidence through the public run API and model HTTP boundary."""
import json
from dataclasses import replace

from pydantic import BaseModel, ConfigDict

from app.bootstrap import application
from app.extensions import ContextPolicy, Keep, OutputType, RunHooks, ToolResultRule
from support.runs import model_stream, structured_call, with_model
from .test_context_window import ask
from .test_structured_results import all_text


class Device(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    device: str | bool | int


class Analysis(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    offset: float
    id: str
    unit: str = "nm-default"
    standard: str = "ISO-S06"


READING = Keep(scope="object", fields=("/offset", "/unit"), evidence=("/id",))
REPORT = OutputType(name="analysis", description="分析", schema=Analysis, retain=(
    READING, Keep(scope="session", fields=("/standard",))))


def report(identifier):
    call = structured_call({"offset": -1.002, "id": identifier})
    return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")


def test_output_is_scoped_to_authorized_object_but_session_standard_survives():
    requests, checks = [], []
    allowed = True

    async def authorize(request, obj):
        async def recheck(target):
            checks.append(target)
            return target.scope == "session" or allowed
        return recheck

    def respond(request):
        requests.append(all_text(json.loads(request.content)["messages"]))
        if len(requests) == 1:
            return report("E-A08")
        return model_stream({"content": "ok"}, "stop")

    business = replace(application, output_types=(REPORT,), context=ContextPolicy(Device, authorize))
    with with_model(respond, business=business) as client:
        first = ask(client, "分析", output_type="analysis", context={"device": "A08"})
        assert first["status"] == "completed"
        for obj, allowed in [("B09", True), (None, True), ("A08", False), ("A08", True)]:
            options = {"context": {"device": obj}} if obj else {}
            assert ask(client, "依据", session_id=first["session_id"], **options)["status"] == "completed"
            assert requests[-1].count("ISO-S06") == 1
            assert requests[-1].count("E-A08") == int(obj == "A08" and allowed)
        assert ask(client, "新会话", context={"device": "A08"})["status"] == "completed"
        assert "ISO-S06" not in requests[-1] and "E-A08" not in requests[-1]
    assert any(t.origin_run_id == first["run_id"] and t.context == {"device": "A08"}
               and t.source == ("output", "analysis") for t in checks)


def tool_call(name):
    call = {"index": 0, "id": "call", "type": "function", "function": {"name": name, "arguments": "{}"}}
    return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")


def test_two_summaries_preserve_observations_and_delivered_inference():
    from .test_context_window import SMALL, is_summary, summary_response

    requests, summaries, selections = [], [], []

    async def authorize(request, obj):
        pass

    def bind(run):
        if run.output_type:
            run.update_prompt(data={"item": "precheck-only"})
        return RunHooks()

    def measure():
        """Measure current offset."""
        return {"records": [{"offset": -0.013, "unit": "nm-observed", "id": "E-001"}], "secret": "raw-only"}

    def choose(run, raw):
        selections.append(run.run_id)
        return {"records": raw["records"]}

    def respond(request):
        body = json.loads(request.content)
        text = all_text(body["messages"])
        if is_summary(body):
            summaries.append(text)
            return summary_response("A08-SUMMARY")
        requests.append(text)
        if len(requests) == 1:
            return tool_call("measure")
        if len(requests) == 2:
            draft = structured_call({"id": "draft-only"}, "draft")
            return model_stream({"role": "assistant", "tool_calls": [draft]}, "tool_calls")
        if len(requests) == 3:
            return report("INFERENCE-02")
        return model_stream({"content": "A08-ANALYSIS" + "x" * 17400 if len(requests) < 6 else "ok"}, "stop")

    rule = ToolResultRule(model=choose, public=lambda run, raw: "public-only",
                          retain=(replace(READING, each="/records"),))
    business = replace(application, output_types=(REPORT,), bind=bind, context=ContextPolicy(Device, authorize),
                       local_tools=(measure,), tool_results={measure: rule})
    with with_model(respond, business=business, **SMALL) as client:
        first = ask(client, "量测", context={"device": "A08"}, output_type="analysis")
        assert first["status"] == "completed"
        for question in ("展开", "再展开", "依据"):
            run = ask(client, question, session_id=first["session_id"], context={"device": "A08"})
            assert run["status"] == "completed"
        for obj in ("B09", "A08"):
            run = ask(client, "切换", session_id=first["session_id"], context={"device": obj})
            assert run["status"] == "completed"
            for marker in ("A08-SUMMARY", "INFERENCE-02", "E-001"):
                assert (marker in requests[-1]) == (obj == "A08"), marker
            if obj == "B09":
                assert "A08-ANALYSIS" not in requests[-1]
    assert len(summaries) >= 2
    assert selections == [first["run_id"]]
    for text in requests[3:6]:
        for value in ("-0.013", "nm-observed", "E-001", "-1.002", "nm-default", "INFERENCE-02"):
            assert text.count(value) == 1
    for text in requests[3:] + summaries:
        for hidden in ("raw-only", "public-only", "precheck-only", "draft-only"):
            assert hidden not in text
    assert "已交付分析" in requests[-1] and "工具观测" in requests[-1]


def test_complete_missing_evidence_fails_only_for_an_applicable_object():
    requests = []

    async def authorize(request, obj):
        pass

    def measure():
        """Return an observation without its required record ID."""
        return {"offset": -1.25, "unit": "nm"}

    def respond(request):
        requests.append(all_text(json.loads(request.content)["messages"]))
        if len(requests) in (1, 3):
            return tool_call("measure")
        return model_stream({"content": "ok"}, "stop")

    rule = ToolResultRule(model=lambda run, raw: raw, retain=(READING,))
    business = replace(application, context=ContextPolicy(Device, authorize),
                       local_tools=(measure,), tool_results={measure: rule})
    with with_model(respond, business=business) as client:
        first = ask(client, "普通问答")
        assert first["status"] == "completed"
        run = ask(client, "量测", session_id=first["session_id"], context={"device": "A08"})
        assert run["status"] == "failed"
        assert "必保字段" in run["error"]
        assert len(requests) == 3
        assert client.get("/api/sessions/" + first["session_id"]).json()["context_head_run_id"] == first["run_id"]
