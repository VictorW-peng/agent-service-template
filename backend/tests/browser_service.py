"""Loopback HTTP test service with the real Agent Service and a deterministic model."""
import asyncio
import json
import os
import re
import tempfile
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

from fastapi.responses import StreamingResponse

from app.bootstrap import application, create_app, postgres_database
from app.extensions import BusinessFailure, Login, Principal, ReadOnly, RunHooks, ToolResultRule, tool_policy
from app.framework.config.settings import api_prefix
from support.access import TestAccess
from support.http_fixture import sqlite_database
from support.runs import find_response
from support.streaming import StreamProbe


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
    if run.input == "BUDGET_EXCEEDED":
        return RunHooks(after_saved=archive, token_limit=10)
    return RunHooks(after_saved=archive)


class BrowserAccess(TestAccess):
    async def resolve(self, request):
        # Existing single-user browser cases use the test proxy's default session.
        if "session" not in request.cookies and "Authorization" not in request.headers:
            return Login(principal=Principal(user_id="alice"), session_ref="ref-alice")
        return await super().resolve(request)


auth = BrowserAccess()
business = replace(
    application,
    local_tools=(lookup, probe_public, probe_hidden, probe_broken),
    bind=bind,
    access=auth.policy,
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
