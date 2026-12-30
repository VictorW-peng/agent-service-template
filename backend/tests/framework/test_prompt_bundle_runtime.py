"""Run-level tests for prompt bundle snapshots, refresh, and observation."""
import json

from agentscope.middleware import MiddlewareBase

from app.bootstrap import TEMPLATE_VERSION
from app.extensions import RunHooks
from app.framework.config import paths
from support.prompts import change_text, write_prompt_bundle
from support.runs import model_stream, run_metrics, with_model
from .test_knowledge_auto import assistant, ask


def test_run_snapshot_stays_pinned_while_next_run_reads_refreshed_bundle(monkeypatch, tmp_path):
    write_prompt_bundle(tmp_path, ("旧业务定义。", "旧办理流程。", "旧交付规范。"))
    monkeypatch.setattr(paths, "BUSINESS_PROMPTS_ROOT", tmp_path)
    requests = []

    def bind(run):
        class Change(MiddlewareBase):
            async def on_reply(self, agent, input_kwargs, next_handler):
                change_text(tmp_path, "BUSINESS.md", "新业务定义。")
                async for event in next_handler(**input_kwargs):
                    yield event

        return RunHooks(middlewares=(Change(),))

    def respond(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": "ok"}, "stop")

    with with_model(respond, business=assistant(bind=bind)) as client:
        first = ask(client, "第一问")
        _, first_steps = run_metrics(client, first["run_id"])
        second = ask(client, "第二问")
        _, second_steps = run_metrics(client, second["run_id"])

    assert first["status"] == second["status"] == "completed"
    first_text = requests[0]["messages"][0]["content"][0]["text"]
    second_text = requests[-1]["messages"][0]["content"][0]["text"]
    assert "旧业务定义。" in first_text and "新业务定义。" not in first_text
    assert "新业务定义。" in second_text and "旧业务定义。" not in second_text

    first_model, = [step for step in first_steps if step.kind == "model"]
    second_model, = [step for step in second_steps if step.kind == "model"]
    assert first_model.resources["prompt_bundle"] == second_model.resources["prompt_bundle"]
    assert first_model.resources["prompt_bundle"]["key"] == "test-bundle"
    assert first_model.resources["prompt_sources"]["business"] == "1.0.0"
    assert [s["priority"] for s in first_model.resources["prompt_segments"]] == [5, 10, 30, 90]
    assert first_model.resources["prompt_tokens"] > 0


def test_invalid_candidate_change_keeps_last_valid_snapshot(monkeypatch, tmp_path):
    write_prompt_bundle(tmp_path, ("有效业务定义。", "有效办理流程。", "有效交付规范。"))
    monkeypatch.setattr(paths, "BUSINESS_PROMPTS_ROOT", tmp_path)
    requests = []
    corrupt = [False]

    def bind(run):
        class Break(MiddlewareBase):
            async def on_reply(self, agent, input_kwargs, next_handler):
                if not corrupt[0]:
                    corrupt[0] = True
                    # Change the file without updating the manifest digest: candidate invalid.
                    (tmp_path / "BUSINESS.md").write_text("损坏摘要的业务定义。", encoding="utf-8")
                async for event in next_handler(**input_kwargs):
                    yield event

        return RunHooks(middlewares=(Break(),))

    def respond(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": "ok"}, "stop")

    with with_model(respond, business=assistant(bind=bind)) as client:
        first = ask(client, "第一问")
        second = ask(client, "第二问")

    assert first["status"] == second["status"] == "completed"
    for index in (0, -1):
        text = requests[index]["messages"][0]["content"][0]["text"]
        assert "有效业务定义。" in text and "损坏摘要的业务定义。" not in text


def test_default_prompt_observation_records_bundle_segments_and_budget(monkeypatch):
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": "ok"}, "stop")

    with with_model(respond, business=assistant()) as client:
        run = ask(client, "你好")
        _, steps = run_metrics(client, run["run_id"])

    model, = [step for step in steps if step.kind == "model"]
    resources = model.resources
    assert resources["prompt_sources"] == {
        "contract": "1.0.0", "agent": "1.0.0", "business": "1.0.0",
        "task_context": "1.0.0", "environment": TEMPLATE_VERSION,
        "capabilities": TEMPLATE_VERSION,
    }
    assert resources["prompt_bundle"] == {
        "key": "assistant", "version": "1.0.0",
        "app_id": "agent-service-template-backend", "environment": "default", "release_seq": 1,
    }
    assert [segment["priority"] for segment in resources["prompt_segments"]] == [5, 10, 30, 90]
    assert [segment["contributor"] for segment in resources["prompt_segments"]] == [
        "ProtectedExecutionContractContributor", "AgentPromptContributor",
        "BusinessPromptContributor", "TaskContextContributor",
    ]
    assert all(segment["tokens"] > 0 for segment in resources["prompt_segments"])
    assert resources["prompt_tokens"] > 0
    assert resources["prompt_budget"] == {
        "warn_tokens": 2400, "limit_tokens": 3200, "warn_exceeded": False,
    }
    text = requests[-1]["messages"][0]["content"][0]["text"]
    assert "当前日期为 " in text and "当前时区为 Asia/Shanghai" in text
