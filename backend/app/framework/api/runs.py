from inspect import iscoroutinefunction, signature

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from ..runtime.access import access_timeout
from ..runtime.errors import AccessUnavailable, ConfirmationConflict, ContextChanged, ObjectDenied, OutputTypeUnavailable
from .local_preview import preview_page
from .schemas import Decision, RunRequest, ThinkingChoice, public_run

api = APIRouter()


def check_thinking(request, choice):
    if choice.thinking_enabled is not None and not request.app.state.thinking_control["supported"]:
        raise HTTPException(422, "当前模型不支持切换深度思考。")


def require_model(request):
    if missing := request.app.state.missing:
        raise HTTPException(503, "后端缺少模型配置：" + "、".join(missing))


async def authorize(policy, request, context):
    try:
        async with access_timeout(request.state.access.timeout, deadline=request.state.access_deadline):
            recheck = await policy.authorize(request, context)
        if recheck is not None:
            if not (iscoroutinefunction(recheck) or iscoroutinefunction(getattr(recheck, "__call__", None))):
                raise TypeError("Expected asynchronous recheck")
            signature(recheck).bind(None)
        return recheck
    except PermissionError:
        raise ObjectDenied from None
    except Exception:
        raise AccessUnavailable from None


def register_runs(app, policy, output_type_names=(), *, prefix="/api"):
    output_type_names = frozenset(output_type_names)
    body_type = RunRequest
    if policy:
        class ContextRequest(RunRequest):
            context: policy.schema = None

        body_type = ContextRequest

    @app.post(prefix + "/runs", status_code=202)
    async def create_run(request: Request, body: body_type):
        check_thinking(request, body)
        if body.output_type is not None and body.output_type not in output_type_names:
            raise HTTPException(422, "未注册的输出类型。")
        require_model(request)
        runs = request.app.state.runs.for_access(request.state.access, admission_deadline=request.state.access_deadline)
        if body.session_id is not None:
            await runs.revision(body.session_id)
        recheck = None
        context = body.context if policy else None
        saved = None
        if policy:
            if context is not None:
                try:
                    saved = policy.snapshot(context)
                except Exception:
                    raise HTTPException(422, "业务对象无法原样保存和恢复。") from None
            recheck = await authorize(policy, request, context)
        runs.events.page = preview_page(request)
        return await runs.accept(body.input, body.session_id, saved, context, recheck=recheck,
                                 output_type=body.output_type, thinking_enabled=body.thinking_enabled)

    @app.post(prefix + "/runs/{rid}/retry", status_code=202)
    async def retry_run(request: Request, rid: str):
        raw = await request.body()
        try:
            choice = ThinkingChoice.model_validate_json(raw) if raw else ThinkingChoice()
        except ValidationError:
            raise HTTPException(422, "重试只接受深度思考开关。") from None
        check_thinking(request, choice)
        if request.query_params:
            raise HTTPException(422, "重试不接受替换参数。")
        require_model(request)
        runs = request.app.state.runs.for_access(request.state.access, admission_deadline=request.state.access_deadline)
        retry_input = await runs.retry_input(rid)
        saved, output_type = retry_input.context, retry_input.output_type
        recheck = None
        context = None
        if saved is not None:
            if policy is None:
                raise ContextChanged
            try:
                context = policy.restore(saved)
            except Exception:
                raise ContextChanged from None
        if policy:
            recheck = await authorize(policy, request, context)
        if output_type is not None and output_type not in output_type_names:
            raise OutputTypeUnavailable(output_type)
        runs.events.page = preview_page(request)
        return await runs.retry(rid, saved, context, output_type=output_type,
                                session_id=retry_input.session_id, recheck=recheck,
                                thinking_enabled=choice.thinking_enabled)


@api.get("/runs/{rid}")
async def read_run(request: Request, rid: str):
    return public_run(await request.app.state.runs.for_access(request.state.access).history.run(rid))


@api.post("/runs/{rid}/confirmations/{cid}")
async def decide(request: Request, rid: str, cid: str, body: Decision):
    if request.query_params:
        raise HTTPException(422, "确认决定不接受查询参数。")
    try:
        return await request.app.state.runs.for_access(request.state.access).decide(rid, cid, body.decision)
    except ConfirmationConflict:
        raise HTTPException(409, "确认请求已处理或已失效，请重新读取运行详情。") from None


@api.post("/runs/{rid}/stop")
async def stop_run(request: Request, rid: str):
    status = await request.app.state.runs.for_access(request.state.access).stop(rid)
    return JSONResponse({"run_id": rid, "status": status}, status_code=202 if status == "stopping" else 200)
