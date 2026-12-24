"""Loopback HTTP test service with the real Agent Service and a deterministic model."""
import asyncio
import atexit
import json
import os
import re
import tempfile
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse

from app.bootstrap import application, create_app, postgres_database
from app.extensions import (
    AccessPolicy, BusinessFailure, KnowledgePlan, Login, Principal, ReadOnly, RunHooks, ToolResultRule,
    WholeLibrary, tool_policy,
)
from app.framework.config import paths as framework_paths
from app.framework.config.settings import api_prefix
from support.access import TestAccess
from support.http_fixture import sqlite_database
from support.runs import find_response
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
            os.environ["POSTGRESQL_DATABASE_URL"] = url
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


class ArchiveUnconfirmed(BusinessFailure):
    code = "archive_unconfirmed"
    public_message = "报告归档未确认，请核对后重试"


archive_release = asyncio.Event()
strict_entered = asyncio.Event()
strict_release = asyncio.Event()
citation_rules: dict[str, str] = {
    "doc-manual": "allow",
    "doc-restricted": "deny",
    "doc-unconfigured": "missing",
    "doc-error": "error",
}


def bind(run):
    async def archive(answer):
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
    if run.input == "STRICT_HOLD":
        strict_entered.clear()
        strict_release.clear()
        return RunHooks(knowledge=KnowledgePlan(mode="auto", required=("safety",), evidence="required"))
    if run.input == "BUDGET_EXCEEDED":
        return RunHooks(after_saved=archive, token_limit=10)
    return RunHooks(after_saved=archive)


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
    local_tools=(lookup, probe_public, probe_hidden, probe_broken),
    bind=bind,
    access=auth.policy,
    knowledge=KnowledgePlan(mode="agentic"),
    open_original=open_original,
)
app = create_app(database=browser_database, business=business)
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

    async def chunks():
        if question == "OUTPUT_STATUS_MATRIX" and any(m.get("tool_call_id") == "m_broken" for m in messages):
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
        elif question == "recall":
            answer = " / ".join(questions[:-1]) or "fresh"
        else:
            answer = "received " + question
        yield frame({"content": answer}, "stop")
        yield "data: [DONE]\n\n"
    return StreamingResponse(chunks(), media_type="text/event-stream")
