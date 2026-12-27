from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ..runtime.errors import AccessDenied, AccessUnavailable, Busy, ContextChanged, Missing, OutputTypeUnavailable, StorageError


class Unauthenticated(Exception):
    pass


class InvalidLoginRequest(Exception):
    pass


class OriginDenied(Exception):
    pass


class ViewerChanged(Exception):
    pass


def access_failure(error):
    if isinstance(error, InvalidLoginRequest):
        return JSONResponse({"detail": "登录请求无效。", "code": "invalid_request"}, status_code=400)
    if isinstance(error, OriginDenied):
        return JSONResponse({"detail": "请求来源未获允许。", "code": "origin_denied"}, status_code=403)
    if isinstance(error, Unauthenticated):
        return JSONResponse({"detail": "请重新登录。", "code": "unauthenticated"}, status_code=401)
    if isinstance(error, ViewerChanged):
        return JSONResponse({"detail": "登录身份已变化，请刷新页面。", "code": "viewer_changed"}, status_code=409)
    status = 403 if isinstance(error, AccessDenied) else 503
    return JSONResponse({"detail": error.public_message, "code": error.code}, status_code=status)


def safe_location(error):
    location = error.get("loc", ())
    if not location or location[0] not in ("body", "path", "query", "header", "cookie"):
        return []
    if len(location) > 1 and location[1] in ("input", "session_id", "context", "output_type", "live", "after"):
        return list(location[:2])
    return [location[0]]


def register_errors(app):
    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, error):
        return JSONResponse({"detail": [{"loc": safe_location(item), "msg": "请求参数无效。"}
                                         for item in error.errors()]}, status_code=422)

    @app.exception_handler(AccessDenied)
    @app.exception_handler(AccessUnavailable)
    async def runtime_access_failure(request, error):
        return access_failure(error)

    @app.exception_handler(Missing)
    async def not_found(request, error):
        return JSONResponse({"detail": "会话或运行不存在。"}, status_code=404)

    @app.exception_handler(ContextChanged)
    async def context_changed(request, error):
        return JSONResponse({"detail": "原业务对象已变化或无法还原，请适配历史数据后重试。"}, status_code=409)

    @app.exception_handler(OutputTypeUnavailable)
    async def output_type_unavailable(request, error):
        return JSONResponse({"detail": "原输出类型已下线或不可用，请重新选择输出类型。"}, status_code=409)

    @app.exception_handler(Busy)
    async def busy(request, error):
        return JSONResponse({"detail": "会话已有活动运行。", "active_run_id": error.active_run_id}, status_code=409)

    app.add_exception_handler(StorageError, unavailable)


async def unavailable(request, error):
    return JSONResponse({"detail": "数据库暂时不可用。"}, status_code=503)
