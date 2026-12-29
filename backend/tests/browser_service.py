"""Loopback HTTP test service with the real Agent Service and a deterministic model."""
import asyncio
import atexit
import json
import os
import re
import tempfile
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.bootstrap import application, create_app, postgres_database
from app.extensions import (
    AccessPolicy, BusinessFailure, KnowledgePlan, Login, OperationContext, OperationKey, OutputType, Preview,
    Principal, ReadOnly, RunHooks, ToolResultRule, WholeLibrary, WriteEvidence, WriteOperation, tool_policy,
)
from app.framework.config import paths as framework_paths
from app.framework.config.settings import api_prefix
from support.access import TestAccess
from support.http_fixture import sqlite_database
from support.runs import find_response, structured_call
from support.streaming import StreamProbe


def _backend_origin() -> str:
    raw = os.getenv("OPENAI_BASE_URL", "http://127.0.0.1:18741/model")
    parts = urlsplit(raw)
    if parts.scheme in ("http", "https") and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return "http://127.0.0.1:18741"


_BACKEND_ORIGIN = _backend_origin()
_KNOWLEDGE_KEY = "browser-test-knowledge-key"
_KNOWLEDGE_CONFIG_DIR = framework_paths.ROOT / ".pytest_cache"
_KNOWLEDGE_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
_KNOWLEDGE_CONFIG_FILE = _KNOWLEDGE_CONFIG_DIR / f"browser-knowledge-{os.getpid()}.json"
_KNOWLEDGE_CONFIG_FILE.write_text(
    json.dumps({
        "base_url": f"{_BACKEND_ORIGIN}/weknora",
        "key_env": "BROWSER_TEST_KNOWLEDGE_KEY",
        "timeout_seconds": 8,
        "mode": "agentic",
        "match_count": 6,
        "vector_threshold": 0.2,
        "max_chunk_chars": 1400,
        "max_total_chars": 5000,
        "libraries": {"safety": {"id": "kb-1", "enabled": True}},
    }),
    encoding="utf-8",
)
os.environ["AGENT_KNOWLEDGE_CONFIG"] = str(_KNOWLEDGE_CONFIG_FILE.relative_to(framework_paths.ROOT))
os.environ["BROWSER_TEST_KNOWLEDGE_KEY"] = _KNOWLEDGE_KEY
atexit.register(lambda: _KNOWLEDGE_CONFIG_FILE.unlink(missing_ok=True))


@asynccontextmanager
async def browser_database():
    results = os.getenv("BROWSER_TEST_RESULTS_DIR")
    if results:
        Path(results).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="browser-", dir=results) as directory:
        os.environ["AGENT_PRINCIPAL_ID"] = Path(directory).name
        # Nested Windows worktrees can exceed MAX_PATH inside a session's SDK workspace.
        os.environ["AGENT_WORKSPACE_DIR"] = "\\\\?\\" + directory if os.name == "nt" else directory
        database = sqlite_database(Path(directory) / "browser.db")
        if url := os.environ.get("BROWSER_TEST_POSTGRESQL_URL"):
            from support.approved_database import approved_database
            os.environ.update(approved_database(url, "BROWSER"))
            database = postgres_database
        async with database() as db:
            probe.listen(db[0])
            yield db


@tool_policy(ReadOnly())
async def lookup(key: str) -> str:
    """Return a test value for the supplied identifier."""
    if key == "amber":
        await asyncio.wait_for(release.wait(), timeout=45)
    return key.upper()


def _fail_public_projection(_run, _raw):
    raise ValueError("private conversion error detail")


