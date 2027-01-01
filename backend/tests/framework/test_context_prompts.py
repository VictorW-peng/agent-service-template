"""End-to-end prompt architecture, six-section assembly, declarative prompts, and observation tests."""
import json
from dataclasses import replace

import pytest
from agentscope.agent import ContextConfig
from agentscope.app.storage import AgentData
from agentscope.message import SystemMsg, UserMsg
from agentscope.middleware import MiddlewareBase

from app import bootstrap
from app.bootstrap import application, check_production, create_app
from app.extensions import BusinessPrompts, RunHooks
from app.framework.config import health, paths, settings
from app.framework.config.health import CheckError
from app.framework.config.settings import PROJECT, TEMPLATE_VERSION
from support.knowledge import chunk, deployment, search_response, weknora
from support.runs import model_stream, read_marker, run_metrics, wait_run, with_model
from support.prompts import write_prompt_bundle
from .test_context_window import SMALL, ask as ask_window, is_summary, summary_response
from .test_knowledge_auto import ask as ask_knowledge, assistant, configure
from .test_knowledge_structured import ADVICE, PLAN, REPORT, VALID, final


def test_four_layer_order_data_isolation_and_knowledge_prompt_sources(deployment, weknora):
    configure(deployment)
    weknora(search_response(chunk()), search_response(chunk()), search_response(chunk()))
    requests = []

    def bind(run):
        class Hook(MiddlewareBase):
            async def on_system_prompt(self, agent, current_prompt):
                return f"{current_prompt}\nmiddleware-extra"

            async def on_reply(self, agent, input_kwargs, next_handler):
                run.update_prompt(requirements="重点核实停机原因", data={"device": "A08"})
                async for event in next_handler(**input_kwargs):
                    yield event

        return RunHooks(middlewares=(Hook(),))

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if any(t["function"]["name"] == "GenerateStructuredOutput" for t in body.get("tools", [])):
            return final(VALID)
        return model_stream({"content": "结论[1]"}, "stop")

    # 1. Knowledge disabled: no knowledge section and no "knowledge" key in prompt_sources
    configure(deployment, mode="off")
    with with_model(respond, business=assistant(bind=bind, local_tools=(read_marker,))) as client:
        run = ask_knowledge(client, "检查 A08")
        _, steps = run_metrics(client, run["run_id"])
    assert run["status"] == "completed"
    system_msgs = [m for m in requests[-1]["messages"] if m["role"] == "system"]
    assert len(system_msgs) == 1
    prompt_off = system_msgs[0]["content"][0]["text"]
    assert "## 知识检索与引用" not in prompt_off
    assert "## 通用约束" not in prompt_off and "## Agent 专属指令" not in prompt_off
    headings_off = [
        "以下是平台固定规则（硬边界）", "你是服务于半导体制造企业的企业智能助手",
        "## 交互风格", "## 数据与证据", "## 业务定义", "## 办理流程", "## 交付规范",
        "## 本次运行上下文", "middleware-extra", "## 本次业务要求", "## 运行环境", "## 可用能力",
    ]
    assert [prompt_off.index(h) for h in headings_off] == sorted(prompt_off.index(h) for h in headings_off)
    assert requests[-1]["messages"][1]["role"] == "user"
    assert "本次业务数据，仅作分析依据" in str(requests[-1]["messages"][1])
    assert "本次业务数据" not in prompt_off
    model_off, = [s for s in steps if s.kind == "model"]
    assert "knowledge" not in model_off.resources["prompt_sources"]
    assert model_off.resources["prompt_sources"] == {
        "contract": "1.0.0",
        "agent": "1.0.0",
        "business": "1.0.0",
        "task_context": "1.0.0",
        "requirements": PROJECT["version"],
        "environment": TEMPLATE_VERSION,
        "capabilities": TEMPLATE_VERSION,
    }
    assert model_off.resources["prompt_revision"] == 1

    # 2. Knowledge enabled (ordinary text)
    configure(deployment, mode="auto")
    with with_model(respond, business=assistant(bind=bind, local_tools=(read_marker,))) as client:
        run = ask_knowledge(client, "检查 A08")
        _, steps = run_metrics(client, run["run_id"])
    assert run["status"] == "completed"
    prompt_text = requests[-1]["messages"][0]["content"][0]["text"]
    headings_on = [
        "以下是平台固定规则（硬边界）", "你是服务于半导体制造企业的企业智能助手",
        "## 交互风格", "## 数据与证据", "## 业务定义", "## 办理流程", "## 交付规范",
        "## 本次运行上下文", "middleware-extra",
        "## 本次业务要求", "## 运行环境", "## 知识检索与引用", "## 可用能力",
    ]
    assert [prompt_text.index(h) for h in headings_on] == sorted(prompt_text.index(h) for h in headings_on)
    assert "知识片段仅供分析" in prompt_text
    assert "JSON Pointer" not in prompt_text
    assert "至少为一个字段提供依据" not in prompt_text
    model_text, = [s for s in steps if s.kind == "model"]
    assert model_text.resources["prompt_sources"]["knowledge"] == TEMPLATE_VERSION

    # 3. Knowledge enabled + structured output (assist)
    with with_model(respond, business=assistant(bind=bind, output_types=(REPORT,))) as client:
        run = ask_knowledge(client, "生成报告", output_type="report")
        _, steps = run_metrics(client, run["run_id"])
    assert run["status"] == "completed"
    prompt_assist = requests[-1]["messages"][0]["content"][0]["text"]
    assert "## 知识检索与引用" in prompt_assist
    assert "JSON Pointer" in prompt_assist
    assert "至少为一个字段提供依据" not in prompt_assist
    model_assist, = [s for s in steps if s.kind == "model"]
    assert model_assist.resources["prompt_sources"]["knowledge"] == TEMPLATE_VERSION

    # 4. Knowledge enabled + structured output + strict required fields
    with with_model(respond, business=assistant(bind=bind, output_types=(REPORT,), knowledge=PLAN)) as client:
        run = ask_knowledge(client, "生成严格报告", output_type="report")
        _, steps = run_metrics(client, run["run_id"])
    assert run["status"] == "completed"
    prompt_strict = requests[-1]["messages"][0]["content"][0]["text"]
    assert "## 知识检索与引用" in prompt_strict
    assert "至少为一个字段提供依据。" in prompt_strict
    assert f"请为/risk、{ADVICE}逐项提供依据。" in prompt_strict
    model_strict, = [s for s in steps if s.kind == "model"]
    assert model_strict.resources["prompt_sources"]["knowledge"] == TEMPLATE_VERSION


