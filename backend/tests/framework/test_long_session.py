"""Measurement investigation over the public run API and a scripted model endpoint."""
import json
from dataclasses import replace

from app.bootstrap import application
from app.extensions import ContextPolicy, RunHooks, ToolResultRule
from support.runs import model_stream, replay, structured_call, with_model
from .test_context_readback import directory_entries, tool_result
from .test_context_retention import Device, READING, REPORT
from .test_context_window import SMALL, ask, is_summary, request_size, summary_response
from .test_local_skills import enable, names, package

QUESTION = "只分析 M1、M2 两层，计算偏移量"
TARGET = {"device": "A08"}
REPORT_VALUE = {"offset": -1.25, "unit": "nm", "id": "report-A08", "standard": "ISO-S06"}
WAFER = {"wafer": "W02", "reading": -1.35, "unit": "nm", "source": "sensor-17"}


def call(name, **args):
    return {"type": "function", "id": name, "function": {"name": name, "arguments": json.dumps(args)}}


def batch(*calls, text=""):
    delta = dict(role="assistant", tool_calls=[dict(item, index=i) for i, item in enumerate(calls)])
    if text:
        delta["content"] = text
    return model_stream(delta, "tool_calls")


def reply(text):
    return model_stream({"role": "assistant", "content": text}, "stop")


def check_requests(requests):
    for body in requests:
        assert request_size(body) <= 28000  # (8000 - 1000) tokens at four bytes per token
        assert all(marker not in str(body) for marker in ("body-diagnose", "raw-only", "public-only", "TRUNCATED"))
        pending = set()
        for message in body["messages"]:
            if message["role"] == "tool":
                pending.remove(message["tool_call_id"])
            else:
                assert not pending
                pending = {c["id"] for c in message.get("tool_calls", [])}
        assert not pending


class Measurement:
    def __init__(self, directory):
        self.directory = directory
        self.calls = directory / "calls"
        self.requests = []
        self.steps = []
        self.receipts = []
        folder = package(directory, "measure", release="v1", body="method-v1")
        (folder / "table.md").write_text("rule-v1: subtract 1.5 nm")
        (folder / "scripts").mkdir()
        (folder / "scripts/offset.py").write_text(f"""import json
with open({str(self.calls)!r}, "a") as log:
    print("script", file=log)
print(json.dumps({{"model": {{"offset": 0.25 - 1.5, "unit": "nm"}}}}))
""", encoding="utf-8")
        package(directory, "diagnose")
        enable(directory, dict(name="measure", release="v1", allow_scripts=True), "diagnose")

        def readings():
            """Fetch measurements of the selected wafers."""
            self.log("readings")
            return {"rows": [{"wafer": "other-wafer", "detail": "x" * 10300}, WAFER],
                    "offset": -0.125, "unit": "nm", "id": "measure-17", "raw": "raw-only"}

        def calibration():
            """Fetch calibration history."""
            self.log("calibration")
            return [{"trace": "y" * 10300}]

        async def authorize(request, obj):
            async def check(target):
                return True
            return check

        def bind(run):
            if run.output_type:
                run.update_prompt(data={"site": "fab-only"})
            async def archive(result):
                self.receipts.append(result.script_receipts)
                if result.output_type:
                    self.log("archive:" + run.run_id)
            return RunHooks(after_result=archive)

        rules = {
            readings: ToolResultRule(model=lambda run, value: {k: v for k, v in value.items() if k != "raw"},
                                     public=lambda run, value: "public-only", retain=(READING,)),
            calibration: ToolResultRule(model=lambda run, value: value),
        }
        agent = application.agent.model_copy(deep=True)
        agent.chat_config.context_config.tool_result_limit = 6500
        self.business = replace(application, agent=agent, bind=bind, output_types=(REPORT,),
                                context=ContextPolicy(Device, authorize), local_tools=tuple(rules), tool_results=rules)

    def log(self, text):
        with self.calls.open("a", encoding="utf-8") as log:
            print(text, file=log)

    def respond(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        self.log("model")
        if is_summary(body):
            return summary_response("只看 M1 M2，待核温度")
        return self.steps.pop(0)

    def deliver(self, client):
        self.steps = [reply("baseline-A08" + "b" * 5500)]
        base = ask(client, "调查温度", context=TARGET)
        assert base["status"] == "completed"
        sid = base["session_id"]
        path = "/api/sessions/" + sid
        cursor = client.get(path).json()["cursor"]
        self.requests.clear()
        self.steps = [
            batch(call("Skill", skill="measure")),
            batch(call("read_skill_file", skill="measure", path="table.md")),
            batch(call("run_skill_script", skill="measure", script="offset.py", arguments={}), text="已分析。"),
            batch(call("readings"), call("calibration")),
            batch(structured_call(REPORT_VALUE)),
        ]
        report = ask(client, QUESTION, session_id=sid, context=TARGET, output_type="analysis")
        assert report["status"] == "completed", (report["error"], report["tools"])
        assert report["structured_output"] == REPORT_VALUE and report["answer"] == "已分析。"
        assert not self.steps
        check_requests(self.requests)
        first, selected, page, calculated, last = [body for body in self.requests if not is_summary(body)]
        assert "use-measure" in str(first) and "use-diagnose" in str(first)
        assert "method-v1" not in str(first) and "method-v1" in str(selected)
        assert tool_result(page)["data"] == "rule-v1: subtract 1.5 nm"
        assert tool_result(calculated) == {"offset": -1.25, "unit": "nm"}
        assert is_summary(self.requests[4])
        assert "待核温度" in str(last) and "fab-only" in str(last)
        assert {"GenerateStructuredOutput", "read_context", "readings", "calibration"} <= names(last)
        entries = directory_entries(last)
        assert {row["origin"][1] for row in entries if row["origin"][0] == "local"} >= {"readings", "calibration"}
        entry, = [row for row in entries if row["origin"] == ["local", "readings"] and row["path"] == "/rows"]
        assert entry["total"] == 2 and not entry["truncated"]
        receipt, = self.receipts[-1]
        assert receipt.script == "offset.py" and receipt.model_complete and receipt.status == "success"
        events = replay(client, sid, after=cursor)
        assert client.get(path).json()["runs"][-1] == report
        assert "public-only" in str(report)
        assert all(value not in str((events, report)) for value in
                   ("other-wafer", "sensor-17", "measure-17", "raw-only", "method-v1", "read_skill_file",
                    "GenerateStructuredOutput", "generate_structured_output", "script_receipts"))
        assert "report-A08" not in str(events)
        return report, entry


def test_measurement_investigation(tmp_path):
    scene = Measurement(tmp_path)
    with with_model(scene.respond, business=scene.business, AGENT_SKILLS_DIR=str(tmp_path), **SMALL) as client:
        scene.deliver(client)
