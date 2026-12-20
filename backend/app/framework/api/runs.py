from inspect import iscoroutinefunction, signature

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from ..runtime.errors import ContextChanged, OutputTypeUnavailable
from .schemas import RunRequest, public_run

api = APIRouter(prefix="/api")


def require_model(request):
    if missing := request.app.state.missing:
        raise HTTPException(503, "后端缺少模型配置：" + "、".join(missing))


async def authorize(policy, request, context):
    try:
        recheck = await policy.authorize(request, context)
        if recheck is not None:
            if not (iscoroutinefunction(recheck) or iscoroutinefunction(getattr(recheck, "__call__", None))):
                raise TypeError("Expected asynchronous recheck")
            signature(recheck).bind(None)
        return recheck
    except PermissionError:
        raise HTTPException(403, "无权访问该业务对象。") from None
    except Exception:
        raise HTTPException(503, "业务授权服务暂时不可用。") from None


def register_runs(app, policy, output_type_names=()):
    output_type_names = frozenset(output_type_names)
    body_type = RunRequest
    if policy:
        class ContextRequest(RunRequest):
            context: policy.schema = None

        body_type = ContextRequest

    @app.post("/api/runs", status_code=202)
    async def create_run(request: Request, body: body_type):
        if body.output_type is not None and body.output_type not in output_type_names:
            raise HTTPException(422, "未注册的输出类型。")
        require_model(request)
        runs = request.app.state.runs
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
        return await runs.accept(body.input, body.session_id, saved, context, recheck=recheck, output_type=body.output_type)

    @app.post("/api/runs/{rid}/retry", status_code=202)
    async def retry_run(request: Request, rid: str):
        if await request.body() or request.query_params:
            raise HTTPException(422, "重试不接受替换参数。")
        require_model(request)
        runs = request.app.state.runs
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
        return await runs.retry(rid, saved, context, recheck=recheck, output_type=output_type)


@api.get("/runs/{rid}")
async def read_run(request: Request, rid: str):
    return public_run(await request.app.state.runs.history.run(rid))


@api.post("/runs/{rid}/stop")
async def stop_run(request: Request, rid: str):
    status = await request.app.state.runs.stop(rid)
    return JSONResponse({"run_id": rid, "status": status}, status_code=202 if status == "stopping" else 200)