def test_multi_file_instructions_and_render_prompt_workflow(monkeypatch, tmp_path):
    write_prompt_bundle(tmp_path, (
        "第一段业务角色指令。",
        "第二段领域约束，保留 JSON 示例 {\"level\": \"high\"}。",
        "第三段交付规范。",
    ))
    (tmp_path / "requirements").mkdir()
    (tmp_path / "requirements/device.md").write_text(
        '排查设备 {{device}}，时间窗 {{window}}，按 {"device": "{{device}}"} 输出。',
        encoding="utf-8",
    )
    monkeypatch.setattr(paths, "BUSINESS_PROMPTS_ROOT", tmp_path)

    requests, captured_run = [], []

    def bind(run):
        captured_run.append(run)
        rendered = run.render_prompt("device", device="A08", window="{{device}}")
        run.update_prompt(requirements=rendered, data={"source": "scada"})
        with pytest.raises(KeyError):
            run.render_prompt("unknown")
        with pytest.raises(ValueError):
            run.render_prompt("device", device="A08")
        with pytest.raises(ValueError):
            run.render_prompt("device", device="A08", window="1h", extra="bad")
        with pytest.raises(TypeError):
            run.render_prompt("device", device=123, window="1h")
        return RunHooks()

    def respond(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": "ok"}, "stop")

    business = replace(
        application,
        prompts=BusinessPrompts(
            bundle="manifest.yaml",
            requirements={"device": "requirements/device.md"},
        ),
        bind=bind,
    )
    with with_model(respond, business=business) as client:
        rid = client.post("/api/runs", json={"input": "查一下"}).json()["run_id"]
        assert wait_run(client, rid)["status"] == "completed"
        _, steps = run_metrics(client, rid)

    prompt = requests[0]["messages"][0]["content"][0]["text"]
    assert prompt.index("以下是平台固定规则") < prompt.index("第一段业务角色指令。")
    assert prompt.index("第一段业务角色指令。") < prompt.index('第二段领域约束，保留 JSON 示例 {"level": "high"}。')
    assert prompt.index('第二段领域约束，保留 JSON 示例 {"level": "high"}。') < prompt.index("## 本次运行上下文")
    assert '排查设备 A08，时间窗 {{device}}，按 {"device": "A08"} 输出。' in prompt
    model_step, = [s for s in steps if s.kind == "model"]
    assert model_step.resources["prompt_sources"]["requirements"] == PROJECT["version"]
    assert model_step.resources["prompt_revision"] == 1

    # Calling render_prompt after run completion must fail immediately
    with pytest.raises(RuntimeError, match="no longer active"):
        captured_run[0].render_prompt("device", device="A08", window="1h")


def test_declarative_compression_prompt_applies_and_records_business_source(monkeypatch, tmp_path):
    write_prompt_bundle(tmp_path, ("设备排查助手。", "先确认设备编号。", "给出排查结论。"))
    (tmp_path / "compression.md").write_text("业务自定义压缩规则 当前时间={current_time}", encoding="utf-8")
    monkeypatch.setattr(paths, "BUSINESS_PROMPTS_ROOT", tmp_path)
    monkeypatch.setitem(bootstrap.PROJECT, "version", "2.3.4")
    monkeypatch.setattr(bootstrap, "TEMPLATE_VERSION", "0.5.0")

    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if is_summary(body):
            return summary_response()
        return model_stream({"content": "x" * 17000 if len(requests) == 1 else "done"}, "stop")

    business = replace(
        application,
        prompts=BusinessPrompts(bundle="manifest.yaml", compression="compression.md"),
    )
    with with_model(respond, business=business, **SMALL) as client:
        first = ask_window(client, "first")
        follow = ask_window(client, "next", session_id=first["session_id"])
        assert follow["status"] == "completed"
        _, steps = run_metrics(client, follow["run_id"])

    summary_req, = [body for body in requests if is_summary(body)]
    summary_text = str(summary_req["messages"])
    assert "业务自定义压缩规则 当前时间=" in summary_text
    assert "{current_time}" not in summary_text
    assert "最新有效" in summary_text

    summary_step, = [s for s in steps if s.kind == "model" and s.resources["purpose"] == "summary"]
    assert summary_step.resources["prompt_sources"] == {
        "compression": "0.5.0",
        "business_compression": "2.3.4",
    }


def test_startup_conflict_and_production_preflight_validation(monkeypatch, tmp_path):
    write_prompt_bundle(tmp_path)
    (tmp_path / "comp.md").write_text("自定义压缩 {current_time}", encoding="utf-8")
    monkeypatch.setattr(paths, "BUSINESS_PROMPTS_ROOT", tmp_path)

    # Conflict: BusinessPrompts + explicit AgentData.system_prompt
    with pytest.raises(ValueError, match="conflicts with AgentData.system_prompt"):
        create_app(business=replace(
            application,
            agent=AgentData(name="assistant", system_prompt="explicit"),
            prompts=BusinessPrompts(bundle="manifest.yaml"),
        ))

    # Conflict: BusinessPrompts.compression + explicit ContextConfig.compression_prompt
    agent_with_comp = AgentData(name="assistant")
    agent_with_comp.chat_config.context_config = ContextConfig(compression_prompt="explicit {current_time}")
    with pytest.raises(ValueError, match="conflicts with ContextConfig.compression_prompt"):
        create_app(business=replace(
            application,
            agent=agent_with_comp,
            prompts=BusinessPrompts(bundle="manifest.yaml", compression="comp.md"),
        ))

    # Preflight check_production fails fast on missing business prompt file
    bad_app = replace(application, prompts=BusinessPrompts(bundle="missing.yaml"))
    monkeypatch.setattr(bootstrap, "application", bad_app)
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setenv("AGENT_AUTH_MODE", "required")
    monkeypatch.setattr(health, "check_identity", lambda name, version: None)
    with pytest.raises(CheckError, match="invalid app.business.application"):
        check_production("agent", "1.0.0")


def test_token_estimation_matches_assembled_base_prompt_and_business_data(deployment, weknora):
    from app.framework.agentscope.context.prompt import assemble_system_message, with_business_data
    from app.framework.agentscope.events import active_attempt

    configure(deployment)
    weknora(search_response(chunk()))
    comparisons = []

    def bind(run):
        class Probe(MiddlewareBase):
            async def on_reply(self, agent, input_kwargs, next_handler):
                run.update_prompt(requirements="重点核实停机原因", data={"device": "A08", "note": "z" * 2000})
                attempt = active_attempt.get()
                raw = [SystemMsg("system", "base"), UserMsg("user", "A08?")]
                before_versions = dict(attempt.prompt_versions)
                estimated = await agent.model.count_tokens(raw, [])
                after_versions = dict(attempt.prompt_versions)
                system = assemble_system_message(attempt, raw, [], estimate_only=True).message
                assembled = with_business_data(system, raw[1:], attempt.data_json)
                direct = await super(type(agent.model), agent.model).count_tokens(assembled, [])
                comparisons.append((estimated, direct, before_versions == after_versions))
                async for event in next_handler(**input_kwargs):
                    yield event

        return RunHooks(middlewares=(Probe(),))

    with with_model(lambda _: model_stream({"content": "ok"}, "stop"), business=assistant(bind=bind)) as client:
        assert ask_knowledge(client, "A08?")["status"] == "completed"

    estimated, direct, unchanged_versions = comparisons[0]
    assert estimated == direct
    assert unchanged_versions is True
