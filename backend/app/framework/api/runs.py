from inspect import iscoroutinefunction, signature

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from ..runtime.access import access_timeout
from ..runtime.errors import AccessUnavailable, ConfirmationConflict, ContextChanged, ObjectDenied, OutputTypeUnavailable
from .schemas import Decision, RunRequest, public_run

api = APIRouter()


def model_unavailable():
    return JSONResponse({"code": "model_not_configured", "detail": "模型尚未配置，暂时无法发送"}, status_code=503)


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
        if request.query_params:
            raise HTTPException(422, "提问不接受查询参数。")
        if body.output_type is not None and body.output_type not in output_type_names:
            raise HTTPException(422, "未注册的输出类型。")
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
        if request.app.state.missing:
            await runs.check_object(body.session_id, saved, context)
            return model_unavailable()
        return await runs.accept(body.input, body.session_id, saved, context, recheck=recheck, output_type=body.output_type)

    @app.post(prefix + "/runs/{rid}/retry", status_code=202)
    async def retry_run(request: Request, rid: str):
        raw = await request.body()
        if request.query_params or raw.strip() not in (b"", b"{}"):
            raise HTTPException(422, "重试不接受替换参数。")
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
        if request.app.state.missing:
            await runs.check_object(retry_input.session_id, saved, context)
            return model_unavailable()
        return await runs.retry(rid, saved, context, output_type=output_type,
                                session_id=retry_input.session_id, recheck=recheck)


@api.get("/runs/{rid}/thinking/{reply_id}/{block_index}")
async def read_thinking(request: Request, rid: str, reply_id: str, block_index: int,
                        through: int = Query(ge=0, lt=2**53), after: int = Query(0, ge=0, lt=2**53)):
    access = request.state.access
    runs = request.app.state.runs.for_access(access)
    result = await runs.store.thinking_page(rid, reply_id, block_index, after, through)
    await access.admit()
    if result["body_status"] == "available":
        active = runs.active.get(rid)
        if active:
            await active.access.recheck()
        info = await runs.store.thinking_status(rid, reply_id, block_index)
        if active:
            active.access.check_active()
        if info["body_status"] != "available":
            result = dict(info, parts=[], through=0, next_after=0)
        else:
            result.update(info)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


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