@tool_policy(
    ReadOnly(),
    result=ToolResultRule(model=lambda _run, raw: raw, public="same", public_max_chars=24),
)
async def probe_public(mode: str):
    """Return deterministic public outputs across available, truncated, too_large, and error modes."""
    if mode == "custom_ok":
        return "CUSTOM_OK"
    if mode == "custom_throw":
        return "CUSTOM_THROW"
    if mode == "empty_list":
        return []
    if mode == "empty_obj":
        return {}
    if mode == "truncated":
        return "PUBLIC_HEAD_1234567890_TRUNCATED_TAIL_XYZ"
    if mode == "too_large":
        return {"rows": ["alpha", "beta", "gamma", "delta"]}
    if mode == "fail":
        raise RuntimeError("private probe failure detail")
    return mode


@tool_policy(
    ReadOnly(),
    result=ToolResultRule(model=lambda _run, raw: raw, public=None),
)
async def probe_hidden() -> str:
    """Return a model-only payload hidden from public conversation display."""
    return "SECRET_INTERNAL_PAYLOAD"


@tool_policy(
    ReadOnly(),
    result=ToolResultRule(model=lambda _run, raw: raw, public=_fail_public_projection),
)
async def probe_broken() -> str:
    """Return a payload whose public projection intentionally fails."""
    return "RAW_BROKEN_VALUE"


work_order_state = {"count": 0, "calls": []}


class _WorkOrderReceipt:
    def classify(self, _ctx: OperationContext, result):
        if isinstance(result, dict):
            state = result.get("state", "completed")
            if state == "unknown":
                return WriteEvidence("unknown", "return")
            if state == "rejected":
                return WriteEvidence("rejected", "return")
            return WriteEvidence(
                "completed",
                "return",
                executed_at=datetime.now(UTC),
                result_summary=result.get("summary"),
            )
        return WriteEvidence("completed", "return", executed_at=datetime.now(UTC))


def _identify_work_order(ctx: OperationContext) -> OperationKey:
    args = ctx.arguments
    return OperationKey("work_order", f"{args.get('device', 'A08')}:{args.get('reason', 'default')}")


def _describe_work_order(ctx: OperationContext) -> Preview:
    args = ctx.arguments
    device = str(args.get("device", "A08"))
    reason = str(args.get("reason", "主轴温升异常"))
    mode = str(args.get("mode", "ok"))
    return Preview(
        action="提交设备检修工单",
        target=f"加工中心 {device}",
        parameters={
            "device_id": device,
            "reason": reason,
            "priority": "P1",
            "mode": mode,
            "checklist": [
                "锁定机台派工队列",
                "通知当班维护班组",
                "导出近24小时主轴温度曲线",
                "复核油气润滑压力传感器",
                "记录备件领用预占单",
                "生成现场安全挂牌编号",
                "同步质检停线复查通知",
                "登记停机交接记录单",
            ],
        },
        impact="将在维修系统中创建正式工单并临时挂起该设备派工，提交后不可自动撤销。",
    )


@tool_policy(
    WriteOperation(
        identify=_identify_work_order,
        describe=_describe_work_order,
        confirmation="confirm",
        receipt=_WorkOrderReceipt(),
    ),
    result=ToolResultRule(model=lambda _run, raw: raw, public="same"),
)
async def submit_work_order(device: str, reason: str, mode: str = "ok") -> dict:
    """Submit a maintenance work order after explicit user confirmation."""
    work_order_state["count"] += 1
    idx = work_order_state["count"]
    work_order_state["calls"].append({"device": device, "reason": reason, "mode": mode})
    if mode == "unknown":
        return {"state": "unknown", "summary": None}
    if mode == "rejected":
        return {"state": "rejected", "summary": None}
    return {
        "state": "completed",
        "ticket_no": f"WO-2026-{idx:04d}",
        "summary": f"MES 已受理工单 #WO-2026-{idx:04d}（设备 {device}）",
    }


