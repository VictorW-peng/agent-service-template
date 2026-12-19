from fastapi.responses import JSONResponse

from ..runtime.errors import Busy, ContextChanged, Missing, OutputTypeUnavailable, StorageError


def register_errors(app):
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
