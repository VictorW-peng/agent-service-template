import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import uuid4

from agentscope.message import AssistantMsg, UserMsg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from openai import APITimeoutError, AuthenticationError, PermissionDeniedError
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .agent import IncompleteModelReply, ToolExecutionError, create_model, run_agent
from .settings import PROJECT, TEMPLATE_VERSION, missing_settings
from .site import AgentSite
from .tools.catalog import open_catalog


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.missing = missing_settings()
    model = None if app.state.missing else create_model()
    app.state.model = model
    try:
        async with open_catalog() as catalog:
            app.state.catalog = catalog
            yield
    finally:
        if model is not None:
            await model.client.close()


app = FastAPI(title=PROJECT["name"], version=PROJECT["version"], lifespan=lifespan)
logger = logging.getLogger(__name__)
RUN_TIMEOUT_SECONDS = 90


class UserTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user"]
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]


class AssistantTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["assistant"]
    content: str


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messages: list[Annotated[UserTurn | AssistantTurn, Field(discriminator="role")]] = Field(min_length=1, max_length=41)

    @model_validator(mode="after")
    def validate_history(self):
        roles = [turn.role for turn in self.messages]
        expected_roles = ("user", "assistant")
        if roles[-1] != "user" or any(role != expected_roles[i % 2] for i, role in enumerate(roles)):
            raise ValueError("Messages must alternate user and assistant and end with a user turn.")
        return self


@app.get("/api/health")
def health(request: Request):
    return {"status": "ok", "app": PROJECT["name"], "version": PROJECT["version"],
            "model_configured": not request.app.state.missing, "template_version": TEMPLATE_VERSION}


@app.post("/api/runs")
async def create_run(body: RunRequest, request: Request):
    run_id = uuid4().hex
    if missing := request.app.state.missing:
        logger.warning("Run %s failed: missing model configuration (%s)", run_id, ", ".join(missing))
        return JSONResponse({"run_id": run_id, "error": "后端缺少模型配置：" + "、".join(missing)}, status_code=503)

    messages = [
        UserMsg(name="user", content=turn.content) if turn.role == "user"
        else AssistantMsg(name="assistant", content=turn.content)
        for turn in body.messages
    ]

    async def events() -> AsyncIterator[dict]:
        try:
            async with asyncio.timeout(RUN_TIMEOUT_SECONDS):
                run_tools = await request.app.state.catalog.for_run(run_id)
                async for item in run_agent(request.app.state.model, messages, run_tools):
                    yield {**item, "run_id": run_id}
        except Exception as error:
            logger.warning("Run %s failed (%s)", run_id, type(error).__name__)
            status = 502
            if isinstance(error, (TimeoutError, APITimeoutError)):
                status, detail = 504, "本次请求超时。"
            elif isinstance(error, (AuthenticationError, PermissionDeniedError)):
                detail = "模型服务拒绝访问，请检查后端 API Key 和模型权限。"
            elif isinstance(error, ToolExecutionError):
                detail = "本地工具执行失败。"
            elif isinstance(error, IncompleteModelReply):
                detail = "模型回答未完整结束，请重新提问。"
            else:
                detail = "Agent 运行失败，请检查模型端点、凭据及工具支持。"
            yield {"type": "error", "run_id": run_id, "error": detail, "status": status}

    if "text/event-stream" in request.headers.get("accept", ""):
        async def stream():
            async for item in events():
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    tools = []
    async for item in events():
        if item["type"] in {"tool", "tool_output"}:
            tools.append(item)
        elif item["type"] == "done":
            return {"run_id": run_id, "answer": item["answer"], "tools": tools}
        elif item["type"] == "error":
            return JSONResponse({"run_id": run_id, "error": item["error"]}, status_code=item["status"])


if site := os.getenv("AGENT_SITE"):
    app.mount("/", AgentSite(directory=site, html=True))