class RiskActionItem(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    action: str
    owner: str


class RiskAnalysisModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", validate_default=True)
    mode: str = "default"
    device: str = "A08"
    risk_level: str
    verified: bool = True
    archived: bool = False
    score: float = 0.0
    note: str | None = None
    summary: str = ""
    empty_map: dict[str, str] = Field(default_factory=dict)
    empty_list: list[str] = Field(default_factory=list)
    layers: list[RiskActionItem] = Field(default_factory=list)


RISK_ANALYSIS = OutputType(
    name="risk_analysis",
    description="设备风险评估",
    schema=RiskAnalysisModel,
)


class ArchiveUnconfirmed(BusinessFailure):
    code = "archive_unconfirmed"
    public_message = "报告归档未确认，请核对后重试"


archive_release = asyncio.Event()
strict_entered = asyncio.Event()
strict_release = asyncio.Event()
retired_output_types: set[str] = set()
run_output_types: dict[str, str] = {}
citation_rules: dict[str, str] = {
    "doc-manual": "allow",
    "doc-restricted": "deny",
    "doc-unconfigured": "missing",
    "doc-error": "error",
}


def bind(run):
    if run.output_type:
        run_output_types[run.run_id] = run.output_type

    async def archive(_result):
        if run.input == "ARCHIVE_HOLD":
            await asyncio.wait_for(archive_release.wait(), timeout=45)
        elif run.input == "ARCHIVE_FAIL":
            raise ArchiveUnconfirmed("private upstream detail")
        elif run.input == "ARCHIVE_OPTIONAL":
            try:
                raise OSError("optional audit offline")
            except OSError:
                pass

    if run.input == "ARCHIVE_HOLD":
        archive_release.clear()
    if run.input == "CITE_DEMO":
        return RunHooks(knowledge=KnowledgePlan(mode="auto", evidence="assist"))
    if run.input == "PURE_STRUCTURED":
        return RunHooks(
            knowledge=KnowledgePlan(mode="auto", evidence="assist"),
            after_result=archive,
        )
    if run.input == "STRICT_HOLD":
        strict_entered.clear()
        strict_release.clear()
        return RunHooks(knowledge=KnowledgePlan(mode="auto", required=("safety",), evidence="required"))
    if run.input == "BUDGET_EXCEEDED":
        return RunHooks(after_result=archive, token_limit=10)
    return RunHooks(after_result=archive)


class BrowserAccess(TestAccess):
    def __init__(self):
        super().__init__()
        self.policy = AccessPolicy(resolve=self.resolve, decide=self.decide, knowledge_scope=self.knowledge_scope)

    async def resolve(self, request):
        # Existing single-user browser cases use the test proxy's default session.
        if "session" not in request.cookies and "Authorization" not in request.headers:
            return Login(principal=Principal(user_id="alice"), session_ref="ref-alice")
        return await super().resolve(request)

    async def knowledge_scope(self, login, target):
        return WholeLibrary()


async def open_original(login, source):
    mode = citation_rules.get(source.document_id, "allow")
    if mode == "deny":
        raise PermissionError("single document access denied")
    if mode == "missing":
        return None
    if mode == "error":
        raise RuntimeError("downstream document resolver unavailable")
    return f"{_BACKEND_ORIGIN}/mock-docs/{source.document_id}"


auth = BrowserAccess()
business = replace(
    application,
    local_tools=(lookup, probe_public, probe_hidden, probe_broken, submit_work_order),
    output_types=(RISK_ANALYSIS,),
    bind=bind,
    access=auth.policy,
    knowledge=KnowledgePlan(mode="agentic"),
    open_original=open_original,
)
app = create_app(database=browser_database, business=business)


class _RetiredOutputTypeMiddleware:
    """Pure ASGI middleware to avoid BaseHTTPMiddleware buffering/canceling SSE streams."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and retired_output_types and scope.get("method") == "POST":
            prefix = api_prefix()
            path = scope.get("path", "")
            if path.startswith(f"{prefix}/runs/") and path.endswith("/retry"):
                rid = path[len(f"{prefix}/runs/") : -len("/retry")]
                if run_output_types.get(rid) in retired_output_types:
                    response = JSONResponse(
                        {"detail": "原输出类型已下线或不可用，请重新选择输出类型。"},
                        status_code=409,
                    )
                    await response(scope, receive, send)
                    return
        await self.app(scope, receive, send)


app.add_middleware(_RetiredOutputTypeMiddleware)
release = asyncio.Event()
probe = StreamProbe(app, api_prefix())


def frame(delta, reason=None, usage=None):
    choice = {"index": 0, "delta": delta, "finish_reason": reason}
    chunk = {"id": "browser-test", "object": "chat.completion.chunk", "created": 1,
             "model": "browser-test", "choices": [choice]}
    if usage is not None:
        chunk["usage"] = usage
    return f"data: {json.dumps(chunk)}\n\n"


def usage_tail(prompt_tokens: int, completion_tokens: int):
    chunk = {
        "id": "browser-test",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "browser-test",
        "choices": [],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    }
    return f"data: {json.dumps(chunk)}\n\n"


@app.post("/model/admission/{action}")
async def admission(action: str):
    if action == "deny":
        auth.denied.add(("alice", "agent"))
    else:
        auth.denied.clear()


@app.post("/model/archive/release")
async def release_archive():
    archive_release.set()


@app.post("/model/release")
async def release_stream():
    release.set()


@app.get("/model/strict/held")
async def wait_strict_held():
    await asyncio.wait_for(strict_entered.wait(), timeout=15)
    return {"held": True}


@app.post("/model/strict/release")
async def release_strict():
    strict_release.set()


@app.post("/model/citation-rule/{doc_id}/{mode}")
async def set_citation_rule(doc_id: str, mode: str):
    if mode not in ("allow", "deny", "missing", "error"):
        raise HTTPException(422, "invalid citation mode")
    citation_rules[doc_id] = mode
    return {"doc_id": doc_id, "mode": mode}


@app.get("/mock-docs/{doc_id}")
async def mock_original_doc(doc_id: str):
    return HTMLResponse(
        f"<!doctype html><html><head><title>原文：{doc_id}</title></head>"
        f"<body><main><h1>原文文档：{doc_id}</h1><p>已通过实时鉴权打开原文。</p></main></body></html>"
    )


@app.post("/weknora/knowledge-search")
async def mock_weknora_search(request: Request):
    if request.headers.get("X-API-Key") != _KNOWLEDGE_KEY:
        raise HTTPException(401, "invalid knowledge key")
    rows = [
        {
            "knowledge_base_id": "kb-1",
            "knowledge_id": "doc-manual",
            "id": "chunk-1",
            "knowledge_title": "A08 设备维护规程",
            "content": "压力超过 4.2MPa 须立即停机复核。",
            "source_locators": [{"type": "pdf", "page": 18}],
        },
        {
            "knowledge_base_id": "kb-1",
            "knowledge_id": "doc-restricted",
            "id": "chunk-2",
            "knowledge_title": "内部巡检细则",
            "content": "双人复核阀门状态并登记巡检单。",
            "source_locators": [{"type": "section", "section": 3}],
        },
        {
            "knowledge_base_id": "kb-1",
            "knowledge_id": "doc-unconfigured",
            "id": "chunk-3",
            "knowledge_title": "离线归档说明",
            "content": "历史归档记录仅提供摘要查阅。",
            "source_locators": [{"type": "docx", "block": 5}],
        },
        {
            "knowledge_base_id": "kb-1",
            "knowledge_id": "doc-error",
            "id": "chunk-4",
            "knowledge_title": "外部工艺标准",
            "content": "温度阈值详见参数表第 2-4 行。",
            "source_locators": [{"type": "sheet", "sheet": "参数表", "row_start": 2, "row_end": 4}],
        },
    ]
    return {
        "success": True,
        "data": rows,
        "meta": {"rerank": {"outcome": "ok", "result_count": len(rows), "candidate_count": len(rows)}},
    }


@app.post("/model/work-orders/reset")
async def reset_work_orders():
    work_order_state["count"] = 0
    work_order_state["calls"].clear()
    app.state.runs.confirmation_timeout = 120
    return {"count": 0}


@app.get("/model/work-orders")
async def get_work_orders():
    return {"count": work_order_state["count"], "calls": list(work_order_state["calls"])}


@app.post("/model/confirmation-timeout")
async def set_confirmation_timeout(payload: dict):
    app.state.runs.confirmation_timeout = float(payload["seconds"])
    return {"confirmation_timeout": app.state.runs.confirmation_timeout}


@app.post("/model/retire-output-type/{name}")
async def retire_output_type(name: str):
    retired_output_types.add(name)
    return {"retired": sorted(retired_output_types)}


@app.post("/model/restore-output-types")
async def restore_output_types():
    retired_output_types.clear()
    return {"retired": []}


@app.post("/model/chat/completions")
async def completion(payload: dict):
    messages = payload["messages"]
    questions = [message["content"] for message in messages if message["role"] == "user"]
    # The SDK may represent text as a list of typed content parts.
    questions = [q if isinstance(q, str) else "".join(p["text"] for p in q if p["type"] == "text")
                 for q in questions]
    questions = [q for q in questions if not q.startswith("<system-reminder>")]
    question = questions[-1]

    if question == probe.question:
        return StreamingResponse(probe.chunks(frame), media_type="text/event-stream")

    struct_tool = next(
        (t for t in payload.get("tools", ()) if t.get("function", {}).get("name") == "GenerateStructuredOutput"),
        None,
    )
    uses_envelope = bool(
        struct_tool
        and "result" in struct_tool.get("function", {}).get("parameters", {}).get("properties", {})
    )

    def structured_delta(data: dict, citations: list[dict] | None = None, text: str = ""):
        args = {"result": data, "citations": citations or []} if uses_envelope else data
        delta = {"role": "assistant", "tool_calls": [structured_call(args)]}
        if text:
            delta["content"] = text
        return frame(delta, "tool_calls")

    async def chunks():
        if question == "FAKE_JSON_FAIL":
            yield frame({"content": '{"risk_level":"fake_high","score":99}'})
            return
        elif struct_tool is not None and question == "TEXT_AND_STRUCTURED":
            yield structured_delta(
                {
                    "mode": "default",
                    "device": "A08",
                    "risk_level": "medium",
                    "verified": True,
                    "archived": False,
                    "score": 68.5,
                    "note": None,
                    "summary": "设备 A08 处于中度风险，建议安排常规巡检。",
                    "empty_map": {},
                    "empty_list": [],
                    "layers": [{"action": "复核润滑油位", "owner": "巡检班组"}],
                },
                text="已完成设备 A08 风险初评，详细结构化结果如下。",
            )
            yield "data: [DONE]\n\n"
            return
        elif struct_tool is not None and question == "PURE_STRUCTURED":
            yield structured_delta(
                {
                    "mode": "default",
                    "device": "A08",
                    "risk_level": "high",
                    "verified": True,
                    "archived": False,
                    "score": 92.5,
                    "note": None,
                    "summary": "纯结构化风险评估终稿，包含嵌套数组与空集合字段。",
                    "empty_map": {},
                    "empty_list": [],
                    "layers": [{"action": "立即停机复核主轴", "owner": "维保班组"}],
                },
                citations=[
                    {"path": "/risk_level", "numbers": [1]},
                    {"path": "/layers/0/action", "numbers": [2]},
                ],
                text="",
            )
            yield "data: [DONE]\n\n"
            return
        elif struct_tool is not None and question == "STRUCTURED_CUSTOM":
            yield structured_delta(
                {
                    "mode": "custom_card",
                    "device": "A08",
                    "risk_level": "low",
                    "verified": True,
                    "archived": False,
                    "score": 18.0,
                    "note": None,
                    "summary": "低风险自定义卡片测试。",
                    "empty_map": {},
                    "empty_list": [],
                    "layers": [],
                },
                text="",
            )
            yield "data: [DONE]\n\n"
            return
        elif struct_tool is not None and question == "STRUCTURED_THROW":
            yield structured_delta(
                {
                    "mode": "throw_card",
                    "device": "A08",
                    "risk_level": "critical",
                    "verified": True,
                    "archived": False,
                    "score": 99.0,
                    "note": None,
                    "summary": "自定义渲染器抛错回退测试。",
                    "empty_map": {},
                    "empty_list": [],
                    "layers": [],
                },
                text="",
            )
            yield "data: [DONE]\n\n"
            return
        elif question == "OUTPUT_STATUS_MATRIX" and any(m.get("tool_call_id") == "m_broken" for m in messages):
            answer = "output status matrix verified"
        elif question == "OUTPUT_STATUS_MATRIX":
            tool_names = {t["function"]["name"] for t in payload["tools"]}
            if not {"probe_public", "probe_hidden", "probe_broken"}.issubset(tool_names):
                yield find_response("probe_public", "probe_hidden", "probe_broken").content
                return
            matrix_calls = [
                ("m_custom_ok", "probe_public", {"mode": "custom_ok"}),
                ("m_custom_throw", "probe_public", {"mode": "custom_throw"}),
                ("m_empty_list", "probe_public", {"mode": "empty_list"}),
                ("m_empty_obj", "probe_public", {"mode": "empty_obj"}),
                ("m_truncated", "probe_public", {"mode": "truncated"}),
                ("m_too_large", "probe_public", {"mode": "too_large"}),
                ("m_fail", "probe_public", {"mode": "fail"}),
                ("m_hidden", "probe_hidden", {}),
                ("m_broken", "probe_broken", {}),
            ]
            calls = [
                {
                    "index": i,
                    "id": cid,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
                for i, (cid, name, args) in enumerate(matrix_calls)
            ]
            yield frame({"role": "assistant", "tool_calls": calls}, "tool_calls")
            yield "data: [DONE]\n\n"
            return
        elif question == "BUDGET_EXCEEDED":
            tool_names = {t["function"]["name"] for t in payload["tools"]}
            if "lookup" not in tool_names:
                yield find_response("lookup").content
                return
            if not any(m.get("tool_call_id") == "budget_first" for m in messages):
                calls = [
                    {
                        "index": 0,
                        "id": "budget_first",
                        "type": "function",
                        "function": {"name": "lookup", "arguments": json.dumps({"key": "jade"})},
                    }
                ]
                yield frame({"role": "assistant", "tool_calls": calls}, "tool_calls")
                yield usage_tail(2, 1)
                yield "data: [DONE]\n\n"
                return
            calls = [
                {
                    "index": 0,
                    "id": "budget_second",
                    "type": "function",
                    "function": {"name": "lookup", "arguments": json.dumps({"key": "jade"})},
                }
            ]
            yield frame({"role": "assistant", "content": "已保存的部分排查结论"})
            yield frame({"tool_calls": calls}, "tool_calls")
            yield usage_tail(8, 8)
            yield "data: [DONE]\n\n"
            return
        elif question == "LOOKUP_PAIR" and any(m.get("tool_call_id") == "jade" for m in messages):
            answer = "tools finished"
        elif question == "LOOKUP_PAIR":
            if "lookup" not in {t["function"]["name"] for t in payload["tools"]}:
                yield find_response("lookup").content
                return
            release.clear()
            calls = [{"index": i, "id": key, "type": "function",
                      "function": {"name": "lookup", "arguments": json.dumps({"key": key})}}
                     for i, key in enumerate(("amber", "jade"))]
            yield frame({"role": "assistant", "tool_calls": calls}, "tool_calls")
            yield "data: [DONE]\n\n"
            return
        elif question == "TRUNCATE_STREAM":
            yield frame({"content": "partial"})
            return
        elif question == "LONG_ANSWER":
            answer = "x" * 16001
        elif question == "STREAM_RECALL":
            markers = re.findall(r"M\d{4}\.", json.dumps(messages))
            answer = markers[-1] if markers else "missing"
        elif question == "continue":
            answer = "continued" if "x" * 16001 in json.dumps(messages) else "missing"
        elif question == "CITE_DEMO":
            answer = (
                "根据设备维护规程，压力超限时须立即停机复核[1]，并由双人登记巡检单[2]。"
                "离线归档参考[3]，工艺标准参考[4]。\n\n"
                "行内代码下标示例：`arr[0]` 与 `items[1]`。\n\n"
                "```python\n"
                "values = [10, 20]\n"
                "first = values[0]\n"
                "second = values[1]\n"
                "```"
            )
        elif question == "STRICT_HOLD":
            yield frame({"content": "强制依据核验结论[1"})
            strict_entered.set()
            await asyncio.wait_for(strict_release.wait(), timeout=45)
            answer = "]：压力超限必须停机复核。"
        elif question == "HOLD_STREAM":
            release.clear()
            yield frame({"content": "first"})
            await asyncio.wait_for(release.wait(), timeout=45)
            answer = " second"
        elif question == "RICH_MEDIA_STREAM":
            parts = [
                "### 实时分析\n\n- [x] 数据采集完成\n- [ ] 人工复核\n\n",
                "| 通道 | 数值 |\n| --- | --- |\n| CH1 | 98.6 |\n\n",
                "```ts\nconst rate: number = 98.6;\n```\n\n",
                "公式 $y = kx + b$：\n\n$$\n\\frac{a+b}{2}\n$$\n\n",
                "```mermaid\nflowchart LR\n  A[采集] --> B[分析]\n```",
            ]
            for idx, part in enumerate(parts):
                yield frame({"content": part}, "stop" if idx == len(parts) - 1 else None)
                await asyncio.sleep(0.02)
            yield "data: [DONE]\n\n"
            return
        elif question.startswith("CONFIRM_"):
            last_user_idx = max(i for i, m in enumerate(messages) if m["role"] == "user")
            turn_messages = messages[last_user_idx + 1:]
            wo_results = [m for m in turn_messages if m.get("role") == "tool" and m.get("tool_call_id") == "wo_call_1"]
            mode = "unknown" if "UNKNOWN" in question else "rejected" if "UPSTREAM_REJECT" in question else "ok"
            if wo_results:
                raw_content = wo_results[-1].get("content", "")
                tool_text = raw_content if isinstance(raw_content, str) else json.dumps(raw_content, ensure_ascii=False)
                if "WO-2026-" in tool_text:
                    answer = "工单已成功创建并派发，请关注现场维修进度。"
                elif "未知" in tool_text or "核实" in tool_text or "unknown" in tool_text.lower():
                    answer = "工单提交结果待核实，请勿重复提交，请先在维修系统中核对回执。"
                else:
                    answer = "已收到你的拒绝或取消决定，未执行任何业务写入。以下为只读排查建议：1. 目视检查油气润滑分配器压力表；2. 对比最近 24 小时主轴温升曲线。"
            else:
                if "submit_work_order" not in {t["function"]["name"] for t in payload["tools"]}:
                    yield find_response("submit_work_order").content
                    return
                calls = [{
                    "index": 0,
                    "id": "wo_call_1",
                    "type": "function",
                    "function": {
                        "name": "submit_work_order",
                        "arguments": json.dumps({"device": "A08", "reason": question, "mode": mode}, ensure_ascii=False),
                    },
                }]
                yield frame({"role": "assistant", "tool_calls": calls}, "tool_calls")
                yield "data: [DONE]\n\n"
                return
        elif question == "recall":
            answer = " / ".join(questions[:-1]) or "fresh"
        else:
            answer = "received " + question
        yield frame({"content": answer}, "stop")
        yield "data: [DONE]\n\n"
    return StreamingResponse(chunks(), media_type="text/event-stream")
